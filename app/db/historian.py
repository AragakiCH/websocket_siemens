# -*- coding: utf-8 -*-
"""
historian.py
============
Historizador: guarda en base de datos los valores de los tags de los PLCs.

Es el camino de ESCRITURA del sistema, y va deliberadamente separado del de
los widgets:

    PLC ──► SubscriptionHandler ──► ConnectionManager.broadcast()
                                          │
                        ┌─────────────────┴─────────────────┐
                        ▼                                   ▼
                 clientes WebSocket                  Historizador
                 (la vista en vivo)             (buffer → INSERT por lotes)
                                                            │
                                                            ▼
                                                    tabla historico_tags
                                                            │
                                    widgets ◄── SELECT (solo lectura) ◄──┘

El historizador se engancha como *observador* del ConnectionManager: escucha
el mismo flujo que alimenta la vista, así que **no abre una segunda sesión OPC
UA** ni añade carga al PLC. Y sigue guardando aunque no haya nadie mirando la
pantalla.

Seguridad: el SQL de inserción lo genera el backend (`sql_insert_historico`),
nunca el usuario. Y el historizador NO crea tablas: la tabla destino debe
existir ya (se crea con `sql/esquema_hmi_*.sql`). Este servicio escribe
datos, no altera la estructura de la base de datos. Los widgets no tienen forma de llegar a este camino: sus
consultas siguen pasando por `validar_sql_lectura()`.

Rendimiento: los cambios NO se escriben uno a uno. Se acumulan en un buffer en
memoria y se vuelcan por lotes (`executemany`), que es la diferencia entre
cientos de viajes a la BD por segundo y uno cada pocos segundos.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.db.sql_driver import a_utc, tipos_motor, ts_local_para_motor, ts_para_motor

logger = logging.getLogger("historian")

# Límite duro del buffer en memoria. Si la BD está caída y el buffer se llena,
# se descartan las muestras MÁS ANTIGUAS: es preferible perder histórico viejo
# a que el servicio se quede sin memoria y tumbe también la vista en vivo.
MAX_BUFFER = 50_000

# Tope de tags en el filtro de `leer()`.
#
# No es una preferencia: cada tag es un parámetro bindeado, y los motores
# tienen un techo. SQL Server admite 2.100 parámetros por sentencia, y ahí
# entran también las fechas; pasarse no da un error que mencione los tags,
# da un fallo de driver que no orienta nada. Doscientas series en una sola
# consulta ya son un gráfico que nadie puede leer, así que este tope corta
# muy por debajo del problema — y cuando corta, se dice en la respuesta.
MAX_TAGS_FILTRO = 200

# Cuántas lecturas del histórico van a la vez contra la base.
#
# Un gráfico de quince variables son quince series que leer. Todas a la vez
# vacían el pool de conexiones (cinco, más dos de margen) y dejan esperando
# al historizador, que escribe por ese mismo pool: se perdería en vivo por
# mirar el pasado. De tres en tres el gráfico tarda casi lo mismo —la base
# es la que manda— y siempre queda conexión para escribir.
LECTURAS_A_LA_VEZ = 3

# Tramos por consulta al muestrear una tendencia (ver `_LectorTendencia`).
#
# Cada tramo lleva tres parámetros (el tag y sus dos bordes) y SQL Server no
# admite más de 2.100 por sentencia; SQLite, además, no une más de 500
# `SELECT`. Cien deja margen de sobra con los dos y mantiene corta la
# sentencia que el motor tiene que planificar.
TRAMOS_POR_CONSULTA = 100

# Cada cuántos fallos IDÉNTICOS seguidos se vuelve a avisar.
#
# Un grupo que no puede escribir falla en cada ciclo, y a dos segundos por
# ciclo son 1.800 líneas por hora diciendo exactamente lo mismo. El log deja
# de servir: tapa cualquier otra cosa que esté pasando, que es justo lo que se
# necesita mirar cuando algo va mal. Se avisa la primera vez y luego cada N
# intentos, con la cuenta — que es el dato que de verdad falta en la línea
# repetida.
RECORDATORIO_FALLOS = 30

# Modos de captura de un grupo (ver GrupoHistorizacion.__init__).
MODO_MUESTREO = "muestreo"
MODO_CAMBIOS = "cambios"
# Periodo de muestreo por defecto y mínimo. Por debajo de 100 ms el PLC no
# publica más deprisa (publishing interval del servidor OPC UA), así que
# solo saldrían filas repetidas con la misma lectura.
PERIODO_MS_DEFECTO = 1000

# Cada cuánto se vuelve a comprobar que las claves de un grupo existen en el
# catálogo (el PLC puede conectar, o cambiar de programa, en cualquier momento).
RESOLVER_CADA_S = 5.0
# Cuántos tags con problema se listan como mucho en el estado de un grupo, y
# hasta qué tamaño de grupo se mira además si cada tag tiene valor ahora.
TOPE_DIAGNOSTICO = 200
TOPE_DIAGNOSTICO_VALORES = 20_000
PERIODO_MS_MINIMO = 100


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# Para ordenar filas cuya marca no se pudo leer: van al final.
_EPOCA = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _es_tabla_inexistente(exc: Exception) -> bool:
    """«La tabla no existe», lo diga el motor que lo diga."""
    texto = str(exc).lower()
    return ("no such table" in texto or "doesn't exist" in texto
            or "does not exist" in texto or "invalid object name" in texto)


def _texto_error(exc: Exception) -> str:
    """
    El fallo de una lectura, dicho de forma que sirva.

    Una consulta que caduca llega como `TimeoutError`, cuyo texto está
    VACÍO: el mensaje quedaba en «Error leyendo el histórico: » y nada más.
    """
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return ("La base de datos no respondió a tiempo al leer el histórico. "
                "Prueba con un rango más corto; si pasa siempre, revisa que la "
                "tabla tenga su índice por (tag, ts): "
                "docs/TENDENCIAS_HISTORICO.md, «Si va lento».")
    return f"Error leyendo el histórico: {exc}"


def texto_dias(dias: int) -> str:
    """«6 meses» mejor que «186 días», cuando sale redondo."""
    if dias >= 28 and abs(dias - round(dias / 30.5) * 30.5) <= 4:
        meses = int(round(dias / 30.5))
        return "1 mes" if meses == 1 else f"{meses} meses"
    return "1 día" if dias == 1 else f"{dias} días"


def _a_epoca(valor: Any, zona) -> Optional[float]:
    """
    Segundos desde época de lo que devuelve la columna `ts`.

    PostgreSQL da un datetime con zona; SQL Server y MySQL, uno SIN zona que
    está en la hora del almacén; SQLite, texto. Es `a_utc()` sin volver a
    preguntar la zona en cada fila: aquí se convierten decenas de miles.
    """
    if isinstance(valor, datetime):
        if valor.tzinfo is None:
            valor = valor.replace(tzinfo=zona)
        return valor.timestamp()
    dt = a_utc(valor)
    return dt.timestamp() if dt is not None else None


def resumir_min_max(ts: List[float], vs: List[float], desde: float,
                    hasta: float, puntos: int) -> tuple:
    """
    Deja, de una serie ordenada por tiempo, el MÍNIMO y el MÁXIMO de cada
    tramo: como mucho `puntos` puntos, y la línea que sale pasa por los
    mismos extremos que la original.

    Quedarse con «uno de cada N» es más simple y miente: el pico que cae
    entre dos elegidos desaparece. Con mínimo y máximo por tramo, lo que se
    ve a la anchura del gráfico es lo mismo que con todos los puntos.
    """
    n = len(ts)
    if n <= puntos:
        return ts, vs
    tramos = max(1, puntos // 2)
    ancho = (hasta - desde) / tramos if hasta > desde else 0.0

    def tramo_de(t: float) -> int:
        if ancho <= 0:
            return 0
        return max(0, min(tramos - 1, int((t - desde) / ancho)))

    out_t: List[float] = []
    out_v: List[float] = []
    i = 0
    while i < n:
        k = tramo_de(ts[i])
        i_min = i_max = j = i
        while j < n and tramo_de(ts[j]) == k:
            if vs[j] < vs[i_min]:
                i_min = j
            if vs[j] > vs[i_max]:
                i_max = j
            j += 1
        a, b = (i_min, i_max) if i_min <= i_max else (i_max, i_min)
        out_t.append(ts[a])
        out_v.append(vs[a])
        if b != a:
            out_t.append(ts[b])
            out_v.append(vs[b])
        i = j
    return out_t, out_v


class _LectorTendencia:
    """
    Las consultas de UNA petición de tendencia (ver `Historizador.tendencia`).

    Es una clase solo para no pasar ocho argumentos a cada función: el
    driver, la tabla, sus columnas y el rango son los mismos para todas las
    variables de la petición.
    """

    def __init__(self, driver, tabla: str, mapa: Dict[str, str], tipo_tag: str,
                 desde: datetime, hasta: datetime, puntos: int,
                 filas_exactas: int) -> None:
        from app.db.sql_driver import _nombre_seguro, zona_almacen

        self.driver = driver
        self.tabla = _nombre_seguro(tabla)
        self.c_ts = mapa["ts"]
        self.c_tag = mapa["tag"]
        self.c_val = mapa["valor_num"]
        self.marca = driver.marca_texto("tag", tipo_tag)
        self.desde = desde
        self.hasta = hasta
        self.puntos = puntos
        self.filas_exactas = max(filas_exactas, puntos)
        self.zona = zona_almacen()
        self.consultas = 0

    def _ts(self, instante: datetime) -> Any:
        return ts_para_motor(instante, self.driver.motor)

    async def _leer(self, sql: str, parametros: Dict[str, Any]) -> List[tuple]:
        self.consultas += 1
        return await self.driver.leer_crudo(sql, parametros)

    def _puntos(self, filas) -> tuple:
        """(tiempos, valores) de las filas que traen número, por tiempo."""
        pares = []
        for f in filas:
            if f[1] is None:
                continue      # tag de texto: no hay nada que dibujar
            t = _a_epoca(f[0], self.zona)
            if t is None:
                continue
            try:
                pares.append((t, float(f[1])))
            except (TypeError, ValueError):
                continue
        pares.sort(key=lambda p: p[0])
        return [round(p[0], 3) for p in pares], [p[1] for p in pares]

    async def _previo(self, tag: str) -> Optional[float]:
        """El último valor guardado ANTES del rango."""
        sql = self.driver.sql_primeras(
            f"{self.c_ts}, {self.c_val}",
            f"FROM {self.tabla} WHERE {self.c_tag} = {self.marca} "
            f"AND {self.c_ts} < :d ORDER BY {self.c_ts} DESC", 1)
        filas = await self._leer(sql, {"tag": tag, "d": self._ts(self.desde)})
        if not filas or filas[0][1] is None:
            return None
        try:
            return float(filas[0][1])
        except (TypeError, ValueError):
            return None

    async def ultimo(self, tag: str) -> Optional[float]:
        """Cuándo se guardó por última vez esa variable (s), o `None`."""
        sql = self.driver.sql_primeras(
            self.c_ts,
            f"FROM {self.tabla} WHERE {self.c_tag} = {self.marca} "
            f"ORDER BY {self.c_ts} DESC", 1)
        filas = await self._leer(sql, {"tag": tag})
        return _a_epoca(filas[0][0], self.zona) if filas else None

    async def serie(self, tag: str) -> dict:
        rango = {"tag": tag, "d": self._ts(self.desde), "h": self._ts(self.hasta)}
        donde = (f"FROM {self.tabla} WHERE {self.c_tag} = {self.marca} "
                 f"AND {self.c_ts} >= :d AND {self.c_ts} <= :h")
        previo = await self._previo(tag)

        # ¿Cuántas hay? Solo se cuenta hasta el tope: el motor lee esa parte
        # del índice y para. Un COUNT(*) sin tope recorrería el rango entero.
        tope = self.filas_exactas
        interior = self.driver.sql_primeras(self.c_ts, donde, tope + 1)
        cuenta = await self._leer(
            f"SELECT COUNT(*) FROM ({interior}) q", rango)
        n = int(cuenta[0][0]) if cuenta else 0

        salida = {"tag": tag, "previo": previo, "filas": n if n <= tope else None}
        if n == 0:
            salida.update(modo="completo", t=[], v=[])
            return salida

        if n <= tope:
            sql = self.driver.sql_primeras(
                f"{self.c_ts}, {self.c_val}",
                f"{donde} ORDER BY {self.c_ts}", tope + 1)
            ts, vs = self._puntos(await self._leer(sql, rango))
            if len(ts) > self.puntos:
                ts, vs = resumir_min_max(
                    ts, vs, self.desde.timestamp(), self.hasta.timestamp(),
                    self.puntos)
                salida.update(modo="resumido", t=ts, v=vs)
            else:
                salida.update(modo="completo", t=ts, v=vs)
            return salida

        ts, vs = await self._muestrear(tag)
        salida.update(modo="muestreado", t=ts, v=vs)
        return salida

    async def _muestrear(self, tag: str) -> tuple:
        """
        La PRIMERA fila de cada tramo del rango.

        Cada tramo es un `SELECT … TOP 1` acotado por los dos lados, que el
        motor resuelve yendo al índice (tag, ts): una búsqueda, una fila. Se
        mandan de `TRAMOS_POR_CONSULTA` en `TRAMOS_POR_CONSULTA`, unidos con
        `UNION ALL`, para no hacer mil viajes a la base. El texto de la
        consulta es SIEMPRE el mismo (solo cambian los parámetros), así que
        el motor lo planifica una vez y lo reutiliza.
        """
        total = self.puntos
        paso = (self.hasta - self.desde) / total
        # Los bordes de los tramos. El último se pasa un milisegundo del
        # final para que el `<` de arriba incluya la fila de «hasta».
        bordes = [self.desde + paso * i for i in range(total)]
        bordes.append(self.hasta + timedelta(milliseconds=1))

        filas: List[tuple] = []
        k = TRAMOS_POR_CONSULTA
        sql_lleno = self._sql_tramos(k)
        for ini in range(0, total, k):
            cuantos = min(k, total - ini)
            sql = sql_lleno if cuantos == k else self._sql_tramos(cuantos)
            parametros: Dict[str, Any] = {"tag": tag}
            for i in range(cuantos):
                parametros[f"a{i}"] = self._ts(bordes[ini + i])
                parametros[f"b{i}"] = self._ts(bordes[ini + i + 1])
            filas.extend(await self._leer(sql, parametros))
        return self._puntos(filas)

    def _sql_tramos(self, cuantos: int) -> str:
        partes = []
        for i in range(cuantos):
            interior = self.driver.sql_primeras(
                f"{self.c_ts} AS t, {self.c_val} AS v",
                f"FROM {self.tabla} WHERE {self.c_tag} = {self.marca} "
                f"AND {self.c_ts} >= :a{i} AND {self.c_ts} < :b{i} "
                f"ORDER BY {self.c_ts}", 1)
            partes.append(f"SELECT t, v FROM ({interior}) q{i}")
        return " UNION ALL ".join(partes)


class GrupoHistorizacion:
    """
    Un conjunto de tags que se guardan juntos en una tabla.

    Permite tener, por ejemplo, un grupo "proceso" que guarda temperaturas cada
    cambio en la BD del MES, y otro "calidad" con otras variables en otra BD.
    """

    def __init__(
        self,
        grupo_id: str,
        db_id: str,
        tags: List[str],
        tabla: str = "historico_tags",
        nombre: str = "",
        activo: bool = True,
        banda_muerta: float = 0.0,
        intervalo_min_ms: int = 0,
        modo: str = MODO_MUESTREO,
        periodo_ms: int = PERIODO_MS_DEFECTO,
    ) -> None:
        self.grupo_id = grupo_id
        self.db_id = db_id
        # Claves "plc|tag" (el mismo formato que usa el WebSocket).
        self.tags = list(tags)
        # (lista, largo, conjunto, claves de lectura) para `interesa`; ver ahí.
        self._tags_cache: Optional[tuple] = None
        # Claves CONFIGURADAS que no existen tal cual pero sí con otra
        # escritura (espacios dobles o duros, mayúsculas, comillas): clave
        # configurada -> clave que el PLC publica. Y las que no existen de
        # ninguna forma. Lo rellena `Historizador._resolver`; ver ahí.
        self._alias: Dict[str, str] = {}
        self._alias_tags: Dict[str, str] = {}
        self._sin_catalogo: List[str] = []
        # (lista, largo, cuándo) de la última resolución.
        self._resuelto: Optional[tuple] = None
        self.tabla = tabla
        self.nombre = nombre or grupo_id
        self.activo = activo
        # --- Cómo se captura ----------------------------------------------
        # `muestreo` (por defecto): cada `periodo_ms` se guarda el valor
        #   ACTUAL de todos los tags del grupo, cambien o no. Es lo que da un
        #   histórico continuo: una consigna que lleva una hora quieta tiene
        #   una fila por periodo, igual que la temperatura que se mueve.
        # `cambios`: el comportamiento antiguo. Solo cuando el PLC publica un
        #   cambio. Ahorra filas, pero un tag estático se guarda UNA vez (su
        #   valor inicial) y después desaparece del histórico, que es justo
        #   lo que hacía pensar que se perdían datos.
        self.modo = modo if modo in (MODO_MUESTREO, MODO_CAMBIOS) else MODO_MUESTREO
        self.periodo_ms = max(PERIODO_MS_MINIMO, int(periodo_ms or PERIODO_MS_DEFECTO))
        # Cuándo se detuvo por última vez (ISO), para que la vista lo diga.
        self.detenido_en: str = ""
        # --- Válvulas de seguridad (0 = desactivadas) --------------------
        # banda_muerta: ignora cambios numéricos menores que este valor.
        #   Útil si una señal ruidosa genera miles de filas por minuto.
        self.banda_muerta = float(banda_muerta)
        # intervalo_min_ms: descarta muestras del mismo tag si llegan antes de
        #   este tiempo desde la anterior (limita la frecuencia máxima).
        self.intervalo_min_ms = int(intervalo_min_ms)

        # Estado en memoria (no se persiste).
        self.ultimo_valor: Dict[str, Any] = {}
        self.ultimo_ts: Dict[str, float] = {}
        self.filas_escritas: int = 0
        self.filas_descartadas: int = 0
        self.ultimo_error: str = ""
        self.ultima_escritura: str = ""
        # Fallos idénticos seguidos, para no repetir el mismo aviso en el log
        # y para poder decir "lleva 300 intentos" en vez de solo "falló".
        self.fallos_seguidos: int = 0
        self._error_reportado: str = ""
        self._tabla_lista = False
        # Mapa campo->columna real, resuelto al preparar la tabla.
        self._mapa: Dict[str, str] = {}
        # Tipo de la columna `tag` en esa tabla (None = aún no se ha mirado).
        self._tipo_tag: Optional[str] = None

    # ------------------------------------------------------------------ #
    def interesa(self, clave: str) -> bool:
        """True si este grupo guarda ese tag. Lista vacía = TODOS los tags."""
        tags = self.tags
        if not tags:
            return True
        # Esto se pregunta por CADA cambio de CADA tag de la planta, así que
        # buscar en la lista (cientos de comparaciones de texto) pesaba. El
        # conjunto se rehace solo si alguien cambió o reemplazó la lista.
        return clave in self._cache()[2]

    def _cache(self) -> tuple:
        tags = self.tags
        cache = self._tags_cache
        if cache is None or cache[0] is not tags or cache[1] != len(tags):
            # La lista cambió: lo resuelto para la anterior ya no vale.
            cache = (tags, len(tags), frozenset(tags), tags)
            self._tags_cache = cache
            self._alias = {}
            self._alias_tags = {}
            self._sin_catalogo = []
            self._resuelto = None
        return cache

    def claves_de_lectura(self) -> List[str]:
        """
        Las claves con las que hay que PEDIR los valores: las configuradas,
        con las mal escritas sustituidas por la que el PLC publica de verdad.
        """
        return self._cache()[3]

    def nombre_guardado(self, tag: str) -> str:
        """
        El nombre con el que se GUARDAN las filas de `tag` (sin el prefijo
        del PLC): el mismo, salvo que esté configurado con una escritura que
        el PLC no publica; entonces, el que publica de verdad. Lo usan las
        lecturas: quien pide el tag como lo tiene configurado encuentra sus
        filas, que están con el nombre real.
        """
        self._cache()
        return self._alias_tags.get(tag, tag)

    def resolucion_vigente(self, ahora: float, cada_s: float) -> bool:
        r = self._resuelto
        return (r is not None and r[0] is self.tags and r[1] == len(self.tags)
                and ahora - r[2] < cada_s)

    def fijar_resolucion(self, mapa: Dict[str, Optional[str]],
                         ahora: float) -> None:
        """Adopta el resultado de `PlcManager.resolver_claves(self.tags)`."""
        tags = self.tags
        alias: Dict[str, str] = {}
        sin: List[str] = []
        for clave in tags:
            real = mapa.get(clave)
            if real is None:
                sin.append(clave)
            elif real != clave:
                alias[clave] = real
        lectura = [alias.get(c, c) for c in tags] if alias else tags
        self._tags_cache = (tags, len(tags), frozenset(lectura), lectura)
        self._alias = alias
        self._alias_tags = {
            c.split("|", 1)[1]: r.split("|", 1)[1]
            for c, r in alias.items() if "|" in c and "|" in r}
        self._sin_catalogo = sin
        self._resuelto = (tags, len(tags), ahora)

    def debe_guardar(self, clave: str, valor: Any, ahora: float) -> bool:
        """
        Aplica las válvulas de seguridad. Con la configuración por defecto
        (ambas a 0) devuelve siempre True: se guarda cada cambio.
        """
        if self.intervalo_min_ms > 0:
            anterior = self.ultimo_ts.get(clave)
            if anterior is not None:
                if (ahora - anterior) * 1000.0 < self.intervalo_min_ms:
                    return False

        if self.banda_muerta > 0 and isinstance(valor, (int, float)) \
                and not isinstance(valor, bool):
            previo = self.ultimo_valor.get(clave)
            if isinstance(previo, (int, float)) and not isinstance(previo, bool):
                if abs(float(valor) - float(previo)) < self.banda_muerta:
                    return False

        self.ultimo_valor[clave] = valor
        self.ultimo_ts[clave] = ahora
        return True

    def estado(self) -> dict:
        """Estado del grupo, para GET /historian."""
        return {
            "grupo_id": self.grupo_id,
            "nombre": self.nombre,
            "db_id": self.db_id,
            "tabla": self.tabla,
            "activo": self.activo,
            "num_tags": len(self.tags),
            "tags": self.tags,
            "todos_los_tags": not self.tags,
            "banda_muerta": self.banda_muerta,
            "intervalo_min_ms": self.intervalo_min_ms,
            "modo": self.modo,
            "periodo_ms": self.periodo_ms,
            "detenido_en": self.detenido_en,
            "filas_escritas": self.filas_escritas,
            "filas_descartadas": self.filas_descartadas,
            "ultima_escritura": self.ultima_escritura,
            "ultimo_error": self.ultimo_error,
            "fallos_seguidos": self.fallos_seguidos,
        }


class Historizador:
    """Motor que escucha los tags y los vuelca a la BD por lotes."""

    def __init__(
        self,
        db_manager,
        store,
        intervalo_flush_s: float = 2.0,
        max_lote: int = 500,
        plc_manager=None,
    ) -> None:
        self._db = db_manager
        self._store = store
        # De aquí sale el valor ACTUAL de cada tag para el modo `muestreo`
        # (`build_snapshot_message`). Sin él solo funciona el modo `cambios`.
        self._plc = plc_manager
        self.intervalo_flush_s = intervalo_flush_s
        self.max_lote = max_lote

        self.grupos: Dict[str, GrupoHistorizacion] = {}
        # grupo_id -> filas pendientes de escribir
        self._buffer: Dict[str, List[dict]] = {}
        # grupo_id -> tarea que lo muestrea (solo en modo `muestreo`)
        self._muestreadores: Dict[str, asyncio.Task] = {}
        self._tarea: Optional[asyncio.Task] = None
        self._running = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    # ================================================================== #
    # Ciclo de vida
    # ================================================================== #
    async def start(self, connection_manager) -> None:
        """Carga los grupos guardados y se engancha al flujo de tags."""
        self._loop = asyncio.get_running_loop()
        self._running = True

        for d in self._store.grupos_historicos():
            grupo = GrupoHistorizacion(**d)
            self.grupos[grupo.grupo_id] = grupo
            self._buffer[grupo.grupo_id] = []

        connection_manager.registrar_observador(self.on_mensaje)
        self._tarea = asyncio.create_task(self._bucle_flush())
        for grupo in self.grupos.values():
            self._ajustar_muestreo(grupo)
        logger.info("Historizador iniciado con %d grupo(s).", len(self.grupos))

    async def stop(self) -> None:
        """Vuelca lo que quede en el buffer y se detiene."""
        self._running = False
        for grupo_id in list(self._muestreadores):
            self._parar_muestreo(grupo_id)
        if self._tarea is not None:
            self._tarea.cancel()
            try:
                await self._tarea
            except asyncio.CancelledError:
                pass
        await self._volcar_todo()
        logger.info("Historizador detenido.")

    # ================================================================== #
    # Recepción de tags (se llama desde el broadcast: debe ser RÁPIDO)
    # ================================================================== #
    def on_mensaje(self, mensaje: dict) -> None:
        """
        Observador del ConnectionManager. Encola y vuelve: nada de I/O aquí.

        Solo interesan los mensajes de cambio de valor, que son los que traen
        el campo `tag` (los de control -snapshot, status- se ignoran).
        """
        tag = mensaje.get("tag")
        if not tag:
            return

        plc = mensaje.get("plc", "")
        clave = f"{plc}|{tag}"
        valor = mensaje.get("value")
        ahora = self._loop.time() if self._loop else 0.0

        for grupo in self.grupos.values():
            if not grupo.activo or not grupo.interesa(clave):
                continue
            # En modo `muestreo` las filas las pone el muestreador a su ritmo;
            # guardar además cada cambio duplicaría la señal.
            if grupo.modo == MODO_MUESTREO:
                continue
            if not grupo.debe_guardar(clave, valor, ahora):
                grupo.filas_descartadas += 1
                continue
            self._encolar(grupo, self._fila(mensaje, plc, tag, valor))

    def _encolar(self, grupo: GrupoHistorizacion, fila: dict) -> None:
        buf = self._buffer.setdefault(grupo.grupo_id, [])
        if len(buf) >= MAX_BUFFER:
            # Buffer lleno (BD caída): se tira la muestra más antigua.
            buf.pop(0)
            grupo.filas_descartadas += 1
        buf.append(fila)

    # ================================================================== #
    # Muestreo a periodo fijo (modo `muestreo`)
    # ================================================================== #
    def _ajustar_muestreo(self, grupo: GrupoHistorizacion) -> None:
        """
        Arranca o para el muestreador de un grupo según toque: corriendo,
        activo y en modo `muestreo` -> tarea; cualquier otra cosa -> sin tarea.
        Idempotente: se llama al crear, al activar/parar y al arrancar.
        """
        debe = (self._running and grupo.activo
                and grupo.modo == MODO_MUESTREO and self._plc is not None)
        tiene = grupo.grupo_id in self._muestreadores
        if debe and not tiene:
            self._muestreadores[grupo.grupo_id] = asyncio.create_task(
                self._bucle_muestreo(grupo.grupo_id))
        elif not debe and tiene:
            self._parar_muestreo(grupo.grupo_id)
        if grupo.activo and grupo.modo == MODO_MUESTREO and self._plc is None:
            logger.warning("Grupo '%s' en modo muestreo pero el historizador "
                           "no tiene PlcManager: no se muestreará nada.",
                           grupo.grupo_id)

    def _parar_muestreo(self, grupo_id: str) -> None:
        tarea = self._muestreadores.pop(grupo_id, None)
        if tarea is not None:
            tarea.cancel()

    async def _bucle_muestreo(self, grupo_id: str) -> None:
        """
        Una foto del grupo cada `periodo_ms`, alineada al periodo.

        Se mira `self.grupos` en cada vuelta y no se guarda el objeto: si
        alguien vuelve a guardar el grupo (POST /historian) el objeto cambia,
        y este bucle tiene que seguir al nuevo. Y comprueba `activo` en cada
        vuelta: un Stop lo cancela, pero si por lo que sea no llegara la
        cancelación, el bucle se apaga solo en la siguiente vuelta.
        """
        loop = asyncio.get_running_loop()
        siguiente = loop.time()
        try:
            while self._running:
                grupo = self.grupos.get(grupo_id)
                if grupo is None or not grupo.activo or grupo.modo != MODO_MUESTREO:
                    break
                try:
                    self._muestrear(grupo)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Grupo '%s': fallo al muestrear: %s",
                                   grupo_id, exc)
                periodo = grupo.periodo_ms / 1000.0
                siguiente += periodo
                espera = siguiente - loop.time()
                if espera < 0:
                    # Se quedó atrás (BD lenta, máquina ocupada): se realinea
                    # al siguiente periodo en vez de disparar varias seguidas.
                    siguiente = loop.time()
                    espera = 0.0
                await asyncio.sleep(espera)
        except asyncio.CancelledError:
            raise
        finally:
            if self._muestreadores.get(grupo_id) is asyncio.current_task():
                self._muestreadores.pop(grupo_id, None)

    def _muestrear(self, grupo: GrupoHistorizacion) -> int:
        """
        Toma el valor actual de cada tag del grupo y lo encola con la MISMA
        marca de tiempo: la del instante de la muestra, no la del último
        cambio del PLC (si no, las filas de un tag quieto saldrían todas con
        la misma hora y no servirían como serie temporal).

        Un tag sin valor (PLC desconectado, tag que aún no publicó) no genera
        fila: un NULL cada segundo no es un dato, es ruido; cuando el PLC
        vuelva, las muestras vuelven con él.
        """
        if self._plc is None:
            return 0
        # Con lista de tags se piden SOLO esos (lo normal). Armar el snapshot
        # completo de todos los PLC en cada periodo de cada grupo era, con la
        # planta grande simulada, el segundo mayor gasto de CPU del backend.
        # Sin lista ("todos los tags") no queda otra que el snapshot entero.
        directo = getattr(self._plc, "entradas_de", None)
        if grupo.tags and callable(directo):
            # Una clave escrita a mano con un espacio de más no coincide con
            # ningún tag y, sin esto, no guardaba ni una fila sin dar error.
            self._resolver(grupo)
            entradas = directo(grupo.claves_de_lectura())
        else:
            entradas = self._plc.build_snapshot_message().get("tags") or {}
        ts = _ahora_iso()
        n = 0
        for clave, entrada in entradas.items():
            if not grupo.interesa(clave):
                continue
            valor = entrada.get("value")
            if valor is None:
                continue
            plc = entrada.get("plc") or clave.partition("|")[0]
            tag = entrada.get("tag") or clave.partition("|")[2]
            fila = self._fila(entrada, plc, tag, valor)
            fila["ts"] = ts
            self._encolar(grupo, fila)
            n += 1
        return n

    def _resolver(self, grupo: GrupoHistorizacion, forzar: bool = False) -> None:
        """
        Busca, para las claves del grupo que no existen tal cual, el tag que
        el PLC publica de verdad (ver `app/core/claves.py`).

        Se repite cada `RESOLVER_CADA_S` y no una sola vez: el catálogo llega
        cuando el PLC conecta, que puede ser mucho después de arrancar, y
        cambia cuando se carga un programa nuevo. Con las claves bien
        escritas (lo normal) es una búsqueda directa por clave.
        """
        if self._plc is None or not grupo.tags:
            return
        resolver = getattr(self._plc, "resolver_claves", None)
        if not callable(resolver):
            return
        ahora = time.monotonic()
        if not forzar and grupo.resolucion_vigente(ahora, RESOLVER_CADA_S):
            return
        try:
            mapa = resolver(grupo.tags)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Grupo '%s': no se pudieron comprobar los tags: %s",
                           grupo.grupo_id, exc)
            return
        antes = grupo._alias
        grupo.fijar_resolucion(mapa, ahora)
        for clave, real in grupo._alias.items():
            if antes.get(clave) != real:
                logger.info(
                    "Grupo '%s': el tag configurado %r no existe con esa "
                    "escritura; se guarda %r, que es como lo publica el PLC.",
                    grupo.grupo_id, clave, real)

    def diagnostico_tags(self, grupo: GrupoHistorizacion) -> dict:
        """
        Qué tags del grupo NO se están guardando y por qué, para la vista.

          * `tags_corregidos`: escritos distinto a como los publica el PLC
            (se guardan igual, con el nombre real);
          * `tags_sin_publicar`: ningún PLC tiene un tag así;
          * `tags_sin_valor`: existen, pero ahora mismo no hay lectura (PLC
            desconectado o tag que todavía no se ha leído).
        """
        if not grupo.tags:
            return {"tags_corregidos": [], "tags_sin_publicar": [],
                    "tags_sin_valor": [], "num_sin_publicar": 0,
                    "num_sin_valor": 0}
        self._resolver(grupo)
        lectura = grupo.claves_de_lectura()
        sin_publicar = list(grupo._sin_catalogo)
        sin_valor: List[str] = []
        directo = getattr(self._plc, "entradas_de", None) \
            if self._plc is not None else None
        if callable(directo) and len(lectura) <= TOPE_DIAGNOSTICO_VALORES:
            try:
                con_valor = {k for k, e in directo(lectura).items()
                             if e.get("value") is not None}
            except Exception:  # noqa: BLE001
                con_valor = None
            if con_valor is not None:
                fuera = set(sin_publicar)
                sin_valor = [c for c, real in zip(grupo.tags, lectura)
                             if c not in fuera and real not in con_valor]
        return {
            "tags_corregidos": [
                {"configurado": c, "real": r}
                for c, r in list(grupo._alias.items())[:TOPE_DIAGNOSTICO]],
            "tags_sin_publicar": sin_publicar[:TOPE_DIAGNOSTICO],
            "num_sin_publicar": len(sin_publicar),
            "tags_sin_valor": sin_valor[:TOPE_DIAGNOSTICO],
            "num_sin_valor": len(sin_valor),
        }

    @staticmethod
    def _fila(mensaje: dict, plc: str, tag: str, valor: Any) -> dict:
        """
        Convierte un mensaje del WebSocket en una fila del histórico.

        Los booleanos van a `valor_num` como 0/1 para poder graficarlos y
        agregarlos igual que cualquier señal analógica.
        """
        valor_num: Optional[float] = None
        valor_texto: Optional[str] = None

        if isinstance(valor, bool):
            valor_num = 1.0 if valor else 0.0
        elif isinstance(valor, (int, float)):
            valor_num = float(valor)
        elif valor is not None:
            valor_texto = str(valor)[:1000]

        return {
            # Se prefiere la marca del PLC (source_ts): es cuándo ocurrió de
            # verdad, no cuándo lo recibió el backend.
            #
            # Se guarda tal cual (ISO 8601 con offset). La conversión al tipo
            # concreto de cada motor se hace justo antes del INSERT, en
            # `_volcar()`, porque solo allí se sabe qué motor hay detrás.
            "ts": mensaje.get("source_ts") or mensaje.get("timestamp") or _ahora_iso(),
            "plc": plc[:120],
            "tag": tag[:400],
            "valor_num": valor_num,
            "valor_texto": valor_texto,
            "tipo": (mensaje.get("type") or "")[:40],
            # Solo se escribe si la tabla destino tiene la columna (ver _mapa).
            # En Siemens es el Data Block; en Rexroth, el POU.
            "programa": (tag.split(".")[0] if "." in tag else "")[:200],
        }

    # ================================================================== #
    # Volcado por lotes
    # ================================================================== #
    async def _bucle_flush(self) -> None:
        """Vuelca el buffer cada `intervalo_flush_s` mientras el servicio corra."""
        while self._running:
            try:
                await asyncio.sleep(self.intervalo_flush_s)
                # Los grupos por cambios no pasan por el muestreador: sus
                # claves mal escritas se resuelven aquí.
                for grupo in list(self.grupos.values()):
                    if grupo.activo and grupo.modo == MODO_CAMBIOS:
                        self._resolver(grupo)
                await self._volcar_todo()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Error en el bucle de volcado: %s", exc)

    async def _volcar_todo(self) -> None:
        """
        Vuelca lo pendiente de cada grupo.

        Antes se escribía UN lote (`max_lote` filas) por grupo y ciclo: con
        los valores por defecto, 250 filas por segundo como mucho. Un grupo
        que produce más (300 tags muestreados cada segundo ya lo hace) iba
        llenando el buffer hasta el tope y, a partir de ahí, perdía las
        muestras más antiguas sin que la base tuviera ningún problema. Ahora
        se siguen escribiendo lotes mientras queden filas, con dos frenos: se
        para si una escritura falla (se reintenta en el ciclo siguiente, como
        siempre) y no se le dedica más de un intervalo seguido a volcar.
        """
        limite = time.monotonic() + max(self.intervalo_flush_s, 0.5)
        for grupo_id in list(self._buffer.keys()):
            while True:
                escritas = await self._volcar(grupo_id)
                if escritas < self.max_lote:
                    break               # vacío, último lote o escritura fallida
                if not self._buffer.get(grupo_id):
                    break
                if time.monotonic() >= limite:
                    break

    async def _volcar(self, grupo_id: str, todo: bool = False) -> int:
        """
        Escribe las filas pendientes de un grupo en su tabla. Devuelve
        cuántas escribió (0 si falló).

        Si la escritura falla (BD caída), las filas se devuelven al buffer para
        reintentarlas en el siguiente ciclo: no se pierden datos por un corte
        momentáneo de red.

        `todo=True` ignora `max_lote` y escribe TODO lo pendiente de una vez:
        es lo que usa el Stop para que la tabla quede cerrada en el acto.
        """
        grupo = self.grupos.get(grupo_id)
        buf = self._buffer.get(grupo_id)
        if grupo is None or not buf:
            return 0

        corte = len(buf) if todo else self.max_lote
        lote, self._buffer[grupo_id] = buf[:corte], buf[corte:]

        try:
            driver = await self._db._driver_de(grupo.db_id)

            # La tabla NO se crea aquí: debe existir ya, creada con
            # `sql/esquema_hmi_*.sql`. Este servicio escribe datos, no altera
            # la estructura de la base de datos.
            if not grupo._tabla_lista:
                # Se leen las columnas REALES de la tabla destino, porque hay
                # dos válidas con nombres distintos: `historico_tags` (la que
                # crea el propio historizador, columna `plc`) y `plc_prg` (la
                # del esquema del HMI, columna `plc_id` y con `programa`).
                # Sin esto, apuntar el historizador a `plc_prg` fallaría en
                # cada volcado con "Invalid column name 'plc'".
                try:
                    columnas = [c["nombre"]
                                for c in await driver.listar_columnas(grupo.tabla)]
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(
                        f"La tabla '{grupo.tabla}' no existe o no es "
                        f"accesible en la conexión '{grupo.db_id}'. Créala "
                        f"ejecutando sql/esquema_hmi_<motor>.sql en tu base "
                        f"de datos. Detalle: {exc}"
                    ) from exc

                if not columnas:
                    raise RuntimeError(
                        f"La tabla '{grupo.tabla}' no tiene columnas legibles. "
                        f"Comprueba que existe y que el usuario tiene permiso "
                        f"de lectura sobre ella.")

                grupo._mapa = driver.mapa_insert_historico(columnas)
                # Sin la columna del tag no hay nada que escribir.
                faltan = [c for c in ("ts", "tag") if c not in grupo._mapa]
                if faltan:
                    raise RuntimeError(
                        f"La tabla '{grupo.tabla}' no sirve como destino de "
                        f"histórico: le faltan las columnas {', '.join(faltan)}. "
                        f"Usa la tabla `plc_prg` del esquema del HMI.")
                grupo._tabla_lista = True
                logger.info("Tabla '%s' lista en '%s' (columnas: %s).",
                            grupo.tabla, grupo.db_id,
                            ", ".join(grupo._mapa.values()))

            # Normalizar las marcas de tiempo al tipo del motor, en la hora
            # del ALMACÉN (`PLC_HISTORICO_HORA`: la de la planta por defecto).
            # Se convierte aquí y no en el motor: MySQL reinterpretaría el
            # offset de la cadena ISO según el `time_zone` de su sesión.
            # `ts_local` solo se rellena si la tabla la tiene (esquemas
            # nuevos); con `ts` ya en hora local dice lo mismo.
            from app.config.settings import get_settings
            zona = get_settings().zona_horaria()
            for fila in lote:
                if "ts_local" in grupo._mapa:
                    fila["ts_local"] = ts_local_para_motor(fila["ts"], driver.motor, zona)
                fila["ts"] = ts_para_motor(fila["ts"], driver.motor)

            # Ajustar cada fila al mapa: se descartan los campos que la tabla
            # no tenga y se añaden los que espere y no vengan.
            lote_ajustado = [
                {campo: fila.get(campo) for campo in grupo._mapa}
                for fila in lote
            ]
            await driver._ejecutar_interno(
                driver.sql_insert_historico(grupo.tabla, grupo._mapa),
                lote_ajustado,
            )
            grupo.filas_escritas += len(lote)
            grupo.ultima_escritura = _ahora_iso()
            grupo.ultimo_error = ""
            if grupo.fallos_seguidos:
                logger.info("El histórico de '%s' volvió a escribir tras %d "
                            "intento(s) fallido(s).",
                            grupo_id, grupo.fallos_seguidos)
                grupo.fallos_seguidos = 0
                grupo._error_reportado = ""
            return len(lote)

        except Exception as exc:  # noqa: BLE001
            texto = str(exc)
            grupo.ultimo_error = texto
            grupo._tabla_lista = False
            # Devolver el lote al principio del buffer para reintentar.
            pendientes = lote + self._buffer.get(grupo_id, [])
            self._buffer[grupo_id] = pendientes[-MAX_BUFFER:]

            if texto != grupo._error_reportado:
                # Un error NUEVO siempre se cuenta: puede ser otra cosa.
                grupo.fallos_seguidos = 1
                grupo._error_reportado = texto
                logger.warning("No se pudo escribir el histórico de '%s': %s",
                               grupo_id, texto)
            else:
                grupo.fallos_seguidos += 1
                if grupo.fallos_seguidos % RECORDATORIO_FALLOS == 0:
                    logger.warning(
                        "El histórico de '%s' lleva %d intentos fallidos "
                        "seguidos con el mismo error: %s",
                        grupo_id, grupo.fallos_seguidos, texto)
            return 0

    # ================================================================== #
    # Gestión de grupos
    # ================================================================== #
    def alta_grupo(
        self,
        grupo_id: str,
        db_id: str,
        tags: List[str],
        tabla: str = "historico_tags",
        nombre: str = "",
        activo: bool = True,
        banda_muerta: float = 0.0,
        intervalo_min_ms: int = 0,
        modo: str = MODO_MUESTREO,
        periodo_ms: int = PERIODO_MS_DEFECTO,
    ) -> dict:
        """Crea o actualiza un grupo de historización."""
        from app.db.sql_driver import _nombre_seguro

        grupo_id = (grupo_id or "").strip()
        if not grupo_id:
            return {"ok": False, "mensaje": "Indica un identificador (grupo_id)."}
        if db_id not in self._store.conexiones:
            return {"ok": False,
                    "mensaje": f"No existe la conexión '{db_id}'. Créala primero."}
        try:
            tabla = _nombre_seguro(tabla or "historico_tags")
        except ValueError as exc:
            return {"ok": False, "mensaje": str(exc)}

        grupo = GrupoHistorizacion(
            grupo_id=grupo_id, db_id=db_id, tags=tags or [], tabla=tabla,
            nombre=nombre, activo=activo, banda_muerta=banda_muerta,
            intervalo_min_ms=intervalo_min_ms, modo=modo, periodo_ms=periodo_ms,
        )
        # Conservar los contadores si el grupo ya existía.
        anterior = self.grupos.get(grupo_id)
        if anterior is not None:
            grupo.filas_escritas = anterior.filas_escritas
            grupo.filas_descartadas = anterior.filas_descartadas
            grupo.detenido_en = anterior.detenido_en

        self.grupos[grupo_id] = grupo
        self._buffer.setdefault(grupo_id, [])
        self._store.guardar_grupo_historico(self._serializar(grupo))
        self._resolver(grupo, forzar=True)
        # El muestreador sigue al grupo nuevo (lee `self.grupos` en cada
        # vuelta); si cambió el modo o el estado, se arranca o se para aquí.
        self._ajustar_muestreo(grupo)

        logger.info("Grupo de historización '%s' guardado (%d tag(s), tabla %s).",
                    grupo_id, len(grupo.tags), tabla)
        return {"ok": True, "grupo_id": grupo_id, "db_id": db_id, "tabla": tabla,
                "num_tags": len(grupo.tags),
                "mensaje": f"Grupo '{grupo_id}' guardado y "
                           f"{'activo' if activo else 'detenido'}."}

    async def baja_grupo(self, grupo_id: str) -> dict:
        """Vuelca lo pendiente y elimina el grupo (no borra la tabla)."""
        if grupo_id not in self.grupos:
            return {"ok": False, "mensaje": f"No existe el grupo '{grupo_id}'."}
        self._parar_muestreo(grupo_id)
        await self._volcar(grupo_id)
        del self.grupos[grupo_id]
        self._buffer.pop(grupo_id, None)
        self._store.borrar_grupo_historico(grupo_id)
        return {"ok": True, "grupo_id": grupo_id,
                "mensaje": f"Grupo '{grupo_id}' eliminado. "
                           f"Los datos ya guardados NO se borran."}

    def olvidar_columnas(self) -> None:
        """
        Olvida lo que se sabía de las tablas de TODOS los grupos.

        Lo llama la copia de una base a otra cuando el programa cambia de
        base: el `db_id` de los grupos es el mismo, pero detrás hay otro
        motor, y las columnas y sus tipos se miraron en el anterior.
        """
        for grupo in self.grupos.values():
            grupo._tabla_lista = False
            grupo._mapa = {}
            grupo._tipo_tag = None

    def mover_grupos(self, origen: str, destino: str,
                     tablas: Optional[List[str]] = None) -> List[str]:
        """
        Los grupos que guardan en `origen` pasan a guardar en `destino`.

        Lo usa el traspaso del histórico (`traspaso_historico.py`) al
        terminar de copiar. El grupo conserva todo lo demás —sus tags, su
        tabla, si está grabando—; solo cambia la conexión. Lo que tuviera en
        el buffer se escribe ya en la nueva, en su siguiente volcado.

        `tablas` limita el cambio a los grupos cuya tabla se ha copiado: un
        grupo que guarda en una tabla que no existe en el destino se queda
        donde está, que es mejor que empezar a fallar.
        """
        movidos: List[str] = []
        for grupo in self.grupos.values():
            if grupo.db_id != origen:
                continue
            if tablas is not None and grupo.tabla not in tablas:
                continue
            grupo.db_id = destino
            # Las columnas y su tipo se miraron en la base anterior.
            grupo._tabla_lista = False
            grupo._mapa = {}
            grupo._tipo_tag = None
            self._store.guardar_grupo_historico(self._serializar(grupo))
            movidos.append(grupo.grupo_id)
        if movidos:
            logger.info("Grupos del historizador movidos de '%s' a '%s': %s",
                        origen, destino, ", ".join(movidos))
        return movidos

    async def activar(self, grupo_id: str, activo: bool) -> dict:
        """
        Arranca o detiene la captura de un grupo, sin borrarlo.

        AL PARAR, PARA DE VERDAD Y AHORA. Antes `activo = False` solo dejaba
        de ENCOLAR; lo que ya estaba en el buffer seguía escribiéndose a
        razón de un lote por ciclo (2 s), y con una base de datos lenta o un
        buffer grande eso eran filas apareciendo en la tabla durante minutos
        después del Stop. Ahora se cancela el muestreador, se vuelca de golpe
        TODO lo pendiente (sin límite de lote) y se contesta diciendo cuántas
        filas eran. Lo que no se pueda escribir en ese intento se descarta y
        se dice: un Stop que deja filas «para luego» no es un Stop.
        """
        grupo = self.grupos.get(grupo_id)
        if grupo is None:
            return {"ok": False, "mensaje": f"No existe el grupo '{grupo_id}'."}
        grupo.activo = activo
        if activo:
            grupo.detenido_en = ""
            self._store.guardar_grupo_historico(self._serializar(grupo))
            self._ajustar_muestreo(grupo)
            return {"ok": True, "grupo_id": grupo_id, "activo": True,
                    "modo": grupo.modo,
                    "mensaje": f"Grupo '{grupo_id}' activado "
                               f"({'cada ' + str(grupo.periodo_ms) + ' ms' if grupo.modo == MODO_MUESTREO else 'por cambios'})."}

        self._parar_muestreo(grupo_id)
        grupo.detenido_en = _ahora_iso()
        self._store.guardar_grupo_historico(self._serializar(grupo))
        pendientes = len(self._buffer.get(grupo_id) or [])
        escritas = 0
        if pendientes:
            escritas = await self._volcar(grupo_id, todo=True)
            sobrantes = len(self._buffer.get(grupo_id) or [])
            if sobrantes:
                grupo.filas_descartadas += sobrantes
                self._buffer[grupo_id] = []
        return {"ok": True, "grupo_id": grupo_id, "activo": False,
                "pendientes": pendientes, "escritas": escritas,
                "mensaje": f"Grupo '{grupo_id}' detenido. "
                           + (f"{escritas} fila(s) pendientes volcadas; "
                              if pendientes else "Sin filas pendientes; ")
                           + "no se guardará nada más hasta un Start."}

    @staticmethod
    def _serializar(grupo: GrupoHistorizacion) -> dict:
        """Campos que se persisten en disco (sin el estado en memoria)."""
        return {
            "grupo_id": grupo.grupo_id, "db_id": grupo.db_id,
            "tags": grupo.tags, "tabla": grupo.tabla, "nombre": grupo.nombre,
            "activo": grupo.activo, "banda_muerta": grupo.banda_muerta,
            "intervalo_min_ms": grupo.intervalo_min_ms,
            "modo": grupo.modo, "periodo_ms": grupo.periodo_ms,
        }

    def estado(self) -> dict:
        """Estado global, para GET /historian."""
        grupos = []
        for g in self.grupos.values():
            d = g.estado()
            d["en_buffer"] = len(self._buffer.get(g.grupo_id, []))
            try:
                d.update(self.diagnostico_tags(g))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Sin diagnóstico de tags para '%s': %s",
                             g.grupo_id, exc)
            grupos.append(d)
        from app.config.settings import get_settings
        from app.db.sql_driver import zona_almacen

        st = get_settings()
        return {
            # En qué hora están escritas las fechas de la tabla, y cuánto
            # rango se puede pedir de una vez. Lo usa el filtro del gráfico
            # de tendencia para enseñar el rango TAL COMO ESTÁ EN LA TABLA
            # y para avisar antes de pedir un rango que se va a rechazar.
            "zona_planta": str(st.zona_horaria()),
            "zona_tabla": str(zona_almacen()),
            "tendencia_max_dias": int(st.tendencia_max_dias),
            "num_grupos": len(grupos),
            "activos": sum(1 for g in grupos if g["activo"]),
            "filas_escritas_total": sum(g["filas_escritas"] for g in grupos),
            "en_buffer_total": sum(g["en_buffer"] for g in grupos),
            "intervalo_flush_s": self.intervalo_flush_s,
            "grupos": grupos,
        }

    async def flush_ahora(self) -> dict:
        """Fuerza el volcado inmediato (útil para probar desde Swagger)."""
        antes = sum(len(b) for b in self._buffer.values())
        await self._volcar_todo()
        despues = sum(len(b) for b in self._buffer.values())
        return {"ok": True, "escritas": antes - despues, "pendientes": despues,
                "mensaje": f"{antes - despues} fila(s) volcada(s)."}

    # ================================================================== #
    # Lectura del histórico (atajo para los widgets de tendencia)
    # ================================================================== #
    async def leer(
        self,
        grupo_id: str,
        tag: Optional[str] = None,
        desde: Optional[str] = None,
        hasta: Optional[str] = None,
        limite: int = 1000,
        tags: Optional[List[str]] = None,
    ) -> dict:
        """
        Lee el histórico de un grupo sin tener que registrar una consulta.

        Es un atajo para el widget de tendencia: como el esquema de la tabla lo
        controla el backend, se puede generar el SELECT de forma segura (los
        filtros van bindeados; el nombre de tabla se valida por lista blanca).

        `tag` Y `tags` SON EL MISMO FILTRO CON DOS FORMAS
        ------------------------------------------------
        `tag` (uno) es el de siempre y no cambia. `tags` (varios) se añadió
        para la exportación a Excel del widget de tendencia, que necesita
        pedir EXACTAMENTE las series que dibuja.

        Sin él solo había dos caminos, y ninguno servía: mandar un tag —y
        exportar una línea de las cuatro que se ven— o no mandar ninguno —y
        exportar los veinte del grupo, con la mitad de las columnas hablando
        de otra cosa—.

        `tags` va el ÚLTIMO en la firma a propósito: las dos llamadas que ya
        existen pasan los cinco primeros POR POSICIÓN, así que colocarlo en
        medio habría cambiado en silencio el significado de `limite`.

        Si llegan los dos se unen, sin repetir y conservando el orden. Que
        `tag` siga existiendo no es deuda: es el caso frecuente, y un `=` es
        más barato que un `IN` de un solo elemento en cualquier motor.
        """
        grupo = self.grupos.get(grupo_id)
        if grupo is None:
            return {"ok": False, "mensaje": f"No existe el grupo '{grupo_id}'."}

        try:
            driver = await self._db._driver_de(grupo.db_id)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "mensaje": _texto_error(exc)}

        # Los dos filtros se unifican ANTES de tocar el SQL, para que de aquí
        # abajo dé igual por cuál vinieron. Se tiran los vacíos —una serie a
        # medio configurar en el widget llega como cadena vacía, y filtraría
        # por '' en vez de por nada— y los repetidos.
        pedidos: List[str] = [t for t in (tags or []) if t]
        if tag:
            pedidos.append(tag)
        if not pedidos and grupo.tags:
            # SIN FILTRO = LOS TAGS DEL GRUPO, no la tabla entera. Varios
            # grupos comparten tabla (`plc_prg`), y «lo último de la tabla»
            # obliga al motor a ordenarla completa por fecha: con cientos de
            # millones de filas no vuelve. Con los tags del grupo, cada uno
            # se lee por su índice.
            # Con el nombre que PUBLICA el PLC, que es con el que están
            # guardadas las filas (ver `_resolver`).
            self._resolver(grupo)
            pedidos = [c.split("|", 1)[1] if "|" in c else c
                       for c in grupo.claves_de_lectura()]
        elif pedidos:
            self._resolver(grupo)
        vistos = set()
        filtro: List[str] = []
        # Quien pide un tag tal como lo tiene configurado (con otro espacio,
        # otras mayúsculas…) recibe sus filas, y con el nombre que pidió.
        como_se_pidio: Dict[str, str] = {}
        for t in pedidos:
            real = grupo.nombre_guardado(t)
            if real != t:
                como_se_pidio.setdefault(real, t)
            if real not in vistos:
                vistos.add(real)
                filtro.append(real)
        if not tag and not tags:
            como_se_pidio = {}
        recortado = len(filtro) > MAX_TAGS_FILTRO
        filtro = filtro[:MAX_TAGS_FILTRO]

        # Los filtros de fecha se normalizan con la MISMA función que se usa al
        # escribir. Sin esto, en SQLite (donde `ts` es TEXT y la comparación es
        # lexicográfica) un filtro '2026-07-30T10:00' nunca casaría con un valor
        # guardado como '2026-07-30 10:00:00.000+00:00': el separador 'T' es
        # mayor que el espacio y el WHERE descartaría TODAS las filas.
        condiciones = []
        parametros: Dict[str, Any] = {}
        if desde:
            convertido = ts_para_motor(desde, driver.motor)
            if convertido is None:
                return {"ok": False,
                        "mensaje": f"Fecha 'desde' no válida: '{desde}'. "
                                   f"Usa ISO 8601, ej. 2026-07-30T10:00:00."}
            condiciones.append("ts >= :desde")
            parametros["desde"] = convertido
        if hasta:
            convertido = ts_para_motor(hasta, driver.motor)
            if convertido is None:
                return {"ok": False,
                        "mensaje": f"Fecha 'hasta' no válida: '{hasta}'. "
                                   f"Usa ISO 8601, ej. 2026-07-30T23:59:59."}
            condiciones.append("ts <= :hasta")
            parametros["hasta"] = convertido

        # Las columnas se resuelven contra la tabla REAL, por el mismo motivo
        # que en la escritura: `historico_tags` usa `plc` y `plc_prg` usa
        # `plc_id`. Se emite siempre un alias `plc` para que el consumidor
        # (widget de tendencia, exportación a Excel) reciba el mismo formato
        # venga de la tabla que venga.
        mapa, tipo_tag = await self._esquema_de(grupo, driver)

        seleccion = []
        for campo in ("ts", "plc", "tag", "valor_num", "valor_texto", "tipo"):
            columna = mapa.get(campo)
            if columna is None:
                continue
            seleccion.append(columna if columna == campo
                             else f"{columna} AS {campo}")

        # EL LÍMITE VA DENTRO DEL SQL (`TOP` / `LIMIT`), y se pide UNA
        # CONSULTA POR TAG.
        #
        # Antes era un solo `SELECT … ORDER BY ts DESC` y el recorte lo hacía
        # el driver al recoger las filas. El motor no sabía que solo se
        # querían mil: planificaba para devolverlas todas, y con una tabla
        # grande eso es recorrerla y ordenarla entera — los diez minutos de
        # «Consultando el histórico…» de la prueba de planta.
        #
        # Y por tag porque el índice es (tag, ts): de UN tag, sus filas ya
        # están ordenadas por fecha y «las mil últimas» es ir al final del
        # índice y leer mil. De varios tags a la vez ese orden no existe.
        # Las consultas se juntan aquí y se vuelve a cortar al límite, así
        # que el resultado es el mismo que antes: lo más reciente primero.
        tope = max(1, min(int(limite), 10000))
        tabla = grupo.tabla
        marca = driver.marca_texto("tag", tipo_tag)

        def sql_de(con_tag: bool) -> str:
            conds = ([f"tag = {marca}"] if con_tag else []) + condiciones
            where = (" WHERE " + " AND ".join(conds)) if conds else ""
            return driver.sql_primeras(
                ", ".join(seleccion),
                f"FROM {tabla}{where} ORDER BY ts DESC", tope + 1)

        try:
            if not filtro:
                resultados = [await driver.query(sql_de(False), parametros, tope)]
            else:
                limite_bd = asyncio.Semaphore(LECTURAS_A_LA_VEZ)

                async def de_un_tag(nombre: str):
                    async with limite_bd:
                        return await driver.query(
                            sql_de(True), {**parametros, "tag": nombre}, tope)

                resultados = list(await asyncio.gather(
                    *[de_un_tag(t) for t in filtro]))
        except Exception as exc:  # noqa: BLE001
            # Caso normal al empezar: la tabla aún no existe porque todavía no
            # se ha escrito nada. Se devuelve vacío en vez de un error feo,
            # así el widget pinta "sin datos" y no un mensaje de SQL.
            if _es_tabla_inexistente(exc):
                return {
                    "ok": True, "grupo_id": grupo_id, "tabla": grupo.tabla,
                    "columnas": ["ts", "plc", "tag", "valor_num",
                                 "valor_texto", "tipo"],
                    "filas": [], "num_filas": 0, "truncado": False, "ms": 0.0,
                    "mensaje": "Todavía no hay datos historizados en este grupo.",
                }
            return {"ok": False, "mensaje": _texto_error(exc)}

        if len(resultados) == 1:
            resultado = resultados[0].to_dict()
        else:
            filas = [f for r in resultados for f in r.filas]
            # `ts` ya viene como texto ISO; se ordena por el INSTANTE, no por
            # el texto, para no depender de que todas traigan el mismo offset.
            filas.sort(key=lambda f: (a_utc(f.get("ts")) or _EPOCA),
                       reverse=True)
            resultado = {
                "columnas": resultados[0].columnas,
                "filas": filas[:tope],
                "num_filas": min(len(filas), tope),
                "truncado": len(filas) > tope
                or any(r.truncado for r in resultados),
                "ms": round(sum(r.ms for r in resultados), 3),
            }

        salida = {"ok": True, "grupo_id": grupo_id, "tabla": grupo.tabla}
        # Por qué tags se filtró: lo pinta la hoja «Información» del Excel, y
        # sirve para explicar un resultado corto sin abrir el log.
        salida["tags_filtrados"] = list(filtro)
        if recortado:
            salida["aviso"] = (
                f"Se pidieron más de {MAX_TAGS_FILTRO} variables; se usaron "
                f"las {MAX_TAGS_FILTRO} primeras.")
        salida.update(resultado)
        if como_se_pidio:
            for fila in salida.get("filas") or []:
                if isinstance(fila, dict):
                    pedido = como_se_pidio.get(fila.get("tag"))
                    if pedido is not None:
                        fila["tag"] = pedido
        self._añadir_hora_local(salida)
        return salida

    async def _esquema_de(self, grupo: GrupoHistorizacion, driver) -> tuple:
        """
        (mapa campo→columna, tipo de la columna `tag`) de la tabla del grupo.

        Se mira una vez y se guarda en el grupo. El tipo de `tag` hace falta
        para comparar contra él sin estropear el índice en SQL Server (ver
        `SqlDriver.marca_texto`).
        """
        if not grupo._mapa or grupo._tipo_tag is None:
            try:
                columnas = await driver.listar_columnas(grupo.tabla)
            except Exception:  # noqa: BLE001
                columnas = []
            if not grupo._mapa:
                grupo._mapa = driver.mapa_insert_historico(
                    [c["nombre"] for c in columnas])
            col_tag = grupo._mapa.get("tag", "tag").lower()
            grupo._tipo_tag = next(
                (c.get("tipo", "") for c in columnas
                 if c["nombre"].lower() == col_tag), "")
        return grupo._mapa, grupo._tipo_tag or ""

    # ================================================================== #
    # Tendencia: lo que un gráfico necesita de un rango, tenga la tabla
    # mil filas o mil millones
    # ================================================================== #
    async def tendencia(
        self,
        grupo_id: str,
        tags: List[str],
        desde: str,
        hasta: str,
        puntos: int = 1000,
    ) -> dict:
        """
        Las series de un gráfico de tendencia entre dos instantes.

        EL PROBLEMA
        -----------
        Un gráfico tiene mil o dos mil píxeles de ancho. La tabla, guardando
        cada segundo, tiene 86.400 filas por variable y día: un mes son dos
        millones y medio, y seis meses, quince. Traerlas para dibujar mil
        puntos no tiene sentido; y pedir «las mil últimas» (lo que se hacía)
        enseña solo el final del rango.

        LO QUE SE HACE, POR CADA VARIABLE
        ---------------------------------
        Se mira cuántas filas hay en el rango, sin pasar de un tope (es una
        lectura del índice, que se corta sola), y según salga:

          * `completo`    caben en los puntos pedidos: van TODAS, tal cual.
          * `resumido`    hay más, pero pocas (hasta `tendencia_filas_exactas`):
                          se leen todas y se dejan el mínimo y el máximo de
                          cada tramo. El gráfico pasa por los mismos picos y
                          valles que pasaría con todos los puntos.
          * `muestreado`  hay muchísimas: se parte el rango en tantos tramos
                          como puntos y de cada tramo se trae su PRIMERA fila
                          — una búsqueda por índice por tramo. Cuesta lo mismo
                          con un mes que con seis, y con un millón de filas
                          que con mil millones. A cambio, lo que dure menos
                          que un tramo puede no verse: para eso se acorta el
                          rango, y entonces sale `resumido` o `completo`.

        Además, de cada variable se trae su último valor ANTERIOR al rango
        (`previo`), para que la línea empiece en el borde izquierdo y no en
        su primer registro.

        Todo son lecturas acotadas: ninguna consulta recorre la tabla, y el
        tiempo no depende de lo que haya guardado fuera del rango.
        """
        from app.config.settings import get_settings

        st = get_settings()
        inicio = time.perf_counter()
        grupo = self.grupos.get(grupo_id)
        if grupo is None:
            return {"ok": False, "mensaje": f"No existe el grupo '{grupo_id}'."}

        d = a_utc(desde)
        h = a_utc(hasta)
        if d is None or h is None:
            return {"ok": False,
                    "mensaje": "Hacen falta las dos fechas del rango, en "
                               "ISO 8601 (ej. 2026-07-30T10:00:00Z)."}
        if h <= d:
            return {"ok": False,
                    "mensaje": "El inicio del rango tiene que ser anterior "
                               "al final."}
        max_dias = int(st.tendencia_max_dias)
        if (h - d).total_seconds() > max_dias * 86400 + 60:
            return {"ok": False, "codigo": "rango_excesivo",
                    "max_dias": max_dias,
                    "mensaje": f"El rango máximo es de {texto_dias(max_dias)}. "
                               f"Acorta el rango y vuelve a filtrar."}

        puntos = max(50, min(int(puntos or 1000), 10000))
        vistos = set()
        pedidos: List[str] = []
        for t in tags or []:
            if t and t not in vistos:
                vistos.add(t)
                pedidos.append(t)
        pedidos = pedidos[:MAX_TAGS_FILTRO]

        base = {
            "ok": True, "grupo_id": grupo_id, "tabla": grupo.tabla,
            "desde": d.isoformat().replace("+00:00", "Z"),
            "hasta": h.isoformat().replace("+00:00", "Z"),
            "puntos": puntos, "max_dias": max_dias, "series": [],
        }
        if not pedidos:
            base["ms"] = 0.0
            return base

        try:
            driver = await self._db._driver_de(grupo.db_id)
            mapa, tipo_tag = await self._esquema_de(grupo, driver)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "mensaje": _texto_error(exc)}
        if "valor_num" not in mapa or "ts" not in mapa or "tag" not in mapa:
            return {"ok": False,
                    "mensaje": f"La tabla '{grupo.tabla}' no tiene las "
                               f"columnas de un histórico (ts, tag, valor_num)."}

        lector = _LectorTendencia(
            driver, grupo.tabla, mapa, tipo_tag, d, h, puntos,
            int(st.tendencia_filas_exactas))
        turno = asyncio.Semaphore(LECTURAS_A_LA_VEZ)

        # Las filas están con el nombre que publica el PLC; la serie vuelve
        # con el nombre que se pidió, que es por el que la busca el gráfico.
        self._resolver(grupo)
        reales = [grupo.nombre_guardado(t) for t in pedidos]

        async def una(nombre: str, real: str) -> dict:
            async with turno:
                serie = await lector.serie(real)
            if real != nombre and isinstance(serie, dict):
                serie = {**serie, "tag": nombre}
            return serie

        try:
            series = list(await asyncio.gather(
                *[una(t, r) for t, r in zip(pedidos, reales)]))
            # NADA EN TODO EL RANGO: se dice dónde SÍ hay datos de cada
            # variable (su último registro), que es lo que distingue «el
            # historizador no la guarda» de «está guardada en otra fecha».
            if not any(s["t"] for s in series):
                ultimos = await asyncio.gather(
                    *[lector.ultimo(r) for r in reales])
                for s, u in zip(series, ultimos):
                    s["ultimo"] = u
        except Exception as exc:  # noqa: BLE001
            if _es_tabla_inexistente(exc):
                base["series"] = [
                    {"tag": t, "modo": "completo", "t": [], "v": [],
                     "previo": None, "filas": 0, "ultimo": None}
                    for t in pedidos]
                base["mensaje"] = "Todavía no hay datos historizados en este grupo."
                base["ms"] = 0.0
                return base
            logger.warning("Tendencia de '%s': %s", grupo_id, exc)
            return {"ok": False, "mensaje": _texto_error(exc)}

        base["series"] = series
        base["consultas"] = lector.consultas
        base["ms"] = round((time.perf_counter() - inicio) * 1000.0, 1)
        return base

    # ------------------------------------------------------------------ #
    # Zona horaria de visualización
    # ------------------------------------------------------------------ #
    def _añadir_hora_local(self, salida: dict) -> None:
        """
        Añade `ts_local` a cada fila, convertido a la zona de `PLC_TIMEZONE`.

        `ts` se deja intacto y normalizado a UTC con 'Z' final, para que quede
        explícito en qué zona está: el problema clásico es una marca sin zona
        que cada quien interpreta como quiere.

        Los datos NO se tocan en la base: la conversión es solo de presentación.
        """
        from app.config.settings import get_settings

        zona = get_settings().zona_horaria()
        filas = salida.get("filas") or []
        for fila in filas:
            dt = a_utc(fila.get("ts"))
            if dt is None:
                fila["ts_local"] = None
                continue
            fila["ts"] = dt.isoformat().replace("+00:00", "Z")
            fila["ts_local"] = dt.astimezone(zona).isoformat()

        if filas and "ts_local" not in (salida.get("columnas") or []):
            salida.setdefault("columnas", []).append("ts_local")
        salida["timezone"] = str(zona)
