# -*- coding: utf-8 -*-
"""
escritura_routes.py
===================
Escribir valores en el PLC, y decidir en qué se puede escribir.

    POST   /escritura                    escribir uno o varios tags
    GET    /escritura/permitidos         lista blanca actual
    PUT    /escritura/permitidos         habilitar un tag (o cambiar límites)
    PUT    /escritura/permitidos/lote    habilitar varios de una vez
    POST   /escritura/permitidos/quitar  deshabilitar uno o varios (tag en el CUERPO)
    DELETE /escritura/permitidos/{...}   deshabilitar uno (tag en la ruta; ver abajo)
    GET    /escritura/candidatos         tags del PLC que se PODRÍAN habilitar

POR QUÉ LA ESCRITURA VA EN SU PROPIO MÓDULO
-------------------------------------------
Todo lo demás de esta API lee. Esto es lo único que mueve cosas en la planta,
y separarlo hace evidente dónde está el riesgo: al revisar permisos, auditoría
o el registro de un incidente, se mira un fichero y no siete.

TRES CANDADOS, Y NINGUNO SOBRA
------------------------------
1. ROL. Solo `Supervisor` y `Administradores`. Un operario con rol `Usuarios`
   ve la planta y opera la vista, pero no fuerza valores por la API.
2. LISTA BLANCA con rangos. El tag tiene que estar habilitado a mano. Que el
   servidor OPC UA lo declare escribible no basta: declara escribibles muchas
   más variables de las que tiene sentido tocar desde un HMI.
3. AUDITORÍA. Cada escritura queda registrada con quién, qué, valor anterior y
   valor nuevo. Si mañana hay que explicar por qué una línea se paró a las
   03:14, esto es lo que lo responde.

El tipo de dato lo valida `drivers/escritura.py` antes de salir a la red, y el
valor escrito se RELEE del PLC para confirmarlo. Un PLC puede aceptar una
escritura y guardar otra cosa.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.auth_routes import exigir_permiso, exigir_rol, usuario_de
from app.core.auth_manager import Sesion
from app.core.escritura_store import ErrorDeRango, TagNoEscribible
from app.drivers.escritura import ErrorDeTipo, es_escribible

logger = logging.getLogger("escritura_routes")

router = APIRouter()
TAG = ["Escritura en el PLC"]

# Quién CONFIGURA la escritura: habilitar un tag, ponerle límites. Eso sigue
# siendo cosa de una categoría fija.
ROL_ESCRITURA = "Administradores"

# Quién ESCRIBE, en cambio, ya no sale de una categoría fija sino de los
# permisos del runtime (Cuentas → Permisos en el runtime; ver
# `app/core/permisos_store.py`). Hay dos maneras de poder escribir:
#
#   plc.escribir      operar: cualquier tag habilitado para escritura;
#   receta.escribir   \  solo los tags que son ELEMENTOS DE UNA RECETA, que
#   receta.cargar     /  es lo que escriben un «Campo de receta», «Aplicar
#                        todos» y «Cargar receta».
#
# Con los valores de fábrica las tienen Supervisor y Administradores, que
# son justo los que podían escribir cuando esto era `exigir_rol`.
PERMISO_OPERAR = "plc.escribir"
PERMISOS_DE_RECETA = ("receta.escribir", "receta.cargar")
PERMISOS_DE_ESCRITURA = (PERMISO_OPERAR,) + PERMISOS_DE_RECETA

# Los tags de los elementos de receta de cada base, recordados un momento:
# «Cargar receta» manda decenas de escrituras seguidas y no hace falta leer
# la tabla en cada una. db_id -> (cuándo, tags).
_VIGENCIA_TAGS_RECETA_S = 10.0
_tags_de_receta: Dict[str, Tuple[float, Set[str]]] = {}


async def _tags_que_son_de_receta(app, db_recetas: str) -> Set[str]:
    """`{"<plc>|<tag>", ...}` de todos los elementos de receta de esa base."""
    crud = getattr(app.state, "crud_manager", None)
    if crud is None:
        return set()
    try:
        db_id = crud._db_id(db_recetas or None)
    except Exception:  # noqa: BLE001
        return set()
    cuando, tags = _tags_de_receta.get(db_id, (0.0, set()))
    if time.monotonic() - cuando < _VIGENCIA_TAGS_RECETA_S:
        return tags
    tags = set()
    try:
        desde = 0
        while True:
            pagina = await crud.listar(
                "receta_elementos", db_id, {}, None, None, "id", False,
                500, desde)
            for fila in pagina.get("filas") or []:
                tag = str(fila.get("tag") or "").strip()
                if tag:
                    tags.add(tag)
            if len(pagina.get("filas") or []) < 500:
                break
            desde += 500
    except Exception as exc:  # noqa: BLE001
        # Sin poder leerlos no se puede afirmar que ningún tag sea de
        # receta: se deniega (y no se guarda, para reintentar a la próxima).
        logger.warning("No se pudieron leer los elementos de receta de "
                       "'%s': %s", db_id, exc)
        return set()
    _tags_de_receta[db_id] = (time.monotonic(), tags)
    return tags


async def motivo_para_no_escribir(app, categoria: str, usuario: str,
                                  escrituras: List[dict],
                                  db_recetas: str = "") -> str:
    """
    Por qué esta cuenta NO puede hacer estas escrituras, o `""` si puede.

    Es la regla de arriba, en un solo sitio para `POST /escritura` y para el
    `write` del WebSocket. No mira si el tag está habilitado ni sus límites:
    eso lo hace después `PlcManager.escribir_tags`, para todo el mundo.
    """
    store = getattr(app.state, "permisos_store", None)
    if store is None:
        from app.core.auth_manager import tiene_permiso
        return ("" if tiene_permiso(categoria, ROL_ESCRITURA) else
                f"Tu categoría ('{categoria}') no permite escribir en el PLC.")
    if store.puede(categoria, usuario, PERMISO_OPERAR):
        return ""
    if not any(store.puede(categoria, usuario, c) for c in PERMISOS_DE_RECETA):
        return ("Tu cuenta no tiene permiso para escribir en el PLC. Lo da "
                "un Supervisor en Cuentas → Permisos en el runtime.")
    de_receta = await _tags_que_son_de_receta(app, db_recetas)
    fuera = [f"{e.get('plc_id')}|{e.get('tag')}" for e in escrituras
             if f"{e.get('plc_id')}|{e.get('tag')}" not in de_receta]
    if fuera:
        return ("Tu cuenta solo puede escribir en los campos de receta, y "
                f"«{fuera[0]}» no es un elemento de ninguna receta. Para lo "
                "demás hace falta el permiso «Operar: escribir en el PLC».")
    return ""


def _permitidos(request: Request):
    store = getattr(request.app.state, "escritura_store", None)
    if store is None:
        raise HTTPException(503, "El almacén de escritura no está disponible.")
    return store


def _manager(request: Request):
    m = getattr(request.app.state, "plc_manager", None)
    if m is None:
        raise HTTPException(503, "El gestor de PLCs no está disponible.")
    return m


async def _avisar_cambio(request: Request, sesion, accion: str) -> None:
    """
    Avisa a TODAS las vistas abiertas de que cambió la lista blanca.

    POR QUÉ. Cada vista guarda una copia de la lista (para marcar en el
    Diseñador qué variables admiten escritura y avisar antes de mandar). Esa
    copia solo se renovaba en la pestaña que hacía el cambio. En cualquier
    otra —otro equipo, otra ventana, o la misma después de importar un
    proyecto— un tag recién habilitado seguía saliendo como «no habilitado
    para escritura» hasta recargar o hasta que alguien lo quitaba y lo volvía
    a poner. Con este aviso se enteran todas, al momento.

    Dice QUÉ cambió, no CÓMO (ver `difundir_config`): cada vista vuelve a
    pedir la lista. Nunca lanza: el cambio ya está guardado, y que falle un
    aviso no puede convertirlo en un error.
    """
    try:
        await request.app.state.manager.difundir_config(
            "escritura", usuario_de(sesion), accion)
    except Exception as exc:  # noqa: BLE001
        logger.debug("No se pudo avisar del cambio en la lista de escritura: %s", exc)


def _todas_habilitadas(handler, store, plc_id: str) -> bool:
    """¿Están habilitadas todas las variables escribibles de ese PLC?"""
    return store.todas_habilitadas(
        plc_id, [t.full_name for t in handler._tags if es_escribible(t.data_type)])


def _auditar(request: Request, accion: str, sesion, recurso: str,
             detalle: dict, resultado: str = "ok") -> None:
    aud = getattr(request.app.state, "auditoria", None)
    if aud is not None:
        aud.registrar(accion, recurso=recurso, detalle=detalle,
                      resultado=resultado, sesion=sesion)


# ====================================================================== #
# Modelos
# ====================================================================== #
class UnaEscritura(BaseModel):
    plc_id: str = Field(..., description="Id del PLC, como en `GET /plcs`.")
    tag: str = Field(
        ...,
        description="Nombre completo del tag (`DB_snap7.setpoint_temp`) o su "
                    "`node_id`. Se aceptan los dos.")
    valor: Any = Field(
        ...,
        description="Valor a escribir. Se convierte al tipo real del tag; si "
                    "no encaja, se rechaza sin tocar el PLC.")


class PeticionEscritura(BaseModel):
    escrituras: List[UnaEscritura] = Field(
        ...,
        description="Uno o varios tags. Si son varios y alguno falla, los ya "
                    "escritos se restauran a su valor anterior.")
    db_recetas: Optional[str] = Field(
        default=None,
        description="Solo lo usan los widgets de receta: la base de datos "
                    "donde están sus recetas. Sirve para comprobar que el "
                    "tag es un elemento de receta cuando la cuenta puede "
                    "escribir en recetas pero no operar el resto. Vacío = "
                    "la base del HMI.")


class TagPermitido(BaseModel):
    plc_id: str
    tag: str
    minimo: Optional[float] = Field(
        default=None,
        description="Valor mínimo admitido. `null` = sin límite inferior. "
                    "Solo aplica a tags numéricos.")
    maximo: Optional[float] = Field(default=None, description="Valor máximo admitido.")
    descripcion: str = Field(
        default="",
        description="Texto para la interfaz: «Consigna de temperatura de la "
                    "Cuba 1» dice mucho más que «DB_snap7.sp_t1».")


# ====================================================================== #
# Escribir
# ====================================================================== #
@router.post(
    "/escritura",
    tags=TAG,
    summary="Escribir uno o varios tags del PLC",
    description=
    "Escribe valores en el PLC. Funciona igual para Siemens S7-1500 y para "
    "Bosch Rexroth ctrlX: los dos hablan OPC UA por debajo.\n\n"
    "**Antes de escribir nada** se valida TODO el lote: que cada tag exista, "
    "que esté habilitado, que el valor encaje con su tipo y que respete sus "
    "límites. Si algo no cuadra, no se manda ni un paquete al PLC.\n\n"
    "**Si un tag del lote falla a mitad**, los ya escritos se restauran a su "
    "valor anterior, en orden inverso.\n\n"
    "**Cada valor se relee del PLC** después de escribirlo. El campo "
    "`coincide` dice si el PLC guardó exactamente lo que se pidió: puede que "
    "no, si un bloque del programa gobierna esa variable.",
    responses={
        200: {"content": {"application/json": {"example": {
            "ok": True, "escrituras": 1,
            "resultados": [{
                "plc_id": "siemens_1", "tag": "DB_snap7.setpoint_temp",
                "solicitado": 65, "escrito": 65.0, "confirmado": 65.0,
                "data_type": "Float", "anterior": 20.0,
                "coincide": True, "ok": True}],
            "usuario": "hugo", "timestamp": "2026-09-09T10:12:03+00:00"}}}},
        400: {"description": "Tipo de dato incorrecto o valor fuera de rango."},
        403: {"description": "El tag no está habilitado para escritura, o el PLC la rechazó."},
        404: {"description": "No existe ese PLC o ese tag."},
        409: {"description": "El PLC no está conectado."},
    },
)
async def escribir(
    request: Request,
    cuerpo: PeticionEscritura = Body(..., examples=[{
        "escrituras": [
            {"plc_id": "siemens_1", "tag": "DB_snap7.setpoint_temp", "valor": 65.0},
            {"plc_id": "siemens_1", "tag": "DB_snap7.marcha", "valor": True},
        ]}]),
    sesion: Sesion = Depends(exigir_permiso(*PERMISOS_DE_ESCRITURA)),
) -> dict:
    usuario = usuario_de(sesion)
    peticion = [e.model_dump() for e in cuerpo.escrituras]

    # `sesion` es None solo si se dejó pasar sin ella (autenticación
    # desactivada o sistema sin cuentas): ahí no hay a quién preguntarle.
    if sesion is not None:
        motivo = await motivo_para_no_escribir(
            request.app, sesion.categoria, sesion.usuario, peticion,
            cuerpo.db_recetas or "")
        if motivo:
            _auditar(request, "plc.escritura.denegada", sesion, "escritura",
                     {"peticion": peticion, "motivo": motivo},
                     resultado="denegado")
            raise HTTPException(403, motivo)

    try:
        resultado = await _manager(request).escribir_tags(
            peticion, usuario=usuario, permitidos=_permitidos(request))
    except TagNoEscribible as exc:
        _auditar(request, "plc.escritura.denegada", sesion, "escritura",
                 {"peticion": peticion, "motivo": str(exc)}, resultado="denegado")
        raise HTTPException(403, str(exc))
    except ErrorDeRango as exc:
        _auditar(request, "plc.escritura.fuera_de_rango", sesion, "escritura",
                 {"peticion": peticion, "motivo": str(exc)}, resultado="rechazado")
        raise HTTPException(400, str(exc))
    except ErrorDeTipo as exc:
        raise HTTPException(400, str(exc))
    except KeyError as exc:
        raise HTTPException(404, str(exc).strip("'\""))
    except (ConnectionError, NotImplementedError) as exc:
        raise HTTPException(409, str(exc))
    except PermissionError as exc:
        # El PLC dijo que no. Se audita igual: un rechazo repetido del PLC es
        # una señal de que algo está mal configurado en el proyecto del autómata.
        _auditar(request, "plc.escritura.rechazada_por_plc", sesion, "escritura",
                 {"peticion": peticion, "motivo": str(exc)}, resultado="error")
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    # Se audita el ANTES y el DESPUÉS de cada tag. Sin el valor anterior, el
    # registro sirve para saber quién tocó algo, pero no para deshacerlo.
    _auditar(
        request,
        "plc.escritura" if resultado.get("ok") else "plc.escritura.fallida",
        sesion, "escritura",
        {"resultados": resultado.get("resultados"),
         "fallo_en": resultado.get("fallo_en"),
         "revertidos": resultado.get("revertidos"),
         "sin_revertir": resultado.get("sin_revertir")},
        resultado="ok" if resultado.get("ok") else "error",
    )
    return resultado


# ====================================================================== #
# Lista blanca
# ====================================================================== #
@router.get(
    "/escritura/permitidos",
    tags=TAG,
    summary="Tags habilitados para escritura",
    description="Lo único en lo que se puede escribir. Todo lo demás se "
                "rechaza con 403 aunque el PLC lo permita.",
)
async def listar_permitidos(
    request: Request,
    plc_id: str = Query(default="", description="Filtrar por PLC."),
) -> dict:
    store = _permitidos(request)
    return {"tags": store.listar(plc_id), **store.estado()}


@router.put(
    "/escritura/permitidos",
    tags=TAG,
    summary="Habilitar un tag para escritura",
    description=
    "Habilita un tag, o cambia sus límites si ya lo estaba.\n\n"
    "Los límites son la segunda red de seguridad. El tipo ya impide que un "
    "`Int16` desborde, pero que un valor QUEPA en un Int16 no significa que la "
    "máquina lo admita: 32000 cabe de sobra en una consigna de temperatura "
    "cuyo máximo real son 90 °C.\n\n"
    "En tags booleanos o de texto los límites se ignoran.",
    responses={400: {"description": "Tipo no soportado, o mínimo mayor que el máximo."},
               404: {"description": "Ese tag no existe en ese PLC."}},
)
async def habilitar(
    request: Request,
    cuerpo: TagPermitido = Body(..., examples=[{
        "plc_id": "siemens_1", "tag": "DB_snap7.setpoint_temp",
        "minimo": 40.0, "maximo": 90.0,
        "descripcion": "Consigna de temperatura · Cuba 1"}]),
    sesion: Sesion = Depends(exigir_rol(ROL_ESCRITURA)),
) -> dict:
    manager = _manager(request)

    # Se comprueba contra el PLC REAL, no se acepta a ciegas. Habilitar un tag
    # mal escrito crearía una entrada que nunca serviría para nada, y el error
    # solo aparecería el día que alguien intentara usarla.
    handler = manager._handlers.get(cuerpo.plc_id)
    if handler is None:
        raise HTTPException(404, f"No hay ningún PLC con id '{cuerpo.plc_id}'.")
    info = handler.buscar_tag(cuerpo.tag)
    if info is None:
        raise HTTPException(
            404, f"El tag '{cuerpo.tag}' no existe en el PLC "
                 f"'{cuerpo.plc_id}'. Míralos con GET /tags?plc={cuerpo.plc_id}.")

    if not es_escribible(info.data_type):
        raise HTTPException(
            400, f"El tag '{info.full_name}' es de tipo '{info.data_type}', que "
                 f"no se puede escribir (estructuras, arrays y binarios "
                 f"quedan fuera a propósito).")

    if not handler.soporta_escritura():
        raise HTTPException(
            400, f"El PLC '{cuerpo.plc_id}' usa un driver que no sabe escribir.")

    try:
        entrada = _permitidos(request).habilitar(
            plc_id=cuerpo.plc_id, tag=info.full_name, node_id=info.node_id,
            data_type=info.data_type, minimo=cuerpo.minimo, maximo=cuerpo.maximo,
            descripcion=cuerpo.descripcion, usuario=usuario_de(sesion))
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    _auditar(request, "plc.escritura.habilitada", sesion, info.full_name,
             {"plc_id": cuerpo.plc_id, "minimo": cuerpo.minimo,
              "maximo": cuerpo.maximo, "data_type": info.data_type})
    await _avisar_cambio(request, sesion, "habilitado")
    return {"ok": True, "tag": entrada.publico(),
            "mensaje": f"'{info.full_name}' habilitado para escritura."}


class LoteTags(BaseModel):
    plc_id: str = Field(..., min_length=1)
    tags: List[str] = Field(..., max_length=20000,
                            description="Nombres completos de los tags.")


@router.put(
    "/escritura/permitidos/lote",
    tags=TAG,
    summary="Habilitar varios tags de una vez",
    description="Lo que hace «Habilitar todas» en Configuración → Escritura. "
                "Cada tag se comprueba contra el PLC igual que uno suelto; los "
                "que no existen o no son de un tipo escribible se SALTAN y se "
                "devuelven en `omitidos`, sin tumbar el resto. Los que ya "
                "estaban habilitados conservan sus límites.",
)
async def habilitar_lote(
    request: Request,
    cuerpo: LoteTags,
    sesion: Sesion = Depends(exigir_rol(ROL_ESCRITURA)),
) -> dict:
    handler = _manager(request)._handlers.get(cuerpo.plc_id)
    if handler is None:
        raise HTTPException(404, f"No hay ningún PLC con id '{cuerpo.plc_id}'.")
    if not handler.soporta_escritura():
        raise HTTPException(
            400, f"El PLC '{cuerpo.plc_id}' usa un driver que no sabe escribir.")

    entradas: List[dict] = []
    omitidos: List[dict] = []
    for tag in dict.fromkeys(cuerpo.tags):  # sin repetidos, en orden
        info = handler.buscar_tag(tag)
        if info is None:
            omitidos.append({"tag": tag, "motivo": "no existe en el PLC"})
            continue
        if not es_escribible(info.data_type):
            omitidos.append({"tag": tag, "motivo": f"tipo {info.data_type} no escribible"})
            continue
        entradas.append({"tag": info.full_name, "node_id": info.node_id,
                         "data_type": info.data_type})

    try:
        nuevos = _permitidos(request).habilitar_lote(
            cuerpo.plc_id, entradas, usuario=usuario_de(sesion))
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    if nuevos:
        _auditar(request, "plc.escritura.habilitada_lote", sesion, cuerpo.plc_id,
                 {"plc_id": cuerpo.plc_id, "habilitados": nuevos,
                  "ya_estaban": len(entradas) - nuevos, "omitidos": len(omitidos)})

    # «Habilitar todas» no es una foto del día en que se pulsa: si con este
    # lote quedan habilitadas TODAS las variables escribibles del PLC, las
    # que traiga un programa nuevo también entrarán solas (ver la cabecera
    # de escritura_store.py). Con un filtro puesto en la pantalla no quedan
    # todas, y entonces no se toca.
    store = _permitidos(request)
    auto_cambio = False
    if _todas_habilitadas(handler, store, cuerpo.plc_id):
        auto_cambio = store.fijar_automatico(
            cuerpo.plc_id, True, usuario=usuario_de(sesion))
        if auto_cambio:
            _auditar(request, "plc.escritura.automatico", sesion, cuerpo.plc_id,
                     {"plc_id": cuerpo.plc_id, "activo": True,
                      "motivo": "habilitar todas"})
    if nuevos or auto_cambio:
        await _avisar_cambio(request, sesion, "habilitados")
    return {"ok": True, "habilitados": nuevos,
            "ya_estaban": len(entradas) - nuevos, "omitidos": omitidos,
            "auto_nuevas": store.es_automatico(cuerpo.plc_id)}


@router.post(
    "/escritura/permitidos/quitar",
    tags=TAG,
    summary="Deshabilitar uno o varios tags",
    description="Como el DELETE, pero con el tag en el CUERPO. Un tag cuyo "
                "nombre lleva `/` («LINEA 3/4») no se puede poner en la ruta: "
                "el servidor decodifica el `%2F` antes de buscar la ruta, la "
                "dirección queda con un tramo de más y la petición acaba en la "
                "de la página del HMI, que solo admite GET (405). Es lo que usa "
                "el interruptor de cada fila y «Deshabilitar todas».",
)
async def deshabilitar_lote(
    request: Request,
    cuerpo: LoteTags,
    sesion: Sesion = Depends(exigir_rol(ROL_ESCRITURA)),
) -> dict:
    tags = list(dict.fromkeys(cuerpo.tags))
    store = _permitidos(request)
    quitados = store.deshabilitar_lote(cuerpo.plc_id, tags)
    if quitados:
        if len(tags) == 1:
            _auditar(request, "plc.escritura.deshabilitada", sesion, tags[0],
                     {"plc_id": cuerpo.plc_id})
        else:
            _auditar(request, "plc.escritura.deshabilitada_lote", sesion,
                     cuerpo.plc_id, {"plc_id": cuerpo.plc_id, "quitados": quitados})

    # «Deshabilitar todas» deshace también lo de las variables nuevas: quien
    # deja un PLC sin nada escribible no espera que lo siguiente que traiga
    # un programa entre habilitado. Quitar UN tag (el interruptor de su
    # fila) no lo toca: ese tag se queda fuera y lo nuevo sigue entrando.
    auto_cambio = False
    if (quitados and len(tags) > 1 and store.es_automatico(cuerpo.plc_id)
            and not store.listar(cuerpo.plc_id)):
        auto_cambio = store.fijar_automatico(
            cuerpo.plc_id, False, usuario=usuario_de(sesion))
        _auditar(request, "plc.escritura.automatico", sesion, cuerpo.plc_id,
                 {"plc_id": cuerpo.plc_id, "activo": False,
                  "motivo": "deshabilitar todas"})
    if quitados or auto_cambio:
        await _avisar_cambio(request, sesion, "deshabilitados")
    return {"ok": True, "quitados": quitados, "no_estaban": len(tags) - quitados,
            "auto_nuevas": store.es_automatico(cuerpo.plc_id)}


class AutoNuevas(BaseModel):
    plc_id: str = Field(..., min_length=1)
    activo: bool = Field(
        ..., description="`true`: las variables nuevas de ese PLC quedan "
                         "habilitadas para escritura en cuanto se descubren.")


@router.put(
    "/escritura/automatico",
    tags=TAG,
    summary="Habilitar solas las variables nuevas de un PLC",
    description=
    "Decide qué pasa con las variables que aparezcan en ese PLC a partir de "
    "ahora (al cargarle un programa con bloques nuevos): con `activo: true` "
    "quedan habilitadas para escritura en cuanto el servidor las descubre; "
    "con `false`, hay que habilitarlas a mano como siempre.\n\n"
    "No cambia nada de lo que ya está en la lista: ni habilita las que hoy "
    "están deshabilitadas ni quita ninguna. Se activa solo al dejar "
    "habilitadas todas las variables del PLC con «Habilitar todas», y se "
    "apaga con «Deshabilitar todas».",
    responses={404: {"description": "No existe ese PLC."}},
)
async def fijar_automatico(
    request: Request,
    cuerpo: AutoNuevas,
    sesion: Sesion = Depends(exigir_rol(ROL_ESCRITURA)),
) -> dict:
    if _manager(request)._handlers.get(cuerpo.plc_id) is None:
        raise HTTPException(404, f"No hay ningún PLC con id '{cuerpo.plc_id}'.")
    store = _permitidos(request)
    if store.fijar_automatico(cuerpo.plc_id, cuerpo.activo,
                              usuario=usuario_de(sesion)):
        _auditar(request, "plc.escritura.automatico", sesion, cuerpo.plc_id,
                 {"plc_id": cuerpo.plc_id, "activo": cuerpo.activo})
        await _avisar_cambio(request, sesion, "automatico")
    return {"ok": True, "plc_id": cuerpo.plc_id,
            "auto_nuevas": store.es_automatico(cuerpo.plc_id)}


@router.delete(
    "/escritura/permitidos/{plc_id}/{tag}",
    tags=TAG,
    summary="Quitar un tag de la lista blanca",
    description="A partir de ese momento escribir en él devuelve 403. No "
                "cambia nada en el PLC: solo deja de estar permitido desde aquí.",
    responses={404: {"description": "Ese tag no estaba habilitado."}},
)
async def deshabilitar(
    request: Request,
    plc_id: str,
    tag: str,
    sesion: Sesion = Depends(exigir_rol(ROL_ESCRITURA)),
) -> dict:
    if not _permitidos(request).deshabilitar(plc_id, tag):
        raise HTTPException(404, f"'{tag}' no estaba habilitado en '{plc_id}'.")
    _auditar(request, "plc.escritura.deshabilitada", sesion, tag, {"plc_id": plc_id})
    await _avisar_cambio(request, sesion, "deshabilitado")
    return {"ok": True, "mensaje": f"'{tag}' ya no se puede escribir."}


@router.get(
    "/escritura/candidatos",
    tags=TAG,
    summary="Tags que se podrían habilitar",
    description=
    "Los tags del PLC cuyo tipo admite escritura, marcando cuáles están ya "
    "habilitados. Es lo que necesita la pantalla de configuración para "
    "ofrecer una lista en vez de obligar a teclear el nombre exacto — que es "
    "de donde salen las erratas que luego habilitan el tag equivocado.",
)
async def candidatos(
    request: Request,
    plc_id: str = Query(..., description="PLC del que listar los tags."),
    sesion: Sesion = Depends(exigir_rol(ROL_ESCRITURA)),
) -> dict:
    handler = _manager(request)._handlers.get(plc_id)
    if handler is None:
        raise HTTPException(404, f"No hay ningún PLC con id '{plc_id}'.")

    store = _permitidos(request)
    salida = []
    for t in handler._tags:
        if not es_escribible(t.data_type):
            continue
        ya = store.obtener(plc_id, t.full_name)
        salida.append({
            "tag": t.full_name, "node_id": t.node_id, "data_type": t.data_type,
            "db_name": t.db_name, "habilitado": ya is not None,
            "minimo": ya.minimo if ya else None,
            "maximo": ya.maximo if ya else None,
            "descripcion": ya.descripcion if ya else "",
        })
    return {"plc_id": plc_id, "num_candidatos": len(salida),
            "soporta_escritura": handler.soporta_escritura(),
            "auto_nuevas": store.es_automatico(plc_id),
            "candidatos": sorted(salida, key=lambda x: x["tag"])}
