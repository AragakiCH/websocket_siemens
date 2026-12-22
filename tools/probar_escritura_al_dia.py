# -*- coding: utf-8 -*-
"""
probar_escritura_al_dia.py
==========================
Que la lista de tags habilitados para escritura y el catálogo de variables
estén AL DÍA en todas las vistas, sin recargar la aplicación.

EL FALLO QUE CUBRE (1.6.1). En planta: una DB dentro de una software unit se
leía bien, pero no dejaba escribir. Se arregló deshabilitando el tag en
Configuración → Escritura y volviéndolo a habilitar. La vista guardaba su
copia de la lista de habilitados y nadie le avisaba de que había cambiado
(desde otro equipo, otra ventana o al importar un proyecto). Y una variable
nueva del PLC no aparecía hasta reiniciar el servicio.

QUÉ COMPRUEBA, contra el servidor de verdad y un PLC simulado por OPC UA:

  1. Cada cambio de la lista blanca (habilitar, deshabilitar, en lote y el
     DELETE antiguo) llega por el WebSocket como
     `{"type": "config.updated", "recurso": "escritura"}`. Es lo que hace
     que las vistas abiertas tiren su copia y pidan la lista de nuevo.
  2. El servidor aplica el cambio en el acto: se escribe en cuanto el tag
     está habilitado y se rechaza (403) en cuanto deja de estarlo.
  3. Variables NUEVAS: se crea un bloque en el PLC con la sesión viva
     (`VAPOR34.N10.:1`, el de la incidencia). No aparece solo; con
     `POST /plcs/{id}/releer` (el botón «Buscar variables nuevas») sí, las
     vistas reciben el catálogo nuevo, y se puede habilitar y escribir.
     Lo que ya estaba habilitado sigue habilitado.

Uso:  python tools/probar_escritura_al_dia.py
Necesita las dependencias de requirements.txt (asyncua, fastapi, uvicorn,
websockets). No toca nada fuera de una carpeta temporal.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, List, Optional

RAIZ = Path(__file__).resolve().parent.parent

P_SIM = 48900            # OPC UA del PLC simulado (el de control es +1)
P_API = 8097
BASE = f"http://127.0.0.1:{P_API}"
TMP = Path(tempfile.mkdtemp(prefix="escritura_al_dia_"))

# Es todo localhost: ningún proxy del equipo pinta nada aquí.
for _k in [k for k in os.environ if k.lower() in (
        "http_proxy", "https_proxy", "all_proxy", "ws_proxy", "wss_proxy")]:
    os.environ.pop(_k)

ENV = {k: v for k, v in os.environ.items() if not k.upper().startswith("PLC_")}
ENV.update(
    PLC_AUTOSTART_PLCS="false", PLC_DISCOVERY_ENABLED="false",
    PLC_AUTH_REQUERIDA="false", PLC_AI_ENABLED="false",
    PLC_DATOS_DIR=str(TMP / "datos"), PLC_MIGRAR_DATOS="false",
    PYTHONPATH=os.pathsep.join(
        x for x in (str(RAIZ), os.environ.get("PYTHONPATH", "")) if x),
    PYTHONWARNINGS="ignore", PYTHONIOENCODING="utf-8")

_abre = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_procesos: List[subprocess.Popen] = []
_fallos = 0


def ck(desc: str, cond: bool, extra: Any = "") -> bool:
    global _fallos
    print(("  OK    " if cond else "  FALLA ") + desc
          + (f"   [{extra}]" if extra not in ("", None) else ""), flush=True)
    if not cond:
        _fallos += 1
    return bool(cond)


def titulo(t: str) -> None:
    print(f"\n{t}", flush=True)


def cola(ruta: Path, n: int = 3000) -> str:
    try:
        return ruta.read_text("utf-8", errors="replace")[-n:]
    except OSError:
        return "(sin registro)"


# ---------------------------------------------------------------------- #
# PLC simulado
# ---------------------------------------------------------------------- #
def lanzar_sim() -> None:
    reg = TMP / "sim.log"
    p = subprocess.Popen(
        [sys.executable, str(RAIZ / "tools" / "plc_simulado.py"),
         "--puerto", str(P_SIM), "--tags", "60", "--udts", "1",
         "--latencia-ms", "0", "--latencia-item-us", "0",
         "--actividad", "5"],
        stdout=open(reg, "w", encoding="utf-8"), stderr=subprocess.STDOUT,
        cwd=str(TMP), env=ENV)
    _procesos.append(p)
    for _ in range(240):
        if p.poll() is not None:
            raise SystemExit("El PLC simulado no arrancó:\n" + cola(reg))
        if "LISTO" in cola(reg):
            return
        time.sleep(0.25)
    raise SystemExit("El PLC simulado no respondió a tiempo:\n" + cola(reg))


def ctl(orden: str) -> dict:
    """Una orden al puerto de control del simulador."""
    with socket.create_connection(("127.0.0.1", P_SIM + 1), timeout=15) as s:
        s.sendall((orden + "\n").encode())
        datos = b""
        while not datos.endswith(b"\n"):
            trozo = s.recv(65536)
            if not trozo:
                break
            datos += trozo
    return json.loads(datos.decode() or "{}")


# ---------------------------------------------------------------------- #
# Servidor
# ---------------------------------------------------------------------- #
def lanzar_api() -> None:
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(P_API),
         "--host", "127.0.0.1", "--log-level", "warning"],
        cwd=str(TMP), env=ENV,
        stdout=open(TMP / "api.log", "w", encoding="utf-8"),
        stderr=subprocess.STDOUT)
    _procesos.append(p)
    for _ in range(160):
        if p.poll() is not None:
            break
        try:
            _abre.open(BASE + "/auth/estado", timeout=2)
            return
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    raise SystemExit("El servidor de pruebas no arranca:\n" + cola(TMP / "api.log"))


def llamar(metodo: str, ruta: str, cuerpo: Any = None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    r = urllib.request.Request(BASE + ruta, data=datos, method=metodo,
                               headers={"Content-Type": "application/json"})
    try:
        with _abre.open(r, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(txt)
        except ValueError:
            return e.code, txt[:400]


def esperar(cond: Callable[[], Any], segundos: float, paso: float = 0.3) -> Any:
    fin = time.monotonic() + segundos
    while True:
        v = cond()
        if v or time.monotonic() >= fin:
            return v
        time.sleep(paso)


# ---------------------------------------------------------------------- #
# Una «vista abierta»: lo que llega por el WebSocket
# ---------------------------------------------------------------------- #
class Vista:
    """Escucha el WebSocket como una pestaña del HMI y guarda lo que llega."""

    def __init__(self) -> None:
        self.mensajes: List[dict] = []
        self._cerrojo = threading.Lock()
        self._lista = threading.Event()
        self.error: str = ""
        threading.Thread(target=self._escuchar, daemon=True).start()
        if not self._lista.wait(20):
            raise SystemExit("El WebSocket no conectó: " + self.error)

    def _escuchar(self) -> None:
        try:
            from websockets.sync.client import connect
            with connect(f"ws://127.0.0.1:{P_API}/ws", max_size=None,
                         open_timeout=15) as ws:
                self._lista.set()
                for crudo in ws:
                    try:
                        m = json.loads(crudo)
                    except ValueError:
                        continue
                    if isinstance(m, dict):
                        with self._cerrojo:
                            self.mensajes.append(m)
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self._lista.set()

    def marca(self) -> int:
        with self._cerrojo:
            return len(self.mensajes)

    def desde(self, marca: int) -> List[dict]:
        with self._cerrojo:
            return list(self.mensajes[marca:])

    def espera(self, pred: Callable[[dict], bool], marca: int,
               segundos: float = 10.0) -> Optional[dict]:
        def buscar():
            for m in self.desde(marca):
                if pred(m):
                    return m
            return None
        return esperar(buscar, segundos, 0.1)


def aviso_escritura(accion: str = "") -> Callable[[dict], bool]:
    return lambda m: (m.get("type") == "config.updated"
                      and m.get("recurso") == "escritura"
                      and (not accion or m.get("accion") == accion))


def estado_plc(plc: str, estado: str) -> Callable[[dict], bool]:
    return lambda m: (m.get("type") == "status" and m.get("plc") == plc
                      and m.get("status") == estado)


# ---------------------------------------------------------------------- #
def candidatos(plc: str) -> List[dict]:
    s, r = llamar("GET", "/escritura/candidatos?plc_id=" + urllib.parse.quote(plc))
    return (r.get("candidatos") or []) if s == 200 and isinstance(r, dict) else []


def escribir(plc: str, tag: str, valor: Any):
    return llamar("POST", "/escritura",
                  {"escrituras": [{"plc_id": plc, "tag": tag, "valor": valor}]})


def permitidos(plc: str) -> List[str]:
    s, r = llamar("GET", "/escritura/permitidos?plc_id=" + urllib.parse.quote(plc))
    return [t.get("tag") for t in (r.get("tags") or [])] if s == 200 else []


def es_entero(tipo: str) -> bool:
    t = (tipo or "").lower()
    return "int" in t and "64" not in t


def pruebas() -> None:
    lanzar_sim()
    lanzar_api()
    vista = Vista()

    # ── Alta del PLC ───────────────────────────────────────────────────
    titulo("0 · El PLC simulado, dado de alta como un S7 por OPC UA")
    s, r = llamar("POST", "/plcs", {"host": f"opc.tcp://127.0.0.1:{P_SIM}",
                                    "vendor": "siemens"})
    if not ck("alta del PLC", s == 200 and isinstance(r, dict) and r.get("ok"),
              (s, r)):
        return
    plc = r["plc_id"]
    cands = esperar(lambda: candidatos(plc), 90)
    if not ck("el servidor descubrió sus variables", bool(cands),
              f"{len(cands or [])} escribibles"):
        print(cola(TMP / "api.log"))
        return
    # Que termine de conectar del todo antes de empezar a medir.
    vista.espera(estado_plc(plc, "conectado"), 0, 30)
    enteros = [c for c in cands if es_entero(c.get("data_type"))
               and not c.get("habilitado")]
    if not ck("hay enteros donde probar", len(enteros) >= 2, len(enteros)):
        print(sorted({c.get("data_type") for c in cands}))
        return
    t1, t2 = enteros[0]["tag"], enteros[1]["tag"]
    print(f"        PLC «{plc}» · tags de prueba: {t1} y {t2}")

    # ── 1. La lista blanca avisa ───────────────────────────────────────
    titulo("1 · Cada cambio de la lista de escritura avisa a las vistas")
    s, r = escribir(plc, t1, 7)
    ck("sin habilitar, la escritura se rechaza (403)", s == 403, (s, r))

    m = vista.marca()
    s, r = llamar("PUT", "/escritura/permitidos", {"plc_id": plc, "tag": t1})
    ck("habilitar un tag", s == 200, (s, r))
    ck("  · llega el aviso a la vista abierta",
       vista.espera(aviso_escritura("habilitado"), m) is not None)
    s, r = escribir(plc, t1, 7)
    ck("  · y ya se puede escribir", s == 200 and r.get("ok"), (s, r))

    m = vista.marca()
    s, r = llamar("POST", "/escritura/permitidos/quitar",
                  {"plc_id": plc, "tags": [t1]})
    ck("deshabilitar ese tag", s == 200 and r.get("quitados") == 1, (s, r))
    ck("  · llega el aviso", vista.espera(aviso_escritura("deshabilitados"), m)
       is not None)
    s, r = escribir(plc, t1, 8)
    ck("  · y la escritura se rechaza otra vez (403)", s == 403, (s, r))

    m = vista.marca()
    s, r = llamar("PUT", "/escritura/permitidos/lote",
                  {"plc_id": plc, "tags": [t1, t2]})
    ck("habilitar en lote", s == 200 and r.get("habilitados") == 2, (s, r))
    ck("  · llega el aviso", vista.espera(aviso_escritura("habilitados"), m)
       is not None)
    s, r = escribir(plc, t1, 9)
    ck("  · volver a habilitar deja escribir", s == 200 and r.get("ok"), (s, r))

    m = vista.marca()
    s, r = llamar("PUT", "/escritura/permitidos/lote",
                  {"plc_id": plc, "tags": [t1, t2]})
    ck("repetir el lote no cambia nada", s == 200 and r.get("habilitados") == 0,
       (s, r))
    ck("  · y entonces no se avisa (no hay nada que releer)",
       vista.espera(aviso_escritura(), m, 1.5) is None)

    m = vista.marca()
    s, r = llamar("DELETE", "/escritura/permitidos/"
                  + urllib.parse.quote(plc, safe="") + "/"
                  + urllib.parse.quote(t2, safe=""))
    ck("el DELETE antiguo quita el tag", s == 200, (s, r))
    ck("  · y también avisa", vista.espera(aviso_escritura("deshabilitado"), m)
       is not None)
    ck("la lista del servidor queda como se dejó", permitidos(plc) == [t1],
       permitidos(plc))

    # ── 2. Variables nuevas ────────────────────────────────────────────
    titulo("2 · Un bloque nuevo en el PLC aparece al buscar variables nuevas")
    r1 = ctl("nuevo VAPOR34.N10.:1")
    r2 = ctl("nuevo VAPOR34.N10.:0/0")
    ck("el PLC simulado gana un bloque con la sesión viva",
       bool(r1.get("ok") and r2.get("ok")), (r1, r2))
    time.sleep(1.0)
    ck("el servidor todavía no lo conoce (por eso existe el botón)",
       not [c for c in candidatos(plc) if c["tag"].startswith("VAPOR34")])

    s, r = llamar("POST", "/plcs/no_existe/releer")
    ck("releer un PLC que no existe se rechaza con un mensaje",
       s == 200 and r.get("ok") is False and r.get("mensaje"), (s, r))

    m = vista.marca()
    s, r = llamar("POST", "/plcs/" + urllib.parse.quote(plc, safe="") + "/releer")
    ck("pedir la relectura", s == 200 and r.get("ok") and not r.get("en_curso"),
       (s, r))
    ck("  · las vistas saben que ese PLC está reconectando",
       vista.espera(estado_plc(plc, "reconectando"), m, 10) is not None)
    s, r = llamar("POST", "/plcs/" + urllib.parse.quote(plc, safe="") + "/releer")
    ck("  · pedirla dos veces no hace nada raro",
       s == 200 and r.get("ok") and r.get("en_curso"), (s, r))
    ck("  · vuelve a conectar solo",
       vista.espera(estado_plc(plc, "conectado"), m, 90) is not None)
    snap = [x for x in vista.desde(m) if x.get("type") == "snapshot"]
    ck("  · las vistas reciben el catálogo nuevo", bool(snap), len(snap))
    ck("  · con las variables nuevas dentro",
       any("VAPOR34" in json.dumps(x) for x in snap))

    nuevos = [c for c in candidatos(plc) if c["tag"].startswith("VAPOR34")]
    ck("las dos variables nuevas ya se pueden habilitar", len(nuevos) == 2,
       [(c["tag"], c["data_type"]) for c in nuevos])
    palabra = next((c["tag"] for c in nuevos if es_entero(c["data_type"])), "")
    bit = next((c["tag"] for c in nuevos if not es_entero(c["data_type"])), "")
    if not ck("una es la palabra y la otra el bit", bool(palabra and bit),
              (palabra, bit)):
        return
    print(f"        nuevas: {palabra} y {bit}")

    s, r = escribir(plc, palabra, 123)
    ck("recién descubierta y sin habilitar: no se escribe (403)", s == 403, (s, r))
    m = vista.marca()
    s, r = llamar("PUT", "/escritura/permitidos/lote",
                  {"plc_id": plc, "tags": [palabra, bit]})
    ck("habilitarlas", s == 200 and r.get("habilitados") == 2, (s, r))
    ck("  · llega el aviso", vista.espera(aviso_escritura("habilitados"), m)
       is not None)
    s, r = escribir(plc, palabra, 123)
    ck("escribir la palabra nueva", s == 200 and r.get("ok"), (s, r))
    s, r = escribir(plc, bit, True)
    ck("escribir el bit nuevo", s == 200 and r.get("ok"), (s, r))
    ck("  · y los valores llegan a la vista",
       vista.espera(lambda x: "VAPOR34" in json.dumps(x)
                    and x.get("type") not in ("snapshot", "config.updated"),
                    m, 10) is not None)

    s, r = escribir(plc, t1, 11)
    ck("lo que estaba habilitado antes de releer sigue escribiéndose",
       s == 200 and r.get("ok"), (s, r))
    ck("y lo deshabilitado sigue rechazado", escribir(plc, t2, 1)[0] == 403)


def main() -> int:
    try:
        pruebas()
    finally:
        for p in _procesos:
            try:
                p.terminate()
                p.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass
    if _fallos:
        print(f"\n{_fallos} comprobación(es) fallaron.")
        print("\n── registro del servidor ──\n" + cola(TMP / "api.log", 6000))
        print("\n── registro del PLC simulado ──\n" + cola(TMP / "sim.log", 2000))
        return 1
    print("\nTodo bien.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
