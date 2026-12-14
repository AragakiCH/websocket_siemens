# -*- coding: utf-8 -*-
"""
migracion_datos.py
==================
Llevarse los DATOS del esquema del HMI de una base a otra.

QUÉ RESUELVE
------------
La copia de seguridad de `/sistema/datos` se lleva la CONFIGURACIÓN (PLCs,
pantallas, conexiones), pero no lo que vive dentro de la base SQL: las
reglas de alarma, el historial de alarmas, las recetas con sus registros y
el histórico del PLC. Montar un segundo equipo obligaba a rehacer todo eso a
mano, o a mover la base con herramientas del motor —que no sirven si el otro
equipo usa otro motor, y que arrastran también las cuentas.

Esto exporta esas tablas a un `.zip` portable y las importa en cualquier
otra base del HMI, del motor que sea, **re-numerando las claves**.

LO QUE SE LLEVA Y LO QUE NO
---------------------------
  Se llevan   usuarios, alarmas_def, alarmas, recetas, receta_elementos,
              receta_registros, receta_valores, y opcionalmente plc_prg
              (el histórico, que puede pesar mucho).

  `usuarios` viaja (con el hash de la contraseña, nunca la contraseña), y
  al importar manda SIEMPRE el equipo de destino: una cuenta con el mismo
  nombre de usuario se reutiliza tal cual está aquí —su contraseña, su
  categoría, su estado— y nunca se pisa. Las que no existen entran según
  `usuarios=`: «inactivos» (por defecto: entran desactivadas y un
  Supervisor de aquí decide a quién activa), «tal_cual» (entran como
  estaban allí), u «omitir» (no entran; las columnas `usuario_id` que
  apuntaban a ellas quedan a NULL: se pierde el «quién», nunca el dato).
  Esto cubre lo que pasaba antes: al no viajar las cuentas, todo llegaba
  sin «quién» aunque la misma persona existiera en los dos equipos.

POR QUÉ LOS IDS NO SE PUEDEN COPIAR TAL CUAL
--------------------------------------------
Todas las tablas usan un `id` autonumérico, y la base de destino puede tener
ya sus propias filas: la receta 7 de un equipo no tiene nada que ver con la
receta 7 del otro. Así que las filas se insertan SIN id, el motor asigna uno
nuevo, y se guarda el mapa viejo→nuevo para reescribir las claves foráneas de
las tablas que vienen después. El orden de importación es el de dependencia:

    usuarios → plc_prg → alarmas_def → recetas → receta_elementos
             → receta_registros → alarmas → receta_valores

QUÉ PASA CUANDO EL DESTINO YA TIENE DATOS (modo «fusionar»)
-----------------------------------------------------------
Antes de insertar se busca la fila por su clave NATURAL —lo que la identifica
para una persona, no para el motor— y, si ya está, se reutiliza su id en vez
de duplicarla:

    usuarios          usuario                         (siempre, también en «añadir»)
    alarmas_def       nombre + tag
    recetas           nombre
    receta_elementos  receta + nombre
    receta_registros  receta + nombre
    receta_valores    registro + elemento        (si existe, se deja el del destino)
    alarmas           ts_activacion + tag + mensaje  (un evento no se repite)
    plc_prg           ts + plc_id + tag              (una lectura no se repite)

Así importar dos veces el mismo fichero no duplica nada, y mezclar dos
instalaciones que comparten recetas las funde en vez de dejar «Mezcla A» y
«Mezcla A» una al lado de la otra. El modo «añadir» salta esa búsqueda y lo
mete todo como nuevo, para cuando dos máquinas distintas llaman igual a cosas
distintas.

TODO O NADA
-----------
La importación entera va en UNA transacción. Si falla la fila 40.000 del
histórico, la base queda exactamente como estaba: una importación a medias
—recetas sin sus valores, alarmas apuntando a reglas que no entraron— es
peor que ninguna. Por eso no se usa `SqlDriver.insertar()` (que abre su
propia transacción por fila) sino una conexión propia de principio a fin.

`simular=True` recorre todo el camino, con las mismas búsquedas y los mismos
avisos, y al final hace ROLLBACK. Es lo que permite enseñar «se van a crear
12 recetas y reutilizar 3» antes de tocar nada.

FORMATO DEL FICHERO
-------------------
Un `.zip` con `manifiesto.json` y un `<tabla>.jsonl` por tabla (una fila
JSON por línea). JSON Lines y no un JSON gigante por una razón práctica: el
histórico puede tener millones de filas, y así se escribe y se lee de una en
una sin cargarlo entero en memoria. Las fechas van en ISO 8601 con zona,
como las emite `_serializable()`, y al importar pasan por `ts_para_motor()`:
exportar desde SQL Server e importar en PostgreSQL da el mismo instante.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import text

from app.db.sql_driver import (
    _nombre_seguro,
    _prefijo_seguro,
    _serializable,
    a_utc,
    ts_local_para_motor,
    ts_para_motor,
)

logger = logging.getLogger("migracion_datos")

VERSION_FORMATO = 1

# Filas por viaje al leer y al insertar en bloque.
PAGINA = 2000


# ====================================================================== #
# Qué se migra, y cómo
# ====================================================================== #
class Tabla:
    """Lo que hay que saber de una tabla para sacarla y volverla a meter."""

    def __init__(
        self,
        nombre: str,
        fks: Dict[str, str],
        fechas: Tuple[str, ...],
        clave_natural: Tuple[str, ...],
        historico: bool = False,
        marca_borrado: str = "",
    ) -> None:
        self.nombre = nombre
        # columna -> tabla a la que apunta. Si el padre no entró (omitido o
        # ausente), la FK opcional entra a NULL y la obligatoria se omite.
        self.fks = fks
        self.fechas = fechas
        # Columnas que identifican la fila para una persona. Las de FK se
        # comparan YA TRADUCIDAS al id del destino.
        self.clave_natural = clave_natural
        # Se puede dejar fuera del fichero (pesa).
        self.historico = historico
        # Columna de PAPELERA de la tabla, si tiene: con fecha = la fila está
        # eliminada (y es restaurable). Cambia tres cosas, las tres para que
        # algo eliminado no vuelva a la vida por viajar en un fichero:
        #   · una fila eliminada y otra en uso NO son «la misma» aunque
        #     compartan clave natural (ver `_Importador.clave`);
        #   · si el destino no tiene la columna, la eliminada se OMITE en vez
        #     de entrar sin su marca, que sería entrar como fila en uso;
        #   · el proyecto exportado no se la lleva (ver `exportar_filas`).
        self.marca_borrado = marca_borrado


# EN ORDEN DE DEPENDENCIA. Importar en este orden garantiza que, cuando una
# fila llega, todas las que referencia ya tienen id nuevo.
TABLAS: Tuple[Tabla, ...] = (
    Tabla("usuarios", {}, ("creado_en", "ultimo_acceso"), ("usuario",)),
    Tabla("plc_prg", {}, ("ts", "ts_local"), ("ts", "plc_id", "tag"), historico=True),
    Tabla("alarmas_def", {"usuario_id": "usuarios"},
          ("creado_en", "actualizado_en", "eliminado_en"), ("nombre", "tag"),
          marca_borrado="eliminado_en"),
    Tabla("recetas", {"usuario_id": "usuarios"},
          ("creado_en", "actualizado_en"), ("nombre",)),
    Tabla("receta_elementos",
          {"receta_id": "recetas", "plc_prg_id": "plc_prg", "usuario_id": "usuarios"},
          ("creado_en", "actualizado_en"), ("receta_id", "nombre")),
    Tabla("receta_registros", {"receta_id": "recetas", "usuario_id": "usuarios"},
          ("ts_ultima_carga", "creado_en", "actualizado_en"), ("receta_id", "nombre")),
    Tabla("alarmas",
          {"alarma_def_id": "alarmas_def", "plc_prg_id": "plc_prg", "usuario_id": "usuarios"},
          ("ts_activacion", "ts_reconocimiento", "ts_normalizacion"),
          ("ts_activacion", "tag", "mensaje")),
    Tabla("receta_valores",
          {"receta_registro_id": "receta_registros",
           "receta_elemento_id": "receta_elementos",
           "usuario_id": "usuarios"},
          (), ("receta_registro_id", "receta_elemento_id")),
)

TABLA_POR_NOMBRE: Dict[str, Tabla] = {t.nombre: t for t in TABLAS}

# Lo que NUNCA viaja, dicho por su nombre para que conste en el manifiesto.
# Tablas que no se llevan nunca. `usuarios` ya viaja (ver arriba); lo que
# se controla es cómo ENTRA, con el parámetro `usuarios` de `importar()`.
EXCLUIDAS: Tuple[str, ...] = ()
MODOS_USUARIOS = ("inactivos", "tal_cual", "omitir")

# PONER AL DÍA LO QUE YA EXISTE
# -----------------------------
# Al fusionar, una fila del fichero que ya está aquí (misma clave natural:
# la receta con ese nombre, el elemento con ese nombre de esa receta…) se
# REUTILIZA: no entra otra vez. Pero «ser la misma» no es «tener lo mismo
# dentro»: si en el equipo de origen se le cambió el tag a un elemento o el
# valor a un registro, aquí seguía con lo antiguo y el informe decía, sin
# más, «ya existía».
#
# Ahora se COMPARA. Con `actualizar` la fila de aquí se pone como la del
# fichero; sin él se deja como está, pero se cuenta y se dice («N tienen
# aquí datos distintos»), para que quien importa sepa que hay diferencias.
#
# Solo en lo que es CONFIGURACIÓN. No en las cuentas (la de aquí manda
# siempre), ni en el histórico ni en los eventos de alarma (son hechos: no
# se reescriben).
ACTUALIZABLES = ("alarmas_def", "recetas", "receta_elementos",
                 "receta_registros", "receta_valores")
# Columnas que al poner al día se quedan como están aquí: quién y cuándo
# creó la fila, y cuándo se cargó la receta en el PLC de ESTE equipo.
NO_SE_ACTUALIZAN = ("id", "usuario_id", "creado_en", "ts_ultima_carga")
# No cuenta como diferencia por sí sola, pero viaja si hay otras.
NO_DECIDEN = ("actualizado_en",)


# ====================================================================== #
# Utilidades
# ====================================================================== #
def _clave_fecha(valor: Any) -> str:
    """Una marca de tiempo como texto comparable, venga de donde venga."""
    dt = a_utc(valor)
    return dt.isoformat(timespec="milliseconds") if dt else ""


def _mismo_valor(a: Any, b: Any, es_fecha: bool = False) -> bool:
    """
    ¿Lo que hay en la base y lo que trae el fichero es el mismo dato?

    Cada motor devuelve las cosas a su manera (un booleano es `True` o `1`,
    un número es `float` o `Decimal`, un texto vacío es `''` o `NULL`) y el
    fichero las trae como JSON: se compara el dato, no su envoltorio.
    """
    if es_fecha:
        return _clave_fecha(a) == _clave_fecha(b)

    def n(v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, bool):
            return int(v)
        if not isinstance(v, (int, float, str)):
            try:
                v = float(v)                 # Decimal
            except (TypeError, ValueError):
                return v
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v

    a, b = n(a), n(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))
    return a == b


def _norm(valor: Any) -> Any:
    """Normaliza un valor para comparar claves naturales."""
    if valor is None:
        return None
    if isinstance(valor, float) and valor.is_integer():
        return int(valor)
    if isinstance(valor, str):
        return valor.strip()
    return valor


def _sql_pagina(motor: str, tabla: str, columnas: List[str], n: int) -> str:
    """`SELECT` de la siguiente página por `id`, con la sintaxis de cada motor."""
    cols = ", ".join(columnas)
    if motor == "mssql":
        return (f"SELECT TOP ({n}) {cols} FROM {tabla} "
                f"WHERE id > :desde ORDER BY id")
    return (f"SELECT {cols} FROM {tabla} WHERE id > :desde "
            f"ORDER BY id LIMIT {n}")


async def _columnas_reales(driver, tabla: str) -> List[str]:
    """Las columnas que ESTA base tiene en `tabla`, o [] si no existe."""
    try:
        return [c["nombre"] for c in await driver.listar_columnas(tabla)]
    except Exception:  # noqa: BLE001
        return []


# ====================================================================== #
# EXPORTAR
# ====================================================================== #
async def exportar(
    driver,
    prefijo: str = "",
    incluir_historico: bool = True,
    origen: Optional[Dict[str, Any]] = None,
    incluir_usuarios: bool = True,
) -> Tuple[str, Dict[str, Any]]:
    """
    Escribe el `.zip` en un fichero temporal y devuelve su ruta y el manifiesto.

    Quien llama es responsable de borrar el fichero cuando termine de
    enviarlo. Va a disco y no a memoria por el histórico: un `plc_prg` de un
    año son cientos de MB, y un `BytesIO` de ese tamaño en un servidor de
    planta es lo que tumba el servicio justo cuando se está haciendo la
    copia.
    """
    if driver._engine is None:
        raise RuntimeError("La conexión no está abierta.")
    p = _prefijo_seguro(prefijo)
    motor = driver.motor

    tmp = tempfile.NamedTemporaryFile(prefix="psicore-datos-", suffix=".zip",
                                      delete=False)
    ruta = tmp.name
    tmp.close()

    manifiesto: Dict[str, Any] = {
        "formato": "psicore-datos",
        "version": VERSION_FORMATO,
        "generado_en": datetime.now(timezone.utc).isoformat(),
        "origen": origen or {},
        "motor": motor,
        "prefijo": p,
        "excluye": list(EXCLUIDAS),
        "tablas": {},
    }

    try:
        with zipfile.ZipFile(ruta, "w", zipfile.ZIP_DEFLATED) as z:
            async with driver._engine.connect() as conn:
                for t in TABLAS:
                    if t.historico and not incluir_historico:
                        continue
                    if t.nombre == "usuarios" and not incluir_usuarios:
                        continue
                    tabla = _nombre_seguro(f"{p}{t.nombre}")
                    columnas = await _columnas_reales(driver, tabla)
                    if not columnas:
                        manifiesto["tablas"][t.nombre] = {
                            "filas": 0, "columnas": [], "ausente": True}
                        continue
                    # `id` siempre primero: es la llave de la paginación y la
                    # que el importador usa para el mapa viejo→nuevo.
                    columnas = ["id"] + [c for c in columnas if c.lower() != "id"]

                    filas = 0
                    desde = 0
                    sql = text(_sql_pagina(motor, tabla, columnas, PAGINA))
                    # El .jsonl se va escribiendo dentro del zip, página a
                    # página, sin pasar por memoria.
                    with z.open(f"{t.nombre}.jsonl", "w") as salida:
                        while True:
                            r = await conn.execute(sql, {"desde": desde})
                            lote = r.fetchall()
                            if not lote:
                                break
                            for fila in lote:
                                doc = {c: _serializable(v)
                                       for c, v in zip(columnas, fila)}
                                salida.write(
                                    (json.dumps(doc, ensure_ascii=False) + "\n")
                                    .encode("utf-8"))
                                filas += 1
                            desde = int(lote[-1][0])
                            if len(lote) < PAGINA:
                                break
                    manifiesto["tablas"][t.nombre] = {
                        "filas": filas, "columnas": columnas}
                    logger.info("Exportadas %d filas de %s.", filas, tabla)

            z.writestr("manifiesto.json",
                       json.dumps(manifiesto, ensure_ascii=False, indent=2))
            z.writestr(
                "_LEEME.txt",
                "Datos del HMI de PsiCore.\n\n"
                "Impórtalo desde Configuración → Sistema → «Migrar datos de la "
                "base», en el equipo de destino. Las claves se renumeran al "
                "importar, así que sirve sobre una base que ya tiene datos.\n"
                + ("\nCONTIENE LAS CUENTAS DE USUARIO (usuarios.jsonl) con el "
                   "hash de sus contraseñas. Guárdalo como un fichero "
                   "sensible. Al importar, las cuentas que ya existan en el "
                   "destino no se tocan.\n" if incluir_usuarios else
                   "\nNo contiene cuentas de usuario.\n"))
    except Exception:
        try:
            os.unlink(ruta)
        except OSError:
            pass
        raise

    return ruta, manifiesto


# ====================================================================== #
# IMPORTAR
# ====================================================================== #
class InformeTabla:
    def __init__(self, nombre: str) -> None:
        self.nombre = nombre
        self.leidas = 0
        self.insertadas = 0
        self.reutilizadas = 0
        # De las reutilizadas: las que se pusieron como en el fichero, y las
        # que tienen aquí datos distintos y se dejaron como estaban.
        self.actualizadas = 0
        self.distintas = 0
        self.omitidas = 0
        self.avisos: List[str] = []

    def aviso(self, texto: str) -> None:
        # Los avisos repetidos no aportan: con 10 ya se entiende el patrón.
        if len(self.avisos) < 10:
            self.avisos.append(texto)
        elif len(self.avisos) == 10:
            self.avisos.append("…")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tabla": self.nombre, "leidas": self.leidas,
            "insertadas": self.insertadas, "reutilizadas": self.reutilizadas,
            "actualizadas": self.actualizadas, "distintas": self.distintas,
            "omitidas": self.omitidas, "avisos": self.avisos,
        }


def leer_manifiesto(ruta_zip: str) -> Dict[str, Any]:
    """Valida que el zip sea nuestro y devuelve su manifiesto."""
    try:
        z = zipfile.ZipFile(ruta_zip)
    except zipfile.BadZipFile:
        raise ValueError("Ese archivo no es un .zip válido.")
    with z:
        if "manifiesto.json" not in z.namelist():
            raise ValueError("Ese zip no es una exportación de datos de "
                             "PsiCore: no trae manifiesto.json.")
        try:
            m = json.loads(z.read("manifiesto.json").decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"El manifiesto está dañado: {exc}")
    if m.get("formato") != "psicore-datos":
        raise ValueError("Ese zip no es una exportación de datos de PsiCore.")
    if int(m.get("version", 0)) > VERSION_FORMATO:
        raise ValueError(
            f"El fichero es de una versión más nueva del programa "
            f"(formato {m.get('version')}); actualiza este equipo primero.")
    return m


def _iterar_jsonl(z: zipfile.ZipFile, nombre: str) -> Iterable[Dict[str, Any]]:
    with z.open(nombre) as f:
        for linea in f:
            linea = linea.strip()
            if linea:
                yield json.loads(linea)


class _Importador:
    """Estado de UNA importación. Vive lo que dura la transacción."""

    def __init__(self, driver, conn, prefijo: str, modo: str,
                 usuarios: str = "inactivos", actualizar: Any = False,
                 solo_mas_reciente: bool = False) -> None:
        self.driver = driver
        self.conn = conn
        # Con esto, una fila de aquí solo se pone como la del fichero si la
        # del fichero se modificó DESPUÉS (`actualizado_en`). Es lo que usa
        # el proyecto: trae lo nuevo sin deshacer lo que aquí se cambió más
        # tarde, aunque el fichero sea de hace un mes.
        self.solo_mas_reciente = bool(solo_mas_reciente)
        # `actualizar` es sí/no, o la lista de tablas que se ponen al día
        # (el proyecto solo trae al día el DISEÑO de las recetas, no los
        # valores que se hayan ajustado aquí).
        if actualizar is True:
            self.actualizar_en = set(ACTUALIZABLES)
        elif actualizar:
            self.actualizar_en = set(actualizar) & set(ACTUALIZABLES)
        else:
            self.actualizar_en = set()
        self.actualizar = bool(self.actualizar_en)
        # tabla -> cuántas claves naturales están REPETIDAS aquí.
        self.repetidas: Dict[str, int] = {}
        # FILAS REPETIDAS EN EL DESTINO (dos recetas con el mismo nombre).
        # `todas`: tabla -> {clave: [ids]}, todos los que comparten clave.
        # `copias`: tabla -> {id al que se asocia el fichero: [los otros]}.
        # Sirven para que, al poner al día, se pongan al día TODAS las
        # copias y no solo una: quien mira la lista ve las dos y no sabe
        # cuál es «la buena» (ver `_otras_copias`).
        self.todas: Dict[str, Dict[Tuple[Any, ...], List[int]]] = {}
        self.copias: Dict[str, Dict[int, List[int]]] = {}
        self.motor = driver.motor
        from app.config.settings import get_settings
        # La zona de la planta: en ella se escribe `ts_local`.
        self.zona_planta = get_settings().zona_horaria()
        self.p = _prefijo_seguro(prefijo)
        self.fusionar = modo != "añadir"
        self.usuarios = usuarios if usuarios in MODOS_USUARIOS else "inactivos"
        # tabla -> {id_viejo: id_nuevo}
        self.mapas: Dict[str, Dict[int, int]] = {}
        self.informe: Dict[str, InformeTabla] = {}

    # ---- SQL -----------------------------------------------------------
    def tabla(self, base: str) -> str:
        return _nombre_seguro(f"{self.p}{base}")

    async def insertar_con_id(self, tabla: str, valores: Dict[str, Any]) -> int:
        """
        INSERT que devuelve el id, en LA MISMA conexión de la transacción.

        Es la misma receta por motor que `SqlDriver.insertar()` (ver allí por
        qué SQL Server necesita `OUTPUT INSERTED.id`), pero sin abrir una
        transacción propia: aquí todo cuelga del `begin()` de fuera.
        """
        campos = list(valores)
        cols = ", ".join(campos)
        marcas = ", ".join(":" + c for c in campos)
        if self.motor == "postgresql":
            r = await self.conn.execute(
                text(f"INSERT INTO {tabla} ({cols}) VALUES ({marcas}) RETURNING id"),
                valores)
            fila = r.first()
            return int(fila[0]) if fila else 0
        if self.motor == "mssql":
            r = await self.conn.execute(
                text(f"INSERT INTO {tabla} ({cols}) OUTPUT INSERTED.id "
                     f"VALUES ({marcas})"), valores)
            fila = r.first()
            return int(fila[0]) if fila else 0
        await self.conn.execute(
            text(f"INSERT INTO {tabla} ({cols}) VALUES ({marcas})"), valores)
        consulta = ("SELECT LAST_INSERT_ID()" if self.motor == "mysql"
                    else "SELECT last_insert_rowid()")
        r = await self.conn.execute(text(consulta))
        fila = r.first()
        return int(fila[0]) if fila else 0

    async def insertar_lote(self, tabla: str, campos: List[str],
                            filas: List[Dict[str, Any]]) -> None:
        if not filas:
            return
        cols = ", ".join(campos)
        marcas = ", ".join(":" + c for c in campos)
        await self.conn.execute(
            text(f"INSERT INTO {tabla} ({cols}) VALUES ({marcas})"), filas)

    # ---- Claves naturales del destino -----------------------------------
    async def claves_existentes(
        self, t: Tabla, tabla: str, columnas: List[str],
        rango_ts: Optional[Tuple[str, str]] = None,
    ) -> Dict[Tuple[Any, ...], int]:
        """
        clave natural -> id, de lo que YA hay en el destino.

        Para el histórico se acota al rango de fechas que trae el fichero:
        cargar las claves de un año entero para comparar con una semana no
        tiene sentido.
        """
        # Las cuentas se buscan SIEMPRE por nombre de usuario, también en
        # modo «añadir»: `usuario` es UNIQUE y la cuenta de aquí manda.
        if not self.fusionar and t.nombre != "usuarios":
            return {}
        cols = [c for c in t.clave_natural if c in columnas]
        if len(cols) != len(t.clave_natural):
            return {}       # al destino le falta una columna de la clave
        # La marca de papelera forma parte de la clave (ver `clave`). Si el
        # destino no tiene esa columna, nada de lo que hay allí está
        # eliminado, que es justo lo que da no leerla.
        if t.marca_borrado and t.marca_borrado in columnas:
            cols = cols + [t.marca_borrado]
        sql = f"SELECT id, {', '.join(cols)} FROM {tabla}"
        params: Dict[str, Any] = {}
        if rango_ts and t.historico:
            # El rango viene redondeado a milisegundos (así se comparan las
            # claves) y la base guarda microsegundos: sin este margen, las
            # lecturas del ÚLTIMO instante del fichero quedaban fuera por
            # unas micras, no se veían como repetidas y volver a importar
            # las duplicaba. Lo que entre de más por el margen no estorba:
            # solo cuenta lo que coincide en la clave.
            from datetime import timedelta
            margen = timedelta(milliseconds=2)
            sql += " WHERE ts >= :a AND ts <= :b"
            params = {"a": ts_para_motor(a_utc(rango_ts[0]) - margen, self.motor),
                      "b": ts_para_motor(a_utc(rango_ts[1]) + margen, self.motor)}
        if not t.historico:
            # Si aquí hay dos filas con la misma clave (dos recetas con el
            # mismo nombre), el fichero se asocia SIEMPRE a la misma: la más
            # reciente. Sin orden, dependía de cómo devolviera las filas el
            # motor.
            sql += " ORDER BY id"
        r = await self.conn.execute(text(sql), params)
        salida: Dict[Tuple[Any, ...], int] = {}
        todas: Dict[Tuple[Any, ...], List[int]] = {}
        repetidas = 0
        for fila in r.fetchall():
            k = self.clave(t, dict(zip(["id"] + cols, fila)))
            if k in salida and not t.historico:
                repetidas += 1
            salida[k] = int(fila[0])
            if t.nombre in ACTUALIZABLES:
                todas.setdefault(k, []).append(int(fila[0]))
        if repetidas:
            self.repetidas[t.nombre] = repetidas
        if todas:
            self.todas[t.nombre] = todas
        return salida

    async def _otras_copias(self, t: Tabla, tabla: str, inf: "InformeTabla",
                            k: Tuple[Any, ...], principal: int,
                            actuales: Dict[int, Dict[str, Any]],
                            comparadas: Set[int], fila: Dict[str, Any]) -> None:
        """
        Las OTRAS filas de aquí que son «la misma» que esta del fichero.

        Pasa cuando en la base hay cosas repetidas: dos recetas con el mismo
        nombre (porque alguna vez se importó «añadiendo todo como nuevo»),
        cada una con sus elementos, sus registros y sus valores. El fichero
        se asocia a UNA (la más reciente, que es a la que apuntarán los
        widgets), pero al poner al día se ponen al día las dos: si no, la
        lista de Recetas enseña una con los tags nuevos y otra, idéntica de
        nombre, sin ellos, y parece que la importación «se dejó» la mitad.

        Las copias de una fila hija se buscan cambiando en su clave el padre
        por cada copia del padre: el elemento «agua» de la receta 12 y el
        elemento «agua» de la receta 31, si 12 y 31 son la misma receta.
        """
        todas = self.todas.get(t.nombre) or {}
        if not todas:
            return
        n = len(t.clave_natural)
        opciones: List[List[Any]] = []
        for i, col in enumerate(t.clave_natural):
            padre = t.fks.get(col)
            alternativas = [k[i]]
            if padre and isinstance(k[i], int):
                alternativas += self.copias.get(padre, {}).get(k[i], [])
            opciones.append(alternativas)
        claves: List[Tuple[Any, ...]] = [()]
        for alternativas in opciones:
            claves = [c + (a,) for c in claves for a in alternativas]
        copias: List[int] = []
        for c in claves:
            for id_ in todas.get(c + tuple(k[n:]), []):
                if id_ != principal and id_ not in copias:
                    copias.append(id_)
        if not copias:
            return
        self.copias.setdefault(t.nombre, {})[principal] = copias
        for id_ in copias:
            if id_ in actuales and id_ not in comparadas:
                comparadas.add(id_)
                await self.poner_al_dia(t, tabla, inf, id_, actuales[id_], fila)

    async def filas_actuales(self, tabla: str,
                             columnas: List[str]) -> Dict[int, Dict[str, Any]]:
        """
        id -> fila entera, de una tabla de configuración (son pequeñas).

        Con las columnas por su NOMBRE y no `SELECT *`: en PostgreSQL, un
        `SELECT *` repetido en una conexión después de que la tabla cambie
        (una columna añadida al poner al día el esquema) falla con «cached
        statement plan is invalid».
        """
        cols = ["id"] + [c for c in columnas if c.lower() != "id"]
        r = await self.conn.execute(text(f"SELECT {', '.join(cols)} FROM {tabla}"))
        return {int(f["id"]): dict(f) for f in r.mappings().all()}

    async def poner_al_dia(self, t: Tabla, tabla: str, inf: "InformeTabla",
                           id_: int, actual: Dict[str, Any],
                           fila: Dict[str, Any]) -> None:
        """
        La fila `id_` de aquí es «la misma» que una del fichero. ¿Tiene lo
        mismo dentro? Si no, se pone como la del fichero (`actualizar`) o se
        cuenta como distinta. Ver `ACTUALIZABLES`.
        """
        por_nombre = {c.lower(): c for c in actual}
        cambios: Dict[str, Any] = {}
        de_paso: Dict[str, Any] = {}
        for col, v in fila.items():
            bajo = col.lower()
            if (bajo in NO_SE_ACTUALIZAN or bajo in t.clave_natural
                    or bajo == (t.marca_borrado or "") or bajo not in por_nombre):
                continue
            if bajo in t.fks and v is None:
                continue        # su padre no vino: el enlace de aquí se respeta
            if _mismo_valor(actual[por_nombre[bajo]], v, bajo in t.fechas):
                continue
            (de_paso if bajo in NO_DECIDEN else cambios)[col] = v
        if not cambios:
            return
        if t.nombre not in self.actualizar_en:
            inf.distintas += 1
            return
        if self.solo_mas_reciente:
            marca = por_nombre.get("actualizado_en")
            aqui = a_utc(actual.get(marca)) if marca else None
            alli = a_utc(fila.get(marca)) if marca else None
            # Sin fecha en el fichero no se sabe cuál es más nueva: no se toca.
            if alli is None or (aqui is not None and alli <= aqui):
                inf.distintas += 1
                return
        cambios.update(de_paso)
        asignar = ", ".join(f"{c} = :{c}" for c in cambios)
        await self.conn.execute(
            text(f"UPDATE {tabla} SET {asignar} WHERE id = :id_fila"),
            {**cambios, "id_fila": id_})
        inf.actualizadas += 1
        for col, v in cambios.items():
            actual[por_nombre[col.lower()]] = v

    def clave(self, t: Tabla, fila: Dict[str, Any]) -> Tuple[Any, ...]:
        """
        La clave natural de una fila, con fechas normalizadas.

        En una tabla con papelera lleva además SI LA FILA ESTÁ ELIMINADA. Sin
        eso, una regla de alarma eliminada y la que se creó después con el
        mismo nombre y el mismo tag serían «la misma» para el importador: la
        primera que llegara ocuparía el sitio y la otra se daría por
        repetida. Según el orden, el destino se quedaría con la eliminada y
        SIN la que está en uso — una alarma que deja de vigilarse por
        importar un fichero.
        """
        partes: List[Any] = []
        for c in t.clave_natural:
            v = fila.get(c)
            partes.append(_clave_fecha(v) if c in t.fechas else _norm(v))
        if t.marca_borrado:
            partes.append(bool(fila.get(t.marca_borrado)))
        return tuple(partes)

    # ---- Una tabla ---------------------------------------------------------
    async def importar_tabla(self, t: Tabla, z: zipfile.ZipFile,
                             referenciados: Set[int]) -> None:
        inf = InformeTabla(t.nombre)
        self.informe[t.nombre] = inf
        mapa: Dict[int, int] = {}
        self.mapas[t.nombre] = mapa

        fichero = f"{t.nombre}.jsonl"
        if fichero not in z.namelist():
            inf.aviso("No viene en el fichero.")
            return
        if t.nombre == "usuarios" and self.usuarios == "omitir":
            inf.aviso("No se importan las cuentas (se pidió así): lo que "
                      "apuntaba a ellas entra sin «quién».")
            return

        tabla = self.tabla(t.nombre)
        reales = await _columnas_reales(self.driver, tabla)
        if not reales:
            inf.aviso(f"La tabla {tabla} no existe en el destino. Crea el "
                      f"esquema primero (Bases de datos → Crear esquema).")
            return
        reales_lc = {c.lower(): c for c in reales}

        # Rango de fechas del histórico, para acotar la búsqueda de repetidas.
        rango: Optional[Tuple[str, str]] = None
        if t.historico and self.fusionar:
            lo = hi = ""
            for doc in _iterar_jsonl(z, fichero):
                k = _clave_fecha(doc.get("ts"))
                if not k:
                    continue
                lo = k if not lo or k < lo else lo
                hi = k if not hi or k > hi else hi
            if lo:
                rango = (lo, hi)

        existentes = await self.claves_existentes(t, tabla, reales, rango)
        if self.repetidas.get(t.nombre):
            inf.aviso(
                f"En esta base hay {self.repetidas[t.nombre]} fila(s) repetidas "
                f"(misma clave: {', '.join(t.clave_natural)}). Lo del fichero se "
                f"asocia a la más reciente de cada grupo; al actualizar, se "
                f"ponen al día todas las copias. Conviene borrar las que sobren.")
        # Para comparar lo que ya existe con lo que trae el fichero.
        comparar = self.fusionar and t.nombre in ACTUALIZABLES and bool(existentes)
        actuales = await self.filas_actuales(tabla, reales) if comparar else {}
        # Si el fichero trae dos filas con la misma clave, las dos dan con la
        # misma fila de aquí: se compara con la PRIMERA, que es la que entró
        # cuando se importó por primera vez. Si no, cada importación la
        # cambiaría a una y a otra.
        comparadas: Set[int] = set()
        descartadas: Set[str] = set()
        lote: List[Dict[str, Any]] = []
        campos_lote: Optional[List[str]] = None

        for doc in _iterar_jsonl(z, fichero):
            inf.leidas += 1
            try:
                id_viejo = int(doc.get("id"))
            except (TypeError, ValueError):
                inf.omitidas += 1
                inf.aviso("Fila sin id; se omite.")
                continue

            # 0 · Una fila que viene de la PAPELERA a un destino que no tiene
            #     papelera. Dejarla pasar sería quitarle la marca (la columna
            #     se descarta más abajo) y meterla como fila en uso: una regla
            #     de alarma que alguien eliminó volvería a vigilar aquí sin
            #     que nadie la haya restaurado. No entra; lo que apuntara a
            #     ella entra sin esa referencia, como con cualquier padre que
            #     no llega.
            if (t.marca_borrado and doc.get(t.marca_borrado)
                    and t.marca_borrado not in reales_lc):
                inf.omitidas += 1
                inf.aviso(
                    f"Fila {id_viejo}: estaba eliminada (en la papelera) y "
                    f"el destino no tiene la columna '{t.marca_borrado}'; "
                    f"se omite para que no vuelva como si estuviera en uso.")
                continue

            # 1 · Traducir claves foráneas y quitar lo que no viaja.
            fila: Dict[str, Any] = {}
            saltar = False
            for col, v in doc.items():
                if col.lower() == "id":
                    continue
                if col not in reales_lc:
                    if col not in descartadas:
                        descartadas.add(col)
                        inf.aviso(f"El destino no tiene la columna '{col}'; "
                                  f"se descarta en todas las filas.")
                    continue
                col_real = reales_lc[col.lower()]
                if col in t.fks:
                    destino = t.fks[col]
                    if destino in EXCLUIDAS or v is None:
                        fila[col_real] = None
                        continue
                    nuevo = self.mapas.get(destino, {}).get(int(v))
                    if nuevo is None:
                        # El padre no entró (no venía, o se omitió). Una FK
                        # obligatoria sin padre no puede entrar; una opcional
                        # entra a NULL con aviso.
                        obligatoria = col in ("receta_id", "receta_registro_id",
                                              "receta_elemento_id")
                        if obligatoria:
                            saltar = True
                            inf.aviso(f"Fila {id_viejo}: su {col}={v} no está "
                                      f"en el destino; se omite.")
                            break
                        fila[col_real] = None
                        continue
                    fila[col_real] = nuevo
                elif col.lower() == "ts_local":
                    # `ts_local` es la hora de la planta SIN zona, y su columna
                    # no la admite (en PostgreSQL es TIMESTAMP a secas: darle
                    # una fecha con zona es un error, no un aviso). No se
                    # convierte como las demás fechas; y no se copia: se
                    # recalcula de `ts`, que es el que manda, igual que hace
                    # el historizador al guardar.
                    origen = doc.get("ts") or v
                    fila[col_real] = (ts_local_para_motor(
                        origen, self.motor, self.zona_planta) if origen else None)
                elif col in t.fechas:
                    fila[col_real] = ts_para_motor(v, self.motor) if v else None
                else:
                    fila[col_real] = v
            if saltar:
                inf.omitidas += 1
                continue

            # 2 · ¿Ya está? (clave natural, con las FK ya traducidas)
            k = (self.clave(t, fila)
                 if self.fusionar or t.nombre == "usuarios" else None)
            if k is not None and all(x is not None for x in k) and k in existentes:
                mapa[id_viejo] = existentes[k]
                inf.reutilizadas += 1
                # Las que acaban de entrar en esta misma importación no están
                # en `actuales`: no se comparan consigo mismas.
                if existentes[k] in actuales and existentes[k] not in comparadas:
                    comparadas.add(existentes[k])
                    await self.poner_al_dia(t, tabla, inf, existentes[k],
                                            actuales[existentes[k]], fila)
                if actuales:
                    await self._otras_copias(t, tabla, inf, k, existentes[k],
                                             actuales, comparadas, fila)
                continue

            # Una cuenta NUEVA: entra con su hash (nadie conoce la
            # contraseña), sin «último acceso» (aquí no ha entrado nunca)
            # y, salvo que se pida «tal_cual», desactivada: que un
            # Supervisor de aquí decida a quién abre la puerta.
            if t.nombre == "usuarios":
                if "ultimo_acceso" in reales_lc:
                    fila[reales_lc["ultimo_acceso"]] = None
                if self.usuarios == "inactivos" and "estado" in reales_lc:
                    fila[reales_lc["estado"]] = "Inactivo"

            # 3 · Insertar. El histórico va en bloque salvo las filas que
            #     alguien referencia (hace falta su id nuevo).
            if t.historico and id_viejo not in referenciados:
                if campos_lote is None:
                    campos_lote = list(fila)
                if list(fila) != campos_lote:
                    await self.insertar_lote(tabla, campos_lote, lote)
                    lote = []
                    campos_lote = list(fila)
                lote.append(fila)
                inf.insertadas += 1
                if len(lote) >= PAGINA:
                    await self.insertar_lote(tabla, campos_lote, lote)
                    lote = []
                if k is not None:
                    existentes[k] = -1   # para no repetirla dentro del mismo fichero
                continue

            nuevo = await self.insertar_con_id(tabla, fila)
            mapa[id_viejo] = nuevo
            inf.insertadas += 1
            if k is not None:
                existentes[k] = nuevo

        if lote and campos_lote:
            await self.insertar_lote(tabla, campos_lote, lote)


def _ids_referenciados(z: zipfile.ZipFile, tabla_destino: str) -> Set[int]:
    """
    Qué ids de `tabla_destino` apuntan desde otras tablas del fichero.

    Solo se usa para el histórico: esas filas se insertan una a una para
    conocer su id nuevo; el resto va en bloque.
    """
    ids: Set[int] = set()
    for t in TABLAS:
        cols = [c for c, d in t.fks.items() if d == tabla_destino]
        if not cols or f"{t.nombre}.jsonl" not in z.namelist():
            continue
        for doc in _iterar_jsonl(z, f"{t.nombre}.jsonl"):
            for c in cols:
                v = doc.get(c)
                if v is not None:
                    try:
                        ids.add(int(v))
                    except (TypeError, ValueError):
                        pass
    return ids


async def importar(
    driver,
    ruta_zip: str,
    prefijo: str = "",
    modo: str = "fusionar",
    simular: bool = False,
    incluir_historico: bool = True,
    usuarios: str = "inactivos",
    devolver_mapas: bool = False,
    actualizar: Any = False,
    solo_mas_reciente: bool = False,
) -> Dict[str, Any]:
    """
    Mete en `driver` lo que trae el zip. Devuelve el informe por tabla.

    `solo_mas_reciente` acota `actualizar`: una fila de aquí solo se cambia
    si la del fichero se modificó después (`actualizado_en`).

    Con `actualizar=True` (y modo «fusionar»), las recetas, elementos,
    registros, valores y reglas de alarma que ya existen aquí se ponen como
    vienen en el fichero. Sin él se dejan como están y el informe cuenta
    cuántas son distintas. Ver `ACTUALIZABLES`.

    Con `simular=True` hace todo el recorrido y termina en ROLLBACK: el
    informe es exactamente el que daría la importación real.

    Con `devolver_mapas=True` el resultado trae además `mapas`:
    `{tabla: {id_del_fichero: id_de_aquí}}`. Las claves se renumeran al
    entrar, y quien guarde ids de estas tablas FUERA de la base (los widgets
    de un proyecto guardan el id de su receta y de su elemento) necesita
    saber a qué número fue a parar cada fila para seguir apuntando a la
    misma. Va aparte y solo si se pide: son números enteros como clave, que
    no viajan por JSON, y a quien solo quiere el informe no le hacen falta.
    """
    if driver._engine is None:
        raise RuntimeError("La conexión no está abierta.")
    manifiesto = leer_manifiesto(ruta_zip)
    modo = "añadir" if (modo or "").strip().lower() in ("añadir", "anadir", "add") else "fusionar"

    with zipfile.ZipFile(ruta_zip) as z:
        referenciados_plc = _ids_referenciados(z, "plc_prg")

        async with driver._engine.connect() as conn:
            trans = await conn.begin()
            imp = _Importador(driver, conn, prefijo, modo, usuarios, actualizar,
                              solo_mas_reciente)
            try:
                for t in TABLAS:
                    if t.historico and not incluir_historico:
                        inf = InformeTabla(t.nombre)
                        inf.aviso("No se importa el histórico (se pidió así).")
                        imp.informe[t.nombre] = inf
                        imp.mapas[t.nombre] = {}
                        continue
                    await imp.importar_tabla(
                        t, z, referenciados_plc if t.nombre == "plc_prg" else set())
                if simular:
                    await trans.rollback()
                else:
                    await trans.commit()
            except Exception:
                await trans.rollback()
                raise

    tablas = [imp.informe[t.nombre].to_dict() for t in TABLAS if t.nombre in imp.informe]
    total_ins = sum(x["insertadas"] for x in tablas)
    total_reu = sum(x["reutilizadas"] for x in tablas)
    total_omi = sum(x["omitidas"] for x in tablas)
    total_act = sum(x["actualizadas"] for x in tablas)
    total_dis = sum(x["distintas"] for x in tablas)
    verbo = "Se crearían" if simular else "Se crearon"
    mensaje = (f"{verbo} {total_ins} fila(s); {total_reu} ya existían y se "
               f"reutilizaron; {total_omi} omitidas.")
    if total_act:
        mensaje += (f" De las que ya existían, {total_act} "
                    f"{'se actualizarían' if simular else 'se actualizaron'} "
                    f"con los datos del fichero.")
    if total_dis:
        mensaje += (f" De las que ya existían, {total_dis} tienen aquí datos "
                    f"DISTINTOS a los del fichero y se dejaron como estaban: "
                    f"para traer los del fichero, importa con «actualizar lo "
                    f"que ya existe».")
    resultado: Dict[str, Any] = {
        "ok": True,
        "simulado": simular,
        "modo": modo,
        "usuarios": imp.usuarios,
        "mensaje": mensaje,
        "origen": manifiesto.get("origen", {}),
        "generado_en": manifiesto.get("generado_en", ""),
        "tablas": tablas,
        "actualizar": bool(actualizar) and modo == "fusionar",
        "totales": {"insertadas": total_ins, "reutilizadas": total_reu,
                    "actualizadas": total_act, "distintas": total_dis,
                    "omitidas": total_omi},
    }
    if devolver_mapas:
        resultado["mapas"] = {t: dict(m) for t, m in imp.mapas.items()}
    return resultado


# ====================================================================== #
# Lo mismo, pero en JSON dentro de otro fichero (el proyecto exportado)
# ====================================================================== #
#
# «Exportar proyecto» se lleva las reglas de alarma y las recetas dentro de
# su .json, no en un zip aparte: quien importa un proyecto quiere UN fichero.
# Aquí no hay formato nuevo: son las mismas filas que irían al .jsonl, y al
# importar se arma un zip en memoria y se pasa por `importar()`, con todo lo
# que eso implica (renumerado, fusionar por clave natural, una transacción).
#
# Solo las tablas de DISEÑO. Ni `plc_prg` ni `alarmas` (eventos): eso es
# historial de una instalación, no el proyecto.
TABLAS_DISENO = ("alarmas_def", "recetas", "receta_elementos",
                 "receta_registros", "receta_valores")


async def exportar_filas(driver, prefijo: str = "",
                         tablas: Tuple[str, ...] = TABLAS_DISENO
                         ) -> Dict[str, List[Dict[str, Any]]]:
    """`{tabla: [fila...]}` con los mismos valores que irían al .jsonl."""
    if driver is None or driver._engine is None:
        raise RuntimeError("La conexión no está abierta.")
    p = _prefijo_seguro(prefijo)
    motor = driver.motor
    salida: Dict[str, List[Dict[str, Any]]] = {}
    async with driver._engine.connect() as conn:
        for nombre in tablas:
            t = TABLA_POR_NOMBRE.get(nombre)
            if t is None:
                continue
            tabla = _nombre_seguro(f"{p}{t.nombre}")
            columnas = await _columnas_reales(driver, tabla)
            if not columnas:
                continue
            columnas = ["id"] + [c for c in columnas if c.lower() != "id"]
            filas: List[Dict[str, Any]] = []
            desde = 0
            sql = text(_sql_pagina(motor, tabla, columnas, PAGINA))
            while True:
                r = await conn.execute(sql, {"desde": desde})
                lote = r.fetchall()
                if not lote:
                    break
                for fila in lote:
                    doc = {c: _serializable(v)
                           for c, v in zip(columnas, fila)}
                    # Lo que está en la papelera no es parte del proyecto:
                    # quien lo importa en otro equipo no tiene por qué
                    # encontrarse en su tabla de eliminadas las alarmas que
                    # otro borró. («Migrar datos de la base» sí se lo lleva
                    # todo: eso es una copia, y los eventos apuntan a ellas.)
                    if t.marca_borrado and doc.get(t.marca_borrado):
                        continue
                    filas.append(doc)
                desde = int(lote[-1][0])
                if len(lote) < PAGINA:
                    break
            salida[t.nombre] = filas
    return salida


async def importar_filas(driver, datos: Dict[str, List[Dict[str, Any]]],
                         prefijo: str = "", modo: str = "fusionar",
                         origen: Optional[Dict[str, Any]] = None,
                         usuarios: str = "omitir",
                         devolver_mapas: bool = False,
                         actualizar: Any = False,
                         solo_mas_reciente: bool = False,
                         ) -> Dict[str, Any]:
    """
    Mete `{tabla: [fila...]}` en `driver` con las mismas garantías que
    `importar()`: es ese mismo camino, con un zip temporal por medio.

    `devolver_mapas` y `actualizar`: ver `importar()`. `actualizar` admite
    además la lista de tablas que se ponen al día.
    """
    if not datos:
        vacio: Dict[str, Any] = {
            "ok": True, "tablas": [], "mensaje": "Nada que importar.",
            "totales": {"insertadas": 0, "reutilizadas": 0, "actualizadas": 0,
                        "distintas": 0, "omitidas": 0}}
        if devolver_mapas:
            vacio["mapas"] = {}
        return vacio
    tmp = tempfile.NamedTemporaryFile(prefix="psicore-proyecto-",
                                      suffix=".zip", delete=False)
    ruta = tmp.name
    tmp.close()
    try:
        manifiesto = {
            "formato": "psicore-datos", "version": VERSION_FORMATO,
            "generado_en": datetime.now(timezone.utc).isoformat(),
            "origen": origen or {}, "motor": "", "prefijo": "",
            "excluye": list(EXCLUIDAS),
            "tablas": {k: {"filas": len(v)} for k, v in datos.items()},
        }
        with zipfile.ZipFile(ruta, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifiesto.json", json.dumps(manifiesto))
            for nombre, filas in datos.items():
                if nombre not in TABLA_POR_NOMBRE or not isinstance(filas, list):
                    continue
                z.writestr(f"{nombre}.jsonl", "".join(
                    json.dumps(f, ensure_ascii=False) + "\n"
                    for f in filas if isinstance(f, dict)))
        return await importar(driver, ruta, prefijo, modo, False,
                              incluir_historico=False, usuarios=usuarios,
                              devolver_mapas=devolver_mapas,
                              actualizar=actualizar,
                              solo_mas_reciente=solo_mas_reciente)
    finally:
        try:
            os.unlink(ruta)
        except OSError:
            pass
