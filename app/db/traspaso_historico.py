# -*- coding: utf-8 -*-
"""
traspaso_historico.py
=====================
Pasar el HISTÓRICO de una base a otra, directamente, sin fichero por medio.

QUÉ RESUELVE
------------
El histórico es lo que llena la base. SQL Server Express tiene un tope de
tamaño por base de datos; PostgreSQL no (el límite es el disco). Cambiar de
motor para el histórico es razonable, pero «exportar a un .zip e importar»
(`migracion_datos.py`) no sirve para esto: mete todo en UNA transacción,
busca cada fila por su clave antes de insertarla y guarda en memoria el
mapa de ids. Con las recetas son mil filas; con el histórico son cientos
de millones.

Esto copia las tablas del histórico de una conexión dada de alta a otra,
por lotes, en segundo plano, mientras el programa sigue funcionando.

LO QUE HACE
-----------
  1. Qué tablas: `plc_prg` y las de los grupos del historizador que guardan
     en la conexión de origen.
  2. De cada tabla, lee por `id` de 5.000 en 5.000 filas (va por la clave
     primaria: no recorre nada) y las inserta en el destino, cada lote en su
     transacción.
  3. Al terminar puede APUNTAR LOS GRUPOS del historizador al destino, para
     que lo nuevo se guarde ya allí. Antes y después de moverlos da una
     pasada más, y así no se queda fuera lo que se guardó mientras copiaba.

SE PUEDE PARAR Y SEGUIR, Y REPETIR, SIN DUPLICAR NADA
-----------------------------------------------------
No hay fichero de «por dónde iba». Al empezar se BUSCA: como la copia va en
orden de `id`, lo que ya está en el destino es siempre un tramo inicial del
origen, y el punto donde acaba se encuentra por bisección —una treintena de
consultas de una fila— comprobando si la lectura (mismo tag, mismo
instante) está o no en el destino. Parar a medias, que se vaya la luz,
reiniciar el programa o pulsar «Empezar» otra vez una semana después: en
todos los casos sigue justo donde se quedó.

NO BORRA NADA
-------------
El origen no se toca: solo se lee. Las filas siguen en SQL Server hasta que
alguien decida otra cosa.

LO QUE NO SE LLEVA
------------------
Recetas, alarmas y cuentas. Ocupan poco, tienen claves que renumerar, y
para eso está «Migrar datos de la base» (el .zip), que sí sirve entre
motores distintos.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple

from sqlalchemy import text

from app.db.sql_driver import (
    _nombre_seguro,
    a_utc,
    ts_local_para_motor,
    ts_para_motor,
    zona_almacen,
)

logger = logging.getLogger("traspaso_historico")

# Filas por lote. Cada lote es una lectura por clave primaria y una
# transacción de inserción: lo bastante grande para ir rápido, lo bastante
# pequeño para que cancelar sea inmediato y un fallo pierda poco.
LOTE = 5000

TABLA_PRINCIPAL = "plc_prg"

# Campos lógicos que se copian (ver `SqlDriver.ALIAS_HISTORICO`). `ts_local`
# no se copia: se vuelve a calcular a partir de `ts`, que es el que manda.
CAMPOS_TEXTO = ("plc", "programa", "tag", "valor_texto", "tipo")


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat()


class TraspasoHistorico:
    """El trabajo de copia. Hay uno por servidor y solo corre uno a la vez."""

    def __init__(self, db_manager, historizador, settings) -> None:
        self._db = db_manager
        self._hist = historizador
        self._settings = settings
        self._tarea: Optional[asyncio.Task] = None
        self._parar = False
        self._ritmo: Deque[Tuple[float, int]] = deque(maxlen=40)
        self._estado: Dict[str, Any] = {"estado": "nunca", "tablas": []}

    # ------------------------------------------------------------------ #
    # Lo que ve la pantalla
    # ------------------------------------------------------------------ #
    def en_curso(self) -> bool:
        return self._tarea is not None and not self._tarea.done()

    def resumen(self) -> Dict[str, Any]:
        e = dict(self._estado)
        e["tablas"] = [dict(t) for t in self._estado.get("tablas", [])]
        e["en_curso"] = self.en_curso()
        # Velocidad de los últimos lotes y lo que falta a ese ritmo.
        filas_s = 0.0
        if len(self._ritmo) >= 2:
            dt = self._ritmo[-1][0] - self._ritmo[0][0]
            filas = sum(n for _, n in list(self._ritmo)[1:])
            filas_s = filas / dt if dt > 0 else 0.0
        e["filas_s"] = round(filas_s, 1) if e["en_curso"] else 0.0
        faltan = sum(max(0, (t.get("id_max") or 0) - (t.get("ultimo_id") or 0))
                     for t in e["tablas"] if t.get("estado") in ("pendiente", "en_curso"))
        e["faltan_aprox"] = faltan
        e["restante_s"] = (round(faltan / filas_s) if filas_s > 0 and e["en_curso"]
                           else None)
        return e

    # ------------------------------------------------------------------ #
    # Empezar y parar
    # ------------------------------------------------------------------ #
    async def iniciar(self, origen: str, destino: str, mover_grupos: bool,
                      quien: str = "") -> Dict[str, Any]:
        if self.en_curso():
            return {"ok": False, "mensaje": "Ya hay un traspaso en marcha."}
        origen, destino = (origen or "").strip(), (destino or "").strip()
        if not origen or not destino:
            return {"ok": False, "mensaje": "Elige la base de origen y la de destino."}
        if origen == destino:
            return {"ok": False,
                    "mensaje": "El origen y el destino son la misma conexión."}
        conexiones = {c["db_id"]: c for c in self._db.listar_conexiones()}
        for db_id in (origen, destino):
            if db_id not in conexiones:
                return {"ok": False, "mensaje": f"No existe la conexión «{db_id}»."}
        # Dos conexiones distintas que apuntan a LA MISMA base: copiar una
        # tabla sobre sí misma no acabaría nunca (cada fila copiada es una
        # fila nueva que copiar).
        def firma(c: dict) -> tuple:
            return (c.get("motor"), (c.get("host") or "").lower(),
                    c.get("puerto"), (c.get("base_datos") or "").lower())
        if firma(conexiones[origen]) == firma(conexiones[destino]):
            return {"ok": False,
                    "mensaje": "Las dos conexiones apuntan a la misma base de datos."}

        try:
            d_origen = await self._db._driver_de(origen)
            d_destino = await self._db._driver_de(destino)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "mensaje": f"No se pudo abrir la conexión: {exc}"}

        self._parar = False
        self._ritmo.clear()
        self._estado = {
            "estado": "en_curso", "origen": origen, "destino": destino,
            "motor_origen": d_origen.motor, "motor_destino": d_destino.motor,
            "mover_grupos": bool(mover_grupos), "quien": quien,
            "inicio": _ahora(), "fin": None, "fase": "Preparando…",
            "tablas": [], "copiadas": 0, "grupos_movidos": [], "error": "",
        }
        self._tarea = asyncio.create_task(
            self._correr(d_origen, d_destino, origen, destino, bool(mover_grupos)))
        return {"ok": True, **self.resumen()}

    async def cancelar(self) -> Dict[str, Any]:
        if not self.en_curso():
            return {"ok": True, **self.resumen()}
        self._parar = True
        try:
            await asyncio.wait_for(asyncio.shield(self._tarea), timeout=30)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, **self.resumen()}

    async def stop(self) -> None:
        """Al cerrar el servidor: que no quede un lote a medias."""
        if self.en_curso():
            await self.cancelar()

    # ------------------------------------------------------------------ #
    # El trabajo
    # ------------------------------------------------------------------ #
    def _tablas_de(self, origen: str) -> List[str]:
        tablas = [TABLA_PRINCIPAL]
        for g in getattr(self._hist, "grupos", {}).values():
            if g.db_id == origen and g.tabla not in tablas:
                tablas.append(g.tabla)
        return tablas

    async def _correr(self, d_origen, d_destino, origen: str, destino: str,
                      mover_grupos: bool) -> None:
        e = self._estado
        try:
            copias: List[_CopiaTabla] = []
            for nombre in self._tablas_de(origen):
                info = {"tabla": nombre, "estado": "pendiente", "aviso": "",
                        "id_min": None, "id_max": None, "ultimo_id": None,
                        "copiadas": 0, "ya_estaban": 0}
                e["tablas"].append(info)
                copia = _CopiaTabla(self, d_origen, d_destino, nombre, info)
                if await copia.preparar():
                    copias.append(copia)

            if not copias:
                e["estado"] = "error"
                e["error"] = ("No hay ninguna tabla de histórico que copiar: "
                              + "; ".join(f"{t['tabla']}: {t['aviso']}"
                                          for t in e["tablas"]))
                return

            for copia in copias:
                if self._parar:
                    break
                e["fase"] = f"Copiando {copia.nombre}…"
                await copia.copiar()

            if not self._parar and mover_grupos:
                # Los grupos pasan a guardar en el destino, y después se da
                # OTRA pasada: lo que se escribió en el origen entre el
                # último lote y este instante también tiene que llegar.
                e["fase"] = "Apuntando los grupos del historizador al destino…"
                movidos = self._hist.mover_grupos(
                    origen, destino, [c.nombre for c in copias])
                e["grupos_movidos"] = movidos
                # Lo que el historizador tuviera en vuelo hacia el origen.
                await asyncio.sleep(1.5)
                for copia in copias:
                    e["fase"] = f"Últimas filas de {copia.nombre}…"
                    await copia.copiar()

            if self._parar:
                e["estado"] = "cancelado"
                e["fase"] = "Parado. Al volver a empezar sigue donde se quedó."
            else:
                e["estado"] = "terminado"
                e["fase"] = "Terminado."
        except asyncio.CancelledError:
            e["estado"] = "cancelado"
            e["fase"] = "Parado. Al volver a empezar sigue donde se quedó."
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("El traspaso del histórico falló")
            e["estado"] = "error"
            e["error"] = (f"{type(exc).__name__}: {exc}" if str(exc)
                          else type(exc).__name__)
            e["fase"] = ("Se paró por un error. Lo copiado hasta aquí está "
                         "bien; al volver a empezar sigue donde se quedó.")
        finally:
            e["fin"] = _ahora()
            logger.info("Traspaso del histórico %s → %s: %s (%d filas).",
                        origen, destino, e["estado"], e.get("copiadas", 0))


class _CopiaTabla:
    """La copia de UNA tabla del histórico entre dos drivers."""

    def __init__(self, trabajo: TraspasoHistorico, d_origen, d_destino,
                 nombre: str, info: Dict[str, Any]) -> None:
        self.trabajo = trabajo
        self.o = d_origen
        self.d = d_destino
        self.nombre = nombre
        self.tabla = _nombre_seguro(nombre)
        self.info = info
        self.zona_tabla = zona_almacen()
        self.zona_planta = trabajo._settings.zona_horaria()
        self.mapa_o: Dict[str, str] = {}
        self.mapa_d: Dict[str, str] = {}
        self.sql_leer = ""
        self.sql_insertar = ""
        self.sql_existe = ""
        self.cols_o: List[str] = []

    # ---- Preparar ------------------------------------------------------
    async def _columnas(self, driver) -> List[dict]:
        try:
            return await driver.listar_columnas(self.nombre)
        except Exception:  # noqa: BLE001
            return []

    def _omitir(self, motivo: str) -> bool:
        self.info["estado"] = "omitida"
        self.info["aviso"] = motivo
        return False

    async def preparar(self) -> bool:
        cols_o = await self._columnas(self.o)
        if not cols_o:
            return self._omitir("no existe en la base de origen")
        cols_d = await self._columnas(self.d)
        if not cols_d:
            return self._omitir(
                "no existe en la base de destino. Créala allí primero: "
                "Configuración → Bases de datos → «Crear o poner al día las tablas»")
        nombres_o = [c["nombre"] for c in cols_o]
        nombres_d = [c["nombre"] for c in cols_d]
        if "id" not in [n.lower() for n in nombres_o]:
            return self._omitir("no tiene columna «id» por la que recorrerla")
        self.mapa_o = self.o.mapa_insert_historico(nombres_o)
        self.mapa_d = self.d.mapa_insert_historico(nombres_d)
        for campo in ("ts", "tag"):
            if campo not in self.mapa_o or campo not in self.mapa_d:
                return self._omitir(f"le falta la columna «{campo}»: no es una "
                                    f"tabla de histórico")

        # Se leen del origen solo los campos que el destino puede guardar.
        self.campos = [c for c in self.mapa_d
                       if c != "ts_local" and c in self.mapa_o]
        self.cols_o = ["id"] + [self.mapa_o[c] for c in self.campos]
        n = LOTE
        lista = ", ".join(self.cols_o)
        self.sql_leer = self.o.sql_primeras(
            lista, f"FROM {self.tabla} WHERE id > :desde ORDER BY id", n)
        self.sql_una = self.o.sql_primeras(
            lista, f"FROM {self.tabla} WHERE id >= :desde ORDER BY id", 1)
        self.sql_insertar = self.d.sql_insert_historico(self.nombre, self.mapa_d)
        tipo_tag = next((c.get("tipo", "") for c in cols_d
                         if c["nombre"] == self.mapa_d["tag"]), "")
        self.sql_existe = self.d.sql_primeras(
            self.mapa_d["ts"],
            f"FROM {self.tabla} WHERE {self.mapa_d['tag']} = "
            f"{self.d.marca_texto('tag', tipo_tag)} AND {self.mapa_d['ts']} = :ts", 1)

        # El primer y el último `id`, cada uno con SU consulta de una fila.
        # `SELECT MIN(id), MAX(id)` parece lo mismo y no lo es: pedidos
        # juntos, SQL Server y SQLite recorren la tabla entera para
        # calcularlos (con 169 millones de filas, minutos); por separado,
        # cada uno es ir a un extremo de la clave primaria.
        primero = await self.o.leer_crudo(self.o.sql_primeras(
            "id", f"FROM {self.tabla} ORDER BY id", 1))
        ultimo = await self.o.leer_crudo(self.o.sql_primeras(
            "id", f"FROM {self.tabla} ORDER BY id DESC", 1))
        id_min = primero[0][0] if primero else None
        id_max = ultimo[0][0] if ultimo else None
        if id_min is None:
            self.info.update(estado="hecha", aviso="vacía en el origen",
                             id_min=0, id_max=0, ultimo_id=0)
            return False
        self.info.update(id_min=int(id_min), id_max=int(id_max))

        self.trabajo._estado["fase"] = (
            f"Buscando por dónde iba {self.nombre}…")
        desde = await self._donde_seguir(int(id_min), int(id_max))
        self.info["ultimo_id"] = desde
        # Aproximado: los ids suelen ir seguidos.
        self.info["ya_estaban"] = max(0, desde - int(id_min) + 1)
        return True

    # ---- Dónde seguir --------------------------------------------------
    def _fila_destino(self, fila) -> Optional[Dict[str, Any]]:
        """Una fila del origen, lista para insertarse en el destino."""
        valores = dict(zip(self.campos, fila[1:]))
        ts = valores.get("ts")
        if isinstance(ts, datetime):
            instante = ts if ts.tzinfo else ts.replace(tzinfo=self.zona_tabla)
        else:
            instante = a_utc(ts)
        if instante is None or valores.get("tag") in (None, ""):
            return None       # sin instante o sin tag no es una lectura
        motor = self.d.motor
        salida: Dict[str, Any] = {}
        for campo in self.mapa_d:
            if campo == "ts":
                salida[campo] = ts_para_motor(instante, motor)
            elif campo == "ts_local":
                salida[campo] = ts_local_para_motor(instante, motor, self.zona_planta)
            elif campo == "valor_num":
                v = valores.get(campo)
                try:
                    salida[campo] = float(v) if v is not None else None
                except (TypeError, ValueError):
                    salida[campo] = None
            else:
                v = valores.get(campo)
                salida[campo] = str(v) if v is not None else None
        return salida

    async def _esta_en_destino(self, fila) -> bool:
        destino = self._fila_destino(fila)
        if destino is None:
            return True      # una fila que no se copia cuenta como «ya está»
        r = await self.d.leer_crudo(
            self.sql_existe, {"tag": destino["tag"], "ts": destino["ts"]})
        return bool(r)

    async def _donde_seguir(self, id_min: int, id_max: int) -> int:
        """
        El último `id` del origen que YA está en el destino (o `id_min - 1`).

        La copia va en orden de `id`, así que lo copiado es un tramo inicial
        y su final se encuentra por bisección.
        """
        vacia = not await self.d.leer_crudo(
            self.d.sql_primeras(self.mapa_d["ts"], f"FROM {self.tabla}", 1))
        if vacia:
            return id_min - 1
        bajo, alto = id_min, id_max + 1      # el primero que falta está en [bajo, alto]
        while bajo < alto:
            medio = (bajo + alto) // 2
            r = await self.o.leer_crudo(self.sql_una, {"desde": medio})
            if not r or int(r[0][0]) >= alto:
                alto = medio
            elif await self._esta_en_destino(r[0]):
                bajo = int(r[0][0]) + 1
            else:
                alto = medio
        return bajo - 1

    # ---- Copiar --------------------------------------------------------
    async def copiar(self) -> None:
        info = self.info
        trabajo = self.trabajo
        info["estado"] = "en_curso"
        desde = int(info["ultimo_id"])
        while not trabajo._parar:
            lote = await self.o.leer_crudo(self.sql_leer, {"desde": desde})
            if not lote:
                break
            # La conversión es trabajo de CPU: fuera del bucle de eventos,
            # para que el runtime en vivo no note que se está copiando.
            filas = await asyncio.to_thread(
                lambda: [f for f in map(self._fila_destino, lote) if f is not None])
            if filas:
                async with self.d._engine.begin() as conn:
                    await conn.execute(text(self.sql_insertar), filas)
            desde = int(lote[-1][0])
            info["ultimo_id"] = desde
            info["copiadas"] += len(filas)
            if desde > (info.get("id_max") or 0):
                info["id_max"] = desde      # el origen siguió creciendo
            trabajo._estado["copiadas"] += len(filas)
            trabajo._ritmo.append((time.monotonic(), len(filas)))
            if len(lote) < LOTE:
                break
        info["estado"] = "pendiente" if trabajo._parar else "hecha"
