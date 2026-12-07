# -*- coding: utf-8 -*-
"""
traspaso_historico.py
=====================
Pasar una base de datos ENTERA a otra, directamente, sin fichero por medio:
de SQL Server a PostgreSQL, por ejemplo.

(El fichero conserva el nombre de su primera versión, que solo pasaba el
histórico. Ahora lo pasa todo.)

QUÉ RESUELVE
------------
SQL Server Express tiene un tope de tamaño por base de datos; PostgreSQL no
(el límite es el disco). Para cambiar de motor hay que llevarse lo que hay,
y «exportar a un .zip e importar» (`migracion_datos.py`) no sirve para una
base grande: mete todo en UNA transacción, busca cada fila por su clave
antes de insertarla y renumera los ids. Con las recetas son mil filas; con
el histórico son cientos de millones.

LO QUE HACE, SIN QUE NADIE TENGA QUE PREPARAR NADA
--------------------------------------------------
  1. CREA LAS TABLAS en la base de destino, si no están: las del HMI
     (cuentas, alarmas, recetas, `plc_prg`) con el mismo esquema que crea el
     asistente, y las de los grupos del historizador.
  2. COPIA TODAS LAS TABLAS, en el orden que piden sus claves foráneas:
       · las del HMI, CON SUS MISMOS `id`. Es lo que hace que todo lo que
         apunta a una fila —los widgets de receta de las pantallas, el
         evento de una alarma a su regla, quién creó qué— siga apuntando a
         la misma después del cambio, sin renumerar nada;
       · `plc_prg` y las tablas de histórico de los grupos, por lotes;
       · cualquier OTRA tabla que haya en la base de origen, copiando su
         estructura (lo mejor que se puede entre motores) y sus filas.
  3. Opcionalmente, CAMBIA: la conexión que usaba el programa pasa a ser la
     base nueva y la antigua se queda guardada aparte, como respaldo. Como
     los `id` son los mismos, el programa sigue funcionando sin tocar las
     pantallas.

SE PUEDE PARAR Y SEGUIR, Y REPETIR, SIN DUPLICAR NADA
-----------------------------------------------------
Las tablas grandes se copian en orden de `id` y se sigue desde el último
que haya en el destino. Las pequeñas se repasan enteras cada vez (lo que
falta se inserta, lo que cambió se actualiza). Parar a medias, un corte de
luz o volver a pulsar una semana después: sigue donde se quedó.

NO BORRA NADA
-------------
El origen solo se lee.

LO QUE SE NIEGA A HACER
-----------------------
  * Copiar sobre una base que ya tiene datos PROPIOS (otras cuentas, otras
    recetas con los mismos `id`): los mezclaría. Para eso está el .zip, que
    fusiona.
  * Copiar sobre la base que el programa YA está usando tras un cambio:
    pisaría lo nuevo con lo viejo.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Deque, Dict, List, Optional, Tuple

from sqlalchemy import text

from app.db.migracion_datos import TABLAS, Tabla
from app.db.sql_driver import (
    _nombre_seguro,
    a_utc,
    ts_local_para_motor,
    ts_para_motor,
    zona_almacen,
)

logger = logging.getLogger("traspaso_historico")

# Filas por lote en las tablas grandes. Cada lote es una lectura por clave
# primaria y una transacción de inserción: lo bastante grande para ir rápido,
# lo bastante pequeño para que parar sea inmediato y un fallo pierda poco.
LOTE = 5000
# En las pequeñas, que se repasan fila a fila (insertar o actualizar).
LOTE_PEQUEÑO = 1000

TABLA_PRINCIPAL = "plc_prg"

# Tablas del propio motor que aparecen al listar y no son de nadie.
TABLAS_DEL_MOTOR = {"sysdiagrams", "sqlite_sequence", "sqlite_stat1",
                    "spatial_ref_sys", "geography_columns", "geometry_columns"}

# Hasta cuántas filas se copia de un tirón una tabla ajena sin clave por la
# que recorrerla.
MAX_FILAS_SIN_CLAVE = 200_000


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat()


def _corto(exc: Any, largo: int = 220) -> str:
    """El mensaje de un error de base de datos, sin la sentencia ni la URL de ayuda."""
    texto = str(exc).split("\n[SQL")[0].split("[SQL:")[0].strip()
    texto = texto.split(">: ", 1)[-1] if "<class '" in texto else texto
    return texto[:largo]


class ErrorTraspaso(Exception):
    """Algo que impide seguir y que hay que contarle a quien lo lanzó."""

    def __init__(self, mensaje: str, codigo: str = "") -> None:
        super().__init__(mensaje)
        self.codigo = codigo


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
        # A quién avisar cuando el programa cambia de base (el CRUD guarda
        # qué columnas tiene cada tabla de cada conexión, por ejemplo).
        self.al_cambiar: List[Any] = []
        # La cuenta de administrador del destino, si la dieron. Vive lo que
        # dura la copia y solo en memoria: ni se guarda ni sale por la API.
        self._admin: Tuple[str, str] = ("", "")

    # ------------------------------------------------------------------ #
    # Lo que ve la pantalla
    # ------------------------------------------------------------------ #
    def en_curso(self) -> bool:
        return self._tarea is not None and not self._tarea.done()

    def resumen(self) -> Dict[str, Any]:
        e = dict(self._estado)
        e["tablas"] = [dict(t) for t in self._estado.get("tablas", [])]
        e["en_curso"] = self.en_curso()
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
    # La marca de «esta base es ya la que usa el programa»
    # ------------------------------------------------------------------ #
    def _ruta_marcas(self):
        return self._db.store.carpeta / "traspaso_base.json"

    def _marcas(self) -> Dict[str, Any]:
        try:
            return json.loads(self._ruta_marcas().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def _marcar_activa(self, firma: str, desde: str) -> None:
        marcas = self._marcas()
        marcas[firma] = {"activa_desde": _ahora(), "venia_de": desde}
        try:
            self._ruta_marcas().write_text(
                json.dumps(marcas, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo guardar la marca del cambio de base: %s", exc)

    @staticmethod
    def _firma(c: dict) -> str:
        return "|".join(str(x or "").lower() for x in (
            c.get("motor"), c.get("host"), c.get("puerto"), c.get("base_datos")))

    # ------------------------------------------------------------------ #
    # Empezar y parar
    # ------------------------------------------------------------------ #
    async def iniciar(self, origen: str, destino: str, mover_grupos: bool = False,
                      quien: str = "", cambiar: bool = False,
                      admin_usuario: str = "", admin_password: str = "") -> Dict[str, Any]:
        if self.en_curso():
            return {"ok": False, "mensaje": "Ya hay una copia en marcha."}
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
        # tabla sobre sí misma no tiene sentido.
        if self._firma(conexiones[origen]) == self._firma(conexiones[destino]):
            return {"ok": False,
                    "mensaje": "Las dos conexiones apuntan a la misma base de datos."}
        marca = self._marcas().get(self._firma(conexiones[destino]))
        if marca:
            return {"ok": False, "codigo": "destino_activo",
                    "mensaje": "Esa base es ya la que usa el programa (se cambió a "
                               f"ella el {marca.get('activa_desde', '')[:10]}). Copiar "
                               "encima los datos de la anterior pisaría lo nuevo."}

        try:
            d_origen = await self._db._driver_de(origen)
            d_destino = await self._db._driver_de(destino)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "mensaje": f"No se pudo abrir la conexión: {exc}"}

        def rotulo(c: dict) -> str:
            return f"{c.get('nombre') or c['db_id']} · {c.get('etiqueta_motor') or c.get('motor')}"

        self._parar = False
        self._ritmo.clear()
        self._estado = {
            "estado": "en_curso", "origen": origen, "destino": destino,
            # Con su nombre de AHORA: si la copia acaba cambiando de base,
            # estos ids pasan a significar otra cosa y la pantalla tiene
            # que seguir diciendo de dónde a dónde se copió.
            "nombre_origen": rotulo(conexiones[origen]),
            "nombre_destino": rotulo(conexiones[destino]),
            "motor_origen": d_origen.motor, "motor_destino": d_destino.motor,
            "mover_grupos": bool(mover_grupos), "cambiar": bool(cambiar),
            "quien": quien, "inicio": _ahora(), "fin": None,
            "fase": "Preparando…", "tablas": [], "copiadas": 0,
            "grupos_movidos": [], "cambio": None, "error": "", "codigo": "",
        }
        self._tarea = asyncio.create_task(self._correr(
            origen, destino, bool(mover_grupos), bool(cambiar),
            admin_usuario or "", admin_password or "",
            self._firma(conexiones[destino]), self._firma(conexiones[origen])))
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
    def _info(self, nombre: str, clase: str) -> Dict[str, Any]:
        info = {"tabla": nombre, "clase": clase, "estado": "pendiente",
                "aviso": "", "id_min": None, "id_max": None, "ultimo_id": None,
                "copiadas": 0, "actualizadas": 0, "ya_estaban": 0}
        self._estado["tablas"].append(info)
        return info

    async def _crear_tablas(self, destino: str, d_origen, d_destino,
                            tablas_grupos: List[str],
                            admin_usuario: str, admin_password: str) -> None:
        """Las tablas del HMI y las de los grupos, si faltan en el destino."""
        r = await self._db.asegurar_esquema(destino)
        faltan = await self._faltan(d_destino)
        detalle = "; ".join(_corto(x) for x in (r.get("fallos") or [])[:1])
        if faltan and admin_usuario:
            ra = await self._db.actualizar_esquema_admin(
                destino, admin_usuario=admin_usuario, admin_password=admin_password)
            if not ra.get("ok") and ra.get("mensaje"):
                detalle = str(ra["mensaje"])
            faltan = await self._faltan(d_destino)
        if faltan:
            raise ErrorTraspaso(
                "No se pudieron crear las tablas en la base de destino ("
                + ", ".join(faltan) + "). "
                + ("Con esa cuenta de administrador tampoco se pudo. "
                   if admin_usuario else
                   "El usuario de esa conexión no tiene permiso para crear "
                   "tablas: escribe abajo la cuenta de administrador de esa "
                   "base (postgres, sa, root…) y vuelve a empezar. Solo se usa "
                   "para crearlas y no se guarda. ")
                + (f"Detalle: {_corto(detalle, 300)}" if detalle else ""),
                "sin_permiso_tablas")

        async def crear(driver, tabla: str) -> None:
            # Un grupo puede guardar en una tabla con la forma de `plc_prg`
            # (plc_id, programa, ts_local) o con la forma corta de los grupos
            # (plc). La del destino se crea con la MISMA forma que la del
            # origen; si no, sus filas no cabrían.
            como_plc_prg = any(c["nombre"].lower() == "plc_id"
                               for c in await self._columnas(d_origen, tabla))
            if como_plc_prg:
                sentencias = [s.replace(TABLA_PRINCIPAL, _nombre_seguro(tabla))
                              for n, s in driver.ddl_esquema_hmi("")
                              if n == TABLA_PRINCIPAL or n.startswith("idx_" + TABLA_PRINCIPAL)]
            else:
                sentencias = driver.ddl_tabla_historico(tabla)
            for sentencia in sentencias:
                try:
                    await driver._ejecutar_interno(sentencia)
                except Exception as exc:  # noqa: BLE001
                    t = str(exc).lower()
                    if "already exists" in t or "duplicate key name" in t:
                        continue
                    raise

        for tabla in tablas_grupos:
            if await self._columnas(d_destino, tabla):
                continue
            try:
                await crear(d_destino, tabla)
            except Exception as exc:  # noqa: BLE001
                if not admin_usuario:
                    logger.warning("No se pudo crear %s en el destino: %s", tabla, exc)
                    continue
                try:
                    async with self._con_admin(destino) as admin:
                        await crear(admin, tabla)
                except Exception as exc2:  # noqa: BLE001
                    logger.warning("No se pudo crear %s en el destino: %s", tabla, exc2)
        if admin_usuario:
            await self._dar_permisos(destino)

    # ------------------------------------------------------------------ #
    # La cuenta de administrador del destino, cuando hace falta
    # ------------------------------------------------------------------ #
    def _con_admin(self, destino: str):
        """Una conexión al destino con la cuenta de administrador prestada."""
        from contextlib import asynccontextmanager

        from app.db.sql_driver import SqlDriver

        usuario, password = self._admin

        @asynccontextmanager
        async def abrir():
            c = self._db.store.conexiones[destino]
            opciones = {k: v for k, v in dict(c.opciones or {}).items()
                        if k.lower() not in ("trusted_connection", "trustedconnection")}
            driver = SqlDriver(motor=c.motor, host=c.host, puerto=c.puerto,
                               base_datos=c.base_datos, usuario=usuario,
                               password=password, opciones=opciones)
            await driver.connect()
            try:
                yield driver
            finally:
                await driver.disconnect()
        return abrir()

    async def _dar_permisos(self, destino: str) -> None:
        """
        PostgreSQL: las tablas que crea el administrador son SUYAS, y el
        usuario de la conexión no puede ni leerlas hasta que se le da
        permiso. (En SQL Server y MySQL el permiso es de la base entera.)
        """
        c = self._db.store.conexiones[destino]
        if c.motor != "postgresql" or not c.usuario or c.usuario == self._admin[0]:
            return
        usuario = c.usuario.replace('"', '""')
        try:
            async with self._con_admin(destino) as admin:
                for sentencia in (
                    f'GRANT USAGE ON SCHEMA public TO "{usuario}"',
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES "
                    f'IN SCHEMA public TO "{usuario}"',
                    "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES "
                    f'IN SCHEMA public TO "{usuario}"',
                ):
                    await admin._ejecutar_interno(sentencia)
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudieron dar los permisos en el destino: %s", exc)

    @staticmethod
    async def _columnas(driver, tabla: str) -> List[dict]:
        """
        Las columnas de una tabla (`[]` si no existe): nombre, tipo y, en las
        de fecha, si guardan la zona horaria. Eso último no sale en el texto
        del tipo (PostgreSQL dice «TIMESTAMP» para las dos) y es justo lo que
        decide qué hay que darle al motor.
        """
        from sqlalchemy import inspect

        def mirar(conn_sync):
            return [{"nombre": c["name"], "tipo": str(c["type"]),
                     "zona": bool(getattr(c["type"], "timezone", False))}
                    for c in inspect(conn_sync).get_columns(tabla)]

        try:
            async with driver._engine.connect() as conn:
                return await conn.run_sync(mirar)
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    async def _solo_tablas(driver) -> List[str]:
        """Las tablas de la base, sin las vistas (una vista no se copia)."""
        from sqlalchemy import inspect

        async with driver._engine.connect() as conn:
            return sorted(await conn.run_sync(
                lambda c: inspect(c).get_table_names()))

    async def _faltan(self, driver) -> List[str]:
        return [t.nombre for t in TABLAS if not await self._columnas(driver, t.nombre)]

    async def _plan(self, origen: str, d_origen, d_destino) -> List["_Copia"]:
        """Qué se copia y en qué orden."""
        plan: List[_Copia] = []
        nombres_hmi = [t.nombre for t in TABLAS]
        de_grupos = [g.tabla for g in getattr(self._hist, "grupos", {}).values()
                     if g.db_id == origen and g.tabla not in nombres_hmi]
        de_grupos = list(dict.fromkeys(de_grupos))

        for t in TABLAS:
            if not await self._columnas(d_origen, t.nombre):
                self._info(t.nombre, "hmi").update(
                    estado="omitida", aviso="no existe en la base de origen")
                continue
            clase = _CopiaGrande if t.historico else _CopiaPequeña
            plan.append(clase(self, d_origen, d_destino, t.nombre,
                              self._info(t.nombre, "historico" if t.historico else "hmi"),
                              tabla=t))
        await self._lo_pequeño_primero(plan, d_origen)
        for nombre in de_grupos:
            if not await self._columnas(d_origen, nombre):
                continue
            plan.append(_CopiaGrande(self, d_origen, d_destino, nombre,
                                     self._info(nombre, "historico")))
        try:
            todas = await self._solo_tablas(d_origen)
        except Exception:  # noqa: BLE001
            todas = []
        vistas = {n.lower() for n in nombres_hmi + de_grupos}
        for nombre in todas:
            if nombre.lower() in vistas or nombre.lower() in TABLAS_DEL_MOTOR:
                continue
            plan.append(_CopiaAjena(self, d_origen, d_destino, nombre,
                                    self._info(nombre, "otra")))
        return plan

    async def _lo_pequeño_primero(self, plan: List["_Copia"], d_origen) -> None:
        """
        El histórico puede tardar horas; las cuentas, las recetas y las
        alarmas, segundos. Que no esperen detrás de él.

        El orden de `TABLAS` pone `plc_prg` el segundo porque dos tablas
        pueden apuntar a una lectura suya (`plc_prg_id`). Casi nunca lo
        hacen: si en el origen no hay NINGÚN enlace de esos, el histórico se
        deja para el final. Si lo hay, se respeta el orden de las claves.
        """
        grandes = [c for c in plan if isinstance(c, _CopiaGrande)]
        if not grandes:
            return
        for copia in plan:
            if copia.meta is None or TABLA_PRINCIPAL not in copia.meta.fks.values():
                continue
            for columna, padre in copia.meta.fks.items():
                if padre != TABLA_PRINCIPAL:
                    continue
                try:
                    hay = await d_origen.leer_crudo(d_origen.sql_primeras(
                        "id", f"FROM {copia.tabla} WHERE {columna} IS NOT NULL", 1))
                except Exception:  # noqa: BLE001
                    hay = [1]            # ante la duda, el orden seguro
                if hay:
                    return
        for copia in grandes:
            plan.remove(copia)
            plan.append(copia)
        orden = {c.nombre: i for i, c in enumerate(plan)}
        self._estado["tablas"].sort(key=lambda t: orden.get(t["tabla"], -1))

    async def _pasada(self, plan: List["_Copia"]) -> None:
        """Una vuelta por todas las tablas del plan."""
        e = self._estado
        ids_cambiados: set = set()        # tablas cuyos id NO se conservaron
        for copia in plan:
            if self._parar:
                return
            if copia.info["estado"] == "omitida":
                continue
            e["fase"] = f"Copiando {copia.nombre}…"
            copia.sin_enlace_a = ids_cambiados
            try:
                if not copia.preparada:
                    if not await copia.preparar():
                        continue
                    e["fase"] = f"Copiando {copia.nombre}…"
                await copia.copiar()
            except ErrorTraspaso:
                raise
            except Exception as exc:  # noqa: BLE001
                if copia.info["clase"] != "otra":
                    raise
                # Una tabla ajena que no se deja copiar no para lo demás.
                logger.warning("La tabla %s no se pudo copiar: %s", copia.nombre, exc)
                copia.info.update(estado="omitida",
                                  aviso=f"no se pudo copiar: {_corto(exc, 160)}")
            if getattr(copia, "ids_distintos", False):
                ids_cambiados.add(copia.nombre)

    async def _ultimas_filas(self, plan: List["_Copia"],
                             d_origen=None, d_destino=None) -> None:
        """
        Lo que se guardó en las tablas de histórico en el último instante,
        justo al cambiar de base o de conexión los grupos.

        Una tabla que estaba VACÍA no llegó a prepararse (no había por dónde
        empezar): se prepara aquí, por si en ese rato entró algo.
        """
        for copia in plan:
            if not isinstance(copia, _CopiaGrande) or copia.info["estado"] == "omitida":
                continue
            if d_origen is not None:
                copia.o, copia.d = d_origen, d_destino
            self._estado["fase"] = f"Últimas filas de {copia.nombre}…"
            if not copia.preparada and not await copia.preparar():
                continue
            await copia.copiar()

    async def _correr(self, origen: str, destino: str, mover_grupos: bool,
                      cambiar: bool, admin_usuario: str, admin_password: str,
                      firma_destino: str, firma_origen: str) -> None:
        e = self._estado
        self._admin = (admin_usuario, admin_password)
        try:
            d_origen = await self._db._driver_de(origen)
            d_destino = await self._db._driver_de(destino)

            e["fase"] = "Creando las tablas en la base nueva…"
            nombres_hmi = [t.nombre for t in TABLAS]
            de_grupos = list(dict.fromkeys(
                g.tabla for g in getattr(self._hist, "grupos", {}).values()
                if g.db_id == origen and g.tabla not in nombres_hmi))
            await self._crear_tablas(destino, d_origen, d_destino, de_grupos,
                                     admin_usuario, admin_password)

            plan = await self._plan(origen, d_origen, d_destino)
            await self._pasada(plan)

            if not self._parar and cambiar:
                # Segunda pasada, corta: lo que se guardó mientras duraba la
                # primera. Y entonces el cambio.
                e["fase"] = "Repasando lo que cambió mientras se copiaba…"
                for copia in plan:
                    if isinstance(copia, _CopiaPequeña):
                        copia.preparada = False      # se repasan enteras
                await self._pasada([c for c in plan if not isinstance(c, _CopiaAjena)])
                if not self._parar:
                    e["fase"] = "Cambiando el programa a la base nueva…"
                    cambio = await self._db.cambiar_base(origen, destino)
                    e["cambio"] = cambio
                    self._marcar_activa(firma_destino, firma_origen)
                    # Los grupos que ya guardaban en la conexión nueva (se
                    # movieron antes) siguen a la base: ahora es la de siempre.
                    self._hist.mover_grupos(destino, cambio["activa_id"])
                    self._hist.olvidar_columnas()
                    for avisar in self.al_cambiar:
                        try:
                            avisar()
                        except Exception:  # noqa: BLE001
                            logger.exception("Un aviso del cambio de base falló")
                    # Lo que se escribió en la base anterior en ese instante.
                    await asyncio.sleep(1.5)
                    try:
                        d_viejo = await self._db._driver_de(cambio["anterior_id"])
                        d_nuevo = await self._db._driver_de(cambio["activa_id"])
                        await self._ultimas_filas(plan, d_viejo, d_nuevo)
                    except Exception as exc:  # noqa: BLE001
                        # El cambio YA está hecho y lo copiado está bien: que
                        # este repaso final falle no lo convierte en un error.
                        logger.warning("El repaso final tras el cambio de base "
                                       "no se completó: %s", exc)
            elif not self._parar and mover_grupos:
                e["fase"] = "Apuntando los grupos del historizador al destino…"
                grandes = [c.nombre for c in plan
                           if isinstance(c, _CopiaGrande) and c.info["estado"] != "omitida"]
                e["grupos_movidos"] = self._hist.mover_grupos(origen, destino, grandes)
                await asyncio.sleep(1.5)
                await self._ultimas_filas(plan)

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
        except ErrorTraspaso as exc:
            e["estado"] = "error"
            e["error"] = str(exc)
            e["codigo"] = exc.codigo
            e["fase"] = "No se pudo empezar." if not e.get("copiadas") else "Se paró."
        except Exception as exc:  # noqa: BLE001
            logger.exception("La copia de la base falló")
            e["estado"] = "error"
            e["error"] = (f"{type(exc).__name__}: {_corto(exc, 400)}" if str(exc)
                          else type(exc).__name__)
            e["fase"] = ("Se paró por un error. Lo copiado hasta aquí está "
                         "bien; al volver a empezar sigue donde se quedó.")
        finally:
            self._admin = ("", "")
            e["fin"] = _ahora()
            for t in e["tablas"]:
                if t["estado"] == "en_curso":
                    t["estado"] = "pendiente"
            logger.info("Copia de la base %s → %s: %s (%d filas).",
                        origen, destino, e["estado"], e.get("copiadas", 0))


# ====================================================================== #
# Convertir un valor al tipo de la columna de destino
# ====================================================================== #
def _convertidor(tipo: str, motor: str, zona_tabla, zona_planta,
                 es_fecha: bool = False, ajena: bool = False,
                 con_zona: bool = False):
    """
    La función que deja un valor leído del origen listo para una columna de
    destino de ese `tipo` (el texto que da `listar_columnas`).

    Hace falta porque cada motor devuelve y espera cosas distintas: SQLite
    da los booleanos como 0/1 y las fechas como texto, SQL Server da fechas
    sin zona que están en la hora del almacén, PostgreSQL las quiere con
    zona… Se decide UNA vez por columna, no en cada fila.

    `es_fecha`: la columna guarda un instante aunque su tipo no lo diga (en
    SQLite las fechas son TEXT). `ajena`: la tabla no es del programa, y una
    fecha sin zona se deja tal cual en vez de leerla en la hora del almacén.
    `con_zona`: la columna de destino guarda la zona (TIMESTAMPTZ).
    """
    t = (tipo or "").lower()
    if es_fecha or "timestamp" in t or "datetime" in t:
        con_zona = motor == "postgresql" and con_zona
        sin_zona_pg = motor == "postgresql" and not con_zona

        def fecha(v):
            if v is None or v == "":
                return None
            if ajena and not con_zona:
                # Tabla de otro: una fecha sin zona es lo que es. No se le
                # supone la hora del almacén ni se mueve.
                if isinstance(v, str):
                    if motor == "sqlite":
                        return v
                    try:
                        v = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
                    except ValueError:
                        return None
                if isinstance(v, datetime) and v.tzinfo is None:
                    return v.isoformat(sep=" ") if motor == "sqlite" else v
            if isinstance(v, datetime):
                inst = v if v.tzinfo else v.replace(tzinfo=zona_tabla)
            elif isinstance(v, date):
                return v
            else:
                inst = a_utc(v)
                if inst is None:
                    return None
            if sin_zona_pg:
                return ts_local_para_motor(inst, motor, zona_planta)
            return ts_para_motor(inst, motor)
        return fecha
    if "bool" in t or t in ("bit", "tinyint(1)"):
        def booleano(v):
            if v is None or isinstance(v, bool):
                return v
            try:
                return bool(int(v))
            except (TypeError, ValueError):
                return str(v).strip().lower() in ("true", "t", "si", "sí", "yes")
        return booleano
    if any(x in t for x in ("double", "float", "real", "numeric", "decimal")):
        def numero(v):
            if v is None:
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        return numero
    if "int" in t or "serial" in t:
        def entero(v):
            if v is None:
                return None
            if isinstance(v, bool):
                return int(v)
            if isinstance(v, int):
                return v
            try:
                return int(v)
            except (TypeError, ValueError):
                return None
        return entero
    if "char" in t or "text" in t or "clob" in t or "string" in t:
        def texto(v):
            if v is None or isinstance(v, str):
                return v
            if isinstance(v, (bytes, bytearray)):
                return bytes(v).decode("utf-8", "replace")
            if isinstance(v, datetime):
                return v.isoformat(sep=" ")
            return str(v)
        return texto
    if "date" == t:
        return lambda v: (v.date() if isinstance(v, datetime) else v)
    return lambda v: (float(v) if isinstance(v, Decimal) else v)


# ====================================================================== #
# Las copias
# ====================================================================== #
class _Copia:
    """Lo común a la copia de una tabla, sea de la clase que sea."""

    def __init__(self, trabajo: TraspasoHistorico, d_origen, d_destino,
                 nombre: str, info: Dict[str, Any], tabla: Optional[Tabla] = None) -> None:
        self.trabajo = trabajo
        self.o = d_origen
        self.d = d_destino
        self.nombre = nombre
        try:
            self.tabla = _nombre_seguro(nombre)
        except Exception:  # noqa: BLE001
            self.tabla = nombre      # una tabla ajena: se cita al usarla
        self.info = info
        self.meta = tabla
        self.preparada = False
        self.ids_distintos = False
        self.sin_enlace_a: set = set()
        self.zona_tabla = zona_almacen()
        self.zona_planta = trabajo._settings.zona_horaria()
        self.cols: List[str] = []            # columnas comunes (nombre en destino)
        self.cols_o: List[str] = []          # las mismas, con el nombre del origen
        self.conv: List[Any] = []

    def _omitir(self, motivo: str) -> bool:
        self.info["estado"] = "omitida"
        self.info["aviso"] = motivo
        return False

    async def _emparejar_columnas(self) -> bool:
        cols_o = await self.trabajo._columnas(self.o, self.nombre)
        cols_d = await self.trabajo._columnas(self.d, self.nombre)
        if not cols_o:
            return self._omitir("no existe en la base de origen")
        if not cols_d:
            return self._omitir("no existe en la base de destino y no se pudo crear")
        por_nombre = {c["nombre"].lower(): c["nombre"] for c in cols_o}
        fechas = set(self.meta.fechas) if self.meta is not None else {"ts", "ts_local"}
        self.cols, self.cols_o, self.conv = [], [], []
        for c in cols_d:
            origen = por_nombre.get(c["nombre"].lower())
            if origen is None:
                continue          # columna nueva en el destino: queda en su valor por defecto
            self.cols.append(c["nombre"])
            self.cols_o.append(origen)
            self.conv.append(_convertidor(
                c.get("tipo", ""), self.d.motor, self.zona_tabla, self.zona_planta,
                es_fecha=c["nombre"].lower() in fechas, con_zona=bool(c.get("zona"))))
        if "id" not in [c.lower() for c in self.cols]:
            return self._omitir("no tiene columna «id» por la que recorrerla")
        # El id, el primero: las lecturas lo esperan en la posición 0.
        i = [c.lower() for c in self.cols].index("id")
        for lista in (self.cols, self.cols_o, self.conv):
            lista.insert(0, lista.pop(i))
        return True

    def _fila(self, fila) -> Dict[str, Any]:
        salida = {c: conv(v) for c, conv, v in zip(self.cols, self.conv, fila)}
        # Enlaces a una tabla cuyos id no se pudieron conservar: apuntarían a
        # otra fila. Mejor sin enlace (son opcionales) que mal enlazados.
        if self.meta is not None and self.sin_enlace_a:
            for columna, padre in self.meta.fks.items():
                if padre in self.sin_enlace_a and columna in salida:
                    salida[columna] = None
        if self.nombre == TABLA_PRINCIPAL or "ts_local" in salida:
            # `ts_local` no se copia: se recalcula de `ts`, que es el que manda.
            ts = salida.get("ts")
            if "ts_local" in salida and ts is not None:
                inst = a_utc(ts) if not isinstance(ts, datetime) else (
                    ts if ts.tzinfo else ts.replace(tzinfo=self.zona_tabla))
                if inst is not None:
                    salida["ts_local"] = ts_local_para_motor(
                        inst, self.d.motor, self.zona_planta)
        return salida

    async def _extremo(self, driver, ultimo: bool) -> Optional[int]:
        """Primer o último `id` de la tabla: cada uno, una consulta de una fila."""
        r = await driver.leer_crudo(driver.sql_primeras(
            "id", f"FROM {self.tabla} ORDER BY id{' DESC' if ultimo else ''}", 1))
        return int(r[0][0]) if r else None

    def _sql_insertar(self) -> str:
        lista = ", ".join(self.cols)
        marcas = ", ".join(f":{c}" for c in self.cols)
        return f"INSERT INTO {self.tabla} ({lista}) VALUES ({marcas})"

    async def _insertar(self, filas: List[Dict[str, Any]]) -> None:
        """Inserta CON su `id`, en una transacción."""
        if not filas:
            return
        if self.d.motor != "mssql":
            async with self.d._engine.begin() as conn:
                await conn.execute(text(self._sql_insertar()), filas)
            return
        # SQL Server no deja escribir en una columna IDENTITY salvo que se
        # pida, y se pide por sesión y por tabla (solo una a la vez). Hay que
        # quitarlo SIEMPRE, también si el lote falla: la conexión vuelve al
        # pool y la siguiente tabla no podría pedirlo.
        async with self.d._engine.connect() as conn:
            await conn.execute(text(f"SET IDENTITY_INSERT {self.tabla} ON"))
            try:
                await conn.execute(text(self._sql_insertar()), filas)
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
            finally:
                try:
                    await conn.execute(text(f"SET IDENTITY_INSERT {self.tabla} OFF"))
                    await conn.commit()
                except Exception:  # noqa: BLE001
                    pass

    async def _ajustar_contador(self) -> None:
        """
        Que el próximo `id` que reparta el destino vaya DESPUÉS de los copiados.

        Solo PostgreSQL lo necesita: su secuencia no se entera de los ids que
        se insertan a mano, y el primer INSERT normal chocaría con uno de
        ellos. SQL Server, MySQL y SQLite avanzan solos.
        """
        if self.d.motor != "postgresql":
            return
        sql = (f"SELECT setval(pg_get_serial_sequence('{self.tabla}', 'id'), "
               f"GREATEST((SELECT COALESCE(MAX(id), 1) FROM {self.tabla}), 1))")
        try:
            await self.d._ejecutar_interno(sql)
            return
        except Exception as exc:  # noqa: BLE001
            primero = exc
        # El usuario de la conexión puede USAR el contador pero no moverlo.
        if self.trabajo._admin[0]:
            try:
                async with self.trabajo._con_admin(
                        self.trabajo._estado["destino"]) as admin:
                    await admin._ejecutar_interno(sql)
                return
            except Exception as exc:  # noqa: BLE001
                primero = exc
        raise ErrorTraspaso(
            f"Los datos de «{self.nombre}» están copiados, pero no se pudo "
            "ajustar su contador de ids en PostgreSQL, y sin eso la primera "
            "fila nueva chocaría con una copiada. El usuario de esa conexión "
            "no tiene permiso para hacerlo: escribe abajo la cuenta de "
            "administrador de esa base (postgres) y vuelve a empezar; "
            f"sigue donde se quedó. Detalle: {_corto(primero)}",
            "sin_permiso_tablas")

    async def preparar(self) -> bool:      # pragma: no cover - lo define cada clase
        raise NotImplementedError

    async def copiar(self) -> None:        # pragma: no cover
        raise NotImplementedError


class _CopiaPequeña(_Copia):
    """
    Cuentas, reglas de alarma, eventos, recetas: se repasan ENTERAS, con sus
    mismos `id`. Lo que falta en el destino se inserta; lo que está y cambió
    en el origen se actualiza.
    """

    async def preparar(self) -> bool:
        if not await self._emparejar_columnas():
            return False
        self.info["id_min"] = await self._extremo(self.o, False)
        self.info["id_max"] = await self._extremo(self.o, True)
        if self.info["id_min"] is None:
            self.info.update(estado="hecha", aviso="vacía en el origen",
                             id_min=0, id_max=0, ultimo_id=0)
            self.preparada = True
            return False
        await self._comprobar_que_no_es_ajeno()
        self.info["ultimo_id"] = self.info["id_min"] - 1
        self.preparada = True
        return True

    async def _comprobar_que_no_es_ajeno(self) -> None:
        """
        Si el destino ya tiene filas en esta tabla, tienen que ser LAS MISMAS
        que en el origen (una copia anterior). Si son otras —otra cuenta con
        el id 1, otra receta con el id 3—, copiar encima las mezclaría.
        """
        meta = self.meta
        if meta is None:
            return
        clave = [c for c in meta.clave_natural
                 if c not in meta.fechas and c in self.cols]
        if not clave:
            return
        lista = ", ".join(["id"] + clave)
        en_destino = await self.d.leer_crudo(self.d.sql_primeras(
            lista, f"FROM {self.tabla} ORDER BY id", 300))
        if not en_destino:
            return
        lista_o = ", ".join(["id"] + [self.cols_o[self.cols.index(c)] for c in clave])
        tope = int(en_destino[-1][0])
        en_origen = {int(f[0]): tuple(str(x) for x in f[1:])
                     for f in await self.o.leer_crudo(self.o.sql_primeras(
                         lista_o, f"FROM {self.tabla} WHERE id <= :tope ORDER BY id", 5000),
                         {"tope": tope})}
        for f in en_destino:
            if en_origen.get(int(f[0])) != tuple(str(x) for x in f[1:]):
                raise ErrorTraspaso(
                    f"La base de destino ya tiene datos propios en «{self.nombre}» "
                    f"(la fila {f[0]} no es la del origen). Copiar encima los "
                    "mezclaría. Usa una base vacía; o, si lo que quieres es "
                    "juntar las dos, «Migrar datos de la base» (el .zip), que "
                    "fusiona.", "destino_con_datos")

    async def _insertar_con_cuidado(self, filas: List[Dict[str, Any]]) -> None:
        """
        El lote entero; y si no entra, fila a fila, para que una sola fila
        rara no pare la copia de todas.

        Lo que suele fallar es el enlace OPCIONAL a una lectura de `plc_prg`
        que ya no existe (se borró histórico antiguo): esa fila entra sin el
        enlace. Cualquier otro fallo sí se cuenta: es un error de verdad.
        """
        try:
            await self._insertar(filas)
            return
        except Exception:  # noqa: BLE001
            if len(filas) == 1 and "plc_prg_id" not in filas[0]:
                raise
        for fila in filas:
            try:
                await self._insertar([fila])
            except Exception:  # noqa: BLE001
                if fila.get("plc_prg_id") is None:
                    raise
                await self._insertar([{**fila, "plc_prg_id": None}])
                self.info["aviso"] = ("alguna fila apuntaba a una lectura que ya "
                                      "no está en el histórico: entró sin ese enlace")

    async def copiar(self) -> None:
        info = self.info
        info["estado"] = "en_curso"
        info["actualizadas"] = 0
        trabajo = self.trabajo
        lista = ", ".join(self.cols_o)
        sql_leer = self.o.sql_primeras(
            lista, f"FROM {self.tabla} WHERE id > :desde ORDER BY id", LOTE_PEQUEÑO)
        asignar = ", ".join(f"{c} = :{c}" for c in self.cols if c.lower() != "id")
        sql_actualizar = f"UPDATE {self.tabla} SET {asignar} WHERE id = :id"
        desde = int(info["id_min"]) - 1
        while not trabajo._parar:
            lote = await self.o.leer_crudo(sql_leer, {"desde": desde})
            if not lote:
                break
            filas = [self._fila(f) for f in lote]
            a, b = int(lote[0][0]), int(lote[-1][0])
            ya = {int(f[0]) for f in await self.d.leer_crudo(
                f"SELECT id FROM {self.tabla} WHERE id >= :a AND id <= :b",
                {"a": a, "b": b})}
            nuevas = [f for f in filas if int(f["id"]) not in ya]
            viejas = [f for f in filas if int(f["id"]) in ya]
            await self._insertar_con_cuidado(nuevas)
            if viejas and asignar:
                async with self.d._engine.begin() as conn:
                    await conn.execute(text(sql_actualizar), viejas)
            desde = b
            info["ultimo_id"] = desde
            info["copiadas"] += len(nuevas)
            info["actualizadas"] += len(viejas)
            trabajo._estado["copiadas"] += len(nuevas)
            trabajo._ritmo.append((time.monotonic(), len(filas)))
            if len(lote) < LOTE_PEQUEÑO:
                break
        await self._ajustar_contador()
        info["estado"] = "pendiente" if trabajo._parar else "hecha"


class _CopiaGrande(_Copia):
    """
    `plc_prg` y las tablas de histórico de los grupos: solo crecen, así que
    se copian en orden de `id` y se sigue desde el último que haya en el
    destino.

    Con el destino vacío (o con una copia anterior de este mismo origen) las
    filas entran CON SU MISMO `id`. Si el destino ya tenía otras lecturas
    —el historizador llevaba tiempo guardando allí—, los ids no se pueden
    conservar: entran con uno nuevo y se busca por dónde seguir comparando
    lecturas (`_donde_seguir`).
    """

    async def preparar(self) -> bool:
        if not await self._emparejar_columnas():
            return False
        nombres = [c.lower() for c in self.cols]
        if "ts" not in nombres or "tag" not in nombres:
            return self._omitir("no es una tabla de histórico (le falta ts o tag)")
        self.i_ts, self.i_tag = nombres.index("ts"), nombres.index("tag")
        id_min = await self._extremo(self.o, False)
        id_max = await self._extremo(self.o, True)
        if id_min is None:
            # NO queda preparada: no hay nada que copiar AHORA, pero el
            # historizador puede empezar a guardar en ella mientras se copia
            # lo demás. La siguiente pasada vuelve a mirar.
            self.info.update(estado="hecha", aviso="vacía en el origen",
                             id_min=0, id_max=0, ultimo_id=0)
            self.preparada = False
            return False
        self.info.update(id_min=id_min, id_max=id_max, aviso="")
        lista = ", ".join(self.cols_o)
        self.sql_leer = self.o.sql_primeras(
            lista, f"FROM {self.tabla} WHERE id > :desde ORDER BY id", LOTE)
        self.sql_una = self.o.sql_primeras(
            lista, f"FROM {self.tabla} WHERE id >= :desde ORDER BY id", 1)
        cols_d = await self.trabajo._columnas(self.d, self.nombre)
        tipo_tag = next((c.get("tipo", "") for c in cols_d
                         if c["nombre"].lower() == "tag"), "")
        self.sql_existe = self.d.sql_primeras(
            "id", f"FROM {self.tabla} WHERE tag = "
                  f"{self.d.marca_texto('tag', tipo_tag)} AND ts = :ts", 1)

        self.trabajo._estado["fase"] = f"Buscando por dónde iba {self.nombre}…"
        ultimo_destino = await self._extremo(self.d, True)
        if ultimo_destino is None:
            desde = id_min - 1
        elif await self._es_la_misma_fila(ultimo_destino):
            desde = ultimo_destino                  # copia anterior, mismos ids
        else:
            self.ids_distintos = True
            desde = await self._donde_seguir(id_min, id_max)
        self.info["ultimo_id"] = desde
        self.info["ya_estaban"] = max(0, desde - id_min + 1)
        if self.ids_distintos:
            self.info["aviso"] = ("el destino ya tenía otras lecturas: estas "
                                  "entran con un id nuevo")
        self.preparada = True
        return True

    async def _es_la_misma_fila(self, id_: int) -> bool:
        """¿La fila `id_` del destino es la fila `id_` del origen?"""
        r = await self.o.leer_crudo(self.sql_una, {"desde": id_})
        if not r or int(r[0][0]) != id_:
            return False
        fila = self._fila(r[0])
        d = await self.d.leer_crudo(self.d.sql_primeras(
            "tag, ts", f"FROM {self.tabla} WHERE id = :id", 1), {"id": id_})
        if not d:
            return False
        a, b = a_utc(d[0][1]), a_utc(fila.get("ts"))
        return (str(d[0][0]) == str(fila.get("tag"))
                and a is not None and b is not None
                and abs((a - b).total_seconds()) < 0.002)

    async def _esta_en_destino(self, fila) -> bool:
        destino = self._fila(fila)
        if destino.get("ts") is None or destino.get("tag") in (None, ""):
            return True
        r = await self.d.leer_crudo(
            self.sql_existe, {"tag": destino["tag"], "ts": destino["ts"]})
        return bool(r)

    async def _donde_seguir(self, id_min: int, id_max: int) -> int:
        """
        Sin ids comunes: el último `id` del origen cuya lectura (mismo tag,
        mismo instante) YA está en el destino. La copia va en orden de `id`,
        así que lo copiado es un tramo inicial y su final sale por bisección.
        """
        bajo, alto = id_min, id_max + 1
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

    def _convertir_lote(self, lote) -> List[Dict[str, Any]]:
        filas = []
        for f in lote:
            fila = self._fila(f)
            if fila.get("ts") is None or fila.get("tag") in (None, ""):
                continue          # sin instante o sin tag no es una lectura
            if self.ids_distintos:
                fila.pop("id", None)
            filas.append(fila)
        return filas

    async def copiar(self) -> None:
        info = self.info
        trabajo = self.trabajo
        info["estado"] = "en_curso"
        desde = int(info["ultimo_id"])
        sin_id = None
        if self.ids_distintos:
            cols = [c for c in self.cols if c.lower() != "id"]
            sin_id = (f"INSERT INTO {self.tabla} ({', '.join(cols)}) "
                      f"VALUES ({', '.join(':' + c for c in cols)})")
        while not trabajo._parar:
            lote = await self.o.leer_crudo(self.sql_leer, {"desde": desde})
            if not lote:
                break
            # La conversión es trabajo de CPU: fuera del bucle de eventos,
            # para que el runtime en vivo no note que se está copiando.
            filas = await asyncio.to_thread(self._convertir_lote, lote)
            if filas and sin_id:
                async with self.d._engine.begin() as conn:
                    await conn.execute(text(sin_id), filas)
            else:
                await self._insertar(filas)
            desde = int(lote[-1][0])
            info["ultimo_id"] = desde
            info["copiadas"] += len(filas)
            if desde > (info.get("id_max") or 0):
                info["id_max"] = desde      # el origen siguió creciendo
            trabajo._estado["copiadas"] += len(filas)
            trabajo._ritmo.append((time.monotonic(), len(filas)))
            if len(lote) < LOTE:
                break
        # También al parar: si alguien escribe en el destino antes de seguir,
        # que su id no caiga en medio de los copiados.
        if not self.ids_distintos:
            await self._ajustar_contador()
        info["estado"] = "pendiente" if trabajo._parar else "hecha"


class _CopiaAjena(_Copia):
    """
    Una tabla que hay en la base de origen y que NO es del programa.

    No se sabe nada de ella, así que se hace lo que se puede: se lee su
    estructura, se crea una tabla equivalente en el destino con tipos
    genéricos (los propios de un motor no existen en otro) y se copian sus
    filas. Sin índices secundarios, sin claves foráneas, sin contadores
    automáticos: los datos, no el diseño. Si algo no se deja, se salta esa
    tabla y se sigue con las demás.
    """

    async def preparar(self) -> bool:
        from sqlalchemy import Column, MetaData, Table
        from sqlalchemy import Text as TipoTexto

        nombre = self.nombre

        def leer(conn_sync):
            return Table(nombre, MetaData(), autoload_with=conn_sync)

        async with self.o._engine.connect() as conn:
            origen = await conn.run_sync(leer)
        if not list(origen.columns):
            return self._omitir("no tiene columnas")

        self.cols = [c.name for c in origen.columns]
        self.cols_o = list(self.cols)
        pk = [c.name for c in origen.primary_key.columns]
        self.clave = pk[0] if len(pk) == 1 else None

        if not await self.trabajo._columnas(self.d, nombre):
            meta = MetaData()
            columnas = []
            for c in origen.columns:
                try:
                    tipo = c.type.as_generic()
                except Exception:  # noqa: BLE001
                    tipo = TipoTexto()
                columnas.append(Column(c.name, tipo, primary_key=c.primary_key,
                                       nullable=c.nullable or not c.primary_key,
                                       autoincrement=False))
            Table(nombre, meta, *columnas)
            try:
                async with self.d._engine.begin() as conn:
                    await conn.run_sync(meta.create_all)
            except Exception:  # noqa: BLE001
                # El usuario de la conexión no puede crear tablas: con la
                # cuenta de administrador, si la dieron.
                if not self.trabajo._admin[0]:
                    raise
                destino = self.trabajo._estado["destino"]
                async with self.trabajo._con_admin(destino) as admin:
                    async with admin._engine.begin() as conn:
                        await conn.run_sync(meta.create_all)
                await self.trabajo._dar_permisos(destino)
            self.info["aviso"] = "tabla ajena al programa: creada con su estructura básica"
        else:
            self.info["aviso"] = "tabla ajena al programa"

        cols_d = {c["nombre"].lower(): c for c in await self.trabajo._columnas(self.d, nombre)}
        self.conv = [_convertidor(cols_d.get(c.lower(), {}).get("tipo", "?"), self.d.motor,
                                  self.zona_tabla, self.zona_planta, ajena=True,
                                  con_zona=bool(cols_d.get(c.lower(), {}).get("zona")))
                     for c in self.cols]
        cuenta = await self.d.leer_crudo(f"SELECT COUNT(*) FROM {self._cita(self.d)}")
        self.en_destino = int(cuenta[0][0]) if cuenta else 0
        self.preparada = True
        return True

    def _cita(self, driver) -> str:
        """El nombre, citado como lo quiere ese motor (puede traer mayúsculas)."""
        return driver._engine.dialect.identifier_preparer.quote(self.nombre)

    def _col(self, driver, c: str) -> str:
        return driver._engine.dialect.identifier_preparer.quote(c)

    async def copiar(self) -> None:
        info = self.info
        trabajo = self.trabajo
        info["estado"] = "en_curso"
        o, d = self.o, self.d
        lista_o = ", ".join(self._col(o, c) for c in self.cols)
        insertar = (f"INSERT INTO {self._cita(d)} "
                    f"({', '.join(self._col(d, c) for c in self.cols)}) VALUES "
                    f"({', '.join(':p' + str(i) for i in range(len(self.cols)))})")

        def filas_de(lote):
            return [{f"p{i}": conv(v) for i, (conv, v) in enumerate(zip(self.conv, f))}
                    for f in lote]

        if self.clave is None:
            if self.en_destino:
                info.update(estado="hecha",
                            aviso=info["aviso"] + "; ya tenía filas en el destino y, "
                                  "sin clave por la que comparar, no se toca")
                return
            total = int((await o.leer_crudo(
                f"SELECT COUNT(*) FROM {self._cita(o)}"))[0][0])
            if total > MAX_FILAS_SIN_CLAVE:
                info.update(estado="omitida",
                            aviso=f"{total} filas y sin clave primaria: no se puede "
                                  "copiar por partes")
                return
            lote = await o.leer_crudo(f"SELECT {lista_o} FROM {self._cita(o)}")
            for i in range(0, len(lote), LOTE):
                trozo = filas_de(lote[i:i + LOTE])
                async with d._engine.begin() as conn:
                    await conn.execute(text(insertar), trozo)
                info["copiadas"] += len(trozo)
                trabajo._estado["copiadas"] += len(trozo)
            info["estado"] = "hecha"
            return

        k_o, k_d = self._col(o, self.clave), self._col(d, self.clave)
        i_clave = self.cols.index(self.clave)
        ultimo = await d.leer_crudo(d.sql_primeras(
            k_d, f"FROM {self._cita(d)} ORDER BY {k_d} DESC", 1))
        desde = ultimo[0][0] if ultimo else None
        info["ya_estaban"] = self.en_destino
        while not trabajo._parar:
            if desde is None:
                sql = o.sql_primeras(lista_o, f"FROM {self._cita(o)} ORDER BY {k_o}", LOTE)
                lote = await o.leer_crudo(sql)
            else:
                sql = o.sql_primeras(
                    lista_o, f"FROM {self._cita(o)} WHERE {k_o} > :desde ORDER BY {k_o}", LOTE)
                lote = await o.leer_crudo(sql, {"desde": desde})
            if not lote:
                break
            trozo = filas_de(lote)
            async with d._engine.begin() as conn:
                await conn.execute(text(insertar), trozo)
            desde = lote[-1][i_clave]
            info["copiadas"] += len(trozo)
            trabajo._estado["copiadas"] += len(trozo)
            trabajo._ritmo.append((time.monotonic(), len(trozo)))
            if len(lote) < LOTE:
                break
        info["estado"] = "pendiente" if trabajo._parar else "hecha"
