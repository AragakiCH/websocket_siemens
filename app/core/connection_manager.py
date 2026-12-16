# -*- coding: utf-8 -*-
"""
connection_manager.py
=====================
Gestiona el conjunto de clientes WebSocket conectados y hace broadcast de los
mensajes (cambios de tags, snapshots, estados) a todos ellos.

Es agnóstico al origen de los datos: solo sabe de conexiones WebSocket y de
enviar JSON. Un cliente lento o que se desconecta no debe afectar a los demás.

CÓMO SALEN LOS MENSAJES (desde la rama de rendimiento)
------------------------------------------------------
`broadcast()` ya no escribe en los sockets: serializa el mensaje UNA vez y
lo deja en la cola de salida de cada cliente. Cada cliente tiene su propia
tarea que vacía esa cola, en orden. Con eso:

  * difundir un valor cuesta lo mismo con un visor que con veinte, y quien
    difunde (la subscription del PLC, la lectura por turnos) no espera a
    ningún navegador;
  * un cliente lento solo se retrasa a sí mismo, y si acumula demasiado se
    le cierra el socket para que reconecte y reciba un snapshot fresco;
  * un cliente que se conecta con `/ws?lote=1` recibe los cambios de valor
    AGRUPADOS: `{"type": "lote", "cambios": [ {...}, {...} ]}`, como mucho
    un marco cada `lote_ms`. Con una planta que mueve mil señales por
    segundo son veinte marcos por segundo y puesto en vez de mil. Quien no
    lo pide (test_client.html, clientes de terceros) sigue recibiendo un
    mensaje por cambio, exactamente como antes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Set

from fastapi import WebSocket

logger = logging.getLogger("connection_manager")

#: Cuántas variables puede declarar una vista como «las que tengo en pantalla»
#: y lo que mide como mucho una clave. Una pantalla de planta enseña decenas
#: o cientos; el tope solo está para que un cliente roto no llene la memoria.
MAX_CLAVES_A_LA_VISTA = 5000
LARGO_CLAVE_A_LA_VISTA = 400

#: Segundos que se le dan a UN cliente para aceptar un mensaje. Un socket
#: cuyo búfer TCP está lleno (portátil dormido, VPN caída sin FIN) no falla:
#: se queda en `send` para siempre. Sin este límite, `gather` esperaría por
#: él y el broadcast entero —los diez visores— se congelaría con él.
TIMEOUT_ENVIO = 5.0

#: Cada cuánto, como mucho, sale un marco hacia un cliente que agrupa
#: (`/ws?lote=1`). 50 ms no se ven en una pantalla y dejan juntar una ráfaga
#: entera en un solo marco. 0 = sin agrupar para nadie.
LOTE_MS_POR_DEFECTO = 50

#: Marcos que se mandan bajo un mismo plazo de `TIMEOUT_ENVIO`. Un cliente
#: sano se los lleva en milisegundos; uno atascado agota el plazo igual.
MARCOS_POR_PLAZO = 200

#: Lo que puede acumular la cola de UN cliente antes de darlo por perdido.
#: Entregar minutos de valores viejos a una pantalla no sirve de nada: se
#: cierra, su RealPLCService reconecta solo y recibe el snapshot actual.
MAX_MENSAJES_EN_COLA = 50_000
MAX_BYTES_EN_COLA = 64 * 1024 * 1024


def _sin_no_finitos(nodo: Any) -> Any:
    """Copia de `nodo` con los NaN e infinitos cambiados por None."""
    if isinstance(nodo, float):
        return nodo if math.isfinite(nodo) else None
    if isinstance(nodo, dict):
        return {k: _sin_no_finitos(v) for k, v in nodo.items()}
    if isinstance(nodo, (list, tuple)):
        return [_sin_no_finitos(v) for v in nodo]
    return nodo


def a_json(message: dict) -> str:
    """
    El mensaje como JSON que un navegador SÍ puede leer.

    `json.dumps` escribe un NaN o un infinito tal cual (`NaN`, `Infinity`),
    y eso no es JSON: `JSON.parse` del navegador lanza y el mensaje entero
    se pierde. Un REAL del PLC puede valer NaN perfectamente (una división
    por cero, un PID sin inicializar), y basta UNO entre miles de variables
    para que el snapshot —que las lleva todas— no llegue nunca: la vista
    dice «conectado» y la lista de variables sale vacía.

    Primero se intenta en estricto, que es lo normal y no cuesta más. Solo
    si hay algún valor no finito se rehace el mensaje con ese valor a
    `null` (la vista lo pinta «—»).
    """
    try:
        return json.dumps(message, ensure_ascii=False, allow_nan=False)
    except ValueError:
        return json.dumps(_sin_no_finitos(message), ensure_ascii=False,
                          allow_nan=False)


_NADA_A_LA_VISTA: FrozenSet[str] = frozenset()


class _Canal:
    """La cola de salida de UN cliente y la tarea que la vacía."""

    __slots__ = ("ws", "cola", "bytes", "evento", "tarea", "lote",
                 "ultimo_envio")

    def __init__(self, ws: Any, lote: bool) -> None:
        self.ws = ws
        # (texto ya serializado, ¿es un cambio de valor agrupable?)
        self.cola: List[tuple] = []
        self.bytes = 0
        self.evento = asyncio.Event()
        self.tarea: Optional[asyncio.Task] = None
        self.lote = lote
        self.ultimo_envio = 0.0


def _marcos(pendientes: List[tuple], agrupar: bool) -> List[str]:
    """
    Los textos que hay que escribir en el socket, en orden.

    Agrupando, cada racha de cambios de valor seguidos va en UN marco
    `lote`; lo demás (snapshot, status, alarmas, presencia…) va suelto y en
    su sitio, para que nada adelante a nada.
    """
    if not agrupar:
        return [texto for texto, _ in pendientes]
    salida: List[str] = []
    racha: List[str] = []
    for texto, es_valor in pendientes:
        if es_valor:
            racha.append(texto)
            continue
        if racha:
            salida.append(racha[0] if len(racha) == 1 else
                          '{"type":"lote","cambios":[' + ",".join(racha) + "]}")
            racha = []
        salida.append(texto)
    if racha:
        salida.append(racha[0] if len(racha) == 1 else
                      '{"type":"lote","cambios":[' + ",".join(racha) + "]}")
    return salida


class ConnectionManager:
    """Administra las conexiones WebSocket activas y el broadcast."""

    def __init__(self, lote_ms: int = LOTE_MS_POR_DEFECTO) -> None:
        self._lote_s = max(0, int(lote_ms)) / 1000.0
        self._active: Set[WebSocket] = set()
        # Cola de salida de cada cliente (ver la cabecera del módulo).
        self._canales: Dict[WebSocket, _Canal] = {}
        # Para /health: cuántos se cerraron por no seguir el ritmo.
        self.clientes_descartados = 0
        # Filtro opcional por conexión: websocket -> plc_id (o None = todos).
        self._filtros: Dict[WebSocket, Optional[str]] = {}
        # MULTIUSUARIO: quién está detrás de cada socket. Va al lado del filtro,
        # con la misma vida: se pone al conectar y se quita al desconectar.
        # De aquí sale la presencia ("3 conectados: Ana, José, Marta").
        self._usuarios: Dict[WebSocket, dict] = {}
        self._lock = asyncio.Lock()
        # Observadores internos del backend (historizador, alarmas futuras...).
        # Reciben TODOS los mensajes, sin filtro de PLC y sin ser clientes WS.
        self._observadores: List[Callable[[dict], None]] = []

        # ---- Qué tiene en pantalla cada vista ---------------------------
        #
        # Cada runtime dice qué variables está enseñando AHORA (la sección
        # abierta, la pantalla del panel, los faceplates). Con un programa
        # más grande que el tope de MonitoredItems de la CPU, esas son las
        # que el PLC tiene que contestar primero: ver
        # `SubscriptionHandler._sondear`. Misma vida que el filtro y el
        # usuario: se pone con la conexión abierta y se va con ella.
        self._vistas: Dict[WebSocket, FrozenSet[str]] = {}
        # La unión, por PLC: plc_id -> nombres de tag. Se rehace al cambiar.
        self._a_la_vista: Dict[str, FrozenSet[str]] = {}
        self._oyentes_vista: List[Callable[[], None]] = []

    # ------------------------------------------------------------------ #
    # Alta / baja de clientes
    # ------------------------------------------------------------------ #
    async def connect(
        self,
        websocket: WebSocket,
        plc_filter: Optional[str] = None,
        usuario: Optional[dict] = None,
        lote: bool = False,
    ) -> None:
        """
        Acepta una nueva conexión WebSocket y la registra.

        `plc_filter`: si se indica, ese cliente solo recibirá cambios de ese PLC.
        `usuario`: {"usuario": ..., "categoria": ...} si la conexión venía
                   autenticada. None para conexiones anónimas.
        `lote`: el cliente entiende los marcos `{"type": "lote", ...}` y
                quiere los cambios de valor agrupados (`/ws?lote=1`).
        """
        await websocket.accept()
        async with self._lock:
            self._active.add(websocket)
            self._filtros[websocket] = plc_filter
            if usuario:
                self._usuarios[websocket] = usuario
            self._abrir_canal(websocket, lote)
        logger.info("Cliente WS conectado (usuario=%s, filtro=%s%s). Total: %d",
                    (usuario or {}).get("usuario", "anónimo"),
                    plc_filter or "todos", ", por lotes" if lote else "",
                    len(self._active))

    async def disconnect(self, websocket: WebSocket) -> None:
        """Da de baja una conexión WebSocket."""
        async with self._lock:
            self._active.discard(websocket)
            self._filtros.pop(websocket, None)
            self._usuarios.pop(websocket, None)
        self._cerrar_canal(websocket)
        self._olvidar_vista(websocket)
        logger.info("Cliente WS desconectado. Total: %d", len(self._active))

    async def cerrar(self) -> None:
        """Para las tareas de envío (apagado del servicio)."""
        for ws in list(self._canales):
            self._cerrar_canal(ws)

    # ------------------------------------------------------------------ #
    # Cola de salida por cliente
    # ------------------------------------------------------------------ #
    def _abrir_canal(self, websocket: WebSocket, lote: bool = False) -> _Canal:
        canal = self._canales.get(websocket)
        if canal is None:
            canal = _Canal(websocket, bool(lote) and self._lote_s > 0)
            self._canales[websocket] = canal
            canal.tarea = asyncio.create_task(self._bombear(canal))
        return canal

    def _cerrar_canal(self, websocket: WebSocket) -> None:
        canal = self._canales.pop(websocket, None)
        if canal is None or canal.tarea is None:
            return
        # Si quien da de baja es la propia tarea de envío (falló un envío),
        # no se cancela a sí misma: termina sola al volver.
        try:
            actual = asyncio.current_task()
        except RuntimeError:
            actual = None
        if canal.tarea is not actual:
            canal.tarea.cancel()

    def _encolar(self, canal: _Canal, texto: str, es_valor: bool) -> None:
        canal.cola.append((texto, es_valor))
        canal.bytes += len(texto)
        if (len(canal.cola) > MAX_MENSAJES_EN_COLA
                or canal.bytes > MAX_BYTES_EN_COLA):
            # No sigue el ritmo: se le suelta. Va en una tarea aparte porque
            # esto se ejecuta dentro de `broadcast`, que no debe esperar.
            canal.cola = []
            canal.bytes = 0
            asyncio.create_task(self._descartar(
                canal.ws, "acumuló demasiados mensajes sin recogerlos"))
            return
        # `Event.set()` por cada mensaje de cada cliente se notaba en el
        # perfil; solo hace falta despertar a la tarea si no lo está ya.
        if not canal.evento.is_set():
            canal.evento.set()

    async def _bombear(self, canal: _Canal) -> None:
        """Vacía la cola de un cliente, en orden, hasta que se va."""
        ws = canal.ws
        loop = asyncio.get_running_loop()
        try:
            while True:
                await canal.evento.wait()
                if canal.lote:
                    # Como mucho un marco cada `lote_ms`: el primer cambio
                    # tras un rato de calma sale al momento; en ráfaga, se
                    # juntan los que lleguen hasta que toque.
                    espera = canal.ultimo_envio + self._lote_s - loop.time()
                    if espera > 0:
                        await asyncio.sleep(espera)
                canal.evento.clear()
                pendientes, canal.cola = canal.cola, []
                canal.bytes = 0
                if not pendientes:
                    continue
                marcos = _marcos(pendientes, canal.lote)
                for i in range(0, len(marcos), MARCOS_POR_PLAZO):
                    await asyncio.wait_for(
                        self._escribir(ws, marcos[i:i + MARCOS_POR_PLAZO]),
                        timeout=TIMEOUT_ENVIO)
                canal.ultimo_envio = loop.time()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # Socket cerrado, búfer TCP lleno más de TIMEOUT_ENVIO…
            if self._canales.get(ws) is canal:
                # Solo el plazo agotado es «no recoge»; lo demás es un cliente
                # que cerró la pestaña justo cuando se le escribía.
                await self._descartar(
                    ws, f"fallo al enviar ({type(exc).__name__})",
                    lento=isinstance(exc, asyncio.TimeoutError))

    @staticmethod
    async def _escribir(ws: WebSocket, marcos: List[str]) -> None:
        for texto in marcos:
            await ws.send_text(texto)

    async def _descartar(self, ws: WebSocket, motivo: str,
                         lento: bool = True) -> None:
        """
        Da de baja a un cliente al que ya no se le puede escribir y le cierra
        el socket. `lento=True` (no recoge: cola desbordada o plazo de envío
        agotado) es lo que cuenta `clientes_descartados`; un socket que ya
        estaba cerrado es una salida normal y no se cuenta.
        """
        if ws not in self._active and ws not in self._canales:
            return
        async with self._lock:
            self._active.discard(ws)
            self._filtros.pop(ws, None)
            self._usuarios.pop(ws, None)
        self._cerrar_canal(ws)
        self._olvidar_vista(ws)
        if lento:
            self.clientes_descartados += 1
            logger.warning("Cliente WS descartado por lento: %s. Total: %d",
                           motivo, len(self._active))
        else:
            logger.info("Cliente WS dado de baja: %s. Total: %d",
                        motivo, len(self._active))
        # Se cierra el socket de verdad, no solo se olvida. Si solo se
        # quitara de la lista, un cliente que se quedó atascado y luego se
        # recupera seguiría con la conexión abierta pero sin recibir nada
        # más: una pantalla "En vivo" con datos congelados. Cerrado, su
        # RealPLCService reconecta solo a los 3 s y vuelve a estar en la
        # lista.
        try:
            await asyncio.wait_for(ws.close(code=1011), timeout=1.0)
        except Exception:  # noqa: BLE001
            pass

    def resumen_envio(self) -> dict:
        """Para `/health`: cómo va la salida hacia los clientes."""
        colas = [len(c.cola) for c in self._canales.values()]
        return {
            "por_lotes": sum(1 for c in self._canales.values() if c.lote),
            "lote_ms": int(self._lote_s * 1000),
            "en_cola_max": max(colas) if colas else 0,
            "descartados": self.clientes_descartados,
        }

    def count(self) -> int:
        """Número de clientes conectados."""
        return len(self._active)

    # ------------------------------------------------------------------ #
    # Qué tiene en pantalla cada vista
    # ------------------------------------------------------------------ #
    def declarar_vista(self, websocket: WebSocket,
                       claves: Iterable[Any]) -> int:
        """
        Una vista dice qué variables tiene en pantalla AHORA: claves
        `"<plc>|<tag>"`. Sustituye a lo que hubiera dicho antes (una lista
        vacía = «nada»). Devuelve cuántas se quedó.

        No pide permisos ni toca nada del PLC: solo sirve para decidir qué
        se lee primero. Lo que no sea una clave con esa forma se descarta, y
        el servidor solo se queda con las que existen en algún PLC.
        """
        if websocket not in self._active:
            return 0
        limpio: Set[str] = set()
        try:
            for clave in claves or ():
                if (isinstance(clave, str) and "|" in clave
                        and len(clave) <= LARGO_CLAVE_A_LA_VISTA):
                    limpio.add(clave)
                    if len(limpio) >= MAX_CLAVES_A_LA_VISTA:
                        break
        except TypeError:
            limpio = set()
        nuevo = frozenset(limpio)
        if self._vistas.get(websocket, frozenset()) == nuevo:
            return len(nuevo)
        if nuevo:
            self._vistas[websocket] = nuevo
        else:
            self._vistas.pop(websocket, None)
        self._rehacer_a_la_vista()
        return len(nuevo)

    def _olvidar_vista(self, websocket: WebSocket) -> None:
        if self._vistas.pop(websocket, None) is not None:
            self._rehacer_a_la_vista()

    def _rehacer_a_la_vista(self) -> None:
        por_plc: Dict[str, Set[str]] = {}
        for claves in self._vistas.values():
            for clave in claves:
                plc, _, tag = clave.partition("|")
                if plc and tag:
                    por_plc.setdefault(plc, set()).add(tag)
        self._a_la_vista = {plc: frozenset(tags)
                            for plc, tags in por_plc.items()}
        for oyente in list(self._oyentes_vista):
            try:
                oyente()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Aviso de cambio de vista falló: %s", exc)

    def tags_a_la_vista(self, plc_id: str) -> FrozenSet[str]:
        """
        Los nombres de tag de ese PLC que ALGUNA vista tiene en pantalla.

        Devuelve el MISMO objeto mientras nada cambie: quien lo consulta en
        cada ciclo puede comparar por identidad y no rehacer sus cuentas.
        """
        return self._a_la_vista.get(plc_id, _NADA_A_LA_VISTA)

    def al_cambiar_vista(self, oyente: Callable[[], None]) -> None:
        """
        `oyente()` se llama cada vez que cambia lo que hay en pantalla (una
        vista navega, se conecta o se va). Síncrono y rápido: se ejecuta
        dentro del bucle del WebSocket.
        """
        if oyente not in self._oyentes_vista:
            self._oyentes_vista.append(oyente)

    def resumen_vistas(self) -> dict:
        """Para `/health`: cuántas vistas han dicho qué miran, y cuánto."""
        return {
            "vistas": len(self._vistas),
            "variables": sum(len(t) for t in self._a_la_vista.values()),
        }

    # ------------------------------------------------------------------ #
    # Presencia
    # ------------------------------------------------------------------ #
    def presentes(self) -> List[dict]:
        """
        Quién está mirando ahora mismo, deduplicado por persona.

        Alguien con el Diseñador y la Vista previa en dos pestañas son DOS
        sockets pero UNA persona; la barra de presencia debe decir "1
        conectado", no "2".
        """
        vistos: Dict[str, dict] = {}
        anonimos = 0
        for u in self._usuarios.values():
            nombre = u.get("usuario")
            if not nombre:
                anonimos += 1
                continue
            if nombre not in vistos:
                vistos[nombre] = {"usuario": nombre,
                                  "categoria": u.get("categoria", "")}
        # Sockets sin identificar (auth desactivada o conexión anónima).
        anonimos += len(self._active) - len(self._usuarios)

        salida = sorted(vistos.values(), key=lambda x: x["usuario"])
        if anonimos > 0:
            salida.append({"usuario": f"{anonimos} anónimo(s)", "categoria": ""})
        return salida

    async def difundir_config(self, recurso: str, por: str = "",
                              accion: str = "") -> None:
        """
        Avisa de que cambió algo de la CONFIGURACIÓN compartida.

        Es deliberadamente tonto: dice QUÉ cambió, no CÓMO. El cliente que lo
        recibe vuelve a pedir la lista correspondiente. Difundir el contenido
        obligaría a mantener sincronizados dos formatos (el del GET y el del
        evento) y a filtrar permisos en el broadcast, que es justo donde no
        se quiere lógica.

        `recurso`: "conexiones" | "consultas" | "historicos" | "esquema"
        """
        from datetime import datetime, timezone

        await self.broadcast({
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "type": "config.updated",
            "recurso": recurso,
            "accion": accion,
            "por": por,
        })

    async def difundir_presencia(self) -> None:
        """Manda a todos la lista de quién está conectado."""
        from datetime import datetime, timezone

        await self.broadcast({
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "type": "presence",
            "usuarios": self.presentes(),
            "num_clientes": len(self._active),
        })

    # ------------------------------------------------------------------ #
    # Observadores internos (no son clientes WebSocket)
    # ------------------------------------------------------------------ #
    def registrar_observador(self, callback: Callable[[dict], None]) -> None:
        """
        Registra una función que recibirá una COPIA de cada mensaje difundido.

        Lo usa el historizador para escuchar los cambios de tags sin abrir una
        conexión WebSocket ni una segunda sesión OPC UA. El callback debe ser
        SÍNCRONO y muy rápido (encolar y volver): se ejecuta dentro del bucle
        de broadcast, así que si bloquea, retrasa a todos los clientes.
        """
        if callback not in self._observadores:
            self._observadores.append(callback)
            logger.info("Observador interno registrado (total: %d).",
                        len(self._observadores))

    def quitar_observador(self, callback: Callable[[dict], None]) -> None:
        """Da de baja un observador previamente registrado."""
        if callback in self._observadores:
            self._observadores.remove(callback)

    # ------------------------------------------------------------------ #
    # Envío de mensajes
    # ------------------------------------------------------------------ #
    async def send_personal(self, message: dict, websocket: WebSocket) -> None:
        """
        Envía un mensaje JSON a un cliente concreto (ej. snapshot inicial).

        Va por la MISMA cola que los difundidos, para que llegue en orden:
        un snapshot no puede adelantar a un cambio anterior a él que todavía
        estuviera esperando (la pantalla se quedaría con el valor viejo).
        """
        try:
            texto = a_json(message)
        except (TypeError, ValueError) as exc:
            logger.warning("Mensaje personal no serializable: %s", exc)
            return
        canal = self._canales.get(websocket)
        if canal is not None:
            self._encolar(canal, texto, False)
            return
        # Un socket que no pasó por `connect()`: envío directo, como antes.
        try:
            await websocket.send_text(texto)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Fallo enviando mensaje personal, se desconecta: %s", exc)
            await self.disconnect(websocket)

    async def broadcast(self, message: dict) -> None:
        """
        Deja un mensaje JSON en la cola de salida de los clientes conectados.
        Si un cliente definió un filtro de PLC, solo recibe mensajes de ese
        PLC (los mensajes sin campo 'plc', como estados globales, llegan a
        todos).

        NO espera a que ningún cliente lo reciba: de escribir en cada socket
        se ocupa la tarea de ese cliente (`_bombear`). Sigue siendo una
        corrutina para no cambiar a quien la llama, pero no cede el control.
        """
        # Observadores internos primero: deben ver TODOS los mensajes aunque
        # no haya ningún cliente web conectado (el historizador tiene que
        # seguir guardando aunque nadie esté mirando la pantalla).
        for obs in self._observadores:
            try:
                obs(message)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Observador interno falló: %s", exc)

        if not self._active:
            return

        # Se serializa UNA vez y se reparte el texto: un `json.dumps` por
        # cliente, con diez visores y cientos de mensajes por segundo, era
        # buena parte del trabajo del bucle.
        try:
            texto = a_json(message)
        except (TypeError, ValueError) as exc:
            logger.warning("Mensaje no serializable, no se difunde: %s", exc)
            return

        plc_msg = message.get("plc")
        # Un cambio de valor (lo único que se agrupa) se reconoce como en la
        # vista: trae `tag` y `plc`. Nada más los lleva arriba del todo.
        es_valor = plc_msg is not None and "tag" in message
        filtros = self._filtros
        canales = self._canales
        # Sin `await` de aquí al final: nadie puede darse de alta o de baja
        # a mitad del reparto, así que no hace falta ni copia ni candado.
        for ws in tuple(self._active):
            filtro = filtros.get(ws)
            if filtro and plc_msg and filtro != plc_msg:
                continue
            canal = canales.get(ws)
            if canal is None:
                # Registrado sin pasar por `connect()` (no debería ocurrir).
                try:
                    canal = self._abrir_canal(ws)
                except RuntimeError:
                    continue
            self._encolar(canal, texto, es_valor)
