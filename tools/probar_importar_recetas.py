#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Prueba lo que pasa con las RECETAS y con el ESQUEMA de la base al importar
un proyecto, contra una base SQLite de verdad.

    python tools/probar_importar_recetas.py

QUÉ COMPRUEBA
-------------
Las dos cosas que se rompían al llevar un proyecto a otro equipo
(observaciones de planta, dic 2026):

  1. LAS RECETAS DE LOS WIDGETS. Un «Campo de receta» guarda el NÚMERO de su
     receta y de su elemento. Al importar, las filas entran renumeradas, así
     que sin reescribir los widgets cada campo amanecía enlazado a la receta
     que casualmente tuviera su número viejo: el proyecto se importaba «bien»
     y enseñaba otra receta. Aquí se importa en una base que YA tiene
     recetas (para que los números no coincidan) y se comprueba, por nombre,
     que cada widget sigue apuntando a la suya.

       · se va siempre por id, nunca por el nombre que guarda el widget (que
         puede ser el de antes de renombrar la receta);
       · reimportar no duplica nada y vuelve a enlazar a lo mismo;
       · lo que apuntaba a una receta que el fichero no trae se deja SIN
         receta, en vez de enlazado a otra;
       · de un fichero con varias bases, las recetas salen solo de la que
         usan los widgets: no se cuelan las de una base antigua;
       · se avisa de los elementos que ya había aquí y el fichero no trae.

  2. LA COLUMNA DE LA PAPELERA. `alarmas_def.eliminado_en` no existe en una
     base creada con una versión anterior, y el usuario con el que el HMI se
     conecta no puede añadirla. Se comprueba que la importación la añade
     cuando puede, que dice qué falta cuando no, y que el camino de la
     cuenta de Windows del servidor (SQL Server) se intenta una vez y deja
     la papelera funcionando sin que nadie escriba una sentencia SQL.

POR QUÉ NO LEVANTA UVICORN
--------------------------
Igual que `probar_alarmas.py`: lo que se prueba es la lógica de importar,
no los endpoints. La parte de SQL Server (entrar con la cuenta de Windows)
no se puede probar sin un SQL Server: se sustituye por un doble que hace lo
mismo que haría la cuenta de administrador, y lo que se comprueba es que se
la llama cuando toca y que lo que viene después funciona.

NO TOCA NADA TUYO
-----------------
Base SQLite en una carpeta temporal y `PLC_DATOS_DIR` propio.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
# Contra qué motor se prueba: SQLite por defecto, o el PostgreSQL de
# `PSI_PRUEBAS_PG` (ver tools/_motor_pruebas.py).
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _motor_pruebas as mp  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="importar_"))
os.environ["PLC_DATOS_DIR"] = str(TMP / "datos")
os.environ["PLC_MIGRAR_DATOS"] = "false"
os.environ["PLC_AI_ENABLED"] = "false"
os.environ["PLC_DISCOVERY_ENABLED"] = "false"

from app.api.intercambio import (                     # noqa: E402
    elegir_base_recetas,
    importar_datos_bd,
    referencias_receta,
    remapear_recetas,
    remapear_tags_de_filas,
)
from app.config.settings import get_settings          # noqa: E402
from app.core.crud_manager import CrudManager, ErrorPapelera   # noqa: E402
from app.core.db_manager import DbManager             # noqa: E402
from app.db.migraciones import asegurar_columnas_hmi  # noqa: E402
from app.db.provision import provisionar              # noqa: E402

# Aquí se provocan a propósito los avisos de «faltan columnas»: que no
# ensucien la salida, que lo que importa son los OK / FALLA.
logging.getLogger("db_manager").setLevel(logging.ERROR)
logging.getLogger("intercambio").setLevel(logging.ERROR)

FALLOS = 0


def ck(desc: str, cond: bool, extra: str = "") -> None:
    global FALLOS
    print(("  OK    " if cond else "  FALLA ") + desc + (f"   {extra}" if extra else ""))
    if not cond:
        FALLOS += 1


# ── El «fichero»: lo que traería un proyecto exportado ────────────────────
#
# Dos recetas con ids altos (10 y 11), como en un equipo que lleva tiempo
# trabajando. La 10 se llamaba «R_VIEJA» cuando se eligió en los widgets y
# hoy se llama «LAZOS»: el widget guarda el nombre viejo.
def tablas_del_proyecto() -> dict:
    return {
        "recetas": [
            {"id": 10, "nombre": "LAZOS", "nombre_visible": "LAZOS", "numero": 1},
            {"id": 11, "nombre": "NOMINALES", "nombre_visible": "NOMINALES", "numero": 2},
        ],
        "receta_elementos": [
            {"id": 50, "receta_id": 10, "nombre": "temp_SP", "nombre_visible": "temp_SP",
             "tag": "PLC_A|DB1.sp", "orden": 0},
            {"id": 51, "receta_id": 10, "nombre": "temp_HH", "nombre_visible": "temp_HH",
             "tag": "PLC_A|DB1.hh", "orden": 1},
            {"id": 60, "receta_id": 11, "nombre": "vel", "nombre_visible": "vel",
             "tag": "PLC_A|DB2.vel", "orden": 0},
        ],
        "receta_registros": [
            {"id": 7, "receta_id": 10, "nombre": "PRODUCTO_A", "nombre_visible": "PRODUCTO_A",
             "numero": 1},
        ],
        "receta_valores": [
            {"id": 3, "receta_registro_id": 7, "receta_elemento_id": 50, "valor_num": 81.5},
        ],
        "alarmas_def": [
            {"id": 4, "nombre": "Puerta", "texto": "Puerta abierta", "clase": "Error",
             "tag": "PLC_A|DB1.puerta", "comparador": "bit", "bit_disparo": 0, "activo": 1},
        ],
    }


def widgets_del_proyecto() -> list:
    return [
        {"id": "w1", "kind": "custom:receta-campo",
         "receta": {"habilitada": True, "id": 10, "nombre": "R_VIEJA"},
         "variableId": "receta:10:50"},
        {"id": "w2", "kind": "custom:receta-campo",
         "receta": {"habilitada": True, "id": 10, "nombre": "R_VIEJA"},
         "variableId": "receta:10:51"},
        {"id": "w3", "kind": "custom:receta-nueva",
         "receta": {"habilitada": True, "id": 11, "nombre": "NOMINALES"}},
        # Una variable con nombre, dentro de `config`: el enlace no siempre
        # está en `variableId`.
        {"id": "w4", "kind": "custom:tabla", "receta": {"habilitada": False, "id": None, "nombre": ""},
         "config": {"series": [{"variableId": "receta:11:60"}]}},
        # Roto en origen: la receta 99 se borró y el widget se quedó con ella.
        {"id": "w5", "kind": "custom:receta-campo",
         "receta": {"habilitada": True, "id": 99, "nombre": "BORRADA"},
         "variableId": "receta:99:990"},
        {"id": "w6", "kind": "text", "text": "receta:10:50 no es un enlace si lleva más texto",
         "variableId": "PLC_A|DB1.sp"},
    ]


async def main() -> int:
    print(f"\nBase de pruebas: {TMP}\n")
    ruta_db = str(TMP / "hmi.db")
    r = await provisionar(**mp.provision(ruta_db))
    ck("se crea el esquema HMI en SQLite", bool(r.get("ok")))

    settings = get_settings()
    db = DbManager()
    await db.start()
    await db.alta_conexion(**mp.conexion(ruta_db, "test"))
    crud = CrudManager(db, settings)

    async def sql(db_id: str, sentencia: str, parametros: dict = None) -> None:
        """Escribe directamente en la base, sin pasar por el CRUD."""
        await (await db._driver_de(db_id))._ejecutar_interno(sentencia, parametros or {})

    async def leer(db_id: str, sentencia: str) -> list:
        return [tuple(f) for f in await (await db._driver_de(db_id)).leer_crudo(sentencia)]

    async def filas(recurso: str) -> list:
        return (await crud.listar(recurso, "test", {}, None, None, "id", False,
                                  500, 0))["filas"]

    # ── 0 · Lo que hay AQUÍ antes de importar ─────────────────────────────
    # Tres recetas propias: ocupan los ids 1-3, así que nada de lo que
    # venga del fichero puede conservar su número.
    for i in range(3):
        rid = (await crud.crear("recetas", {
            "nombre": f"DE AQUI {i + 1}", "nombre_visible": f"DE AQUI {i + 1}",
            "numero": 900 + i}, db_id="test"))["id"]
        await crud.crear("receta_elementos", {
            "receta_id": rid, "nombre": "x", "nombre_visible": "x",
            "orden": 0}, db_id="test")

    # ── 1 · Piezas sueltas ────────────────────────────────────────────────
    print("--- Qué recetas usan los widgets ---")
    widgets = widgets_del_proyecto()
    ids, pares = referencias_receta(widgets)
    ck("se encuentran las recetas de los widgets (`receta.id`)", ids == {10, 11, 99}, str(ids))
    ck("y los enlaces `receta:r:e`, estén donde estén",
       pares == {(10, 50), (10, 51), (11, 60), (99, 990)}, str(pares))

    print("\n--- De qué base del fichero son ---")
    actual = tablas_del_proyecto()
    vieja = {
        # Una copia antigua, con OTROS números para los mismos nombres, una
        # receta que ya no existe y un elemento que se quitó después.
        "recetas": [{"id": 1, "nombre": "LAZOS", "nombre_visible": "LAZOS", "numero": 1},
                    {"id": 2, "nombre": "OBSOLETA", "nombre_visible": "OBSOLETA", "numero": 9}],
        "receta_elementos": [
            {"id": 1, "receta_id": 1, "nombre": "temp_SP", "nombre_visible": "temp_SP",
             "tag": "PLC_A|DB1.sp_viejo", "orden": 0},
            {"id": 2, "receta_id": 1, "nombre": "quitado_despues", "nombre_visible": "q",
             "tag": "PLC_A|DB1.q", "orden": 1},
            {"id": 3, "receta_id": 2, "nombre": "o", "nombre_visible": "o", "tag": "", "orden": 0}],
        "alarmas_def": [{"id": 1, "nombre": "Solo en la vieja", "texto": "t", "clase": "Error",
                         "tag": "PLC_A|DB9.x", "comparador": "bit", "bit_disparo": 0,
                         "activo": 1}],
    }
    ck("una sola base con recetas: es esa",
       elegir_base_recetas({"local": actual}, "local", "", (ids, pares)) == "local")
    ck("dos bases: la que EXPLICA los ids de los widgets, aunque no sea la principal",
       elegir_base_recetas({"vieja": vieja, "actual": actual}, "vieja", "",
                           (ids, pares)) == "actual")
    ck("a igualdad, la que dijo la vista al exportar (`db_recetas`)",
       elegir_base_recetas({"a": actual, "b": actual}, "a", "b", (ids, pares)) == "b")
    ck("y si no dijo nada, la principal",
       elegir_base_recetas({"a": actual, "b": actual}, "b", "", (ids, pares)) == "b")
    ck("varias bases y ningún widget las usa: no hay nada que elegir",
       elegir_base_recetas({"a": actual, "b": vieja}, "a", "", (set(), set())) == "")
    ck("ninguna base trae recetas: nada",
       elegir_base_recetas({"a": {"alarmas_def": []}}, "a", "", (ids, pares)) == "")

    print("\n--- El PLC cambió de id al importar ---")
    movidas = remapear_tags_de_filas(actual, {"PLC_A": "PLC_A_2"})
    ck("los tags de los elementos de receta siguen al PLC nuevo",
       movidas["receta_elementos"][0]["tag"] == "PLC_A_2|DB1.sp")
    ck("y los de las reglas de alarma",
       movidas["alarmas_def"][0]["tag"] == "PLC_A_2|DB1.puerta")
    ck("el fichero no se toca", actual["receta_elementos"][0]["tag"] == "PLC_A|DB1.sp")
    ck("sin cambios de PLC no se copia nada", remapear_tags_de_filas(actual, {}) is actual)

    # ── 2 · Importar en una base que ya tiene recetas ─────────────────────
    print("\n--- Importar: las filas entran renumeradas ---")
    datos = {"db_id": "local", "bases": {"local": actual}}
    r = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None)
    ck("la importación termina bien", bool(r.get("ok")), str(r.get("mensaje")))
    info = r["recetas"]
    ck("dice de qué base tomó las recetas", info["base"] == "local")
    ck("la receta 10 del fichero ya no es la 10 aquí",
       info["mapa_recetas"].get(10) not in (None, 10), str(info["mapa_recetas"]))
    ck("y nombra las recetas de aquí que el fichero no trae (sin tocarlas)",
       info["solo_aqui"] == ["DE AQUI 1", "DE AQUI 2", "DE AQUI 3"], str(info["solo_aqui"]))
    aqui_r = {x["id"]: x["nombre"] for x in await filas("recetas")}
    aqui_e = {x["id"]: (x["receta_id"], x["nombre"], x["tag"])
              for x in await filas("receta_elementos")}
    ck("las recetas de aquí siguen estando (no se pisa nada)",
       sum(1 for n in aqui_r.values() if n.startswith("DE AQUI")) == 3)
    ck("el Data record y su valor entraron con su receta",
       [x["nombre"] for x in await filas("receta_registros")] == ["PRODUCTO_A"]
       and len(await filas("receta_valores")) == 1)

    print("\n--- Los widgets, con los ids de aquí ---")
    cuenta: dict = {}
    nuevos = remapear_recetas(widgets, info, cuenta)
    por_id = {w["id"]: w for w in nuevos}

    def receta_de(w: dict) -> str:
        return aqui_r.get((w.get("receta") or {}).get("id"), "?")

    def elemento_de(enlace: str) -> tuple:
        _, r_, e_ = enlace.split(":")
        fila = aqui_e.get(int(e_), (None, "?", "?"))
        return aqui_r.get(int(r_), "?"), fila[1], fila[2], fila[0] == int(r_)

    ck("w1 apunta a la receta LAZOS de aquí", receta_de(por_id["w1"]) == "LAZOS")
    ck("y a SU elemento, que es de esa receta y trae su tag",
       elemento_de(por_id["w1"]["variableId"]) == ("LAZOS", "temp_SP", "PLC_A|DB1.sp", True),
       str(elemento_de(por_id["w1"]["variableId"])))
    ck("w2, al otro elemento de la misma receta",
       elemento_de(por_id["w2"]["variableId"])[:2] == ("LAZOS", "temp_HH"))
    ck("el nombre viejo que guardaba el widget se cambia por el de hoy",
       por_id["w1"]["receta"]["nombre"] == "LAZOS", por_id["w1"]["receta"]["nombre"])
    ck("un botón de receta (sin enlace, solo `receta.id`) también",
       receta_de(por_id["w3"]) == "NOMINALES")
    ck("un enlace dentro de `config` también",
       elemento_de(por_id["w4"]["config"]["series"][0]["variableId"])[:2] == ("NOMINALES", "vel"))
    ck("lo que apuntaba a una receta que el fichero no trae queda SIN receta",
       por_id["w5"]["receta"]["id"] is None and por_id["w5"]["variableId"] == "")
    ck("un texto que solo se parece a un enlace no se toca",
       por_id["w6"] == widgets[5])
    ck("la lista original no se modifica", widgets[0]["variableId"] == "receta:10:50")
    ck("la cuenta dice lo que pasó",
       cuenta == {"recetas": 3, "enlaces": 3, "sin_destino": 2}, str(cuenta))

    print("\n--- Reimportar: no duplica y enlaza a lo mismo ---")
    r2 = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None)
    ck("no se crea ninguna fila nueva", r2["totales"]["insertadas"] == 0, str(r2["totales"]))
    ck("los ids de aquí son los mismos que la primera vez",
       r2["recetas"]["mapa_recetas"] == info["mapa_recetas"]
       and r2["recetas"]["mapa_elementos"] == info["mapa_elementos"])

    print("\n--- Lo que ya había aquí y el fichero no trae ---")
    await crud.crear("receta_elementos", {
        "receta_id": info["mapa_recetas"][10], "nombre": "solo_aqui",
        "nombre_visible": "solo_aqui", "orden": 9}, db_id="test")
    r3 = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None)
    sob = r3["recetas"]["sobrantes"]
    ck("se avisa del elemento de más (y no se toca)",
       sob == [{"receta": "LAZOS", "elementos": ["solo_aqui"]}], str(sob))
    ck("sigue estando en la base",
       any(x["nombre"] == "solo_aqui" for x in await filas("receta_elementos")))

    print("\n--- Las recetas que ya existen se ponen como vienen en el proyecto ---")
    # Lo que pasó en planta (dic 2026): las recetas ya estaban aquí, pero de
    # antes de asignarles los tags en el equipo de diseño. Al importar el
    # proyecto «ya existían» y se quedaban sin tag.
    e_sp = info["mapa_elementos"][50]
    await sql("test", "UPDATE receta_elementos SET tag = NULL WHERE id = :id", {"id": e_sp})
    await sql("test", "UPDATE receta_valores SET valor_num = 99.9")   # lo ajustó un operador
    # Un fichero SIN fecha de modificación no dice cuál es más nuevo: no toca.
    r3a = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None)
    ck("si el proyecto no dice cuándo se modificó el elemento, no se toca (y se cuenta)",
       next(x["tag"] for x in await filas("receta_elementos") if x["id"] == e_sp) in (None, "")
       and r3a["totales"].get("actualizadas") == 0 and r3a["totales"].get("distintas", 0) >= 1,
       str(r3a["totales"]))
    # El de verdad sí la trae: en el equipo de diseño el tag se asignó DESPUÉS.
    import copy
    datos_sin_fecha = datos
    datos = copy.deepcopy(datos)
    for e in datos["bases"]["local"]["receta_elementos"]:
        e["actualizado_en"] = "2030-01-01T10:00:00+00:00"
    r3b = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None)
    por = {t["tabla"]: t for t in r3b["tablas"]}
    tag_ahora = next(x["tag"] for x in await filas("receta_elementos") if x["id"] == e_sp)
    ck("el elemento que aquí estaba sin tag recibe el del proyecto",
       tag_ahora == "PLC_A|DB1.sp" and por["receta_elementos"].get("actualizadas") == 1,
       f"{tag_ahora} {por['receta_elementos']}")
    valor_ahora = (await filas("receta_valores"))[0]["valor_num"]
    ck("el valor que se ajustó aquí NO se pisa: se cuenta como distinto",
       valor_ahora == 99.9 and por["receta_valores"].get("distintas") == 1
       and por["receta_valores"].get("actualizadas") == 0,
       f"{valor_ahora} {por['receta_valores']}")
    ck("no se crea ninguna fila, y el elemento que solo existe aquí sigue",
       r3b["totales"]["insertadas"] == 0
       and any(x["nombre"] == "solo_aqui" for x in await filas("receta_elementos")))
    r3c = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None)
    ck("importar otra vez ya no actualiza nada", r3c["totales"].get("actualizadas") == 0,
       str(r3c["totales"]))
    # Y al revés: aquí se cambió el tag DESPUÉS de exportar el proyecto.
    await sql("test", "UPDATE receta_elementos SET tag = 'PLC_A|DB1.nuevo_de_aqui', "
                      "actualizado_en = '2031-06-01 08:00:00.000+00:00' WHERE id = :id",
              {"id": e_sp})
    r3f = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None)
    ck("un proyecto MÁS ANTIGUO que lo de aquí no deshace el cambio de aquí",
       next(x["tag"] for x in await filas("receta_elementos") if x["id"] == e_sp)
       == "PLC_A|DB1.nuevo_de_aqui" and r3f["totales"].get("actualizadas") == 0,
       str(r3f["totales"]))
    await sql("test", "UPDATE receta_elementos SET tag = 'PLC_A|DB1.sp', "
                      "actualizado_en = NULL WHERE id = :id", {"id": e_sp})
    datos = datos_sin_fecha

    print("\n--- Las recetas entran en la base con la que trabaja quien importa ---")
    # En planta había DOS bases: la principal (SQL Server) y la nueva
    # (PostgreSQL), y la vista de Recetas estaba puesta en la nueva. El
    # proyecto metía las recetas en la principal: en la que se miraba no
    # aparecía nada.
    ruta_otra = str(TMP / "otra.db")
    await provisionar(**mp.provision(ruta_otra))
    await db.alta_conexion(**mp.conexion(ruta_otra, "otra"))

    async def en_otra(sentencia: str) -> list:
        return await leer("otra", sentencia)

    antes_test = len(await filas("recetas"))
    r3d = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None,
                                  db_recetas_aqui="otra")
    ck("lo dice: las recetas fueron a «otra»", r3d.get("ok") and r3d.get("db_recetas") == "otra",
       f"{r3d.get('db_recetas')} {r3d.get('mensaje')}")
    ck("las recetas y sus elementos, con sus tags, están en «otra»",
       sorted(n for (n,) in await en_otra("SELECT nombre FROM recetas")) == ["LAZOS", "NOMINALES"]
       and sorted(t for (t,) in await en_otra("SELECT tag FROM receta_elementos"))
       == ["PLC_A|DB1.hh", "PLC_A|DB1.sp", "PLC_A|DB2.vel"],
       str(await en_otra("SELECT nombre FROM recetas")))
    ck("los widgets se enlazan a los ids de ESA base",
       r3d["recetas"]["mapa_recetas"].get(10)
       == (await en_otra("SELECT id FROM recetas WHERE nombre = 'LAZOS'"))[0][0])
    ck("las reglas de alarma no: siguen yendo a la principal",
       (await en_otra("SELECT COUNT(*) FROM alarmas_def"))[0][0] == 0
       and len(await filas("recetas")) == antes_test)
    r3e = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None,
                                  db_recetas_aqui="no_existe")
    ck("si esa base no existe, todo va a la principal, como siempre",
       r3e.get("ok") and r3e.get("db_recetas") == "test"
       and r3e["recetas"]["mapa_recetas"] == info["mapa_recetas"],
       f"{r3e.get('db_recetas')}")

    print("\n--- Si la receta venía pero no entró, el enlace NO se vacía ---")
    cuenta = {}
    a_medias = dict(info)
    a_medias["mapa_recetas"] = {}
    a_medias["mapa_elementos"] = {}
    sin_tocar = remapear_recetas(widgets[:1], a_medias, cuenta)
    ck("el widget se queda como estaba y se cuenta en «sin_importar»",
       sin_tocar[0] == widgets[0] and cuenta == {"sin_importar": 2}, str(cuenta))

    # ── 3 · Un fichero con dos bases ───────────────────────────────────────
    print("\n--- Fichero con dos bases: no se cuelan las recetas de la antigua ---")
    ruta2 = str(TMP / "hmi2.db")
    await provisionar(**mp.provision(ruta2))
    db2 = DbManager()
    await db2.start()
    await db2.alta_conexion(**mp.conexion(ruta2, "test"))
    crud2 = CrudManager(db2, settings)
    dos = {"db_id": "vieja", "bases": {"vieja": vieja, "actual": tablas_del_proyecto()}}
    r4 = await importar_datos_bd(crud2, db2, settings, dos, (ids, pares), None)
    nombres = sorted(x["nombre"] for x in (await crud2.listar(
        "recetas", "test", {}, None, None, "id", False, 500, 0))["filas"])
    elems = sorted(x["nombre"] for x in (await crud2.listar(
        "receta_elementos", "test", {}, None, None, "id", False, 500, 0))["filas"])
    alarmas = sorted(x["nombre"] for x in (await crud2.listar(
        "alarmas_def", "test", {}, None, None, "id", False, 500, 0))["filas"])
    ck("las recetas salen de la base que usan los widgets",
       r4["recetas"]["base"] == "actual" and r4["recetas"]["no_importadas"] == ["vieja"],
       str(r4["recetas"]["base"]))
    ck("la receta OBSOLETA de la base antigua no entra", nombres == ["LAZOS", "NOMINALES"],
       str(nombres))
    ck("ni el elemento que se quitó después", elems == ["temp_HH", "temp_SP", "vel"], str(elems))
    ck("las reglas de alarma sí se traen de las dos",
       alarmas == ["Puerta", "Solo en la vieja"], str(alarmas))
    await db2.stop()

    # ── 4 · El esquema: la columna de la papelera ──────────────────────────
    print("\n--- Base de una versión anterior: sin la columna de la papelera ---")
    driver = await db._driver_de("test")
    await driver._ejecutar_interno("ALTER TABLE alarmas_def DROP COLUMN eliminado_en")
    crud.invalidar_columnas()
    pend = await db.esquema_pendiente("test")
    ck("«pendiente» dice qué falta, con la sentencia que lo arregla",
       [(p["tabla"], p["columna"]) for p in pend] == [("alarmas_def", "eliminado_en")]
       and pend[0]["sql"].startswith("ALTER TABLE alarmas_def ADD"), str(pend))
    r5 = await db.asegurar_esquema("test")
    ck("si el usuario del HMI puede (aquí, SQLite), importar la añade sola",
       r5["pendiente"] == [] and r5["elevado"] is False, str(r5))

    print("\n--- Usuario del HMI SIN permiso de estructura (lo que crea el asistente) ---")
    await driver._ejecutar_interno("ALTER TABLE alarmas_def DROP COLUMN eliminado_en")
    crud.invalidar_columnas()
    de_verdad = driver._ejecutar_interno

    async def sin_permiso(sql, parametros=None):
        if sql.strip().upper().startswith("ALTER TABLE"):
            raise PermissionError("ALTER TABLE permission denied in database")
        return await de_verdad(sql, parametros)

    driver._ejecutar_interno = sin_permiso
    r6 = await db.asegurar_esquema("test")
    ck("no puede: la importación lo dice en «pendiente» en vez de callar",
       [p["columna"] for p in r6["pendiente"]] == ["eliminado_en"] and not r6["elevado"])
    ck("fuera de SQL Server en Windows no se intenta la cuenta de Windows",
       (await db.elevar_esquema("test")) == {"ok": False, "motivo": "no_aplica"})
    r7 = await importar_datos_bd(crud, db, settings, datos, (ids, pares), None)
    ck("importar un proyecto devuelve esa columna en `esquema_pendiente`",
       [p["columna"] for p in r7["esquema_pendiente"]] == ["eliminado_en"])
    alarma = (await filas("alarmas_def"))[0]["id"]
    try:
        await crud.cambiar_papelera("alarmas_def", alarma, True, "test")
        ck("eliminar una alarma falla con el error de la papelera", False)
    except ErrorPapelera as exc:
        ck("eliminar una alarma falla con el error de la papelera, que trae la sentencia",
           "eliminado_en" in exc.sql)

    print("\n--- SQL Server en Windows: lo arregla la cuenta de Windows del servidor ---")
    llamadas = []

    async def como_admin(db_id, prefijo="", *, admin_usuario="", admin_password="",
                         admin_windows=False, solo=None):
        # El doble de `actualizar_esquema_admin`: lo que haría una cuenta
        # con permiso de estructura. Entra por el camino sin restricción.
        llamadas.append({"windows": admin_windows, "usuario": admin_usuario, "solo": solo})
        driver._ejecutar_interno = de_verdad
        try:
            informe = await asegurar_columnas_hmi(driver, prefijo or "", solo=solo)
        finally:
            driver._ejecutar_interno = sin_permiso
        return {"ok": True, "añadidas": [f"{e['tabla']}.{c}" for e in informe
                                         for c in e["añadidas"]]}

    db.puede_windows = lambda db_id: True
    db.actualizar_esquema_admin = como_admin
    r8 = await crud.cambiar_papelera("alarmas_def", alarma, True, "test")
    ck("al eliminar la alarma se prueba con la cuenta de Windows, sin contraseña",
       llamadas == [{"windows": True, "usuario": "", "solo": ["alarmas_def"]}], str(llamadas))
    ck("y la alarma va a la papelera sin que nadie escriba SQL", r8.get("eliminado") is True)
    ck("la columna ya está: no queda nada pendiente", await db.esquema_pendiente("test") == [])
    await crud.cambiar_papelera("alarmas_def", alarma, False, "test")

    print("\n--- Si la cuenta de Windows tampoco puede, no se insiste ---")
    driver._ejecutar_interno = de_verdad
    await driver._ejecutar_interno("ALTER TABLE alarmas_def DROP COLUMN eliminado_en")
    driver._ejecutar_interno = sin_permiso
    crud.invalidar_columnas()
    intentos = []

    async def tampoco(db_id, prefijo="", **kw):
        intentos.append(1)
        return {"ok": False, "mensaje": "Login failed for user"}

    db.actualizar_esquema_admin = tampoco
    for _ in range(3):
        try:
            await crud.cambiar_papelera("alarmas_def", alarma, True, "test")
        except ErrorPapelera:
            pass
    ck("tres alarmas seguidas: un solo intento con la cuenta de Windows", len(intentos) == 1,
       f"intentos={len(intentos)}")
    r9 = await db.asegurar_esquema("test")
    ck("y la importación sigue diciendo lo que falta",
       [p["columna"] for p in r9["pendiente"]] == ["eliminado_en"])

    await db.stop()
    await mp.borrar_bases()
    print("\n" + "=" * 58)
    if FALLOS:
        print(f"  {FALLOS} comprobación(es) fallaron.")
    else:
        print("  Todo correcto: las recetas siguen a su proyecto y la base se")
        print("  pone al día al importar.")
    print("=" * 58 + "\n")
    return 1 if FALLOS else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
