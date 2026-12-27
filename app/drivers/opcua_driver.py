# -*- coding: utf-8 -*-
"""
opcua_driver.py
===============
Implementación concreta del driver de PLC sobre OPC UA usando la librería
`asyncua` (async/await). Cubre:

  * Conexión al endpoint (con hook de seguridad para el futuro).
  * Auto-descubrimiento de tags navegando DataBlocksGlobal, EN BLOQUE: unas
    150 peticiones para un programa de 5.500 variables, en vez de las 44.000
    del recorrido nodo a nodo (que queda como camino de reserva).
  * Subscriptions en TIEMPO REAL (MonitoredItems + datachange_notification).
    NO se hace polling: el servidor OPC UA notifica los cambios.
  * Lectura en bloque y LECTURA REGISTRADA (RegisterNodes) para las
    variables que la CPU no deja monitorizar (tope de MonitoredItems).
  * Tiempos precisos: SourceTimestamp (cuándo cambió en el PLC), ServerTimestamp
    y delta_ms (tiempo transcurrido desde el cambio anterior de ese tag).
  * Lectura puntual de un tag (read_tag).
  * Cierre limpio de subscription y sesión.
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Awaitable, Callable, Dict, List, NamedTuple, Optional, Tuple

from asyncua import Client, Node, ua

from app.config.settings import Settings
from app.drivers.escritura import convertir
from app.drivers.plc_driver import (
    DataChangeCallback,
    PlcDriver,
    TagInfo,
    TagValue,
)

logger = logging.getLogger("opcua_driver")

# Nodos por petición `Read` en `read_tags`. Muy por debajo del límite
# habitual del S7-1500 (MaxNodesPerRead ≈ 1000) para no rozarlo nunca.
LOTE_LECTURA = 250

# MonitoredItems por petición CreateMonitoredItems. Un S7-1500 acepta
# cientos por petición; trocear evita un único request enorme que el servidor
# rechace entero, y deja ver POR TROZO cuáles aceptó y cuáles no.
LOTE_SUSCRIPCION = 500

# ---- Programas grandes -------------------------------------------------- #
#
# El descubrimiento nodo a nodo hace unas ocho peticiones POR VARIABLE
# (nombre, clase, hijos, tipo, rango, dimensiones, valor). Con 300 variables
# no se nota; con 5.500 son 44.000 viajes al PLC: cinco minutos con el PLC
# «conectado» y cero variables en pantalla. En bloque son unas 150.
#
# Nodos por petición `Browse` y atributos por petición `Read` durante el
# descubrimiento. Si el servidor rechaza un lote (límite de operaciones,
# respuesta demasiado grande, tiempo agotado) se parte por la mitad y se
# reintenta: estos números son el TECHO, no una apuesta. Además se recortan
# a los `OperationLimits` que publique el propio servidor.
LOTE_BROWSE = 100
LOTE_ATRIBUTOS = 250
# Un `Browse` de cien nodos que resultan ser cien DBs de trescientas
# variables sería una respuesta de varios megas, y no se sabe cuántos hijos
# tiene un nodo hasta que se pregunta. Cada nivel del árbol empieza con un
# lote pequeño y lo ajusta al nodo más poblado que lleve visto, para que
# ninguna respuesta pase de unas dos mil referencias.
LOTE_BROWSE_INICIAL = 20
REFERENCIAS_POR_RESPUESTA = 2000

# Nodos por petición `RegisterNodes` (ver `registrar_lectura`).
LOTE_REGISTRO = 500

# Cuánto se espera, como mucho, a cerrar con educación una sesión que ya se
# sabe perdida (ver `disconnect`).
DESPEDIDA_SIN_SESION_S = 1.5
# Y con el socket ya cerrado, donde ninguna petición puede llegar ni ser
# contestada: lo justo para soltar las tareas del cliente.
DESPEDIDA_SIN_SOCKET_S = 0.3

# Profundidad máxima del árbol de un DB. Un programa real no pasa de 8-10
# niveles (struct dentro de struct); el tope solo existe para que un
# servidor con referencias en círculo no cuelgue el descubrimiento.
PROFUNDIDAD_MAXIMA = 32

# El servidor dice «no caben más MonitoredItems»: no tiene sentido seguir
# pidiéndole los que faltan (ver `subscribe`).
_ESTADOS_TOPE = ("BadTooManyMonitoredItems",)

# Confirmación de una escritura: el servidor OPC UA del S7-1500 contesta a un
# Read con el valor de su CACHÉ, que refresca cada «minimum sampling
# interval» (100 ms de fábrica). Releer en el mismo milisegundo que se
# escribió devuelve el valor VIEJO, y entonces la aplicación guardaba en su
# snapshot el 0 que había, no el 777 que acababa de escribir, y encima decía
# «el PLC no guardó ese valor». Se relee hasta que coincida o se agote el
# plazo (8 x 75 ms = 600 ms): si tras eso sigue distinto, es que el programa
# del PLC lo pisó de verdad, y ESO sí hay que decirlo.
CONFIRMACION_INTENTOS = 8
CONFIRMACION_ESPERA_S = 0.075


def _coincide(leido: object, escrito: object) -> bool:
    """Igualdad con tolerancia para decimales (un REAL de 32 bits recorta)."""
    if isinstance(leido, bool) or isinstance(escrito, bool):
        return leido == escrito
    if isinstance(leido, float) or isinstance(escrito, float):
        try:
            return math.isclose(float(leido), float(escrito), rel_tol=1e-6, abs_tol=1e-9)
        except (TypeError, ValueError):
            return False
    return leido == escrito

# Nombres de nodos internos / metadata que NO son variables de datos reales.
NODOS_IGNORADOS = {"Icon", "InputArguments", "OutputArguments"}


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dt_iso(dt: Optional[datetime]) -> str:
    """Convierte un datetime OPC UA a ISO 8601, o '' si es None."""
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _a_serializable(valor: object) -> object:
    """
    Convierte el valor a algo que `json.dumps` acepte.

    Los ARRAYS del PLC (`Array[1..20] of Bool`) llegan como lista y se dejan
    como lista: antes se pasaban por `str()` y el frontend recibía
    "[True, False, ...]" como si fuera un texto. Un UDT ya decodificado por
    asyncua (`load_data_type_definitions`) llega como objeto con atributos y
    se convierte en dict. Un ExtensionObject SIN decodificar (los bytes del
    struct, el `Body=b'\\x00...'` de la captura) no sirve para nada en un
    widget: se devuelve None.
    """
    if isinstance(valor, float) and not math.isfinite(valor):
        # Un REAL del PLC puede valer NaN o infinito (una división por cero,
        # un PID sin inicializar). `json.dumps` los escribe como `NaN` e
        # `Infinity`, que NO son JSON: el navegador descarta el mensaje
        # entero. En un cambio suelto se pierde ese valor; en el snapshot se
        # pierden TODAS las variables de todos los PLCs («conectado» y la
        # lista vacía). Sin valor es lo honesto: la vista pinta «—».
        return None
    if isinstance(valor, (bool, int, float, str)) or valor is None:
        return valor
    if isinstance(valor, datetime):
        return valor.isoformat()
    if isinstance(valor, (bytes, bytearray)):
        return None
    if isinstance(valor, (list, tuple)):
        return [_a_serializable(v) for v in valor]
    if isinstance(valor, dict):
        return {str(k): _a_serializable(v) for k, v in valor.items()}
    if isinstance(valor, ua.ExtensionObject):
        return None
    # Struct decodificado por asyncua: un objeto plano con sus campos.
    campos = getattr(valor, "__dict__", None)
    if isinstance(campos, dict) and campos:
        return {k: _a_serializable(v) for k, v in campos.items()
                if not k.startswith("_")}
    return str(valor)


def _es_struct_crudo(valor: object) -> bool:
    """¿Es un UDT que no se ha podido decodificar (o una lista de ellos)?"""
    if isinstance(valor, ua.ExtensionObject):
        return True
    if isinstance(valor, (list, tuple)) and valor:
        return isinstance(valor[0], ua.ExtensionObject)
    return False


class _Hijo(NamedTuple):
    """Un hijo de un nodo, tal como lo devuelve un `Browse`."""
    nodeid: ua.NodeId
    clave: str                    # nodeid.to_string(): lo que guarda el catálogo
    nombre: Optional[str]         # BrowseName.Name
    clase: int                    # ua.NodeClass


def _bueno(dv: object) -> bool:
    """¿El DataValue trae un valor utilizable (estado bueno y con Variant)?"""
    if dv is None or getattr(dv, "Value", None) is None:
        return False
    sc = getattr(dv, "StatusCode", None)
    return sc is None or sc.is_good()


class _SubHandler:
    """
    Handler interno de asyncua para las subscriptions.

    En cada `datachange_notification` extrae el valor y las marcas de tiempo
    reales (SourceTimestamp/ServerTimestamp) del DataValue, calcula el intervalo
    respecto al cambio anterior del mismo tag (delta_ms) y reenvía al callback.
    """

    def __init__(self, driver: "OpcUaDriver", callback: DataChangeCallback) -> None:
        self._driver = driver
        self._callback = callback

    async def datachange_notification(self, node: Node, val, data) -> None:
        try:
            node_id = node.nodeid.to_string()
            info = self._driver.tag_por_nodeid.get(node_id)
            if info is None:
                return

            # Extraer las marcas de tiempo reales del DataValue.
            source_dt = None
            server_dt = None
            try:
                dv = data.monitored_item.Value
                source_dt = dv.SourceTimestamp
                server_dt = dv.ServerTimestamp
            except Exception:  # noqa: BLE001
                pass

            ahora = datetime.now(timezone.utc)
            # Referencia para el delta: preferimos SourceTimestamp (momento real
            # del cambio en el PLC); si no hay, usamos la hora de recepción.
            ref_dt = source_dt or ahora
            if ref_dt.tzinfo is None:
                ref_dt = ref_dt.replace(tzinfo=timezone.utc)

            # delta_ms = tiempo desde el cambio anterior de este mismo tag.
            delta_ms: Optional[float] = None
            anterior = self._driver.ultimo_cambio_ts.get(info.full_name)
            if anterior is not None:
                delta_ms = (ref_dt - anterior).total_seconds() * 1000.0
            self._driver.ultimo_cambio_ts[info.full_name] = ref_dt

            tag_value = TagValue(
                tag=info.full_name,
                value=_a_serializable(val),
                data_type=info.data_type,
                timestamp=ahora.isoformat(),
                node_id=node_id,
                source_ts=_dt_iso(source_dt),
                server_ts=_dt_iso(server_dt),
                delta_ms=round(delta_ms, 1) if delta_ms is not None else None,
            )
            self._driver.ultimos_valores[info.full_name] = tag_value
            await self._callback(tag_value)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Error procesando datachange: %s", exc)

    def status_change_notification(self, status) -> None:
        """
        El servidor avisa de que la subscription cambió de estado. En la
        práctica llega UNA vez, cuando la da por caducada (`BadTimeout`: el
        cliente no envió Publish a tiempo, p. ej. tras una pausa del equipo)
        o la cierra por su cuenta. La SESIÓN sigue viva, así que el watchdog
        de sesión no ve nada raro; sin esto, el PLC quedaba "conectado" y sin
        entregar un solo cambio hasta reiniciar el programa. Se marca aquí y
        el SubscriptionHandler la recrea en su siguiente vuelta.
        """
        logger.warning("La subscription cambió de estado: %s. Se recreará.",
                       status)
        self._driver.subscription_caida = True


class OpcUaDriver(PlcDriver):
    """Driver OPC UA basado en asyncua."""

    # Tras una caída se puede volver a suscribir y leer con el catálogo ya
    # descubierto, sin recorrer antes el árbol: los NodeId de un S7 son el
    # nombre simbólico de la variable y no cambian de una sesión a otra. El
    # SubscriptionHandler lo aprovecha para volver a estar en línea enseguida
    # y descubre las variables después, en segundo plano.
    reconecta_sin_descubrir = True

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        # Modelo de la CPU leído del servidor, para la vista. "" si no se pudo.
        self.modelo: str = ""
        self._client: Optional[Client] = None
        self._subscription = None
        self._handles: List[int] = []
        self._connected: bool = False
        self._ns_index: Optional[int] = None

        # La subscription dejó de valer (StatusChangeNotification del
        # servidor). La lee `subscription_viva()`; la limpia `subscribe()`.
        self.subscription_caida: bool = False
        # A quién avisar EN EL ACTO cuando se pierde la conexión (lo pone el
        # SubscriptionHandler). asyncua vigila la sesión por su cuenta, con
        # una lectura por segundo; sin este aviso la caída no se veía hasta
        # la siguiente vuelta del watchdog (cada `healthcheck_interval`).
        self.al_perder_conexion: Optional[Callable[[], None]] = None
        # `disconnect()` en marcha: el cierre del socket lo pidió este driver.
        self._despidiendo: bool = False
        # Tags cuyo MonitoredItem el servidor RECHAZÓ al suscribir (p. ej.
        # BadTooManyMonitoredItems: cada CPU tiene un tope, y 3.000 tags lo
        # pasan en muchas). Esos no reciben notificaciones: solo los pone al
        # día la lectura de contraste del SubscriptionHandler. Se guarda para
        # decirlo en el estado y en el log, en vez de fingir que todo va.
        self.sin_monitorizar: Dict[str, str] = {}
        self._aviso_lectura: bool = False
        # Cuántos MonitoredItems aceptó el servidor la última vez que dijo
        # «no caben más» (None = en esta sesión nunca lo ha dicho). Es el
        # tope REAL de la CPU, y con él `subscribe` deja de pedirle lo que
        # ya se sabe que va a rechazar.
        self.tope_items: Optional[int] = None

        # `OperationLimits` del servidor (nodos por petición). Vacío = no
        # los publica: se usan los lotes de este fichero.
        self._limites: Dict[str, int] = {}
        # Lotes que hubo que reducir en esta sesión porque el servidor no
        # aceptó los de partida. Se recuerdan para no tropezar dos veces.
        self._lotes: Dict[str, int] = {}

        # LECTURA REGISTRADA. node_id (texto) -> NodeId que devolvió
        # `RegisterNodes`. Vale solo para ESTA sesión: se vacía al conectar.
        self._registrados: Dict[str, ua.NodeId] = {}
        self._registro_disponible: bool = True
        # node_id (texto) -> NodeId ya interpretado. Las lecturas por turnos
        # pasan miles de node_ids por segundo: interpretarlos cada vez era
        # el mayor gasto de CPU de la lectura.
        self._nodeids: Dict[str, ua.NodeId] = {}

        # Cómo fue el último descubrimiento ('en bloque' | 'nodo a nodo'),
        # cuántos nodos lleva explorados (para decirlo mientras dura) y los
        # valores que leyó de paso, para no volver a pedirlos al arrancar.
        self.modo_browse: str = ""
        self.progreso_browse: int = 0
        self._valores_browse: Dict[str, TagValue] = {}
        # Veces seguidas que la conexión se cayó EN MITAD del descubrimiento
        # en bloque. No se reinicia al reconectar: si un servidor cortase la
        # conexión al recibir peticiones por lotes, reintentar lo mismo cada
        # vez sería no conectar nunca. A la segunda, se va nodo a nodo.
        self._caidas_en_bloque: int = 0

        # Estado compartido con el handler.
        self.tag_por_nodeid: Dict[str, TagInfo] = {}
        self.ultimos_valores: Dict[str, TagValue] = {}
        self.tags_descubiertos: List[TagInfo] = []
        # Momento del último cambio por tag, para calcular delta_ms.
        self.ultimo_cambio_ts: Dict[str, datetime] = {}

    # ==================================================================== #
    # Conexión
    # ==================================================================== #
    async def connect(self) -> None:
        self._client = Client(url=self._settings.opcua_endpoint)
        cliente = self._client

        async def _perdida(exc: Exception) -> None:
            # Lo llama asyncua cuando su propia vigilancia de la sesión
            # falla (el servidor se paró, se cortó la red). Un cliente ya
            # reemplazado por otro no cuenta: su conexión no es la de ahora.
            if self._client is not cliente:
                return
            if isinstance(exc, ConnectionError):
                # El socket está cerrado: no hay duda.
                self._connected = False
                logger.warning("Conexión OPC UA perdida: %s", exc)
            else:
                # Una lectura que no contestó a tiempo NO es una caída (una
                # CPU cargada tarda): solo se pide comprobarlo ya, con la
                # misma lectura de siempre (`check_alive`).
                logger.info("La vigilancia de la sesión OPC UA falló (%s: "
                            "%s); se comprueba la conexión.",
                            type(exc).__name__, exc)
            aviso = self.al_perder_conexion
            if aviso is not None:
                try:
                    aviso()
                except Exception:  # noqa: BLE001
                    pass

        cliente.connection_lost_callback = _perdida

        # HOOK DE SEGURIDAD (hoy 'No security'; listo para el futuro).
        if self._settings.security_policy and self._settings.security_mode:
            try:
                cadena = (
                    f"{self._settings.security_policy},"
                    f"{self._settings.security_mode},"
                    f"{self._settings.client_cert_path},"
                    f"{self._settings.client_private_key_path}"
                )
                if self._settings.server_cert_path:
                    cadena += f",{self._settings.server_cert_path}"
                await self._client.set_security_string(cadena)
                logger.info("Seguridad OPC UA aplicada.")
            except Exception as exc:  # noqa: BLE001
                logger.error("No se pudo aplicar seguridad: %s", exc)

        if self._settings.opcua_username:
            self._client.set_user(self._settings.opcua_username)
            if self._settings.opcua_password:
                self._client.set_password(self._settings.opcua_password)

        try:
            await self._client.connect()
        except Exception as exc:  # noqa: BLE001
            # Un S7-1200 sin servidor OPC UA (FW < 4.4, o sin activar) cae
            # aquí con un "Connection refused" que no orienta a nadie. Se
            # dice lo que casi siempre es.
            raise ConnectionError(
                f"No se pudo abrir sesión OPC UA en {self._settings.opcua_endpoint}: "
                f"{exc}. Si es un S7-1200, su servidor OPC UA solo existe desde "
                f"FW 4.4 y hay que activarlo (Propiedades → OPC UA → Servidor); "
                f"si no, conecta por S7comm (puerto 102). Usa 'Identificar' para "
                f"ver el modelo."
            ) from exc
        self._connected = True
        self._despidiendo = False
        self._vigilar_socket(cliente)
        # Todo lo que dependía de la sesión anterior deja de valer.
        self._registrados = {}
        self._registro_disponible = bool(
            getattr(self._settings, "lectura_registrada", True))
        self.tope_items = None
        self._lotes = {}
        self._valores_browse = {}
        self.progreso_browse = 0
        await self._leer_modelo()
        await self._leer_limites()

        # Definiciones de los UDT del PLC. Con esto, un `Array of
        # "UDT_Analog_REAL"` llega decodificado (campo a campo) en vez de como
        # un ExtensionObject opaco. El S7-1500 las publica desde FW 2.5; si
        # no están, no pasa nada: los structs con miembros se expanden igual
        # en el browse, y los que no se puedan decodificar se omiten.
        try:
            await self._client.load_data_type_definitions()
            logger.info("Definiciones de tipos (UDT) cargadas del servidor.")
        except Exception as exc:  # noqa: BLE001
            logger.debug("Sin definiciones de UDT del servidor: %s", exc)

        try:
            self._ns_index = await self._client.get_namespace_index(
                self._settings.opcua_namespace_uri
            )
            logger.info("Namespace resuelto a ns=%s", self._ns_index)
        except Exception:
            self._ns_index = 3
            logger.warning("No se pudo resolver el namespace por URI; uso ns=3.")

        logger.info("Conectado a OPC UA en %s", self._settings.opcua_endpoint)

    def _vigilar_socket(self, cliente: Client) -> None:
        """
        Enterarse de que el servidor cerró la conexión EN EL MOMENTO.

        La vigilancia de asyncua (`connection_lost_callback`) lee el estado
        del servidor cada segundo, y con el socket ya cerrado esa lectura
        espera su tiempo de respuesta entero (4 s) antes de dar el error:
        hasta 5 s para decir algo que el sistema operativo avisó al instante.
        Al parar el servidor OPC UA (una descarga al PLC) lo que pasa es
        justo eso, que el socket se cierra; aquí se escucha ese aviso.

        Es un detalle interno de asyncua: si un día cambia, no pasa nada, se
        queda la vigilancia de siempre.
        """
        try:
            protocolo = cliente.uaclient.protocol
            original = protocolo.connection_lost
        except Exception:  # noqa: BLE001
            return
        if protocolo is None or not callable(original):
            return

        def cerrado(exc: Optional[Exception]) -> None:
            try:
                original(exc)
            finally:
                # Un cierre que pidió este driver (`disconnect`) o el de un
                # cliente ya reemplazado no es una caída.
                if self._client is cliente and not self._despidiendo:
                    if self._connected:
                        logger.warning(
                            "El servidor OPC UA cerró la conexión%s.",
                            f" ({exc})" if exc else "")
                    self._connected = False
                    aviso = self.al_perder_conexion
                    if aviso is not None:
                        try:
                            aviso()
                        except Exception:  # noqa: BLE001
                            pass

        try:
            protocolo.connection_lost = cerrado
        except Exception:  # noqa: BLE001
            pass

    def _socket_cerrado(self) -> bool:
        """¿Está cerrado (o nunca se abrió) el socket del cliente actual?"""
        try:
            protocolo = self._client.uaclient.protocol
            return protocolo is None or protocolo.state != protocolo.OPEN
        except Exception:  # noqa: BLE001
            return False

    async def disconnect(self) -> None:
        self._despidiendo = True
        # CON LA SESIÓN YA PERDIDA no hay de quién despedirse. Borrar la
        # subscription y cerrar la sesión son peticiones al servidor; si el
        # servidor se paró sin cerrar el socket, cada una esperaba su tiempo
        # de respuesta entero antes de rendirse, y eso iba DELANTE del primer
        # intento de reconexión. Con un plazo corto se suelta todo igual.
        #
        # Y si lo que se cerró es el SOCKET (lo normal cuando el servidor se
        # para: una descarga al PLC), ni eso: no hay por dónde mandar nada.
        # Eran hasta 3 s (dos despedidas) antes del primer reintento.
        plazo = (None if self._connected
                 else DESPEDIDA_SIN_SOCKET_S if self._socket_cerrado()
                 else DESPEDIDA_SIN_SESION_S)
        if plazo is None:
            await self._cerrar_subscription()
        else:
            try:
                await asyncio.wait_for(self._cerrar_subscription(), plazo)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
            self._subscription = None
            self._handles = []
        if self._client is not None:
            try:
                if plazo is None:
                    await self._client.disconnect()
                else:
                    await asyncio.wait_for(self._client.disconnect(), plazo)
                logger.info("Sesión OPC UA cerrada correctamente.")
            except Exception as exc:  # noqa: BLE001
                logger.warning("Error al desconectar OPC UA: %s", exc)
        self._connected = False
        self._client = None

    async def _cerrar_subscription(self) -> None:
        if self._subscription is not None:
            try:
                await self._subscription.delete()
                logger.info("Subscription eliminada.")
            except Exception as exc:  # noqa: BLE001
                logger.warning("Error al eliminar subscription: %s", exc)
        self._subscription = None
        self._handles = []

    def is_connected(self) -> bool:
        return self._connected

    # ==================================================================== #
    # Auto-descubrimiento (browse)
    # ==================================================================== #
    async def browse_tags(self) -> List[TagInfo]:
        if self._client is None:
            raise RuntimeError("browse_tags llamado sin conexión activa.")

        objects = self._client.nodes.objects

        # Navegación robusta: la ruta cruza VARIOS namespaces
        # (DeviceSet=ns2, PLC_x/DataBlocksGlobal=ns3). Buscamos por BrowseName.
        deviceset = await self._buscar_hijo_por_nombre(
            objects, self._settings.browse_device_set
        )
        if deviceset is None:
            raise RuntimeError(
                f"No se encontró '{self._settings.browse_device_set}' bajo Objects."
            )

        plc = await self._buscar_hijo_por_nombre(
            deviceset, self._settings.browse_plc_name
        )
        dbs_node = None
        if plc is not None:
            dbs_node = await self._buscar_hijo_por_nombre(
                plc, self._settings.browse_datablocks_node
            )

        if dbs_node is None:
            logger.warning("Ruta configurada no encontrada; buscando bajo DeviceSet.")
            for hijo in await deviceset.get_children():
                candidato = await self._buscar_hijo_por_nombre(
                    hijo, self._settings.browse_datablocks_node
                )
                if candidato is not None:
                    dbs_node = candidato
                    plc_name = (await hijo.read_browse_name()).Name
                    logger.info("DataBlocksGlobal encontrado bajo '%s'.", plc_name)
                    break

        if dbs_node is None:
            raise RuntimeError(
                "No se pudo localizar 'DataBlocksGlobal' en el servidor OPC UA."
            )

        filtro_dbs = self._settings.load_db_filter()
        if filtro_dbs:
            logger.info("Filtro de DBs activo: %s", filtro_dbs)

        self._valores_browse = {}
        self.progreso_browse = 0
        inicio = asyncio.get_running_loop().time()

        # EN BLOQUE primero. Si el servidor no lo admite (uno que no acepte
        # varios nodos por petición, una respuesta que no se entienda), se
        # hace como siempre, nodo a nodo: tarda mucho más, pero es el camino
        # que lleva años funcionando. Lo que NO se hace es dar por bueno un
        # catálogo a medias: reemplazaría al guardado y los widgets
        # enlazados a lo que faltase se quedarían sin variable.
        tags: Optional[List[TagInfo]] = None
        if (getattr(self._settings, "browse_en_bloque", True)
                and self._caidas_en_bloque < 2):
            try:
                tags = await self._browse_en_bloque(dbs_node, filtro_dbs)
                self.modo_browse = "en bloque"
                self._caidas_en_bloque = 0
            except asyncio.CancelledError:
                raise
            except ConnectionError:
                # Se cayó la conexión a mitad. Puede ser casualidad (un
                # cable) o puede ser este servidor con las peticiones por
                # lotes: se apunta, y el supervisor reconecta.
                self._caidas_en_bloque += 1
                if self._caidas_en_bloque >= 2:
                    logger.warning(
                        "La conexión se ha caído dos veces durante el "
                        "descubrimiento en bloque. El próximo intento irá "
                        "nodo a nodo.")
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "El descubrimiento en bloque no funcionó con este "
                    "servidor (%s: %s). Se recorre nodo a nodo, que con un "
                    "programa grande tarda minutos.", type(exc).__name__, exc)
                tags = None

        if tags is None:
            self._valores_browse = {}
            self.modo_browse = "nodo a nodo"
            tags = []
            for db_node in await dbs_node.get_children():
                db_name = (await db_node.read_browse_name()).Name
                if db_name in NODOS_IGNORADOS:
                    continue
                if filtro_dbs and db_name not in filtro_dbs:
                    continue
                await self._browse_recursivo(db_node, db_name, db_name, tags)
            # Nodo a nodo ha funcionado: la próxima vez se le da otra
            # oportunidad al descubrimiento en bloque.
            self._caidas_en_bloque = 0

        self.tags_descubiertos = tags
        self.tag_por_nodeid = {t.node_id: t for t in tags}
        logger.info("Descubiertos %d tags en %d Data Blocks (%s, %.1f s).",
                    len(tags), len({t.db_name for t in tags}), self.modo_browse,
                    asyncio.get_running_loop().time() - inicio)
        return tags

    def tomar_valores_iniciales(self) -> Dict[str, TagValue]:
        """
        Los valores que el descubrimiento en bloque leyó de paso (necesita
        leerlos para saber si una variable es un struct sin decodificar),
        indexados por `full_name`. Quien los toma se los queda: la segunda
        llamada devuelve un diccionario vacío. Con el recorrido nodo a nodo
        no hay ninguno.
        """
        valores, self._valores_browse = self._valores_browse, {}
        return valores

    # ==================================================================== #
    # Descubrimiento EN BLOQUE
    # ==================================================================== #
    async def _leer_limites(self) -> None:
        """
        `OperationLimits` del servidor: cuántos nodos admite por petición de
        cada servicio. Una sola lectura. Un servidor que no los publique (o
        que diga 0, «sin límite») deja los lotes de este fichero.
        """
        self._limites = {}
        ids = {
            "read": ua.ObjectIds.Server_ServerCapabilities_OperationLimits_MaxNodesPerRead,
            "browse": ua.ObjectIds.Server_ServerCapabilities_OperationLimits_MaxNodesPerBrowse,
            "register": ua.ObjectIds.Server_ServerCapabilities_OperationLimits_MaxNodesPerRegisterNodes,
            "items": ua.ObjectIds.Server_ServerCapabilities_OperationLimits_MaxMonitoredItemsPerCall,
        }
        try:
            datos = await self._client.uaclient.read_attributes(
                [ua.NodeId(i, 0) for i in ids.values()], ua.AttributeIds.Value)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("El servidor no publica OperationLimits: %s", exc)
            return
        for clave, dv in zip(ids, datos):
            try:
                if _bueno(dv):
                    valor = int(dv.Value.Value or 0)
                    if valor > 0:
                        self._limites[clave] = valor
            except (TypeError, ValueError):
                continue
        if self._limites:
            logger.info("Límites por petición del servidor: %s", self._limites)

    async def _por_lotes(
        self,
        elementos: list,
        servicio: str,
        tam: int,
        enviar: Callable[[list], Awaitable[list]],
    ) -> list:
        """
        Manda `elementos` al servidor en lotes y devuelve las respuestas en
        el mismo orden.

        Si un lote falla ENTERO (el servidor lo rechaza por tamaño, la
        respuesta no cabe, se agota el tiempo) se parte por la mitad y se
        reintenta, y el tamaño que funcionó se recuerda para el resto de la
        sesión. Si falla hasta de uno en uno, la excepción sube: quien llama
        decide (el descubrimiento pasa al recorrido nodo a nodo).
        """
        tope = self._limites.get(servicio)
        if tope:
            tam = min(tam, tope)
        tam = max(1, min(tam, self._lotes.get(servicio, tam)))
        salida: list = []
        i = 0
        while i < len(elementos):
            lote = elementos[i:i + tam]
            try:
                respuesta = await enviar(lote)
            except asyncio.CancelledError:
                raise
            except ConnectionError:
                # Sin conexión no hay tamaño de lote que valga.
                raise
            except Exception as exc:  # noqa: BLE001
                if len(lote) <= 1:
                    raise
                tam = max(1, len(lote) // 2)
                self._lotes[servicio] = tam
                logger.info("El servidor no aceptó un lote de %d (%s, %s: %s). "
                            "Se sigue con lotes de %d.", len(lote), servicio,
                            type(exc).__name__, exc, tam)
                continue
            if len(respuesta) != len(lote):
                raise RuntimeError(
                    f"respuesta de {len(respuesta)} elementos a una petición "
                    f"de {len(lote)} ({servicio})")
            salida.extend(respuesta)
            i += len(lote)
        return salida

    async def _leer_lote(self, lote: List[ua.ReadValueId]) -> list:
        """Una petición `Read` con varios (nodo, atributo). Devuelve DataValues."""
        params = ua.ReadParameters()
        params.NodesToRead = list(lote)
        return await self._client.uaclient.read(params)

    async def _leer_atributos(self, pares: List[Tuple[ua.NodeId, int]]) -> list:
        """Lee en bloque una lista de (nodo, atributo). Un DataValue por par."""
        peticion: List[ua.ReadValueId] = []
        for nodeid, atributo in pares:
            rv = ua.ReadValueId()
            rv.NodeId = nodeid
            rv.AttributeId = atributo
            peticion.append(rv)
        return await self._por_lotes(peticion, "read", LOTE_ATRIBUTOS,
                                     self._leer_lote)

    async def _browse_lote(self, nodos: List[ua.NodeId]) -> List[List[_Hijo]]:
        """
        Los hijos de varios nodos con UNA petición `Browse` (más las
        `BrowseNext` que haga falta si el servidor los entrega por partes).

        Pide lo mismo que `Node.get_children()` —referencias jerárquicas
        hacia delante, con subtipos, de cualquier clase—, pero se queda con
        el nombre y la clase de cada hijo, que ya vienen en la respuesta, en
        vez de preguntárselos después uno a uno.
        """
        params = ua.BrowseParameters()
        params.View.Timestamp = ua.get_win_epoch()
        params.RequestedMaxReferencesPerNode = 0
        for nodeid in nodos:
            desc = ua.BrowseDescription()
            desc.NodeId = nodeid
            desc.BrowseDirection = ua.BrowseDirection.Forward
            desc.ReferenceTypeId = ua.NodeId(ua.ObjectIds.HierarchicalReferences)
            desc.IncludeSubtypes = True
            desc.NodeClassMask = ua.NodeClass.Unspecified
            desc.ResultMask = (ua.BrowseResultMask.BrowseName
                               | ua.BrowseResultMask.NodeClass)
            params.NodesToBrowse.append(desc)
        resultados = await self._client.uaclient.browse(params)
        if len(resultados) != len(nodos):
            raise RuntimeError(
                f"Browse devolvió {len(resultados)} resultados para "
                f"{len(nodos)} nodos")

        referencias: List[list] = [list(r.References or []) for r in resultados]
        # Los que el servidor entrega por partes: se le pide el resto hasta
        # agotarlo. De uno en uno, igual que hace asyncua, porque un servidor
        # puede tener muy pocos «continuation points» a la vez.
        repetir: List[int] = []
        for i, r in enumerate(resultados):
            punto = r.ContinuationPoint
            while punto:
                sig = ua.BrowseNextParameters()
                sig.ContinuationPoints = [punto]
                sig.ReleaseContinuationPoints = False
                mas = await self._client.uaclient.browse_next(sig)
                if not mas:
                    break
                referencias[i].extend(mas[0].References or [])
                punto = mas[0].ContinuationPoint
            sc = getattr(r, "StatusCode", None)
            if sc is not None and not sc.is_good():
                repetir.append(i)
        # Los que el servidor no pudo atender dentro del lote (p. ej. se
        # quedó sin continuation points): otra vez, solos, ahora que los
        # demás ya soltaron el suyo. Si aun así dice que no, ese nodo se
        # queda sin hijos, que es lo mismo que hacía `get_children()`.
        for i in repetir:
            params_1 = ua.BrowseParameters()
            params_1.View.Timestamp = ua.get_win_epoch()
            params_1.RequestedMaxReferencesPerNode = 0
            params_1.NodesToBrowse.append(params.NodesToBrowse[i])
            solo = await self._client.uaclient.browse(params_1)
            if not solo:
                continue
            referencias[i] = list(solo[0].References or [])
            punto = solo[0].ContinuationPoint
            while punto:
                sig = ua.BrowseNextParameters()
                sig.ContinuationPoints = [punto]
                sig.ReleaseContinuationPoints = False
                mas = await self._client.uaclient.browse_next(sig)
                if not mas:
                    break
                referencias[i].extend(mas[0].References or [])
                punto = mas[0].ContinuationPoint

        salida: List[List[_Hijo]] = []
        for refs in referencias:
            hijos: List[_Hijo] = []
            for ref in refs:
                nombre = getattr(ref.BrowseName, "Name", None)
                try:
                    clase = int(ref.NodeClass or 0)
                except (TypeError, ValueError):
                    clase = 0
                hijos.append(_Hijo(ref.NodeId, ref.NodeId.to_string(),
                                   nombre, clase))
            salida.append(hijos)
        return salida

    async def _completar_hijos(self, listas: List[List[_Hijo]]) -> List[List[_Hijo]]:
        """
        Red de seguridad: si un servidor no respeta la máscara y devuelve
        referencias sin nombre o sin clase, se le preguntan aparte (en
        bloque). Con un servidor correcto no hace ni una petición.
        """
        faltan: List[Tuple[int, int]] = [
            (i, j) for i, lista in enumerate(listas)
            for j, h in enumerate(lista) if not h.nombre or not h.clase]
        if not faltan:
            return listas
        pares: List[Tuple[ua.NodeId, int]] = []
        for i, j in faltan:
            pares.append((listas[i][j].nodeid, ua.AttributeIds.BrowseName))
            pares.append((listas[i][j].nodeid, ua.AttributeIds.NodeClass))
        datos = await self._leer_atributos(pares)
        for k, (i, j) in enumerate(faltan):
            h = listas[i][j]
            dv_nombre, dv_clase = datos[2 * k], datos[2 * k + 1]
            nombre = h.nombre
            clase = h.clase
            if not nombre and _bueno(dv_nombre):
                nombre = getattr(dv_nombre.Value.Value, "Name", None)
            if not clase and _bueno(dv_clase):
                try:
                    clase = int(dv_clase.Value.Value or 0)
                except (TypeError, ValueError):
                    clase = 0
            listas[i][j] = _Hijo(h.nodeid, h.clave, nombre, clase)
        return listas

    async def _browse_en_bloque(self, dbs_node: Node,
                                filtro_dbs: Optional[List[str]]) -> List[TagInfo]:
        """
        El mismo resultado que el recorrido nodo a nodo (`_browse_recursivo`
        + `_registrar_variable`), con los mismos nombres, tipos y ORDEN, pero
        hablando con el servidor por lotes:

          1. El árbol se baja nivel a nivel: un `Browse` trae los hijos de
             cien nodos, cada uno con su nombre y su clase.
          2. Con el árbol en memoria se decide qué es cada cosa, igual que
             antes: un Object se recorre; una Variable con hijos Variable es
             un STRUCT y se recorre; una Variable sin ellos es un tag.
          3. De los tags se leen tipo, rango y valor en bloque (y las
             dimensiones, solo de los que son array).

        Los valores leídos se guardan (`tomar_valores_iniciales`): son el
        estado inicial de cada tag y evitan una segunda vuelta al arrancar.
        """
        variable = int(ua.NodeClass.Variable)
        objeto = int(ua.NodeClass.Object)
        hijos: Dict[str, List[_Hijo]] = {}

        async def explorar(nodos: List[ua.NodeId]) -> None:
            pendientes: List[ua.NodeId] = []
            vistos = set()
            for n in nodos:
                clave = n.to_string()
                if clave in hijos or clave in vistos:
                    continue
                vistos.add(clave)
                pendientes.append(n)
            # El lote se ajusta al nodo más poblado visto en este nivel
            # (ver LOTE_BROWSE_INICIAL): hojas, de cien en cien; DBs de
            # doscientas variables, de diez en diez.
            tam = min(LOTE_BROWSE_INICIAL, LOTE_BROWSE)
            mayor = 0
            i = 0
            while i < len(pendientes):
                lote = pendientes[i:i + tam]
                listas = await self._por_lotes(lote, "browse", len(lote),
                                               self._browse_lote)
                listas = await self._completar_hijos(listas)
                for n, lista in zip(lote, listas):
                    hijos[n.to_string()] = lista
                    mayor = max(mayor, len(lista))
                i += len(lote)
                self.progreso_browse = len(hijos)
                tam = (LOTE_BROWSE if mayor == 0 else
                       max(5, min(LOTE_BROWSE, REFERENCIAS_POR_RESPUESTA // mayor)))

        # ---- 1) Bajar el árbol ------------------------------------------
        await explorar([dbs_node.nodeid])
        dbs = [h for h in hijos[dbs_node.nodeid.to_string()]
               if h.nombre and h.nombre not in NODOS_IGNORADOS
               and (not filtro_dbs or h.nombre in filtro_dbs)]
        # (nodo, ¿se recorre siempre?). Un DB y un Object se recorren
        # siempre; una Variable, solo si resulta ser un struct.
        frontera: List[Tuple[ua.NodeId, bool]] = [(h.nodeid, True) for h in dbs]
        nivel = 0
        while frontera and nivel < PROFUNDIDAD_MAXIMA:
            nivel += 1
            await explorar([n for n, _ in frontera])
            siguiente: List[Tuple[ua.NodeId, bool]] = []
            en_cola = set()
            for nodeid, siempre in frontera:
                lista = hijos.get(nodeid.to_string(), [])
                if not siempre and not any(h.clase == variable for h in lista):
                    continue                      # una variable normal: un tag
                for h in lista:
                    if not h.nombre or h.nombre in NODOS_IGNORADOS:
                        continue
                    if h.clave in hijos or h.clave in en_cola:
                        continue
                    if h.clase == variable:
                        en_cola.add(h.clave)
                        siguiente.append((h.nodeid, False))
                    elif h.clase == objeto:
                        en_cola.add(h.clave)
                        siguiente.append((h.nodeid, True))
            frontera = siguiente

        # ---- 2) Decidir qué es cada nodo, en el orden de siempre --------
        hojas: List[Tuple[_Hijo, str, str]] = []      # (tag, db, prefijo)

        def recorrer(clave: str, db_name: str, prefijo: str,
                     camino: frozenset) -> None:
            for h in hijos.get(clave, ()):
                if not h.nombre or h.nombre in NODOS_IGNORADOS:
                    continue
                if h.clase == variable:
                    if any(n.clase == variable for n in hijos.get(h.clave, ())):
                        if h.clave not in camino and len(camino) < PROFUNDIDAD_MAXIMA:
                            recorrer(h.clave, db_name, f"{prefijo}.{h.nombre}",
                                     camino | {h.clave})
                        continue
                    hojas.append((h, db_name, prefijo))
                elif h.clase == objeto:
                    if h.clave not in camino and len(camino) < PROFUNDIDAD_MAXIMA:
                        recorrer(h.clave, db_name, f"{prefijo}.{h.nombre}",
                                 camino | {h.clave})

        for db in dbs:
            recorrer(db.clave, db.nombre, db.nombre, frozenset({db.clave}))

        # ---- 3) Tipo, rango y valor de cada tag, en bloque --------------
        unicas: Dict[str, ua.NodeId] = {}
        for h, _db, _prefijo in hojas:
            unicas.setdefault(h.clave, h.nodeid)
        claves = list(unicas)
        pares: List[Tuple[ua.NodeId, int]] = []
        for clave in claves:
            nodeid = unicas[clave]
            pares.append((nodeid, ua.AttributeIds.DataType))
            pares.append((nodeid, ua.AttributeIds.ValueRank))
            pares.append((nodeid, ua.AttributeIds.Value))
        datos = await self._leer_atributos(pares)
        atributos = {clave: (datos[3 * i], datos[3 * i + 1], datos[3 * i + 2])
                     for i, clave in enumerate(claves)}

        # Nombre de los tipos que no son los de la norma (TIME, los UDT…):
        # una lectura por TIPO distinto, no una por variable.
        tipos_propios: Dict[str, ua.NodeId] = {}
        for clave in claves:
            dv_tipo = atributos[clave][0]
            if not _bueno(dv_tipo):
                continue
            dt = dv_tipo.Value.Value
            if not isinstance(dt, ua.NodeId):
                continue
            if (dt.NamespaceIndex == 0 and isinstance(dt.Identifier, int)
                    and ua.ObjectIdNames.get(dt.Identifier)):
                continue
            tipos_propios.setdefault(dt.to_string(), dt)
        nombre_tipo: Dict[str, Optional[str]] = {}
        if tipos_propios:
            leidos = await self._leer_atributos(
                [(dt, ua.AttributeIds.BrowseName) for dt in tipos_propios.values()])
            for clave_tipo, dv in zip(tipos_propios, leidos):
                nombre_tipo[clave_tipo] = (
                    getattr(dv.Value.Value, "Name", None) if _bueno(dv) else None)

        # Dimensiones: solo de los arrays.
        rangos: Dict[str, object] = {}
        for clave in claves:
            dv_rango = atributos[clave][1]
            rangos[clave] = dv_rango.Value.Value if _bueno(dv_rango) else -1
        arrays = [c for c in claves
                  if isinstance(rangos[c], int) and rangos[c] >= 1]
        dimensiones: Dict[str, list] = {}
        if arrays:
            leidos = await self._leer_atributos(
                [(unicas[c], ua.AttributeIds.ArrayDimensions) for c in arrays])
            for clave, dv in zip(arrays, leidos):
                try:
                    dimensiones[clave] = list(dv.Value.Value or []) if _bueno(dv) else []
                except TypeError:
                    dimensiones[clave] = []

        # ---- 4) El catálogo ---------------------------------------------
        ahora = _ahora_iso()
        tipo_final: Dict[str, Optional[str]] = {}     # None = se omite
        crudos: Dict[str, str] = {}                   # structs sin decodificar
        for clave in claves:
            dv_tipo, _dv_rango, dv_valor = atributos[clave]
            valor = dv_valor.Value.Value if _bueno(dv_valor) else None
            data_type: Optional[str] = None
            if _bueno(dv_tipo) and isinstance(dv_tipo.Value.Value, ua.NodeId):
                dt = dv_tipo.Value.Value
                if dt.NamespaceIndex == 0 and isinstance(dt.Identifier, int):
                    data_type = ua.ObjectIdNames.get(dt.Identifier)
                if not data_type:
                    data_type = nombre_tipo.get(dt.to_string())
            if not data_type:
                # Sin tipo legible: el del valor, como hacía el recorrido
                # nodo a nodo; y si tampoco hay valor, «Unknown».
                data_type = type(valor).__name__ if _bueno(dv_valor) else "Unknown"
            if data_type in ("ByteString", "Image", "ImagePNG"):
                tipo_final[clave] = None
                continue
            if clave in dimensiones:
                dims = dimensiones[clave]
                data_type = f"{data_type}[{'x'.join(str(d) for d in dims) if dims else ''}]"
            if _es_struct_crudo(valor):
                tipo_final[clave] = None
                crudos[clave] = data_type
                continue
            tipo_final[clave] = data_type

        tags: List[TagInfo] = []
        valores: Dict[str, TagValue] = {}
        for h, db_name, prefijo in hojas:
            full_name = f"{prefijo}.{h.nombre}" if prefijo != h.nombre else h.nombre
            data_type = tipo_final.get(h.clave)
            if data_type is None:
                if h.clave in crudos:
                    logger.warning(
                        "Se omite '%s' (%s): es una estructura que el servidor no "
                        "expone campo a campo. En TIA Portal, marca sus miembros "
                        "como 'Accesible desde OPC UA' o publica las definiciones "
                        "de tipo (FW >= 2.5).", full_name, crudos[h.clave])
                continue
            tags.append(TagInfo(
                name=h.nombre, full_name=full_name, node_id=h.clave,
                data_type=data_type, db_name=db_name,
            ))
            dv_valor = atributos[h.clave][2]
            if _bueno(dv_valor):
                valores[full_name] = TagValue(
                    tag=full_name,
                    value=_a_serializable(dv_valor.Value.Value),
                    data_type=data_type,
                    timestamp=ahora,
                    node_id=h.clave,
                    source_ts=_dt_iso(getattr(dv_valor, "SourceTimestamp", None)),
                    server_ts=_dt_iso(getattr(dv_valor, "ServerTimestamp", None)),
                )
        self._valores_browse = valores
        return tags

    async def _leer_modelo(self) -> None:
        """
        Modelo de la CPU ("CPU 1516-3 PN/DP") desde las propiedades DI del
        nodo del PLC (`DeviceSet/PLC_x/Model` u `OrderNumber`). Solo para
        enseñarlo: si no está, no pasa nada.
        """
        self.modelo = ""
        try:
            ds = await self._buscar_hijo_por_nombre(
                self._client.nodes.objects, self._settings.browse_device_set)
            if ds is None:
                return
            plc = await self._buscar_hijo_por_nombre(ds, self._settings.browse_plc_name)
            if plc is None:
                hijos = await ds.get_children()
                plc = hijos[0] if hijos else None
            if plc is None:
                return
            for prop in ("Model", "OrderNumber", "DeviceModel"):
                n = await self._buscar_hijo_por_nombre(plc, prop)
                if n is None:
                    continue
                v = await n.read_value()
                v = getattr(v, "Text", v)
                if v:
                    self.modelo = str(v)
                    return
        except Exception as exc:  # noqa: BLE001
            logger.debug("Sin modelo de CPU por OPC UA: %s", exc)

    async def _buscar_hijo_por_nombre(self, node: Node, nombre: str) -> Optional[Node]:
        # El `Browse` ya trae el nombre de cada hijo: mirarlo ahí ahorra una
        # lectura por hijo (el nodo del PLC tiene una veintena, y se busca
        # varias veces al conectar). Es la MISMA petición que hace
        # `get_children()`; si algún hijo viniera sin nombre, se pregunta
        # como siempre, uno a uno.
        try:
            descripciones = await node.get_children_descriptions()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("Error buscando hijo '%s': %s", nombre, exc)
            descripciones = None
        if descripciones is not None:
            completo = True
            for d in descripciones:
                n = getattr(d.BrowseName, "Name", None)
                if n == nombre:
                    return self._client.get_node(d.NodeId)
                if not n:
                    completo = False
            if completo:
                return None
        try:
            for child in await node.get_children():
                try:
                    if (await child.read_browse_name()).Name == nombre:
                        return child
                except Exception:  # noqa: BLE001
                    continue
        except Exception as exc:  # noqa: BLE001
            logger.debug("Error buscando hijo '%s': %s", nombre, exc)
        return None

    async def _browse_recursivo(self, node, db_name, prefijo, acumulador) -> None:
        for child in await node.get_children():
            try:
                nombre = (await child.read_browse_name()).Name
            except Exception:  # noqa: BLE001
                continue
            if nombre in NODOS_IGNORADOS:
                continue
            try:
                node_class = await child.read_node_class()
            except Exception:  # noqa: BLE001
                continue
            if node_class == ua.NodeClass.Variable:
                # Un STRUCT / UDT del DB es una Variable (su valor es el
                # struct entero como ExtensionObject) que ADEMÁS tiene como
                # hijos sus miembros, uno por campo marcado "accesible desde
                # OPC UA". Antes se registraba solo el padre y el frontend
                # enseñaba los bytes crudos del struct (`Body=b'\\x00...'`).
                # Si tiene hijos, se entra: lo que se quiere son los campos.
                hijos = await self._hijos_variables(child)
                if hijos:
                    await self._browse_recursivo(
                        child, db_name, f"{prefijo}.{nombre}", acumulador)
                    continue
                await self._registrar_variable(child, db_name, prefijo, nombre, acumulador)
            elif node_class == ua.NodeClass.Object:
                await self._browse_recursivo(child, db_name, f"{prefijo}.{nombre}", acumulador)

    async def _hijos_variables(self, node: Node) -> List[Node]:
        """Hijos de clase Variable de un nodo (los miembros de un struct)."""
        try:
            hijos = await node.get_children()
        except Exception:  # noqa: BLE001
            return []
        salida: List[Node] = []
        for h in hijos:
            try:
                if await h.read_node_class() == ua.NodeClass.Variable:
                    salida.append(h)
            except Exception:  # noqa: BLE001
                continue
        return salida

    async def _registrar_variable(self, child, db_name, prefijo, nombre, acumulador) -> None:
        try:
            data_type = await self._nombre_tipo_dato(child)
            if data_type in ("ByteString", "Image", "ImagePNG"):
                return
            node_id = child.nodeid.to_string()
            full_name = f"{prefijo}.{nombre}" if prefijo != nombre else nombre

            # ¿Es un array? El ValueRank lo dice sin leer el valor. Se anota
            # en el tipo ("Boolean[20]") para que la vista sepa que lo que
            # llega es una lista y no lo pinte como un ON/OFF suelto.
            try:
                rank = await child.read_attribute(ua.AttributeIds.ValueRank)
                rank = rank.Value.Value
            except Exception:  # noqa: BLE001
                rank = -1
            if isinstance(rank, int) and rank >= 1:
                try:
                    dims = await child.read_attribute(ua.AttributeIds.ArrayDimensions)
                    dims = list(dims.Value.Value or [])
                except Exception:  # noqa: BLE001
                    dims = []
                data_type = f"{data_type}[{'x'.join(str(d) for d in dims) if dims else ''}]"

            # Un struct SIN miembros expuestos (o un array de UDT que el
            # servidor no sabe describir) es un ExtensionObject opaco: no
            # hay forma de enlazarlo a un widget. Se omite y se dice por qué,
            # que es mejor que enseñar sus bytes como si fueran un texto.
            try:
                valor = await child.read_value()
            except Exception:  # noqa: BLE001
                valor = None
            if _es_struct_crudo(valor):
                logger.warning(
                    "Se omite '%s' (%s): es una estructura que el servidor no "
                    "expone campo a campo. En TIA Portal, marca sus miembros "
                    "como 'Accesible desde OPC UA' o publica las definiciones "
                    "de tipo (FW >= 2.5).", full_name, data_type)
                return

            acumulador.append(TagInfo(
                name=nombre, full_name=full_name, node_id=node_id,
                data_type=data_type, db_name=db_name,
            ))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Se omite un nodo durante el browse: %s", exc)

    async def _nombre_tipo_dato(self, node: Node) -> str:
        try:
            dt_node = await node.read_data_type()
            if dt_node.NamespaceIndex == 0 and isinstance(dt_node.Identifier, int):
                nombre = ua.ObjectIdNames.get(dt_node.Identifier)
                if nombre:
                    return nombre
            dt_obj = self._client.get_node(dt_node)
            return (await dt_obj.read_browse_name()).Name
        except Exception:  # noqa: BLE001
            try:
                v = await node.read_value()
                return type(v).__name__
            except Exception:  # noqa: BLE001
                return "Unknown"

    # ==================================================================== #
    # Subscriptions en tiempo real
    # ==================================================================== #
    async def subscribe(self, tags: List[TagInfo], callback: DataChangeCallback) -> None:
        if self._client is None:
            raise RuntimeError("subscribe llamado sin conexión activa.")
        if not tags:
            logger.warning("No hay tags para suscribir.")
            return

        await self._cerrar_subscription()
        self.subscription_caida = False

        handler = _SubHandler(self, callback)
        # period = intervalo de publicación (cada cuánto el server envía lotes).
        self._subscription = await self._client.create_subscription(
            period=self._settings.publishing_interval_ms, handler=handler,
        )
        nodos = [self._client.get_node(t.node_id) for t in tags]

        # sampling_interval = cada cuánto el server MUESTREA cada tag (ms).
        muestreo = float(self._settings.sampling_interval_ms)
        self._handles = []
        self.sin_monitorizar = {}
        lote = LOTE_SUSCRIPCION
        if self._limites.get("items"):
            lote = max(1, min(lote, self._limites["items"]))
        # El servidor ya dijo «no caben más»: lo que falta no se le pide.
        lleno = False

        # POR TROZOS, Y MIRANDO LA RESPUESTA DE CADA UNO.
        #
        # `subscribe_data_change` con una lista NO lanza si el servidor
        # rechaza parte de los items: devuelve un `ua.StatusCode` en la
        # posición de cada rechazado y un handle en las demás. Antes se
        # guardaba esa lista tal cual y se anunciaba «3226 MonitoredItems»
        # aunque la CPU hubiera aceptado 1000: los tags del final del browse
        # se quedaban sin notificaciones y nadie lo sabía — «escribo en TIA y
        # aquí nunca cambia». Ahora cada rechazo se cuenta, se nombra y se
        # recuerda (`sin_monitorizar`), y el SubscriptionHandler los cubre con
        # su lectura por turnos.
        #
        # Y EN CUANTO DICE «NO CABEN MÁS», SE PARA. La CPU tiene un tope fijo
        # de items monitorizados (1.000 en una 1511/1513, 2.000 en una
        # 1515/1516): con 5.500 variables, antes se le mandaban los once
        # trozos igualmente y rechazaba nueve enteros, uno por uno, cada vez
        # que se creaba la subscription. Por eso importa el ORDEN en que
        # llegan los tags: los primeros son los que se quedan con los items.
        for i in range(0, len(nodos), lote):
            trozo_nodos = nodos[i:i + lote]
            trozo_tags = tags[i:i + lote]
            if lleno:
                for info in trozo_tags:
                    self.sin_monitorizar[info.full_name] = _ESTADOS_TOPE[0]
                continue
            try:
                handles = await self._subscription.subscribe_data_change(
                    trozo_nodos,
                    queuesize=self._settings.subscription_queue_size,
                    sampling_interval=muestreo,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Suscripción del trozo %d-%d falló (%s). "
                               "Suscribo uno a uno.", i, i + len(trozo_nodos), exc)
                for nodo, info in zip(trozo_nodos, trozo_tags):
                    if lleno:
                        self.sin_monitorizar[info.full_name] = _ESTADOS_TOPE[0]
                        continue
                    try:
                        h = await self._subscription.subscribe_data_change(
                            nodo, queuesize=self._settings.subscription_queue_size,
                            sampling_interval=muestreo,
                        )
                        self._handles.append(h if not isinstance(h, list) else h[0])
                    except Exception as e2:  # noqa: BLE001
                        if isinstance(e2, ua.uaerrors.BadTooManyMonitoredItems):
                            # También aquí: lleno es lleno.
                            self.sin_monitorizar[info.full_name] = _ESTADOS_TOPE[0]
                            lleno = True
                        else:
                            self.sin_monitorizar[info.full_name] = str(e2)
                continue
            if not isinstance(handles, list):
                handles = [handles]
            for h, info in zip(handles, trozo_tags):
                if isinstance(h, ua.StatusCode):
                    self.sin_monitorizar[info.full_name] = h.name
                    if h.name in _ESTADOS_TOPE:
                        lleno = True
                else:
                    self._handles.append(h)

        aceptados = len(self._handles)
        if lleno:
            self.tope_items = aceptados
        if self.sin_monitorizar:
            motivos: Dict[str, int] = {}
            for m in self.sin_monitorizar.values():
                motivos[m] = motivos.get(m, 0) + 1
            ejemplos = ", ".join(list(self.sin_monitorizar)[:5])
            logger.warning(
                "Subscription: el servidor aceptó %d de %d MonitoredItems y "
                "dejó fuera %d (%s). Esos tags no reciben cambios en tiempo "
                "real —la CPU tiene un tope de items monitorizados—; se "
                "actualizan con la lectura por turnos. Primeros: %s",
                aceptados, len(nodos), len(self.sin_monitorizar),
                ", ".join(f"{k}: {v}" for k, v in motivos.items()), ejemplos)
        else:
            logger.info("Subscription: %d MonitoredItems (publish=%dms, sampling=%dms).",
                        aceptados, self._settings.publishing_interval_ms,
                        self._settings.sampling_interval_ms)

    def subscription_viva(self) -> bool:
        return not self.subscription_caida

    # ==================================================================== #
    # Lectura puntual
    # ==================================================================== #
    async def read_tags(self, node_ids: List[str]) -> List[Optional[TagValue]]:
        """
        Lee varios tags con UNA petición `Read` por lote (el S7-1500 admite
        cientos de nodos por petición; se trocea por si el programa es
        grande). Si un lote entero falla, sus posiciones quedan en `None` y
        se sigue con el siguiente: una lectura de contraste no puede tumbar
        la conexión.
        """
        if self._client is None:
            raise RuntimeError("read_tags llamado sin conexión activa.")
        salida: List[Optional[TagValue]] = []
        ahora = _ahora_iso()
        tam = LOTE_LECTURA
        if self._limites.get("read"):
            tam = max(1, min(tam, self._limites["read"]))
        for i in range(0, len(node_ids), tam):
            lote = node_ids[i:i + tam]
            try:
                # `read_attributes` y no `read_values`: trae el StatusCode de
                # CADA item. Un tag que el servidor no puede leer (un STRUCT,
                # un tipo raro) no debe convertirse en un `None` que luego
                # parezca «el PLC lo puso a nada», ni tumbar el lote entero.
                datos = await self._leer_valores(lote)
            except Exception as exc:  # noqa: BLE001
                if not self._aviso_lectura:
                    self._aviso_lectura = True
                    logger.warning("Lectura en bloque fallida (%d nodos): %s. "
                                   "La lectura de contraste no funciona para "
                                   "ese tramo (se avisa una vez).",
                                   len(lote), exc)
                salida.extend([None] * len(lote))
                continue
            for node_id, dv in zip(lote, datos):
                sc = getattr(dv, "StatusCode", None)
                if dv is None or dv.Value is None or (sc is not None and not sc.is_good()):
                    salida.append(None)
                    continue
                valor = dv.Value.Value
                info = self.tag_por_nodeid.get(node_id)
                salida.append(TagValue(
                    tag=info.full_name if info else node_id,
                    value=_a_serializable(valor),
                    data_type=info.data_type if info else type(valor).__name__,
                    timestamp=ahora,
                    node_id=node_id,
                    source_ts=_dt_iso(getattr(dv, "SourceTimestamp", None)),
                    server_ts=_dt_iso(getattr(dv, "ServerTimestamp", None)),
                ))
        return salida

    def _nodeid(self, node_id: str) -> ua.NodeId:
        """El NodeId de un tag del catálogo, sin volver a interpretar el texto."""
        nid = self._nodeids.get(node_id)
        if nid is None:
            nid = ua.NodeId.from_string(node_id)
            if len(self._nodeids) > 200_000:      # nunca crece sin límite
                self._nodeids.clear()
            self._nodeids[node_id] = nid
        return nid

    async def _leer_valores(self, lote: List[str]) -> list:
        """
        Una petición `Read` con el valor de cada tag del lote.

        Los que estén REGISTRADOS (`registrar_lectura`) se piden por el
        identificador que dio el servidor al registrarlos. Si eso falla —el
        servidor olvidó el registro, o la petición entera no pasa—, se lee
        por el NodeId de siempre y se deja de usar el registro: lo que no
        puede pasar es que una optimización deje un tag sin valor.
        """
        registrados = [self._registrados.get(n) for n in lote]
        if not any(r is not None for r in registrados):
            return await self._client.uaclient.read_attributes(
                [self._nodeid(n) for n in lote], ua.AttributeIds.Value)

        try:
            datos = await self._client.uaclient.read_attributes(
                [r if r is not None else self._nodeid(n)
                 for n, r in zip(lote, registrados)],
                ua.AttributeIds.Value)
        except asyncio.CancelledError:
            raise
        except ConnectionError:
            raise
        except Exception as exc:  # noqa: BLE001
            datos = await self._client.uaclient.read_attributes(
                [self._nodeid(n) for n in lote], ua.AttributeIds.Value)
            # Por el NodeId normal sí funciona: el problema es el registro.
            logger.warning("La lectura registrada falló (%s: %s). Se sigue "
                           "leyendo por el NodeId normal.",
                           type(exc).__name__, exc)
            self._registrados = {}
            self._registro_disponible = False
            return datos

        # Un registrado que vuelve con estado malo: puede ser el registro
        # (caducó) y no el tag. Se repite SOLO ese, por su NodeId normal, y
        # se le quita el registro para no repetir la jugada en cada vuelta.
        dudosos = [k for k, (r, dv) in enumerate(zip(registrados, datos))
                   if r is not None and not _bueno(dv)]
        if dudosos:
            for k in dudosos:
                self._registrados.pop(lote[k], None)
            try:
                otra = await self._client.uaclient.read_attributes(
                    [self._nodeid(lote[k]) for k in dudosos],
                    ua.AttributeIds.Value)
                datos = list(datos)
                for k, dv in zip(dudosos, otra):
                    datos[k] = dv
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("Relectura sin registro fallida: %s", exc)
        return datos

    async def registrar_lectura(self, node_ids: List[str]) -> int:
        """
        LECTURA REGISTRADA (`RegisterNodes`) para tags que se van a leer una
        y otra vez.

        Un `Read` por NodeId de texto (`ns=3;s="DB"."var"`) obliga a la CPU a
        buscar la variable por su nombre en CADA lectura. Al registrarla, el
        servidor resuelve esa búsqueda una vez y devuelve un identificador
        directo; Siemens cifra la diferencia entre 2 y 10 veces según la CPU.
        Para las variables que no caben en la subscription —y que por eso se
        leen por turnos, sin parar— es la diferencia entre cargar el PLC y
        no cargarlo.

        Los identificadores valen solo para esta sesión (al reconectar se
        registran de nuevo). El servidor pone un tope (10.000 en una
        1511/1513): se registra por trozos y, al primer «no», se sigue con
        los que ya hay. Un servidor que no sepa registrar (S7-1200) deja
        todo como estaba. Devuelve cuántos registró en esta llamada.
        """
        if self._client is None or not self._registro_disponible:
            return 0
        nuevos = [n for n in dict.fromkeys(node_ids)
                  if n not in self._registrados]
        if not nuevos:
            return 0
        lote = LOTE_REGISTRO
        if self._limites.get("register"):
            lote = max(1, min(lote, self._limites["register"]))
        hechos = 0
        for i in range(0, len(nuevos), lote):
            trozo = nuevos[i:i + lote]
            originales = [self._nodeid(n) for n in trozo]
            try:
                devueltos = await self._client.uaclient.register_nodes(originales)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._registro_disponible = False
                logger.info(
                    "Lectura registrada: el servidor no registra más nodos "
                    "(%s: %s). Hay %d registrados; el resto se lee por su "
                    "NodeId normal.", type(exc).__name__, exc,
                    len(self._registrados))
                break
            if len(devueltos) != len(trozo):
                self._registro_disponible = False
                break
            for n, original, registrado in zip(trozo, originales, devueltos):
                # Un servidor que devuelve el mismo NodeId no ha registrado
                # nada: no hay atajo que guardar.
                if registrado is None or registrado == original:
                    continue
                self._registrados[n] = registrado
                hechos += 1
        if hechos:
            logger.info("Lectura registrada: %d nodos (%d en total).",
                        hechos, len(self._registrados))
        return hechos

    async def read_tag(self, node_id: str) -> TagValue:
        if self._client is None:
            raise RuntimeError("read_tag llamado sin conexión activa.")
        node = self._client.get_node(node_id)
        valor = await node.read_value()
        info = self.tag_por_nodeid.get(node_id)
        return TagValue(
            tag=info.full_name if info else node_id,
            value=_a_serializable(valor),
            data_type=info.data_type if info else type(valor).__name__,
            timestamp=_ahora_iso(),
            node_id=node_id,
        )

    async def write_tag(self, node_id: str, valor: object) -> TagValue:
        """
        Escribe en un tag del S7-1500 y devuelve el valor RELEÍDO.

        El tipo se pregunta al servidor con `read_data_type_as_variant_type()`
        en vez de deducirlo del `data_type` que guardamos al hacer el browse.
        Son dos fuentes distintas y la del servidor es la que manda: nuestro
        catálogo pudo quedarse viejo si alguien recargó el programa del PLC, y
        escribir con un Variant equivocado es justo lo que hay que evitar.

        La relectura posterior no es opcional en un HMI: en un S7 es normal que
        el programa sobrescriba una consigna en el mismo ciclo de scan si esa
        variable la gobierna un bloque. Sin releer, la interfaz diría "escrito"
        y el PLC tendría otra cosa.
        """
        if self._client is None:
            raise RuntimeError("write_tag llamado sin conexión activa.")

        node = self._client.get_node(node_id)
        info = self.tag_por_nodeid.get(node_id)

        try:
            tipo_variante = await node.read_data_type_as_variant_type()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                f"No se pudo leer el tipo de dato de '{node_id}' en el PLC: {exc}"
            ) from exc

        # El nombre del tipo sale del propio servidor (Boolean, Int16, Float…),
        # que es el mismo vocabulario que entiende `escritura.convertir`.
        nombre_tipo = tipo_variante.name
        valor_convertido = convertir(valor, nombre_tipo)

        try:
            await node.write_value(
                ua.DataValue(ua.Variant(valor_convertido, tipo_variante))
            )
        except ua.UaStatusCodeError as exc:
            # El caso más común con diferencia: la variable existe y se puede
            # leer, pero el servidor OPC UA del S7 la expone como de solo
            # lectura. Merece un mensaje que diga qué hacer en TIA Portal.
            raise PermissionError(
                f"El PLC rechazó la escritura en '{info.full_name if info else node_id}': "
                f"{exc}. Si el código es BadUserAccessDenied o BadNotWritable, la "
                f"variable está como solo lectura en el servidor OPC UA: en TIA "
                f"Portal, propiedades del DB, hay que marcarla como accesible y "
                f"escribible desde OPC UA."
            ) from exc

        logger.info("Escrito %s = %r en %s",
                    info.full_name if info else node_id, valor_convertido,
                    self._settings.opcua_endpoint)

        # Releer HASTA que el servidor refleje lo escrito (ver
        # CONFIRMACION_INTENTOS). La primera lectura suele traer todavía el
        # valor de la caché anterior.
        tv = await self.read_tag(node_id)
        intentos = 1
        while not _coincide(tv.value, valor_convertido) and intentos < CONFIRMACION_INTENTOS:
            await asyncio.sleep(CONFIRMACION_ESPERA_S)
            tv = await self.read_tag(node_id)
            intentos += 1
        if not _coincide(tv.value, valor_convertido):
            logger.warning("Tras escribir %s = %r, el PLC devuelve %r "
                           "(%d relecturas en %.0f ms): el programa lo pisa "
                           "o el servidor no lo refresca.",
                           info.full_name if info else node_id, valor_convertido,
                           tv.value, intentos,
                           intentos * CONFIRMACION_ESPERA_S * 1000)
        elif intentos > 1:
            logger.debug("Escritura de %s confirmada a la relectura %d.",
                         info.full_name if info else node_id, intentos)
        return tv

    # ==================================================================== #
    # Watchdog
    # ==================================================================== #
    async def check_alive(self) -> bool:
        if self._client is None or not self._connected:
            return False
        try:
            await self._client.nodes.server_state.read_value()
            return True
        except Exception:  # noqa: BLE001
            self._connected = False
            return False
