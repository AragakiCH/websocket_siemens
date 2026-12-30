# -*- coding: utf-8 -*-
"""
Motor de alarmas: lo que convierte una REGLA en un EVENTO.

QUÉ FALTABA
-----------
`alarmas_def` guardaba desde hace tiempo qué vigilar ("si DB1.temperatura pasa
de 80, es un Error y dice «Temperatura alta»") y `alarmas` tenía sitio para lo
que pasó. Entre las dos no había nadie: ningún proceso leía los valores del
PLC, los comparaba con las reglas y escribía la fila. Este módulo es ese nadie.

POR QUÉ EN EL BACKEND Y NO EN EL NAVEGADOR
------------------------------------------
Evaluar en el frontend habría sido mucho más corto: los valores ya llegan al
navegador por WebSocket. Y habría estado mal por tres motivos, en orden de
gravedad:

  1. Una alarma que solo salta cuando alguien está mirando NO es una alarma.
     El turno de noche cierra el navegador y el reactor se calienta sin que
     quede constancia de nada.
  2. Con tres PCs abiertos, los tres escribirían el mismo evento: el
     histórico tendría cada alarma por triplicado y "cuántas veces saltó" ya
     no se podría responder.
  3. El reloj del evento sería el del PC del operador, no el del servidor.

Aquí hay UN evaluador, en el mismo proceso que ya recibe los valores, y su
salida es la única versión de la verdad.

DE DÓNDE SALEN LOS VALORES
--------------------------
De `ConnectionManager.registrar_observador()`, el mismo gancho que usan el
historizador y el grabador. No abre una segunda sesión OPC UA ni añade una
sola lectura al PLC: se cuelga del flujo que ya existe.

El contrato de ese gancho es estricto y conviene repetirlo: el callback es
SÍNCRONO y se ejecuta dentro del bucle de difusión. Si bloquea, retrasa a
todos los clientes conectados. Por eso `on_mensaje()` aquí solo compara
números en memoria y encola; escribir en la base y difundir lo hace
`_bucle()`, en su propia tarea.

LA MÁQUINA DE ESTADOS
---------------------
Un evento de `alarmas` recorre como mucho tres estados:

    (la regla se cumple)  ─────────────► activa
    (el operador la reconoce) ─────────► reconocida
    (el valor vuelve a lo normal) ─────► normalizada

Las dos últimas transiciones son INDEPENDIENTES y pueden llegar en cualquier
orden. Eso lleva a la parte que más se equivoca la gente al implementar esto:

    UNA ALARMA QUE SE NORMALIZA SOLA NO DESAPARECE.

Si la temperatura sube, dispara y baja mientras nadie mira, el evento se
normaliza pero sigue PENDIENTE hasta que alguien lo reconozca. Es el
comportamiento de TIA y de cualquier HMI serio, y el motivo es evidente en
cuanto se piensa en el turno siguiente: si las alarmas transitorias se
borraran solas, la información de que hubo un problema se perdería justo en
el caso en el que nadie lo vio.

Por eso «pendiente» NO es `estado != 'normalizada'`, sino:

    ts_reconocimiento IS NULL

y `estado` guarda la última transición, que es otra pregunta distinta.

RECONOCER PUEDE MANDAR UN RESET A LA MÁQUINA
-------------------------------------------
En muchas plantas una falla ENCLAVA: la máquina se para, un contacto se
queda cerrado y no vuelve a arrancar hasta que alguien lo desenclava. En el
SCADA de antes eso lo hacía el propio «reconocer»: no era solo darse por
enterado, también mandaba el reset.

Aquí es `tag_reconocimiento` (el «HMI acknowledgment tag» de TIA): si la
regla lo tiene, al reconocer su alarma el servidor ESCRIBE en ese tag. Sin
tag, reconocer sigue siendo lo de siempre.

QUÉ escribe lo elige cada regla (desde la 1.7.0; ver `reset_alarma.py`):

  · PULSO —1 y, pasado `alarmas_pulso_reset_ms`, 0—, que es lo que hace un
    pulsador de reset. Es lo que hace una regla que no dice nada.
  · PONER A 1 o PONER A 0, y ahí se queda.
  · INVERTIR: lo lee y escribe lo contrario.

Y si el tag es un ENTERO puede llevar una MÁSCARA: la acción toca solo esos
bits y deja los demás como estén.

Decisiones que conviene saber:

  1. PRIMERO SE ESCRIBE, DESPUÉS SE RECONOCE. Si el reset no se puede mandar
     (el PLC no contesta, el tag no existe, no está habilitado para
     escritura, quien pulsa no tiene permiso de escritura), la alarma NO se
     reconoce y se dice por qué. Al revés quedaría «reconocida» con la
     máquina enclavada y sin ningún botón ya con el que mandar el reset.
  2. ESCRIBE COMO CUALQUIER OTRA ESCRITURA: por `PlcManager.escribir_tags`,
     con su lista blanca, su conversión de tipos y su auditoría. Aquí no hay
     un camino aparte hacia el PLC (ver `usar_escritor`).
  3. UN RESET, UNA VEZ. «Reconocer todas» con veinte alarmas que comparten
     el reset de la línea manda un pulso, no veinte. «El mismo reset» es el
     mismo tag con la misma acción y la misma máscara: veinte alarmas que
     INVIERTEN el mismo bit lo invierten una vez, no veinte.
  4. LA ÚLTIMA ORDEN MANDA. Si un tag está en mitad de un pulso y llega un
     «poner a 1» sobre los mismos bits, el 0 del pulso ya no se manda.

QUÉ NO HACE (todavía)
---------------------
  · Alarmas de comunicación ("se perdió el PLC"). La tabla las contempla
    (`tipo='comunicacion'`) y el sitio natural es `PlcManager`, no aquí.
  · Reconocimiento DESDE el PLC (que un pulsador de campo reconozca la
    alarma en el HMI). `bit_reconocimiento` sigue sin uso.
  · Retardo de activación (un valor que pasa el límite medio segundo). La
    banda muerta cubre el caso frecuente (oscilación en el límite); un
    retardo temporal es otra cosa y no hay columna para él.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from app.core.reset_alarma import (
    ETIQUETAS,
    ErrorDeReset,
    Operacion,
    Reset,
    escribir_mascara,
    separar as separar_reset,
)

logger = logging.getLogger("alarm_engine")

#: Con qué se escribe en el PLC: `await escritor(clave, operacion, usuario)`.
Escritor = Callable[[str, Operacion, str], Awaitable[None]]


# ====================================================================== #
# Constantes
# ====================================================================== #

#: Clase de TIA -> severidad numérica de la tabla `alarmas` (1 = más grave).
#: La tabla guarda un número porque ordenar y filtrar por gravedad con texto
#: obligaría a un CASE en cada consulta; la clase se conserva igualmente en
#: `alarmas_def`, así que no se pierde nada.
SEVERIDAD_DE_CLASE: Dict[str, int] = {
    "Critical": 1,
    "Error": 2,
    "Warning": 3,
    "Maintenance": 4,
    "Information": 5,
}
SEVERIDAD_POR_DEFECTO = 3

#: Cada cuánto se vuelca la cola de eventos a la base de datos.
#:
#: Corto a propósito, y mucho más que el del historizador (que agrupa miles de
#: muestras): una alarma que tarda dos segundos en aparecer en pantalla es una
#: alarma que llega tarde. Lo que se agrupa aquí no es volumen, es solo evitar
#: una transacción por evento cuando saltan quince a la vez.
INTERVALO_VOLCADO_S = 0.5

#: Tope de eventos en cola. Si la base está caída se descartan los más
#: ANTIGUOS: ante un desbordamiento, lo último que pasó importa más que lo
#: primero, porque es lo que describe la situación actual de la planta.
MAX_COLA = 2000

#: Cada cuánto se releen las reglas de `alarmas_def` por si alguien las editó.
#:
#: Hay recarga inmediata por API (`POST /alarmas/recargar`, que llama el
#: editor al guardar), así que esto es solo la red de seguridad para cuando
#: la regla se cambió desde otro sitio: SSMS, otra instancia, un script.
INTERVALO_RECARGA_S = 60.0

#: Filas de `alarmas_def` por lectura (el tope por página del CRUD) y tope
#: total de cordura. Ver `MotorAlarmas._leer_reglas()`.
PAGINA_REGLAS = 500
MAX_REGLAS = 20000

#: Pendientes (alarmas sin reconocer) por lectura: el tope por página del
#: CRUD. Ver `MotorAlarmas._leer_pendientes()`.
PAGINA_PENDIENTES = 500

#: Cuántas pendientes viajan como mucho en UNA lista (las más recientes).
#:
#: No es el límite de antes. Hasta la 1.6.3 se leían los últimos 200 EVENTOS,
#: reconocidos o no, y de ahí se sacaban las pendientes: una alarma sin
#: reconocer con 200 eventos más nuevos encima dejaba de verse, y nadie se
#: enteraba. Ahora se le pide a la base lo que está sin reconocer, tenga la
#: antigüedad que tenga, y esto es solo un tope de cordura para que una
#: planta con decenas de miles sin reconocer no tumbe el servidor ni el
#: navegador en cada recarga. Si se llega, la respuesta lo DICE (`truncado`),
#: y el total, el reparto por gravedad y la peor se siguen calculando sobre
#: todas, no sobre las que caben.
MAX_PENDIENTES = 5000

#: Lo que dura el pulso de reset si no se configura otra cosa. Un segundo:
#: de sobra para cualquier ciclo de PLC, y lo que tarda en soltarse un
#: pulsador de verdad.
PULSO_RESET_MS = 1000


class ErrorReconocimiento(Exception):
    """
    No se pudo reconocer la alarma, y `codigo` dice de qué tipo es el
    motivo (es el código HTTP con el que contesta la API):

      403  quien pulsa no tiene permiso para escribir en el PLC
      409  el reset no se pudo mandar (PLC sin conexión, tag que no existe
           o no está habilitado, el PLC lo rechazó…)
    """

    def __init__(self, mensaje: str, codigo: int = 409) -> None:
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.codigo = codigo


def _ahora() -> str:
    """Instante actual en ISO 8601 con offset UTC explícito."""
    return datetime.now(timezone.utc).isoformat()


def _instante(ts: Any) -> float:
    """
    Una marca de tiempo de la tabla `alarmas`, como número para ORDENAR.

    No se ordena por el texto: la misma columna vuelve como
    `2026-12-23T10:59:07+00:00` o como `2026-12-23T10:59:07.250000+00:00`
    según tenga o no fracción de segundo (y con espacio en vez de `T` en
    algún motor), y comparar eso letra a letra acierta solo a veces. Lo que
    no se puede leer vale 0 y se queda al final de la lista.
    """
    if isinstance(ts, datetime):
        dt = ts
    else:
        texto = str(ts or "").strip()
        if not texto:
            return 0.0
        if texto.endswith(("Z", "z")):
            texto = texto[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(texto)
        except ValueError:
            return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _numero(valor: Any, si_falta: int) -> int:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return si_falta


def ordenar_pendientes(filas: List[dict]) -> List[dict]:
    """
    Las pendientes en el orden en que se enseñan: LA MÁS RECIENTE PRIMERO.

    Hasta la 1.6.2 iban por gravedad y, dentro de cada una, la más antigua
    arriba. En planta casi todas las alarmas son de la misma clase, así que
    lo que se veía era la lista entera al revés: la de hace tres días en la
    primera fila y la que acababa de saltar al fondo, fuera de la pantalla.
    Se pidió como en el histórico: lo último que pasó, arriba.

    La gravedad no se pierde: cada fila lleva su clase y su color, y la peor
    sigue saliendo aparte (`mas_grave`). Dos alarmas del mismo instante
    —varias saltan con la misma lectura del PLC— se desempatan por el id del
    evento, para que no bailen de sitio entre una recarga y la siguiente.
    """
    return sorted(
        filas,
        key=lambda f: (_instante(f.get("ts_activacion")), _numero(f.get("id"), 0)),
        reverse=True,
    )


def mas_grave(filas: List[dict]) -> Optional[dict]:
    """
    La peor de las pendientes: la más grave y, a igual gravedad, la que lleva
    más tiempo esperando. Es la que resume la situación en una sola línea, y
    ya no se puede tomar la primera de la lista porque la lista va por fecha.
    """
    if not filas:
        return None
    return min(
        filas,
        key=lambda f: (_numero(f.get("severidad"), 9) or 9,
                       _instante(f.get("ts_activacion")),
                       _numero(f.get("id"), 0)),
    )


def contar_por_severidad(filas: List[dict]) -> Dict[str, int]:
    """Cuántas hay de cada gravedad: `{"1": 2, "3": 7}`. Sin dato cuenta como 3."""
    out: Dict[str, int] = {}
    for f in filas:
        k = str(f.get("severidad") or 3)
        out[k] = out.get(k, 0) + 1
    return out


# ====================================================================== #
# Una regla en memoria
# ====================================================================== #
@dataclass
class Regla:
    """
    Una fila de `alarmas_def` preparada para evaluarse muy rápido.

    Se guarda como objeto y no como diccionario porque `on_mensaje()` corre
    dentro del bucle de difusión y se ejecuta una vez por cada valor que llega
    de cada PLC: con veinte reglas y cincuenta tags a 100 ms son mil
    comparaciones por segundo. Los atributos de un dataclass se resuelven sin
    hashing; `fila["comparador"]` no.
    """
    id: int
    nombre: str
    texto: str
    clase: str
    tag: str                      # "<plc>|<tag>", tal cual está en la columna
    comparador: str               # bit | !bit | > | >= | < | <= | == | !=
    bit_disparo: int
    valor_limite: Optional[float]
    banda_muerta: float
    area: Optional[str]
    activo: bool
    #: Tag en el que se escribe el RESET al reconocer la alarma
    #: (`"<plc>|<tag>"`, ya sin sufijos). Vacío = reconocer no escribe nada.
    tag_reconocimiento: str = ""
    #: Qué se escribe ahí: pulso | poner_1 | poner_0 | invertir.
    accion_reset: str = "pulso"
    #: Bits que toca (solo si el tag es un entero). None = el tag entero.
    mascara_reset: Optional[int] = None
    #: Si lo guardado en la columna no se entiende, por qué. Una regla así
    #: NO se puede reconocer hasta arreglarla: reconocerla sin mandar el
    #: reset que alguien configuró sería peor que decirlo.
    reset_invalido: str = ""

    @property
    def reset(self) -> Optional[Reset]:
        """Lo que manda al reconocer, o None si no manda nada."""
        if not self.tag_reconocimiento:
            return None
        return Reset(self.tag_reconocimiento, self.accion_reset,
                     self.mascara_reset)

    #: Si la condición se cumplía en la evaluación anterior. Es lo que
    #: convierte una comparación en un FLANCO: sin esta memoria, un valor que
    #: sigue por encima del límite generaría un evento nuevo cada 100 ms.
    disparada: bool = False

    #: id del evento abierto en `alarmas`, si lo hay. Sirve para cerrarlo (o
    #: para no abrir un segundo) cuando la regla sigue disparada.
    evento_id: Optional[int] = None

    @property
    def severidad(self) -> int:
        return SEVERIDAD_DE_CLASE.get(self.clase, SEVERIDAD_POR_DEFECTO)


# ====================================================================== #
# Evaluación
# ====================================================================== #
def _a_numero(valor: Any) -> Optional[float]:
    """
    El valor del tag como número, o None si no se puede comparar.

    Los booleanos cuentan como 0/1 para que un `== 1` sobre un Bool funcione
    igual que sobre un Int: al operador le da lo mismo el tipo OPC, y el que
    configura la alarma no tiene por qué saberlo.
    """
    if isinstance(valor, bool):
        return 1.0 if valor else 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    if isinstance(valor, str):
        try:
            return float(valor.strip())
        except ValueError:
            return None
    return None


def _bit(valor: Any, indice: int) -> Optional[bool]:
    """
    El bit `indice` del valor, para las alarmas discretas de TIA.

    UN BOOL ES UN BIT, Y NO TIENE POSICIONES QUE ELEGIR. Por eso `indice` no
    cuenta para él: vigilar un Bool no obliga a configurar nada más, y el
    editor ni siquiera deja tocar el bit cuando el tag es un Bool.

    Antes sí contaba, y un Bool con `bit_disparo` distinto de 0 daba siempre
    False: la alarma parecía configurada y no saltaba nunca. Con «Bit
    inactivo» habría sido peor —siempre True, una alarma encendida para
    siempre—, así que las reglas guardadas de antes con un bit que no era el
    0 quedan cubiertas aquí, sin tener que corregirlas una a una.
    """
    if isinstance(valor, bool):
        return valor
    if indice < 0:
        return None                 # un bit negativo no existe: no se decide
    if isinstance(valor, int):
        return bool((valor >> indice) & 1)
    if isinstance(valor, float) and valor.is_integer():
        return bool((int(valor) >> indice) & 1)
    return None


def evaluar(regla: Regla, valor: Any) -> Optional[bool]:
    """
    ¿Se cumple la condición de la regla con este valor?

    Devuelve None cuando NO SE PUEDE SABER: el tag trae texto y la regla
    compara números, o el límite está sin configurar. Es distinto de False, y
    la diferencia importa — un `None` deja el estado como estaba, mientras que
    un `False` normalizaría una alarma que quizá sigue activa. Ante la duda,
    no se toca nada.

    LA BANDA MUERTA SOLO SE APLICA PARA APAGAR
    ------------------------------------------
    Es histéresis, no tolerancia. Con `> 80` y banda 2:

        · para DISPARAR hace falta pasar de 80
        · para NORMALIZAR hay que bajar de 78

    Aplicarla también al disparar retrasaría la alarma (no saltaría hasta 82),
    que es justo lo contrario de lo que se quiere. Sin ella, un valor
    oscilando entre 79.9 y 80.1 genera cientos de eventos por minuto y llena
    el histórico de ruido hasta hacerlo inútil.
    """
    if regla.comparador in ("bit", "!bit"):
        b = _bit(valor, regla.bit_disparo)
        if b is None:
            return None  # el valor no es entero ni booleano
        # «Bit inactivo» es la misma lectura, al revés: salta cuando el bit
        # está a 0 y se normaliza cuando vuelve a 1. Es la alarma de «falta
        # la señal»: el permisivo que se cae, la marcha que no llega.
        return b if regla.comparador == "bit" else (not b)

    n = _a_numero(valor)
    if n is None or regla.valor_limite is None:
        return None

    limite = float(regla.valor_limite)
    banda = abs(float(regla.banda_muerta or 0.0))
    c = regla.comparador

    # Umbral efectivo: mientras la alarma está disparada, el límite se
    # desplaza en contra para exigir un retorno claro.
    if regla.disparada and banda:
        if c in (">", ">="):
            limite -= banda
        elif c in ("<", "<="):
            limite += banda

    if c == ">":
        return n > limite
    if c == ">=":
        return n >= limite
    if c == "<":
        return n < limite
    if c == "<=":
        return n <= limite
    if c == "==":
        # La igualdad con banda muerta se lee como "dentro de ±banda". Con
        # números en coma flotante un `==` exacto no se cumple casi nunca:
        # un Real que vale 80 llega como 79.99999.
        return abs(n - limite) <= (banda or 1e-9)
    if c == "!=":
        return abs(n - limite) > (banda or 1e-9)
    return None


# ====================================================================== #
# El motor
# ====================================================================== #
@dataclass
class _Pendiente:
    """Un cambio de estado esperando a escribirse en la base."""
    #: "abrir" | "normalizar" · los dos flancos que detecta `on_mensaje()`.
    #: "cerrar" · la regla se dejó de vigilar con un evento abierto; ver
    #: `_cerrar_lo_que_ya_no_se_vigila()`. Lleva en `datos` el evento y la
    #: regla tal como era, porque para entonces puede no existir ya.
    accion: str
    regla_id: int
    ts: str
    datos: Dict[str, Any] = field(default_factory=dict)


class MotorAlarmas:
    """
    Evalúa las reglas contra el flujo de tags y mantiene el estado en memoria.

    El estado vive en RAM y se persiste en `alarmas`. Al arrancar se releen
    los eventos abiertos para no duplicarlos tras un reinicio: sin eso,
    reiniciar el servicio con una alarma activa crearía un segundo evento y el
    primero se quedaría abierto para siempre.
    """

    def __init__(self, crud_manager, settings) -> None:
        self._crud = crud_manager
        self._settings = settings
        self._manager = None                       # ConnectionManager

        self.reglas: Dict[int, Regla] = {}
        #: Índice tag -> reglas. Es lo que hace que `on_mensaje()` no recorra
        #: la lista entera por cada valor: con 200 reglas y 5 que miran ese
        #: tag, se evalúan 5.
        self._por_tag: Dict[str, List[Regla]] = {}

        self._cola: List[_Pendiente] = []
        self._tarea: Optional[asyncio.Task] = None
        self._running = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        # ---- Reset al reconocer -----------------------------------------
        #: Con qué se escribe en el PLC: `await escritor(clave, operacion,
        #: usuario)`, que lanza si no pudo. Lo pone `main.py`; sin él, una
        #: alarma con tag de reset no se puede reconocer (y se dice).
        self._escritor: Optional[Escritor] = None
        #: Lo que dura el pulso. 0 = no se devuelve a 0: lo baja el PLC.
        self.pulso_reset_ms: int = max(0, int(getattr(
            settings, "alarmas_pulso_reset_ms", PULSO_RESET_MS) or 0))
        #: Pulsos en curso: (tag, máscara) -> (cuándo toca bajarlo, quién lo
        #: mandó). Va por máscara porque dos pulsos sobre bits distintos del
        #: mismo entero son dos pulsos, cada uno con su 0.
        self._pulsos: Dict[Tuple[str, Optional[int]], Tuple[float, str]] = {}
        self._tareas_pulso: Dict[
            Tuple[str, Optional[int]], asyncio.Task] = {}
        self.resets_enviados = 0

        #: En qué base están las alarmas. None = la de por defecto del CRUD.
        self.db_id: Optional[str] = getattr(settings, "alarmas_db_id", "") or None

        # Diagnóstico, para `GET /alarmas/estado`.
        self.eventos_abiertos = 0
        self.eventos_cerrados = 0
        self.ultimo_error = ""
        self.ultima_recarga = ""
        self.valores_vistos = 0

    # ------------------------------------------------------------------ #
    # Arranque y parada
    # ------------------------------------------------------------------ #
    async def start(self, connection_manager) -> None:
        self._manager = connection_manager
        self._loop = asyncio.get_running_loop()
        self._running = True

        # Se intenta cargar, pero un fallo NO impide arrancar: la base puede
        # estar caída y el servicio tiene que levantar igual. El bucle
        # reintenta cada `INTERVALO_RECARGA_S`.
        try:
            await self.recargar()
        except Exception as exc:  # noqa: BLE001
            self.ultimo_error = str(exc)
            logger.warning("No se pudieron cargar las reglas de alarma al "
                           "arrancar (se reintentará): %s", exc)

        connection_manager.registrar_observador(self.on_mensaje)
        self._tarea = asyncio.create_task(self._bucle())
        logger.info("Motor de alarmas iniciado (%d regla(s) activa(s)).",
                    sum(1 for r in self.reglas.values() if r.activo))

    async def stop(self) -> None:
        self._running = False
        if self._manager is not None:
            self._manager.quitar_observador(self.on_mensaje)
        if self._tarea is not None:
            self._tarea.cancel()
            try:
                await self._tarea
            except asyncio.CancelledError:
                pass
        # Un último volcado: los eventos encolados en el último medio segundo
        # se perderían al apagar, y son justo los del momento del apagado.
        await self._volcar()
        # Y ningún reset se queda a 1 porque el servicio se apague a mitad
        # de un pulso.
        await self._soltar_pulsos()
        logger.info("Motor de alarmas detenido.")

    # ------------------------------------------------------------------ #
    # Carga de reglas
    # ------------------------------------------------------------------ #
    async def recargar(self) -> dict:
        """
        Relee `alarmas_def` y reconstruye el índice, CONSERVANDO el estado.

        Lo importante está en la última parte: si una alarma está disparada y
        alguien edita su texto, el evento abierto sigue siéndolo. Recargar sin
        conservar `disparada`/`evento_id` cerraría en falso todas las alarmas
        activas cada vez que alguien toca el editor.

        Lo contrario también importa: una regla que se ELIMINA o se SILENCIA
        con su alarma activa deja de vigilarse, así que nadie normalizaría
        nunca ese evento. Se cierra aquí; ver
        `_cerrar_lo_que_ya_no_se_vigila()`.
        """
        filas = await self._leer_reglas()
        antes = {r.id: r for r in self.reglas.values()}

        nuevas: Dict[int, Regla] = {}
        for fila in filas:
            try:
                rid = int(fila["id"])
            except (KeyError, TypeError, ValueError):
                continue
            # En la papelera. Para el motor es como si no existiera: no se
            # carga, no se evalúa y no cuenta en el diagnóstico. La fila sigue
            # en la tabla para poder restaurarla desde el editor.
            if fila.get("eliminado_en"):
                continue
            tag = (fila.get("tag") or "").strip()
            en_columna = str(fila.get("tag_reconocimiento") or "").strip()
            reset: Optional[Reset] = None
            reset_invalido = ""
            try:
                reset = separar_reset(en_columna)
            except ErrorDeReset as exc:
                reset_invalido = str(exc)
                logger.warning("La alarma %s tiene mal puesto el reset "
                               "(«%s»): %s", rid, en_columna, exc)
            regla = Regla(
                id=rid,
                nombre=str(fila.get("nombre") or f"Alarma_{rid}"),
                texto=str(fila.get("texto") or ""),
                clase=str(fila.get("clase") or "Error"),
                tag=tag,
                comparador=str(fila.get("comparador") or "bit"),
                bit_disparo=int(fila.get("bit_disparo") or 0),
                valor_limite=(None if fila.get("valor_limite") is None
                              else float(fila["valor_limite"])),
                banda_muerta=float(fila.get("banda_muerta") or 0.0),
                area=fila.get("area"),
                activo=bool(fila.get("activo", 1)),
                tag_reconocimiento=(reset.clave if reset is not None
                                    else en_columna),
                accion_reset=reset.accion if reset is not None else "pulso",
                mascara_reset=reset.mascara if reset is not None else None,
                reset_invalido=reset_invalido,
            )
            viejo = antes.get(rid)
            if viejo is not None:
                regla.disparada = viejo.disparada
                regla.evento_id = viejo.evento_id
            nuevas[rid] = regla

        self._cerrar_lo_que_ya_no_se_vigila(antes, nuevas)

        self.reglas = nuevas
        self._reindexar()
        self.ultima_recarga = _ahora()

        # Reconciliar con lo que hay en la base: eventos abiertos de un
        # arranque anterior. Solo la primera vez (cuando no había nada en
        # memoria), porque en caliente la memoria es más fiable que la tabla.
        if not antes:
            await self._adoptar_eventos_abiertos()

        activas = sum(1 for r in nuevas.values() if r.activo)
        logger.info("Reglas de alarma recargadas: %d (%d activas, %d con tag).",
                    len(nuevas), activas,
                    sum(1 for r in nuevas.values() if r.tag))
        # Las reglas se leyeron: la base responde. Un error de ANTES (el
        # típico: «no hay base dada de alta», al arrancar el servicio antes
        # de configurarla) ya no describe nada, y la ventana de Alarmas lo
        # seguía enseñando en rojo hasta que saltaba la primera alarma. Si
        # el fallo era al ESCRIBIR y sigue ahí, `_volcar()` lo vuelve a
        # apuntar en medio segundo.
        self.ultimo_error = ""
        return {"reglas": len(nuevas), "activas": activas}

    async def _leer_reglas(self) -> List[dict]:
        """
        Todas las filas de `alarmas_def`, página a página.

        El CRUD corta cada lectura en 500 filas. Antes se pedía una sola
        página, así que la regla 501 no se cargaba, sin avisar. Ahora además
        la tabla guarda las eliminadas (la papelera), que ocupan sitio en esa
        cuenta sin ser reglas: con una sola página, una papelera llena
        acabaría dejando fuera reglas que sí están en uso.
        """
        filas: List[dict] = []
        offset = 0
        while True:
            datos = await self._crud.listar(
                "alarmas_def", db_id=self.db_id, orden="id",
                descendente=False, limite=PAGINA_REGLAS, offset=offset,
            )
            lote = datos.get("filas", [])
            filas.extend(lote)
            if len(lote) < PAGINA_REGLAS or len(filas) >= MAX_REGLAS:
                break
            offset += len(lote)
        return filas

    def _cerrar_lo_que_ya_no_se_vigila(
        self, antes: Dict[int, Regla], nuevas: Dict[int, Regla]
    ) -> None:
        """
        Encola el cierre de los eventos cuyas reglas dejan de vigilarse.

        Una regla deja de vigilarse cuando se ELIMINA (ya no viene en la
        lectura), cuando se SILENCIA (`activo = 0`) o cuando se queda sin
        tag. Si en ese momento tenía una alarma activa, el evento se quedaría
        en «Activa» PARA SIEMPRE: quien lo normaliza es el valor del tag al
        volver a la normalidad, y ese valor ya no lo mira nadie. En la
        pantalla de alarmas sería una fila roja que no se va nunca, de una
        regla que ya ni existe.

        Se cierra como normalizado y con la hora de ahora. No es que la
        condición haya dejado de cumplirse: es que se ha dejado de mirar, y
        cuándo pasó eso es el único dato cierto que hay. El evento NO se da
        por reconocido — si nadie lo había visto sigue pendiente, como
        cualquier otra alarma que nadie vio.

        Solo ENCOLA. Escribir lo hace `_volcar()`, que ya sabe reintentar si
        la base no responde; hacerlo aquí dejaría el evento abierto para
        siempre al primer fallo, porque la regla ya no estaría en memoria
        para volver a intentarlo.
        """
        ts = _ahora()
        for rid, vieja in antes.items():
            nueva = nuevas.get(rid)
            if nueva is not None and nueva.activo and nueva.tag:
                continue                    # se sigue vigilando: nada que cerrar
            if nueva is not None:
                # Silenciada o sin tag: la regla sigue existiendo, pero el día
                # que vuelva a vigilarse empieza de cero. Si conservara
                # `disparada`, al reactivarla con la condición cumpliéndose
                # no abriría evento: no habría flanco que detectar.
                nueva.disparada = False
                nueva.evento_id = None
            if vieja.evento_id is None:
                continue
            self._encolar(_Pendiente(
                "cerrar", rid, ts,
                {"evento_id": vieja.evento_id, "regla": vieja},
            ))

    def _reindexar(self) -> None:
        idx: Dict[str, List[Regla]] = {}
        for r in self.reglas.values():
            if not r.activo or not r.tag:
                continue
            idx.setdefault(r.tag, []).append(r)
        self._por_tag = idx

    async def _adoptar_eventos_abiertos(self) -> None:
        """
        Recupera los eventos que quedaron abiertos antes de un reinicio.

        Sin esto, reiniciar con una alarma activa deja el evento anterior
        colgado (nunca se normaliza) y crea uno nuevo al primer valor: el
        histórico acaba con una alarma abierta por reinicio.

        Se marca la regla como `disparada = True` A PROPÓSITO, aunque todavía
        no se haya recibido ningún valor: si la condición ya no se cumple, el
        primer valor que llegue la normalizará limpiamente. Al revés —asumir
        que está apagada— el evento viejo no se cerraría nunca.
        """
        try:
            datos = await self._crud.listar(
                "alarmas", db_id=self.db_id,
                filtros={"estado": "activa"},
                orden="id", descendente=True, limite=500,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudieron releer los eventos abiertos: %s", exc)
            return

        adoptados = 0
        for fila in datos.get("filas", []):
            rid = fila.get("alarma_def_id")
            if rid is None:
                continue
            regla = self.reglas.get(int(rid))
            if regla is None or regla.evento_id is not None:
                continue
            regla.evento_id = int(fila["id"])
            regla.disparada = True
            adoptados += 1
        if adoptados:
            logger.info("Se adoptaron %d evento(s) de alarma abiertos de "
                        "antes del reinicio.", adoptados)

    # ------------------------------------------------------------------ #
    # Recepción de valores  ·  SÍNCRONO Y RÁPIDO
    # ------------------------------------------------------------------ #
    def on_mensaje(self, mensaje: dict) -> None:
        """
        Observador del ConnectionManager: evalúa y encola. Nada de I/O.

        Corre dentro del bucle de difusión, así que aquí no se puede escribir
        en la base ni esperar a nada. Lo único que hace es comparar números y
        apuntar el flanco en una lista.
        """
        tag = mensaje.get("tag")
        if not tag:
            return                      # snapshot, status… no traen valor
        reglas = self._por_tag.get(f"{mensaje.get('plc', '')}|{tag}")
        if not reglas:
            return

        self.valores_vistos += 1
        valor = mensaje.get("value")
        # La marca del PLC, no la del backend: es cuándo ocurrió de verdad.
        ts = mensaje.get("source_ts") or mensaje.get("timestamp") or _ahora()

        for regla in reglas:
            resultado = evaluar(regla, valor)
            if resultado is None:
                continue                # no se puede decidir: no se toca nada
            if resultado and not regla.disparada:
                regla.disparada = True
                self._encolar(_Pendiente(
                    "abrir", regla.id, ts,
                    {"valor": _a_numero(valor)},
                ))
            elif not resultado and regla.disparada:
                regla.disparada = False
                self._encolar(_Pendiente(
                    "normalizar", regla.id, ts,
                    {"valor": _a_numero(valor)},
                ))

    def _encolar(self, p: _Pendiente) -> None:
        if len(self._cola) >= MAX_COLA:
            self._cola.pop(0)
        self._cola.append(p)

    # ------------------------------------------------------------------ #
    # Volcado y difusión
    # ------------------------------------------------------------------ #
    async def _bucle(self) -> None:
        ciclos = 0
        while self._running:
            try:
                await asyncio.sleep(INTERVALO_VOLCADO_S)
                await self._volcar()
                ciclos += 1
                # Red de seguridad por si las reglas cambiaron fuera de la
                # aplicación. El editor llama a `recargar()` al guardar, así
                # que en el uso normal esto no llega a notarse.
                if ciclos * INTERVALO_VOLCADO_S >= INTERVALO_RECARGA_S:
                    ciclos = 0
                    try:
                        await self.recargar()
                    except Exception as exc:  # noqa: BLE001
                        self.ultimo_error = str(exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.ultimo_error = str(exc)
                logger.warning("Error en el bucle del motor de alarmas: %s", exc)

    async def _volcar(self) -> None:
        """
        Escribe los cambios encolados y avisa a los clientes.

        Si la escritura falla, el pendiente se devuelve a la cola: una base
        caída no debe perder alarmas. El estado en memoria (`disparada`) ya
        cambió, así que el flanco no se vuelve a detectar — es justo lo que se
        quiere: el evento se escribirá tarde, pero una sola vez.
        """
        if not self._cola:
            return
        lote, self._cola = self._cola, []

        for i, p in enumerate(lote):
            if p.accion == "cerrar":
                # El cierre trae la regla consigo: se cierra justamente
                # porque ya no se vigila, y puede no estar ya en memoria.
                regla = p.datos.get("regla")
            else:
                regla = self.reglas.get(p.regla_id)
            if regla is None:
                continue                # la regla se borró mientras tanto
            try:
                if p.accion == "cerrar":
                    await self._cerrar(regla, p)
                elif p.accion == "abrir":
                    # Se silenció (o se quedó sin tag) entre el flanco y este
                    # volcado: abrir ahora un evento que nadie va a poder
                    # normalizar sería crear justo la fila colgada que
                    # `_cerrar_lo_que_ya_no_se_vigila()` existe para evitar.
                    if regla.activo and regla.tag:
                        await self._abrir(regla, p)
                else:
                    await self._normalizar(regla, p)
                self.ultimo_error = ""
            except Exception as exc:  # noqa: BLE001
                self.ultimo_error = str(exc)
                logger.warning("No se pudo registrar el evento de la alarma "
                               "'%s': %s", regla.nombre, exc)
                # Se corta el lote: si la base no responde, los siguientes
                # van a fallar igual y cada intento cuesta un timeout. Vuelven
                # a la cola EL QUE FALLÓ Y LOS QUE VENÍAN DETRÁS, en su orden
                # y por delante de lo que haya llegado mientras tanto. (Antes
                # solo volvía el que falló: el resto del lote se perdía, y
                # con él las alarmas que saltaron en ese mismo medio segundo.)
                self._cola = lote[i:] + self._cola
                break

    async def _abrir(self, regla: Regla, p: _Pendiente) -> None:
        """Crea la fila del evento y la difunde."""
        if regla.evento_id is not None:
            return                      # ya había uno abierto: no se duplica

        fila = {
            "alarma_def_id": regla.id,
            "tipo": "proceso",
            "area": regla.area,
            "severidad": regla.severidad,
            "mensaje": regla.texto or regla.nombre,
            "tag": regla.tag,
            "valor_disparo": p.datos.get("valor"),
            "estado": "activa",
            "ts_activacion": p.ts,
        }
        # `usuario_id` se deja fuera a propósito: no lo dispara una persona.
        # `CrudManager._sellar_autor()` con usuario_id=None quita cualquier
        # valor que viniera, así que la columna queda en NULL, que es la
        # verdad — y no atribuida a quien resultara estar conectado.
        res = await self._crud.crear("alarmas", fila, db_id=self.db_id)
        regla.evento_id = int(res.get("id") or 0) or None
        self.eventos_abiertos += 1

        logger.info("ALARMA [%s] %s · %s = %s",
                    regla.clase, regla.nombre, regla.tag,
                    p.datos.get("valor"))
        await self._difundir("alarma.activada", regla, p.ts,
                             valor=p.datos.get("valor"))
        self._tras_escribir(regla, abierto=regla.evento_id)

    def _tras_escribir(self, regla: Regla, abierto: Optional[int] = None,
                       cerrado: Optional[int] = None) -> None:
        """
        Pone de acuerdo la memoria con lo que se acaba de escribir, por si
        hubo una recarga MIENTRAS se escribía.

        `recargar()` sustituye los objetos `Regla` por otros nuevos y les
        copia el estado. Si eso ocurre durante el `await` de la escritura, el
        `evento_id` recién obtenido queda apuntado en el objeto VIEJO, que ya
        nadie mira:

          · al abrir, la regla nueva no sabría que tiene un evento, y al
            normalizarse no lo cerraría: una fila «Activa» para siempre;
          · al normalizar, la regla nueva seguiría creyendo que lo tiene
            abierto, y el siguiente disparo no crearía evento.

        No es un caso raro: el editor pide una recarga en cada guardado, y
        basta con editar una alarma mientras otra está saltando.

        Y si entretanto la regla se eliminó o se silenció, el evento que se
        acaba de abrir ya no lo va a normalizar nadie: se encola su cierre.
        """
        actual = self.reglas.get(regla.id)
        if actual is regla:
            return                      # no hubo recarga: nada que ajustar
        if cerrado is not None:
            if actual is not None and actual.evento_id == cerrado:
                actual.evento_id = None
            return
        if abierto is None:
            return
        if actual is not None and actual.activo and actual.tag:
            if actual.evento_id is None:
                actual.evento_id = abierto
            return
        self._encolar(_Pendiente(
            "cerrar", regla.id, _ahora(),
            {"evento_id": abierto, "regla": regla},
        ))

    async def _normalizar(self, regla: Regla, p: _Pendiente) -> None:
        """
        Marca el evento como normalizado. NO lo cierra para el operador.

        Ver la nota de la cabecera: mientras no esté reconocido sigue
        pendiente, y por eso el evento que se difunde lleva `pendiente`.
        """
        if regla.evento_id is None:
            return
        await self._crud.actualizar(
            "alarmas", regla.evento_id,
            {"estado": "normalizada", "ts_normalizacion": p.ts},
            db_id=self.db_id,
        )
        evento_id = regla.evento_id
        regla.evento_id = None
        self.eventos_cerrados += 1
        self._tras_escribir(regla, cerrado=evento_id)

        logger.info("NORMALIZADA %s · %s = %s",
                    regla.nombre, regla.tag, p.datos.get("valor"))
        await self._difundir("alarma.normalizada", regla, p.ts,
                             valor=p.datos.get("valor"), evento_id=evento_id)

    async def _cerrar(self, regla: Regla, p: _Pendiente) -> None:
        """
        Cierra el evento de una regla que se ha dejado de vigilar.

        Es la misma escritura que `_normalizar()`, con dos diferencias: la
        regla llega dentro del pendiente (puede no existir ya), y un evento
        que no está NO es un fallo —alguien borró esa fila del histórico—:
        no hay nada que cerrar, y reintentarlo dejaría la cola atascada
        detrás de él para siempre.
        """
        evento_id = p.datos.get("evento_id")
        if evento_id is None:
            return
        try:
            fila = (await self._crud.obtener(
                "alarmas", evento_id, db_id=self.db_id)).get("fila") or {}
            # Ya estaba normalizado (lo cerró el propio valor del tag justo
            # antes): no se le pisa la hora ni se le cambia el estado.
            if fila.get("ts_normalizacion"):
                return
            await self._crud.actualizar(
                "alarmas", evento_id,
                {"estado": "normalizada", "ts_normalizacion": p.ts},
                db_id=self.db_id,
            )
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "codigo", None) == 404:
                return
            raise
        self.eventos_cerrados += 1

        logger.info("CERRADA %s · la regla se eliminó o se silenció con la "
                    "alarma activa.", regla.nombre)
        await self._difundir("alarma.normalizada", regla, p.ts,
                             evento_id=evento_id)

    async def _difundir(self, tipo: str, regla: Regla, ts: str,
                        valor: Any = None,
                        evento_id: Optional[int] = None) -> None:
        """
        Avisa a los clientes por el WebSocket que ya tienen abierto.

        Se manda el evento COMPLETO, no un "algo cambió, vuelve a preguntar":
        con veinte alarmas saltando a la vez, veinte clientes pidiendo la
        lista entera son cuatrocientas consultas contra la base en un segundo.
        """
        if self._manager is None:
            return
        try:
            await self._manager.broadcast({
                "type": tipo,
                "alarma": {
                    "id": evento_id if evento_id is not None else regla.evento_id,
                    "def_id": regla.id,
                    "nombre": regla.nombre,
                    "mensaje": regla.texto or regla.nombre,
                    "clase": regla.clase,
                    "severidad": regla.severidad,
                    "area": regla.area,
                    "tag": regla.tag,
                    "valor": valor,
                    "ts": ts,
                },
            })
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo difundir el evento de alarma: %s", exc)

    # ------------------------------------------------------------------ #
    # Consultas y acciones desde la API
    # ------------------------------------------------------------------ #
    async def _leer_pendientes(
            self, tope: Optional[int]) -> Tuple[List[dict], int]:
        """
        Las alarmas SIN RECONOCER, leídas de la base tramo a tramo, y cuántas
        hay en total: `(filas, total)`. `tope` = cuántas como mucho (las más
        recientes); `None` = todas.

        El filtro va en la consulta (`ts_reconocimiento IS NULL`). Antes se
        pedían los últimos 200 eventos de cualquier estado y se descartaban
        aquí los reconocidos: con 200 eventos más nuevos encima, una alarma
        que nadie había reconocido desaparecía de la lista.

        Se lee por `id` hacia atrás y no por fecha con `offset`: el id no se
        repite, así que cada tramo pide «las siguientes por debajo de la
        última que tengo» y no importa que entre un tramo y otro salte una
        alarma nueva o alguien reconozca otra. El id crece en el orden en
        que se guardan los eventos, que es el de `ts_activacion` (la pone el
        servidor al guardar); el orden definitivo lo da `ordenar_pendientes`.
        """
        filas: List[dict] = []
        total = -1
        ultimo: Optional[int] = None
        while True:
            cuantas = PAGINA_PENDIENTES
            if tope is not None:
                cuantas = min(cuantas, tope - len(filas))
                if cuantas <= 0:
                    break
            datos = await self._crud.listar(
                "alarmas", db_id=self.db_id,
                nulos=["ts_reconocimiento"],
                orden="id", descendente=True,
                limite=cuantas, id_menor_que=ultimo,
            )
            lote = datos.get("filas", [])
            if ultimo is None:
                # Solo el primer tramo cuenta TODAS: los siguientes llevan
                # el «por debajo de este id».
                total = _numero(datos.get("total"), -1)
            filas.extend(lote)
            if len(lote) < cuantas or 0 <= total <= len(filas):
                break                   # ya están todas: ni un tramo más
            siguiente = _numero(lote[-1].get("id"), -1)
            if siguiente < 0 or (ultimo is not None and siguiente >= ultimo):
                break                   # sin id fiable no se puede seguir
            ultimo = siguiente
        # Si la cuenta falló (-1) o se quedó corta porque saltó alguna
        # mientras se leía, lo leído manda.
        return filas, max(total, len(filas))

    async def pendientes(self, limite: Optional[int] = None) -> List[dict]:
        """
        Lo que el operador tiene que ver: sin reconocer, la más reciente
        primero (ver `ordenar_pendientes`). TODAS, por antiguas que sean,
        hasta `limite` (por defecto `MAX_PENDIENTES`).

        Es una consulta a la BASE y no al estado en memoria, y la diferencia
        es la que hace que esto funcione: en memoria solo están las alarmas
        que siguen disparadas AHORA. Una que saltó de madrugada y se normalizó
        sola no estaría, y es exactamente la que hay que enseñarle al del
        turno de mañana.
        """
        return (await self.resumen_pendientes(limite))["alarmas"]

    async def resumen_pendientes(self, limite: Optional[int] = None) -> dict:
        """
        Las pendientes y lo que las resume, que es lo que contesta
        `GET /alarmas/pendientes`:

          alarmas        la lista, la más reciente primero
          total          cuántas hay sin reconocer EN LA BASE
          truncado       True si la lista no las trae todas (hay más de
                         `limite`); faltan las más antiguas
          por_severidad  cuántas de cada gravedad
          peor           la más grave y, a igual gravedad, la más antigua

        `total`, `por_severidad` y `peor` hablan SIEMPRE de todas las
        pendientes, quepan o no en la lista. El número de la campana y su
        color salen de ahí: una crítica de hace un mes sin reconocer tiene
        que seguir pintándola de rojo aunque haya miles más nuevas.
        """
        tope = MAX_PENDIENTES if limite is None else max(
            1, min(int(limite), MAX_PENDIENTES))
        leidas, total = await self._leer_pendientes(tope)
        filas = ordenar_pendientes(leidas)
        truncado = total > len(filas)
        if not truncado:
            por_severidad = contar_por_severidad(filas)
            peor = mas_grave(filas)
        else:
            por_severidad, peor = await self._resumen_de_todas()
        return {"alarmas": filas, "total": total, "truncado": truncado,
                "por_severidad": por_severidad, "peor": peor}

    async def _resumen_de_todas(self) -> Tuple[Dict[str, int], Optional[dict]]:
        """
        El reparto por gravedad y la peor, preguntados a la base: para cuando
        hay más pendientes de las que se leen. Dos consultas pequeñas, haya
        las que haya.
        """
        cuentas = await self._crud.contar_por(
            "alarmas", "severidad", db_id=self.db_id,
            nulos=["ts_reconocimiento"],
        )
        por_severidad: Dict[str, int] = {}
        for clave, n in cuentas.items():
            if n <= 0:
                continue
            k = str(_numero(clave, 0) or 3)
            por_severidad[k] = por_severidad.get(k, 0) + n
        # La más grave es el número más bajo (1 = Critical); de esa gravedad,
        # la que lleva más tiempo esperando. Igual que `mas_grave`.
        graves = sorted(_numero(c, 0) for c in cuentas
                        if cuentas[c] > 0 and _numero(c, 0) > 0)
        peor: Optional[dict] = None
        if graves:
            datos = await self._crud.listar(
                "alarmas", db_id=self.db_id,
                filtros={"severidad": graves[0]},
                nulos=["ts_reconocimiento"],
                orden="ts_activacion", descendente=False, limite=1,
            )
            peor = (datos.get("filas") or [None])[0]
        return por_severidad, peor

    # ------------------------------------------------------------------ #
    # Reset al reconocer
    # ------------------------------------------------------------------ #
    def usar_escritor(self, escritor: Optional[Escritor]) -> None:
        """
        Con qué se manda el reset: `await escritor("<plc>|<tag>", operacion,
        usuario)`. Tiene que LANZAR si no escribió.

        `operacion` (`reset_alarma.Operacion`) dice QUÉ hacer —poner a 1,
        poner a 0 o invertir— y sobre qué bits; el valor concreto lo calcula
        el escritor, que es quien conoce el tipo del tag y puede leerlo. Un
        pulso le llega como dos operaciones: `poner_1` y, luego, `poner_0`.

        Se inyecta en vez de importar `PlcManager` aquí por lo mismo que el
        `ConnectionManager` llega por `start()`: el motor no conoce a los
        PLCs, y así la escritura pasa por el único sitio que ya valida la
        lista blanca, convierte el tipo y audita.
        """
        self._escritor = escritor

    def _regla_de(self, def_id: Any) -> Optional[Regla]:
        try:
            return self.reglas.get(int(def_id))
        except (TypeError, ValueError):
            return None

    def tag_de_reset(self, def_id: Any) -> str:
        """El tag de reset de esa regla, o `''` si no tiene (o ya no existe)."""
        regla = self._regla_de(def_id)
        return regla.tag_reconocimiento if regla is not None else ""

    def reset_de(self, def_id: Any) -> Optional[Reset]:
        """
        Lo que manda esa regla al reconocerla, o None si no manda nada (o la
        regla ya no existe). Lanza `ErrorReconocimiento` si lo que tiene
        guardado no se entiende.
        """
        regla = self._regla_de(def_id)
        if regla is None:
            return None
        if regla.reset_invalido:
            raise ErrorReconocimiento(
                f"La alarma «{regla.nombre}» tiene mal puesto el «Reset al "
                f"reconocer», así que no se puede reconocer hasta "
                f"corregirlo en la configuración de alarmas: "
                f"{regla.reset_invalido}")
        return regla.reset

    async def _escribir(self, reset: Reset, operacion: Operacion,
                        usuario: str) -> None:
        """Una escritura del reset. Lanza `ErrorReconocimiento` si no sale."""
        if self._escritor is None:
            raise ErrorReconocimiento(
                "Esta alarma manda un reset al PLC al reconocerla, pero el "
                "servicio no tiene con qué escribir. Revisa el arranque.")
        try:
            await self._escritor(reset.clave, operacion, usuario)
        except ErrorReconocimiento:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ErrorReconocimiento(
                f"No se pudo mandar el reset ({reset.descripcion()}): "
                f"{exc}") from exc

    async def _mandar_reset(self, reset: Reset, usuario: str) -> None:
        """
        Manda el reset de una regla, y lanza si no puede.

        PULSO: escribe 1 AHORA y deja programado el 0. Si ese tag (y esos
        bits) ya está en mitad de un pulso —dos alarmas con el mismo reset
        reconocidas una detrás de otra—, el pulso se ALARGA en vez de mandar
        un 0 a destiempo que cortaría el segundo.

        LAS DEMÁS (poner a 1, poner a 0, invertir) son una sola escritura.
        Si había un pulso a medias sobre los mismos bits, su 0 se anula: la
        última orden es la que manda.
        """
        llave = (reset.clave, reset.mascara)
        if reset.accion != "pulso":
            await self._escribir(
                reset, Operacion(reset.accion, reset.mascara), usuario)
            self._pulsos.pop(llave, None)
            self.resets_enviados += 1
            logger.info("RESET %s · %s (por %s).", reset.descripcion(),
                        ETIQUETAS.get(reset.accion, reset.accion),
                        usuario or "?")
            return

        await self._escribir(
            reset, Operacion("poner_1", reset.mascara), usuario)
        self.resets_enviados += 1
        logger.info("RESET %s · pulso de %d ms (por %s).",
                    reset.descripcion(), self.pulso_reset_ms, usuario or "?")
        if self.pulso_reset_ms <= 0:
            return                  # el 0 lo pone el programa del PLC
        self._pulsos[llave] = (
            time.monotonic() + self.pulso_reset_ms / 1000.0, usuario)
        tarea = self._tareas_pulso.get(llave)
        if tarea is None or tarea.done():
            self._tareas_pulso[llave] = asyncio.create_task(
                self._bajar_pulso(llave))

    async def _bajar_pulso(self, llave: Tuple[str, Optional[int]]) -> None:
        """Espera a que acabe el pulso de `llave` y escribe el 0."""
        try:
            while True:
                pendiente = self._pulsos.get(llave)
                if pendiente is None:
                    # Lo anuló una orden posterior: ya no hay 0 que mandar.
                    self._tareas_pulso.pop(llave, None)
                    return
                falta = pendiente[0] - time.monotonic()
                if falta <= 0:
                    break
                await asyncio.sleep(falta)
        except asyncio.CancelledError:
            # Se apaga el servicio: el 0 lo manda `_soltar_pulsos()`.
            raise
        _, usuario = self._pulsos.pop(llave, (0.0, ""))
        self._tareas_pulso.pop(llave, None)
        await self._escribir_cero(llave, usuario)

    async def _escribir_cero(self, llave: Tuple[str, Optional[int]],
                             usuario: str) -> None:
        if self._escritor is None:
            return
        tag, mascara = llave
        try:
            await self._escritor(tag, Operacion("poner_0", mascara), usuario)
        except Exception as exc:  # noqa: BLE001
            # No hay a quién contestar: el reconocimiento ya se dio por
            # bueno. Queda en el registro, y bien visible: un reset que se
            # queda a 1 es justo lo que hay que saber.
            donde = Reset(tag, "pulso", mascara).descripcion()
            self.ultimo_error = (
                f"El reset {donde} se quedó a 1: no se pudo devolver a 0 "
                f"({exc}).")
            logger.error("El reset %s se quedó a 1: no se pudo devolver a "
                         "0: %s", donde, exc)

    async def _soltar_pulsos(self) -> None:
        """Al apagar: los pulsos a medias se bajan ya."""
        tareas = list(self._tareas_pulso.values())
        self._tareas_pulso.clear()
        for t in tareas:
            t.cancel()
        for t in tareas:
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        pendientes, self._pulsos = self._pulsos, {}
        for llave, (_, usuario) in pendientes.items():
            await self._escribir_cero(llave, usuario)

    def _resumen_de_reset(self, reset: Reset) -> dict:
        """Lo que se contesta al reconocer sobre el reset que se mandó."""
        r: Dict[str, Any] = {"tag": reset.clave, "accion": reset.accion}
        if reset.mascara is not None:
            r["mascara"] = escribir_mascara(reset.mascara)
        if reset.accion == "pulso":
            r["pulso_ms"] = self.pulso_reset_ms
        return r

    # ------------------------------------------------------------------ #
    # Reconocer
    # ------------------------------------------------------------------ #
    async def _marcar_reconocida(self, evento_id: int, fila: dict,
                                 usuario_id: Optional[int],
                                 avisar: bool = True) -> str:
        """
        Apunta quién y cuándo, y avisa a las vistas. Devuelve la hora.

        `avisar=False` es para «reconocer todas», que avisa UNA vez al final
        (ver `reconocer_todas`).
        """
        ts = _ahora()
        # Si sigue disparada se queda en 'activa' con la marca de
        # reconocimiento: decir 'reconocida' de algo que sigue ocurriendo
        # daría a entender que ya pasó.
        sigue_activa = not fila.get("ts_normalizacion")
        await self._crud.actualizar(
            "alarmas", evento_id,
            {"ts_reconocimiento": ts,
             "estado": "activa" if sigue_activa else "reconocida"},
            db_id=self.db_id, usuario_id=usuario_id,
        )
        if avisar and self._manager is not None:
            await self._manager.broadcast({
                "type": "alarma.reconocida",
                "alarma": {"id": evento_id, "ts": ts,
                           "usuario_id": usuario_id},
            })
        return ts

    async def reconocer(self, evento_id: int,
                        usuario_id: Optional[int] = None,
                        usuario: str = "",
                        puede_escribir: bool = True) -> dict:
        """
        El operador se da por enterado — y, si la regla tiene tag de reset,
        la máquina recibe lo que la regla diga (pulso, 1, 0 o invertir).

        `usuario_id` NO viene del cliente: lo pone el router desde la sesión,
        igual que en el resto del CRUD. Firmar el reconocimiento de una alarma
        es justo el sitio donde no puede haber dudas de quién fue.

        `puede_escribir` es si esa sesión tiene permiso de escritura en el
        PLC (lo decide el router con la misma regla que `POST /escritura`).
        Solo cuenta cuando hay reset que mandar.

        Lanza `ErrorReconocimiento` si había que mandar el reset y no se
        pudo: en ese caso la alarma se queda como estaba, sin reconocer.
        """
        actual = await self._crud.obtener("alarmas", evento_id, db_id=self.db_id)
        fila = actual.get("fila") or {}

        # Ya estaba reconocida (dos operadores pulsan la misma a la vez): se
        # queda con la firma del primero, y no se manda un segundo reset.
        if fila.get("ts_reconocimiento"):
            return {"ok": True, "id": evento_id, "ya_reconocida": True,
                    "ts_reconocimiento": fila.get("ts_reconocimiento")}

        reset = self.reset_de(fila.get("alarma_def_id"))
        if reset is not None:
            if not puede_escribir:
                raise ErrorReconocimiento(
                    "Reconocer esta alarma manda un reset a la máquina "
                    f"({reset.descripcion()}), y tu categoría no permite "
                    "escribir en el PLC. Tiene que reconocerla alguien con "
                    "permiso de escritura.", 403)
            await self._mandar_reset(reset, usuario)

        ts = await self._marcar_reconocida(evento_id, fila, usuario_id)
        r = {"ok": True, "id": evento_id, "ts_reconocimiento": ts}
        if reset is not None:
            r["reset"] = self._resumen_de_reset(reset)
        return r

    async def reconocer_todas(self,
                              usuario_id: Optional[int] = None,
                              usuario: str = "",
                              puede_escribir: bool = True) -> dict:
        """
        Reconoce todo lo pendiente de una vez, tras una parada larga.

        Los resets se mandan UNA vez cada uno, antes de reconocer nada: con
        veinte alarmas de la misma línea es un pulso, no veinte. «El mismo
        reset» es el mismo tag con la misma acción y la misma máscara, así
        que veinte alarmas que invierten el mismo bit lo invierten una vez.
        Las alarmas cuyo reset no se pudo mandar se quedan sin reconocer, y
        la respuesta dice cuántas y por qué.

        Son TODAS las pendientes, sin tope: antes se miraban los últimos 500
        eventos, así que tras una parada larga «reconocer todas» dejaba sin
        reconocer justo las más antiguas — las mismas que tampoco salían en
        la lista.

        A las vistas se les avisa UNA vez, al terminar, y no una por alarma:
        cada aviso hace que todas las pantallas abiertas vuelvan a pedir la
        lista, y con dos mil pendientes serían dos mil recargas por pantalla
        mientras el servidor aún está escribiendo.
        """
        leidas, _ = await self._leer_pendientes(None)
        filas = ordenar_pendientes(leidas)

        # Qué manda cada alarma. Las que tienen el reset mal puesto no
        # mandan nada y se quedan sin reconocer, con su motivo.
        de_cada_una: Dict[int, Optional[Reset]] = {}
        mal_puestas: Dict[int, str] = {}
        resets: List[Reset] = []
        for f in filas:
            try:
                reset = self.reset_de(f.get("alarma_def_id"))
            except ErrorReconocimiento as exc:
                mal_puestas[id(f)] = exc.mensaje
                continue
            de_cada_una[id(f)] = reset
            if reset is not None and reset not in resets:
                resets.append(reset)

        enviados: List[str] = []
        fallidos: Dict[Reset, str] = {}     # reset -> el motivo, para leerlo
        for reset in resets:
            if not puede_escribir:
                fallidos[reset] = (
                    f"{reset.descripcion()}: es un reset a la máquina y "
                    f"tu categoría no permite escribir en el PLC.")
                continue
            try:
                await self._mandar_reset(reset, usuario)
                enviados.append(reset.clave)
            except ErrorReconocimiento as exc:
                fallidos[reset] = exc.mensaje

        hechas = 0
        sin_reconocer = 0
        for f in filas:
            if id(f) in mal_puestas:
                sin_reconocer += 1
                continue
            reset = de_cada_una.get(id(f))
            if reset is not None and reset in fallidos:
                sin_reconocer += 1
                continue
            try:
                await self._marcar_reconocida(int(f["id"]), f, usuario_id,
                                              avisar=False)
                hechas += 1
            except Exception as exc:  # noqa: BLE001
                sin_reconocer += 1
                logger.warning("No se pudo reconocer la alarma %s: %s",
                               f.get("id"), exc)
        if hechas and self._manager is not None:
            # Un solo aviso para todas: `id` va vacío (no es una alarma, son
            # `cuantas`) y `todas` lo dice. Las vistas recargan la lista con
            # cualquier `alarma.reconocida`, que es lo que hace falta.
            try:
                await self._manager.broadcast({
                    "type": "alarma.reconocida",
                    "alarma": {"id": None, "ts": _ahora(),
                               "usuario_id": usuario_id,
                               "todas": True, "cuantas": hechas},
                })
            except Exception as exc:  # noqa: BLE001
                logger.warning("No se pudo avisar de las alarmas "
                               "reconocidas: %s", exc)
        r: Dict[str, Any] = {"ok": True, "reconocidas": hechas,
                             "sin_reconocer": sin_reconocer}
        if enviados:
            r["resets"] = enviados
        motivos = list(fallidos.values())
        for m in mal_puestas.values():
            if m not in motivos:
                motivos.append(m)
        if motivos:
            r["motivos"] = motivos
        return r

    def estado(self) -> dict:
        """Diagnóstico del motor, para la pantalla de configuración."""
        activas = [r for r in self.reglas.values() if r.activo]
        return {
            "reglas_total": len(self.reglas),
            "reglas_activas": len(activas),
            "reglas_sin_tag": sum(1 for r in activas if not r.tag),
            "disparadas_ahora": sum(1 for r in activas if r.disparada),
            "tags_vigilados": len(self._por_tag),
            "valores_evaluados": self.valores_vistos,
            "eventos_abiertos": self.eventos_abiertos,
            "eventos_cerrados": self.eventos_cerrados,
            # Reglas que mandan un reset al PLC al reconocerlas, y cuántos
            # se han mandado desde el arranque.
            "reglas_con_reset": sum(1 for r in activas if r.tag_reconocimiento),
            "resets_enviados": self.resets_enviados,
            "en_cola": len(self._cola),
            "ultima_recarga": self.ultima_recarga,
            "ultimo_error": self.ultimo_error,
            "db_id": self.db_id or "(la de por defecto)",
        }
