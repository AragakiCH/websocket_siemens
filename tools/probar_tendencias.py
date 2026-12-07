#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probar_tendencias.py
====================
Prueba la LECTURA DEL HISTÓRICO para los gráficos de tendencia contra un
backend REAL, en un entorno aislado que se borra al terminar.

    python tools/probar_tendencias.py

QUÉ COMPRUEBA
-------------
Que `POST /historian/{grupo}/tendencia` devuelve lo que un gráfico necesita
de un rango, tenga el rango cien filas o cientos de miles:

  1. AJUSTES.     El servidor dice en qué hora guarda la tabla y cuál es el
                  rango máximo (seis meses).
  2. COMPLETO.    Un rango con pocas filas llega entero y exacto, con la
                  hora bien convertida y el valor anterior al rango.
  3. RESUMIDO.    Con más filas que puntos, quedan el mínimo y el máximo de
                  cada tramo: un pico de UNA sola muestra no se pierde.
  4. MUESTREADO.  Con muchísimas filas se toman muestras repartidas por el
                  rango entero, sin leerlas todas.
  5. HUECOS.      Variables de texto, variables sin datos, y «dónde sí hay»
                  cuando el rango entero sale vacío.
  6. LÍMITES.     Más de seis meses se rechaza; rangos al revés, grupos que
                  no existen y puntos fuera de rango, también.
  7. FILAS.       `GET /historian/{grupo}/datos` (lo que usan el Excel y la
                  IA) sigue devolviendo lo más reciente primero, ahora con
                  el límite dentro del SQL y una lectura por variable.
  8. EXCEL.       La descarga del histórico sigue funcionando.

No toca tu .env, ni tu base de datos, ni tus PLCs: usa PLC_DATOS_DIR y una
SQLite temporal, que llena él mismo con ~460.000 filas.

PARA MEDIR CON TU BASE DE VERDAD (SQL Server con millones de filas) no es
esta herramienta: es `tools/medir_tendencia.py`, que usa la conexión que ya
tiene configurada el programa.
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
PUERTO = 8097
BASE = f"http://127.0.0.1:{PUERTO}"
tmp = Path(tempfile.mkdtemp(prefix="tendencias_"))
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
# El «ahora» de los datos de prueba: fijo, para que la prueba dé lo mismo
# cualquier día.
FIN = datetime(2026, 12, 4, 12, 0, 0, tzinfo=LIMA)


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


def llamar(metodo, ruta, cuerpo=None, token=None, crudo=False):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    r = urllib.request.Request(BASE + ruta, data=datos, method=metodo,
                               headers={"Content-Type": "application/json"})
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with _abre.open(r, timeout=120) as resp:
            cuerpo_resp = resp.read()
            if crudo:
                return resp.status, cuerpo_resp
            return resp.status, json.loads(cuerpo_resp.decode() or "null")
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


def iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def texto_ts(d: datetime) -> str:
    """Como escribe el historizador en SQLite: hora de planta, con su offset."""
    return d.astimezone(LIMA).isoformat(sep=" ", timespec="milliseconds")


def temp_de(e: float) -> float:
    return round(60 + 8 * math.sin(e / 900 * 6.2832), 1)


# El pico: UNA muestra a 999 en medio de las cuatro horas de la prueba 3.
PICO = FIN - timedelta(hours=2, minutes=13, seconds=7)


def sembrar(db: str) -> dict:
    """
    Cuatro variables, cada una con su caso:

      DB1.temp   cada SEGUNDO, 2 días       (172.800 filas) + un pico de 1 muestra
      DB1.pres   cada MINUTO, 200 días      (288.000 filas)
      DB1.texto  texto, 10 filas            (no se puede dibujar)
      DB1.vacio  nada
    """
    con = sqlite3.connect(db)
    con.execute("PRAGMA synchronous=OFF")
    filas = []
    t = FIN - timedelta(days=2)
    while t <= FIN:
        v = 999.0 if t == PICO else temp_de(t.timestamp())
        filas.append((texto_ts(t), "PLC_1", "DB1", "DB1.temp", v, None, "Float"))
        t += timedelta(seconds=1)
    t = FIN - timedelta(days=200)
    while t <= FIN:
        filas.append((texto_ts(t), "PLC_1", "DB1", "DB1.pres",
                      round(3 + math.sin(t.timestamp() / 86400 * 6.2832), 3), None, "Float"))
        t += timedelta(minutes=1)
    for i in range(10):
        filas.append((texto_ts(FIN - timedelta(minutes=i)), "PLC_1", "DB1", "DB1.texto",
                      None, f"lote {i}", "String"))
    con.executemany(
        "INSERT INTO plc_prg (ts, plc_id, programa, tag, valor_num, valor_texto, tipo) "
        "VALUES (?,?,?,?,?,?,?)", filas)
    con.commit()
    con.execute("ANALYZE")
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM plc_prg").fetchone()[0]
    con.close()
    return {"filas": n}


def main() -> int:
    proceso = arrancar()
    try:
        return pruebas()
    finally:
        proceso.terminate()


def pruebas() -> int:
    db = str(tmp / "d.db")
    llamar("POST", "/db/provision", {"motor": "sqlite", "base_datos": db, "crear_esquema": True})
    llamar("POST", "/db", {"db_id": "local", "motor": "sqlite", "base_datos": db})
    llamar("POST", "/auth/registro", {"usuario": "hugo", "password": "Planta2026!"})
    s, r = llamar("POST", "/auth/login", {"usuario": "hugo", "password": "Planta2026!"})
    assert s == 200, (s, r)
    tk = r["token"]

    def api(metodo, ruta, cuerpo=None, crudo=False):
        return llamar(metodo, ruta, cuerpo, tk, crudo)

    s, r = api("POST", "/historian", {
        "grupo_id": "prueba", "db_id": "local", "tabla": "plc_prg", "activo": False,
        "tags": ["PLC_1|DB1.temp", "PLC_1|DB1.pres", "PLC_1|DB1.texto", "PLC_1|DB1.vacio"]})
    assert s == 200 and r.get("ok"), (s, r)
    t0 = time.time()
    sembrado = sembrar(db)
    print(f"(sembradas {sembrado['filas']:,} filas en {time.time() - t0:.0f} s)".replace(",", "."))

    def tendencia(tags, desde, hasta, puntos=1000, grupo="prueba"):
        t = time.time()
        s, r = api("POST", f"/historian/{grupo}/tendencia",
                   {"tags": tags, "desde": iso(desde), "hasta": iso(hasta), "puntos": puntos})
        return s, r, time.time() - t

    def serie(r, tag):
        return next(x for x in r["series"] if x["tag"] == tag)

    print("\n--- 1 · Lo que dice el servidor ---")
    s, r = api("GET", "/historian")
    ck("la tabla se guarda en la hora de la planta, y lo dice",
       s == 200 and r.get("zona_tabla") == "America/Lima" and r.get("zona_planta") == "America/Lima", str(r)[:200])
    ck("el rango máximo de una tendencia son seis meses (186 días)",
       r.get("tendencia_max_dias") == 186, str(r.get("tendencia_max_dias")))

    print("\n--- 2 · Pocas filas: llegan todas, exactas ---")
    d, h = FIN - timedelta(minutes=10), FIN
    s, r, seg = tendencia(["DB1.temp"], d, h)
    x = serie(r, "DB1.temp") if s == 200 and r.get("ok") else {}
    ck("10 minutos a 1 dato por segundo: 601 puntos, modo «completo»",
       x.get("modo") == "completo" and len(x.get("t", [])) == 601 and x.get("filas") == 601, str(r)[:300])
    esperados = [temp_de((d + timedelta(seconds=i)).timestamp()) for i in range(601)]
    ck("los valores son los guardados, en orden de tiempo",
       x.get("v") == esperados and x.get("t") == sorted(x.get("t", [])))
    ck("la hora está bien convertida (la tabla en hora de planta, la respuesta en segundos UTC)",
       bool(x.get("t")) and abs(x["t"][0] - d.timestamp()) < 0.001 and abs(x["t"][-1] - h.timestamp()) < 0.001,
       f"{x.get('t', [None])[0]} vs {d.timestamp()}")
    ck("trae el último valor ANTERIOR al rango, para que la línea empiece en el borde",
       x.get("previo") == temp_de((d - timedelta(seconds=1)).timestamp()), str(x.get("previo")))
    ck("y responde al momento", seg < 3, f"{seg:.2f} s")

    print("\n--- 3 · Más filas que puntos: mínimo y máximo de cada tramo ---")
    d, h = FIN - timedelta(hours=4), FIN
    s, r, seg = tendencia(["DB1.temp"], d, h)
    x = serie(r, "DB1.temp")
    ck("4 horas a 1 dato por segundo (14.401 filas): modo «resumido», no más de 1000 puntos",
       x["modo"] == "resumido" and 500 <= len(x["t"]) <= 1000 and x["filas"] == 14401,
       f"{x['modo']} {len(x['t'])} {x['filas']}")
    ck("el pico de UNA sola muestra (999) sigue ahí, en su segundo exacto",
       max(x["v"]) == 999.0 and abs(x["t"][x["v"].index(999.0)] - PICO.timestamp()) < 0.001)
    ck("y el mínimo real del rango también", min(x["v"]) == 52.0, str(min(x["v"])))
    ck("los puntos cubren el rango entero, en orden",
       x["t"] == sorted(x["t"]) and x["t"][0] - d.timestamp() < 30 and h.timestamp() - x["t"][-1] < 30)
    s, r, _ = tendencia(["DB1.temp"], d, h, puntos=500)
    ck("con «Puntos por serie» = 500, no más de 500", len(serie(r, "DB1.temp")["t"]) <= 500)
    s, r, _ = tendencia(["DB1.temp"], d, h, puntos=10000)
    x = serie(r, "DB1.temp")
    ck("y con 10.000 caben más: más detalle", 5000 < len(x["t"]) <= 10000, str(len(x["t"])))

    print("\n--- 4 · Muchísimas filas: muestras repartidas por todo el rango ---")
    d, h = FIN - timedelta(days=2), FIN
    s, r, seg = tendencia(["DB1.temp"], d, h)
    x = serie(r, "DB1.temp")
    ck("2 días a 1 dato por segundo (172.801 filas): modo «muestreado», 1000 puntos",
       x["modo"] == "muestreado" and len(x["t"]) == 1000 and x["filas"] is None,
       f"{x['modo']} {len(x['t'])} {x['filas']}")
    paso = (h - d).total_seconds() / 1000
    ck("una muestra por tramo: la primera de cada uno",
       all(abs(x["t"][i] - (d.timestamp() + math.ceil(i * paso))) < 1.001 for i in range(1000)))
    ck("cada muestra es un dato guardado de verdad, no un promedio",
       all(v == temp_de(t) or v == 999.0 for t, v in zip(x["t"], x["v"])))
    ck("sin leer las 172.801 filas: responde al momento", seg < 5, f"{seg:.2f} s")
    d, h = FIN - timedelta(days=180), FIN
    s, r, seg = tendencia(["DB1.pres", "DB1.temp"], d, h)
    p, t = serie(r, "DB1.pres"), serie(r, "DB1.temp")
    ck("6 meses de una variable por minuto (259.201 filas): muestreado, repartido por los 6 meses",
       p["modo"] == "muestreado" and len(p["t"]) == 1000 and p["t"][0] - d.timestamp() < 60
       and h.timestamp() - p["t"][-1] < 86400 * 0.2, f"{p['modo']} {len(p['t'])}")
    ck("la otra variable solo tiene datos en los 2 últimos días: salen esos, donde están",
       t["modo"] == "muestreado" and 5 <= len(t["t"]) <= 20 and t["t"][0] >= (FIN - timedelta(days=2)).timestamp(),
       f"{t['modo']} {len(t['t'])}")
    ck("6 meses, dos variables: responde al momento", seg < 5, f"{seg:.2f} s")
    s, r, _ = tendencia(["DB1.pres"], FIN - timedelta(days=10), FIN)
    ck("10 días por minuto (14.401 filas): «resumido»", serie(r, "DB1.pres")["modo"] == "resumido")

    print("\n--- 5 · Lo que no se puede dibujar ---")
    d, h = FIN - timedelta(hours=1), FIN
    s, r, _ = tendencia(["DB1.temp", "DB1.texto", "DB1.vacio", "DB1.temp", ""], d, h)
    ck("una variable de texto y una sin datos salen vacías, sin romper las demás",
       r.get("ok") and serie(r, "DB1.texto")["t"] == [] and serie(r, "DB1.vacio")["t"] == []
       and len(serie(r, "DB1.temp")["t"]) > 0, str(r)[:200])
    ck("los repetidos y los vacíos de la petición se quitan", len(r["series"]) == 3, str(len(r["series"])))
    d, h = FIN + timedelta(days=1), FIN + timedelta(days=1, hours=1)
    s, r, _ = tendencia(["DB1.temp", "DB1.vacio"], d, h)
    ck("un rango sin nada: dice cuándo se guardó cada variable por última vez",
       r.get("ok") and abs((serie(r, "DB1.temp").get("ultimo") or 0) - FIN.timestamp()) < 0.001
       and serie(r, "DB1.vacio").get("ultimo", "falta") is None, str(r)[:300])
    ck("…y trae el valor anterior, así la línea sigue hasta ese rango",
       serie(r, "DB1.temp")["previo"] == temp_de(FIN.timestamp()))
    s, r, _ = tendencia([], FIN - timedelta(hours=1), FIN)
    ck("sin variables: respuesta vacía, no un error", r.get("ok") and r.get("series") == [])

    print("\n--- 6 · Límites ---")
    s, r, seg = tendencia(["DB1.pres"], FIN - timedelta(days=200), FIN)
    ck("más de seis meses: se rechaza, con su motivo",
       r.get("ok") is False and r.get("codigo") == "rango_excesivo" and r.get("max_dias") == 186
       and "6 meses" in r.get("mensaje", ""), str(r)[:200])
    ck("…y se rechaza sin tocar la base", seg < 1, f"{seg:.2f} s")
    s, r, _ = tendencia(["DB1.pres"], FIN - timedelta(days=186), FIN)
    ck("seis meses justos (186 días): sí", r.get("ok") is True, str(r)[:160])
    s, r, _ = tendencia(["DB1.temp"], FIN, FIN - timedelta(hours=1))
    ck("«desde» después de «hasta»: se rechaza", r.get("ok") is False)
    s, r, _ = tendencia(["DB1.temp"], FIN - timedelta(hours=1), FIN, grupo="no_existe")
    ck("un grupo que no existe: se rechaza", r.get("ok") is False)
    s, r = api("POST", "/historian/prueba/tendencia",
               {"tags": ["DB1.temp"], "desde": iso(FIN - timedelta(hours=1)), "hasta": iso(FIN), "puntos": 20})
    ck("«puntos» fuera de 50–10.000: 422", s == 422, str(s))
    s, r = api("POST", "/historian/prueba/tendencia",
               {"tags": ["DB1.temp'; DROP TABLE plc_prg; --"], "desde": iso(FIN - timedelta(hours=1)), "hasta": iso(FIN)})
    ck("un nombre de variable con SQL dentro es solo un nombre que no existe",
       s == 200 and r.get("ok") and r["series"][0]["t"] == []
       and sqlite3.connect(db).execute("SELECT COUNT(*) FROM plc_prg").fetchone()[0] == sembrado["filas"])

    print("\n--- 7 · Las filas (Excel, IA): lo más reciente primero ---")
    from urllib.parse import quote
    s, r = api("GET", f"/historian/prueba/datos?tag=DB1.temp&limite=5")
    f = r.get("filas", [])
    ck("de una variable, las 5 últimas, de la más nueva a la más vieja",
       s == 200 and r.get("ok") and len(f) == 5 and r.get("truncado") is True
       and [x["ts"] for x in f] == [iso(FIN - timedelta(seconds=i)).replace("Z", "+00:00").replace("+00:00", "Z") for i in range(5)],
       str([x["ts"] for x in f]))
    ck("con la hora local al lado", f[0].get("ts_local", "").startswith("2026-12-04T12:00:00"), str(f[0]) if f else "")
    s, r = api("GET", f"/historian/prueba/datos?desde={quote(iso(FIN - timedelta(minutes=3)))}&limite=100")
    f = r.get("filas", [])
    ck("sin decir variable: las del GRUPO, mezcladas, de la más nueva a la más vieja",
       r.get("ok") and {x["tag"] for x in f} == {"DB1.temp", "DB1.pres", "DB1.texto"}
       and [x["ts"] for x in f] == sorted((x["ts"] for x in f), reverse=True) and len(f) == 100, str(len(f)))
    s, r = api("GET", f"/historian/prueba/datos?tag=DB1.temp&desde={quote(iso(FIN - timedelta(seconds=9)))}&hasta={quote(iso(FIN))}&limite=1000")
    ck("un rango pequeño llega entero y no dice «truncado»",
       r.get("num_filas") == 10 and r.get("truncado") is False, str(r)[:160])

    print("\n--- 8 · La descarga a Excel ---")
    s, cuerpo = api("GET", f"/export/historico/excel?grupo_id=prueba&tags=DB1.temp&tags=DB1.pres"
                           f"&desde={quote(iso(FIN - timedelta(minutes=30)))}&hasta={quote(iso(FIN))}&limite=5000", crudo=True)
    ck("el histórico de dos variables se descarga como .xlsx",
       s == 200 and isinstance(cuerpo, bytes) and cuerpo[:2] == b"PK" and len(cuerpo) > 5000,
       f"{s} {len(cuerpo) if isinstance(cuerpo, bytes) else cuerpo}")

    print(f"\nFALLOS: {F}")
    return 1 if F else 0


if __name__ == "__main__":
    sys.exit(main())
