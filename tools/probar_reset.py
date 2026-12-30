# -*- coding: utf-8 -*-
"""
probar_reset.py
===============
Las cuentas del «Reset al reconocer» (`app/core/reset_alarma.py`), sin PLC ni
base de datos: cómo se guarda la acción y la máscara junto al tag, y QUÉ
VALOR se escribe para cada acción según el tipo del tag y lo que vale.

Es la parte donde un error no se ve: un bit de más en una máscara escribe en
la máquina algo que nadie pidió. Aquí se comprueba caso a caso.

  1. Guardar y leer: `<plc>|<tag>` a secas sigue siendo un pulso; la acción
     y la máscara van detrás, en cualquier orden, y se rechaza lo ilegible.
  2. Booleanos: 1, 0 e invertir; con máscara, error.
  3. Enteros sin máscara: 1, 0, e invertir (0 si valía algo, 1 si valía 0).
  4. Enteros con máscara: solo esos bits, en todos los anchos (8, 16, 32 y
     64 bits), con signo y sin él; una máscara que no cabe, error.
  5. Reales: 1.0, 0.0 e invertir; con máscara, error. Textos y demás: error.

Uso:  python tools/probar_reset.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.reset_alarma import (                     # noqa: E402
    ACCIONES, ETIQUETAS, ErrorDeReset, Operacion, Reset, calcular, componer,
    escribir_mascara, leer_mascara, normalizar, separar, texto_de_bits,
)

FALLOS = 0
HECHAS = 0


def ck(desc: str, cond: bool, extra: object = "") -> None:
    global FALLOS, HECHAS
    HECHAS += 1
    print(("  OK    " if cond else "  FALLA ") + desc
          + (f"   [{extra}]" if extra != "" else ""))
    if not cond:
        FALLOS += 1


def falla(desc: str, que, contiene: str = "") -> None:
    """`que()` tiene que lanzar ErrorDeReset (y decir `contiene`)."""
    try:
        r = que()
        ck(desc, False, f"no falló: {r!r}")
    except ErrorDeReset as exc:
        ck(desc, contiene in str(exc), str(exc)[:90])


def vale(desc: str, accion: str, tipo: str, actual, esperado, mascara=None) -> None:
    r = calcular(Operacion(accion, mascara), tipo, actual)
    ck(desc, r == esperado and type(r) is type(esperado), f"{r!r}")


def main() -> int:
    print("\n--- 1 · Cómo se guarda ---")
    ck("las cuatro acciones, con el pulso la primera",
       ACCIONES == ("pulso", "poner_1", "poner_0", "invertir")
       and set(ETIQUETAS) == set(ACCIONES))
    ck("vacío es «sin reset»", separar("") is None and separar(None) is None
       and separar("   ") is None)
    ck("el tag a secas (lo que hay guardado de antes) es un pulso sin máscara",
       separar("PLC_1|DB1.reset") == Reset("PLC_1|DB1.reset", "pulso", None))
    ck("con acción", separar("PLC_1|DB1.reset|accion=poner_0")
       == Reset("PLC_1|DB1.reset", "poner_0", None))
    ck("con máscara sola (pulso sobre esos bits)",
       separar("PLC_1|DB1.w|mascara=0x0005") == Reset("PLC_1|DB1.w", "pulso", 5))
    ck("con las dos, en cualquier orden",
       separar("PLC_1|DB1.w|accion=invertir|mascara=0x8000")
       == separar("PLC_1|DB1.w|mascara=0x8000|accion=invertir")
       == Reset("PLC_1|DB1.w", "invertir", 0x8000))
    ck("la máscara se lee en hexadecimal (0x, 16#) y en decimal",
       leer_mascara("0x00E9") == leer_mascara("16#00E9") == leer_mascara("233")
       == leer_mascara(233) == 233)
    ck("un tag con barras, puntos, espacios y comillas dentro no se rompe",
       separar('192.168.0.1|"DB Motor"."orden|a".x|accion=poner_1')
       == Reset('192.168.0.1|"DB Motor"."orden|a".x', "poner_1", None))
    ck("un pulso sin máscara se guarda EXACTAMENTE como antes",
       componer(Reset("PLC_1|DB1.reset")) == "PLC_1|DB1.reset")
    ck("al guardar, primero la acción y luego la máscara, en hexadecimal",
       componer(Reset("PLC_1|DB1.w", "invertir", 0x8000))
       == "PLC_1|DB1.w|accion=invertir|mascara=0x8000"
       and componer(Reset("PLC_1|DB1.w", "pulso", 5)) == "PLC_1|DB1.w|mascara=0x0005")
    ck("sin reset se guarda vacío", componer(None) == "")
    ck("normalizar deja cada cosa en su forma de guardar",
       normalizar(" PLC_1|DB1.w|mascara=5|accion=pulso ") == "PLC_1|DB1.w|mascara=0x0005"
       and normalizar("") == "")
    for r in (Reset("A|b"), Reset("A|b", "poner_1"), Reset("A|b", "poner_0", 1),
              Reset("A|b.c|d", "invertir", 0xFFFF),
              Reset("A|b", "pulso", 0x8000000000000000)):
        ck(f"ida y vuelta: {componer(r)}", separar(componer(r)) == r)
    ck("la máscara se escribe con 4, 8 o 16 cifras",
       (escribir_mascara(5), escribir_mascara(0x10000), escribir_mascara(1 << 40))
       == ("0x0005", "0x00010000", "0x0000010000000000"))
    ck("los bits, como se leen en pantalla",
       texto_de_bits(0x00E9) == "0, 3, 5-7" and texto_de_bits(1) == "0"
       and texto_de_bits(0x8000) == "15" and texto_de_bits(0xFFFF) == "0-15")
    ck("la descripción de un reset dice el PLC, el tag y los bits",
       "DB1.w" in Reset("PLC_1|DB1.w", "pulso", 0xE9).descripcion()
       and "0, 3, 5-7" in Reset("PLC_1|DB1.w", "pulso", 0xE9).descripcion())

    falla("una acción que no existe se rechaza",
          lambda: separar("PLC_1|DB1.w|accion=borrar"))
    falla("una máscara a 0 se rechaza (no tocaría ningún bit)",
          lambda: separar("PLC_1|DB1.w|mascara=0"))
    falla("una máscara negativa se rechaza", lambda: separar("PLC_1|DB1.w|mascara=-1"))
    falla("una máscara que no es un número se rechaza",
          lambda: separar("PLC_1|DB1.w|mascara=zz"))
    falla("una máscara de más de 64 bits se rechaza",
          lambda: separar("PLC_1|DB1.w|mascara=0x10000000000000000"))
    falla("la acción dos veces se rechaza",
          lambda: separar("PLC_1|DB1.w|accion=poner_1|accion=poner_0"))
    falla("la máscara dos veces se rechaza",
          lambda: separar("PLC_1|DB1.w|mascara=1|mascara=2"))
    falla("algo que no es `<plc>|<tag>` se rechaza", lambda: separar("sin_barra"))
    falla("solo los sufijos, sin tag, se rechaza", lambda: separar("accion=poner_0"))

    print("\n--- 2 · Booleanos ---")
    for tipo in ("Boolean", "Bool", "BOOL"):
        vale(f"{tipo}: poner a 1", "poner_1", tipo, False, True)
        vale(f"{tipo}: poner a 0", "poner_0", tipo, True, False)
        vale(f"{tipo}: invertir un 1", "invertir", tipo, True, False)
        vale(f"{tipo}: invertir un 0", "invertir", tipo, False, True)
    falla("un booleano con máscara: error que lo dice",
          lambda: calcular(Operacion("poner_1", 1), "Boolean", False), "máscara")
    falla("invertir sin poder leer lo que vale: error",
          lambda: calcular(Operacion("invertir"), "Boolean", None), "leer")
    falla("«pulso» no es una escritura (son dos: 1 y luego 0)",
          lambda: calcular(Operacion("pulso"), "Boolean", False))

    print("\n--- 3 · Enteros sin máscara ---")
    for tipo in ("SByte", "Byte", "Int16", "UInt16", "Int32", "UInt32",
                 "Int64", "UInt64"):
        vale(f"{tipo}: poner a 1 es el número 1", "poner_1", tipo, 77, 1)
        vale(f"{tipo}: poner a 0 es el número 0", "poner_0", tipo, 77, 0)
        vale(f"{tipo}: invertir algo que vale es 0", "invertir", tipo, 77, 0)
        vale(f"{tipo}: invertir un 0 es 1", "invertir", tipo, 0, 1)
    vale("poner a 1 sin máscara no necesita leer", "poner_1", "Int16", None, 1)
    ck("...y la operación lo sabe",
       not Operacion("poner_1").necesita_leer and not Operacion("poner_0").necesita_leer
       and Operacion("invertir").necesita_leer and Operacion("poner_1", 1).necesita_leer
       and Operacion("poner_0", 1).necesita_leer)

    print("\n--- 4 · Enteros con máscara ---")
    vale("UInt16: poner a 1 los bits 0 y 2", "poner_1", "UInt16", 0x00F0, 0x00F5, 0x5)
    vale("UInt16: poner a 0 los bits 0 y 2", "poner_0", "UInt16", 0x00F5, 0x00F0, 0x5)
    vale("UInt16: invertir los bits 0 y 2", "invertir", "UInt16", 0xFFFF, 0xFFFA, 0x5)
    vale("UInt16: lo que ya estaba a 1 se queda a 1", "poner_1", "UInt16", 0xFFFF, 0xFFFF, 0x5)
    vale("UInt16: lo que ya estaba a 0 se queda a 0", "poner_0", "UInt16", 0, 0, 0x5)
    vale("Int16: el bit 15 a 1 sale negativo, no fuera de rango",
         "poner_1", "Int16", 0, -32768, 0x8000)
    vale("Int16: el bit 15 a 0 desde -1", "poner_0", "Int16", -1, 32767, 0x8000)
    vale("Int16: invertir el bit 15 de -32768", "invertir", "Int16", -32768, 0, 0x8000)
    vale("Int16: los demás bits de un negativo no se tocan",
         "poner_0", "Int16", -1, -2, 0x0001)
    vale("SByte: el bit 7", "poner_1", "SByte", 1, -127, 0x80)
    vale("Byte: el bit 7", "poner_1", "Byte", 1, 0x81, 0x80)
    vale("Int32: el bit 31", "poner_1", "Int32", 0, -2147483648, 0x80000000)
    vale("UInt32: el bit 31", "poner_1", "UInt32", 0, 0x80000000, 0x80000000)
    vale("Int64: el bit 63", "poner_1", "Int64", 0, -(1 << 63), 1 << 63)
    vale("UInt64: el bit 63", "poner_1", "UInt64", 0, 1 << 63, 1 << 63)
    vale("UInt64: todos los bits al revés", "invertir", "UInt64",
         0x0123456789ABCDEF, 0xFEDCBA9876543210, (1 << 64) - 1)
    vale("un valor que llega como real entero (7.0) se acepta",
         "poner_1", "UInt16", 7.0, 15, 0x8)
    falla("una máscara que no cabe en un Byte: error que dice los bits",
          lambda: calcular(Operacion("poner_1", 0x100), "Byte", 0), "8 bits")
    falla("una máscara que no cabe en un Int16",
          lambda: calcular(Operacion("poner_1", 0x10000), "Int16", 0), "16 bits")
    falla("con máscara y sin poder leer el valor: error",
          lambda: calcular(Operacion("poner_1", 1), "Int16", None), "leer")
    falla("con máscara y un valor que no es un entero: error",
          lambda: calcular(Operacion("poner_1", 1), "Int16", "hola"))
    falla("con máscara y un valor con decimales: error",
          lambda: calcular(Operacion("poner_1", 1), "Int16", 1.5))

    print("\n--- 5 · Reales y lo demás ---")
    for tipo in ("Float", "Double"):
        vale(f"{tipo}: poner a 1 es 1.0", "poner_1", tipo, 3.5, 1.0)
        vale(f"{tipo}: poner a 0 es 0.0", "poner_0", tipo, 3.5, 0.0)
        vale(f"{tipo}: invertir algo que vale es 0.0", "invertir", tipo, 3.5, 0.0)
        vale(f"{tipo}: invertir un 0.0 es 1.0", "invertir", tipo, 0.0, 1.0)
    falla("un real con máscara: error",
          lambda: calcular(Operacion("poner_1", 1), "Float", 0.0), "máscara")
    falla("un texto no admite reset",
          lambda: calcular(Operacion("poner_1"), "String", ""))
    falla("una fecha tampoco",
          lambda: calcular(Operacion("poner_0"), "DateTime", None))

    print(f"\n{HECHAS - FALLOS} de {HECHAS} comprobaciones bien."
          + ("" if not FALLOS else f"  {FALLOS} FALLARON."))
    return 1 if FALLOS else 0


if __name__ == "__main__":
    sys.exit(main())
