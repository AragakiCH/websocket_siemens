#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probar_primer_arranque.py
=========================
Prueba el PRIMER ARRANQUE en un equipo nuevo con una base de datos recién
creada y VACÍA, contra un backend REAL, en un entorno aislado que se borra
al terminar.

    python tools/probar_primer_arranque.py

Con SQLite (por defecto) y, que es para lo que existe, contra PostgreSQL:

    $env:PSI_PRUEBAS_PG = "postgresql://postgres:TU_CLAVE@localhost:5432"
    python tools/probar_primer_arranque.py

(ver tools/_motor_pruebas.py)

QUÉ PASÓ (observación de planta, dic 2026)
------------------------------------------
Se creó una base en pgAdmin, se dio de alta en Psi Core («conectada») y al
crear la primera cuenta salió «HTTP 500», sin más. La base existía y
respondía, pero estaba vacía: no tenía la tabla `usuarios` ni ninguna otra,
y el alta de la cuenta hacía el INSERT igualmente.

QUÉ COMPRUEBA
-------------
  1. Con una base vacía, la pantalla de acceso dice «no hay cuentas» y un
     intento de ENTRAR se rechaza con un mensaje, no con un 500.
  2. Al crear la primera cuenta SE CREAN LAS TABLAS del HMI, la cuenta entra
     como Supervisor y se puede iniciar sesión con ella.
  3. Con eso ya funciona lo demás sobre esa base: más cuentas, recetas con
     sus elementos, registros y valores, reglas de alarma, la papelera y el
     historizador.
  4. Tras reiniciar el programa, todo sigue ahí.
  5. (Solo PostgreSQL) Si el usuario de la conexión NO puede crear tablas,
     el alta de la cuenta lo dice claro —un 409 con el arreglo— en vez de un
     500; y después de crear las tablas con la cuenta de administrador, el
     alta funciona.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _motor_pruebas as mp  # noqa: E402

PUERTO = 8094
BASE = f"http://127.0.0.1:{PUERTO}"
tmp = Path(tempfile.mkdtemp(prefix="arranque_"))
env = os.environ.copy()
env.update(
    PLC_AUTOSTART_PLCS="false", PLC_DISCOVERY_ENABLED="false",
    PLC_AI_ENABLED="false", PLC_DATOS_DIR=str(tmp / "datos"),
    PLC_MIGRAR_DATOS="false",
    PYTHONPATH=os.pathsep.join(
        x for x in (str(RAIZ), os.environ.get("PYTHONPATH", "")) if x),
    PYTHONWARNINGS="ignore")
env.pop("PLC_AUTH_REQUERIDA", None)

_abre = urllib.request.build_opener(urllib.request.ProxyHandler({}))
CLAVE = "Planta.2026.Segura!"
F = 0


def ck(d, c, x=""):
    global F
    print(("  OK    " if c else "  FALLA ") + d + (f"   → {x}" if x and not c else ""))
    if not c:
        F += 1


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


def parar(p: subprocess.Popen) -> None:
    p.terminate()
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()


def llamar(metodo, ruta, cuerpo=None, token=None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    r = urllib.request.Request(BASE + ruta, data=datos, method=metodo,
                               headers={"Content-Type": "application/json"})
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with _abre.open(r, timeout=90) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        txt = e.read().decode()
        try:
            return e.code, json.loads(txt)
        except Exception:  # noqa: BLE001
            return e.code, txt[:400]


def texto(r) -> str:
    """El mensaje de un error, venga como venga."""
    if isinstance(r, dict):
        return str(r.get("detail") or r.get("mensaje") or r)
    return str(r)


TABLAS = {"usuarios", "plc_prg", "alarmas_def", "alarmas", "recetas",
          "receta_elementos", "receta_registros", "receta_valores"}


def base_vacia(nombre: str) -> dict:
    """Una base que existe pero no tiene NADA dentro. Devuelve su conexión."""
    ruta = tmp / f"{nombre}.db"
    if mp.motor() == "sqlite":
        sqlite3.connect(ruta).close()
        return mp.conexion(ruta, "local")
    return asyncio.run(mp.crear_base_vacia(ruta))


def pruebas() -> None:
    motor = mp.motor()
    print(f"\nMotor: {motor}\n")
    con = base_vacia("nueva")
    proceso = arrancar()
    try:
        print("--- 1 · Una base recién creada, sin tablas ---")
        s, r = llamar("POST", "/db", {**con, "nombre": "HMI local"})
        ck("la conexión se da de alta (la base existe y responde)",
           s == 200 and r.get("ok"), f"{s} {texto(r)[:200]}")
        s, r = llamar("GET", "/db/local/tablas")
        ck("y no tiene ninguna tabla del HMI",
           s == 200 and not (TABLAS & set(r.get("tablas", []))), str(r)[:200])
        s, e = llamar("GET", "/auth/estado")
        ck("la pantalla de acceso dice que todavía no hay cuentas",
           s == 200 and e.get("hay_usuarios") is False, str(e)[:200])
        s, r = llamar("POST", "/auth/login", {"usuario": "nadie", "password": CLAVE})
        ck("intentar ENTRAR no revienta: se rechaza con un mensaje",
           s == 401 and "ninguna cuenta" in texto(r), f"{s} {texto(r)[:200]}")

        print("\n--- 2 · La primera cuenta crea las tablas ---")
        s, r = llamar("POST", "/auth/registro", {
            "usuario": "tallertecnico", "email": "taller@ejemplo.com",
            "password": CLAVE, "categoria": "Usuarios", "estado": "Activo"})
        ck("crear la primera cuenta funciona (antes: HTTP 500)",
           s == 200 and (r.get("usuario") or {}).get("usuario") == "tallertecnico"
           or s == 200 and r.get("ok"), f"{s} {texto(r)[:300]}")
        s, r = llamar("GET", "/auth/estado")
        ck("ya hay una cuenta", s == 200 and r.get("hay_usuarios") is True, str(r)[:160])
        s, r = llamar("POST", "/auth/login", {"usuario": "tallertecnico", "password": CLAVE})
        ck("se entra con ella", s == 200 and bool(r.get("token")), f"{s} {texto(r)[:200]}")
        tk = r.get("token") if isinstance(r, dict) else None
        ck("y es Supervisor, pidiera lo que pidiera (es la primera)",
           isinstance(r, dict) and (r.get("usuario") or {}).get("categoria") == "Supervisor",
           str(r)[:200])

        def api(m, ruta, cuerpo=None):
            return llamar(m, ruta, cuerpo, tk)

        s, r = api("GET", "/db/local/tablas")
        ck("las ocho tablas del HMI están creadas",
           s == 200 and TABLAS <= set(r.get("tablas", [])),
           str(sorted(TABLAS - set(r.get("tablas", [])))))
        s, r = llamar("POST", "/auth/registro", {
            "usuario": "tallertecnico", "password": CLAVE})
        ck("repetir el alta con el mismo nombre: «ya existe», no un 500",
           s in (401, 403, 409), f"{s} {texto(r)[:160]}")

        print("\n--- 3 · Lo demás funciona sobre esa base ---")
        s, r = api("POST", "/auth/usuarios", {
            "usuario": "operador1", "password": CLAVE, "categoria": "Usuarios"})
        ck("una segunda cuenta, desde la gestión de cuentas", s in (200, 201), f"{s} {texto(r)[:200]}")
        s, r = api("GET", "/auth/usuarios")
        nombres = sorted(u["usuario"] for u in (r.get("usuarios") or r if isinstance(r, (dict, list)) else [])
                         ) if s == 200 else []
        ck("la lista de cuentas las trae a las dos", nombres == ["operador1", "tallertecnico"], str(r)[:200])

        s, r = api("POST", "/crud/recetas", {"nombre": "Mezcla", "nombre_visible": "Mezcla", "numero": 1})
        rid = (r.get("fila") or {}).get("id") if isinstance(r, dict) else None
        ck("crear una receta", s in (200, 201) and isinstance(rid, int), f"{s} {texto(r)[:200]}")
        s, r = api("POST", "/crud/receta_elementos", {
            "receta_id": rid, "nombre": "agua", "nombre_visible": "Agua",
            "tag": "PLC_1|DB1.agua", "tipo_dato": "Real", "orden": 0})
        eid = (r.get("fila") or {}).get("id") if isinstance(r, dict) else None
        ck("…con un elemento y su tag", s in (200, 201) and isinstance(eid, int), f"{s} {texto(r)[:200]}")
        s, r = api("POST", "/crud/receta_registros", {
            "receta_id": rid, "nombre": "Pan", "nombre_visible": "Pan", "numero": 1})
        gid = (r.get("fila") or {}).get("id") if isinstance(r, dict) else None
        ck("…un registro", s in (200, 201) and isinstance(gid, int), f"{s} {texto(r)[:200]}")
        s, r = api("POST", "/crud/receta_valores", {
            "receta_registro_id": gid, "receta_elemento_id": eid, "valor_num": 12.5})
        ck("…y su valor", s in (200, 201), f"{s} {texto(r)[:200]}")
        s, r = api("PATCH", f"/crud/receta_elementos/{eid}", {"tag": "PLC_1|DB1.agua_fria"})
        ck("cambiarle el tag al elemento", s == 200, f"{s} {texto(r)[:200]}")
        s, r = api("GET", f"/crud/receta_elementos?receta_id={rid}")
        fila = (r.get("filas") or [{}])[0] if isinstance(r, dict) else {}
        ck("se lee de vuelta, con su fecha de modificación",
           s == 200 and fila.get("tag") == "PLC_1|DB1.agua_fria" and bool(fila.get("actualizado_en")),
           str(fila)[:240])

        s, r = api("POST", "/crud/alarmas_def", {
            "nombre": "Temp alta", "texto": "Temperatura alta", "clase": "Error",
            "tag": "PLC_1|DB1.temp", "comparador": ">", "valor_limite": 80, "activo": True})
        aid = (r.get("fila") or {}).get("id") if isinstance(r, dict) else None
        ck("crear una regla de alarma", s in (200, 201) and isinstance(aid, int), f"{s} {texto(r)[:200]}")
        s, r = api("DELETE", f"/crud/alarmas_def/{aid}")
        ck("eliminarla (va a la papelera)", s in (200, 204), f"{s} {texto(r)[:200]}")
        s, r = api("GET", "/crud/alarmas_def")
        ck("ya no sale entre las reglas en uso",
           s == 200 and not any(f.get("id") == aid for f in r.get("filas", [])), str(r)[:200])

        s, r = api("POST", "/historian", {
            "grupo_id": "linea1", "db_id": "local", "tabla": "plc_prg",
            "activo": False, "tags": ["PLC_1|DB1.temp"]})
        ck("dar de alta un grupo del historizador", s == 200 and r.get("ok"), f"{s} {texto(r)[:200]}")
        s, r = api("POST", "/historian/linea1/tendencia", {
            "tags": ["DB1.temp"], "puntos": 200,
            "desde": "2026-12-01T00:00:00Z", "hasta": "2026-12-02T00:00:00Z"})
        ck("pedir su tendencia con la tabla vacía: sin datos, pero sin error",
           s == 200 and isinstance(r.get("series"), list), f"{s} {texto(r)[:200]}")
        s, r = api("GET", "/crud/alarmas")
        ck("el historial de alarmas se puede leer (vacío)", s == 200, f"{s} {texto(r)[:200]}")

        print("\n--- 4 · Tras reiniciar el programa ---")
        parar(proceso)
        proceso = arrancar()
        s, r = llamar("GET", "/auth/estado")
        ck("sigue habiendo cuentas y la base responde",
           s == 200 and r.get("hay_usuarios") is True and (r.get("bd") or {}).get("conectado"),
           str(r)[:200])
        s, r = llamar("POST", "/auth/login", {"usuario": "tallertecnico", "password": CLAVE})
        tk = r.get("token") if isinstance(r, dict) else None
        ck("se entra con la misma cuenta", s == 200 and bool(tk), f"{s} {texto(r)[:160]}")
        s, r = api("GET", "/crud/recetas")
        ck("y la receta sigue ahí",
           s == 200 and [f["nombre"] for f in r.get("filas", [])] == ["Mezcla"], str(r)[:200])

        if motor == "postgresql":
            print("\n--- 5 · PostgreSQL: el usuario de la conexión NO puede crear tablas ---")
            sin_permiso(tk)
        else:
            print("\n(El caso del usuario sin permiso para crear tablas solo se prueba con "
                  "PostgreSQL: define PSI_PRUEBAS_PG.)")
    finally:
        parar(proceso)


def sin_permiso(tk: str) -> None:
    """Una segunda base vacía, con un usuario que entra pero no puede crear."""
    pg = mp._pg()
    con = asyncio.run(mp.crear_base_vacia(tmp / "restringida.db"))
    rol, clave_rol = f"psi_prueba_rol_{os.getpid()}", "Rol.De.Prueba.2026"
    asyncio.run(mp._administrar([
        f'DROP ROLE IF EXISTS "{rol}"',
        f"CREATE ROLE \"{rol}\" LOGIN PASSWORD '{clave_rol}'",
    ]))

    async def quitar_permiso() -> None:
        import asyncpg
        c = await asyncpg.connect(host=pg["host"], port=pg["puerto"], user=pg["usuario"],
                                  password=pg["password"], database=con["base_datos"])
        await c.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        await c.close()

    asyncio.run(quitar_permiso())
    try:
        s, r = llamar("POST", "/db", {**con, "db_id": "restringida", "usuario": rol,
                                      "password": clave_rol}, tk)
        ck("la conexión con ese usuario se da de alta", s == 200 and r.get("ok"), f"{s} {texto(r)[:200]}")
        s, r = llamar("POST", "/auth/registro", {
            "usuario": "alli", "password": CLAVE, "categoria": "Usuarios",
            "db_id": "restringida"}, tk)
        msj = texto(r)
        ck("crear una cuenta allí NO da un 500: dice que faltan las tablas y el permiso",
           s == 409 and "no tiene las tablas" in msj and "permiso" in msj, f"{s} {msj[:300]}")
        ck("…y dice cómo arreglarlo", "administrador" in msj and "Bases de datos" in msj, msj[:300])
        s, r = llamar("POST", "/db/restringida/esquema/admin", {
            "admin_usuario": pg["usuario"], "admin_password": pg["password"]}, tk)
        ck("con la cuenta de administrador se crean las tablas",
           s == 200 and TABLAS <= set(llamar("GET", "/db/restringida/tablas", None, tk)[1].get("tablas", [])),
           f"{s} {texto(r)[:300]}")
        s, r = llamar("POST", "/auth/registro", {
            "usuario": "alli", "password": CLAVE, "categoria": "Usuarios",
            "db_id": "restringida"}, tk)
        ck("y entonces la cuenta sí se crea, con el usuario restringido",
           s in (200, 201), f"{s} {texto(r)[:300]}")
    finally:
        llamar("DELETE", "/db/restringida", None, tk)
        asyncio.run(mp.borrar_bases())
        asyncio.run(mp._administrar([f'DROP ROLE IF EXISTS "{rol}"']))


def main() -> int:
    try:
        pruebas()
    finally:
        mp.borrar_bases_sync()
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\nFALLOS: {F}")
    return 1 if F else 0


if __name__ == "__main__":
    sys.exit(main())
