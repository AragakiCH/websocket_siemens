#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probar_traspaso.py
==================
Prueba el TRASPASO DEL HISTÓRICO de una base a otra contra un backend REAL,
en un entorno aislado que se borra al terminar.

    python tools/probar_traspaso.py

QUÉ COMPRUEBA
-------------
  1. COPIA.      Todas las filas llegan, con su instante exacto y sus valores.
  2. NO BORRA.   El origen queda como estaba.
  3. REPETIR.    Lanzarlo otra vez no copia nada ni duplica.
  4. SEGUIR.     Parado a medias y vuelto a lanzar, sigue donde se quedó y
                 al final no falta ni sobra ninguna fila.
  5. AL DÍA.     Lo que se guardó en el origen después de copiar entra en la
                 pasada siguiente.
  6. GRUPOS.     Con «mover grupos», el historizador pasa a guardar en el
                 destino y el gráfico de tendencia lee de allí lo mismo que
                 leía del origen.
  7. LÍMITES.    Misma conexión, conexión que no existe, tabla que falta en
                 el destino: se rechaza diciendo por qué.

Usa dos bases SQLite temporales (el camino es el mismo con cualquier motor;
entre SQLite y PostgreSQL con 7,8 millones de filas está probado aparte, ver
docs/PASAR_HISTORICO_A_POSTGRESQL.md). No toca tu .env, tu base ni tus PLCs.
"""
import json
import math
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PUERTO = 8098
BASE = f"http://127.0.0.1:{PUERTO}"
tmp = Path(tempfile.mkdtemp(prefix="traspaso_"))
env = os.environ.copy()
env.update(
    PLC_AUTOSTART_PLCS="false", PLC_DISCOVERY_ENABLED="false",
    PLC_AUTH_REQUERIDA="true", PLC_AI_ENABLED="false",
    PLC_DATOS_DIR=str(tmp / "datos"), PLC_MIGRAR_DATOS="false",
    PLC_TIMEZONE="America/Lima", PLC_HISTORICO_HORA="local",
    PYTHONPATH=os.pathsep.join(
        x for x in (str(RAIZ), os.environ.get("PYTHONPATH", "")) if x),
    PYTHONWARNINGS="ignore")

_abre = urllib.request.build_opener(urllib.request.ProxyHandler({}))
LIMA = timezone(timedelta(hours=-5))
FIN = datetime(2026, 12, 4, 12, 0, 0, tzinfo=LIMA)
TAGS = ["DB1.temp", "DB1.pres", "DB1.nivel"]
N_INSTANTES = 40000          # × 3 tags = 120.000 filas


def arrancar() -> subprocess.Popen:
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PUERTO),
         "--host", "127.0.0.1", "--log-level", "error"],
        cwd=str(tmp), env=env,
        stdout=open(tmp / "s.log", "a"), stderr=subprocess.STDOUT)
    for _ in range(80):
        try:
            _abre.open(BASE + "/auth/estado", timeout=2)
            return p
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    raise SystemExit("El servidor de pruebas no arranca. Mira " + str(tmp / "s.log"))


def llamar(metodo, ruta, cuerpo=None, token=None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    r = urllib.request.Request(BASE + ruta, data=datos, method=metodo,
                               headers={"Content-Type": "application/json"})
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with _abre.open(r, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        txt = e.read().decode()
        try:
            return e.code, json.loads(txt)
        except Exception:  # noqa: BLE001
            return e.code, txt[:400]


F = 0


def ck(d, c, x=""):
    global F
    print(("  OK    " if c else "  FALLA ") + d + (f"   {x}" if x and not c else ""))
    if not c:
        F += 1


def texto_ts(d: datetime) -> str:
    return d.astimezone(LIMA).isoformat(sep=" ", timespec="milliseconds")


def sembrar(db: str, desde_i: int, hasta_i: int) -> None:
    """Filas de los instantes [desde_i, hasta_i), una por tag, en orden de tiempo."""
    con = sqlite3.connect(db)
    con.execute("PRAGMA synchronous=OFF")
    filas = []
    for i in range(desde_i, hasta_i):
        t = FIN - timedelta(seconds=N_INSTANTES + 5000 - i)
        for k, tag in enumerate(TAGS):
            filas.append((texto_ts(t), "PLC_1", "DB1", tag,
                          round(50 + 10 * k + 5 * math.sin(i / 300 + k), 2), None, "Float"))
    filas.append((texto_ts(FIN - timedelta(seconds=N_INSTANTES + 5000 - hasta_i + 1)),
                  "PLC_1", "DB1", "DB1.lote", None, f"lote {hasta_i}", "String"))
    con.executemany(
        "INSERT INTO plc_prg (ts, plc_id, programa, tag, valor_num, valor_texto, tipo) "
        "VALUES (?,?,?,?,?,?,?)", filas)
    con.commit()
    con.close()


def contenido(db: str):
    """Lo que hay en plc_prg, sin el id (que cambia de una base a otra)."""
    con = sqlite3.connect(db)
    filas = con.execute(
        "SELECT ts, plc_id, programa, tag, valor_num, valor_texto, tipo "
        "FROM plc_prg ORDER BY ts, tag").fetchall()
    con.close()
    return filas


def main() -> int:
    proceso = arrancar()
    try:
        return pruebas()
    finally:
        proceso.terminate()


def pruebas() -> int:
    origen, destino, sin_tablas = str(tmp / "origen.db"), str(tmp / "destino.db"), str(tmp / "vacia.db")
    llamar("POST", "/db/provision", {"motor": "sqlite", "base_datos": origen, "crear_esquema": True})
    llamar("POST", "/db", {"db_id": "local", "motor": "sqlite", "base_datos": origen})
    llamar("POST", "/auth/registro", {"usuario": "hugo", "password": "Planta2026!"})
    s, r = llamar("POST", "/auth/login", {"usuario": "hugo", "password": "Planta2026!"})
    assert s == 200, (s, r)
    tk = r["token"]

    def api(metodo, ruta, cuerpo=None):
        return llamar(metodo, ruta, cuerpo, tk)

    api("POST", "/db/provision", {"motor": "sqlite", "base_datos": destino, "crear_esquema": True})
    api("POST", "/db", {"db_id": "nueva", "motor": "sqlite", "base_datos": destino})
    sqlite3.connect(sin_tablas).close()
    api("POST", "/db", {"db_id": "vacia", "motor": "sqlite", "base_datos": sin_tablas})
    s, r = api("POST", "/historian", {
        "grupo_id": "proceso", "db_id": "local", "tabla": "plc_prg", "activo": False,
        "tags": ["PLC_1|" + t for t in TAGS]})
    assert s == 200 and r.get("ok"), (s, r)

    mitad = N_INSTANTES // 2
    sembrar(origen, 0, mitad)
    antes = contenido(origen)

    def traspasar(o="local", d="nueva", mover=False, parar_tras=None):
        s, r = api("POST", "/db/traspaso-historico",
                   {"origen": o, "destino": d, "mover_grupos": mover})
        if not (s == 200 and r.get("ok")):
            return r
        t0 = time.time()
        parado = False
        while time.time() - t0 < 120:
            s, r = api("GET", "/db/traspaso-historico")
            if r["estado"] != "en_curso":
                return r
            if parar_tras is not None and not parado and r.get("copiadas", 0) >= parar_tras:
                api("POST", "/db/traspaso-historico/parar")
                parado = True
            time.sleep(0.05)
        return r

    def tendencia():
        s, r = api("POST", "/historian/proceso/tendencia", {
            "tags": TAGS, "puntos": 500,
            "desde": (FIN - timedelta(hours=14)).astimezone(timezone.utc).isoformat(),
            "hasta": FIN.astimezone(timezone.utc).isoformat()})
        return [(x["tag"], x["modo"], x["t"], x["v"], x["previo"]) for x in r.get("series", [])]

    print("\n--- 1 · Lo que se rechaza ---")
    r = traspasar("local", "local")
    ck("origen y destino iguales: no", r.get("ok") is False and "misma" in r.get("mensaje", ""), str(r)[:120])
    r = traspasar("local", "no_existe")
    ck("una conexión que no existe: no", r.get("ok") is False, str(r)[:120])
    r = traspasar("local", "vacia")
    ck("el destino no tiene la tabla: no copia nada y dice cómo crearla",
       r.get("estado") == "error" and "Crear o poner al día las tablas" in r.get("error", ""), str(r)[:300])
    s, r = llamar("POST", "/db/traspaso-historico", {"origen": "local", "destino": "nueva"})
    ck("sin sesión no se puede lanzar", s in (401, 403), str(s))

    print("\n--- 2 · Parar a medias y seguir ---")
    r = traspasar(parar_tras=10000)
    copiadas_1 = r.get("copiadas", 0)
    ck("se para al pedirlo, con parte copiada",
       r.get("estado") == "cancelado" and 10000 <= copiadas_1 < len(antes), f"{r.get('estado')} {copiadas_1}")
    a_medias = contenido(destino)
    ck("lo copiado es exactamente el principio del origen",
       len(a_medias) == copiadas_1 and set(a_medias) <= set(antes))
    r = traspasar()
    ck("al volver a lanzarlo, termina",
       r.get("estado") == "terminado" and r["tablas"][0]["estado"] == "hecha", str(r)[:200])
    ck("sigue donde se quedó: no vuelve a copiar lo que ya estaba",
       r["tablas"][0]["ya_estaban"] == copiadas_1 and r.get("copiadas") == len(antes) - copiadas_1,
       f"ya_estaban {r['tablas'][0]['ya_estaban']} copiadas {r.get('copiadas')}")

    print("\n--- 3 · Lo que llegó ---")
    en_destino = contenido(destino)
    ck(f"están todas las filas ({len(antes)}), ni una de más", len(en_destino) == len(antes),
       f"{len(en_destino)} vs {len(antes)}")
    ck("con el mismo instante, el mismo tag y los mismos valores (también los de texto)",
       en_destino == antes)
    ck("el origen no se ha tocado", contenido(origen) == antes)

    print("\n--- 4 · Repetir no duplica ---")
    r = traspasar()
    ck("lanzarlo otra vez: termina sin copiar nada",
       r.get("estado") == "terminado" and r.get("copiadas") == 0, str(r.get("copiadas")))
    ck("y el destino sigue igual", contenido(destino) == antes)

    print("\n--- 5 · Ponerse al día y mover los grupos ---")
    sembrar(origen, mitad, N_INSTANTES)          # el origen siguió guardando
    todo = contenido(origen)
    del_origen = tendencia()
    r = traspasar(mover=True)
    ck("solo copia lo nuevo", r.get("estado") == "terminado" and r.get("copiadas") == len(todo) - len(antes),
       f"{r.get('copiadas')} vs {len(todo) - len(antes)}")
    ck("el destino tiene ahora todo", contenido(destino) == todo)
    ck("el grupo del historizador pasa a guardar en el destino",
       r.get("grupos_movidos") == ["proceso"], str(r.get("grupos_movidos")))
    s, g = api("GET", "/historian")
    ck("…y queda guardado así", g["grupos"][0]["db_id"] == "nueva", g["grupos"][0]["db_id"])
    ck("el gráfico de tendencia lee del destino lo mismo que leía del origen",
       bool(del_origen) and tendencia() == del_origen)
    s, e = api("GET", "/db/traspaso-historico")
    ck("el estado dice quién lo lanzó y cuándo acabó",
       e.get("quien") == "hugo" and bool(e.get("fin")) and e.get("en_curso") is False, str(e)[:200])

    print(f"\nFALLOS: {F}")
    return 1 if F else 0


if __name__ == "__main__":
    sys.exit(main())
