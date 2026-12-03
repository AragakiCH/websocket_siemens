# -*- coding: utf-8 -*-
"""
connection_manager.py
=====================
Gestiona el conjunto de clientes WebSocket conectados y hace broadcast de los
mensajes (cambios de tags, snapshots, estados) a todos ellos.

Es agnóstico al origen de los datos: solo sabe de conexiones WebSocket y de
enviar JSON. Un cliente lento o que se desconecta no debe afectar a los demás.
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


class ConnectionManager:
    """Administra las conexiones WebSocket activas y el broadcast."""

    def __init__(self) -> None:
        self._active: Set[WebSocket] = set()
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
    ) -> None:
        """
        Acepta una nueva conexión WebSocket y la registra.

        `plc_filter`: si se indica, ese cliente solo recibirá cambios de ese PLC.
        `usuario`: {"usuario": ..., "categoria": ...} si la conexión venía
                   autenticada. None para conexiones anónimas.
        """
        await websocket.accept()
        async with self._lock:
            self._active.add(websocket)
            self._filtros[websocket] = plc_filter
            if usuario:
                self._usuarios[websocket] = usuario
        logger.info("Cliente WS conectado (usuario=%s, filtro=%s). Total: %d",
                    (usuario or {}).get("usuario", "anónimo"),
                    plc_filter or "todos", len(self._active))

    async def disconnect(self, websocket: WebSocket) -> None:
        """Da de baja una conexión WebSocket."""
        async with self._lock:
            self._active.discard(websocket)
            self._filtros.pop(websocket, None)
            self._usuarios.pop(websocket, None)
        self._olvidar_vista(websocket)
        logger.info("Cliente WS desconectado. Total: %d", len(self._active))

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
        """Envía un mensaje JSON a un cliente concreto (ej. snapshot inicial)."""
        try:
            await websocket.send_text(a_json(message))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Fallo enviando mensaje personal, se desconecta: %s", exc)
            await self.disconnect(websocket)

    async def broadcast(self, message: dict) -> None:
        """
        Envía un mensaje JSON a los clientes conectados. Si un cliente definió
        un filtro de PLC, solo recibe mensajes de ese PLC (los mensajes sin
        campo 'plc', como estados globales, llegan a todos).
        Los clientes que fallen se eliminan de la lista.
        """
        # Observadores internos primero: deben ver TODOS los mensajes aunque
        # no haya ningún cliente web conectado (el historizador tiene que
        # seguir guardando aunque nadie esté mirando la pantalla).
        for obs in self._observadores:
            try:
                obs(message)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Observador interno falló: %s", exc)

        plc_msg = message.get("plc")
        # Copia para iterar sin bloquear altas/bajas concurrentes.
        async with self._lock:
            destinatarios = list(self._active)
            filtros = dict(self._filtros)

        # Destinatarios que pasan el filtro.
        objetivo = [
            ws for ws in destinatarios
            if not (filtros.get(ws) and plc_msg and filtros.get(ws) != plc_msg)
        ]
        if not objetivo:
            return

        # MULTIUSUARIO: envío CONCURRENTE.
        #
        # Antes era un `for` secuencial con `await` dentro: un cliente lento
        # (por VPN, o con la pestaña en segundo plano) retrasaba a todos los
        # que iban detrás en la lista. Con `gather` todos los envíos se lanzan
        # a la vez y el lento solo se retrasa a sí mismo.
        #
        # Se serializa UNA vez y se manda el texto: `send_json` hacía un
        # `json.dumps` por cliente, y con diez visores y decenas de mensajes
        # por segundo de tags eso era la mayor parte del trabajo del bucle.
        try:
            texto = a_json(message)
        except (TypeError, ValueError) as exc:
            logger.warning("Mensaje no serializable, no se difunde: %s", exc)
            return

        async def enviar(ws: WebSocket) -> None:
            await asyncio.wait_for(ws.send_text(texto), timeout=TIMEOUT_ENVIO)

        resultados = await asyncio.gather(
            *(enviar(ws) for ws in objetivo),
            return_exceptions=True,
        )

        # Limpiar los clientes que fallaron.
        caidos: List[WebSocket] = [
            ws for ws, r in zip(objetivo, resultados) if isinstance(r, Exception)
        ]
        if caidos:
            async with self._lock:
                for ws in caidos:
                    self._active.discard(ws)
                    self._filtros.pop(ws, None)
                    self._usuarios.pop(ws, None)
            for ws in caidos:
                self._olvidar_vista(ws)
            logger.info("Depurados %d clientes WS caídos. Total: %d",
                        len(caidos), len(self._active))
            # Se cierra el socket de verdad, no solo se olvida. Si solo se
            # quitara de la lista, un cliente que se quedó atascado y luego
            # se recupera seguiría con la conexión abierta pero sin recibir
            # nada más: una pantalla "En vivo" con datos congelados. Cerrado,
            # su RealPLCService reconecta solo a los 3 s y vuelve a estar en
            # la lista.
            for ws in caidos:
                try:
                    await asyncio.wait_for(ws.close(code=1011), timeout=1.0)
                except Exception:  # noqa: BLE001
                    pass
