# -*- coding: utf-8 -*-
"""
plc_manager.py
==============
Gestor MULTI-PLC. Es el nivel superior que:

  * Ejecuta el descubrimiento de PLCs (escaneo de subred + endpoints manuales).
  * Crea el DRIVER que corresponda a la marca de cada PLC y un
    SubscriptionHandler por cada uno:
        - 'siemens' -> OpcUaDriver  (S7-1500, DataBlocksGlobal, anónimo)
        - 'rexroth' -> RexrothDriver (ctrlX CORE, Datalayer/plc/app, user+pass)
  * Arranca todos los handlers (cada uno con su propio supervisor/reconexión).
  * Agrega el estado de todos los PLCs para el snapshot inicial y los endpoints
    REST (/health, /tags, /browse).
  * Opcionalmente re-escanea la red cada cierto tiempo para incorporar PLCs
    nuevos en caliente, sin reiniciar el servicio.

Un PLC caído o inaccesible NO afecta a los demás: cada handler es independiente.
Los PLCs Siemens y Rexroth pueden convivir en la misma sesión: como cada tag
va prefijado con el `plc_id`, la vista los muestra juntos sin colisiones.
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.config.settings import Settings
from app.core.claves import IndiceNombres, forma_canonica
from app.core.connection_manager import ConnectionManager
from app.core.plc_discovery import EndpointPlc, descubrir_plcs
from app.drivers.escritura import convertir
from app.drivers.opcua_driver import OpcUaDriver
from app.drivers.plc_driver import PlcDriver, TagInfo
from app.drivers.rexroth_driver import RexrothDriver


class _InternasComoPlc:
    """
    Las variables internas con la cara de un PLC, para `escribir_tags`.

    POR QUÉ EXISTE. Un widget que escribe (Switch, Botón, «Sumar») manda
    `{"plc_id": "interno", "tag": "modo", "valor": true}` por `/escritura`, y
    `escribir_tags` buscaba el handler de `interno` en `_handlers`… donde no
    hay ninguno: las internas viven en `InternasStore`, no en un handler. El
    resultado era un error seco —«No hay ningún PLC con id 'interno'»— y una
    variable interna que se podía LEER desde cualquier widget pero no ESCRIBIR
    desde ninguno. El código de abajo ya esperaba un handler con `es_interno`
    (ahí está el comentario de "la lista blanca no se aplica a las internas");
    esto es la pieza que faltaba.

    Implementa solo lo que `escribir_tags` toca: buscar el tag, leer el valor
    previo (para poder deshacer), escribir, y decir que sí sabe escribir y que
    sí está "conectado". No se registra en `_handlers` a propósito: allí
    saldría también en `/plcs`, en el snapshot (duplicando las internas, que
    ya se mezclan aparte) y en el descubrimiento.

    Escribir difunde el cambio con el MISMO mensaje que usa la pantalla de
    Variables (`como_mensaje`), así que el widget que lo pulsó y todos los
    demás paneles lo ven moverse al instante.
    """

    es_interno = True

    def __init__(self, store, manager: ConnectionManager) -> None:
        self._store = store
        self._manager = manager

    # -- lo que consulta la fase de validación --------------------------
    def soporta_escritura(self) -> bool:
        return True

    def is_plc_connected(self) -> bool:
        return True

    def buscar_tag(self, tag: str):
        from types import SimpleNamespace
        from app.core.internas_store import TIPOS, ErrorInterna
        try:
            v = self._store.obtener(tag)
        except ErrorInterna:
            return None
        return SimpleNamespace(
            full_name=v.nombre, node_id=v.nombre,
            data_type=TIPOS[v.tipo]["opc"],
        )

    # -- lo que usan las fases de lectura y escritura --------------------
    async def leer(self, node_id: str):
        from types import SimpleNamespace
        return SimpleNamespace(value=self._store.obtener(node_id).valor)

    async def escribir(self, node_id: str, valor):
        from types import SimpleNamespace
        v = self._store.fijar_valor(node_id, valor)
        try:
            await self._manager.broadcast(v.como_mensaje())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Interna '%s' escrita pero no difundida: %s",
                           node_id, exc)
        return SimpleNamespace(value=v.valor)

logger = logging.getLogger("plc_manager")

# Marcas soportadas.
VENDORS = ("siemens", "rexroth", "allenbradley")


def valor_coincide(confirmado, escrito) -> bool:
    """
    ¿El PLC se quedó con lo que se le escribió?

    Los DECIMALES se comparan con tolerancia, no con `==`. Un REAL del PLC es
    de 32 bits y guarda el decimal binario más cercano: se escribe 12.8585 y
    al releerlo vuelve 12.858499526977539. Es el mismo valor (la diferencia va
    en la 8.ª cifra), pero con `==` salía «el PLC no guardó ese valor». Una
    millonésima relativa cubre de sobra esa precisión, y un valor de verdad
    distinto (el programa lo pisó a 0 o a 13) sigue saliendo como distinto.

    Enteros, booleanos y textos se siguen comparando exactos.
    """
    if isinstance(confirmado, bool) or isinstance(escrito, bool):
        return confirmado == escrito
    if isinstance(confirmado, float) or isinstance(escrito, float):
        try:
            a, b = float(confirmado), float(escrito)
        except (TypeError, ValueError):
            return False
        return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-9)
    return confirmado == escrito


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _plc_id_desde(ep: EndpointPlc, usados: set) -> str:
    """
    Genera un identificador de PLC estable y único.
    Prioridad: nombre de aplicación saneado -> host. Añade sufijo si colisiona.
    """
    base = ep.nombre.strip() if ep.nombre else ""
    if not base:
        base = ep.host  # ej. 192.168.50.1
    # Saneado: espacios y caracteres problemáticos a '_'.
    base = (
        base.replace(" ", "_")
        .replace(":", "_")
        .replace("/", "_")
        .replace("\\", "_")
        .replace("\"", "")
        .replace("'", "")
    )
    plc_id = base
    i = 2
    while plc_id in usados:
        plc_id = f"{base}_{i}"
        i += 1
    usados.add(plc_id)
    return plc_id


class PlcManager:
    """Administra N PLCs en simultáneo."""

    def __init__(self, manager: ConnectionManager, settings: Settings) -> None:
        self._manager = manager
        self._settings = settings
        # Importación diferida para permitir inyectar otros drivers en el futuro.
        # plc_id -> SubscriptionHandler
        self._handlers: Dict[str, "object"] = {}
        self._ids_usados: set = set()
        self._running = False
        self._rescan_task = None

        # Las variables internas. Se INYECTA desde main.py en vez de crearse
        # aquí para no atar el gestor de PLCs a un almacén que no es suyo: el
        # PlcManager habla con autómatas, y lo único que hace con esto es
        # dejar que viajen en el mismo snapshot. Si no se inyecta, todo sigue
        # funcionando exactamente igual sin internas.
        self._internas = None
        self._constantes = None
        # La lista blanca de escritura y la auditoría, también inyectadas
        # desde main.py. Solo se usan para habilitar las variables NUEVAS de
        # un PLC que lo tiene pedido (ver `_catalogo_descubierto`); sin
        # ellas, nada se habilita solo.
        self.escritura_store = None
        self.auditoria = None

        # MULTIUSUARIO: la lista de PLCs se persiste para que un reinicio del
        # servicio no borre el trabajo de todos los usuarios a la vez.
        # `_endpoints` guarda el endpoint original de cada PLC gestionado
        # (incluidas las credenciales de Rexroth), indexado por plc_id.
        from app.core.plc_store import PlcStore

        self._store = PlcStore()
        self._endpoints: Dict[str, EndpointPlc] = {}

        # Catálogo de tags de cada PLC en disco: con el PLC apagado sus
        # variables siguen listadas (ver tags_store.py).
        from app.core.tags_store import TagsStore

        self._tags_store = TagsStore()

        # Qué variables de cada PLC usa el proyecto (pantallas, alarmas,
        # histórico). Lo pone `main.py` con `usar_tags_en_uso`; sin él no hay
        # preferencias y cada PLC reparte en el orden de su browse.
        self._tags_en_uso = None

        # Y qué hay EN PANTALLA ahora mismo: lo dice cada vista por su
        # WebSocket (ver `ConnectionManager.declarar_vista`). Cuando cambia
        # —alguien navega a otra pantalla— se avisa a los PLCs para que lean
        # ya lo que acaba de quedar a la vista.
        escuchar = getattr(manager, "al_cambiar_vista", None)
        if escuchar is not None:
            escuchar(self._vista_cambiada)

    def _persistir(self) -> None:
        """Vuelca a disco los PLCs gestionados actualmente."""
        self._store.guardar(list(self._endpoints.values()))

    # ------------------------------------------------------------------ #
    # Arranque / parada
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        """Descubre PLCs, crea un handler por cada uno y los arranca."""
        self._running = True

        # 1) PLCs guardados en disco. Van SIEMPRE, incluso con
        #    autostart_plcs=False: no son un descubrimiento automático, son los
        #    que alguien dio de alta explícitamente antes del reinicio.
        for ep in self._store.cargar():
            try:
                await self._añadir_plc(ep)
            except Exception as exc:  # noqa: BLE001
                logger.error("No se pudo restaurar el PLC %s: %s",
                             ep.endpoint, exc)

        if self._handlers:
            logger.info("Restaurados %d PLC(s) de la sesión anterior.",
                        len(self._handlers))

        # Modo manual: no descubrir nada más; el usuario los agrega desde la vista.
        if not self._settings.autostart_plcs:
            logger.info("autostart_plcs=False: sin descubrimiento automático. "
                        "Agrega PLCs desde la vista (POST /plcs o /discover).")
            if self._settings.discovery_interval and self._settings.discovery_interval > 0:
                self._rescan_task = asyncio.create_task(self._bucle_reescaneo())
            return

        endpoints = await descubrir_plcs(self._settings)
        # No duplicar los que ya se restauraron del disco.
        ya_estan = {h.endpoint for h in self._handlers.values()}
        endpoints = [ep for ep in endpoints if ep.endpoint not in ya_estan]

        # Lista blanca opcional: conectarse solo a los PLCs elegidos.
        incluir = self._settings.include_plcs
        if incluir:
            incluir_set = {x.strip() for x in incluir if x.strip()}
            antes = len(endpoints)
            endpoints = [ep for ep in endpoints if self._coincide(ep, incluir_set)]
            logger.info("Filtro include_plcs=%s: %d de %d PLCs seleccionados.",
                        incluir_set, len(endpoints), antes)

        if not endpoints:
            logger.warning(
                "No se seleccionó ningún PLC. El servicio queda a la espera; "
                "revisa PLC_STATIC_ENDPOINTS / PLC_DISCOVERY_SUBNET / PLC_INCLUDE_PLCS."
            )

        for ep in endpoints:
            await self._añadir_plc(ep)

        self._persistir()

        # Re-escaneo periódico opcional para detectar PLCs nuevos en caliente.
        if self._settings.discovery_interval and self._settings.discovery_interval > 0:
            self._rescan_task = asyncio.create_task(self._bucle_reescaneo())

        logger.info("PlcManager iniciado con %d PLC(s).", len(self._handlers))

    async def stop(self) -> None:
        """Detiene el re-escaneo y todos los handlers limpiamente."""
        self._running = False
        if self._rescan_task is not None:
            self._rescan_task.cancel()
            try:
                await self._rescan_task
            except asyncio.CancelledError:
                pass
        # Cerrar todos los handlers en paralelo.
        await asyncio.gather(
            *(h.stop() for h in self._handlers.values()),
            return_exceptions=True,
        )
        logger.info("PlcManager detenido.")

    def _settings_para(self, ep: EndpointPlc) -> Settings:
        """
        Copia de settings personalizada para ESTE PLC: su endpoint y, si es
        Rexroth, sus credenciales, app y programa. Se usa model_copy para no
        contaminar la configuración de los demás PLCs.
        """
        update: dict = {"opcua_endpoint": ep.endpoint, "vendor": ep.vendor}
        if ep.vendor == "rexroth":
            update.update({
                "rexroth_username": ep.usuario or self._settings.rexroth_username,
                "rexroth_password": ep.password or self._settings.rexroth_password,
                "rexroth_app": ep.app or self._settings.rexroth_app,
                "rexroth_program": ep.programa or self._settings.rexroth_program,
            })
        elif ep.vendor == "allenbradley":
            update["ab_slot"] = int(ep.slot or 0)
        elif ep.vendor == "siemens":
            transporte = (ep.transporte or self._settings.siemens_transporte
                          or "opcua").strip().lower()
            update["siemens_transporte"] = transporte
            if transporte == "s7comm":
                update.update({
                    "s7_rack": int(ep.rack or 0),
                    "s7_slot": int(ep.slot if ep.slot else self._settings.s7_slot),
                    "s7_tags": ep.s7_tags or self._settings.s7_tags,
                })
        return self._settings.model_copy(update=update)

    @staticmethod
    def _crear_driver(vendor: str, settings_plc: Settings) -> PlcDriver:
        """Instancia el driver que corresponde a la marca del PLC."""
        if vendor == "allenbradley":
            from app.drivers.ethernetip_driver import EthernetIpDriver
            return EthernetIpDriver(settings_plc)
        if vendor == "siemens" and (getattr(settings_plc, "siemens_transporte", "")
                                    or "").strip().lower() == "s7comm":
            from app.drivers.s7comm_driver import S7CommDriver
            return S7CommDriver(settings_plc)
        if vendor == "rexroth":
            # Data Layer REST (nuevo, por defecto) u OPC UA (el de antes).
            transporte = (getattr(settings_plc, "rexroth_transporte", "datalayer")
                          or "datalayer").strip().lower()
            if transporte == "opcua":
                return RexrothDriver(settings_plc)
            from app.drivers.ctrlx_datalayer_driver import CtrlxDatalayerDriver
            return CtrlxDatalayerDriver(settings_plc)
        return OpcUaDriver(settings_plc)

    async def _añadir_plc(self, ep: EndpointPlc) -> str:
        """Crea driver + handler para un endpoint, lo arranca y devuelve su id."""
        # Import local para evitar dependencias circulares y facilitar tests.
        from app.core.subscription_handler import SubscriptionHandler

        plc_id = _plc_id_desde(ep, self._ids_usados)
        settings_plc = self._settings_para(ep)

        driver = self._crear_driver(ep.vendor, settings_plc)
        handler = SubscriptionHandler(
            driver=driver,
            manager=self._manager,
            settings=settings_plc,
            plc_id=plc_id,
            endpoint=ep.endpoint,
            plc_nombre=ep.nombre,
            vendor=ep.vendor,
            # Para que, al terminar de conectar, difunda los tags a las
            # vistas ya abiertas (ver SubscriptionHandler._conectar_y_suscribir).
            snapshot_global=self.build_snapshot_message,
            tags_store=self._tags_store,
            # Para repartir los MonitoredItems cuando no caben todos: qué
            # usa el proyecto, qué necesita el servidor a todas horas y qué
            # hay en pantalla ahora mismo.
            prioridad=self.tags_en_uso_de,
            permanentes=self.tags_permanentes_de,
            a_la_vista=getattr(self._manager, "tags_a_la_vista", None),
            al_cambiar_catalogo=self._catalogo_descubierto,
        )
        self._handlers[plc_id] = handler
        self._endpoints[plc_id] = ep
        await handler.start()
        logger.info("PLC añadido: id=%s marca=%s endpoint=%s nombre=%s",
                    plc_id, ep.vendor, ep.endpoint, ep.nombre or "-")
        return plc_id

    # ------------------------------------------------------------------ #
    # Gestión en caliente desde la vista (REST)
    # ------------------------------------------------------------------ #
    async def add_plc_manual(
        self,
        host: str,
        puerto: int = 4840,
        vendor: str = "siemens",
        usuario: str = "",
        password: str = "",
        app: str = "",
        programa: str = "",
        slot: int = 0,
        rack: int = 0,
        transporte: str = "",
        s7_tags: str = "",
    ) -> dict:
        """
        Añade un PLC escrito por el usuario (IP, host o endpoint completo).

        Para `vendor='allenbradley'` basta la IP y el `slot` del procesador
        (0 en CompactLogix): EtherNet/IP no tiene credenciales.

        Para `vendor='siemens'` basta la IP (conexión anónima, como siempre).
        Para `vendor='rexroth'` solo son obligatorios `usuario` y `password`:
        si no se indican `app` y `programa`, se autodetectan al conectar.

        Devuelve {ok, plc_id, endpoint, vendor, mensaje}.
        """
        host = host.strip()
        if not host:
            return {"ok": False, "mensaje": "Indica una IP o endpoint."}

        vendor = (vendor or "siemens").strip().lower()
        if vendor not in VENDORS:
            return {"ok": False,
                    "mensaje": f"Marca desconocida '{vendor}'. Usa: {', '.join(VENDORS)}."}

        # Validación específica de Rexroth: el ctrlX no acepta sesiones anónimas.
        if vendor == "rexroth":
            usuario = (usuario or "").strip()
            password = password or ""
            programa = (programa or "").strip()
            app = (app or "Application").strip()
            if not usuario or not password:
                return {"ok": False,
                        "mensaje": "Un PLC Rexroth necesita usuario y contraseña."}
            # `app` y `programa` son OPCIONALES: si no llegan, el driver los
            # descubre solo navegando plc/app/<app>/sym/<programa>.

        transporte_dl = (vendor == "rexroth" and
                         (getattr(self._settings, "rexroth_transporte", "datalayer")
                          or "datalayer").strip().lower() != "opcua")
        transporte = (transporte or "").strip().lower()
        if vendor == "siemens" and transporte == "s7comm":
            # S7comm: s7://host:102/<rack>/<slot>. Sin OPC UA. La lista de
            # tags es obligatoria porque S7comm no descubre nada.
            from app.drivers.s7comm_driver import PUERTO_S7, parsear_tags
            if host.startswith("s7://"):
                resto = host[5:].split("/")
                host_solo = resto[0].split(":")[0]
                try:
                    rack = int(resto[1]); slot = int(resto[2])
                except (IndexError, ValueError):
                    pass
            else:
                host_solo = host.split("://")[-1].split("/")[0].split(":")[0]
            rack = int(rack or 0)
            slot = int(slot) if slot else int(self._settings.s7_slot)
            try:
                lista = parsear_tags(s7_tags)
            except ValueError as exc:
                return {"ok": False, "mensaje": f"Lista de tags: {exc}"}
            if not lista:
                return {"ok": False,
                        "mensaje": "S7comm necesita la lista de tags (nombre;DB1;"
                                   "offset;TIPO, una por línea): no puede "
                                   "descubrirlos solo como el OPC UA."}
            puerto = PUERTO_S7
            endpoint = f"s7://{host_solo}:{PUERTO_S7}/{rack}/{slot}"
        elif vendor == "allenbradley":
            # EtherNet/IP: enip://host:44818/<slot>. Un `enip://` completo
            # trae el slot; una IP pelada usa el que llega aparte.
            from app.drivers.ethernetip_driver import (
                PUERTO_ENIP, endpoint_enip, host_de, slot_de,
            )
            host_solo = host_de(host)
            if host.startswith("enip://"):
                slot = slot_de(host, slot)
            slot = int(slot or 0)
            if not puerto or puerto in (4840, 443):
                puerto = PUERTO_ENIP
            endpoint = endpoint_enip(host_solo, slot, puerto)
        elif host.startswith("opc.tcp://"):
            endpoint = host
            from app.core.plc_discovery import _host_puerto
            host_solo, puerto = _host_puerto(endpoint)
        elif transporte_dl:
            # Rexroth por Data Layer: el endpoint es HTTPS. La vista sigue
            # mandando 4840 por costumbre del OPC UA; ese puerto no significa
            # nada aquí, así que se sustituye por el HTTPS configurado.
            from app.drivers.ctrlx_datalayer_driver import host_de, puerto_de
            host_solo = host_de(host)
            p_expl = puerto_de(host, 0)
            if p_expl:
                puerto = p_expl
            elif not puerto or puerto == 4840:
                puerto = int(getattr(self._settings, "rexroth_https_port", 443))
            endpoint = f"https://{host_solo}:{puerto}"
        else:
            host_solo = host
            endpoint = f"opc.tcp://{host}:{puerto}"

        # Evitar duplicados por endpoint.
        for pid, h in self._handlers.items():
            if h.endpoint == endpoint:
                return {"ok": False, "plc_id": pid, "endpoint": endpoint,
                        "mensaje": f"Ese PLC ya está gestionado (id={pid})."}

        ep = EndpointPlc(endpoint=endpoint, host=host_solo, port=puerto,
                         nombre="", origen="manual", vendor=vendor,
                         usuario=usuario, password=password,
                         app=app, programa=programa, slot=int(slot or 0),
                         rack=int(rack or 0), transporte=transporte,
                         s7_tags=s7_tags or "")
        plc_id = await self._añadir_plc(ep)
        self._persistir()
        # Refrescar a todos los clientes conectados con un snapshot nuevo.
        await self._manager.broadcast(self.build_snapshot_message())
        return {"ok": True, "plc_id": plc_id, "endpoint": endpoint,
                "vendor": vendor,
                "mensaje": f"PLC {plc_id} ({vendor}) añadido; conectando..."}

    # ------------------------------------------------------------------ #
    # El "PLC" de las variables internas
    # ------------------------------------------------------------------ #
    async def registrar_interno(self, handler) -> None:
        """
        Mete las variables internas en la misma mesa que los PLCs.

        Con esto, un tag `interno|modo` sale en el snapshot, en `/tags`, en el
        árbol de exploración y en la escritura sin que ninguno de esos caminos
        tenga que enterarse de que existe una segunda clase de variable.

        SIN USO HOY. Las variables internas se resuelven por `usar_internas()`
        —el almacén se mezcla en `build_snapshot_message`— y no por un handler
        que se registre como PLC. Este camino se deja porque no estorba y es
        el que haría falta si algún día las internas necesitaran su propio
        ciclo de vida (arranque, parada, reconexión) como un PLC de verdad.
        """
        self._handlers[handler.plc_id] = handler
        await handler.start()
        logger.info("Variables internas registradas como PLC '%s'.", handler.plc_id)

    async def _catalogo_descubierto(self, plc_id: str, anteriores, actuales) -> None:
        """
        Un PLC acaba de descubrir sus variables (al conectar, al reconectar
        tras cargarle un programa, o con «Buscar variables nuevas»).

        Si ese PLC tiene pedido que sus variables nuevas se habiliten solas
        para escritura, se habilitan aquí, se deja constancia y se avisa a
        las vistas. El criterio vive en `EscrituraStore.al_cambiar_catalogo`.
        """
        store = self.escritura_store
        if store is None:
            return
        from app.drivers.escritura import es_escribible

        def escribibles(tags) -> List[dict]:
            return [{"tag": t.full_name, "node_id": t.node_id,
                     "data_type": t.data_type}
                    for t in tags if es_escribible(t.data_type)]

        habilitadas = store.al_cambiar_catalogo(
            plc_id, escribibles(anteriores), escribibles(actuales))
        if not habilitadas:
            return
        logger.info("PLC %s: %d variable(s) nueva(s) habilitadas solas para "
                    "escritura.", plc_id, habilitadas)
        if self.auditoria is not None:
            try:
                self.auditoria.registrar(
                    "plc.escritura.habilitada_auto", usuario="automático",
                    recurso=plc_id,
                    detalle={"plc_id": plc_id, "habilitados": habilitadas})
            except Exception:  # noqa: BLE001
                pass
        try:
            await self._manager.difundir_config(
                "escritura", "automático", "habilitados_auto")
        except Exception as exc:  # noqa: BLE001
            logger.debug("No se pudo avisar de las variables nuevas: %s", exc)

    def releer_variables(self, plc_id: str) -> dict:
        """
        Pide a un PLC que vuelva a descubrir sus variables (ver
        `SubscriptionHandler.pedir_relectura`). No espera a que termine: las
        vistas se enteran por el snapshot que se difunde al acabar.
        """
        handler = self._handlers.get(plc_id)
        if handler is None:
            return {"ok": False, "mensaje": f"No existe el PLC '{plc_id}'."}
        pedir = getattr(handler, "pedir_relectura", None)
        if pedir is None:
            return {"ok": False,
                    "mensaje": "Ese origen no tiene variables que releer."}
        if not pedir():
            return {"ok": True, "en_curso": True, "plc_id": plc_id,
                    "mensaje": "El PLC ya se está conectando: sus variables "
                               "se leen de nuevo en cuanto conecte."}
        return {"ok": True, "en_curso": False, "plc_id": plc_id,
                "mensaje": "Releyendo las variables del PLC. La lista se "
                           "actualiza sola al terminar."}

    async def remove_plc(self, plc_id: str) -> dict:
        """Detiene y elimina un PLC gestionado."""
        # Las variables internas no son un PLC que se pueda quitar: son parte
        # del proyecto. Borrarlas de un golpe dejaría sin lectura a todos los
        # widgets enlazados a ellas, y encima desde la pantalla de PLCs, que
        # no es donde nadie las buscaría.
        if getattr(self._handlers.get(plc_id), "es_interno", False):
            return {"ok": False,
                    "mensaje": "Las variables internas no se quitan desde "
                               "aquí. Se administran una a una en su panel."}

        handler = self._handlers.pop(plc_id, None)
        if handler is None:
            return {"ok": False, "mensaje": f"No existe el PLC '{plc_id}'."}
        try:
            await handler.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Error deteniendo handler %s: %s", plc_id, exc)
        self._ids_usados.discard(plc_id)
        self._endpoints.pop(plc_id, None)
        self._persistir()
        # Eliminar el PLC es la forma de decir "ya no lo quiero": se olvida
        # también su catálogo. Los widgets conservan su enlace (vive en el
        # proyecto), así que si se vuelve a dar de alta con el mismo nombre
        # vuelven a leer solos.
        self._tags_store.borrar(plc_id)
        # Aviso a los clientes (sin clave 'plc' para que llegue a todos).
        await self._manager.broadcast(
            {"timestamp": _ahora_iso(), "type": "plc_removed",
             "plc_removed": plc_id}
        )
        logger.info("PLC eliminado: id=%s", plc_id)
        return {"ok": True, "plc_id": plc_id, "mensaje": f"PLC {plc_id} eliminado."}

    async def rescan(self) -> dict:
        """Escanea la red una vez y añade los PLCs nuevos que encuentre."""
        endpoints = await descubrir_plcs(self._settings)
        existentes = {h.endpoint for h in self._handlers.values()}
        nuevos: List[str] = []
        for ep in endpoints:
            if ep.endpoint not in existentes:
                nuevos.append(await self._añadir_plc(ep))
        if nuevos:
            self._persistir()
            await self._manager.broadcast(self.build_snapshot_message())
        return {"ok": True, "encontrados": len(endpoints), "nuevos": nuevos,
                "mensaje": (f"{len(nuevos)} PLC(s) nuevo(s) añadido(s)."
                            if nuevos else "Sin PLCs nuevos en la red.")}

    async def _bucle_reescaneo(self) -> None:
        """Re-escanea la red periódicamente y añade PLCs nuevos."""
        while self._running:
            try:
                await asyncio.sleep(self._settings.discovery_interval)
                if not self._running:
                    break
                endpoints = await descubrir_plcs(self._settings)
                existentes = {h.endpoint for h in self._handlers.values()}
                nuevos = 0
                for ep in endpoints:
                    if ep.endpoint not in existentes:
                        logger.info("Re-escaneo: PLC nuevo detectado %s", ep.endpoint)
                        await self._añadir_plc(ep)
                        nuevos += 1
                # MULTIUSUARIO: igual que `rescan()`, hay que avisar a los
                # clientes conectados. Sin esto, un PLC detectado por el
                # re-escaneo automático solo aparecía en las vistas que se
                # recargaran a mano.
                if nuevos:
                    self._persistir()
                    await self._manager.broadcast(self.build_snapshot_message())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Error en re-escaneo: %s", exc)

    @staticmethod
    def _coincide(ep: EndpointPlc, incluir: set) -> bool:
        """True si el endpoint coincide con la lista blanca (nombre/host/endpoint)."""
        return bool(
            ep.nombre in incluir
            or ep.host in incluir
            or ep.endpoint in incluir
        )

    def usar_internas(self, store) -> None:
        """Le dice al gestor dónde están las variables internas."""
        self._internas = store

    def usar_constantes(self, store) -> None:
        """
        Le dice al gestor dónde están las constantes de faceplate. Viajan en
        el snapshot como las internas (ver `build_snapshot_message`) y NO se
        pueden escribir (ver `escribir_tags`).
        """
        self._constantes = store

    def usar_tags_en_uso(self, tags_en_uso) -> None:
        """
        Le dice al gestor quién sabe qué variables usa el proyecto (ver
        app/core/tags_en_uso.py). Con un programa de miles de variables, es
        lo que decide cuáles van en tiempo real y cuáles se leen por turnos.
        """
        self._tags_en_uso = tags_en_uso

    def tags_en_uso_de(self, plc_id: str):
        """Nombres de tag de ese PLC que el proyecto referencia (o vacío)."""
        if self._tags_en_uso is None:
            return frozenset()
        return self._tags_en_uso.de_plc(plc_id)

    def tags_permanentes_de(self, plc_id: str):
        """
        De esos, los que el servidor necesita a todas horas (alarmas,
        histórico, grabaciones), haya o no alguien mirándolos.
        """
        if self._tags_en_uso is None:
            return frozenset()
        permanentes = getattr(self._tags_en_uso, "permanentes_de", None)
        return permanentes(plc_id) if permanentes is not None else frozenset()

    def uso_cambiado(self) -> None:
        """
        Ha cambiado lo que el proyecto usa de los PLCs (un grupo del
        histórico nuevo, cambiado o reanudado). Se olvida la cuenta guardada
        y se pide a cada PLC que revise su reparto ya, en vez de a los 30 s.
        """
        invalidar = getattr(self._tags_en_uso, "invalidar", None)
        if invalidar is not None:
            invalidar()
        for handler in list(self._handlers.values()):
            revisar = getattr(handler, "revisar_uso_pronto", None)
            if revisar is not None:
                revisar()

    def _vista_cambiada(self) -> None:
        """
        Una vista ha cambiado de pantalla (o se ha conectado, o se ha ido).
        Se avisa a cada PLC para que lea YA lo que acaba de quedar a la
        vista, sin esperar a su siguiente ciclo.
        """
        for handler in list(self._handlers.values()):
            avisar = getattr(handler, "avisar_vista", None)
            if avisar is not None:
                avisar()

    # ------------------------------------------------------------------ #
    # Para exportar / importar proyectos (ver app/api/intercambio.py)
    # ------------------------------------------------------------------ #
    def endpoints(self) -> Dict[str, EndpointPlc]:
        """Los PLC gestionados (sin el «PLC» de las internas): id -> endpoint."""
        return {pid: ep for pid, ep in self._endpoints.items()
                if not getattr(self._handlers.get(pid), "es_interno", False)}

    def id_por_endpoint(self, endpoint: str) -> Optional[str]:
        """El id del PLC que ya está gestionado con ese endpoint, o None."""
        for pid, h in self._handlers.items():
            if h.endpoint == endpoint:
                return pid
        return None

    def catalogo(self, plc_id: str) -> List[TagInfo]:
        """El catálogo de variables de un PLC (lo último que se le vio)."""
        h = self._handlers.get(plc_id)
        return list(h.catalogo()) if h is not None else []

    def adoptar_catalogo(self, plc_id: str, tags: List[dict]) -> bool:
        """
        Da a un PLC SIN catálogo el que trae un fichero importado. Si ya
        tiene uno (conectó alguna vez), no se toca. Devuelve si se adoptó.
        """
        h = self._handlers.get(plc_id)
        if h is None:
            return False
        lista: List[TagInfo] = []
        for d in tags:
            try:
                lista.append(TagInfo(
                    name=str(d["name"]), full_name=str(d["full_name"]),
                    node_id=str(d.get("node_id") or ""),
                    data_type=str(d.get("data_type") or ""),
                    db_name=str(d.get("db_name") or ""),
                ))
            except Exception:  # noqa: BLE001
                continue
        return h.adoptar_catalogo(lista)

    async def difundir_snapshot(self) -> None:
        """Manda a todas las vistas el estado actual (tras un cambio grande)."""
        await self._manager.broadcast(self.build_snapshot_message())

    def list_plc_ids(self) -> List[str]:
        """Ids de los PLCs gestionados (para el selector del cliente)."""
        return list(self._handlers.keys())

    # ------------------------------------------------------------------ #
    # Agregación para snapshot / REST (con filtro opcional por PLC)
    # ------------------------------------------------------------------ #
    def entradas_de(self, claves) -> Dict[str, dict]:
        """
        Entradas de snapshot SOLO de las claves `<plc>|<tag>` pedidas.

        Mismo contenido que `build_snapshot_message()["tags"]` filtrado a esas
        claves, sin construir el snapshot completo. Lo usa el historiador en
        cada muestreo; con miles de tags por PLC, la diferencia es leer 300
        valores o crear 11.000 diccionarios cada segundo por grupo.

        Un tag sin valor o de un PLC desconectado simplemente no aparece.
        """
        por_plc: Dict[str, List[str]] = {}
        for clave in claves:
            plc_id, sep, tag = str(clave).partition("|")
            if sep:
                por_plc.setdefault(plc_id, []).append(tag)

        salida: Dict[str, dict] = {}
        for plc_id, nombres in por_plc.items():
            origen = None
            try:
                h = self._handlers.get(plc_id)
                if h is not None:
                    directo = getattr(h, "entradas_de", None)
                    if callable(directo):
                        salida.update(directo(nombres))
                        continue
                    origen = h.snapshot_entries()
                elif plc_id == "interno" and self._internas is not None:
                    origen = self._internas.snapshot_entries()
                elif (plc_id == "constante"
                        and getattr(self, "_constantes", None) is not None):
                    origen = self._constantes.snapshot_entries()
            except Exception as exc:  # noqa: BLE001
                logger.warning("No se pudieron leer los valores de '%s': %s",
                               plc_id, exc)
                continue
            if not origen:
                continue
            for tag in nombres:
                entrada = origen.get(f"{plc_id}|{tag}")
                if entrada is not None:
                    salida[f"{plc_id}|{tag}"] = entrada
        return salida

    def resolver_claves(self, claves) -> Dict[str, Optional[str]]:
        """
        Para cada clave `<plc>|<tag>` CONFIGURADA (posiblemente escrita a
        mano), la clave con la que ese tag se publica de verdad, o None si
        ningún catálogo la tiene.

        Una clave que existe tal cual se devuelve igual. Si no existe, se
        acepta el ÚNICO tag que solo difiere en lo que no se ve en pantalla
        (espacios dobles o duros, mayúsculas, comillas de TIA Portal); ver
        `app/core/claves.py`. Lo usa el histórico: con la búsqueda exacta,
        una clave así no guardaba ni una fila y no daba ningún error.
        """
        salida: Dict[str, Optional[str]] = {}
        indices: Dict[str, Optional[IndiceNombres]] = {}
        ids_canonicos: Optional[Dict[str, Optional[str]]] = None
        for clave in claves:
            clave = str(clave)
            if clave in salida:
                continue
            plc_id, sep, tag = clave.partition("|")
            if not sep:
                salida[clave] = None
                continue
            real_plc = plc_id
            if not self._existe_origen(plc_id):
                # El id del PLC también pudo escribirse con un espacio o
                # con otras mayúsculas.
                if ids_canonicos is None:
                    ids_canonicos = {}
                    for pid in self._ids_de_origen():
                        c = forma_canonica(pid)
                        ids_canonicos[c] = None if c in ids_canonicos else pid
                real_plc = ids_canonicos.get(forma_canonica(plc_id))
                if real_plc is None:
                    salida[clave] = None
                    continue
            h = self._handlers.get(real_plc)
            directo = getattr(h, "nombre_real", None) if h is not None else None
            vacio = getattr(h, "sin_catalogo", None) if h is not None else None
            if callable(vacio) and vacio():
                # El PLC todavía no ha dicho qué variables tiene (acaba de
                # arrancar o nunca ha conectado): no se puede afirmar que el
                # tag «no existe». Se deja como está y se vuelve a mirar.
                salida[clave] = f"{real_plc}|{tag}"
                continue
            if callable(directo):
                real_tag = directo(tag)
            else:
                if real_plc not in indices:
                    indices[real_plc] = self._indice_de_origen(real_plc)
                indice = indices[real_plc]
                real_tag = indice.resolver(tag) if indice is not None else None
            salida[clave] = (f"{real_plc}|{real_tag}"
                             if real_tag is not None else None)
        return salida

    def _ids_de_origen(self) -> List[str]:
        ids = list(self._handlers.keys())
        if self._internas is not None and "interno" not in ids:
            ids.append("interno")
        if getattr(self, "_constantes", None) is not None \
                and "constante" not in ids:
            ids.append("constante")
        return ids

    def _existe_origen(self, plc_id: str) -> bool:
        return (plc_id in self._handlers
                or (plc_id == "interno" and self._internas is not None)
                or (plc_id == "constante"
                    and getattr(self, "_constantes", None) is not None))

    def _indice_de_origen(self, plc_id: str) -> Optional[IndiceNombres]:
        """Índice de nombres de un origen SIN `nombre_real` propio."""
        try:
            h = self._handlers.get(plc_id)
            if h is not None:
                catalogo = getattr(h, "catalogo", None)
                if callable(catalogo):
                    return IndiceNombres(t.full_name for t in catalogo())
                origen = h.snapshot_entries()
            elif plc_id == "interno" and self._internas is not None:
                origen = self._internas.snapshot_entries()
            elif (plc_id == "constante"
                    and getattr(self, "_constantes", None) is not None):
                origen = self._constantes.snapshot_entries()
            else:
                return None
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo leer el catálogo de '%s': %s",
                           plc_id, exc)
            return None
        prefijo = f"{plc_id}|"
        return IndiceNombres(
            k[len(prefijo):] if k.startswith(prefijo) else k
            for k in (origen or {}))

    def build_snapshot_message(self, plc: Optional[str] = None) -> dict:
        """
        Snapshot de los PLCs (para clientes WS nuevos). Si se pasa `plc`, solo
        incluye ese PLC. Las claves de tags se prefijan con el plc_id.
        """
        tags: Dict[str, dict] = {}
        plcs: Dict[str, dict] = {}

        # Las variables INTERNAS entran en el mismo saco que los tags de
        # campo. Es obligatorio, no una comodidad: el cliente reemplaza su
        # lista entera con `msg.tags` en cada snapshot, así que una interna
        # que no venga aquí desaparece de la vista en cuanto el WebSocket se
        # reconecta — y los widgets enlazados a ella se quedan en blanco sin
        # que nada indique por qué.
        if self._internas is not None and plc in (None, "interno"):
            try:
                tags.update(self._internas.snapshot_entries())
            except Exception as exc:  # noqa: BLE001
                logger.warning("No se pudieron añadir las internas al "
                               "snapshot: %s", exc)
        # Las CONSTANTES de faceplate, por lo mismo: el cliente reemplaza su
        # lista entera con cada snapshot, y una constante que no viniera aquí
        # dejaría sin valor al faceplate que la usa en cada reconexión.
        if getattr(self, "_constantes", None) is not None and plc in (None, "constante"):
            try:
                tags.update(self._constantes.snapshot_entries())
            except Exception as exc:  # noqa: BLE001
                logger.warning("No se pudieron añadir las constantes al "
                               "snapshot: %s", exc)

        for plc_id, h in self._handlers.items():
            if plc and plc_id != plc:
                continue
            tags.update(h.snapshot_entries())
            plcs[plc_id] = {
                "nombre": h.plc_nombre,
                "vendor": h.vendor,
                "endpoint": h.endpoint,
                "estado": h.estado_conexion,
                "conectado": h.is_plc_connected(),
                # Para que la vista no lo enseñe como un autómata más en la
                # pantalla de conexiones: no tiene IP, ni se reconecta, ni
                # tiene sentido "probar la conexión" con él.
                "interno": getattr(h, "es_interno", False),
                "sampling_interval_ms": self._settings.sampling_interval_ms,
                "publishing_interval_ms": self._settings.publishing_interval_ms,
            }
        return {
            "timestamp": _ahora_iso(),
            "type": "snapshot",
            "plcs": plcs,
            "tags": tags,
        }

    def get_tags(self, plc: Optional[str] = None) -> List[dict]:
        """Tags de todos los PLCs (o solo `plc`) con su último valor."""
        salida: List[dict] = []
        for plc_id, h in self._handlers.items():
            if plc and plc_id != plc:
                continue
            salida.extend(h.get_tags_con_valor())
        return salida

    def get_browse(self, plc: Optional[str] = None) -> dict:
        """Árbol de tags por PLC (o solo `plc`) para debug."""
        return {
            "timestamp": _ahora_iso(),
            "plcs": [h.get_browse_tree() for plc_id, h in self._handlers.items()
                     if not plc or plc_id == plc],
        }

    def get_health(self) -> dict:
        """Estado agregado de todos los PLCs."""
        plcs = [h.health() for h in self._handlers.values()]
        conectados = sum(1 for p in plcs if p["conectado"])
        total_tags = sum(p["num_tags"] for p in plcs)
        salud = {
            "status": "ok",
            "num_plcs": len(plcs),
            "plcs_conectados": conectados,
            "total_tags": total_tags,
            "clientes_ws": self._manager.count(),
            "plcs": plcs,
        }
        # Cuántos puestos han dicho qué tienen en pantalla, y cuántas
        # variables suman (ver `ConnectionManager.declarar_vista`).
        resumen = getattr(self._manager, "resumen_vistas", None)
        if resumen is not None:
            salud["vistas"] = resumen()
        # Cómo va la salida hacia las vistas (ver `ConnectionManager._bombear`).
        envio = getattr(self._manager, "resumen_envio", None)
        if envio is not None:
            salud["envio_ws"] = envio()
        return salud

    # ------------------------------------------------------------------ #
    # Escritura en el PLC
    # ------------------------------------------------------------------ #
    async def escribir_tags(
        self,
        escrituras: List[dict],
        usuario: str = "",
        permitidos=None,
    ) -> dict:
        """
        Escribe uno o varios tags, con vuelta atrás si alguno falla.

        `escrituras` es una lista de `{"plc_id", "tag", "valor"}`.
        `permitidos` es el `EscrituraStore` con la lista blanca.

        EL ORDEN DE LAS FASES ES LO IMPORTANTE
        --------------------------------------
        1. VALIDAR TODO antes de tocar el PLC. Si la receta trae ocho valores
           y el séptimo se sale de rango, no puede haber escrito ya los seis
           primeros: la máquina se quedaría a medio configurar, que es peor
           que no haber empezado. Casi todos los fallos (tag no habilitado,
           fuera de rango, tipo incorrecto, PLC desconectado) se detectan en
           esta fase, sin mandar un solo paquete.

        2. LEER los valores actuales. Sin esto no hay a dónde volver.

        3. ESCRIBIR en orden, anotando lo ya hecho.

        4. Si algo falla, RESTAURAR en orden INVERSO. Al revés porque si un
           valor depende de otro —una consigna que solo tiene sentido con un
           modo ya puesto— deshacer en el mismo orden dejaría estados
           intermedios que el programa del PLC no espera.

        LO QUE ESTO NO ES
        -----------------
        No es una transacción. Un PLC no las tiene: entre la escritura y la
        vuelta atrás pasan milisegundos en los que el programa ya vio el valor
        nuevo y pudo actuar. La vuelta atrás deja las VARIABLES como estaban,
        no la máquina. Por eso la lista blanca y los rangos importan más que
        este mecanismo: lo que de verdad protege es no haber escrito nunca un
        valor imposible.
        """
        if not escrituras:
            raise ValueError("No se indicó ningún tag que escribir.")

        # ---------- Fase 1: validar TODO ---------------------------------
        plan: List[dict] = []
        for i, e in enumerate(escrituras):
            plc_id = (e.get("plc_id") or "").strip()
            tag = (e.get("tag") or "").strip()
            valor = e.get("valor")

            if not plc_id or not tag:
                raise ValueError(f"Entrada {i}: hacen falta 'plc_id' y 'tag'.")

            # Una CONSTANTE de faceplate no se escribe nunca: la fija quien
            # diseña, y si un botón pudiera cambiarla dejaría de ser constante.
            # Se dice claro, en vez del «no hay ningún PLC con id» que saldría
            # por no tener handler.
            if plc_id == "constante":
                raise ValueError(
                    f"«{tag}» es una constante del faceplate: no se puede "
                    f"escribir desde la pantalla. Su valor se cambia en el "
                    f"Diseñador.")

            handler = self._handlers.get(plc_id)
            # Las variables internas no tienen handler: se atienden con un
            # adaptador sobre su almacén (ver `_InternasComoPlc`).
            if handler is None and plc_id == "interno" and self._internas is not None:
                handler = _InternasComoPlc(self._internas, self._manager)
            if handler is None:
                raise KeyError(
                    f"No hay ningún PLC con id '{plc_id}'. Los conectados son: "
                    f"{', '.join(self.list_plc_ids()) or '(ninguno)'}.")

            if not handler.soporta_escritura():
                raise NotImplementedError(
                    f"El PLC '{plc_id}' usa un driver que no sabe escribir.")

            if not handler.is_plc_connected():
                raise ConnectionError(
                    f"El PLC '{plc_id}' no está conectado ahora mismo.")

            info = handler.buscar_tag(tag)
            if info is None:
                raise KeyError(
                    f"El tag '{tag}' no existe en el PLC '{plc_id}'. "
                    f"Comprueba el nombre con GET /tags?plc={plc_id}.")

            # Lista blanca y rangos. Se valida el valor ya convertido al tipo
            # real del tag: comparar la cadena "95" contra un máximo de 90
            # daría un resultado sin sentido en Python.
            valor_convertido = convertir(valor, info.data_type)
            # LA LISTA BLANCA NO SE APLICA A LAS VARIABLES INTERNAS.
            #
            # Existe para que nadie mande por accidente una orden a una
            # máquina: por eso un tag del PLC hay que habilitarlo a mano, con
            # sus límites. Detrás de una variable interna no hay máquina —
            # forzarla es justo para lo que está—, así que exigir el mismo
            # trámite solo conseguiría que nadie las usara. El rol y la
            # auditoría sí se mantienen: sigue haciendo falta permiso de
            # escritura y queda registrado quién la cambió.
            if permitidos is not None and not getattr(handler, "es_interno", False):
                permitidos.validar(plc_id, info.full_name, valor_convertido)

            plan.append({"plc_id": plc_id, "handler": handler, "info": info,
                         "valor": valor_convertido, "pedido": valor})

        # ---------- Fase 2: leer los valores actuales --------------------
        for p in plan:
            try:
                anterior = await p["handler"].leer(p["info"].node_id)
                p["anterior"] = anterior.value
            except Exception as exc:  # noqa: BLE001
                # Sin valor anterior no hay vuelta atrás posible para ese tag.
                # Se sigue, pero queda anotado: es información que quien opera
                # necesita si luego hay que deshacer a mano.
                logger.warning("No se pudo leer el valor previo de %s: %s",
                               p["info"].full_name, exc)
                p["anterior"] = None

        # ---------- Fase 3: escribir -------------------------------------
        hechas: List[dict] = []
        resultados: List[dict] = []
        for p in plan:
            try:
                tv = await p["handler"].escribir(p["info"].node_id, p["valor"])
                hechas.append(p)
                resultados.append({
                    "plc_id": p["plc_id"],
                    "tag": p["info"].full_name,
                    "solicitado": p["pedido"],
                    "escrito": p["valor"],
                    "confirmado": tv.value if tv else None,
                    "data_type": p["info"].data_type,
                    "anterior": p["anterior"],
                    # El PLC pudo guardar algo distinto de lo pedido. Decirlo
                    # explícitamente evita que la interfaz dé por bueno algo
                    # que no lo es.
                    "coincide": (tv is not None and valor_coincide(tv.value, p["valor"])),
                    "ok": True,
                })
            except Exception as exc:  # noqa: BLE001
                # ---------- Fase 4: vuelta atrás -------------------------
                revertidos, fallos_reversion = [], []
                for h in reversed(hechas):
                    if h["anterior"] is None:
                        fallos_reversion.append(
                            f"{h['info'].full_name} (no se leyó su valor previo)")
                        continue
                    try:
                        await h["handler"].escribir(h["info"].node_id, h["anterior"])
                        revertidos.append(h["info"].full_name)
                    except Exception as exc2:  # noqa: BLE001
                        fallos_reversion.append(f"{h['info'].full_name}: {exc2}")

                logger.error(
                    "Escritura fallida en %s (%s). Revertidos: %s. Sin revertir: %s",
                    p["info"].full_name, exc, revertidos or "ninguno",
                    fallos_reversion or "ninguno")

                return {
                    "ok": False,
                    "escrituras": len(escrituras),
                    "fallo_en": p["info"].full_name,
                    "motivo": str(exc),
                    "revertidos": revertidos,
                    "sin_revertir": fallos_reversion,
                    "resultados": resultados,
                    "usuario": usuario,
                    "timestamp": _ahora_iso(),
                }

        logger.info("%s escribió %d tag(s) correctamente.",
                    usuario or "?", len(resultados))
        return {
            "ok": True,
            "escrituras": len(resultados),
            "resultados": resultados,
            "usuario": usuario,
            "timestamp": _ahora_iso(),
        }

    async def valor_para_reset(self, plc_id: str, tag: str,
                               operacion) -> Any:
        """
        El valor que hay que escribir en `tag` para cumplir `operacion`
        (`reset_alarma.Operacion`: poner a 1, poner a 0 o invertir, quizá
        solo sobre unos bits), YA en el tipo del tag.

        Es lo que le falta a «Reset al reconocer» para poder pasar por
        `escribir_tags` como cualquier otra escritura: allí llega un valor
        concreto, y cuál es depende del TIPO del tag (un 1 no se escribe
        igual en un Bool que en un Int16) y, si hay máscara o se invierte,
        de lo que el tag vale AHORA.

        Lanza lo mismo que la fase de validación de `escribir_tags` si el
        PLC o el tag no están (con los mismos mensajes), y
        `reset_alarma.ErrorDeReset` si la operación no tiene sentido en ese
        tag. No escribe nada.

        LEER Y LUEGO ESCRIBIR NO ES ATÓMICO. Entre esta lectura y la
        escritura pasan milisegundos; si el programa del PLC cambia en ese
        hueco otro bit del mismo entero, ese cambio se pisa. OPC UA no
        ofrece escribir un bit suelto de un entero.
        """
        from app.core.reset_alarma import ErrorDeReset, calcular

        plc_id = (plc_id or "").strip()
        tag = (tag or "").strip()
        handler = self._handlers.get(plc_id)
        if handler is None and plc_id == "interno" and self._internas is not None:
            handler = _InternasComoPlc(self._internas, self._manager)
        if handler is None:
            raise KeyError(
                f"No hay ningún PLC con id '{plc_id}'. Los conectados son: "
                f"{', '.join(self.list_plc_ids()) or '(ninguno)'}.")
        if not handler.soporta_escritura():
            raise NotImplementedError(
                f"El PLC '{plc_id}' usa un driver que no sabe escribir.")
        if not handler.is_plc_connected():
            raise ConnectionError(
                f"El PLC '{plc_id}' no está conectado ahora mismo.")
        info = handler.buscar_tag(tag)
        if info is None:
            raise KeyError(
                f"El tag '{tag}' no existe en el PLC '{plc_id}'. "
                f"Comprueba el nombre con GET /tags?plc={plc_id}.")

        actual = None
        if operacion.necesita_leer:
            try:
                actual = (await handler.leer(info.node_id)).value
            except Exception as exc:  # noqa: BLE001
                raise ErrorDeReset(
                    f"no se pudo leer el valor actual de '{info.full_name}' "
                    f"({exc}), y hace falta para cambiarlo sin pisar lo "
                    f"demás.") from exc
        return calcular(operacion, info.data_type, actual)

    def num_plcs(self) -> int:
        return len(self._handlers)
