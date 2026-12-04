# -*- coding: utf-8 -*-
"""
permisos_routes.py
==================
Los permisos del RUNTIME: qué puede hacer cada categoría y cada cuenta
cuando opera las pantallas. El modelo y el porqué están en
`app/core/permisos_store.py`; aquí solo está la puerta HTTP.

| Método | Ruta                               | Rol            |
|--------|------------------------------------|----------------|
| GET    | `/permisos`                        | Administradores |
| GET    | `/permisos/mios`                   | cualquiera con sesión |
| PUT    | `/permisos/categorias/{categoria}` | Supervisor     |
| PUT    | `/permisos/cuentas/{usuario}`      | Supervisor     |
| DELETE | `/permisos/cuentas/{usuario}`      | Supervisor     |
| POST   | `/permisos/restablecer`            | Supervisor     |

Es la misma división que en Cuentas: un Administrador lo VE todo y solo un
Supervisor lo cambia. Cada cambio se difunde por WebSocket
(`config.updated`, recurso `permisos`) y las pantallas abiertas vuelven a
preguntar qué les toca: se aplica en caliente, sin que nadie tenga que
salir y volver a entrar.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.auth_routes import (
    exigir_rol,
    exigir_sesion,
    permisos_runtime_de,
    usuario_de,
)
from app.core.auth_manager import Sesion
from app.core.permisos_store import ErrorPermisos

logger = logging.getLogger("permisos_routes")

router = APIRouter()
TAG = ["Permisos del runtime"]


def _store(request: Request):
    store = getattr(request.app.state, "permisos_store", None)
    if store is None:
        raise HTTPException(503, "Los permisos del runtime no están "
                                 "disponibles.")
    return store


async def _avisar(request: Request, sesion: Optional[Sesion], accion: str,
                  recurso: str, detalle: Optional[dict] = None) -> None:
    """A las pantallas (que vuelvan a preguntar) y a la auditoría."""
    try:
        await request.app.state.manager.difundir_config(
            "permisos", usuario_de(sesion), "actualizados")
    except Exception:  # noqa: BLE001
        pass
    aud = getattr(request.app.state, "auditoria", None)
    if aud is not None:
        # Dar o quitar un permiso es de lo más sensible que se puede hacer:
        # queda apuntado quién lo hizo, a quién y qué.
        aud.registrar(accion, recurso=recurso, detalle=detalle, sesion=sesion)


class CambioPermisos(BaseModel):
    """
    Lo que se sustituye. Cada mitad es opcional: la que no se manda no se
    toca.
    """

    acciones: Optional[Dict[str, bool]] = Field(
        default=None,
        description="`{clave: true|false}`. Las claves son las del catálogo "
                    "(`GET /permisos` → `catalogo`). En una categoría solo "
                    "se guarda lo que se aparta de lo de fábrica; en una "
                    "cuenta, todo lo que venga.",
        examples=[{"receta.cargar": True, "receta.crear": False}])
    widgets: Optional[Dict[str, Dict[str, str]]] = Field(
        default=None,
        description="`{pantalla: {id_del_widget: estado}}`, con estado "
                    "`oculto` o `bloqueado`. En una cuenta vale además "
                    "`normal`: levanta para esa persona lo que diga su "
                    "categoría.",
        examples=[{"linea_3": {"w_17": "oculto", "w_22": "bloqueado"}}])


@router.get(
    "/permisos",
    tags=TAG,
    summary="Permisos del runtime: catálogo y configuración",
    description="Todo lo que necesita la vista de Cuentas: el catálogo de "
                "acciones (con su valor de fábrica), lo que vale hoy cada "
                "una para cada categoría, los widgets concretos ocultos o "
                "bloqueados, y lo propio de cada cuenta.",
)
async def leer_permisos(
    request: Request,
    _sesion: Optional[Sesion] = Depends(exigir_rol("Administradores")),
) -> dict:
    return {"ok": True, **_store(request).documento()}


@router.get(
    "/permisos/mios",
    tags=TAG,
    summary="Qué puedo hacer yo en el runtime",
    description="Lo mismo que trae `GET /auth/me` en `runtime`, suelto: es "
                "lo que la pantalla vuelve a pedir cuando le avisan de que "
                "los permisos cambiaron.",
)
async def mis_permisos(
    request: Request,
    sesion: Optional[Sesion] = Depends(exigir_sesion),
) -> dict:
    return {"ok": True, "runtime": permisos_runtime_de(request, sesion)}


@router.put(
    "/permisos/categorias/{categoria}",
    tags=TAG,
    summary="Cambiar los permisos de una categoría",
    description="Sustituye las acciones y/o los widgets concretos de una "
                "categoría. La de **Supervisor** no se puede tocar: lo "
                "puede todo, siempre.",
    responses={404: {"description": "No existe esa categoría."},
               409: {"description": "Es la categoría Supervisor."}},
)
async def fijar_categoria(
    request: Request,
    categoria: str,
    cuerpo: CambioPermisos = Body(...),
    sesion: Optional[Sesion] = Depends(exigir_rol("Supervisor")),
) -> dict:
    try:
        doc = _store(request).fijar_categoria(
            categoria, cuerpo.acciones, cuerpo.widgets)
    except ErrorPermisos as exc:
        raise HTTPException(exc.codigo, exc.mensaje)
    await _avisar(request, sesion, "permisos.categoria", categoria,
                  _resumen(cuerpo))
    return {"ok": True, **doc}


@router.put(
    "/permisos/cuentas/{usuario}",
    tags=TAG,
    summary="Cambiar los permisos propios de una cuenta",
    description="Lo que se le da o se le quita a ESTA persona, por encima "
                "de lo que diga su categoría. Mandar las dos mitades vacías "
                "la devuelve a lo de su categoría.",
)
async def fijar_cuenta(
    request: Request,
    usuario: str,
    cuerpo: CambioPermisos = Body(...),
    sesion: Optional[Sesion] = Depends(exigir_rol("Supervisor")),
) -> dict:
    try:
        doc = _store(request).fijar_cuenta(
            usuario, cuerpo.acciones, cuerpo.widgets)
    except ErrorPermisos as exc:
        raise HTTPException(exc.codigo, exc.mensaje)
    await _avisar(request, sesion, "permisos.cuenta", usuario,
                  _resumen(cuerpo))
    return {"ok": True, **doc}


@router.delete(
    "/permisos/cuentas/{usuario}",
    tags=TAG,
    summary="Quitar los permisos propios de una cuenta",
    description="La cuenta vuelve a tener exactamente lo de su categoría.",
)
async def quitar_cuenta(
    request: Request,
    usuario: str,
    sesion: Optional[Sesion] = Depends(exigir_rol("Supervisor")),
) -> dict:
    store = _store(request)
    if store.quitar_cuenta(usuario):
        await _avisar(request, sesion, "permisos.cuenta", usuario,
                      {"restablecida": True})
    return {"ok": True, **store.documento()}


@router.post(
    "/permisos/restablecer",
    tags=TAG,
    summary="Volver a los permisos de fábrica",
    description="Borra todo lo configurado: categorías, cuentas y widgets "
                "concretos. Queda como una instalación nueva.",
)
async def restablecer(
    request: Request,
    sesion: Optional[Sesion] = Depends(exigir_rol("Supervisor")),
) -> dict:
    doc = _store(request).restablecer()
    await _avisar(request, sesion, "permisos.restablecidos", "permisos")
    return {"ok": True, **doc}


def _resumen(cuerpo: CambioPermisos) -> Dict[str, Any]:
    """Qué se cambió, para la auditoría: las acciones tal cual, y de los
    widgets cuántos (la lista entera puede ser de cientos)."""
    detalle: Dict[str, Any] = {}
    if cuerpo.acciones is not None:
        detalle["acciones"] = cuerpo.acciones
    if cuerpo.widgets is not None:
        detalle["widgets"] = sum(len(d) for d in cuerpo.widgets.values())
    return detalle
