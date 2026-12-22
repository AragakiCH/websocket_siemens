# -*- coding: utf-8 -*-
"""
escritura_store.py
==================
QUÉ tags se puede escribir, y DENTRO DE QUÉ LÍMITES.

POR QUÉ EXISTE UNA LISTA BLANCA
-------------------------------
Un servidor OPC UA declara escribibles muchísimas más variables de las que
tiene sentido tocar desde un HMI. Basta con que alguien enlace un slider al
tag equivocado —o que se cuele un `full_name` mal escrito en una receta— para
mandar un valor a una variable que gobierna algo que no debía moverse. Y a
diferencia de una lectura mal enlazada, esto no se descubre mirando la
pantalla: se descubre en la máquina.

Así que la regla es al revés de lo habitual: **nada es escribible hasta que
alguien lo habilita a mano**, dejando por escrito quién lo hizo y con qué
límites. Habilitar un tag es una decisión de ingeniería, no un efecto
secundario de arrastrar un widget.

Los límites `minimo`/`maximo` son la segunda red. El tipo ya lo valida
`drivers/escritura.py` —que un Int16 no desborde—, pero que un valor quepa en
un Int16 no significa que la máquina lo admita: 32000 cabe de sobra en el tag
de una consigna de temperatura cuyo máximo real son 90 °C.

Formato: un único JSON en `datos/escritura_permitida.json`. Un solo fichero y
no uno por tag, al contrario que los widgets, porque esto se lee ENTERO en
cada escritura para validar, y son decenas de entradas, no miles.

«HABILITAR TAMBIÉN LAS VARIABLES NUEVAS» (1.6.2)
------------------------------------------------
La regla de arriba tiene una excepción que se elige POR PLC y a propósito.
En planta: se pulsó «Habilitar todas», semanas después se cargó en el PLC un
programa con bloques nuevos, y sus variables se leían pero no dejaban
escribir. «Habilitar todas» era una foto del día en que se pulsó; quien la
pulsa espera que siga valiendo para lo que venga.

Así que cada PLC guarda si sus variables NUEVAS se habilitan solas
(`automatico`). Se activa al dejar habilitadas todas las de ese PLC con
«Habilitar todas», se apaga con «Deshabilitar todas», y tiene su interruptor
en Configuración → Escritura. Un PLC en el que se habilita tag a tag sigue
como siempre: nada nuevo entra sin que alguien lo decida.

Qué es «nueva»: una variable escribible que aparece en el catálogo recién
descubierto y no estaba en el anterior. Una que alguien deshabilitó a mano
NO es nueva, y se queda deshabilitada: mientras el PLC está en este modo se
apunta (`apartados`) lo que se deshabilita, para que no vuelva a entrar sola
ni siquiera si un descubrimiento a medias la hace «aparecer» otra vez.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger("escritura_store")

NOMBRE_FICHERO = "escritura_permitida.json"


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _numero_o_none(v: object) -> Optional[float]:
    """Un límite que venga de un fichero: número, o nada si no lo es."""
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


@dataclass
class TagEscribible:
    """Un tag habilitado para escritura, con sus límites."""

    plc_id: str
    tag: str                      # full_name, como lo ve el resto del sistema
    node_id: str = ""
    data_type: str = ""
    minimo: Optional[float] = None
    maximo: Optional[float] = None
    # Texto que se le enseña a quien va a escribir. Para que el diálogo de
    # confirmación pueda decir "Consigna de temperatura de la Cuba 1" en vez
    # de "DB_snap7.setpoint_temp".
    descripcion: str = ""
    habilitado_por: str = ""
    habilitado_en: str = ""
    actualizado_en: str = ""

    def clave(self) -> str:
        return f"{self.plc_id}|{self.tag}"

    def publico(self) -> dict:
        return asdict(self)


class ErrorDeRango(ValueError):
    """El valor está fuera de los límites configurados para ese tag."""


class TagNoEscribible(PermissionError):
    """Ese tag no está en la lista blanca."""


class EscrituraStore:
    """Lee y escribe la lista blanca en `datos/escritura_permitida.json`."""

    def __init__(self, carpeta: Optional[str] = None) -> None:
        if carpeta:
            self.carpeta = Path(carpeta)
        else:
            try:
                from app.config.rutas import resolver_carpeta_datos
                self.carpeta = resolver_carpeta_datos()
            except Exception:  # noqa: BLE001
                self.carpeta = Path(__file__).resolve().parents[2] / "datos"
        self.carpeta.mkdir(parents=True, exist_ok=True)
        self.ruta = self.carpeta / NOMBRE_FICHERO

        self.tags: Dict[str, TagEscribible] = {}
        # plc_id -> ¿se habilitan solas sus variables nuevas? Que un PLC no
        # esté aquí significa «nadie lo ha decidido todavía», que no es lo
        # mismo que `False`: ver `al_cambiar_catalogo`.
        self.automatico: Dict[str, bool] = {}
        # plc_id -> tags deshabilitados A MANO con el modo automático puesto.
        # Esos no vuelven a habilitarse solos.
        self.apartados: Dict[str, set] = {}
        self.cargar()

    # ------------------------------------------------------------------ #
    def cargar(self) -> int:
        """
        Relee el fichero.

        Si está corrupto se arranca con la lista VACÍA, no con lo que se
        pudiera rescatar. Aquí "vacío" significa "no se puede escribir en
        nada", que es el fallo seguro: un fichero a medio parsear podría dejar
        habilitado un tag sin sus límites, y eso es peor que no poder escribir.
        """
        self.tags = {}
        self.automatico = {}
        self.apartados = {}
        if not self.ruta.is_file():
            return 0
        try:
            doc = json.loads(self.ruta.read_text("utf-8"))
            for fila in doc.get("tags", []):
                t = TagEscribible(**fila)
                self.tags[t.clave()] = t
            auto = doc.get("automatico")
            if isinstance(auto, dict):
                self.automatico = {str(k): v for k, v in auto.items()
                                   if isinstance(v, bool)}
            apart = doc.get("apartados")
            if isinstance(apart, dict):
                self.apartados = {
                    str(k): {str(t) for t in v}
                    for k, v in apart.items() if isinstance(v, list) and v}
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "La lista de tags escribibles está corrupta (%s). Se arranca "
                "SIN permitir ninguna escritura, que es el fallo seguro. "
                "Revisa %s", exc, self.ruta)
            self.tags = {}
            self.automatico = {}
            self.apartados = {}
        logger.info("Tags habilitados para escritura: %d.", len(self.tags))
        return len(self.tags)

    def _escribir(self) -> None:
        """Escritura atómica: `.tmp` + rename, nunca un fichero a medias."""
        doc = {
            "version": 1,
            "actualizado_en": _ahora_iso(),
            "tags": [asdict(t) for t in self.tags.values()],
            "automatico": dict(sorted(self.automatico.items())),
            "apartados": {p: sorted(t) for p, t in sorted(self.apartados.items())
                          if t},
        }
        tmp = self.ruta.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.ruta)

    # ------------------------------------------------------------------ #
    def listar(self, plc_id: str = "") -> List[dict]:
        tags = sorted(self.tags.values(), key=lambda t: (t.plc_id, t.tag))
        return [t.publico() for t in tags if not plc_id or t.plc_id == plc_id]

    def obtener(self, plc_id: str, tag: str) -> Optional[TagEscribible]:
        return self.tags.get(f"{plc_id}|{tag}")

    def habilitar(
        self,
        plc_id: str,
        tag: str,
        node_id: str = "",
        data_type: str = "",
        minimo: Optional[float] = None,
        maximo: Optional[float] = None,
        descripcion: str = "",
        usuario: str = "",
    ) -> TagEscribible:
        """Habilita un tag para escritura, o actualiza sus límites."""
        if not plc_id or not tag:
            raise ValueError("Hacen falta el plc_id y el tag.")

        if minimo is not None and maximo is not None and minimo > maximo:
            raise ValueError(
                f"El mínimo ({minimo}) es mayor que el máximo ({maximo}): "
                f"con esos límites no se podría escribir ningún valor."
            )

        anterior = self.tags.get(f"{plc_id}|{tag}")
        entrada = TagEscribible(
            plc_id=plc_id, tag=tag, node_id=node_id, data_type=data_type,
            minimo=minimo, maximo=maximo, descripcion=descripcion,
            habilitado_por=(anterior.habilitado_por if anterior else usuario) or usuario,
            habilitado_en=(anterior.habilitado_en if anterior else _ahora_iso()),
            actualizado_en=_ahora_iso(),
        )
        self.tags[entrada.clave()] = entrada
        self.apartados.get(plc_id, set()).discard(tag)
        self._escribir()
        logger.info("Tag '%s' del PLC '%s' habilitado para escritura por %s "
                    "(rango %s..%s).", tag, plc_id, usuario or "?", minimo, maximo)
        return entrada

    def habilitar_lote(self, plc_id: str, entradas: List[dict], usuario: str = "") -> int:
        """
        Habilita varios tags de un PLC de una vez y guarda el fichero UNA vez.

        `entradas`: `[{tag, node_id, data_type}]`, ya comprobadas contra el PLC
        por quien llama. Un tag que YA estaba habilitado conserva sus límites,
        su descripción y quién lo habilitó: «habilitar todas» no puede borrar
        los topes que alguien puso a mano.

        Si una entrada trae `minimo`, `maximo` o `descripcion` (un proyecto
        importado), se aplican al tag NUEVO; un mínimo mayor que el máximo
        se descarta —se habilita sin límites— en vez de tumbar el lote.
        """
        if not plc_id:
            raise ValueError("Hace falta el plc_id.")
        nuevos = 0
        ahora = _ahora_iso()
        apartados = self.apartados.get(plc_id, set())
        apartados_antes = len(apartados)
        for e in entradas:
            tag = e.get("tag") or ""
            if not tag:
                continue
            apartados.discard(tag)
            clave = f"{plc_id}|{tag}"
            if clave in self.tags:
                continue
            minimo = _numero_o_none(e.get("minimo"))
            maximo = _numero_o_none(e.get("maximo"))
            if minimo is not None and maximo is not None and minimo > maximo:
                minimo = maximo = None
            self.tags[clave] = TagEscribible(
                plc_id=plc_id, tag=tag, node_id=e.get("node_id") or "",
                data_type=e.get("data_type") or "", minimo=minimo, maximo=maximo,
                descripcion=str(e.get("descripcion") or ""),
                habilitado_por=usuario, habilitado_en=ahora,
                actualizado_en=ahora,
            )
            nuevos += 1
        if nuevos or len(apartados) != apartados_antes:
            self._escribir()
        if nuevos:
            logger.info("%d tag(s) del PLC '%s' habilitados para escritura por %s "
                        "(en lote).", nuevos, plc_id, usuario or "?")
        return nuevos

    def deshabilitar_lote(self, plc_id: str, tags: List[str]) -> int:
        """Quita varios tags de la lista blanca y guarda UNA vez. Devuelve cuántos."""
        quitados = 0
        for tag in tags:
            if self.tags.pop(f"{plc_id}|{tag}", None) is not None:
                quitados += 1
                self._apartar(plc_id, tag)
        if quitados:
            self._escribir()
            logger.info("%d tag(s) del PLC '%s' YA NO son escribibles (en lote).",
                        quitados, plc_id)
        return quitados

    def deshabilitar(self, plc_id: str, tag: str) -> bool:
        clave = f"{plc_id}|{tag}"
        if clave not in self.tags:
            return False
        del self.tags[clave]
        self._apartar(plc_id, tag)
        self._escribir()
        logger.info("Tag '%s' del PLC '%s' YA NO es escribible.", tag, plc_id)
        return True

    def _apartar(self, plc_id: str, tag: str) -> None:
        """Con el modo automático puesto, lo deshabilitado no vuelve solo."""
        if self.automatico.get(plc_id):
            self.apartados.setdefault(plc_id, set()).add(tag)

    # ------------------------------------------------------------------ #
    # Variables nuevas habilitadas solas (ver la cabecera del módulo)
    # ------------------------------------------------------------------ #
    def es_automatico(self, plc_id: str) -> bool:
        """¿Las variables nuevas de ese PLC se habilitan solas?"""
        return self.automatico.get(plc_id) is True

    def fijar_automatico(self, plc_id: str, activo: bool, usuario: str = "") -> bool:
        """
        Decide si las variables nuevas de ese PLC se habilitan solas.
        Devuelve si cambió algo.
        """
        if not plc_id:
            raise ValueError("Hace falta el plc_id.")
        activo = bool(activo)
        if self.automatico.get(plc_id) is activo:
            return False
        self.automatico[plc_id] = activo
        if not activo:
            # Sin el modo no hay nada que entre solo, así que no hay nada
            # que recordar; y al volver a activarlo se empieza de cero.
            self.apartados.pop(plc_id, None)
        self._escribir()
        logger.info("PLC '%s': las variables nuevas %s para escritura (%s).",
                    plc_id,
                    "se habilitan solas" if activo else "YA NO se habilitan solas",
                    usuario or "?")
        return True

    def todas_habilitadas(self, plc_id: str, escribibles: List[str]) -> bool:
        """¿Están habilitadas TODAS esas variables (y hay alguna)?"""
        return bool(escribibles) and all(
            f"{plc_id}|{tag}" in self.tags for tag in escribibles)

    def al_cambiar_catalogo(self, plc_id: str, anteriores: List[dict],
                            actuales: List[dict],
                            usuario: str = "automático") -> int:
        """
        El PLC acaba de descubrir su catálogo: habilita las variables nuevas
        si ese PLC lo tiene pedido. Devuelve cuántas habilitó.

        `anteriores` y `actuales`: las variables ESCRIBIBLES del catálogo de
        antes y del de ahora, `[{tag, node_id, data_type}]`.

        LA PRIMERA VEZ (instalaciones que vienen de una versión sin esta
        opción) nadie ha decidido nada para ese PLC. Se decide una sola vez
        y se deja escrito: si TODAS las variables que se conocían estaban
        habilitadas, es que se pulsó «Habilitar todas», y las nuevas entran;
        si no, alguien eligió tag a tag y no se toca nada. A partir de ahí
        solo lo cambia una persona.
        """
        if not plc_id:
            return 0
        if plc_id not in self.automatico:
            self.fijar_automatico(
                plc_id,
                self.todas_habilitadas(plc_id, [e.get("tag") or "" for e in anteriores]),
                usuario="deducido de lo que ya había")
        if not self.automatico.get(plc_id):
            return 0
        conocidas = {e.get("tag") for e in anteriores}
        apartados = self.apartados.get(plc_id, set())
        nuevas = [e for e in actuales
                  if e.get("tag") and e.get("tag") not in conocidas
                  and e.get("tag") not in apartados]
        if not nuevas:
            return 0
        return self.habilitar_lote(plc_id, nuevas, usuario=usuario)

    # ------------------------------------------------------------------ #
    def validar(self, plc_id: str, tag: str, valor: object) -> TagEscribible:
        """
        Comprueba que el tag esté habilitado y que el valor esté en su rango.

        Devuelve la entrada, o lanza `TagNoEscribible` / `ErrorDeRango`.
        """
        entrada = self.obtener(plc_id, tag)
        if entrada is None:
            raise TagNoEscribible(
                f"El tag '{tag}' del PLC '{plc_id}' no está habilitado para "
                f"escritura. Habilítalo primero en Configuración → Escritura, "
                f"indicando sus límites."
            )

        # Los límites solo aplican a valores numéricos. Un booleano o un texto
        # no tienen "rango", y comparar `True > 5` en Python daría False sin
        # error, dejando pasar en silencio algo que no se estaba validando.
        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            return entrada

        if entrada.minimo is not None and valor < entrada.minimo:
            raise ErrorDeRango(
                f"{valor} está por debajo del mínimo permitido para '{tag}' "
                f"({entrada.minimo})."
            )
        if entrada.maximo is not None and valor > entrada.maximo:
            raise ErrorDeRango(
                f"{valor} supera el máximo permitido para '{tag}' "
                f"({entrada.maximo})."
            )
        return entrada

    def estado(self) -> dict:
        return {
            "num_tags": len(self.tags),
            "fichero": str(self.ruta),
            "automatico": sorted(p for p, v in self.automatico.items() if v),
            "por_plc": {
                plc: sum(1 for t in self.tags.values() if t.plc_id == plc)
                for plc in sorted({t.plc_id for t in self.tags.values()})
            },
        }
