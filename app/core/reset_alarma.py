# -*- coding: utf-8 -*-
"""
reset_alarma.py
===============
QUÉ se escribe en el tag de reset al reconocer una alarma.

DE DÓNDE VIENE
--------------
Hasta la 1.6 «Reset al reconocer» hacía una sola cosa: un PULSO (1 y, pasado
un momento, 0), que es lo que hace un pulsador de reset. En planta salieron
dos casos que el pulso no cubre:

  · El reset es EL MISMO TAG de la alarma (un bit que el PLC pone a 1 y que
    hay que bajar para darla por atendida). El pulso lo ponía a 1… y la
    alarma volvía a saltar. Ahí lo que hace falta es PONER A 0.
  · El reset es UN BIT DENTRO DE UNA PALABRA (un Word de órdenes, un entero
    de estado). Escribir «1» en el entero pisa los otros quince bits.

Desde la 1.7.0 cada alarma elige la ACCIÓN y, si el tag es un entero, una
MÁSCARA con los bits que se tocan.

LAS CUATRO ACCIONES
-------------------
  pulso      1 y, pasado `alarmas_pulso_reset_ms`, 0. Lo de siempre, y lo que
             hace una alarma que no dice nada (así las que ya estaban puestas
             siguen igual).
  poner_1    Lo deja a 1 y no lo baja.
  poner_0    Lo deja a 0.
  invertir   Lo lee y escribe lo contrario.

LA MÁSCARA (SOLO ENTEROS)
-------------------------
Con máscara, la acción toca SOLO los bits marcados y deja los demás como
estén: se lee el entero, se cambia y se escribe.

  poner_1    valor | máscara
  poner_0    valor & ~máscara
  invertir   valor ^ máscara
  pulso      valor | máscara y, al acabar el pulso, valor & ~máscara
             (leyendo otra vez en ese momento)

Sin máscara un entero se trata como un todo: 1, 0, o —al invertir— 0 si
valía algo y 1 si valía 0.

LO QUE LA MÁSCARA NO ES. Leer, cambiar y escribir son tres pasos, no uno:
si el programa del PLC cambia OTRO bit de ese mismo entero justo en ese
hueco, ese cambio se pierde. Y el hueco no son solo los milisegundos de la
red: el servidor OPC UA de un S7-1500 contesta las lecturas con una copia
que refresca cada «minimum sampling interval» (100 ms de fábrica; ver
`opcua_driver.py`), así que lo leído puede tener hasta esa antigüedad. OPC
UA no tiene escritura de un bit suelto de un entero. Para un reset que
comparte palabra con bits que el PLC mueve muy seguido es mejor un Bool
propio. (Los resets que manda este mismo servidor sobre un tag sí van de
uno en uno: ver `_escribir_reset` en `main.py`.)

DÓNDE SE GUARDA, Y POR QUÉ ASÍ
------------------------------
En la misma columna de siempre, `alarmas_def.tag_reconocimiento`, como
sufijo del tag:

    <plc>|<tag>                              pulso (lo de antes, tal cual)
    <plc>|<tag>|accion=poner_0
    <plc>|<tag>|mascara=0x0005               pulso sobre los bits 0 y 2
    <plc>|<tag>|accion=invertir|mascara=0x8000

No son dos columnas nuevas porque una columna nueva hay que CREARLA en la
base de cada planta, y ahí el usuario del HMI casi nunca tiene permiso de
`ALTER TABLE`: habría que pasar por «Poner al día» con el administrador de
la base antes de poder usar la versión. Así no se toca el esquema, y una
regla que solo quiere el pulso se guarda exactamente igual que antes.

Este módulo no toca el PLC ni la base: solo separa, compone y calcula. Por
eso se puede probar entero sin nada alrededor (`tools/probar_reset.py`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from app.drivers.escritura import (
    RANGOS_ENTEROS,
    TIPOS_REALES,
    normalizar_tipo,
)

#: Las acciones, en el orden en que se enseñan.
ACCIONES = ("pulso", "poner_1", "poner_0", "invertir")

#: Cómo se le dice cada una a quien lee un mensaje.
ETIQUETAS = {
    "pulso": "pulso (1 y luego 0)",
    "poner_1": "poner a 1",
    "poner_0": "poner a 0",
    "invertir": "invertir",
}

_PREFIJO_ACCION = "accion="
_PREFIJO_MASCARA = "mascara="

#: La máscara más ancha que cabe en un tag (UInt64).
_MASCARA_MAXIMA = (1 << 64) - 1


class ErrorDeReset(ValueError):
    """El reset está mal puesto, o no se puede calcular qué escribir."""


@dataclass(frozen=True)
class Reset:
    """Lo que una regla manda al reconocer: dónde, qué y sobre qué bits."""

    #: `"<plc>|<tag>"`, sin sufijos.
    clave: str
    accion: str = "pulso"
    #: Bits que se tocan (solo enteros). None = el tag entero.
    mascara: Optional[int] = None

    def descripcion(self) -> str:
        """«PLC_1 · DB1.reset» y, si la hay, la máscara. Para los mensajes."""
        donde = self.clave.replace("|", " · ")
        if self.mascara is not None:
            donde += f", bits {texto_de_bits(self.mascara)}"
        return donde


@dataclass(frozen=True)
class Operacion:
    """UNA escritura. Un pulso son dos: `poner_1` y, después, `poner_0`."""

    accion: str                     # poner_1 | poner_0 | invertir
    mascara: Optional[int] = None

    @property
    def necesita_leer(self) -> bool:
        """Si para saber qué escribir hay que leer antes el valor actual."""
        return self.accion == "invertir" or self.mascara is not None


# --------------------------------------------------------------------- #
# La columna: separar y componer
# --------------------------------------------------------------------- #
def leer_mascara(texto: Any) -> int:
    """
    `"0x00E9"`, `"16#00E9"` o `"233"` -> 233. Lanza `ErrorDeReset` si no es
    una máscara (vacía, cero, negativa o de más de 64 bits).
    """
    if isinstance(texto, bool):
        raise ErrorDeReset("La máscara tiene que ser un número.")
    if isinstance(texto, int):
        numero = texto
    else:
        t = str(texto or "").strip().replace("_", "")
        try:
            if t.lower().startswith("0x"):
                numero = int(t[2:], 16)
            elif t.startswith("16#"):
                numero = int(t[3:], 16)
            elif t.isdigit():
                numero = int(t, 10)
            else:
                raise ValueError(t)
        except ValueError:
            raise ErrorDeReset(
                f"«{texto}» no es una máscara: se escribe en hexadecimal "
                f"(0x0005) o en decimal (5).") from None
    if numero <= 0:
        raise ErrorDeReset(
            "La máscara no marca ningún bit. Quítala para escribir en el "
            "tag entero, o marca al menos un bit.")
    if numero > _MASCARA_MAXIMA:
        raise ErrorDeReset(
            "La máscara tiene más de 64 bits: no hay entero tan ancho.")
    return numero


def escribir_mascara(mascara: int) -> str:
    """233 -> `"0x00E9"`. Siempre en hexadecimal, con ceros a la izquierda."""
    ancho = 4
    while mascara >= (1 << (ancho * 4)):
        ancho *= 2
    return f"0x{mascara:0{ancho}X}"


def texto_de_bits(mascara: int) -> str:
    """0xE9 -> `"0, 3, 5-7"`: los bits marcados, con los seguidos juntos."""
    bits = [i for i in range(64) if mascara >> i & 1]
    tramos, i = [], 0
    while i < len(bits):
        j = i
        while j + 1 < len(bits) and bits[j + 1] == bits[j] + 1:
            j += 1
        tramos.append(str(bits[i]) if i == j else f"{bits[i]}-{bits[j]}")
        i = j + 1
    return ", ".join(tramos)


def separar(texto: Any) -> Optional[Reset]:
    """
    Lo que hay en `tag_reconocimiento` -> `Reset`, o None si está vacío.

    Lanza `ErrorDeReset` si no se entiende. No adivina: una acción mal
    escrita NO se queda en pulso, porque mandar un 1 donde alguien pidió un
    0 es justo el fallo que esto viene a evitar.
    """
    resto = str(texto or "").strip()
    if not resto:
        return None

    accion: Optional[str] = None
    mascara: Optional[int] = None
    # Los sufijos se quitan por la derecha. El nombre de un tag puede llevar
    # casi cualquier cosa (también `|`), pero no acaba en `|accion=…`.
    while True:
        cabeza, sep, cola = resto.rpartition("|")
        if not sep:
            break
        if cola.startswith(_PREFIJO_ACCION):
            if accion is not None:
                raise ErrorDeReset("El reset trae dos veces la acción.")
            accion = cola[len(_PREFIJO_ACCION):].strip().lower()
            if accion not in ACCIONES:
                raise ErrorDeReset(
                    f"«{accion}» no es una acción de reset. Las que hay son: "
                    f"{', '.join(ACCIONES)}.")
        elif cola.startswith(_PREFIJO_MASCARA):
            if mascara is not None:
                raise ErrorDeReset("El reset trae dos veces la máscara.")
            mascara = leer_mascara(cola[len(_PREFIJO_MASCARA):])
        else:
            break
        resto = cabeza

    plc, sep, tag = resto.partition("|")
    if not (sep and plc.strip() and tag.strip()):
        raise ErrorDeReset(
            "El tag de reset debe ser una variable con la forma "
            "`<plc>|<tag>` (o ir vacío para que reconocer no escriba nada).")
    return Reset(clave=resto, accion=accion or "pulso", mascara=mascara)


def componer(reset: Optional[Reset]) -> str:
    """
    `Reset` -> lo que se guarda en la columna. Un pulso sin máscara se guarda
    como el tag a secas: igual que lo guardaban las versiones anteriores.
    """
    if reset is None or not reset.clave.strip():
        return ""
    texto = reset.clave.strip()
    if reset.accion != "pulso":
        texto += f"|{_PREFIJO_ACCION}{reset.accion}"
    if reset.mascara is not None:
        texto += f"|{_PREFIJO_MASCARA}{escribir_mascara(reset.mascara)}"
    return texto


def normalizar(texto: Any) -> str:
    """Lo mismo que llegó, validado y escrito de la única forma canónica."""
    return componer(separar(texto))


# --------------------------------------------------------------------- #
# Qué valor se escribe
# --------------------------------------------------------------------- #
#: Bits de cada entero de OPC UA.
_ANCHOS = {
    "SByte": 8, "Byte": 8,
    "Int16": 16, "UInt16": 16,
    "Int32": 32, "UInt32": 32,
    "Int64": 64, "UInt64": 64,
}


def _a_entero(actual: Any, tipo: str) -> int:
    if isinstance(actual, bool) or actual is None:
        raise ErrorDeReset(
            "no se pudo leer el valor actual del tag, y hace falta para "
            "cambiarlo sin pisar lo demás.")
    if isinstance(actual, float):
        if not actual.is_integer():
            raise ErrorDeReset(
                f"el valor leído ({actual}) no es un entero.")
        actual = int(actual)
    if not isinstance(actual, int):
        try:
            actual = int(str(actual).strip())
        except ValueError:
            raise ErrorDeReset(
                f"el valor leído ({actual!r}) no es un entero.") from None
    return actual


def calcular(operacion: Operacion, data_type: str, actual: Any = None) -> Any:
    """
    El valor que hay que escribir, YA en el tipo del tag.

    `data_type` es el tipo real del tag (el del catálogo, en cualquiera de
    los dos vocabularios) y `actual` su valor de ahora mismo, que solo hace
    falta si `operacion.necesita_leer`.

    Lanza `ErrorDeReset` con el motivo si no se puede: una máscara sobre algo
    que no es un entero, una máscara que no cabe, un tipo que no se resetea.
    """
    tipo = normalizar_tipo(data_type)
    accion, mascara = operacion.accion, operacion.mascara
    if accion not in ("poner_1", "poner_0", "invertir"):
        raise ErrorDeReset(f"«{accion}» no es una escritura de reset.")

    # ---- Booleano ------------------------------------------------------
    if tipo == "Boolean":
        if mascara is not None:
            raise ErrorDeReset(
                "el tag es un booleano y la alarma tiene puesta una máscara "
                "de bits. La máscara solo vale para tags enteros: quítala en "
                "la configuración de la alarma.")
        if accion == "poner_1":
            return True
        if accion == "poner_0":
            return False
        if actual is None:
            raise ErrorDeReset(
                "no se pudo leer el valor actual del tag para invertirlo.")
        if isinstance(actual, str):
            return actual.strip().lower() not in ("true", "1")
        return not bool(actual)

    # ---- Entero --------------------------------------------------------
    if tipo in RANGOS_ENTEROS:
        minimo, _ = RANGOS_ENTEROS[tipo]
        bits = _ANCHOS[tipo]
        todo = (1 << bits) - 1
        if mascara is None:
            if accion == "poner_1":
                return 1
            if accion == "poner_0":
                return 0
            return 0 if _a_entero(actual, tipo) != 0 else 1
        if mascara > todo:
            raise ErrorDeReset(
                f"la máscara {escribir_mascara(mascara)} no cabe en el tag, "
                f"que es un {tipo} de {bits} bits (bits 0 a {bits - 1}).")
        valor = _a_entero(actual, tipo) & todo      # complemento a dos
        if accion == "poner_1":
            valor |= mascara
        elif accion == "poner_0":
            valor &= ~mascara & todo
        else:
            valor ^= mascara
        # De vuelta al tipo: en un entero con signo el bit más alto es el
        # signo, y 0x8000 en un Int16 es -32768, no 32768.
        if minimo < 0 and valor >> (bits - 1):
            valor -= 1 << bits
        return valor

    # ---- Decimal -------------------------------------------------------
    if tipo in TIPOS_REALES:
        if mascara is not None:
            raise ErrorDeReset(
                f"el tag es un {tipo} (decimal) y la alarma tiene puesta una "
                f"máscara de bits. La máscara solo vale para tags enteros: "
                f"quítala en la configuración de la alarma.")
        if accion == "poner_1":
            return 1.0
        if accion == "poner_0":
            return 0.0
        if actual is None:
            raise ErrorDeReset(
                "no se pudo leer el valor actual del tag para invertirlo.")
        try:
            return 0.0 if float(actual) != 0.0 else 1.0
        except (TypeError, ValueError):
            raise ErrorDeReset(
                f"el valor leído ({actual!r}) no es un número.") from None

    raise ErrorDeReset(
        f"el tag es de tipo {data_type or 'desconocido'}, y un reset solo se "
        f"puede mandar a un booleano o a un número.")
