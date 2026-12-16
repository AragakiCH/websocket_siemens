# -*- coding: utf-8 -*-
"""
probar_envio_ws.py
==================
Comprueba cómo salen los mensajes del backend hacia las vistas: la cola por
cliente, los cambios agrupados (`/ws?lote=1`) y qué pasa con un cliente que
no recoge.

    python tools/probar_envio_ws.py

No necesita PLC, base de datos ni red: usa el `ConnectionManager` de verdad
con sockets de mentira que apuntan lo que reciben. Tarda unos segundos.

Lo que verifica:

  1. Orden                 · lo que se difunde llega a cada cliente en el
                             mismo orden, también mezclado con mensajes
                             personales (el snapshot inicial).
  2. Cliente de siempre    · sin `lote=1`, un mensaje por cambio, idéntico
                             al de antes.
  3. Cliente por lotes     · los cambios seguidos llegan en un marco `lote`;
                             lo que no es un cambio de valor no se agrupa ni
                             se adelanta; no más de un marco por periodo.
  4. Filtro por PLC        · `?plc=` sigue filtrando.
  5. Observadores          · historiador y alarmas ven todo, haya o no vistas.
  6. Cliente lento         · uno atascado no retrasa a los demás, y se le
                             suelta (con cierre 1011) en vez de acumular
                             memoria sin fin.
  7. Cliente que se va     · se da de baja sin contarlo como lento.
  8. Sin agrupar           · `PLC_WS_LOTE_MS=0` desactiva los lotes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from pathlib import Path
from typing import List, Optional

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from app.core import connection_manager as cm  # noqa: E402
from app.core.connection_manager import ConnectionManager  # noqa: E402

VERDE, ROJO, AMARILLO, GRIS, FIN = "\033[92m", "\033[91m", "\033[93m", "\033[90m", "\033[0m"
_fallos = 0


def ck(desc: str, cond: bool, extra: str = "") -> None:
    global _fallos
    if cond:
        print(f"  {VERDE}✓{FIN} {desc}" + (f" {GRIS}{extra}{FIN}" if extra else ""))
    else:
        _fallos += 1
        print(f"  {ROJO}✗ {desc}{FIN}" + (f" {ROJO}{extra}{FIN}" if extra else ""))


def titulo(t: str) -> None:
    print(f"\n{AMARILLO}{t}{FIN}")


class SocketFalso:
    """Lo mínimo de un WebSocket de Starlette, apuntando lo que le mandan."""

    def __init__(self, atasco: Optional[asyncio.Event] = None,
                 roto: bool = False) -> None:
        self.textos: List[str] = []
        self.momentos: List[float] = []
        self.aceptado = False
        self.cierre: Optional[int] = None
        self._atasco = atasco
        self._roto = roto

    async def accept(self) -> None:
        self.aceptado = True

    async def send_text(self, texto: str) -> None:
        if self._roto:
            raise RuntimeError("socket cerrado")
        if self._atasco is not None:
            await self._atasco.wait()
        self.textos.append(texto)
        self.momentos.append(time.monotonic())

    async def close(self, code: int = 1000) -> None:
        self.cierre = code

    def mensajes(self) -> List[dict]:
        """Todo lo recibido, con los lotes ya abiertos, en orden."""
        salida: List[dict] = []
        for t in self.textos:
            m = json.loads(t)
            if m.get("type") == "lote" and "tag" not in m:
                salida.extend(m["cambios"])
            else:
                salida.append(m)
        return salida


def cambio(n: int, plc: str = "p1") -> dict:
    return {"timestamp": "2026-01-01T00:00:00+00:00", "plc": plc,
            "tag": f"DB.x{n}", "value": n, "type": "Int16"}


async def _reposo(segundos: float = 0.25) -> None:
    await asyncio.sleep(segundos)


async def prueba_orden_y_compatibilidad() -> None:
    titulo("1-2 · Orden, y el cliente de siempre")
    man = ConnectionManager(lote_ms=50)
    viejo, nuevo = SocketFalso(), SocketFalso()
    await man.connect(viejo)
    await man.connect(nuevo, lote=True)

    await man.send_personal({"type": "snapshot", "tags": {}}, viejo)
    await man.send_personal({"type": "snapshot", "tags": {}}, nuevo)
    for i in range(500):
        await man.broadcast(cambio(i))
        if i == 249:
            await man.broadcast({"type": "status", "plc": "p1", "estado": "en_linea"})
    await man.broadcast({"type": "presence", "usuarios": []})
    await _reposo()

    esperado = [f"DB.x{i}" for i in range(500)]
    for nombre, s in (("de siempre", viejo), ("por lotes", nuevo)):
        ms = s.mensajes()
        ck(f"cliente {nombre}: llega todo y en orden",
           [m["tag"] for m in ms if "tag" in m] == esperado, f"{len(ms)} mensajes")
        ck(f"cliente {nombre}: el snapshot va primero y la presencia al final",
           ms[0].get("type") == "snapshot" and ms[-1].get("type") == "presence")
        pos = next(i for i, m in enumerate(ms) if m.get("type") == "status")
        ck(f"cliente {nombre}: el cambio de estado queda entre los cambios 249 y 250",
           ms[pos - 1].get("tag") == "DB.x249" and ms[pos + 1].get("tag") == "DB.x250")

    ck("cliente de siempre: un mensaje por cambio, sin marcos `lote`",
       len(viejo.textos) == 503
       and not any(t.startswith('{"type":"lote"') for t in viejo.textos),
       f"{len(viejo.textos)} marcos")
    ck("cliente de siempre: el texto es el mismo JSON de antes",
       json.loads(viejo.textos[1]) == cambio(0))
    lotes = [t for t in nuevo.textos if t.startswith('{"type":"lote"')]
    ck("cliente por lotes: 500 cambios en muy pocos marcos",
       0 < len(lotes) <= 4 and len(nuevo.textos) <= 10,
       f"{len(nuevo.textos)} marcos, {len(lotes)} de ellos lotes")
    await man.cerrar()


async def prueba_ritmo_de_lotes() -> None:
    titulo("3 · Un marco por periodo como mucho, y el primero sin espera")
    man = ConnectionManager(lote_ms=50)
    s = SocketFalso()
    await man.connect(s, lote=True)

    t0 = time.monotonic()
    await man.broadcast(cambio(0))
    await _reposo(0.02)
    ck("un cambio suelto tras la calma sale al momento y sin envolver",
       len(s.textos) == 1 and json.loads(s.textos[0]) == cambio(0),
       f"{(s.momentos[0] - t0) * 1000:.0f} ms" if s.momentos else "no llegó")

    # Medio segundo de cambios a razón de uno por milisegundo.
    inicio = len(s.textos)
    for i in range(1, 501):
        await man.broadcast(cambio(i))
        await asyncio.sleep(0.001)
    await _reposo()
    marcos = len(s.textos) - inicio
    huecos = [b - a for a, b in zip(s.momentos[inicio:], s.momentos[inicio + 1:])]
    ck("500 cambios repartidos en ~0,5 s llegan todos",
       [m["tag"] for m in s.mensajes()] == [f"DB.x{i}" for i in range(501)])
    ck("…en un puñado de marcos, no en 500", 3 <= marcos <= 40, f"{marcos} marcos")
    ck("entre marco y marco pasa al menos el periodo (50 ms, con margen)",
       bool(huecos) and min(huecos) >= 0.040,
       f"mínimo {min(huecos) * 1000:.0f} ms" if huecos else "")
    await man.cerrar()


async def prueba_filtro_y_observadores() -> None:
    titulo("4-5 · Filtro por PLC y observadores internos")
    man = ConnectionManager(lote_ms=50)
    vistos: List[dict] = []
    man.registrar_observador(vistos.append)

    await man.broadcast(cambio(1))
    ck("sin ninguna vista conectada, el observador recibe el mensaje igual",
       len(vistos) == 1)

    todo, solo_p2 = SocketFalso(), SocketFalso()
    await man.connect(todo, lote=True)
    await man.connect(solo_p2, plc_filter="p2", lote=True)
    for i in range(10):
        await man.broadcast(cambio(i, "p1"))
        await man.broadcast(cambio(i, "p2"))
    await man.broadcast({"type": "aviso_global"})
    await _reposo()
    ck("la vista sin filtro recibe los dos PLC",
       len([m for m in todo.mensajes() if "tag" in m]) == 20)
    ck("la vista con `?plc=p2` solo recibe p2 (y los mensajes globales)",
       {m.get("plc") for m in solo_p2.mensajes() if "tag" in m} == {"p2"}
       and len([m for m in solo_p2.mensajes() if "tag" in m]) == 10
       and solo_p2.mensajes()[-1] == {"type": "aviso_global"})
    ck("el observador los vio todos", len(vistos) == 22, str(len(vistos)))

    def roto(_m: dict) -> None:
        raise RuntimeError("observador roto")
    man.registrar_observador(roto)
    await man.broadcast(cambio(99))
    await _reposo(0.1)
    ck("un observador que falla no impide el envío",
       todo.mensajes()[-1]["tag"] == "DB.x99")
    await man.cerrar()


async def prueba_cliente_lento() -> None:
    titulo("6 · Un cliente atascado no frena a los demás")
    man = ConnectionManager(lote_ms=50)
    tapon = asyncio.Event()
    lento, sano = SocketFalso(atasco=tapon), SocketFalso()
    await man.connect(lento, lote=True)
    await man.connect(sano, lote=True)

    t0 = time.monotonic()
    for i in range(2000):
        await man.broadcast(cambio(i))
    reparto = time.monotonic() - t0
    await _reposo()
    ck("repartir 2.000 cambios no espera al atascado",
       reparto < 1.0, f"{reparto * 1000:.0f} ms")
    ck("el cliente sano los recibe todos",
       len(sano.mensajes()) == 2000, str(len(sano.mensajes())))
    ck("el atascado no ha recibido nada y sigue conectado (de momento)",
       not lento.textos and man.count() == 2)

    # Límite de cola pequeño para no tener que encolar 50.000 mensajes.
    original = cm.MAX_MENSAJES_EN_COLA
    cm.MAX_MENSAJES_EN_COLA = 300
    try:
        # A ritmo de planta (uno por milisegundo), no de golpe: el sano va
        # vaciando su cola cada periodo; el atascado la desborda.
        for i in range(400):
            await man.broadcast(cambio(i))
            await asyncio.sleep(0.001)
        await _reposo()
    finally:
        cm.MAX_MENSAJES_EN_COLA = original
    ck("al desbordar su cola se le suelta…", man.count() == 1, f"quedan {man.count()}")
    ck("…cerrándole el socket (1011) para que la vista reconecte sola",
       lento.cierre == 1011, str(lento.cierre))
    ck("…y queda contado en /health",
       man.resumen_envio()["descartados"] == 1, str(man.resumen_envio()))
    ck("el sano siguió recibiendo", len(sano.mensajes()) == 2400,
       str(len(sano.mensajes())))
    tapon.set()

    titulo("6b · Plazo de envío agotado")
    original_t = cm.TIMEOUT_ENVIO
    cm.TIMEOUT_ENVIO = 0.2
    try:
        tapon2 = asyncio.Event()
        colgado = SocketFalso(atasco=tapon2)
        await man.connect(colgado)
        await man.broadcast(cambio(1))
        await _reposo(0.6)
    finally:
        cm.TIMEOUT_ENVIO = original_t
    ck("un envío que no termina en el plazo también da de baja al cliente",
       man.count() == 1 and colgado.cierre == 1011
       and man.resumen_envio()["descartados"] == 2, str(man.resumen_envio()))
    await man.cerrar()


async def prueba_cliente_que_se_va() -> None:
    titulo("7 · Un cliente que cerró la pestaña")
    man = ConnectionManager(lote_ms=50)
    ido, sano = SocketFalso(roto=True), SocketFalso()
    await man.connect(ido)
    await man.connect(sano)
    await man.broadcast(cambio(1))
    await _reposo(0.1)
    ck("se le da de baja al primer envío fallido", man.count() == 1)
    ck("no cuenta como cliente lento",
       man.resumen_envio()["descartados"] == 0, str(man.resumen_envio()))
    ck("los demás reciben su mensaje", len(sano.textos) == 1)

    await man.disconnect(sano)
    ck("al desconectar no queda ninguna tarea de envío viva",
       man.count() == 0 and not man._canales)
    await man.broadcast(cambio(2))       # sin clientes: no debe fallar
    await man.cerrar()


async def prueba_sin_agrupar() -> None:
    titulo("8 · PLC_WS_LOTE_MS=0 desactiva los lotes")
    man = ConnectionManager(lote_ms=0)
    s = SocketFalso()
    await man.connect(s, lote=True)
    for i in range(50):
        await man.broadcast(cambio(i))
    await _reposo(0.1)
    ck("aunque el cliente pida lotes, recibe un mensaje por cambio",
       len(s.textos) == 50
       and not any(t.startswith('{"type":"lote"') for t in s.textos),
       f"{len(s.textos)} marcos")
    await man.cerrar()


async def principal() -> None:
    logging.basicConfig(level=logging.CRITICAL)
    await prueba_orden_y_compatibilidad()
    await prueba_ritmo_de_lotes()
    await prueba_filtro_y_observadores()
    await prueba_cliente_lento()
    await prueba_cliente_que_se_va()
    await prueba_sin_agrupar()


if __name__ == "__main__":
    asyncio.run(principal())
    print()
    if _fallos:
        print(f"{ROJO}{_fallos} comprobación(es) fallida(s).{FIN}")
        sys.exit(1)
    print(f"{VERDE}Todo correcto.{FIN}")
