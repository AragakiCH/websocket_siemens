# -*- coding: utf-8 -*-
"""
_motor_pruebas.py
=================
Contra QUÉ MOTOR corren las baterías de `tools/probar_*.py`.

Por defecto, SQLite en una carpeta temporal: no hace falta instalar nada.
Pero en planta se trabaja con PostgreSQL y con SQL Server, y hay fallos que
solo salen con el motor de verdad (una fecha con zona en una columna que no
la admite, un contador de ids, una base recién creada sin tablas). Para
pasar las MISMAS baterías contra un PostgreSQL:

    Windows (PowerShell)
        $env:PSI_PRUEBAS_PG = "postgresql://postgres:TU_CLAVE@localhost:5432"
        python tools/probar_alarmas.py

    Linux / macOS
        PSI_PRUEBAS_PG=postgresql://postgres:TU_CLAVE@localhost:5432 \\
            python tools/probar_alarmas.py

La cuenta tiene que poder CREAR bases de datos (la de administrador). Cada
batería crea la suya, con un nombre `psi_prueba_…` que no se repite, y la
borra al terminar. No toca ninguna otra base de ese servidor.

Las baterías que lo admiten: alarmas, crud_usuarios, multiusuario, permisos,
trazabilidad y primer_arranque (esta última SOLO tiene sentido con un motor
de servidor). Las de tendencias, traspaso e importar_recetas siembran sus
datos escribiendo directamente en un fichero SQLite y siguen siendo solo de
SQLite.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

_creadas: Dict[str, str] = {}      # ruta de SQLite pedida -> base PostgreSQL


def _pg() -> Optional[Dict[str, Any]]:
    url = os.environ.get("PSI_PRUEBAS_PG", "").strip()
    if not url:
        return None
    u = urlparse(url)
    return {"host": u.hostname or "127.0.0.1", "puerto": u.port or 5432,
            "usuario": unquote(u.username or "postgres"),
            "password": unquote(u.password or "")}


def motor() -> str:
    """`postgresql` o `sqlite`: contra qué se está probando."""
    return "postgresql" if _pg() else "sqlite"


def _nombre(ruta: Any) -> str:
    clave = str(ruta)
    if clave not in _creadas:
        base = "".join(c if c.isalnum() else "_" for c in Path(clave).stem.lower())
        _creadas[clave] = f"psi_prueba_{base[:20]}_{uuid.uuid4().hex[:8]}"
    return _creadas[clave]


def provision(ruta: Any, crear_esquema: bool = True) -> Dict[str, Any]:
    """Lo que se le pasa a `provisionar()` o a `POST /db/provision`."""
    pg = _pg()
    if not pg:
        return {"motor": "sqlite", "base_datos": str(ruta),
                "crear_esquema": crear_esquema}
    return {"motor": "postgresql", "host": pg["host"], "puerto": pg["puerto"],
            "base_datos": _nombre(ruta), "admin_usuario": pg["usuario"],
            "admin_password": pg["password"], "crear_esquema": crear_esquema}


def conexion(ruta: Any, db_id: str) -> Dict[str, Any]:
    """Lo que se le pasa a `alta_conexion()` o a `POST /db`."""
    pg = _pg()
    if not pg:
        return {"db_id": db_id, "motor": "sqlite", "base_datos": str(ruta)}
    return {"db_id": db_id, "motor": "postgresql", "host": pg["host"],
            "puerto": pg["puerto"], "base_datos": _nombre(ruta),
            "usuario": pg["usuario"], "password": pg["password"]}


async def _administrar(sentencias: List[str]) -> None:
    import asyncpg

    pg = _pg()
    if not pg:
        return
    con = await asyncpg.connect(host=pg["host"], port=pg["puerto"],
                                user=pg["usuario"], password=pg["password"],
                                database="postgres")
    try:
        for s in sentencias:
            try:
                await con.execute(s)
            except Exception as exc:  # noqa: BLE001
                print(f"   (aviso: {s[:60]}… → {str(exc)[:80]})")
    finally:
        await con.close()


async def crear_base_vacia(ruta: Any) -> Dict[str, Any]:
    """Una base PostgreSQL recién creada, SIN tablas (como la de pgAdmin)."""
    await _administrar([f'CREATE DATABASE "{_nombre(ruta)}"'])
    return conexion(ruta, "local")


async def borrar_bases() -> None:
    """Quita las bases que creó esta batería. Sin PostgreSQL, no hace nada."""
    if not _pg() or not _creadas:
        return
    await _administrar([f'DROP DATABASE IF EXISTS "{n}" WITH (FORCE)'
                        for n in _creadas.values()])
    _creadas.clear()


def borrar_bases_sync() -> None:
    import asyncio

    try:
        asyncio.run(borrar_bases())
    except RuntimeError:
        pass        # ya hay un bucle en marcha: que lo llame la batería con await
