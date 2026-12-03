# -*- coding: utf-8 -*-
"""
tags_en_uso.py
==============
Qué variables de PLC USA de verdad el proyecto.

**Por qué existe.** Una CPU S7-1500 pone un tope al número de variables que
deja monitorizar por OPC UA (1.000 en una 1511/1513, 2.000 en una 1515/1516).
Un programa con 5.500 variables no cabe, y hasta ahora los MonitoredItems se
los quedaban las primeras del browse —los primeros DBs del programa—, fueran
las de la pantalla que mira el operario o reservas que nadie ha enlazado
nunca. El resto se enteraba de un cambio con segundos de retraso.

Con saber cuáles se usan, el reparto se hace con sentido (ver
`SubscriptionHandler._suscribir`): tiempo real para las que están en una
pantalla, en una regla de alarma o en un grupo del histórico; lectura por
turnos para las demás.

**De dónde sale.** De lo que ya hay guardado, sin preguntar a nadie. Cada
componente que referencia variables se apunta como FUENTE: una función que
devuelve claves `"<plc>|<tag>"`, el mismo formato que usan los widgets, las
alarmas y el histórico. Aquí solo se juntan y se reparten por PLC.

**Dos clases de uso.** No todo lo que se usa se usa igual:

  * PERMANENTE: lo necesita el servidor a todas horas, haya o no alguien
    mirando. Una regla de alarma, un grupo del histórico, una grabación. Si
    una de esas variables llega tarde, la alarma salta tarde o la curva sale
    con huecos. Van las primeras a por un MonitoredItem.
  * DE PANTALLA: está dibujada en alguna pantalla del proyecto. Solo importa
    que vaya rápido mientras esa pantalla esté abierta — y eso lo dice cada
    vista por su cuenta (`ConnectionManager.tags_a_la_vista`).

Se recalcula como mucho cada pocos segundos: recorrer cien pantallas no es
gratis y varios PLCs preguntan casi a la vez.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Set, Tuple

logger = logging.getLogger("tags_en_uso")

SEPARADOR = "|"
# Una clave de variable es corta. Un texto largo con una barra dentro (un
# HTML, un SVG incrustado) no lo es, y guardarlo solo gastaría memoria.
LARGO_MAXIMO = 400


def claves_en(nodo: Any, salida: Set[str]) -> None:
    """
    Añade a `salida` todo texto con forma de clave (`algo|algo`) que haya
    dentro de `nodo`, a cualquier profundidad.

    En profundidad y NO en una lista de campos conocidos (`variableId`,
    `enlaces`, las series de un trend, los parámetros de un faceplate…), por
    lo mismo que `ProjectStore.reemplazar_referencia`: cada widget nuevo
    guarda sus variables donde quiere, y una lista escrita a mano se
    quedaría atrás sin avisar. Que se cuele un texto que no es una variable
    («VÁLVULA | TIRC 06») no importa: quien pregunta solo se queda con los
    que existen en el catálogo de su PLC.
    """
    pila = [nodo]
    while pila:
        x = pila.pop()
        if isinstance(x, str):
            if SEPARADOR in x and len(x) <= LARGO_MAXIMO:
                salida.add(x)
        elif isinstance(x, dict):
            pila.extend(x.values())
        elif isinstance(x, (list, tuple)):
            pila.extend(x)


class TagsEnUso:
    """Junta las claves que usan las fuentes y las sirve por PLC."""

    def __init__(self, vigencia_s: float = 10.0) -> None:
        self._fuentes: List[
            Tuple[str, Callable[[], Iterable[str]], bool]] = []
        self._vigencia = vigencia_s
        self._por_plc: Dict[str, FrozenSet[str]] = {}
        self._permanentes: Dict[str, FrozenSet[str]] = {}
        self._calculado: float = 0.0          # 0 = nunca

    def agregar_fuente(self, nombre: str,
                       fuente: Callable[[], Iterable[str]],
                       permanente: bool = False) -> None:
        """
        Apunta una fuente. `fuente()` devuelve claves `"<plc>|<tag>"`; se la
        llama desde el bucle de eventos, así que debe ser rápida y no tocar
        disco ni red. Si falla, se ignora esa fuente en esa vuelta.

        `permanente`: lo que da esa fuente lo necesita el servidor a todas
        horas (alarmas, histórico, grabaciones), no solo cuando alguien lo
        mira. Ver la cabecera.
        """
        self._fuentes.append((nombre, fuente, permanente))
        self._calculado = 0.0

    def invalidar(self) -> None:
        """Fuerza a recalcular en la próxima consulta."""
        self._calculado = 0.0

    def de_plc(self, plc_id: str) -> FrozenSet[str]:
        """
        Lo que el proyecto referencia de ese PLC: nombres de tag (o node
        ids, si alguna fuente los guarda así). Puede traer nombres que el
        PLC ya no tiene; el que pregunta los cruza con su catálogo.
        """
        self._al_dia()
        return self._por_plc.get(plc_id, frozenset())

    def permanentes_de(self, plc_id: str) -> FrozenSet[str]:
        """
        De lo anterior, lo que el servidor necesita A TODAS HORAS: las
        variables de las alarmas, del histórico y de las grabaciones.
        """
        self._al_dia()
        return self._permanentes.get(plc_id, frozenset())

    def _al_dia(self) -> None:
        ahora = time.monotonic()
        if not self._calculado or ahora - self._calculado > self._vigencia:
            self._recalcular()
            self._calculado = ahora

    def _recalcular(self) -> None:
        por_plc: Dict[str, Set[str]] = {}
        permanentes: Dict[str, Set[str]] = {}
        for nombre, fuente, permanente in self._fuentes:
            try:
                for clave in fuente() or ():
                    if not isinstance(clave, str):
                        continue
                    plc, sep, tag = clave.partition(SEPARADOR)
                    if sep and plc and tag:
                        por_plc.setdefault(plc, set()).add(tag)
                        if permanente:
                            permanentes.setdefault(plc, set()).add(tag)
            except Exception as exc:  # noqa: BLE001
                logger.debug("La fuente '%s' no pudo decir qué variables "
                             "usa: %s", nombre, exc)
        self._por_plc = {plc: frozenset(tags) for plc, tags in por_plc.items()}
        self._permanentes = {plc: frozenset(tags)
                             for plc, tags in permanentes.items()}
