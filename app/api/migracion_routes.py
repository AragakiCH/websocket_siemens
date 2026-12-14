# -*- coding: utf-8 -*-
"""
migracion_routes.py
===================
Llevarse los datos del HMI de una base a otra.

    GET   /db/{db_id}/datos/exportar     descarga un .zip con las tablas del HMI
    POST  /db/{db_id}/datos/importar     sube ese .zip y lo mete en esta base

    POST  /db/traspaso-historico         copia el histórico de una conexión a otra
    GET   /db/traspaso-historico         cómo va
    POST  /db/traspaso-historico/parar   lo para (se puede seguir después)

Cuelgan de `/db/...` a propósito: son operaciones SOBRE una conexión dada de
alta, y así el proxy de Vite (que ya reenvía `/db`) no necesita una línea
nueva — que es el olvido clásico que deja un endpoint «sin existir» en
desarrollo.

Lo que se lleva, lo que no, y cómo se renumeran las claves está explicado en
`app/db/migracion_datos.py`. Aquí solo permisos, ficheros y auditoría.
"""
from __future__ import annotations

import logging
import os
import tempfile
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import (APIRouter, BackgroundTasks, Depends, File, Form,
                     HTTPException, Request, UploadFile)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.auth_routes import exigir_rol, usuario_de
from app.core.auth_manager import Sesion
from app.db import migracion_datos

logger = logging.getLogger("migracion_routes")

router = APIRouter()

# Tope del fichero que se sube. El histórico de un año puede ser grande;
# más que esto ya conviene partirlo o llevarse la base con el motor.
MAX_ZIP = 1024 * 1024 * 1024  # 1 GB


def _borrar(ruta: str) -> None:
    try:
        os.unlink(ruta)
    except OSError:
        pass


async def _driver(request: Request, db_id: str):
    mgr = request.app.state.db_manager
    try:
        return await mgr._driver_de(db_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"No se pudo abrir la conexión: {exc}")


def _prefijo(request: Request) -> str:
    st = request.app.state.settings
    return (getattr(st, "esquema_prefijo", "") or
            getattr(st, "auth_tabla_prefijo", "") or "")


def _auditar(request: Request, accion: str, sesion, db_id: str,
             detalle: Dict[str, Any]) -> None:
    aud = getattr(request.app.state, "auditoria", None)
    if aud is not None:
        aud.registrar(accion, recurso=db_id, detalle=detalle, sesion=sesion)


@router.get(
    "/db/{db_id}/datos/exportar",
    tags=["Bases de datos"],
    summary="Exportar los datos del HMI de esta base (.zip)",
    description=(
        "Descarga un `.zip` con las tablas del esquema del HMI: reglas de "
        "alarma, historial de alarmas, recetas (con elementos, registros y "
        "valores) y, si se pide, el histórico del PLC (`plc_prg`).\n\n"
        "**No incluye `usuarios`**: las cuentas son de cada instalación.\n\n"
        "El fichero se importa en cualquier otra base del HMI, del motor que "
        "sea, con `POST /db/{db_id}/datos/importar`, que renumera las claves "
        "para que encaje aunque el destino ya tenga datos."
    ),
)
async def exportar_datos(
    request: Request,
    db_id: str,
    tareas: BackgroundTasks,
    incluir_historico: bool = True,
    incluir_usuarios: bool = True,
    sesion: Optional[Sesion] = Depends(exigir_rol("Administradores")),
) -> FileResponse:
    driver = await _driver(request, db_id)
    conexion = next((c for c in request.app.state.db_manager.listar_conexiones()
                     if c.get("db_id") == db_id), {})
    origen = {
        "db_id": db_id,
        "nombre": conexion.get("nombre", ""),
        "motor": getattr(driver, "motor", ""),
        "base_datos": getattr(driver, "base_datos", ""),
        "exportado_por": usuario_de(sesion) or "anónimo",
    }
    try:
        ruta, manifiesto = await migracion_datos.exportar(
            driver, _prefijo(request), incluir_historico, origen,
            incluir_usuarios)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Fallo exportando datos de %s", db_id)
        raise HTTPException(500, f"No se pudo exportar: {exc}")

    filas = {k: v.get("filas", 0) for k, v in manifiesto["tablas"].items()}
    _auditar(request, "bd.datos.exportados", sesion, db_id,
             {"incluir_historico": incluir_historico, "filas": filas,
              "bytes": os.path.getsize(ruta)})

    nombre = (f"psicore-datos-{db_id}-"
              f"{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip")
    # El temporal se borra cuando la respuesta ya salió.
    tareas.add_task(_borrar, ruta)
    return FileResponse(ruta, media_type="application/zip", filename=nombre,
                        headers={"Cache-Control": "no-store"})


@router.post(
    "/db/{db_id}/datos/importar",
    tags=["Bases de datos"],
    summary="Importar en esta base un .zip de datos del HMI",
    description=(
        "Mete en esta base lo que trae un `.zip` generado con "
        "`GET /db/{db_id}/datos/exportar`, **renumerando las claves**: las "
        "filas se insertan sin `id`, el motor asigna uno nuevo y las claves "
        "foráneas se reescriben con el mapa viejo→nuevo, en orden de "
        "dependencia.\n\n"
        "`modo=fusionar` (defecto): lo que ya exista en el destino por su "
        "clave natural (receta por nombre, regla de alarma por nombre+tag, "
        "evento por instante+tag+mensaje…) se reutiliza en vez de duplicarse. "
        "`modo=añadir`: todo entra como nuevo.\n\n"
        "`simular=true`: hace el recorrido completo y termina en ROLLBACK; "
        "el informe es el que daría la importación real.\n\n"
        "**Todo o nada**: la importación va en una sola transacción.\n\n"
        "**Cuentas**: las del fichero que ya existan aquí (mismo nombre de "
        "usuario) se reutilizan tal cual están aquí, nunca se pisan. Las "
        "nuevas entran según `usuarios`: `inactivos` (defecto), `tal_cual` "
        "u `omitir`."
    ),
)
async def importar_datos(
    request: Request,
    db_id: str,
    archivo: UploadFile = File(..., description="El .zip exportado."),
    modo: str = Form("fusionar"),
    simular: bool = Form(False),
    incluir_historico: bool = Form(True),
    usuarios: str = Form(
        "inactivos",
        description="Qué hacer con las cuentas del fichero que aquí no "
                    "existan: `inactivos` (entran desactivadas), `tal_cual` "
                    "(como estaban) u `omitir`. Las que ya existen aquí "
                    "nunca se tocan."),
    actualizar: bool = Form(
        False,
        description="Con `modo=fusionar`: las recetas (con sus elementos, "
                    "registros y valores) y las reglas de alarma que ya "
                    "existen aquí se ponen como vienen en el fichero. Sin "
                    "esto se dejan como están, y el informe dice cuántas "
                    "son distintas (`distintas`)."),
    sesion: Optional[Sesion] = Depends(exigir_rol("Supervisor")),
) -> Dict[str, Any]:
    driver = await _driver(request, db_id)

    # A disco por trozos: el zip del histórico puede pesar cientos de MB y no
    # tiene por qué pasar entero por la memoria del servidor.
    tmp = tempfile.NamedTemporaryFile(prefix="psicore-importar-", suffix=".zip",
                                      delete=False)
    total = 0
    try:
        while True:
            trozo = await archivo.read(1024 * 1024)
            if not trozo:
                break
            total += len(trozo)
            if total > MAX_ZIP:
                raise HTTPException(
                    413, f"El archivo supera {MAX_ZIP // 1024 // 1024} MB.")
            tmp.write(trozo)
        tmp.close()

        try:
            informe = await migracion_datos.importar(
                driver, tmp.name, _prefijo(request), modo, simular,
                incluir_historico, usuarios, actualizar=actualizar)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Fallo importando datos en %s", db_id)
            raise HTTPException(
                500, f"La importación falló y no se aplicó nada: {exc}")
    finally:
        tmp.close()
        _borrar(tmp.name)

    informe["db_id"] = db_id
    informe["archivo"] = archivo.filename or ""

    if not simular:
        _auditar(request, "bd.datos.importados", sesion, db_id,
                 {"archivo": archivo.filename or "", "bytes": total,
                  "modo": informe["modo"], "actualizar": informe.get("actualizar", False),
                  "totales": informe["totales"],
                  "origen": informe.get("origen", {})})
        # Alarmas y recetas se leen desde la vista: que se refresquen.
        try:
            await request.app.state.manager.difundir_config(
                "datos", usuario_de(sesion), "importados")
        except Exception:  # noqa: BLE001
            pass
        # El motor de alarmas tiene las reglas en memoria: si entraron
        # reglas nuevas, que las vea sin esperar al reinicio.
        motor = getattr(request.app.state, "motor_alarmas", None)
        if motor is not None and informe["totales"]["insertadas"]:
            try:
                await motor.recargar()
            except Exception:  # noqa: BLE001
                pass
        logger.warning("Datos importados en %s por %s: %s", db_id,
                       usuario_de(sesion) or "anónimo", informe["mensaje"])
    return informe


# ====================================================================== #
# TRASPASO DEL HISTÓRICO, de una conexión a otra, sin fichero
# ====================================================================== #
# El .zip de arriba es para lo que cabe en un fichero y hay que renumerar
# (recetas, alarmas, cuentas). Una base con histórico son cientos de millones
# de filas: se copia ENTERA directamente de base a base, por lotes y en
# segundo plano. Ver `app/db/traspaso_historico.py`. (La ruta conserva el
# nombre de su primera versión, que solo llevaba el histórico.)
class PeticionTraspaso(BaseModel):
    origen: str = Field(..., description="`db_id` de la base que se usa hoy.",
                        examples=["local"])
    destino: str = Field(..., description="`db_id` de la base adonde se copia.",
                         examples=["postgres"])
    mover_grupos: bool = Field(
        default=False,
        description="Al terminar, los grupos del historizador que guardaban "
                    "en `origen` pasan a guardar en `destino` (solo el "
                    "histórico cambia de base). Se ignora con `cambiar`.")
    cambiar: bool = Field(
        default=False,
        description="Al terminar, el programa pasa a usar la base nueva para "
                    "TODO: la conexión `origen` queda apuntando a la base de "
                    "`destino` y la anterior se guarda como "
                    "`<origen>_anterior`.")
    admin_usuario: str = Field(
        default="",
        description="Cuenta de administrador de la base de destino. Solo hace "
                    "falta si el usuario de esa conexión no puede crear "
                    "tablas. Se usa durante la copia y NO se guarda.")
    admin_password: str = Field(default="", description="Su contraseña.")


def _traspaso(request: Request):
    return request.app.state.traspaso_historico


@router.get(
    "/db/traspaso-historico",
    tags=["Bases de datos"],
    summary="Cómo va la copia de una base a otra",
    description="El estado de la última copia: tablas, filas copiadas, "
                "velocidad y lo que falta. `estado` es `nunca`, `en_curso`, "
                "`terminado`, `cancelado` o `error`. Con `error`, `codigo` "
                "dice si hace falta algo de quien la lanzó: "
                "`sin_permiso_tablas` (dar la cuenta de administrador del "
                "destino) o `destino_con_datos` (elegir una base vacía).",
)
async def estado_traspaso(
    request: Request,
    sesion: Optional[Sesion] = Depends(exigir_rol("Administradores")),
) -> Dict[str, Any]:
    return _traspaso(request).resumen()


@router.post(
    "/db/traspaso-historico",
    tags=["Bases de datos"],
    summary="Copiar una base entera a otra",
    description=(
        "Copia TODAS las tablas de la conexión `origen` a la conexión "
        "`destino`, sean del motor que sean (de SQL Server a PostgreSQL, por "
        "ejemplo), **en segundo plano**: responde enseguida y el avance se "
        "consulta con el `GET`.\n\n"
        "**Crea las tablas** que falten en el destino: no hay que preparar "
        "nada, basta con que la base exista. Las del HMI (cuentas, alarmas, "
        "recetas, histórico) entran **con sus mismos `id`**, así que las "
        "pantallas siguen apuntando a las mismas filas. Las tablas que no "
        "son del programa se copian con su estructura básica.\n\n"
        "**No borra nada** del origen. **No duplica**: se puede parar, "
        "reiniciar el programa y volver a llamar, y sigue donde se quedó.\n\n"
        "Se niega si el destino ya tiene datos propios (otras cuentas, otras "
        "recetas): para juntar dos bases está el `.zip` de "
        "`…/datos/exportar`, que fusiona."
    ),
)
async def iniciar_traspaso(
    request: Request,
    cuerpo: PeticionTraspaso,
    sesion: Optional[Sesion] = Depends(exigir_rol("Supervisor")),
) -> Dict[str, Any]:
    r = await _traspaso(request).iniciar(
        cuerpo.origen, cuerpo.destino, cuerpo.mover_grupos, usuario_de(sesion),
        cambiar=cuerpo.cambiar, admin_usuario=cuerpo.admin_usuario.strip(),
        admin_password=cuerpo.admin_password)
    if r.get("ok"):
        # La cuenta de administrador NO va a la auditoría: ni el nombre.
        _auditar(request, "bd.historico.traspaso", sesion, cuerpo.origen,
                 {"destino": cuerpo.destino, "mover_grupos": cuerpo.mover_grupos,
                  "cambiar": cuerpo.cambiar,
                  "con_admin": bool(cuerpo.admin_usuario.strip())})
        logger.warning("Copia de la base %s → %s iniciada por %s%s.",
                       cuerpo.origen, cuerpo.destino,
                       usuario_de(sesion) or "anónimo",
                       " (con cambio de base al terminar)" if cuerpo.cambiar else "")
    return r


@router.post(
    "/db/traspaso-historico/parar",
    tags=["Bases de datos"],
    summary="Parar la copia de una base a otra",
    description="Lo para al acabar el lote en curso. Lo copiado se queda; "
                "volver a empezarlo sigue desde ese punto.",
)
async def parar_traspaso(
    request: Request,
    sesion: Optional[Sesion] = Depends(exigir_rol("Supervisor")),
) -> Dict[str, Any]:
    return await _traspaso(request).cancelar()
