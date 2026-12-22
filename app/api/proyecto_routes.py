# -*- coding: utf-8 -*-
"""
proyecto_routes.py
==================
Los PROYECTOS del HMI: el nivel que agrupa pantallas.

  GET    /proyectos          -> lista, con cuántas pantallas tiene cada uno
  POST   /proyectos          -> crear uno (y su primera pantalla) [Administradores]
  PATCH  /proyectos/{id}     -> renombrar                         [Administradores]
  DELETE /proyectos/{id}     -> borrarlo CON SUS PANTALLAS        [Supervisor]
  GET    /proyectos/{id}/exportar  -> un .json con TODO el proyecto
  POST   /proyectos/importar       -> crear un proyecto desde ese .json [Administradores]

**Por qué existe.** Hasta ahora una instalación era un único HMI con varias
pantallas, y para tener dos HMI distintos había que mezclar sus pantallas en la
misma barra de pestañas. Un proyecto es esa separación: sus pantallas, su
numeración empezando por 1, y nada que ver con las del de al lado.

**Qué NO separa, y por qué.** Flujos, alarmas y recetas siguen siendo comunes.
No cuelgan del diseño sino de los tags del PLC: la alarma "temperatura alta"
es la misma mire quien la mire, y duplicarla por proyecto multiplicaría por dos
las reglas que evalúa el motor sin que nadie se lo haya pedido.

**Un proyecto nunca está vacío.** Al crearlo se crea también su primera
pantalla, y la última pantalla de un proyecto no se deja borrar (lo impide
`ProjectStore.borrar`). Un proyecto sin pantallas sería una pestaña en la que
no se puede ni soltar un widget: se ve raro y no se sabe qué hacer con él.

**Nombres.** Aquí `proyecto_id` es el proyecto y `project_id` (así, en inglés)
es una PANTALLA, por como se llamaron las cosas cuando solo había un nivel.
La nota larga está en `app/db/proyecto_store.py`.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.auth_routes import exigir_rol, sesion_actual, usuario_de
from app.core.auth_manager import Sesion
from app.api.intercambio import (
    FORMATO_PROYECTO,
    FORMATO_VERSION,
    MAX_PANTALLAS_IMPORTADAS,
    categorias_para_exportar,
    constantes_para_exportar,
    datos_bd_para_exportar,
    flujos_para_exportar,
    grupos_para_exportar,
    id_libre,
    importar_categorias,
    importar_constantes,
    importar_datos_bd,
    importar_flujos,
    importar_grupos,
    importar_internas,
    remapear_constantes,
    importar_plcs,
    importar_widgets,
    nombre_libre,
    plcs_para_exportar,
    referencias_receta,
    remapear_pantallas,
    remapear_recetas,
    remapear_variables,
    slug,
    internas_para_exportar,
    widgets_para_exportar,
)
from app.db.proyecto_store import PROYECTO_POR_DEFECTO, validar_proyecto_id

logger = logging.getLogger("proyecto_routes")

router = APIRouter()

#: Nombre de la primera pantalla de un proyecto recién creado. Es un marcador
#: de posición: la vista lleva a renombrarla nada más entrar.
PRIMERA_PANTALLA = "Pantalla 1"


def _proyectos(request: Request):
    return request.app.state.proyecto_store


def _pantallas(request: Request):
    """El almacén de pantallas (se llama `project_store` por historia)."""
    return request.app.state.project_store


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _auditar(request: Request, accion: str, sesion: Optional[Sesion],
             recurso: str, detalle: Optional[dict] = None) -> None:
    aud = getattr(request.app.state, "auditoria", None)
    if aud is not None:
        aud.registrar(accion, recurso=recurso, detalle=detalle, sesion=sesion)


async def _difundir(request: Request, tipo: str, proyecto_id: str, por: str,
                    cambio: dict) -> None:
    """
    Avisa a todas las pantallas abiertas de que la lista de proyectos cambió.

    Va por el mismo WebSocket que el resto: quien tenga el Diseñador abierto
    tiene que ver el proyecto nuevo sin recargar, igual que ve una pestaña
    nueva.
    """
    await request.app.state.manager.broadcast({
        "timestamp": _ahora_iso(),
        "type": tipo,
        "proyecto_id": proyecto_id,
        "por": por,
        "cambio": cambio,
    })


def _id_de_pantalla_libre(store, proyecto_id: str) -> str:
    """
    Id para la primera pantalla de un proyecto nuevo.

    Los ids de pantalla son únicos EN TODA la instalación (cada uno es un
    fichero en la misma carpeta), así que se antepone el del proyecto: dos
    proyectos pueden tener su "Pantalla 1" sin chocar, porque el id de una es
    `linea_2_pantalla_1` y el de la otra `horno_pantalla_1`.

    El recorte a 50 deja sitio al sufijo sin pasarse del límite de 64 que
    valida el almacén.
    """
    elegido = id_libre(store.existe, f"{proyecto_id[:50]}_pantalla_1", 64)
    if elegido is None:
        raise HTTPException(
            500, "No se encontró un identificador libre para la primera "
                 "pantalla."
        )
    return elegido


# ====================================================================== #
# Modelos
# ====================================================================== #
class NuevoProyecto(BaseModel):
    proyecto_id: str = Field(
        ..., description="Id único del proyecto. Solo letras, dígitos, guion "
                         "y guion bajo (máx. 64).",
        examples=["linea_2"],
    )
    nombre: str = Field(default="", max_length=80, examples=["Línea 2"])
    pantalla_nombre: str = Field(
        default=PRIMERA_PANTALLA, max_length=80,
        description="Nombre de la pantalla que se crea con el proyecto. Un "
                    "proyecto nunca nace vacío.",
    )


class RenombrarProyecto(BaseModel):
    nombre: str = Field(
        ..., max_length=80, examples=["Línea 2 · Envasado"],
        description="Etiqueta visible. El `proyecto_id` no cambia nunca: está "
                    "escrito dentro del JSON de cada una de sus pantallas.",
    )


# ====================================================================== #
# Lectura
# ====================================================================== #
@router.get(
    "/proyectos",
    tags=["Proyectos HMI"],
    summary="Listar proyectos",
    description="Cada proyecto con su nombre y cuántas pantallas tiene. Es lo "
                "que pinta el selector del Diseñador.",
    responses={200: {"content": {"application/json": {"example": {
        "ok": True, "proyectos": [{
            "proyecto_id": "principal", "nombre": "Proyecto principal",
            "creado_en": "", "actualizado_en": "2026-09-10T14:03:11Z",
            "actualizado_por": "jmendoza", "num_pantallas": 3,
        }],
    }}}}},
)
async def listar_proyectos(request: Request) -> dict:
    cuenta = _pantallas(request).contar_por_proyecto()
    proyectos = [
        {**p, "num_pantallas": cuenta.get(p["proyecto_id"], 0)}
        for p in _proyectos(request).listar()
    ]
    return {"ok": True, "proyectos": proyectos}


@router.get(
    "/proyectos/{proyecto_id}",
    tags=["Proyectos HMI"],
    summary="Obtener un proyecto",
    description="El proyecto con la lista de sus pantallas (sin los widgets).",
    responses={404: {"description": "No existe ese proyecto."}},
)
async def obtener_proyecto(request: Request, proyecto_id: str) -> dict:
    try:
        doc = _proyectos(request).obtener(proyecto_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if doc is None:
        raise HTTPException(404, f"No existe el proyecto '{proyecto_id}'.")
    return {"ok": True, **doc,
            "pantallas": _pantallas(request).listar(proyecto_id)}


# ====================================================================== #
# Mutaciones
# ====================================================================== #
@router.post(
    "/proyectos",
    tags=["Proyectos HMI"],
    summary="Crear un proyecto",
    dependencies=[Depends(exigir_rol("Administradores"))],
    description="Crea el proyecto Y su primera pantalla, en ese orden. Si la "
                "pantalla fallara, el proyecto se deshace: es preferible que "
                "no se cree nada a dejar un proyecto vacío que la vista no "
                "sabe pintar.",
    responses={409: {"description": "Ya existe un proyecto con ese id."}},
)
async def crear_proyecto(
    request: Request,
    cuerpo: NuevoProyecto,
    sesion: Optional[Sesion] = Depends(sesion_actual),
) -> dict:
    quien = usuario_de(sesion)
    try:
        doc = await _proyectos(request).crear(
            cuerpo.proyecto_id, cuerpo.nombre, quien
        )
    except ValueError as exc:
        codigo = 409 if "ya existe" in str(exc) else 400
        raise HTTPException(codigo, str(exc))

    pid = doc["proyecto_id"]
    try:
        pantalla = await _pantallas(request).crear(
            _id_de_pantalla_libre(_pantallas(request), pid),
            cuerpo.pantalla_nombre or PRIMERA_PANTALLA,
            quien,
            pid,
        )
    except Exception:
        # Deshacer. Un proyecto sin pantallas no lo sabe pintar nadie, y
        # dejarlo ahí obligaría al usuario a borrarlo a mano para volver a
        # intentarlo.
        await _proyectos(request).borrar(pid)
        raise

    _auditar(request, "proyecto.creado", sesion, pid,
             {"pantalla": pantalla["project_id"]})
    await _difundir(request, "proyecto.updated", pid, quien,
                    {"accion": "proyecto_creado",
                     "pantalla": pantalla["project_id"]})
    return {"ok": True, **doc, "num_pantallas": 1,
            "pantalla": {"project_id": pantalla["project_id"],
                         "nombre": pantalla["nombre"]}}


@router.patch(
    "/proyectos/{proyecto_id}",
    tags=["Proyectos HMI"],
    summary="Renombrar un proyecto",
    dependencies=[Depends(exigir_rol("Administradores"))],
    description="Cambia solo la etiqueta visible.\n\n"
                "A diferencia de renombrar una pantalla, esto NO exige tener "
                "el lápiz: el nombre del proyecto no forma parte de ningún "
                "diseño ni sube ninguna versión, así que no puede provocarle "
                "un 409 a quien esté editando dentro.",
    responses={404: {"description": "No existe ese proyecto."}},
)
async def renombrar_proyecto(
    request: Request,
    proyecto_id: str,
    cuerpo: RenombrarProyecto,
    sesion: Optional[Sesion] = Depends(sesion_actual),
) -> dict:
    try:
        doc = await _proyectos(request).renombrar(
            proyecto_id, cuerpo.nombre, usuario_de(sesion)
        )
    except KeyError:
        raise HTTPException(404, f"No existe el proyecto '{proyecto_id}'.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    _auditar(request, "proyecto.renombrado", sesion, proyecto_id,
             {"nombre": doc["nombre"]})
    await _difundir(request, "proyecto.updated", proyecto_id,
                    usuario_de(sesion),
                    {"accion": "proyecto_renombrado", "nombre": doc["nombre"]})
    return {"ok": True, **doc}


@router.delete(
    "/proyectos/{proyecto_id}",
    tags=["Proyectos HMI"],
    summary="Borrar un proyecto y todas sus pantallas",
    dependencies=[Depends(exigir_rol("Supervisor"))],
    description="**Se lleva por delante el diseño de todas sus pantallas.** "
                "El proyecto por defecto no se puede borrar: el Diseñador "
                "necesita siempre uno al que volver.\n\n"
                "El orden importa: primero las pantallas, después el "
                "proyecto. Al revés, un fallo a mitad dejaría pantallas "
                "apuntando a un proyecto que ya no existe.",
    responses={
        400: {"description": "Es el proyecto por defecto."},
        404: {"description": "No existe ese proyecto."},
    },
)
async def borrar_proyecto(
    request: Request,
    proyecto_id: str,
    sesion: Optional[Sesion] = Depends(sesion_actual),
) -> dict:
    try:
        pid = validar_proyecto_id(proyecto_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    if not _proyectos(request).existe(pid):
        raise HTTPException(404, f"No existe el proyecto '{pid}'.")
    if pid == PROYECTO_POR_DEFECTO:
        raise HTTPException(
            400,
            f"El proyecto '{PROYECTO_POR_DEFECTO}' no se puede borrar: el "
            f"Diseñador necesita siempre uno al que volver. Puedes vaciarlo.",
        )

    borradas = await _pantallas(request).borrar_pantallas_de(pid)
    await _proyectos(request).borrar(pid)

    # Y su paleta. Sin esto, crear otro proyecto con el mismo id heredaría
    # las secciones del anterior — que parece magia negra cuando aparecen
    # categorías que nadie creó. Va en un try aparte a propósito: el
    # proyecto y sus pantallas ya no están, y fallar aquí no puede
    # convertir un borrado hecho en un error para quien lo pidió.
    try:
        cats = getattr(request.app.state, 'categorias_store', None)
        if cats is not None:
            cats.olvidar_proyecto(pid)
    except Exception:  # noqa: BLE001
        logger.warning('No se pudieron borrar las categorías de %s.', pid)

    # Y sus grupos de pestañas, por el mismo motivo y con la misma red.
    try:
        grupos = getattr(request.app.state, 'grupos_store', None)
        if grupos is not None:
            grupos.olvidar_proyecto(pid)
    except Exception:  # noqa: BLE001
        logger.warning('No se pudieron borrar los grupos de %s.', pid)

    # Y lo que hubiera de sus widgets en los permisos del runtime (ocultos
    # o bloqueados para alguien): sin esto, una pantalla nueva con el mismo
    # id heredaría las restricciones de otra.
    try:
        permisos = getattr(request.app.state, 'permisos_store', None)
        if permisos is not None:
            permisos.olvidar_pantallas(list(borradas))
    except Exception:  # noqa: BLE001
        logger.warning('No se pudieron borrar los permisos de %s.', pid)

    _auditar(request, "proyecto.borrado", sesion, pid,
             {"pantallas": borradas})
    await _difundir(request, "proyecto.removed", pid, usuario_de(sesion),
                    {"accion": "proyecto_borrado", "pantallas": borradas})

    # Si era el proyecto que están viendo los VISORES, no pueden quedarse
    # mirando algo que ya no existe: se vuelve al proyecto por defecto y se
    # les avisa por el mismo canal, para que salten sin recargar.
    runtime = getattr(request.app.state, "runtime_store", None)
    if runtime is not None and runtime.proyecto_id == pid:
        from app.api.runtime_routes import difundir_runtime
        await runtime.publicar(PROYECTO_POR_DEFECTO, usuario_de(sesion))
        await difundir_runtime(request, usuario_de(sesion),
                               motivo="proyecto_borrado")
    return {"ok": True, "proyecto_id": pid, "pantallas_borradas": borradas,
            "mensaje": f"Proyecto '{pid}' eliminado con "
                       f"{len(borradas)} pantalla(s)."}


# ====================================================================== #
# Exportar / importar
# ====================================================================== #
#
# QUÉ VIAJA EN EL FICHERO, Y POR QUÉ ESO Y NO MÁS
#
# El proyecto, sus pantallas con sus widgets, y la DEFINICIÓN de los widgets
# personalizados que use (el HTML/CSS/JS de los `.zip` importados). Sin lo
# último, abrir el proyecto en otro equipo dejaría cajas vacías donde había
# un widget, sin ningún error que lo explicara: el diseño sabe que ahí va un
# `custom:manometro`, pero ese equipo no tiene ni idea de qué es eso.
#
# También TODAS las variables internas del equipo y los PLC con su catálogo
# de variables y su lista de escritura (ver `intercambio.py`): es lo que
# hace que el proyecto se abra en el otro equipo con las mismas variables
# para asignar y los mismos tags escribibles, sin rehacer esa configuración
# a mano. Al importar NADA de eso pisa lo que ya haya aquí.
#
# NO viajan las alarmas, las recetas, los flujos ni las conexiones a base de
# datos. Cuelgan de la instalación: llevárselos escondidos dentro de un
# proyecto sobrescribiría configuración de planta que nadie ha pedido tocar.
# Para mover una instalación entera está la copia de seguridad de
# Configuración (`/sistema/datos/backup`).
#
# ES UN JSON Y NO UN .ZIP a propósito: se puede abrir con cualquier editor
# para ver qué trae antes de meterlo en un equipo de planta, y se versiona en
# git como cualquier otro fichero de texto.






class ProyectoExportado(BaseModel):
    """
    El fichero de intercambio. Es también el cuerpo de `POST /importar`.

    Todo lleva valor por defecto a propósito: un fichero al que le falte un
    campo tiene que fallar con un mensaje escrito por nosotros ("esto no es
    un proyecto exportado"), no con el error de validación de Pydantic, que
    delante de un operario no significa nada.
    """

    formato: str = Field(default="", examples=[FORMATO_PROYECTO])
    version: int = Field(default=0, examples=[FORMATO_VERSION])
    proyecto: Dict[str, Any] = Field(default_factory=dict)
    pantallas: List[Dict[str, Any]] = Field(default_factory=list)
    widgets_personalizados: List[Dict[str, Any]] = Field(default_factory=list)
    # `default_factory=list` no es un detalle: un fichero exportado ANTES de
    # que las variables internas existieran no trae este campo, y tiene que
    # seguir importándose sin error. Llega vacío y no se crea ninguna, que es
    # exactamente lo que pasaba antes.
    variables_internas: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Definición de TODAS las variables internas del equipo "
                    "que exportó (sin su valor actual).")
    # Igual que arriba: un fichero anterior no lo trae y se importa igual.
    plcs: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="PLC dados de alta (sin contraseñas), cada uno con su "
                    "catálogo de variables (`tags`) y los tags habilitados "
                    "para escritura con sus límites (`escritura`).")
    grupos: Dict[str, Any] = Field(
        default_factory=dict,
        description="Grupos de la barra de pestañas (`grupos`, en orden) y "
                    "en cuál cae cada pantalla (`asignaciones`).")
    flujos: Dict[str, Any] = Field(
        default_factory=dict,
        description="Conexiones a BD (sin contraseña), grupos de "
                    "historización y consultas guardadas. El dibujo del "
                    "lienzo lo añade la vista en `flujos.lienzo`.")
    datos_bd: Dict[str, Any] = Field(
        default_factory=dict,
        description="Cuentas, reglas de alarma y recetas (tablas usuarios, "
                    "alarmas_def y recetas/receta_*) de las bases del HMI, "
                    "con sus ids de origen; al importar se renumeran y se "
                    "fusionan en la base principal de aquí.")
    constantes: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Constantes de los faceplates de este proyecto "
                    "(`constante|<id>` en los widgets).")
    permisos: Dict[str, Any] = Field(
        default_factory=dict,
        description="Permisos del runtime (Cuentas → Permisos en el "
                    "runtime): las acciones por categoría y por cuenta, y "
                    "los widgets de ESTE proyecto ocultos o bloqueados para "
                    "alguien. Al importar no pisan lo que ya esté "
                    "configurado aquí.")
    categorias: Dict[str, Any] = Field(
        default_factory=dict,
        description="Categorías de la paleta de widgets de este proyecto, en "
                    "orden, y en cuál cae cada widget personalizado.")


@router.get(
    "/proyectos/{proyecto_id}/exportar",
    tags=["Proyectos HMI"],
    summary="Exportar un proyecto a un fichero",
    description="Devuelve un `.json` con el proyecto, sus pantallas con todos "
                "sus widgets, la definición de los widgets personalizados "
                "que use y las **variables internas** a las que estén "
                "enlazados, para poder llevárselo a otro equipo.\n\n"
                "Las variables de PLC **no** viajan: existen porque existe el "
                "autómata, y crearlas al importar sería inventarse un dato "
                "que nadie puede leer.\n\n"
                "**No incluye** alarmas, recetas, flujos ni conexiones a base "
                "de datos: esos son de la instalación, no del diseño. Para "
                "mover una instalación entera está "
                "`GET /sistema/datos/backup`.",
    responses={404: {"description": "No existe ese proyecto."}},
)
async def exportar_proyecto(
    request: Request,
    proyecto_id: str,
    db_recetas: Optional[str] = Query(
        default=None, max_length=80,
        description="Base de datos con la que esta vista trabaja las "
                    "recetas. Los widgets guardan ids de ESA base; se apunta "
                    "en el fichero para que al importar se sepa de cuál de "
                    "las bases exportadas son.",
    ),
    sesion: Optional[Sesion] = Depends(sesion_actual),
) -> JSONResponse:
    try:
        proyecto = _proyectos(request).obtener(proyecto_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if proyecto is None:
        raise HTTPException(404, f"No existe el proyecto '{proyecto_id}'.")

    almacen = _pantallas(request)
    pantallas = []
    for resumen in almacen.listar(proyecto_id):
        doc = almacen.obtener(resumen["project_id"])
        if doc is None:      # se borró entre el listado y esto
            continue
        pantallas.append({
            "project_id": doc["project_id"],
            "nombre": doc["nombre"],
            "canvas": doc.get("canvas", {}),
            "widgets": doc.get("widgets", []),
            # Si es un TIPO de faceplate y sus parámetros. Sin esto, las
            # pantallas-plantilla llegaban como pantallas normales: los
            # widgets de dentro perdían su parámetro y el selector «Tipo de
            # faceplate» de los botones salía en «Sin tipo».
            "faceplate": doc.get("faceplate") or {"es_tipo": False, "parametros": []},
        })

    personalizados = widgets_para_exportar(
        getattr(request.app.state, "widget_store", None), pantallas
    )

    # Las variables internas que enlazan estos widgets. Sin ellas, el proyecto
    # llega al otro equipo con los enlaces apuntando a variables que allí no
    # existen: widgets en blanco y ni un error que lo explique.
    internas = internas_para_exportar(
        getattr(request.app.state, "internas_store", None), pantallas,
        todas=True,
    )

    # Los PLC con su catálogo y su escritura. Sin contraseñas.
    plcs = plcs_para_exportar(
        getattr(request.app.state, "plc_manager", None),
        getattr(request.app.state, "escritura_store", None),
    )

    # Las «carpetas» de la barra y qué pantalla va en cada una.
    grupos = grupos_para_exportar(
        getattr(request.app.state, "grupos_store", None), proyecto_id)

    # Constantes de los faceplates de este proyecto y la paleta de widgets.
    st = request.app.state
    constantes = constantes_para_exportar(
        getattr(st, "constantes_store", None), pantallas)
    categorias = categorias_para_exportar(
        getattr(st, "categorias_store", None), proyecto_id)

    # Flujos: conexiones (sin contraseña), grupos de historización y
    # consultas. Y lo que vive en la base SQL: cuentas, alarmas y recetas.
    db_manager = getattr(st, "db_manager", None)
    flujos = flujos_para_exportar(
        getattr(db_manager, "_store", None) if db_manager else None,
        getattr(st, "historizador", None))
    datos_bd = await datos_bd_para_exportar(
        getattr(st, "crud_manager", None), db_manager, st.settings,
        db_recetas or "")

    # Los permisos del runtime: sin ellos, lo que en la mesa de diseño no
    # veía un operador lo vería en la planta al importar el proyecto.
    permisos: Dict[str, Any] = {}
    almacen_permisos = getattr(st, "permisos_store", None)
    if almacen_permisos is not None:
        try:
            permisos = almacen_permisos.para_exportar(
                [p["project_id"] for p in pantallas])
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudieron exportar los permisos: %s", exc)

    doc = {
        "formato": FORMATO_PROYECTO,
        "version": FORMATO_VERSION,
        "exportado_en": _ahora_iso(),
        "exportado_por": usuario_de(sesion),
        "proyecto": {
            "proyecto_id": proyecto["proyecto_id"],
            "nombre": proyecto["nombre"],
        },
        "pantallas": pantallas,
        "widgets_personalizados": personalizados,
        "variables_internas": internas,
        "plcs": plcs,
        "grupos": grupos,
        "flujos": flujos,
        "datos_bd": datos_bd,
        "constantes": constantes,
        "categorias": categorias,
        "permisos": permisos,
    }

    _auditar(request, "proyecto.exportado", sesion, proyecto_id,
             {"pantallas": len(pantallas),
              "widgets_personalizados": len(personalizados),
              "variables_internas": len(internas),
              "plcs": len(plcs),
              "grupos_historian": len(flujos.get("grupos", [])),
              "alarmas": len((datos_bd.get("tablas") or {}).get("alarmas_def", [])),
              "recetas": len((datos_bd.get("tablas") or {}).get("recetas", []))})

    nombre_fichero = f"proyecto-{slug(proyecto['nombre']) or proyecto_id}.json"
    return JSONResponse(
        content=doc,
        # Para quien llame a la API directamente (curl, el navegador). La
        # vista no lo necesita: pide el JSON con su token y arma la descarga
        # ella misma, porque un enlace normal no lleva la cabecera de sesión.
        headers={
            "Content-Disposition": f'attachment; filename="{nombre_fichero}"'
        },
    )


@router.post(
    "/proyectos/importar",
    tags=["Proyectos HMI"],
    summary="Importar un proyecto desde un fichero exportado",
    dependencies=[Depends(exigir_rol("Administradores"))],
    description="Crea un proyecto NUEVO a partir del `.json` de "
                "`GET /proyectos/{id}/exportar`.\n\n"
                "**Nunca sobrescribe nada.** Si ya hay un proyecto o una "
                "pantalla con ese id, el importado nace con un sufijo "
                "(`linea_2_2`) y los enlaces entre sus pantallas se reescriben "
                "para seguir apuntando a las suyas. Los widgets "
                "personalizados que ya existan en este equipo se dejan como "
                "están: reemplazarlos cambiaría el aspecto de OTROS proyectos "
                "que los usen, y eso nadie lo ha pedido.\n\n"
                "Si algo falla a mitad, se deshace lo creado: mejor no "
                "importar que dejar medio proyecto.",
    responses={
        400: {"description": "El fichero no es un proyecto exportado, o su "
                             "formato es más nuevo que este servidor."},
    },
)
async def importar_proyecto(
    request: Request,
    cuerpo: ProyectoExportado,
    nombre: Optional[str] = Query(
        default=None, max_length=80,
        description="Nombre para el proyecto importado. Si se omite, el que "
                    "traiga el fichero.",
    ),
    db_recetas: Optional[str] = Query(
        default=None, max_length=64,
        description="La base con la que trabaja las recetas quien importa "
                    "(la elegida en la vista de Recetas de su navegador). "
                    "Las recetas del proyecto entran ahí; sin esto, en la "
                    "base principal.",
    ),
    sesion: Optional[Sesion] = Depends(sesion_actual),
) -> dict:
    quien = usuario_de(sesion)

    # ── 1. ¿Esto es lo que dice ser? ──────────────────────────────
    if cuerpo.formato != FORMATO_PROYECTO:
        raise HTTPException(
            400,
            "Este fichero no es un proyecto exportado desde la aplicación. "
            "Debe ser el .json que genera «Exportar proyecto».",
        )
    if cuerpo.version > FORMATO_VERSION:
        raise HTTPException(
            400,
            f"El fichero se exportó con una versión más nueva del programa "
            f"(formato v{cuerpo.version}; este servidor entiende hasta la "
            f"v{FORMATO_VERSION}). Actualiza este equipo para poder abrirlo.",
        )
    if not cuerpo.pantallas:
        raise HTTPException(
            400, "El fichero no trae ninguna pantalla, así que no hay "
                 "proyecto que crear.")
    if len(cuerpo.pantallas) > MAX_PANTALLAS_IMPORTADAS:
        raise HTTPException(
            400, f"El fichero trae {len(cuerpo.pantallas)} pantallas y el "
                 f"máximo son {MAX_PANTALLAS_IMPORTADAS}.")

    proyectos = _proyectos(request)
    almacen = _pantallas(request)

    # ── 2. Nombre e id del proyecto ───────────────────────────────
    nombre_final = (nombre or cuerpo.proyecto.get("nombre") or "").strip()
    if not nombre_final:
        nombre_final = "Proyecto importado"
    nombre_final = nombre_final[:80]

    nombre_final = nombre_libre(
        [p["nombre"] for p in proyectos.listar()], nombre_final, "(importado)"
    )

    base_id = slug(str(cuerpo.proyecto.get("proyecto_id") or ""), 32) \
        or slug(nombre_final, 32) or "importado"
    proyecto_id = id_libre(proyectos.existe, base_id, 32)
    if proyecto_id is None:
        raise HTTPException(
            500, "No se encontró un identificador libre para el proyecto.")

    # ── 3. Ids de las pantallas, y el mapa de lo que cambió ───────
    #
    # El mapa solo lleva las que CAMBIARON de id. Si el equipo no tenía nada
    # de este proyecto, sale vacío y no se reescribe ni un widget.
    destinos: List[tuple] = []
    mapa: Dict[str, str] = {}
    reservados: set = set()

    def ocupado(pid: str) -> bool:
        return almacen.existe(pid) or pid in reservados

    for i, pantalla in enumerate(cuerpo.pantallas, start=1):
        original = str(pantalla.get("project_id") or "")
        etiqueta = str(pantalla.get("nombre") or "").strip() or f"Pantalla {i}"
        base = slug(original, 55) or f"{proyecto_id}_{slug(etiqueta, 30)}" \
            or f"{proyecto_id}_pantalla_{i}"
        nuevo = id_libre(ocupado, base, 64)
        if nuevo is None:
            raise HTTPException(
                500, f"No se encontró un identificador libre para la pantalla "
                     f"'{etiqueta}'.")
        reservados.add(nuevo)
        if original and original != nuevo:
            mapa[original] = nuevo
        destinos.append((nuevo, etiqueta, pantalla))

    # ── 3b. PLC: dar de alta los que falten, con catálogo y escritura ──
    #
    # Va ANTES de crear las pantallas porque, si aquí ya había un PLC con
    # el mismo id pero otra dirección, el importado nace con otro id y los
    # enlaces `<plc>|<tag>` de los widgets tienen que reescribirse. Un PLC
    # que falle no tumba la importación: se cuenta y se sigue (el diseño
    # vale igual, solo que ese PLC habrá que darlo de alta a mano).
    r_plcs = await importar_plcs(
        getattr(request.app.state, "plc_manager", None),
        getattr(request.app.state, "escritura_store", None),
        cuerpo.plcs, quien,
    )
    mapa_plc: Dict[str, str] = r_plcs.get("renombrados") or {}

    # La importación acaba de habilitar tags para escritura: se avisa a las
    # vistas abiertas, que guardan su copia de esa lista. Sin el aviso, en la
    # misma pestaña que importó esos tags seguían saliendo como «no
    # habilitados para escritura» hasta recargar la aplicación.
    if r_plcs.get("escritura"):
        try:
            await request.app.state.manager.difundir_config(
                "escritura", quien, "importados")
        except Exception:  # noqa: BLE001
            pass

    # ── 3c. Constantes de faceplate ─────────────────────────────────
    # También antes de las pantallas: si un id de constante ya estaba
    # ocupado aquí, nace con otro y hay que reescribir `constante|<id>`
    # en los widgets. Apuntan a su faceplate con el id que tenga AQUÍ.
    c_creadas, mapa_const, c_conflictos = importar_constantes(
        getattr(request.app.state, "constantes_store", None),
        cuerpo.constantes, mapa)

    # ── 4. Crear. Si algo falla, se deshace ──────────────────────
    creadas: List[str] = []
    try:
        await proyectos.crear(proyecto_id, nombre_final, quien)
        for nuevo, etiqueta, pantalla in destinos:
            await almacen.crear(nuevo, etiqueta, quien, proyecto_id)
            creadas.append(nuevo)
            widgets = remapear_pantallas(pantalla.get("widgets", []), mapa)
            widgets = remapear_variables(widgets, mapa_plc)
            widgets = remapear_constantes(widgets, mapa_const)
            await almacen.guardar_todo(
                nuevo, widgets, pantalla.get("canvas") or {},
                None,          # version=None: acaba de nacer, no hay conflicto
                quien,
                # El tipo de faceplate y sus parámetros, tal como estaban.
                faceplate=pantalla.get("faceplate"),
            )
    except HTTPException:
        await _deshacer_importacion(proyectos, almacen, proyecto_id, creadas)
        raise
    except Exception as exc:  # noqa: BLE001
        await _deshacer_importacion(proyectos, almacen, proyecto_id, creadas)
        logger.exception("Importación fallida de '%s'", proyecto_id)
        raise HTTPException(
            500, f"No se pudo importar el proyecto: {exc}. No se ha creado "
                 f"nada; el equipo se queda como estaba.")

    # ── 5. Widgets personalizados ────────────────────────────────
    #
    # Va DESPUÉS y fuera del deshacer a propósito: si el proyecto ya está
    # creado, no llevarse un widget es un problema pequeño y visible (una
    # caja vacía) mientras que tirar el proyecto entero por eso sería una
    # sorpresa desproporcionada. Se cuenta lo que pasó y se sigue.
    importados, omitidos, fallidos = importar_widgets(
        getattr(request.app.state, "widget_store", None),
        cuerpo.widgets_personalizados, quien,
    )

    # La paleta de widgets de este proyecto (categorías y dónde va cada
    # widget), ya con los widgets personalizados en el almacén.
    r_cats = importar_categorias(
        getattr(request.app.state, "categorias_store", None), proyecto_id,
        cuerpo.categorias, quien)
    if r_cats["categorias"] or r_cats["asignadas"]:
        try:
            await request.app.state.manager.difundir_config(
                "categorias", quien, "importadas")
        except Exception:  # noqa: BLE001
            pass

    # Los grupos de la barra: el proyecto acaba de nacer, así que no hay
    # nada con lo que chocar; se recrean en su orden y cada pantalla va al
    # suyo (con el id que le haya tocado aquí).
    r_grupos = importar_grupos(
        getattr(request.app.state, "grupos_store", None), proyecto_id,
        cuerpo.grupos, mapa, quien,
    )
    if r_grupos["grupos"]:
        try:
            await request.app.state.manager.difundir_config(
                "grupos", quien, "importados")
        except Exception:  # noqa: BLE001
            pass

    # Flujos (conexiones, grupos de historización, consultas) y datos de BD
    # (alarmas, recetas). Fuera del deshacer por lo mismo que los widgets:
    # el proyecto ya está, y lo que falle aquí se cuenta y se sigue.
    st = request.app.state
    db_manager = getattr(st, "db_manager", None)
    r_flujos = await importar_flujos(
        getattr(db_manager, "_store", None) if db_manager else None,
        getattr(st, "historizador", None), cuerpo.flujos, mapa_plc, quien)
    usos_receta: tuple = (set(), set())
    for _nuevo, _etiqueta, pantalla in destinos:
        referencias_receta(pantalla.get("widgets", []), *usos_receta)
    r_datos = await importar_datos_bd(
        getattr(st, "crud_manager", None), db_manager, st.settings,
        cuerpo.datos_bd, usos_receta, mapa_plc,
        db_recetas_aqui=db_recetas or "")

    # ── Las recetas de los widgets, con los ids que tienen AQUÍ ──────
    #
    # Las filas de receta entran renumeradas: la receta 10 del fichero
    # puede ser aquí la 1. Los widgets guardan esos números (`receta.id` y
    # `receta:<r>:<e>`), así que hay que reescribirlos, o cada «Campo de
    # receta» amanece enlazado a la receta que casualmente tenga su número
    # viejo. Va en una segunda pasada, y no al crear las pantallas, porque
    # los ids nuevos no se conocen hasta que las filas están en la base — y
    # eso se hace con el proyecto ya creado, a propósito (ver arriba).
    r_recetas = {"base": "", "recetas": 0, "enlaces": 0, "sin_destino": 0,
                 "sin_importar": 0, "pantallas": 0}
    info_recetas = r_datos.get("recetas") or {}
    r_recetas["base"] = str(info_recetas.get("base") or "")
    if info_recetas.get("base") and (usos_receta[0] or usos_receta[1]):
        for pid in creadas:
            doc = almacen.obtener(pid)
            if doc is None:
                continue
            cuenta: Dict[str, int] = {}
            widgets = remapear_recetas(doc.get("widgets") or [],
                                       info_recetas, cuenta)
            if not (cuenta.get("recetas") or cuenta.get("enlaces")
                    or cuenta.get("sin_destino")):
                # Nada que escribir. `sin_importar` no cambia el widget.
                r_recetas["sin_importar"] += cuenta.get("sin_importar", 0)
                continue
            try:
                await almacen.guardar_todo(pid, widgets, None, None, quien)
            except Exception as exc:  # noqa: BLE001
                # El proyecto está importado; esta pantalla se queda con los
                # ids del fichero y se dice, que es mejor que tirarlo todo.
                logger.error("No se pudieron reenlazar las recetas de '%s': "
                             "%s", pid, exc)
                r_recetas["sin_importar"] += (
                    cuenta.get("recetas", 0) + cuenta.get("enlaces", 0)
                    + cuenta.get("sin_importar", 0))
                continue
            r_recetas["pantallas"] += 1
            for k in ("recetas", "enlaces", "sin_destino", "sin_importar"):
                r_recetas[k] += cuenta.get(k, 0)
        if r_recetas["pantallas"]:
            logger.info(
                "Proyecto '%s': recetas reenlazadas en %d pantalla(s) "
                "(%d widgets, %d enlaces; %d sin destino, %d sin importar).",
                proyecto_id, r_recetas["pantallas"], r_recetas["recetas"],
                r_recetas["enlaces"], r_recetas["sin_destino"],
                r_recetas["sin_importar"])
    if r_datos.get("ok") and r_datos.get("totales", {}).get("insertadas"):
        # El motor de alarmas tiene las reglas en memoria, y las vistas de
        # alarmas y recetas se leen al abrirlas: que se enteren.
        motor = getattr(st, "motor_alarmas", None)
        if motor is not None:
            try:
                await motor.recargar()
            except Exception:  # noqa: BLE001
                pass
        try:
            await st.manager.difundir_config("datos", quien, "importados")
        except Exception:  # noqa: BLE001
            pass

    # Y las variables internas, con el mismo criterio: las que ya existan aquí
    # se dejan como están —el widget se enlaza a la que hay, que es lo que su
    # nombre dice— y solo se crean las que faltan.
    v_nuevas, v_existentes, v_conflictos = importar_internas(
        getattr(request.app.state, "internas_store", None),
        getattr(cuerpo, "variables_internas", None) or [], quien,
    )

    # Los permisos del runtime que traiga el fichero. Nunca pisan lo que ya
    # esté configurado aquí (ver `PermisosStore.importar`).
    r_permisos: Dict[str, Any] = {"widgets": 0, "categorias": [],
                                  "categorias_respetadas": [], "cuentas": [],
                                  "cuentas_respetadas": []}
    almacen_permisos = getattr(st, "permisos_store", None)
    if almacen_permisos is not None and cuerpo.permisos:
        try:
            r_permisos = almacen_permisos.importar(
                cuerpo.permisos, mapa, creadas)
            if (r_permisos["widgets"] or r_permisos["categorias"]
                    or r_permisos["cuentas"]):
                await st.manager.difundir_config("permisos", quien,
                                                 "importados")
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudieron importar los permisos: %s", exc)

    _auditar(request, "proyecto.importado", sesion, proyecto_id,
             {"pantallas": len(creadas), "widgets_nuevos": importados,
              "widgets_ya_existentes": omitidos,
              "variables_nuevas": v_nuevas,
              "plcs_creados": r_plcs["creados"],
              "plcs_omitidos": r_plcs["omitidos"]})
    await _difundir(request, "proyecto.updated", proyecto_id, quien,
                    {"accion": "proyecto_importado",
                     "pantallas": len(creadas)})

    return {
        "ok": True,
        "proyecto_id": proyecto_id,
        "nombre": nombre_final,
        "pantallas": creadas,
        "num_pantallas": len(creadas),
        # Para que la vista pueda decir "se renombraron 2 pantallas porque ya
        # existían" en vez de dejar que el usuario lo descubra solo.
        "renombradas": mapa,
        "widgets_importados": importados,
        "widgets_ya_existentes": omitidos,
        "widgets_con_error": fallidos,
        "variables_importadas": v_nuevas,
        "variables_ya_existentes": v_existentes,
        # Variables cuyo TIPO no coincide con el de aquí. Se enlazan igual
        # —la clave es la misma— y el widget enseñará algo sin sentido sin dar
        # error: es el único caso en que callarse haría daño.
        "variables_en_conflicto": v_conflictos,
        # PLC: qué se dio de alta, qué ya estaba, qué no se pudo (y por qué),
        # y los ids que cambiaron (los enlaces ya van reescritos).
        "plcs_creados": r_plcs["creados"],
        "plcs_ya_existentes": r_plcs["ya_existentes"],
        "plcs_omitidos": r_plcs["omitidos"],
        "plcs_renombrados": mapa_plc,
        "catalogos_importados": r_plcs["catalogos"],
        "escritura_habilitada": r_plcs["escritura"],
        # Carpetas de la barra recreadas y pantallas colocadas en ellas.
        "grupos_importados": r_grupos["grupos"],
        "pantallas_agrupadas": r_grupos["asignadas"],
        # Faceplates: constantes creadas (y renombradas) y paleta.
        "constantes_importadas": c_creadas,
        "constantes_renombradas": mapa_const,
        "constantes_en_conflicto": c_conflictos,
        "categorias_importadas": r_cats["categorias"],
        "widgets_categorizados": r_cats["asignadas"],
        # Flujos: lo que entró, lo que ya estaba y lo que no pudo.
        "conexiones_nuevas": r_flujos["conexiones_nuevas"],
        "conexiones_existentes": r_flujos["conexiones_existentes"],
        "conexiones_renombradas": r_flujos["conexiones_renombradas"],
        "grupos_historian_nuevos": r_flujos["grupos_nuevos"],
        "grupos_historian_existentes": r_flujos["grupos_existentes"],
        # Grupos que apuntaban a una conexión importada sin contraseña y se
        # han pasado a la conexión de aquí que lleva a esa misma base.
        "grupos_historian_reapuntados": r_flujos.get("grupos_reapuntados", []),
        "consultas_nuevas": r_flujos["consultas_nuevas"],
        "consultas_existentes": r_flujos["consultas_existentes"],
        "flujos_omitidos": r_flujos["omitidos"],
        # Alarmas y recetas: el informe de la migración (por tabla).
        "datos_bd": {
            "ok": bool(r_datos.get("ok")),
            "db_id": r_datos.get("db_id", ""),
            # La base en la que entraron las RECETAS (la de quien importa).
            "db_recetas": r_datos.get("db_recetas", "") or r_datos.get("db_id", ""),
            "mensaje": r_datos.get("mensaje", ""),
            "totales": r_datos.get("totales", {}),
            "tablas": r_datos.get("tablas", []),
            # Columnas que a la base de aquí le faltan y no se pudieron
            # añadir (el usuario del HMI no tiene permiso de estructura):
            # la vista ofrece añadirlas con una cuenta de administrador.
            "esquema_pendiente": r_datos.get("esquema_pendiente", []),
        },
        # Widgets de receta: cuántos se reenlazaron a las recetas de aquí
        # (`recetas` = widgets con su receta, `enlaces` = variables
        # `receta:r:e`), y lo que conviene decir:
        #   sin_destino    apuntaban a algo que el fichero no trae (ya
        #                  estaba roto en origen); se han dejado sin receta.
        #   sin_importar   su receta venía pero no entró en la base de
        #                  aquí; siguen con el id del fichero.
        #   no_importadas  bases del fichero cuyas recetas no se trajeron
        #                  porque el proyecto no las usa.
        #   sobrantes      recetas que ya estaban aquí y tienen elementos
        #                  que el fichero no trae (no se tocan).
        #   solo_aqui      recetas de la base de aquí que el fichero no
        #                  trae: de otro proyecto, o de una versión
        #                  anterior de este (tampoco se tocan).
        "recetas_enlazadas": {
            **r_recetas,
            "no_importadas": list(info_recetas.get("no_importadas") or []),
            "sobrantes": list(info_recetas.get("sobrantes") or []),
            "solo_aqui": list(info_recetas.get("solo_aqui") or []),
        },
        # Permisos del runtime: qué entró y qué se respetó de lo de aquí.
        "permisos": r_permisos,
    }


async def _deshacer_importacion(proyectos, almacen, proyecto_id: str,
                                creadas: List[str]) -> None:
    """
    Quita lo que se llegó a crear. Best effort: si falla el deshacer no se
    puede hacer mucho más que dejarlo dicho en el log.
    """
    for pid in creadas:
        try:
            await almacen.borrar(pid, en_cascada=True)
        except Exception:  # noqa: BLE001
            logger.error("No se pudo deshacer la pantalla '%s'.", pid)
    try:
        await proyectos.borrar(proyecto_id)
    except Exception:  # noqa: BLE001
        logger.error("No se pudo deshacer el proyecto '%s'.", proyecto_id)
