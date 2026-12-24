"""
Claves de tag escritas A MANO: cómo encontrar la que el PLC publica de verdad.

Una clave es `<plc>|<tag>` y casi todo el servidor la busca por coincidencia
EXACTA, que es lo correcto cuando sale de un selector. Pero una clave también
se puede escribir o pegar a mano (el grupo del histórico tiene una caja de
texto para eso), y ahí aparecen diferencias que no se ven en pantalla:

  * dos espacios seguidos, o un espacio al final de la línea (el navegador
    los pinta como uno solo, así que el operador copia lo que ve y falla);
  * un espacio "duro" (NBSP) o un tabulador en lugar del espacio normal,
    típico al copiar desde una hoja de cálculo o un PDF;
  * mayúsculas distintas;
  * las comillas con las que TIA Portal escribe los nombres con espacios:
    `"VARIABLES_LIBRES_MOTOR"."velocidad de motor in"`.

Con la búsqueda exacta, esa clave no coincide con nada: no da error, no se
guarda ninguna fila y nadie se entera. Aquí está la segunda oportunidad: si
la clave no existe tal cual, se compara su FORMA CANÓNICA con la de todos los
tags del catálogo, y se acepta solo si coincide con UNO. Si dos tags del PLC
se diferencian únicamente en eso (`Motor` y `motor`), no se adivina.
"""

from __future__ import annotations

import unicodedata
from typing import Dict, Iterable, Optional

SEPARADOR = "|"

# Caracteres que no se ven y que llegan al pegar texto: espacio de ancho
# cero, marca de orden de bytes, guion blando.
_INVISIBLES = {ord(c): None for c in "\u200b\u200c\u200d\u2060\ufeff\u00ad"}
# Comillas de cualquier tipo: TIA Portal rodea con ellas los nombres con
# espacios, y los procesadores de texto las cambian por las tipográficas.
_COMILLAS = {ord(c): None for c in "\"'`´“”„‘’«»"}


def forma_canonica(texto) -> str:
    """
    El texto sin las diferencias que no se ven: Unicode compatible (NFKC,
    que además convierte el espacio duro en espacio), sin invisibles ni
    comillas, espacios seguidos reducidos a uno, sin espacios en los
    extremos ni pegados a un punto, y sin distinguir mayúsculas.
    """
    s = unicodedata.normalize("NFKC", str(texto if texto is not None else ""))
    s = s.translate(_INVISIBLES).translate(_COMILLAS)
    s = " ".join(s.split())
    if " ." in s or ". " in s:
        s = ".".join(parte.strip() for parte in s.split("."))
    return s.casefold()


class IndiceNombres:
    """
    Los nombres de un catálogo, preparados para resolver uno escrito a mano.

    Se construye una vez por catálogo (un `dict` de 8.000 entradas son unos
    milisegundos) y después cada consulta es una búsqueda directa.
    """

    __slots__ = ("_exactos", "_canonicos")

    def __init__(self, nombres: Iterable[str]) -> None:
        self._exactos = frozenset(nombres)
        canonicos: Dict[str, Optional[str]] = {}
        for nombre in self._exactos:
            c = forma_canonica(nombre)
            # Dos nombres reales con la misma forma canónica: ambiguo. Se
            # marca con None para no elegir uno al azar.
            canonicos[c] = None if c in canonicos else nombre
        self._canonicos = canonicos

    def __len__(self) -> int:
        return len(self._exactos)

    def resolver(self, nombre: str) -> Optional[str]:
        """El nombre real que corresponde a `nombre`, o None si no hay uno."""
        if nombre in self._exactos:
            return nombre
        return self._canonicos.get(forma_canonica(nombre))


def partir(clave: str):
    """`(plc, tag)` de una clave `<plc>|<tag>`; `("", clave)` si no lo es."""
    plc, sep, tag = str(clave).partition(SEPARADOR)
    return (plc, tag) if sep else ("", str(clave))
