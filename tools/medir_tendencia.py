#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
medir_tendencia.py
==================
Mide cuánto tarda en cargar un gráfico de tendencia CONTRA TU BASE DE VERDAD
—la que tenga configurada el programa, con los millones de filas que tenga—
sin abrir el navegador.

    python tools/medir_tendencia.py --grupo l3trend1

Pide las mismas series que pediría el gráfico de ese grupo, en rangos cada
vez más largos (1 minuto … 6 meses), y por cada uno dice cuánto tardó el
servidor, cuántas consultas hizo y cómo salió cada variable:

    completo     todas las filas del rango, tal cual
    resumido     se leyeron todas; quedan el mínimo y el máximo por tramo
    muestreado   demasiadas para leerlas: una muestra por tramo

Es la forma de comprobar, con SQL Server y la tabla llena, lo que
`tools/probar_tendencias.py` comprueba con una base de prueba.

CÓMO SE USA
-----------
Con PSI Core arrancado (el .exe o `python -m uvicorn app.main:app`):

    python tools/medir_tendencia.py                       (lista los grupos)
    python tools/medir_tendencia.py --grupo l3trend1
    python tools/medir_tendencia.py --grupo l3trend1 --hasta "2026-12-04 12:00"
    python tools/medir_tendencia.py --grupo l3trend1 --puntos 5000
    python tools/medir_tendencia.py --url http://192.168.0.10:8000 --grupo l3trend1

`--hasta` es el FINAL de todos los rangos, en la hora de este equipo. Si no
se pone, es ahora. Con datos inyectados hasta una fecha, pon esa fecha.

Pide el usuario y la contraseña del HMI (los mismos de la pantalla de
entrada) y no los guarda en ningún sitio. Solo LEE: no escribe nada en la
base ni cambia la configuración.
"""
import argparse
import getpass
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

_abre = urllib.request.build_opener(urllib.request.ProxyHandler({}))

RANGOS = [
    ("1 minuto", timedelta(minutes=1)),
    ("15 minutos", timedelta(minutes=15)),
    ("1 hora", timedelta(hours=1)),
    ("8 horas", timedelta(hours=8)),
    ("24 horas", timedelta(days=1)),
    ("7 días", timedelta(days=7)),
    ("30 días", timedelta(days=30)),
    ("6 meses", timedelta(days=183)),
]


def llamar(base, metodo, ruta, cuerpo=None, token=None, espera=600):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    r = urllib.request.Request(base + ruta, data=datos, method=metodo,
                               headers={"Content-Type": "application/json"})
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with _abre.open(r, timeout=espera) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        txt = e.read().decode()
        try:
            return e.code, json.loads(txt)
        except Exception:  # noqa: BLE001
            return e.code, txt[:300]


def main() -> int:
    p = argparse.ArgumentParser(
        description="Mide la carga de una tendencia contra la base de verdad.")
    p.add_argument("--url", default="http://127.0.0.1:8000",
                   help="Dónde está PSI Core (por defecto, este equipo).")
    p.add_argument("--grupo", default="",
                   help="Grupo del historizador. Sin él, se listan los que hay.")
    p.add_argument("--hasta", default="",
                   help='Final de los rangos, hora local: "2026-12-04 12:00". '
                        "Por defecto, ahora.")
    p.add_argument("--puntos", type=int, default=1000,
                   help="«Puntos por serie» (50–10000). Por defecto 1000.")
    p.add_argument("--usuario", default="", help="Usuario del HMI.")
    a = p.parse_args()
    base = a.url.rstrip("/")

    try:
        s, estado = llamar(base, "GET", "/auth/estado", espera=10)
    except Exception as exc:  # noqa: BLE001
        print(f"No hay respuesta en {base} ({exc}). ¿Está PSI Core arrancado?")
        return 2

    token = None
    hay_login = not isinstance(estado, dict) or (
        estado.get("auth_requerida", True) and estado.get("hay_usuarios", True))
    if hay_login:
        usuario = a.usuario or input("Usuario del HMI: ").strip()
        clave = getpass.getpass("Contraseña: ")
        s, r = llamar(base, "POST", "/auth/login",
                      {"usuario": usuario, "password": clave})
        if s != 200 or not isinstance(r, dict) or not r.get("token"):
            print("No se pudo entrar: usuario o contraseña incorrectos.")
            return 2
        token = r["token"]

    s, h = llamar(base, "GET", "/historian", token=token)
    if s != 200 or not isinstance(h, dict):
        print(f"No se pudo leer el historizador ({s}): {str(h)[:200]}")
        return 2
    grupos = {g["grupo_id"]: g for g in h.get("grupos", [])}
    if "tendencia_max_dias" not in h:
        print("Este servidor es de una versión anterior: no tiene la lectura "
              "de tendencias nueva. Actualízalo y vuelve a medir.")
        return 2

    if not a.grupo or a.grupo not in grupos:
        if a.grupo:
            print(f"No existe el grupo «{a.grupo}».\n")
        print("Grupos del historizador:")
        for g in grupos.values():
            print(f"  {g['grupo_id']:<24} {g['num_tags']:>4} variables · "
                  f"tabla {g['tabla']} · conexión {g['db_id']} · "
                  f"{'grabando' if g['activo'] else 'pausado'}")
        print("\nVuelve a lanzarlo con --grupo <id>.")
        return 0 if not a.grupo else 2

    g = grupos[a.grupo]
    tags = [t.split("|", 1)[1] if "|" in t else t for t in g.get("tags", [])]
    if not tags:
        print("Ese grupo guarda «todos los tags»: no tiene una lista de "
              "variables que pedir. Elige un grupo con variables concretas.")
        return 2

    if a.hasta:
        try:
            fin = datetime.fromisoformat(a.hasta.strip().replace(" ", "T")).astimezone()
        except ValueError:
            print('No entiendo --hasta. Ponlo así: "2026-12-04 12:00".')
            return 2
    else:
        fin = datetime.now().astimezone()

    def iso(d):
        return d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    print(f"\nGrupo «{a.grupo}» · {len(tags)} variables · tabla {g['tabla']} "
          f"(conexión {g['db_id']})")
    print(f"La tabla guarda las fechas en: {h.get('zona_tabla')} · rango "
          f"máximo: {h.get('tendencia_max_dias')} días")
    print(f"Los rangos acaban el {fin.strftime('%d/%m/%Y %H:%M:%S')} · "
          f"{a.puntos} puntos por serie\n")
    print(f"{'rango':>11} | {'total':>8} | {'servidor':>9} | {'consultas':>9} | "
          f"{'puntos/serie':>12} | cómo salió")
    print("-" * 92)

    peor = 0.0
    for nombre, ancho in RANGOS:
        t0 = time.time()
        s, r = llamar(base, "POST", f"/historian/{a.grupo}/tendencia",
                      {"tags": tags, "desde": iso(fin - ancho), "hasta": iso(fin),
                       "puntos": a.puntos}, token=token)
        total = time.time() - t0
        peor = max(peor, total)
        if s != 200 or not isinstance(r, dict) or not r.get("ok"):
            msg = r.get("mensaje") if isinstance(r, dict) else str(r)
            print(f"{nombre:>11} | {total:7.2f}s | FALLO ({s}): {str(msg)[:60]}")
            continue
        series = r.get("series", [])
        modos = {}
        for x in series:
            modos[x["modo"]] = modos.get(x["modo"], 0) + 1
        con_datos = [len(x["t"]) for x in series if x["t"]]
        rango_puntos = (f"{min(con_datos)}–{max(con_datos)}" if con_datos else "sin datos")
        como = ", ".join(f"{n} {m}" for m, n in sorted(modos.items())) \
            if con_datos else "nada guardado en ese rango"
        print(f"{nombre:>11} | {total:7.2f}s | {r.get('ms', 0):7.0f}ms | "
              f"{r.get('consultas', 0):>9} | {rango_puntos:>12} | {como}")

    print("-" * 92)
    print(f"El rango más lento tardó {peor:.2f} s.")
    if peor > 15:
        print("Es mucho. Lo primero que hay que mirar es que la tabla tenga su "
              "índice por (tag, ts): docs/TENDENCIAS_HISTORICO.md, «Si va lento».")
    return 0


if __name__ == "__main__":
    sys.exit(main())
