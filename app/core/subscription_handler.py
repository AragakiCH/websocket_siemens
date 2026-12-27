# -*- coding: utf-8 -*-
"""
subscription_handler.py
=======================
Orquesta el ciclo de vida de la conexión con UN PLC y el puente hacia los
clientes WebSocket. Es el "cerebro" por-PLC del servicio:

  * Conecta el driver, hace el browse de tags y crea la subscription.
  * Recibe los cambios de valor del driver (callback) y los reenvía por
    broadcast a los clientes WebSocket, etiquetados con el PLC de origen.
  * Mantiene un snapshot en memoria (último valor de cada tag) para servir a
    clientes nuevos y a los endpoints REST.
  * Supervisa la conexión (watchdog) y, ante caídas, reconecta con backoff
    exponencial recreando la subscription automáticamente.
  * Con programas GRANDES (más variables que MonitoredItems admite la CPU),
    reparte: los items de la subscription van primero a las variables que el
    proyecto usa, y lo que no cabe se lee por turnos —primero lo que alguna
    vista tiene EN PANTALLA en ese momento— (ver `_sondear`).

En modo MULTI-PLC hay una instancia de esta clase por cada PLC; el PlcManager
las agrega. Cada handler etiqueta sus mensajes con `plc_id`, de modo que un PLC
caído no afecta a los demás.

Trabaja contra la interfaz abstracta PlcDriver, no contra OPC UA directamente,
de modo que soportar otro protocolo en el futuro no requiere tocar esta clase.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from datetime import datetime, timezone
from typing import Callable, Dict, Iterable, List, Optional

from app.config.settings import Settings
from app.core.claves import IndiceNombres
from app.core.connection_manager import ConnectionManager
from app.drivers.plc_driver import PlcDriver, TagInfo, TagValue

logger = logging.getLogger("subscription_handler")

# ---- Lectura por turnos (programas grandes) ----------------------------- #
#
# Variables por petición, como mucho. El mismo lote que usa el driver OPC UA
# para leer.
LOTE_SONDEO = 250
# …y como poco. Con una CPU LENTA las tandas se achican para que ninguna
# petición tenga al PLC ocupado más de `DURACION_TANDA_S` de un tirón: es lo
# que espera, en el peor caso, una orden del operador que llega justo cuando
# acaba de salir una tanda. Con una CPU normal (250 variables en bastante
# menos que eso) no cambia nada.
LOTE_MINIMO = 25
# Nodos por petición al registrar la lectura DESPUÉS de estar en línea (ver
# `_rematar_arranque`): trozos cortos, para que entre uno y otro pasen las
# lecturas por turnos y las órdenes del operador.
LOTE_REMATE = 250
DURACION_TANDA_S = 0.1
# LAS ÓRDENES DEL OPERADOR VAN ANTES. Mientras hay una escritura en marcha no
# se lanzan tandas nuevas de lectura por turnos ni de contraste: la orden no
# hace cola detrás de lecturas que pueden esperar. Como mucho se aguanta
# esto, por si una orden se quedara colgada.
ESPERA_MAX_ORDEN_S = 2.0
# Parte de cada ciclo que, como mucho, se dedica a las variables «lentas»
# (las que el proyecto no usa). Lo que no dé tiempo sigue en el ciclo
# siguiente: las que SÍ se usan no esperan por ellas.
PARTE_LENTAS = 0.6
# Y a las «rápidas» (las usa el proyecto, pero nadie las tiene en pantalla
# ahora). Normalmente se leen todas en cada ciclo y esto ni se nota; solo
# cuenta cuando son tantas que la CPU no da para leerlas en ese rato:
# entonces se reparten entre varios ciclos, para que las que SÍ están en
# pantalla sigan poniéndose al día cada ciclo.
PARTE_RAPIDAS = 0.4
# Cada cuánto se vuelve a mirar qué variables usa el proyecto (alguien pudo
# enlazar un widget nuevo) y, si hace falta, se cambian de turno.
REVISION_PRIORIDAD_S = 30.0
# Rehacer la subscription para dar los MonitoredItems a variables que han
# empezado a usarse: como mucho cada 10 minutos (cada minuto si de golpe
# son muchas, p. ej. al importar un proyecto). Siemens pide tocar las
# subscriptions lo menos posible: crearlas es lo que más carga a la CPU.
REPARTO_ESPERA_S = 600.0
REPARTO_ESPERA_MUCHAS_S = 60.0
REPARTO_MUCHAS = 50
# Recrear una subscription que no entrega: espera entre un intento y el
# siguiente. Se dobla cada vez que recrearla no sirvió, hasta una hora.
RECREO_ESPERA_INICIAL_S = 60.0
RECREO_ESPERA_MAXIMA_S = 3600.0


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mismo_catalogo(a: List[TagInfo], b: List[TagInfo]) -> bool:
    """¿Son las mismas variables, con el mismo nodo y tipo? (el orden da igual)."""
    if len(a) != len(b):
        return False
    de_b = {t.full_name: (t.node_id, t.data_type) for t in b}
    if len(de_b) != len(b):
        return False
    return all(de_b.get(t.full_name) == (t.node_id, t.data_type) for t in a)


class SubscriptionHandler:
    """Puente de UN PLC hacia el WebSocket, con reconexión automática."""

    def __init__(
        self,
        driver: PlcDriver,
        manager: ConnectionManager,
        settings: Settings,
        plc_id: str,
        endpoint: str = "",
        plc_nombre: str = "",
        vendor: str = "siemens",
        snapshot_global=None,
        tags_store=None,
        prioridad: Optional[Callable[[str], Iterable[str]]] = None,
        permanentes: Optional[Callable[[str], Iterable[str]]] = None,
        a_la_vista: Optional[Callable[[str], Iterable[str]]] = None,
        al_cambiar_catalogo=None,
    ) -> None:
        self._driver = driver
        # A quién avisar cuando un browse trae el catálogo: recibe
        # (plc_id, tags de antes, tags de ahora) y puede ser una corrutina.
        # Lo usa PlcManager para habilitar para escritura las variables
        # nuevas donde se pidió. Opcional, como el resto.
        self._al_cambiar_catalogo = al_cambiar_catalogo
        self._manager = manager
        self._settings = settings
        # Función que construye el snapshot de TODOS los PLCs (la de
        # PlcManager). Se difunde al terminar de conectar; ver
        # `_conectar_y_suscribir` para el porqué. Opcional para no romper a
        # quien construya el handler a mano (pruebas).
        self._snapshot_global = snapshot_global

        # Identidad del PLC (para etiquetar mensajes y agregación multi-PLC).
        self.plc_id = plc_id
        self.endpoint = endpoint
        self.plc_nombre = plc_nombre
        # Marca del PLC ('siemens' | 'rexroth'). Solo informativa: esta clase
        # trabaja contra la interfaz PlcDriver, no contra un protocolo concreto.
        self.vendor = vendor

        # Snapshot en memoria: full_name -> TagValue (último valor conocido).
        self._snapshot: Dict[str, TagValue] = {}
        # Tags descubiertos en el último browse. Se arranca con el catálogo
        # guardado en disco (ver tags_store.py): así, con el PLC apagado o
        # tras reiniciar el servicio, sus variables siguen listadas y los
        # widgets enseñan a qué están enlazados. Opcional para no romper a
        # quien construya el handler a mano (pruebas).
        self._tags_store = tags_store
        self._tags: List[TagInfo] = []
        # (lista, largo, índice) para `nombre_real`; ver ahí.
        self._indice_nombres: Optional[tuple] = None
        if tags_store is not None:
            try:
                self._tags = tags_store.cargar(plc_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[%s] No se pudo cargar el catálogo de tags: "
                               "%s", plc_id, exc)
        # ¿Se avisó a las vistas de que este PLC está conectado? Sirve para
        # avisar UNA vez de la caída, venga por donde venga.
        self._avisado_conectado: bool = False

        # Estado del supervisor.
        self._running: bool = False
        self._supervisor_task: Optional[asyncio.Task] = None
        # Estado de conexión legible para /health.
        self.estado_conexion: str = "desconectado"
        self.ultimo_error: str = ""

        # Vigilancia de que la subscription ENTREGA. `time.monotonic()` del
        # último cambio que llegó por la subscription (no cuenta lo que
        # descubre la reconciliación) y cuántos cambios ha encontrado la
        # reconciliación en el PLC desde la última vez que la subscription
        # entregó algo.
        self._ultimo_dato_sub: float = 0.0
        self._cambios_sin_sub: int = 0
        self._ultima_vuelta: float = 0.0
        # Por tag: cuándo entregó la subscription su último cambio, y cuándo
        # se escribió desde aquí. Sirve para dos cosas: saber si un cambio
        # que vio la lectura directa llegó después por la subscription (si
        # no, es que no entrega), y no pisar un valor recién llegado con una
        # lectura que se pidió ANTES de que cambiara.
        self._ultimo_sub_tag: Dict[str, float] = {}
        self._ultima_escritura: Dict[str, float] = {}
        # Cambios que vio la lectura de contraste y que la subscription
        # todavía no había entregado: tag -> cuándo se vieron.
        self._sospechosos: Dict[str, float] = {}
        # Tags por los que se recreó la subscription la última vez, y tags
        # que siguieron «perdiendo» cambios después de recrearla. A estos
        # últimos recrearla no les sirve —son señales que parpadean más
        # rápido de lo que el servidor muestrea—, así que dejan de contar
        # como prueba: si no, se recrearía una y otra vez por su culpa.
        self._culpables: set = set()
        self._no_cuentan: set = set()
        self._perdidos_acumulados: set = set()
        self._rondas_limpias: int = 0
        self._ultima_subscription: float = 0.0
        self._espera_recreo: float = RECREO_ESPERA_INICIAL_S

        # ---- Programas grandes ------------------------------------------
        # Qué variables de este PLC usa de verdad el proyecto (pantallas,
        # alarmas, histórico). Lo dice una función que pone el PlcManager;
        # sin ella no hay preferencias y todo va en el orden del browse.
        self._prioridad = prioridad
        self._en_uso: frozenset = frozenset()
        self._ultima_revision: float = 0.0
        # De esas, las que el servidor necesita A TODAS HORAS (alarmas,
        # histórico, grabaciones), haya o no alguien mirándolas.
        self._permanentes_fn = permanentes
        self._permanentes: frozenset = frozenset()
        # Y las que ALGUNA VISTA tiene en pantalla ahora mismo: lo dice
        # cada runtime por su WebSocket y cambia al navegar.
        self._a_la_vista_fn = a_la_vista
        # Cómo se pone al día cada variable:
        #   monitorizadas  la subscription (tiempo real) + contraste
        #   fijas          permanentes que se quedaron sin MonitoredItem:
        #                  TODAS en cada ciclo (`poll_interval_ms`)
        #   a la vista     sin MonitoredItem y en pantalla ahora: TODAS en
        #                  cada ciclo, y nada más aparecer en pantalla
        #   rápidas        en uso, pero sin MonitoredItem y sin nadie
        #                  mirándolas: todas en cada ciclo si da tiempo; si
        #                  no, por tandas
        #   lentas         nadie las usa: se leen por tandas, la vuelta
        #                  completa cada `poll_lento_interval_ms`
        self._monitorizados: List[TagInfo] = []
        self._fijos: List[TagInfo] = []
        self._rapidos: List[TagInfo] = []
        self._lentos: List[TagInfo] = []
        self._pos_rapidos: int = 0
        self._pos_lentos: int = 0
        self._tarea_sondeo: Optional[asyncio.Task] = None
        # Lo que se termina de hacer con el PLC ya en línea (lectura
        # registrada, valores sueltos): ver `_rematar_arranque`.
        self._tarea_remate: Optional[asyncio.Task] = None
        # Cuánto tardó cada paso de la última conexión, en segundos. Sale en
        # `/health` (`arranque`): es lo que deja ver, en una planta de
        # verdad, en qué se va el tiempo entre «conectado» y «en línea».
        self._arranque: Dict[str, float] = {}
        # «A la vista»: se rehace solo cuando cambia lo que dicen las
        # vistas o cambia el reparto (`_actualizar_vista`).
        self._vista: List[TagInfo] = []
        self._vista_nombres: frozenset = frozenset()
        self._vista_origen: object = None
        self._vista_reparto: int = -1
        self._reparto: int = 0
        # Lo levanta `avisar_vista()` cuando una vista cambia de pantalla:
        # despierta a la lectura por turnos para leer ya lo que llega.
        self._vista_evento: Optional[asyncio.Event] = None
        # Órdenes del operador en marcha (leer-para-escribir y escribir):
        # mientras haya alguna, la lectura por turnos cede el paso.
        self._ordenes: int = 0
        # Lo que tarda el PLC en leer UNA variable por turnos (media móvil;
        # 0 = aún no se sabe). Decide el tamaño de las tandas: ver `_lote`.
        self._seg_por_variable: float = 0.0
        # Para el estado: cuánto dura un ciclo y cada vuelta.
        self._ciclo_sondeo_s: float = 0.0
        self._vuelta_rapidas_s: float = 0.0
        self._inicio_vuelta_rapidas: float = 0.0
        self._vuelta_lentas_s: float = 0.0
        self._inicio_vuelta_lentas: float = 0.0
        # En qué anda la conexión: conectando | descubriendo | suscribiendo
        # | leyendo | en_linea. Es lo que deja decir «descubriendo
        # variables…» en vez de «conectado, 0 variables».
        self.fase: str = ""
        # Alguien pidió volver a descubrir las variables (ver
        # `pedir_relectura`). Lo recoge el watchdog en su siguiente vuelta.
        self._releer_pedido: bool = False
        # Alguien acaba de cambiar lo que el proyecto usa (un grupo del
        # histórico nuevo, por ejemplo): el reparto se revisa en la próxima
        # vuelta del watchdog, no cuando toque. Ver `revisar_uso_pronto`.
        self._revisar_pedido: bool = False
        # El driver acaba de ver caerse la conexión (o duda de ella): el
        # watchdog lo comprueba YA, sin esperar a su siguiente vuelta. Ver
        # `_al_perder_conexion`.
        self._caida_vista: bool = False
        if hasattr(driver, "al_perder_conexion"):
            driver.al_perder_conexion = self._al_perder_conexion
        # RECONECTAR CON EL CATÁLOGO ANTERIOR (ver `_conectar_y_suscribir`).
        #   _catalogo_propio     el catálogo actual lo descubrió ESTE proceso
        #                        en ESTE PLC (no viene del disco ni de un
        #                        proyecto importado);
        #   _browse_obligado     el siguiente intento descubre las variables
        #                        antes de dar el PLC por conectado, pase lo
        #                        que pase (lo pidió una persona, o el intento
        #                        con el catálogo anterior no llegó a puerto);
        #   _tarea_redescubrir   el descubrimiento en segundo plano;
        #   _catalogo_pendiente  lo que trajo, si es distinto de lo que hay:
        #                        lo aplica el watchdog en su siguiente vuelta.
        self._catalogo_propio: bool = False
        self._browse_obligado: bool = False
        self._tarea_redescubrir: Optional[asyncio.Task] = None
        self._catalogo_pendiente: Optional[List[TagInfo]] = None
        # Cómo fue la última reconexión, para `/health`.
        self._reconexion: Dict[str, object] = {}

    # Prefijo del logger para distinguir PLCs en los logs.
    def _log(self, nivel: int, msg: str, *args) -> None:
        logger.log(nivel, f"[{self.plc_id}] " + msg, *args)

    # ------------------------------------------------------------------ #
    # Arranque / parada
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        """Lanza el supervisor en segundo plano (no bloquea el arranque)."""
        self._running = True
        self._supervisor_task = asyncio.create_task(self._supervisor())
        self._log(logging.INFO, "Handler iniciado (endpoint=%s).", self.endpoint)

    async def stop(self) -> None:
        """Detiene el supervisor y cierra limpiamente la conexión con el PLC."""
        self._running = False
        if self._supervisor_task is not None:
            self._supervisor_task.cancel()
            try:
                await self._supervisor_task
            except asyncio.CancelledError:
                pass
        await self._parar_sondeo()
        await self._parar_remate()
        await self._parar_redescubrimiento()
        try:
            await self._driver.disconnect()
        except Exception as exc:  # noqa: BLE001
            self._log(logging.WARNING, "Error al cerrar el driver: %s", exc)
        self.estado_conexion = "desconectado"
        self.fase = ""
        self._log(logging.INFO, "Handler detenido.")

    # ------------------------------------------------------------------ #
    # Callback de cambios de valor (lo invoca el driver)
    # ------------------------------------------------------------------ #
    async def on_data_change(self, tag_value: TagValue) -> None:
        """
        Recibe un cambio de valor desde el driver (la subscription), actualiza
        el snapshot y hace broadcast a los clientes WebSocket, etiquetando el
        PLC de origen.
        """
        ahora = time.monotonic()
        self._ultimo_dato_sub = ahora
        self._ultimo_sub_tag[tag_value.tag] = ahora
        await self._difundir_valor(tag_value)

    async def _difundir_valor(self, tag_value: TagValue) -> None:
        """Snapshot + broadcast. Común a la subscription y a la reconciliación."""
        self._snapshot[tag_value.tag] = tag_value
        mensaje = {
            "timestamp": tag_value.timestamp,     # recepción en el backend
            "plc": self.plc_id,
            "tag": tag_value.tag,
            "value": tag_value.value,
            "type": tag_value.data_type,
            "source_ts": tag_value.source_ts,     # cuándo cambió en el PLC
            "server_ts": tag_value.server_ts,     # marca del servidor OPC UA
            "delta_ms": tag_value.delta_ms,       # ms desde el cambio anterior
        }
        await self._manager.broadcast(mensaje)

    # ------------------------------------------------------------------ #
    # Estado expuesto para agregación (lo consume el PlcManager)
    # ------------------------------------------------------------------ #
    def snapshot_entries(self) -> Dict[str, dict]:
        """
        Devuelve las entradas de snapshot de este PLC con clave compuesta
        '<plc_id>|<tag>' para evitar colisiones entre PLCs.
        """
        salida: Dict[str, dict] = {}
        en_linea = self._en_linea()

        # Primero el CATÁLOGO: todo tag conocido va en el snapshot, tenga o
        # no valor. Sin conexión el valor es None (la vista pinta «—»): se
        # conserva la variable y su enlace, no un dato viejo que parezca
        # actual.
        for info in self._tags:
            fv = self._snapshot.get(info.full_name) if en_linea else None
            if fv is not None:
                continue  # con valor: lo pone el bucle de abajo
            salida[f"{self.plc_id}|{info.full_name}"] = {
                "plc": self.plc_id,
                "tag": info.full_name,
                "value": None,
                "type": info.data_type,
                "timestamp": None,
                "source_ts": None,
                "server_ts": None,
                "delta_ms": None,
            }
        if not en_linea:
            return salida

        for fv in self._snapshot.values():
            clave = f"{self.plc_id}|{fv.tag}"
            salida[clave] = {
                "plc": self.plc_id,
                "tag": fv.tag,
                "value": fv.value,
                "type": fv.data_type,
                "timestamp": fv.timestamp,
                "source_ts": fv.source_ts,
                "server_ts": fv.server_ts,
                "delta_ms": fv.delta_ms,
            }
        return salida

    def entradas_de(self, nombres) -> Dict[str, dict]:
        """
        Las mismas entradas que `snapshot_entries()`, pero SOLO de los tags
        pedidos y solo de los que tienen valor ahora mismo.

        Existe para quien necesita unas pocas variables muchas veces por
        segundo (el historiador muestrea cada grupo cada periodo): armar el
        snapshot entero —un diccionario por cada tag del PLC— para quedarse
        con 300 de 5.000 era, medido con dos PLC de 5.500 variables, más de
        una décima parte de la CPU del backend.
        """
        salida: Dict[str, dict] = {}
        if not self._en_linea():
            return salida
        for nombre in nombres:
            fv = self._snapshot.get(nombre)
            if fv is None:
                continue
            salida[f"{self.plc_id}|{fv.tag}"] = {
                "plc": self.plc_id,
                "tag": fv.tag,
                "value": fv.value,
                "type": fv.data_type,
                "timestamp": fv.timestamp,
                "source_ts": fv.source_ts,
                "server_ts": fv.server_ts,
                "delta_ms": fv.delta_ms,
            }
        return salida

    def get_tags_con_valor(self) -> List[dict]:
        """Lista de tags de este PLC con su último valor (para GET /tags)."""
        salida: List[dict] = []
        en_linea = self._en_linea()
        for info in self._tags:
            # Sin conexión no se sirve el último valor conocido: ver
            # `snapshot_entries`.
            fv = self._snapshot.get(info.full_name) if en_linea else None
            salida.append(
                {
                    "plc": self.plc_id,
                    "tag": info.full_name,
                    "name": info.name,
                    "db": info.db_name,
                    "node_id": info.node_id,
                    "type": info.data_type,
                    "value": fv.value if fv else None,
                    "timestamp": fv.timestamp if fv else None,
                    "source_ts": fv.source_ts if fv else None,
                    "delta_ms": fv.delta_ms if fv else None,
                }
            )
        return salida

    def get_browse_tree(self) -> dict:
        """Árbol de tags de este PLC agrupados por Data Block (para GET /browse)."""
        arbol: Dict[str, List[dict]] = {}
        for info in self._tags:
            arbol.setdefault(info.db_name, []).append(
                {
                    "name": info.name,
                    "full_name": info.full_name,
                    "node_id": info.node_id,
                    "type": info.data_type,
                }
            )
        return {
            "plc": self.plc_id,
            "nombre": self.plc_nombre,
            "vendor": self.vendor,
            "endpoint": self.endpoint,
            # Siemens: Data Blocks. Rexroth: programas (POUs).
            "data_blocks": arbol,
        }

    def health(self) -> dict:
        """Estado de este PLC (para GET /health)."""
        return {
            "plc": self.plc_id,
            "nombre": self.plc_nombre,
            "vendor": self.vendor,
            "endpoint": self.endpoint,
            "conectado": self._driver.is_connected(),
            "estado_conexion": self.estado_conexion,
            "num_tags": len(self._tags),
            # Solo Rexroth: 'subscription' o 'polling' (el driver decide solo).
            "modo_lectura": getattr(self._driver, "modo_lectura", "subscription"),
            # Modelo de la CPU, si el driver lo pudo leer ("CPU 1214C DC/DC/Rly",
            # "1769-L33ER"). Es lo que evita llamar "S7-1500" a un 1200.
            "modelo": getattr(self._driver, "modelo", "") or "",
            # Último fallo de conexión, para que "Desconectado" diga POR QUÉ.
            "ultimo_error": self.ultimo_error,
            # Tags cuyo MonitoredItem rechazó el servidor (tope de la CPU):
            # se actualizan con la lectura por turnos (ver `sondeo`).
            "sin_monitorizar": len(getattr(self._driver, "sin_monitorizar", {}) or {}),
            # Intervalos configurados: cada cuánto se muestrea y se publica.
            "sampling_interval_ms": self._settings.sampling_interval_ms,
            "publishing_interval_ms": self._settings.publishing_interval_ms,
            # En qué anda la conexión y, mientras descubre, cuántos nodos
            # lleva vistos: un programa grande tarda unos segundos y la
            # vista puede decirlo en vez de enseñar «0 variables».
            "fase": self.fase,
            # Cuánto tardó cada paso de la última conexión (segundos).
            "arranque": dict(self._arranque),
            # Si la última conexión reutilizó el catálogo anterior, y qué
            # dijo después el descubrimiento en segundo plano.
            "reconexion": dict(self._reconexion),
            "explorados": int(getattr(self._driver, "progreso_browse", 0) or 0),
            # Cuántas variables de este PLC usa el proyecto, y cómo se
            # reparten las que no caben en la subscription.
            "en_uso": len(self._en_uso),
            # Cuántas tiene EN PANTALLA alguna vista ahora mismo (con
            # MonitoredItem o sin él).
            "a_la_vista": self._cuantas_a_la_vista(),
            "sondeo": {
                # Sin MonitoredItem y leídas en CADA ciclo: las que están
                # en pantalla y las de alarmas/histórico que no cupieron.
                "a_la_vista": len(self._vista),
                "fijas": len(self._fijos),
                "rapidas": len(self._rapidos),
                "lentas": len(self._lentos),
                "ciclo_ms": round(self._ciclo_sondeo_s * 1000),
                "vuelta_rapidas_ms": round(self._vuelta_rapidas_s * 1000),
                "vuelta_lentas_ms": round(self._vuelta_lentas_s * 1000),
            },
        }

    # ==================================================================== #
    # Escritura
    # ==================================================================== #
    def buscar_tag(self, nombre: str) -> Optional[TagInfo]:
        """
        Encuentra un tag por su `full_name` o por su `node_id`.

        Se aceptan los dos porque son dos vocabularios reales del sistema: la
        interfaz y las recetas hablan de `DB_snap7.setpoint_temp`, mientras
        que el historizador y los widgets a veces arrastran el node_id crudo.
        Obligar a normalizar en cada punto de llamada solo garantiza que
        alguien se olvide.
        """
        if not nombre:
            return None
        for t in self._tags:
            if t.full_name == nombre or t.node_id == nombre:
                return t
        return None

    def soporta_escritura(self) -> bool:
        return self._driver.soporta_escritura()

    async def leer(self, node_id: str) -> TagValue:
        """
        Lee un tag AHORA, sin esperar a la siguiente notificación.

        Existe para el paso previo a una escritura: para poder deshacer hay
        que saber qué había, y el snapshot en memoria puede llevar rato sin
        refrescarse si ese tag no ha cambiado. Guardar como "valor anterior"
        algo que solo era el último notificado haría que la vuelta atrás
        restaurase un valor viejo.
        """
        if not self._driver.is_connected():
            raise ConnectionError(
                f"El PLC '{self.plc_id}' ({self.endpoint}) no está conectado.")
        with self._orden():
            return await self._driver.read_tag(node_id)

    async def escribir(self, node_id: str, valor: object) -> TagValue:
        """
        Escribe y devuelve el valor releído por el driver.

        El snapshot en memoria se actualiza con lo RELEÍDO, no con lo que se
        pidió escribir. Si el PLC guardó otra cosa —un Real que recorta
        precisión, o un bloque que pisa la consigna—, la interfaz debe ver la
        verdad y no el deseo. Sin esto habría un intervalo, hasta la siguiente
        notificación de la subscription, en el que la pantalla mostraría un
        valor que el PLC nunca tuvo.
        """
        if not self._driver.is_connected():
            raise ConnectionError(
                f"El PLC '{self.plc_id}' ({self.endpoint}) no está conectado.")

        with self._orden():
            tv = await self._driver.write_tag(node_id, valor)
        if tv is not None:
            # Se apunta CUÁNDO: una lectura por turnos que se pidió antes de
            # esta escritura traería el valor de antes, y sin esta marca lo
            # volvería a poner en pantalla («escribo 5 y vuelve a salir 3»).
            self._ultima_escritura[tv.tag] = time.monotonic()
            # SNAPSHOT **Y** BROADCAST. Antes solo se actualizaba el snapshot
            # en memoria, y las vistas no se enteraban: Configuración seguía
            # enseñando el valor viejo y el widget, al terminar de editar,
            # volvía a pintar el de su lista, que era el viejo. Y la red de
            # seguridad tampoco lo arreglaba: la reconciliación compara el
            # PLC con ESTE snapshot, que ya tenía el valor nuevo, así que
            # «no había nada que difundir». Si además el tag no tenía
            # MonitoredItem (tope de la CPU), el valor escrito no llegaba a
            # la pantalla NUNCA. Difundirlo aquí cierra el círculo por la
            # misma ruta que un cambio del PLC.
            await self._difundir_valor(tv)
        return tv

    def num_tags(self) -> int:
        return len(self._tags)

    def _en_linea(self) -> bool:
        """
        ¿Se puede confiar en los valores del snapshot?

        No basta con `is_connected()`: cuando el watchdog detecta la caída,
        el driver puede seguir diciendo "conectado" hasta el siguiente
        intento de reconexión.
        """
        return (self._driver.is_connected()
                and self.estado_conexion != "reconectando")

    async def _avisar_caida(self) -> None:
        """Avisa a las vistas, una sola vez, de que este PLC se cayó."""
        if not self._avisado_conectado:
            return
        self._avisado_conectado = False
        try:
            await self._manager.broadcast(
                {"timestamp": _ahora_iso(), "type": "status",
                 "plc": self.plc_id, "status": "reconectando"}
            )
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "No se pudo avisar de la caída: %s", exc)

    def _fijar_catalogo(self, tags: List[TagInfo]) -> None:
        """
        Adopta el resultado de un browse CORRECTO como catálogo del PLC.

        Reemplaza, no mezcla: una variable borrada del programa deja de
        aparecer. Por eso también se quita su último valor del snapshot; si
        no, seguiría saliendo en las vistas como si existiera.
        """
        self._tags = tags
        nombres = {t.full_name for t in tags}
        for clave in [k for k in self._snapshot if k not in nombres]:
            del self._snapshot[clave]
        if self._tags_store is not None:
            try:
                self._tags_store.guardar(self.plc_id, tags)
            except Exception as exc:  # noqa: BLE001
                self._log(logging.WARNING,
                          "No se pudo guardar el catálogo de tags: %s", exc)

    async def _avisar_catalogo(self, anteriores: List[TagInfo]) -> None:
        """Avisa a quien lo pidió de que hay catálogo recién descubierto."""
        if self._al_cambiar_catalogo is None:
            return
        try:
            r = self._al_cambiar_catalogo(self.plc_id, anteriores, list(self._tags))
            if asyncio.iscoroutine(r):
                await r
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # Que falle esto no puede dejar al PLC sin conectar.
            self._log(logging.WARNING,
                      "No se pudo atender el catálogo nuevo: %s", exc)

    def catalogo(self) -> List[TagInfo]:
        """Los tags conocidos de este PLC (último browse, o el guardado)."""
        return list(self._tags)

    def sin_catalogo(self) -> bool:
        """True mientras este PLC no ha publicado ninguna variable todavía."""
        return not self._tags

    def nombre_real(self, nombre: str) -> Optional[str]:
        """
        El nombre con el que este PLC publica el tag `nombre`.

        Si existe tal cual, es ese. Si no, se busca el ÚNICO tag del catálogo
        que solo se diferencia en lo que no se ve (espacios dobles o duros,
        mayúsculas, comillas); ver `app/core/claves.py`. None si no hay.

        El índice se rehace solo cuando cambia el catálogo (la lista se
        reemplaza entera en cada browse, nunca se modifica en el sitio).
        """
        tags = self._tags
        indice = self._indice_nombres
        if indice is None or indice[0] is not tags or indice[1] != len(tags):
            indice = (tags, len(tags),
                      IndiceNombres(t.full_name for t in tags))
            self._indice_nombres = indice
        return indice[2].resolver(nombre)

    def adoptar_catalogo(self, tags: List[TagInfo]) -> bool:
        """
        Toma como catálogo una lista que viene de FUERA (un proyecto
        importado), solo si este PLC todavía no tiene ninguno. En cuanto
        conecte, el browse real lo reemplaza (ver `_fijar_catalogo`).
        """
        if self._tags or not tags:
            return False
        self._tags = list(tags)
        self._catalogo_propio = False
        if self._tags_store is not None:
            try:
                self._tags_store.guardar(self.plc_id, self._tags)
            except Exception as exc:  # noqa: BLE001
                self._log(logging.WARNING,
                          "No se pudo guardar el catálogo importado: %s", exc)
        self._log(logging.INFO, "Catálogo adoptado de un proyecto importado: "
                  "%d variables (hasta que el PLC conecte).", len(self._tags))
        return True

    def is_plc_connected(self) -> bool:
        return self._driver.is_connected()

    def pedir_relectura(self) -> bool:
        """
        Pide volver a descubrir las variables de este PLC AHORA.

        POR QUÉ EXISTE. El catálogo solo se descubre al conectar. Si se carga
        en el PLC un programa con bloques o variables nuevas y la sesión
        sobrevive a la carga, aquí no aparecían hasta reiniciar el servicio o
        quitar y volver a dar de alta el PLC.

        CÓMO. No se inventa un segundo camino: se le pide al watchdog que
        suelte la conexión, y el supervisor hace lo de siempre al reconectar
        (browse, subscription, valores y aviso a las vistas). Es el mismo
        recorrido que tras una caída de red, que es el que está probado.

        Devuelve `False` si no hay nada que pedir: el handler está parado, o
        ya está conectando — y entonces el browse va a ocurrir de todos modos.
        """
        if not self._running or self.estado_conexion != "conectado":
            return False
        self._releer_pedido = True
        return True

    # ------------------------------------------------------------------ #
    # Supervisor: conexión + reconexión con backoff exponencial
    # ------------------------------------------------------------------ #
    async def _supervisor(self) -> None:
        """
        Bucle principal: intenta conectar; una vez conectado, vigila la sesión.
        Si la conexión cae, reintenta con backoff exponencial y recrea todo.
        """
        delay = self._settings.reconnect_initial_delay
        # Cuándo se cayó una conexión que ESTABA en línea. Desde ahí, y
        # durante `reconnect_rapido_s`, los intentos no se espacian: lo
        # normal es que el PLC vuelva enseguida (le han cargado un programa
        # y su servidor OPC UA se reinicia), y con la espera creciendo hasta
        # 30 s tocaba esperar hasta medio minuto DESPUÉS de que volviera.
        caida_en: Optional[float] = None
        while self._running:
            en_linea = False
            try:
                self.estado_conexion = "conectando"
                self._log(logging.INFO, "Intentando conectar con el PLC...")
                await self._conectar_y_suscribir()

                # Conexión OK: reiniciar el backoff y pasar a vigilancia.
                delay = self._settings.reconnect_initial_delay
                caida_en = None
                en_linea = True
                self.estado_conexion = "conectado"
                self.ultimo_error = ""
                self._log(logging.INFO, "PLC conectado y suscripciones activas.")

                # Watchdog: comprobar periódicamente que la sesión sigue viva.
                await self._vigilar_conexion()
                caida_en = time.monotonic()

            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if en_linea:
                    caida_en = time.monotonic()
                self.estado_conexion = "reconectando"
                self.fase = ""
                self.ultimo_error = f"{type(exc).__name__}: {exc}"[:400]
                self._log(logging.ERROR, "Fallo de conexión con el PLC: %s", exc)
                # Si la caída llegó por aquí (una excepción) y no por el
                # watchdog, las vistas no se enteraban y seguían enseñando
                # los últimos valores como si fueran actuales.
                await self._avisar_caida()

            if not self._running:
                break

            # Recién caído: intentos seguidos. Después, backoff exponencial
            # acotado por reconnect_max_delay.
            rapido = (caida_en is not None
                      and time.monotonic() - caida_en < float(
                          getattr(self._settings, "reconnect_rapido_s", 0.0)
                          or 0.0))
            espera = (min(delay, self._settings.reconnect_initial_delay)
                      if rapido else delay)
            self._log(logging.INFO, "Reintentando en %.1f s...", espera)
            try:
                await asyncio.sleep(espera)
            except asyncio.CancelledError:
                raise
            if not rapido:
                delay = min(
                    delay * self._settings.reconnect_backoff_factor,
                    self._settings.reconnect_max_delay,
                )

    async def _conectar_y_suscribir(self) -> None:
        """Secuencia completa: conectar -> browse -> subscribe -> snapshot inicial."""
        # Lo que se hubiera pedido releer se relee con este mismo browse.
        self._releer_pedido = False
        self._caida_vista = False
        # ¿Se puede volver a estar en línea con el catálogo de antes y
        # descubrir las variables después? Ver más abajo.
        reusar = self._puede_reusar_catalogo()
        self._browse_obligado = False
        # Asegurar estado limpio antes de (re)conectar.
        await self._parar_sondeo()
        await self._parar_remate()
        await self._parar_redescubrimiento()
        self._catalogo_pendiente = None
        try:
            await self._driver.disconnect()
        except Exception:  # noqa: BLE001
            pass

        self.fase = "conectando"
        t0 = time.monotonic()
        self._arranque = {}
        await self._driver.connect()
        t_conectado = time.monotonic()
        # Lo que quedara de la conexión anterior ya no es «el valor actual»:
        # desde aquí el snapshot solo tiene lo que se lea en ESTA conexión.
        self._snapshot = {}
        self._ultimo_sub_tag = {}
        self._ultima_escritura = {}
        self._sospechosos = {}
        self._culpables = set()
        self._no_cuentan = set()
        self._perdidos_acumulados = set()

        # ── RECONEXIÓN: PRIMERO LOS VALORES, LUEGO EL DESCUBRIMIENTO ────
        #
        # Descubrir las variables es, con diferencia, lo más largo de
        # conectar: con un programa de 8.000 son cientos de peticiones, y
        # mientras tanto las pantallas no enseñan ni un valor. Al CARGAR UN
        # PROGRAMA en el PLC su servidor OPC UA se para y vuelve; casi todas
        # las variables siguen siendo las mismas, con el mismo NodeId. Así
        # que al reconectar se entra con el catálogo que ya se tenía
        # —subscription, lectura y «en línea» en un par de segundos— y el
        # descubrimiento se hace DESPUÉS, en segundo plano. Si el programa
        # cambió, el catálogo nuevo se aplica sin soltar la conexión
        # (`_aplicar_catalogo`); mientras tanto, una variable que ya no
        # exista simplemente no trae valor.
        #
        # Solo con un catálogo descubierto por este proceso en este PLC, y
        # nunca cuando una persona pidió «Buscar variables nuevas».
        if reusar:
            # Si este intento no llega a puerto, el siguiente descubre
            # primero, como siempre.
            self._browse_obligado = True
            self._reconexion = {"con_catalogo_anterior": True}
            self._log(logging.INFO,
                      "Reconexión con el catálogo anterior (%d variables); "
                      "las variables se descubren de nuevo en segundo plano.",
                      len(self._tags))
            t_descubierto = time.monotonic()
        else:
            # Auto-descubrimiento de tags.
            self._reconexion = {}
            self.fase = "descubriendo"
            anteriores = list(self._tags)
            self._fijar_catalogo(await self._driver.browse_tags())
            self._catalogo_propio = bool(self._tags)
            self._log(logging.INFO, "Browse completo: %d tags.", len(self._tags))
            t_descubierto = time.monotonic()
            # Antes de difundir nada: así el catálogo que reciben las vistas
            # y la lista de escritura que piden a continuación ya cuentan lo
            # mismo.
            await self._avisar_catalogo(anteriores)

        # ── LAS VARIABLES, A LA VISTA EN CUANTO SE CONOCEN ─────────────
        #
        # Antes las vistas no veían ni una hasta terminar TODO (browse,
        # subscription y la lectura de cada valor): con un programa grande,
        # minutos de «conectado» y la lista vacía. Ahora el catálogo se
        # difunde nada más terminar el browse, y con valores: el
        # descubrimiento en bloque ya los leyó de paso.
        tomar = getattr(self._driver, "tomar_valores_iniciales", None)
        if tomar is not None and not reusar:
            try:
                conocidos = {t.full_name for t in self._tags}
                for nombre, tv in (tomar() or {}).items():
                    if nombre in conocidos:
                        self._snapshot[nombre] = tv
            except Exception as exc:  # noqa: BLE001
                self._log(logging.DEBUG, "Sin valores del descubrimiento: %s", exc)
        difundido = False
        if self._tags and not reusar:
            difundido = await self._difundir_snapshot()

        # Crear la subscription en tiempo real (y repartir lo que no quepa).
        #
        # SIN la lectura registrada: registrar los nodos es un atajo para
        # leer más barato, no un requisito para estar en línea, y con un
        # programa de 8.000 variables son diecisiete peticiones en las que
        # la CPU resuelve cada nombre. Se hace DESPUÉS de avisar «en línea»
        # (ver `_rematar_arranque`): en planta la tarjeta del PLC se quedaba
        # en «preparando…» mientras tanto, con todas las variables ya a la
        # vista.
        self.fase = "suscribiendo"
        t_antes_sub = time.monotonic()
        await self._suscribir(registrar=False)
        t_suscrito = time.monotonic()

        # Valor actual de los tags que todavía no lo tienen (los que no
        # trajo el descubrimiento ni ha entregado ya la subscription). Solo
        # la lectura EN BLOQUE: los pocos que el bloque no traiga se
        # reintentan sueltos después, sin retrasar el «en línea».
        self.fase = "leyendo"
        cargados = await self._cargar_snapshot_inicial(sueltos=False)
        if reusar and self._tags and not self._snapshot:
            # Ni una variable del catálogo anterior se deja leer: ese
            # catálogo ya no vale para este PLC. Se reintenta por el camino
            # de siempre (`_browse_obligado` ya está puesto).
            raise RuntimeError(
                "Con el catálogo anterior no se pudo leer ninguna variable; "
                "se descubren de nuevo antes de conectar.")

        # ── DIFUNDIR LOS TAGS A LAS VISTAS QUE YA ESTÁN ABIERTAS ──────
        #
        # EL FALLO QUE HABÍA AQUÍ. El snapshot completo se difundía al DAR DE
        # ALTA el PLC (`add_plc`), cuando todavía no se había conectado y no
        # tenía ni un tag. Al terminar de conectar —aquí— solo se mandaba el
        # `status: conectado`, que la vista ignora a propósito porque no
        # trae variables. Así que las vistas abiertas solo se enteraban de un
        # tag cuando ese tag CAMBIABA de valor (mensaje de data-change).
        #
        # Con un PLC virtual que mueve todos sus valores cada segundo no se
        # notaba. Con un Siemens de verdad, donde la mayoría de tags son
        # consignas y reservas que no cambian en toda la jornada, el síntoma
        # era exacto: "aparece como conectado pero no salen los tags; al
        # cerrar y abrir el programa, sí" — porque abrir el programa abre un
        # WebSocket nuevo, y ESE sí recibe el snapshot con todo.
        #
        # Se difunde el snapshot GLOBAL y no solo el de este PLC porque la
        # vista reemplaza su lista entera con `msg.tags` en cada snapshot:
        # uno parcial borraría de pantalla los tags de los demás PLCs y las
        # variables internas.
        #
        # Vale también para las RECONEXIONES: esta función corre otra vez
        # cuando el watchdog detecta la caída, así que tras reiniciar el
        # PLC los tags vuelven a las vistas sin tocar nada.
        #
        # Si el snapshot de arriba (el de nada más terminar el browse) ya
        # llevaba todos los valores, este sobra: un programa de 5.500
        # variables es un megabyte de mensaje por cada vista abierta.
        if cargados or not difundido:
            await self._difundir_snapshot()

        # Notificar a los clientes WS que este PLC está conectado.
        #
        # LA FASE VA ANTES QUE EL AVISO. La vista de Conexión PLC vuelve a
        # pedir `/health` en cuanto recibe este `status`; si la fase se
        # cambiaba después de difundirlo, esa petición aún veía «leyendo» y
        # la tarjeta seguía en «preparando…» hasta su siguiente sondeo.
        self._avisado_conectado = True
        self.fase = "en_linea"
        t_listo = time.monotonic()
        self._arranque = {
            "conectar_s": round(t_conectado - t0, 3),
            "descubrir_s": round(t_descubierto - t_conectado, 3),
            # Avisar del catálogo y mandar el primer snapshot a las vistas.
            "difundir_s": round(t_antes_sub - t_descubierto, 3),
            "suscribir_s": round(t_suscrito - t_antes_sub, 3),
            "leer_s": round(t_listo - t_suscrito, 3),
            "total_s": round(t_listo - t0, 3),
            # De tener las variables a la vista a decir «en línea»: lo que
            # la tarjeta del PLC pasa en «preparando…».
            "preparando_s": round(t_listo - t_descubierto, 3),
        }
        self._log(logging.INFO,
                  "En línea en %.1f s (conectar %.1f, descubrir %.1f, "
                  "difundir %.1f, suscribir %.1f, leer %.1f).",
                  self._arranque["total_s"], self._arranque["conectar_s"],
                  self._arranque["descubrir_s"], self._arranque["difundir_s"],
                  self._arranque["suscribir_s"], self._arranque["leer_s"])
        await self._manager.broadcast(
            {"timestamp": _ahora_iso(), "type": "status",
             "plc": self.plc_id, "status": "conectado"}
        )
        self._arrancar_sondeo()
        self._arrancar_remate()
        if reusar:
            self._browse_obligado = False
            self._arrancar_redescubrimiento()

    # ------------------------------------------------------------------ #
    # Reconexión con el catálogo anterior
    # ------------------------------------------------------------------ #
    def _al_perder_conexion(self) -> None:
        """El driver avisa de que la conexión se ha caído (o duda de ella)."""
        self._caida_vista = True

    def _puede_reusar_catalogo(self) -> bool:
        """¿Vale el catálogo que hay para volver a estar en línea ya?"""
        return bool(
            self._tags
            and self._catalogo_propio
            and not self._browse_obligado
            and getattr(self._settings, "reconectar_con_catalogo", True)
            # Solo los drivers que lo declaran: en otros protocolos el
            # descubrimiento prepara cosas que la lectura necesita.
            and getattr(self._driver, "reconecta_sin_descubrir", False))

    def _arrancar_redescubrimiento(self) -> None:
        anterior = self._tarea_redescubrir
        if anterior is not None and not anterior.done():
            anterior.cancel()
        self._tarea_redescubrir = asyncio.create_task(self._redescubrir())

    async def _parar_redescubrimiento(self) -> None:
        tarea, self._tarea_redescubrir = self._tarea_redescubrir, None
        if tarea is None:
            return
        tarea.cancel()
        try:
            await tarea
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "El redescubrimiento acabó con: %s", exc)

    async def _redescubrir(self) -> None:
        """
        Descubre las variables con el PLC YA en línea (tras reconectar con
        el catálogo anterior) y, si no son las mismas, deja el catálogo
        nuevo para que el watchdog lo aplique (`_aplicar_catalogo`).

        Si el descubrimiento falla, se queda el catálogo que hay: es el que
        está funcionando. Si lo que falló fue la conexión, el watchdog lo
        verá por su lado.
        """
        inicio = time.monotonic()
        try:
            tags = await self._driver.browse_tags()
            # Los valores que leyó de paso no hacen falta: ya hay más nuevos.
            tomar = getattr(self._driver, "tomar_valores_iniciales", None)
            if tomar is not None:
                tomar()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._log(logging.WARNING,
                      "No se pudieron descubrir de nuevo las variables tras "
                      "reconectar (%s); sigue el catálogo anterior.", exc)
            self._reconexion["redescubrir_error"] = str(exc)[:200]
            return
        self._reconexion["redescubrir_s"] = round(time.monotonic() - inicio, 3)
        if not tags:
            self._log(logging.WARNING,
                      "El descubrimiento tras reconectar no trajo ninguna "
                      "variable; sigue el catálogo anterior.")
            self._reconexion["catalogo_cambio"] = False
            return
        if _mismo_catalogo(tags, self._tags):
            self._reconexion["catalogo_cambio"] = False
            self._log(logging.INFO,
                      "Variables descubiertas de nuevo en %.1f s: las mismas "
                      "%d de antes.", time.monotonic() - inicio, len(tags))
            return
        self._reconexion["catalogo_cambio"] = True
        self._catalogo_pendiente = tags

    async def _aplicar_catalogo(self, nuevos: List[TagInfo]) -> None:
        """
        Cambia el catálogo CON EL PLC EN LÍNEA: el programa cargado no es el
        de antes. Se rehace la subscription con las variables de ahora, se
        leen las que no tenían valor y se manda todo a las vistas. La
        conexión no se suelta: lo que no cambió sigue en pantalla.
        """
        # La preparación de la lectura registrada que pudiera seguir en
        # marcha es del catálogo anterior: `_suscribir` la rehace entera.
        await self._parar_remate()
        anteriores = list(self._tags)
        antes = {t.full_name: (t.node_id, t.data_type) for t in anteriores}
        # Una variable que ahora es de otro tipo (o está en otro nodo) se
        # lee otra vez: el valor guardado se interpretó con lo de antes.
        for t in nuevos:
            previo = antes.get(t.full_name)
            if previo is not None and previo != (t.node_id, t.data_type):
                self._snapshot.pop(t.full_name, None)
        self._fijar_catalogo(nuevos)
        self._catalogo_propio = True
        self._log(logging.INFO,
                  "El programa del PLC cambió: %d variables (antes %d). Se "
                  "actualiza el catálogo sin soltar la conexión.",
                  len(nuevos), len(anteriores))
        await self._avisar_catalogo(anteriores)
        # Si rehacer la subscription falla, la excepción sube al supervisor,
        # que reconecta entero (y entonces descubre primero).
        self._browse_obligado = True
        await self._suscribir()
        await self._cargar_snapshot_inicial(sueltos=False)
        self._browse_obligado = False
        await self._difundir_snapshot()

    def _arrancar_remate(self) -> None:
        """Lanza, sin esperar, lo que quedó pendiente del arranque."""
        anterior = self._tarea_remate
        if anterior is not None and not anterior.done():
            anterior.cancel()
        self._tarea_remate = asyncio.create_task(self._rematar_arranque())

    async def _parar_remate(self) -> None:
        tarea, self._tarea_remate = self._tarea_remate, None
        if tarea is None:
            return
        tarea.cancel()
        try:
            await tarea
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "El remate del arranque acabó con: %s", exc)

    async def _rematar_arranque(self) -> None:
        """
        Lo que NO hace falta para estar en línea, ya con el PLC en línea:

          1. la LECTURA REGISTRADA de lo que se lee por turnos (un atajo: sin
             ella se lee igual, por el NodeId de siempre);
          2. los valores que la lectura inicial en bloque no trajo, de uno
             en uno (en algunos protocolos un tag malo tumba el bloque y los
             demás, sueltos, sí se leen).

        Antes las dos cosas iban DENTRO del arranque, y la tarjeta del PLC
        decía «preparando…» hasta que acababan.
        """
        try:
            inicio = time.monotonic()
            registrar = getattr(self._driver, "registrar_lectura", None)
            if registrar is not None and self._hay_turnos():
                # Primero lo que más se lee, por si el servidor tiene un
                # tope. A trozos, y cediendo el paso a las órdenes del
                # operador: una escritura no espera a que acabe el registro.
                nodos = ([t.node_id for t in self._fijos]
                         + [t.node_id for t in self._rapidos]
                         + [t.node_id for t in self._lentos]
                         + [t.node_id for t in self._monitorizados])
                for i in range(0, len(nodos), LOTE_REMATE):
                    if not self._running or not self._en_linea():
                        return
                    await self._ceder_a_ordenes()
                    try:
                        await registrar(nodos[i:i + LOTE_REMATE])
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        self._log(logging.DEBUG,
                                  "Sin lectura registrada: %s", exc)
                        break
                    # Un respiro entre trozos: la lectura por turnos y las
                    # notificaciones van por la misma sesión.
                    await asyncio.sleep(0)
            self._arranque["registrar_s"] = round(time.monotonic() - inicio, 3)
            faltan = [t for t in self._tags
                      if t.full_name not in self._snapshot]
            # Solo si son pocos: si son cientos es que la lectura no va, y
            # ya llegarán por su camino (subscription o lectura por turnos).
            if not faltan or len(faltan) > LOTE_SONDEO:
                return
            for info in faltan:
                if not self._running or not self._en_linea():
                    return
                if info.full_name in self._snapshot:
                    continue        # llegó entre tanto por otro camino
                await self._ceder_a_ordenes()
                try:
                    tv = await self._driver.read_tag(info.node_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._log(logging.DEBUG, "No se pudo leer el valor "
                              "inicial de %s: %s", info.full_name, exc)
                    continue
                if tv is not None and info.full_name not in self._snapshot:
                    await self._difundir_valor(tv)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "Remate del arranque: %s", exc)

    async def _difundir_snapshot(self) -> bool:
        """Manda a las vistas abiertas el snapshot de TODOS los PLCs."""
        if self._snapshot_global is None:
            return False
        try:
            await self._manager.broadcast(self._snapshot_global())
            return True
        except Exception as exc:  # noqa: BLE001
            self._log(logging.WARNING,
                      "No se pudo difundir el snapshot al conectar: %s", exc)
            return False

    async def _cargar_snapshot_inicial(self, sueltos: bool = True) -> int:
        """
        Valor actual de los tags que aún no lo tienen, para un snapshot
        inmediato sin esperar al primer cambio. EN BLOQUE: una petición por
        cada 250 tags, no una por tag (5.500 lecturas sueltas eran otros
        cuarenta segundos de arranque). Un tag que falle no rompe el
        proceso. Devuelve cuántos valores cargó.

        Con `sueltos=False`, si hubo lectura en bloque no se reintenta de
        uno en uno lo que el bloque no trajo: eso lo hace el remate del
        arranque, con el PLC ya en línea. Un driver sin lectura en bloque
        (o al que le falle entera) sigue leyendo tag a tag aquí: es su
        única forma de tener valores al conectar.
        """
        faltan = [t for t in self._tags if t.full_name not in self._snapshot]
        if not faltan:
            return 0
        cargados = 0
        leidos = None
        leer = getattr(self._driver, "read_tags", None)
        if leer is not None:
            try:
                leidos = await leer([t.node_id for t in faltan])
            except Exception as exc:  # noqa: BLE001
                self._log(logging.DEBUG, "Lectura inicial en bloque fallida "
                          "(%s); se lee tag a tag.", exc)
                leidos = None
        if leidos is not None and len(leidos) == len(faltan):
            for info, tv in zip(faltan, leidos):
                # Si entre tanto llegó por la subscription, ese es más nuevo.
                if tv is not None and info.full_name not in self._snapshot:
                    self._snapshot[info.full_name] = tv
                    cargados += 1
            faltan = [t for t in faltan if t.full_name not in self._snapshot]
            # Los que el bloque no trajo se intentan sueltos, como se hacía
            # con todos: en algunos protocolos un tag malo tumba el bloque
            # entero y los demás, de uno en uno, sí se leen. Solo si son
            # pocos; si son cientos es que la lectura no va, y esperar a
            # cada uno retrasaría el arranque (ya llegarán por su camino).
            if len(faltan) > LOTE_SONDEO or not sueltos:
                return cargados
        for info in faltan:
            try:
                tv = await self._driver.read_tag(info.node_id)
                self._snapshot[info.full_name] = tv
                cargados += 1
            except Exception as exc:  # noqa: BLE001
                self._log(logging.DEBUG, "No se pudo leer snapshot de %s: %s",
                          info.full_name, exc)
        return cargados

    # ------------------------------------------------------------------ #
    # Subscription + reparto (programas grandes)
    # ------------------------------------------------------------------ #
    def _consultar_prioridad(self) -> frozenset:
        """Los `full_name` de este PLC que el proyecto usa, según el PlcManager."""
        self._ultima_revision = time.monotonic()
        if self._prioridad is None:
            return frozenset()
        try:
            usados = self._prioridad(self.plc_id) or ()
            if not isinstance(usados, (set, frozenset)):
                usados = set(usados)
            if not usados:
                return frozenset()
            # Solo cuenta lo que ESTE PLC tiene. Una referencia puede venir
            # por el nombre del tag o, en algún sitio antiguo, por su node id.
            return frozenset(t.full_name for t in self._tags
                             if t.full_name in usados or t.node_id in usados)
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "No se pudo saber qué variables se "
                      "usan: %s", exc)
            return self._en_uso

    def _consultar_permanentes(self) -> frozenset:
        """
        De las variables en uso, las que el servidor necesita a todas horas
        (alarmas, histórico, grabaciones). Sin quien lo diga, ninguna.
        """
        if self._permanentes_fn is None:
            return frozenset()
        try:
            nombres = self._permanentes_fn(self.plc_id) or ()
            if not isinstance(nombres, (set, frozenset)):
                nombres = set(nombres)
            if not nombres:
                return frozenset()
            return frozenset(t.full_name for t in self._tags
                             if t.full_name in nombres or t.node_id in nombres)
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "No se pudo saber qué variables son "
                      "permanentes: %s", exc)
            return self._permanentes

    def _hay_turnos(self) -> bool:
        """¿Hay variables fuera de la subscription (que leer por turnos)?"""
        return bool(self._fijos or self._rapidos or self._lentos)

    # ------------------------------------------------------------------ #
    # Las órdenes del operador, antes que las lecturas que pueden esperar
    # ------------------------------------------------------------------ #
    @contextlib.contextmanager
    def _orden(self):
        """
        Envuelve una orden del operador (leer-para-escribir, escribir).
        Mientras dura, la lectura por turnos y la de contraste no lanzan
        tandas nuevas: ver `_ceder_a_ordenes`.

        POR QUÉ. Una CPU atiende las peticiones OPC UA de una sesión de una
        en una. Con miles de variables leyéndose por turnos, una orden de
        escribir (tres peticiones: leer lo que había, escribir, releer) se
        ponía a la cola detrás de una tanda de lectura… tres veces. Con una
        CPU lenta eso era medio segundo largo entre pulsar el botón y que la
        máquina se enterase.
        """
        self._ordenes += 1
        try:
            yield
        finally:
            self._ordenes -= 1

    async def _ceder_a_ordenes(self) -> None:
        """Espera (poco) a que acaben las órdenes en marcha, si las hay."""
        if self._ordenes <= 0:
            return
        limite = time.monotonic() + ESPERA_MAX_ORDEN_S
        while (self._ordenes > 0 and self._running
               and time.monotonic() < limite):
            await asyncio.sleep(0.005)

    def _lote(self) -> int:
        """
        Cuántas variables pedir de una vez en la lectura por turnos: las que
        el PLC lee en `DURACION_TANDA_S`, entre `LOTE_MINIMO` y
        `LOTE_SONDEO`. Hasta que no se ha medido, el lote entero.
        """
        por_variable = self._seg_por_variable
        if por_variable <= 0:
            return LOTE_SONDEO
        return max(LOTE_MINIMO,
                   min(LOTE_SONDEO, int(DURACION_TANDA_S / por_variable)))

    async def _suscribir(self, registrar: bool = True) -> None:
        """
        Crea la subscription y reparte las variables.

        `registrar=False` deja la lectura registrada para después (solo al
        conectar: ver `_rematar_arranque`).

        EL ORDEN IMPORTA. La CPU admite un número fijo de MonitoredItems
        (1.000 en una 1511/1513) y se los queda quien llega primero. Antes
        llegaban en el orden del browse: los primeros DBs del programa iban
        en tiempo real y el resto —aunque fueran justo los de la pantalla
        que mira el operario— esperaban a una lectura cada 5 s. Ahora van:

          1. las PERMANENTES: alarmas, histórico y grabaciones. Las necesita
             el servidor a todas horas, y un item es lo único que garantiza
             que no llegan tarde aunque nadie esté mirando;
          2. el resto de las que el proyecto USA (las de sus pantallas);
          3. las demás.
        """
        self._en_uso = self._consultar_prioridad()
        self._permanentes = self._consultar_permanentes()
        if self._en_uso or self._permanentes:
            perm, uso = self._permanentes, self._en_uso
            orden = ([t for t in self._tags if t.full_name in perm]
                     + [t for t in self._tags
                        if t.full_name in uso and t.full_name not in perm]
                     + [t for t in self._tags
                        if t.full_name not in uso and t.full_name not in perm])
        else:
            orden = self._tags
        await self._driver.subscribe(orden, self.on_data_change)
        ahora = time.monotonic()
        self._ultima_subscription = ahora
        self._ultimo_dato_sub = ahora
        self._ultima_vuelta = ahora
        self._cambios_sin_sub = 0
        self._sospechosos = {}
        self._repartir()
        if registrar:
            await self._registrar_lecturas()
        # Al conectar, la lectura por turnos arranca al final (cuando ya
        # está todo listo). Aquí solo hace falta si la subscription se ha
        # rehecho con el PLC ya en marcha y ahora sí hay algo que leer.
        if self.fase == "en_linea":
            self._arrancar_sondeo()

    def _repartir(self) -> None:
        """Decide cómo se pone al día cada variable (ver `__init__`)."""
        # Cambia el reparto: «a la vista» hay que rehacerlo.
        self._reparto += 1
        fuera = getattr(self._driver, "sin_monitorizar", None) or {}
        if not fuera:
            # Todo cabe en la subscription (o el driver sondea por su
            # cuenta): no hay turnos, y el contraste lo mira todo.
            self._monitorizados = list(self._tags)
            self._fijos, self._rapidos, self._lentos = [], [], []
            return
        perm, uso = self._permanentes, self._en_uso
        self._monitorizados = [t for t in self._tags if t.full_name not in fuera]
        self._fijos = [t for t in self._tags
                       if t.full_name in fuera and t.full_name in perm]
        self._rapidos = [t for t in self._tags
                         if t.full_name in fuera and t.full_name in uso
                         and t.full_name not in perm]
        self._lentos = [t for t in self._tags
                        if t.full_name in fuera and t.full_name not in uso
                        and t.full_name not in perm]
        ahora = time.monotonic()
        self._pos_rapidos = 0
        self._pos_lentos = 0
        self._inicio_vuelta_rapidas = ahora
        self._inicio_vuelta_lentas = ahora
        self._log(logging.INFO,
                  "Reparto de %d variables: %d en la subscription (tiempo "
                  "real), %d en uso leídas cada %d ms, %d sin uso leídas por "
                  "tandas (vuelta cada %d ms). El proyecto usa %d%s.",
                  len(self._tags), len(self._monitorizados),
                  len(self._fijos) + len(self._rapidos),
                  self._settings.poll_interval_ms, len(self._lentos),
                  self._settings.poll_lento_interval_ms, len(self._en_uso),
                  (f" ({len(self._fijos)} de alarmas/histórico sin "
                   f"MonitoredItem: se leen siempre en cada ciclo)"
                   if self._fijos else ""))

    async def _registrar_lecturas(self) -> None:
        """
        Pide al driver la LECTURA REGISTRADA de lo que se va a leer sin
        parar (ver `OpcUaDriver.registrar_lectura`). Primero lo que más se
        lee, por si el servidor tiene un tope. Un driver que no la tenga
        (todos menos OPC UA) no hace nada.
        """
        registrar = getattr(self._driver, "registrar_lectura", None)
        if registrar is None or not self._hay_turnos():
            return
        try:
            await registrar([t.node_id for t in self._fijos]
                            + [t.node_id for t in self._rapidos]
                            + [t.node_id for t in self._lentos]
                            + [t.node_id for t in self._monitorizados])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "Sin lectura registrada: %s", exc)

    async def _revisar_prioridad(self) -> None:
        """
        ¿Ha cambiado lo que el proyecto usa? (alguien enlazó un widget nuevo,
        dio de alta una alarma…). Una variable que empieza a usarse pasa YA
        a leerse en cada ciclo; rehacer la subscription para darle un
        MonitoredItem se deja para más tarde y con cuentagotas.
        """
        if not self._hay_turnos():
            return
        ahora = time.monotonic()
        if ahora - self._ultima_revision < REVISION_PRIORIDAD_S:
            return
        en_uso = self._consultar_prioridad()
        permanentes = self._consultar_permanentes()
        if en_uso != self._en_uso or permanentes != self._permanentes:
            self._en_uso = en_uso
            self._permanentes = permanentes
            pos_r, pos_l = self._pos_rapidos, self._pos_lentos
            self._repartir()
            self._pos_rapidos = pos_r if pos_r < len(self._rapidos) else 0
            self._pos_lentos = pos_l if pos_l < len(self._lentos) else 0

        # ¿Compensa rehacer la subscription? Solo si hay variables en uso
        # sin item Y items ocupados por variables que nadie usa.
        sin_item = len(self._fijos) + len(self._rapidos)
        if not sin_item:
            return
        libres = sum(1 for t in self._monitorizados
                     if t.full_name not in self._en_uso
                     and t.full_name not in self._permanentes)
        ganan = min(sin_item, libres)
        if ganan <= 0:
            return
        espera = (REPARTO_ESPERA_MUCHAS_S if ganan >= REPARTO_MUCHAS
                  else REPARTO_ESPERA_S)
        if ahora - self._ultima_subscription < espera:
            return
        self._log(logging.INFO, "El proyecto usa %d variables que no tenían "
                  "MonitoredItem: se rehace la subscription para dárselo.", ganan)
        await self._suscribir()

    def _arrancar_sondeo(self) -> None:
        """Lanza la lectura por turnos si hay variables fuera de la subscription."""
        if self._tarea_sondeo is not None and not self._tarea_sondeo.done():
            return
        if not self._hay_turnos():
            return                  # todo cabe en la subscription
        if getattr(self._driver, "read_tags", None) is None:
            return
        self._tarea_sondeo = asyncio.create_task(self._sondear())

    async def _parar_sondeo(self) -> None:
        tarea, self._tarea_sondeo = self._tarea_sondeo, None
        if tarea is None:
            return
        tarea.cancel()
        try:
            await tarea
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "La lectura por turnos acabó con: %s", exc)

    # ------------------------------------------------------------------ #
    # Lo que está EN PANTALLA
    # ------------------------------------------------------------------ #
    def revisar_uso_pronto(self) -> None:
        """
        Ha cambiado lo que el proyecto usa (lo llama el PlcManager cuando se
        da de alta, se cambia o se reanuda un grupo del histórico).

        Sin esto, el reparto solo se revisaba cada `REVISION_PRIORIDAD_S`
        (30 s): en una CPU con más variables que MonitoredItems, los tags de
        un grupo recién creado seguían ese rato en la tanda lenta (una vuelta
        cada 5 s) y un cambio más corto que eso no llegaba al histórico.
        Aquí solo se deja apuntado; la revisión la hace el watchdog, que es
        quien la hace siempre (así no se cruza con una reconexión).
        """
        self._ultima_revision = 0.0
        self._revisar_pedido = True

    def avisar_vista(self) -> None:
        """
        Una vista ha cambiado de pantalla (lo llama el PlcManager). Despierta
        a la lectura por turnos para que lea YA lo que acaba de quedar a la
        vista, en vez de esperar al ciclo siguiente.
        """
        evento = self._vista_evento
        if evento is not None:
            evento.set()

    def _actualizar_vista(self) -> None:
        """
        Pone al día `_vista`: las variables SIN MonitoredItem que alguna
        vista tiene en pantalla ahora mismo.

        Barato a propósito —se llama en cada ciclo—: solo rehace la lista
        cuando cambia lo que dicen las vistas (el gestor devuelve el mismo
        objeto mientras nadie navega) o cuando cambia el reparto.
        """
        if self._a_la_vista_fn is None:
            return
        try:
            nombres = self._a_la_vista_fn(self.plc_id)
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "No se pudo saber qué hay en pantalla: "
                      "%s", exc)
            return
        if nombres is self._vista_origen and self._vista_reparto == self._reparto:
            return
        self._vista_origen = nombres
        self._vista_reparto = self._reparto
        if not nombres:
            self._vista, self._vista_nombres = [], frozenset()
            return
        # Las fijas ya se leen en cada ciclo: no hace falta repetirlas aquí.
        self._vista = [t for t in self._rapidos if t.full_name in nombres]
        self._vista += [t for t in self._lentos if t.full_name in nombres]
        self._vista_nombres = frozenset(t.full_name for t in self._vista)

    def _cuantas_a_la_vista(self) -> int:
        """
        Cuántas variables de este PLC tiene en pantalla alguna vista, tengan
        MonitoredItem o no. Solo para `health()`: se cuenta al preguntar y
        no en la lectura por turnos, que con un programa pequeño —todo cabe
        en la subscription— ni siquiera está en marcha.
        """
        if self._a_la_vista_fn is None:
            return 0
        try:
            nombres = self._a_la_vista_fn(self.plc_id)
        except Exception:  # noqa: BLE001
            return 0
        if not nombres:
            return 0
        return sum(1 for t in self._tags if t.full_name in nombres)

    async def _leer_recien_llegadas(self) -> None:
        """Lee ahora las variables que acaban de aparecer en pantalla."""
        antes = self._vista_nombres
        self._actualizar_vista()
        nuevas = [t for t in self._vista if t.full_name not in antes]
        lote = self._lote()
        for i in range(0, len(nuevas), lote):
            await self._leer_y_difundir(nuevas[i:i + lote])

    async def _atender_recien_abierto(self) -> bool:
        """
        Si una vista ha cambiado de pantalla desde la última vez que se
        miró, lee YA lo que acaba de quedar a la vista y devuelve True.

        Se llama ENTRE TANDAS del ciclo de lectura. Sin esto, una pantalla
        que se abría con el ciclo a medias esperaba a que terminasen las
        rápidas y las lentas —hasta medio segundo largo en una CPU lenta
        con miles de variables— porque solo se atendía en el descanso
        (`_descansar`). Ahora espera, como mucho, a la tanda que ya está
        pedida al PLC.
        """
        evento = self._vista_evento
        if evento is None or not evento.is_set():
            return False
        evento.clear()
        try:
            await self._leer_recien_llegadas()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._log(logging.DEBUG, "Lectura de lo recién abierto: %s", exc)
        return True

    async def _descansar(self, pausa: float) -> None:
        """
        Espera `pausa` segundos entre un ciclo y el siguiente. Si entre
        tanto una vista cambia de pantalla, se leen YA las variables que
        acaban de aparecer en ella —el operador abre una pantalla y sus
        valores son de ese instante, no de hace unos segundos— y se sigue
        descansando lo que faltaba.
        """
        evento = self._vista_evento
        if evento is None or self._a_la_vista_fn is None:
            await asyncio.sleep(pausa)
            return
        fin = time.monotonic() + pausa
        while self._running:
            falta = fin - time.monotonic()
            if falta <= 0:
                return
            try:
                await asyncio.wait_for(evento.wait(), timeout=falta)
            except asyncio.TimeoutError:
                return
            evento.clear()
            try:
                if self._hay_turnos() and self._en_linea():
                    await self._leer_recien_llegadas()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._log(logging.DEBUG, "Lectura de lo recién abierto: %s", exc)

    async def _sondear(self) -> None:
        """
        LECTURA POR TURNOS de las variables que no caben en la subscription.

        POR QUÉ EXISTE. Una CPU 1511/1513 admite 1.000 MonitoredItems; un
        programa de 5.500 variables deja 4.500 fuera. Antes las cubría la
        lectura de contraste: cada 5 s, TODAS de golpe (22 peticiones
        seguidas). Un cambio tardaba hasta 5 s —más lo que tardase la CPU en
        contestar a la ráfaga— y daba igual que la variable estuviera en la
        pantalla del operario o no la usara nadie.

        QUÉ HACE. Un ciclo cada `poll_interval_ms` (1 s), en este orden:
          1. LO QUE NO PUEDE ESPERAR, entero: las variables que alguna vista
             tiene EN PANTALLA ahora mismo, y las de alarmas/histórico que
             se quedaron sin MonitoredItem;
          2. las «rápidas» —las usa el proyecto, pero nadie las mira ahora—:
             todas, si da tiempo; si son tantas que no, las que quepan en su
             parte del ciclo, y se sigue por donde se quedó;
          3. una TANDA de las «lentas» (las que nadie usa), del tamaño justo
             para dar la vuelta completa cada `poll_lento_interval_ms` (5 s),
             sin gastar en ellas más de una parte del ciclo.
        Solo se difunde lo que cambió.

        LO QUE ESTÁ EN PANTALLA VA PRIMERO, SIEMPRE. Es lo que el operador
        tiene delante: se lee en cada ciclo por grande que sea el proyecto, y
        nada más aparecer —al abrir una pantalla no se espera al ciclo
        siguiente ni a que acabe el que está en marcha: se atiende en el
        descanso (`_descansar`) y entre tanda y tanda
        (`_atender_recien_abierto`)—. Lo demás NO se deja de leer: las
        alarmas y el histórico necesitan sus variables aunque nadie las mire,
        y una pantalla que se abre tiene que encontrar valores recientes.

        NO AHOGA AL PLC. Si leer tarda más de lo previsto (CPU pequeña,
        carga de comunicación alta), el ciclo se alarga solo: después de
        cada tanda descansa al menos lo mismo que tardó en leerla. Nunca se
        pasa más de la mitad del tiempo pidiendo cosas.
        """
        intervalo = max(0.1, self._settings.poll_interval_ms / 1000.0)
        vuelta = max(intervalo, self._settings.poll_lento_interval_ms / 1000.0)
        self._vista_evento = asyncio.Event()
        ultimo_inicio = 0.0
        while self._running:
            inicio = time.monotonic()
            if ultimo_inicio:
                ciclo = inicio - ultimo_inicio
                self._ciclo_sondeo_s = (ciclo if not self._ciclo_sondeo_s
                                        else 0.7 * self._ciclo_sondeo_s + 0.3 * ciclo)
            ultimo_inicio = inicio
            leyo = False
            try:
                if self._hay_turnos() and self._en_linea():
                    leyo = True
                    # Lo que se avisó hasta aquí se atiende en este ciclo.
                    self._vista_evento.clear()
                    self._actualizar_vista()

                    # 1 · Lo que no puede esperar.
                    primero = self._fijos + self._vista
                    lote = self._lote()
                    for i in range(0, len(primero), lote):
                        await self._leer_y_difundir(primero[i:i + lote])
                        # Una pantalla recién abierta no espera al resto.
                        await self._atender_recien_abierto()
                    # Lo que ya se leyó por estar en pantalla no se repite.
                    en_vista = self._vista_nombres

                    # 2 · Las rápidas: una vuelta entera, o lo que quepa.
                    rapidos = self._rapidos
                    if rapidos:
                        limite = inicio + intervalo * PARTE_RAPIDAS
                        quedan = len(rapidos)
                        while quedan > 0:
                            if self._pos_rapidos >= len(rapidos):
                                ahora = time.monotonic()
                                self._vuelta_rapidas_s = (
                                    ahora - self._inicio_vuelta_rapidas)
                                self._inicio_vuelta_rapidas = ahora
                                self._pos_rapidos = 0
                            n = min(quedan, self._lote(),
                                    len(rapidos) - self._pos_rapidos)
                            tanda = rapidos[self._pos_rapidos:self._pos_rapidos + n]
                            if en_vista:
                                tanda = [t for t in tanda
                                         if t.full_name not in en_vista]
                            await self._leer_y_difundir(tanda)
                            # Una pantalla recién abierta va antes que la
                            # tanda siguiente.
                            if await self._atender_recien_abierto():
                                en_vista = self._vista_nombres
                            # `_repartir` pudo cambiar la lista entre tanto.
                            if rapidos is not self._rapidos:
                                break
                            self._pos_rapidos += n
                            quedan -= n
                            if quedan > 0 and time.monotonic() >= limite:
                                break

                    # 3 · Una tanda de las lentas.
                    lentos = self._lentos
                    if lentos:
                        cuota = max(1, math.ceil(len(lentos) * intervalo / vuelta))
                        limite = time.monotonic() + intervalo * PARTE_LENTAS
                        while cuota > 0:
                            if self._pos_lentos >= len(lentos):
                                ahora = time.monotonic()
                                self._vuelta_lentas_s = ahora - self._inicio_vuelta_lentas
                                self._inicio_vuelta_lentas = ahora
                                self._pos_lentos = 0
                            n = min(cuota, self._lote(),
                                    len(lentos) - self._pos_lentos)
                            tanda = lentos[self._pos_lentos:self._pos_lentos + n]
                            if en_vista:
                                tanda = [t for t in tanda
                                         if t.full_name not in en_vista]
                            await self._leer_y_difundir(tanda)
                            # Una pantalla recién abierta va antes que la
                            # tanda siguiente.
                            if await self._atender_recien_abierto():
                                en_vista = self._vista_nombres
                            # `_repartir` pudo cambiar la lista entre tanto.
                            if lentos is not self._lentos:
                                break
                            self._pos_lentos += n
                            cuota -= n
                            if time.monotonic() >= limite:
                                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._log(logging.DEBUG, "Lectura por turnos: %s", exc)
            duracion = time.monotonic() - inicio
            pausa = max(intervalo - duracion, duracion if leyo else 0.0, 0.05)
            await self._descansar(pausa)

    async def _leer_y_difundir(self, tags: List[TagInfo]) -> int:
        """Lee un lote AHORA y difunde lo que haya cambiado. Devuelve cuántos."""
        if not tags:
            return 0
        # Una orden del operador en marcha va antes que esta tanda.
        await self._ceder_a_ordenes()
        pedido = time.monotonic()
        leidos = await self._driver.read_tags([t.node_id for t in tags])
        # Lo que tarda el PLC por variable decide el tamaño de las tandas
        # siguientes (`_lote`). Solo con tandas de cierto tamaño: en una de
        # diez variables manda lo que cuesta la petición, no las variables.
        if len(tags) >= LOTE_MINIMO:
            por_variable = (time.monotonic() - pedido) / len(tags)
            self._seg_por_variable = (
                por_variable if not self._seg_por_variable
                else 0.7 * self._seg_por_variable + 0.3 * por_variable)
        cambios = 0
        for info, tv in zip(tags, leidos):
            if tv is None:
                continue
            nombre = info.full_name
            previo = self._snapshot.get(nombre)
            if previo is not None and previo.value == tv.value:
                continue
            # Llegó algo más nuevo mientras esta lectura estaba en camino
            # (una escritura desde aquí, o la subscription): gana eso.
            if (self._ultima_escritura.get(nombre, 0.0) >= pedido
                    or self._ultimo_sub_tag.get(nombre, 0.0) >= pedido):
                continue
            cambios += 1
            await self._difundir_valor(tv)
        return cambios

    async def _vigilar_conexion(self) -> None:
        """
        Watchdog: mientras el servicio corra, comprueba la vida de la sesión.
        Al detectar una caída, sale del bucle para que el supervisor reconecte.
        """
        while self._running:
            # La espera va a trozos cortos para atender pronto una petición
            # de releer las variables, en vez de hacerla esperar la vuelta
            # entera.
            restante = float(self._settings.healthcheck_interval)
            while (restante > 0 and not self._releer_pedido
                   and not self._revisar_pedido and not self._caida_vista
                   and self._catalogo_pendiente is None):
                trozo = min(0.25, restante)
                await asyncio.sleep(trozo)
                restante -= trozo

            self._caida_vista = False
            if self._releer_pedido:
                self._releer_pedido = False
                # Lo pidió una persona: esta vez se descubre antes de nada.
                self._browse_obligado = True
                self.estado_conexion = "reconectando"
                self.fase = ""
                self._log(logging.INFO,
                          "Se pidió releer las variables: se reconecta con "
                          "el PLC para descubrirlas de nuevo.")
                self._avisado_conectado = True  # el aviso sale siempre aquí
                await self._avisar_caida()
                return  # sale del watchdog -> el supervisor reconecta

            # Si el driver expone check_alive (OPC UA), lo usamos; si no, is_connected.
            alive = True
            check = getattr(self._driver, "check_alive", None)
            if check is not None:
                alive = await check()
            else:
                alive = self._driver.is_connected()

            if not alive:
                self.estado_conexion = "reconectando"
                self.fase = ""
                self._log(logging.WARNING,
                          "Watchdog: conexión perdida, se forzará reconexión.")
                self._avisado_conectado = True  # el aviso sale siempre aquí
                await self._avisar_caida()
                return  # sale del watchdog -> el supervisor reintentará

            # ¿Trajo el descubrimiento en segundo plano un catálogo
            # distinto? Se aplica aquí, y no en su tarea, para que no se
            # cruce con la reconciliación ni con la revisión del reparto.
            pendiente, self._catalogo_pendiente = self._catalogo_pendiente, None
            if pendiente is not None:
                await self._aplicar_catalogo(pendiente)

            # La sesión vive. ¿Y la subscription? Ver `_reconciliar`.
            await self._reconciliar()
            # ¿Y sigue siendo ese el mejor reparto de las variables?
            self._revisar_pedido = False
            await self._revisar_prioridad()

    async def _reconciliar(self) -> None:
        """
        Red de seguridad de la subscription: contrasta lo que hay en el PLC
        con el último valor conocido y difunde lo que difiera.

        POR QUÉ EXISTE. La subscription OPC UA es el camino normal y el
        rápido, pero puede dejar de entregar sin que la SESIÓN se caiga: el
        servidor la da por caducada tras una pausa del equipo (suspensión,
        depurador, un GC largo), rechaza en silencio parte de los
        MonitoredItems, o un firmware la deja muda tras recargar el programa.
        El watchdog de sesión (`check_alive`) sigue diciendo "conectado", y
        desde la pantalla el síntoma es exacto: "cambié la variable en el
        Siemens y nunca llegó; al cerrar y abrir el programa, sí" —porque
        abrir el programa crea una subscription nueva.

        QUÉ HACE. En cada vuelta del watchdog (`healthcheck_interval`, 5 s)
        lee con una petición en bloque los tags QUE ESTÁN EN LA SUBSCRIPTION
        y difunde los que no coincidan con el snapshot. (Los que no caben en
        ella —tope de MonitoredItems de la CPU— no son asunto de esta red:
        los lee `_sondear`, por turnos y más a menudo.) Con la subscription
        sana no encuentra nada (o encuentra el cambio de hace un instante,
        que llega dos veces: sin consecuencias, el snapshot y las vistas son
        idempotentes). Con la subscription muda, un cambio tarda como mucho
        5 s en verse en vez de no verse nunca.

        CUÁNDO LA RECREA. Cuando el driver avisa de que el servidor la dio
        por muerta, o cuando hay PRUEBA de que no entrega: un cambio que la
        lectura directa vio en una vuelta y que, una vuelta entera después
        (5 s, varias veces lo que tarda en publicar), la subscription sigue
        sin haber traído. Hacen falta dos de esos.

        Antes bastaba con que la lectura viera dos tags distintos del
        snapshot, y eso, en una planta en marcha, pasa SIEMPRE: una
        temperatura o un temporizador cambian entre que el servidor los
        publica y que aquí se leen. Resultado: la subscription se borraba y
        se volvía a crear cada 5 s —con miles de variables, miles de items
        pedidos y rechazados cada vez—, que es justo lo que Siemens pide no
        hacer y lo que tenía al PLC contestando tarde a todo. Y si recrearla
        no arregla nada (señales que parpadean más rápido que el muestreo
        dan esa misma «prueba»), esas señales dejan de contar y la espera
        entre intentos se dobla.

        COSTE. Una petición `Read` por cada 250 tags monitorizados, cada 5 s.
        """
        # Un driver mínimo (pruebas, un protocolo futuro) puede no tener
        # lectura en bloque: entonces no hay contraste y se sigue como antes.
        leer = getattr(self._driver, "read_tags", None)
        if not self._tags or leer is None:
            return

        inicio = time.monotonic()
        entrego_desde_la_ultima = self._ultimo_dato_sub >= self._ultima_vuelta
        self._ultima_vuelta = inicio

        # Con lectura por turnos en marcha, aquí solo se contrasta lo que
        # está en la subscription; sin ella, todo, como siempre.
        tags = (self._monitorizados if self._hay_turnos() else self._tags)

        leidos: List[Optional[TagValue]] = []
        if tags:
            try:
                if self._hay_turnos():
                    # Programa grande: el contraste son cientos de variables.
                    # Por tandas, y cediendo el paso entre una y otra a las
                    # órdenes del operador, igual que la lectura por turnos.
                    lote = self._lote()
                    for i in range(0, len(tags), lote):
                        await self._ceder_a_ordenes()
                        leidos.extend(await leer(
                            [t.node_id for t in tags[i:i + lote]]))
                else:
                    leidos = await leer([t.node_id for t in tags])
            except Exception as exc:  # noqa: BLE001
                # Sin lectura no hay contraste; el watchdog de sesión ya
                # decidirá si la conexión está viva.
                self._log(logging.DEBUG, "Reconciliación sin lectura: %s", exc)
                return

        diferencias = 0
        vistos: Dict[str, float] = {}
        for info, tv in zip(tags, leidos):
            if tv is None:
                continue
            nombre = info.full_name
            previo = self._snapshot.get(nombre)
            if previo is not None and previo.value == tv.value:
                continue
            # La subscription (o una escritura) trajo algo de este tag
            # DESPUÉS de pedir la lectura: eso es más nuevo que lo leído.
            if (self._ultimo_sub_tag.get(nombre, 0.0) >= inicio
                    or self._ultima_escritura.get(nombre, 0.0) >= inicio):
                continue
            diferencias += 1
            vistos[nombre] = inicio
            await self._difundir_valor(tv)

        if diferencias:
            self._log(logging.DEBUG,
                      "Reconciliación: %d tag(s) cambiaron antes de que la "
                      "subscription los trajera.", diferencias)

        # ¿Trajo después la subscription lo que la vuelta ANTERIOR vio antes
        # que ella? Lo que siga sin llegar es un cambio que se perdió.
        perdidos = [n for n, t in self._sospechosos.items()
                    if self._ultimo_sub_tag.get(n, 0.0) < t]
        self._sospechosos = vistos
        # Los que ya motivaron una recreación y siguen igual después de
        # ella no prueban nada: recrear no es lo que necesitan.
        self._no_cuentan.update(n for n in perdidos if n in self._culpables)
        perdidos = [n for n in perdidos if n not in self._no_cuentan]

        viva = getattr(self._driver, "subscription_viva", lambda: True)()
        if entrego_desde_la_ultima:
            self._cambios_sin_sub = 0
            self._perdidos_acumulados = set()
        self._cambios_sin_sub += len(perdidos)
        self._perdidos_acumulados.update(perdidos)
        if perdidos:
            self._rondas_limpias = 0
        else:
            self._rondas_limpias += 1
            if self._rondas_limpias >= 12:
                # Un minuto sin perder nada: la subscription está sana.
                self._espera_recreo = RECREO_ESPERA_INICIAL_S

        if viva and self._cambios_sin_sub < 2:
            return
        if viva and inicio - self._ultima_subscription < self._espera_recreo:
            return

        self._log(logging.WARNING,
                  "La subscription no entrega cambios (%s). Se recrea.",
                  "el servidor la dio por caducada" if not viva
                  else f"{self._cambios_sin_sub} cambios que solo vio la "
                       f"lectura directa: "
                       f"{', '.join(sorted(self._perdidos_acumulados)[:3])}")
        self._cambios_sin_sub = 0
        if viva:
            self._culpables = set(self._perdidos_acumulados)
            self._espera_recreo = min(self._espera_recreo * 2,
                                      RECREO_ESPERA_MAXIMA_S)
        self._perdidos_acumulados = set()
        # Si recrearla falla, la excepción sube al supervisor, que reconecta
        # entero con backoff: es justo el caso en el que la sesión tampoco
        # está bien.
        await self._suscribir()
