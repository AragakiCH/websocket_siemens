#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probar_importar_proyecto.py
===========================
Prueba dos cosas que se rompían al exportar un proyecto e importarlo —las
CONSTANTES de los faceplates y las CONEXIONES de los flujos—, contra un
backend REAL, en un entorno aislado que se borra al terminar.

    python tools/probar_importar_proyecto.py

(Con `PSI_PRUEBAS_PG` corre contra PostgreSQL; ver tools/_motor_pruebas.py.)

QUÉ PASÓ (observaciones de planta, dic 2026)
--------------------------------------------
Un botón «Abrir un faceplate» tenía en sus «tags de esta ventana» valores
constantes: un texto para el título y números para los límites. Tras
importar el proyecto, esos parámetros salían como
`constante|k8d82d12075 (no disponible)`.

La causa: en un equipo que ya tiene el proyecto original, el id de cada
constante está ocupado (por la del faceplate ORIGINAL), así que la importada
nace con un id nuevo. Ese cambio se aplicaba a los enlaces `variableId` de
los widgets, pero no a los mapas `params` —que es justo donde se usan las
constantes—, y el parámetro se quedaba con el id del fichero.

QUÉ COMPRUEBA
-------------
  1. El proyecto exportado lleva las constantes de sus faceplates.
  2. Importado en el MISMO equipo (ids ocupados): cada parámetro del botón y
     del widget Faceplate apunta a una constante que existe, que es del
     faceplate IMPORTADO, y que vale lo mismo (el texto y el número).
  3. Los enlaces que no son constantes (un tag de PLC) no se tocan.
  4. Importar otra vez sigue saliendo bien (otra copia, otras constantes).
  5. Las constantes del proyecto original no se han tocado.

Y LAS CONEXIONES DE LOS FLUJOS
------------------------------
Cada importación creaba una conexión más a la misma base (`local_importada`,
`_2`… `_7`), todas sin contraseña, y los grupos del historizador quedaban
apuntando a una que no conecta («No se pudo conectar. El detalle técnico de
abajo…», sin ningún detalle debajo).

  6. Importar dos veces no crea dos conexiones a la misma base.
  7. Si aquí ya hay una conexión que lleva a esa base, se usa esa; y los
     grupos que una importación anterior dejó en la conexión sin contraseña
     pasan a ella.
  8. El aviso de «no se pudo conectar», cuando el fallo no se sabe
     clasificar, lleva dentro el mensaje del driver.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _motor_pruebas as mp  # noqa: E402

PUERTO = 8093
BASE = f"http://127.0.0.1:{PUERTO}"
tmp = Path(tempfile.mkdtemp(prefix="faceplates_"))
env = os.environ.copy()
env.update(
    PLC_AUTOSTART_PLCS="false", PLC_DISCOVERY_ENABLED="false",
    PLC_AI_ENABLED="false", PLC_DATOS_DIR=str(tmp / "datos"),
    PLC_MIGRAR_DATOS="false",
    PYTHONPATH=os.pathsep.join(
        x for x in (str(RAIZ), os.environ.get("PYTHONPATH", "")) if x),
    PYTHONWARNINGS="ignore")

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


def pruebas() -> None:
    print(f"\nMotor: {mp.motor()}\n")
    llamar("POST", "/db/provision", mp.provision(tmp / "d.db"))
    llamar("POST", "/db", mp.conexion(tmp / "d.db", "local"))
    llamar("POST", "/auth/registro", {"usuario": "hugo", "password": CLAVE})
    s, r = llamar("POST", "/auth/login", {"usuario": "hugo", "password": CLAVE})
    assert s == 200, (s, r)
    tk = r["token"]

    def api(m, ruta, cuerpo=None):
        return llamar(m, ruta, cuerpo, tk)

    # ── El proyecto: una pantalla normal y un TIPO de faceplate ───────────
    api("POST", "/proyectos", {"proyecto_id": "sdf", "nombre": "SDF"})
    pant = api("GET", "/pantallas?proyecto=sdf")[1]["pantallas"][0]["project_id"]
    s, r = api("POST", "/pantallas", {"project_id": "sdf_fp_pid", "nombre": "faceplate_pid",
                                      "proyecto": "sdf"})
    assert s in (200, 201), (s, r)
    fp = "sdf_fp_pid"
    parametros = [{"id": "p_titulo", "nombre": "TITULO", "tipo": "string"},
                  {"id": "p_min", "nombre": "#2_MIN_VALUE", "tipo": "double"},
                  {"id": "p_max", "nombre": "#2_MAX_VALUE", "tipo": "double"},
                  {"id": "p_sp", "nombre": "#1_SP", "tipo": "double"}]
    s, r = api("PUT", f"/pantallas/{fp}", {
        "widgets": [{"id": "t1", "kind": "text", "name": "Titulo", "x": 0, "y": 0,
                     "width": 100, "height": 30, "text": "", "style": {}, "visible": True,
                     "enabled": True, "variableId": "param:p_titulo", "vista": ""}],
        "forzar": True, "faceplate": {"es_tipo": True, "parametros": parametros}})
    assert s == 200, (s, r)

    def constante(nombre, tipo, valor):
        s, r = api("POST", "/constantes", {"faceplate": fp, "nombre": nombre,
                                           "tipo": tipo, "valor": valor})
        assert s == 200, (s, r)
        return r["constante"]["id"]

    c_titulo = constante("Título L3", "string", "CONTROLADOR PID L3")
    c_min = constante("Mínimo", "double", 0.5)
    c_max = constante("Máximo", "double", 150)
    enlaces = {"p_titulo": f"constante|{c_titulo}", "p_min": f"constante|{c_min}",
               "p_max": f"constante|{c_max}", "p_sp": "192.168.0.2|LAZOSL34.N227.:2"}
    widgets = [
        {"id": "b1", "kind": "button", "name": "Botón 74", "x": 10, "y": 10, "width": 80,
         "height": 30, "text": "PID", "style": {}, "visible": True, "enabled": True,
         "variableId": None, "vista": "",
         "config": {"accion": {"tipo": "abrir-faceplate", "faceplate": fp,
                               "titulo": "CONTROLADOR PID L3", "params": dict(enlaces)}}},
        {"id": "f1", "kind": "custom:faceplate", "name": "Faceplate", "x": 10, "y": 60,
         "width": 200, "height": 100, "text": "", "style": {}, "visible": True,
         "enabled": True, "variableId": None, "vista": "",
         "config": {"tipo": fp, "params": dict(enlaces), "ajuste": "ajustar"}},
    ]
    s, r = api("PUT", f"/pantallas/{pant}", {"widgets": widgets, "forzar": True})
    assert s == 200, (s, r)

    def constantes_de(faceplate: str) -> dict:
        return {c["id"]: c for c in api("GET", f"/constantes?faceplate={faceplate}")[1]["constantes"]}

    originales = constantes_de(fp)

    print("--- 1 · Exportar ---")
    s, doc = api("GET", "/proyectos/sdf/exportar")
    ids_exportados = {c["id"] for c in doc.get("constantes") or []}
    ck("el proyecto exportado lleva las tres constantes del faceplate",
       s == 200 and ids_exportados == {c_titulo, c_min, c_max}, str(doc.get("constantes"))[:300])

    def revisar(imp: dict, etiqueta: str) -> None:
        nuevas = [p for p in imp["pantallas"]]
        docs = {pid: api("GET", f"/pantallas/{pid}")[1] for pid in nuevas}
        # La pantalla que es tipo de faceplate, y la que tiene el botón.
        fp_nuevo = next(pid for pid, d in docs.items()
                        if ((d.get("pantalla") or d).get("faceplate") or {}).get("es_tipo"))
        principal = next(pid for pid in nuevas if pid != fp_nuevo)
        ws = {w["id"]: w for w in (docs[principal].get("pantalla") or docs[principal])["widgets"]}
        suyas = constantes_de(fp_nuevo)
        ck(f"{etiqueta}: el faceplate importado tiene sus tres constantes, con sus valores",
           sorted((c["nombre"], c["tipo"], c["valor"]) for c in suyas.values())
           == sorted((c["nombre"], c["tipo"], c["valor"]) for c in originales.values()),
           str(list(suyas.values()))[:300])
        ck(f"{etiqueta}: son OTRAS constantes (el id del fichero estaba ocupado aquí)",
           not (set(suyas) & set(originales)), str(sorted(suyas)))
        for wid, donde in (("b1", "el botón «Abrir un faceplate»"), ("f1", "el widget Faceplate")):
            cfg = ws[wid]["config"]
            params = (cfg.get("accion") or cfg)["params"]
            apuntado = (cfg.get("accion") or {}).get("faceplate") or cfg.get("tipo")
            ck(f"{etiqueta}: {donde} abre el faceplate importado", apuntado == fp_nuevo, str(apuntado))
            for pid, nombre, valor in (("p_titulo", "Título L3", "CONTROLADOR PID L3"),
                                       ("p_min", "Mínimo", 0.5), ("p_max", "Máximo", 150)):
                cid = str(params.get(pid, "")).replace("constante|", "")
                c = suyas.get(cid)
                ck(f"{etiqueta}: en {donde}, «{nombre}» apunta a una constante de ESTE faceplate "
                   f"y vale {valor!r}",
                   c is not None and c["nombre"] == nombre and c["valor"] == valor,
                   f"{params.get(pid)} → {c}")
            ck(f"{etiqueta}: en {donde}, el tag de PLC no se ha tocado",
               params.get("p_sp") == "192.168.0.2|LAZOSL34.N227.:2", str(params.get("p_sp")))

    print("\n--- 2 · Importar en el mismo equipo (los ids están ocupados) ---")
    s, imp = api("POST", "/proyectos/importar", doc)
    ck("la importación termina bien y se llama «SDF (importado)»",
       s == 200 and imp.get("nombre") == "SDF (importado)", f"{s} {str(imp)[:200]}")
    ck("dice cuántas constantes creó y cuáles cambiaron de id",
       len(imp.get("constantes_importadas") or []) == 3
       and set(imp.get("constantes_renombradas") or {}) == {c_titulo, c_min, c_max},
       f"{imp.get('constantes_importadas')} {imp.get('constantes_renombradas')}")
    revisar(imp, "1.ª importación")

    print("\n--- 3 · Importar otra vez ---")
    s, imp2 = api("POST", "/proyectos/importar", doc)
    ck("otra copia: «SDF (importado 2)»", s == 200 and "importado" in str(imp2.get("nombre")),
       f"{s} {str(imp2)[:200]}")
    revisar(imp2, "2.ª importación")

    print("\n--- 4 · El proyecto original ---")
    ck("sus constantes siguen siendo las mismas", constantes_de(fp) == originales)
    orig = api("GET", f"/pantallas/{pant}")[1]
    ws = {w["id"]: w for w in (orig.get("pantalla") or orig)["widgets"]}
    ck("y su botón sigue apuntando a ellas",
       ws["b1"]["config"]["accion"]["params"] == enlaces, str(ws["b1"]["config"]["accion"]["params"]))

    print("\n--- 5 · Exportar la copia importada e importarla (lo que se hace en planta) ---")
    s, doc2 = api("GET", f"/proyectos/{imp['proyecto_id']}/exportar")
    ck("la copia exporta sus propias constantes", s == 200 and len(doc2.get("constantes") or []) == 3,
       str(doc2.get("constantes"))[:200])
    s, imp3 = api("POST", "/proyectos/importar", doc2)
    ck("y se importa bien", s == 200, f"{s} {str(imp3)[:200]}")
    revisar(imp3, "copia de la copia")

    flujos(api, doc)


def flujos(api, doc: dict) -> None:
    """Las conexiones y los grupos del historizador que trae el proyecto."""
    import copy

    def conexiones() -> dict:
        r = api("GET", "/db")[1]
        return {c["db_id"]: c for c in (r if isinstance(r, list) else r["conexiones"])}

    def grupo(gid: str) -> dict:
        return next(g for g in api("GET", "/historian")[1]["grupos"] if g["grupo_id"] == gid)

    # Otra base (la «de planta»), que este equipo todavía NO tiene dada de
    # alta. En el fichero se llama `local`, como la de aquí, pero es otra.
    ruta_b = tmp / "planta.db"
    llamar("POST", "/db/provision", mp.provision(ruta_b))
    con_b = mp.conexion(ruta_b, "local")
    de_fichero = {k: v for k, v in con_b.items() if k != "password"}
    de_fichero["nombre"] = "planta"
    doc = copy.deepcopy(doc)
    doc["flujos"] = {"conexiones": [de_fichero], "consultas": [],
                     "grupos": [{"grupo_id": "g_l4", "db_id": "local", "tabla": "plc_prg",
                                 "tags": ["192.168.0.2|DB1.temp"], "nombre": "L4"}]}

    print("\n--- 6 · Las conexiones de los flujos: importar dos veces ---")
    s, r1 = api("POST", "/proyectos/importar", doc)
    ck("1.ª vez: la base del fichero entra como «local_importada» (aquí «local» es otra)",
       s == 200 and r1.get("conexiones_nuevas") == ["local_importada"]
       and r1.get("conexiones_renombradas") == {"local": "local_importada"},
       f"{s} {r1.get('conexiones_nuevas')} {r1.get('conexiones_renombradas')}")
    ck("y el grupo del historizador apunta a ella", grupo("g_l4")["db_id"] == "local_importada",
       grupo("g_l4")["db_id"])
    s, r2 = api("POST", "/proyectos/importar", doc)
    ck("2.ª vez: NO nace «local_importada_2»; se usa la que ya lleva a esa base",
       s == 200 and r2.get("conexiones_nuevas") == []
       and "local_importada_2" not in conexiones()
       and r2.get("conexiones_renombradas") == {"local": "local_importada"},
       f"{r2.get('conexiones_nuevas')} {sorted(conexiones())}")

    print("\n--- 7 · Aquí ya hay una conexión buena a esa base ---")
    s, r = api("POST", "/db", {**con_b, "db_id": "planta_b", "nombre": "Planta"})
    assert s == 200 and r.get("ok"), (s, r)
    s, r3 = api("POST", "/proyectos/importar", doc)
    ck("el fichero se enlaza a la conexión buena, no a la importada sin contraseña",
       s == 200 and r3.get("conexiones_renombradas") == {"local": "planta_b"}
       and r3.get("conexiones_nuevas") == [],
       f"{r3.get('conexiones_renombradas')} {r3.get('conexiones_nuevas')}")
    ck("el grupo que quedó en la conexión sin contraseña pasa a la buena, y se dice",
       grupo("g_l4")["db_id"] == "planta_b"
       and r3.get("grupos_historian_reapuntados") == [
           {"grupo_id": "g_l4", "de": "local_importada", "a": "planta_b"}],
       f"{grupo('g_l4')['db_id']} {r3.get('grupos_historian_reapuntados')}")
    ck("no se ha creado ninguna conexión más",
       sorted(conexiones()) == ["local", "local_importada", "planta_b"], str(sorted(conexiones())))
    ck("y la conexión principal de aquí no se ha tocado",
       conexiones()["local"]["base_datos"] == mp.conexion(tmp / "d.db", "local")["base_datos"])

    print("\n--- 8 · El aviso de «no se pudo conectar» ---")
    from app.core.db_manager import _linea_de_diagnostico
    sin_clasificar = {"codigo": "desconocido", "titulo": "No se pudo conectar",
                      "sugerencia": "El detalle técnico de abajo es el mensaje literal del driver.",
                      "detalle": "OSError: Multiple exceptions:\n [Errno 111] Connect call failed"}
    linea = _linea_de_diagnostico(sin_clasificar)
    ck("si el fallo no se sabe clasificar, la línea LLEVA el mensaje del driver",
       "Connect call failed" in linea and "de abajo" not in linea, linea)
    clasificado = {"codigo": "credenciales", "titulo": "El servidor rechazó el usuario 'x'",
                   "sugerencia": "Revisa la contraseña.", "detalle": "InvalidPasswordError"}
    ck("si se sabe qué es, dice qué pasa y qué hacer, como antes",
       _linea_de_diagnostico(clasificado) == "El servidor rechazó el usuario 'x'. Revisa la contraseña.",
       _linea_de_diagnostico(clasificado))


def main() -> int:
    proceso = arrancar()
    try:
        pruebas()
    finally:
        proceso.terminate()
        try:
            proceso.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proceso.kill()
        mp.borrar_bases_sync()
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\nFALLOS: {F}")
    return 1 if F else 0


if __name__ == "__main__":
    sys.exit(main())
