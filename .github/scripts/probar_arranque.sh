#!/usr/bin/env bash
# Arranca un PsiCore de Linux ya empaquetado y comprueba que funciona.
#
#   probar_arranque.sh RUTA/PsiCore VERSION
#
# Lo arranca en modo servidor, sin escritorio, y comprueba que el backend
# empaquetado contesta, que dice la versión correcta y que sirve el frontend
# compilado. No prueba el navegador, ni un PLC, ni una base de datos.
set -euo pipefail

EXE="$1"
VERSION="$2"
SALIDA="$(mktemp)"

echo "Probando $EXE"
file "$EXE" || true

env -u DISPLAY -u WAYLAND_DISPLAY "$EXE" --servidor >"$SALIDA" 2>&1 &
PID=$!
terminar() {
  kill "$PID" 2>/dev/null || true
  sleep 2
  echo "--- salida del programa (final)"
  tail -n 40 "$SALIDA" || true
}
trap terminar EXIT

listo=""
for _ in $(seq 1 90); do
  sleep 2
  if ! kill -0 "$PID" 2>/dev/null; then
    echo "PsiCore terminó solo"
    exit 1
  fi
  if curl -fsS -m 5 http://127.0.0.1:8000/health >/dev/null 2>&1; then
    listo=1
    break
  fi
done
if [ -z "$listo" ]; then
  echo "El backend no contestó en /health en 3 minutos"
  exit 1
fi
echo "/health -> 200"

dice="$(curl -fsS -m 20 http://127.0.0.1:8000/openapi.json |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["info"]["version"])')"
echo "Versión que anuncia el programa: $dice"
if [ "$dice" != "$VERSION" ]; then
  echo "El programa dice $dice y VERSION dice $VERSION"
  exit 1
fi

if ! curl -fsS -m 20 http://127.0.0.1:8000/ | grep -q '<div id="root"'; then
  echo "El programa no sirve el frontend compilado"
  exit 1
fi
echo "Frontend servido por el programa: OK"
