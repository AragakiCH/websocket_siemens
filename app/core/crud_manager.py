# -*- coding: utf-8 -*-
"""
crud_manager.py
===============
CRUD genérico sobre las tablas del esquema del HMI (`alarmas`, `recetas`).

**El problema y cómo se resuelve.** Un CRUD genérico es un agujero de seguridad
esperando a ocurrir: si el cliente puede decir "tabla X, columna Y", puede leer
o escribir cualquier cosa. Aquí NO se acepta nada del cliente que acabe en el
texto del SQL:

  * La **tabla** sale de un diccionario cerrado (`RECURSOS`), no del cliente.
  * Las **columnas** salen de la definición de ese recurso; cualquier campo
    que llegue y no esté declarado se descarta en silencio.
  * Los **valores** van siempre bindeados (`:param`), nunca concatenados.
  * El **orden** solo puede ser por una columna declarada, y ASC/DESC.

Con eso, la superficie de ataque es cero por construcción: no hay ninguna ruta
por la que un texto del usuario llegue a interpretarse como SQL.

**Por qué no hay CRUD de `usuarios` aquí.** Ya existe en `/auth`, y con razón:
crear un usuario no es un INSERT, es hashear una contraseña, validar el rol y
comprobar permisos. Exponerlo como CRUD genérico permitiría escribir
directamente en `password_hash`.

**Por qué `plc_prg` es de solo lectura.** Esa tabla la escribe el historizador
por lotes. Dejar insertar filas a mano corrompería el histórico con datos que
no vinieron del PLC.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.db.sql_driver import _nombre_seguro, ts_para_motor

logger = logging.getLogger("crud_manager")

# Tope de filas por página: protege al navegador y a la BD.
MAX_LIMITE = 500


# ====================================================================== #
# Qué hay que hacer ANTES de borrar una fila
# ====================================================================== #
# Ninguna clave foránea del esquema lleva `ON DELETE` — ver la nota larga en
# `SqlDriver.ddl_esquema_hmi()`. Resumido: SQL Server rechaza el esquema
# entero (Msg 1785) en cuanto una tabla es alcanzable por dos caminos en
# cascada, y aquí lo es por diseño: un `receta_valor` depende a la vez del
# registro y del elemento.
#
# Lo que el motor no hace, lo hace esto: por cada recurso, las sentencias que
# dejan el terreno limpio antes del DELETE, EN ORDEN. Es el mismo efecto que
# tenían las cascadas, con dos ventajas — funciona igual en los cuatro
# motores, y está escrito donde se puede leer.
#
# Los nombres de tabla se sustituyen desde `_tablas_hmi()`, que aplica el
# prefijo del esquema y valida el identificador. Del cliente solo llega `:id`,
# bindeado.
TABLAS_HMI: Tuple[str, ...] = (
    "usuarios", "plc_prg", "alarmas_def", "alarmas", "recetas",
    "receta_elementos", "receta_registros", "receta_valores",
)

DEPENDENCIAS: Dict[str, Tuple[str, ...]] = {
    # Borrar a una persona no puede borrar lo que hizo: se pierde el "quién",
    # nunca el registro. Es lo que hacía `ON DELETE SET NULL`.
    #
    # Hoy no se llega aquí: `usuarios` no está en `RECURSOS` y la API no
    # ofrece borrar cuentas (se desactivan con PATCH /auth/usuarios). Se deja
    # escrito porque el día que ese borrado exista, el fallo sería silencioso
    # y del peor tipo: perder el historial de alarmas de un turno entero por
    # dar de baja a quien lo reconoció.
    "usuarios": (
        "UPDATE {alarmas} SET usuario_id = NULL WHERE usuario_id = :id",
        "UPDATE {alarmas_def} SET usuario_id = NULL WHERE usuario_id = :id",
        "UPDATE {recetas} SET usuario_id = NULL WHERE usuario_id = :id",
        "UPDATE {receta_elementos} SET usuario_id = NULL WHERE usuario_id = :id",
        "UPDATE {receta_registros} SET usuario_id = NULL WHERE usuario_id = :id",
        "UPDATE {receta_valores} SET usuario_id = NULL WHERE usuario_id = :id",
    ),
    # Quitar una regla de alarma no borra los eventos que ya provocó: el
    # historial es justo lo que se quiere conservar.
    "alarmas_def": (
        "UPDATE {alarmas} SET alarma_def_id = NULL WHERE alarma_def_id = :id",
    ),
    # Una receta sí se lleva todo lo suyo, de abajo arriba: primero los
    # valores (que dependen de dos padres), luego registros y elementos.
    "recetas": (
        "DELETE FROM {receta_valores} WHERE receta_registro_id IN "
        "(SELECT id FROM {receta_registros} WHERE receta_id = :id)",
        "DELETE FROM {receta_valores} WHERE receta_elemento_id IN "
        "(SELECT id FROM {receta_elementos} WHERE receta_id = :id)",
        "DELETE FROM {receta_registros} WHERE receta_id = :id",
        "DELETE FROM {receta_elementos} WHERE receta_id = :id",
    ),
    "receta_elementos": (
        "DELETE FROM {receta_valores} WHERE receta_elemento_id = :id",
    ),
    "receta_registros": (
        "DELETE FROM {receta_valores} WHERE receta_registro_id = :id",
    ),
}


class Recurso:
    """Definición de una tabla expuesta por el CRUD."""

    def __init__(
        self,
        tabla: str,
        columnas: Dict[str, str],
        obligatorias: List[str],
        filtros: List[str],
        orden_defecto: str = "id",
        solo_lectura: bool = False,
        marca_creado: str = "",
        marca_actualizado: str = "",
        opcionales: Optional[List[str]] = None,
        solo_servidor: Optional[List[str]] = None,
    ) -> None:
        self.tabla = tabla
        # nombre -> tipo lógico: texto | numero | entero | fecha
        self.columnas = columnas
        self.obligatorias = obligatorias
        self.filtros = filtros
        self.orden_defecto = orden_defecto
        self.solo_lectura = solo_lectura
        # Columnas de fecha que rellena el servidor, no el cliente.
        self.marca_creado = marca_creado
        self.marca_actualizado = marca_actualizado
        # Columnas que pueden NO existir todavía en la base.
        #
        # Se añadieron al esquema después de la primera versión, y una base
        # en producción no las tiene hasta que se ejecute
        # `POST /db/{db_id}/esquema`. Sin esta lista, actualizar el backend
        # rompería la pantalla de alarmas de cualquier instalación existente:
        # el SELECT nombra las columnas una por una y el motor respondería
        # "Invalid column name 'usuario_id'". Con ella, el CRUD mira qué hay
        # de verdad y se adapta — la trazabilidad aparece cuando la columna
        # existe, y mientras tanto todo lo demás sigue funcionando.
        self.opcionales = list(opcionales or [])
        # Columnas que se LEEN por el CRUD pero que solo escribe el servidor,
        # por un camino propio. Hoy es una: `eliminado_en`, la papelera de
        # las reglas de alarma. Si se pudiera escribir con un PATCH genérico
        # (que pide rol `Usuarios`), cualquiera podría «eliminar» una alarma
        # saltándose el rol `Administradores` que exige borrarla — y sin que
        # el motor se enterase ni quedara apuntado en la auditoría.
        self.solo_servidor = list(solo_servidor or [])

    def editables(self) -> List[str]:
        """Columnas que el cliente puede escribir (nunca `id` ni las marcas)."""
        prohibidas = {"id", self.marca_creado, self.marca_actualizado,
                      *self.solo_servidor}
        return [c for c in self.columnas if c not in prohibidas]


# ====================================================================== #
# Catálogo cerrado de recursos
# ====================================================================== #
# Las cinco clases de alarma de TIA Portal, de más a menos grave. Se guardan
# con su nombre en inglés porque es como aparecen en TIA y en el editor de la
# vista: traducirlas aquí obligaría a traducir de vuelta al comparar.
CLASES_ALARMA = ("Critical", "Error", "Warning", "Maintenance", "Information")

# Cómo se evalúa una alarma. 'bit' es la discreta de TIA (mira un bit del
# tag y salta cuando está a 1) y '!bit' es la misma al revés (salta cuando el
# bit está a 0: «falta la señal de marcha», «se cayó el permisivo»). Las
# demás son analógicas y comparan contra `valor_limite`.
COMPARADORES = ("bit", "!bit", ">", ">=", "<", "<=", "==", "!=")

# Los que miran un bit en vez de comparar contra un límite.
COMPARADORES_DE_BIT = ("bit", "!bit")


RECURSOS: Dict[str, Recurso] = {
    # ------------------------------------------------------------------ #
    # alarmas_def · la CONFIGURACIÓN: qué se vigila
    # ------------------------------------------------------------------ #
    # Esto es lo que edita una persona, y lo que el editor de alarmas de la
    # vista ha estado enseñando sin tener dónde guardarlo. Es el equivalente
    # a la tabla "Discrete alarms" de TIA Portal.
    "alarmas_def": Recurso(
        tabla="alarmas_def",
        columnas={
            "id": "entero",
            # Quién configuró la regla. La sella el servidor desde el token.
            "usuario_id": "entero",
            "nombre": "texto",
            "texto": "texto",
            "clase": "texto",
            "tag": "texto",
            "bit_disparo": "entero",
            "comparador": "texto",
            "valor_limite": "numero",
            "banda_muerta": "numero",
            "tag_reconocimiento": "texto",
            "bit_reconocimiento": "entero",
            "area": "texto",
            "activo": "entero",
            "creado_en": "fecha",
            "actualizado_en": "fecha",
            # La papelera: NULL = en uso; con fecha = eliminada desde el
            # editor (y restaurable). Se lee por aquí; se escribe SOLO con
            # `CrudManager.cambiar_papelera()`, nunca con un PATCH.
            "eliminado_en": "fecha",
        },
        obligatorias=["nombre", "texto"],
        filtros=["clase", "tag", "area", "activo", "comparador", "usuario_id"],
        orden_defecto="id",
        marca_creado="creado_en",
        marca_actualizado="actualizado_en",
        opcionales=["usuario_id", "eliminado_en"],
        solo_servidor=["eliminado_en"],
    ),
    # ------------------------------------------------------------------ #
    # alarmas · los EVENTOS: qué pasó y cuándo
    # ------------------------------------------------------------------ #
    "alarmas": Recurso(
        tabla="alarmas",
        columnas={
            "id": "entero",
            "alarma_def_id": "entero",
            "plc_prg_id": "entero",
            "usuario_id": "entero",
            "tipo": "texto",
            "area": "texto",
            "severidad": "entero",
            "mensaje": "texto",
            "tag": "texto",
            "valor_disparo": "numero",
            "estado": "texto",
            "ts_activacion": "fecha",
            "ts_reconocimiento": "fecha",
            "ts_normalizacion": "fecha",
        },
        obligatorias=["mensaje"],
        filtros=["estado", "tipo", "area", "severidad", "tag", "usuario_id",
                 "plc_prg_id", "alarma_def_id"],
        orden_defecto="ts_activacion",
        marca_creado="ts_activacion",
    ),
    # ------------------------------------------------------------------ #
    # RECETAS · tres niveles, como en TIA Portal
    # ------------------------------------------------------------------ #
    #   recetas            "Recipe_1"            la receta
    #   receta_elementos   limon, azucar, pisco  sus columnas
    #   receta_registros   "Mezcla del lunes"    una mezcla concreta
    #   receta_valores     30 ml, 20 g, 60 ml    sus valores
    "recetas": Recurso(
        tabla="recetas",
        columnas={
            "id": "entero",
            "usuario_id": "entero",
            "nombre": "texto",
            "nombre_visible": "texto",
            "numero": "entero",
            "version": "texto",
            "ruta": "texto",
            "tipo": "texto",
            "max_registros": "entero",
            "tipo_comunicacion": "texto",
            "comprobar_limites": "entero",
            "informacion_herramienta": "texto",
            "activo": "entero",
            "creado_en": "fecha",
            "actualizado_en": "fecha",
        },
        obligatorias=["nombre"],
        filtros=["nombre", "numero", "tipo", "activo", "usuario_id"],
        orden_defecto="numero",
        marca_creado="creado_en",
        marca_actualizado="actualizado_en",
    ),
    "receta_elementos": Recurso(
        tabla="receta_elementos",
        columnas={
            "id": "entero",
            "receta_id": "entero",
            "plc_prg_id": "entero",
            # Quién movió los límites. `valor_minimo` y `valor_maximo` son la
            # última barrera antes de escribir en una máquina real.
            "usuario_id": "entero",
            "nombre": "texto",
            "nombre_visible": "texto",
            "tag": "texto",
            "tipo_dato": "texto",
            "longitud_dato": "entero",
            "valor_default": "numero",
            "valor_minimo": "numero",
            "valor_maximo": "numero",
            "valor_texto": "texto",
            "lugar_decimal": "entero",
            "decimales": "entero",
            "unidad": "texto",
            "informacion_herramienta": "texto",
            "orden": "entero",
            "activo": "entero",
            "creado_en": "fecha",
            "actualizado_en": "fecha",
        },
        obligatorias=["receta_id", "nombre"],
        filtros=["receta_id", "tag", "tipo_dato", "activo", "plc_prg_id",
                 "usuario_id"],
        orden_defecto="orden",
        marca_creado="creado_en",
        marca_actualizado="actualizado_en",
        opcionales=["usuario_id"],
    ),
    "receta_registros": Recurso(
        tabla="receta_registros",
        columnas={
            "id": "entero",
            "receta_id": "entero",
            "usuario_id": "entero",
            "nombre": "texto",
            "nombre_visible": "texto",
            "numero": "entero",
            "comentario": "texto",
            "ts_ultima_carga": "fecha",
            "activo": "entero",
            "creado_en": "fecha",
            "actualizado_en": "fecha",
        },
        obligatorias=["receta_id", "nombre"],
        filtros=["receta_id", "numero", "activo", "usuario_id"],
        orden_defecto="numero",
        marca_creado="creado_en",
        marca_actualizado="actualizado_en",
    ),
    "receta_valores": Recurso(
        tabla="receta_valores",
        columnas={
            "id": "entero",
            "receta_registro_id": "entero",
            "receta_elemento_id": "entero",
            # Quién escribió ESTA celda. El registro guarda quién editó la
            # mezcla, pero una mezcla la tocan varias personas.
            "usuario_id": "entero",
            "valor_num": "numero",
            "valor_texto": "texto",
        },
        obligatorias=["receta_registro_id", "receta_elemento_id"],
        filtros=["receta_registro_id", "receta_elemento_id", "usuario_id"],
        orden_defecto="id",
        opcionales=["usuario_id"],
    ),
    # Solo lectura: la escribe el historizador, no las personas.
    "plc_prg": Recurso(
        tabla="plc_prg",
        columnas={
            "id": "entero", "ts": "fecha", "plc_id": "texto",
            "programa": "texto", "tag": "texto", "valor_num": "numero",
            "valor_texto": "texto", "tipo": "texto",
        },
        obligatorias=[],
        filtros=["plc_id", "tag", "programa", "tipo"],
        orden_defecto="ts",
        solo_lectura=True,
    ),
}


class ErrorCrud(Exception):
    """Error de validación, con código HTTP y mensaje ya legible."""

    def __init__(self, mensaje: str, codigo: int = 400) -> None:
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.codigo = codigo


class ErrorPapelera(ErrorCrud):
    """
    La tabla no tiene la columna de la papelera, y no se pudo añadir.

    Es un caso con nombre propio —y no un `ErrorCrud` más— porque tiene
    arreglo y quien lo recibe puede ofrecerlo: lleva en `sql` la sentencia
    EXACTA, para este motor, que crea la columna. Pasa en las instalaciones
    donde el HMI se conecta con un usuario de solo datos (`db_datareader` +
    `db_datawriter` en SQL Server, que es lo que crea el asistente): ese
    usuario no puede hacer `ALTER TABLE`, a propósito, y tiene que ejecutarla
    quien administre la base.
    """

    def __init__(self, mensaje: str, sql: str, detalle: str = "") -> None:
        super().__init__(mensaje, 409)
        self.sql = sql
        self.detalle = detalle


class CrudManager:
    """Ejecuta el CRUD contra la conexión de BD que se indique."""

    def __init__(self, db_manager, settings) -> None:
        self._db = db_manager
        self._s = settings
        # (db_id, tabla) -> columnas que la tabla tiene DE VERDAD.
        #
        # Solo se consulta para los recursos con columnas opcionales, y una
        # sola vez por tabla y conexión: es una llamada de introspección, y
        # hacerla en cada listado añadiría un viaje a la base para responder
        # algo que no cambia entre dos peticiones.
        self._columnas_reales: Dict[Tuple[str, str], set] = {}

    def invalidar_columnas(self) -> None:
        """
        Olvida lo que se sabía de la estructura de las tablas.

        Lo llama el endpoint que migra el esquema: acaba de añadir columnas,
        y sin esto el CRUD seguiría creyendo que no existen hasta reiniciar
        el servicio — que es exactamente el momento en que alguien concluye
        que la migración "no funcionó".
        """
        self._columnas_reales.clear()

    # ------------------------------------------------------------------ #
    def _recurso(self, nombre: str) -> Recurso:
        r = RECURSOS.get((nombre or "").strip().lower())
        if r is None:
            raise ErrorCrud(
                f"Recurso '{nombre}' no válido. Opciones: "
                f"{', '.join(sorted(RECURSOS))}.", 404)
        return r

    def _db_id(self, db_id: Optional[str]) -> str:
        """
        Conexión a usar. Si no se indica, la configurada para el esquema del
        HMI; si tampoco, la primera dada de alta.
        """
        if db_id:
            return db_id
        preferida = getattr(self._s, "auth_db_id", "") or ""
        if preferida:
            return preferida
        conexiones = self._db.listar_conexiones()
        if not conexiones:
            raise ErrorCrud(
                "No hay ninguna conexión a base de datos dada de alta. "
                "Créala primero con POST /db.", 409)
        return conexiones[0]["db_id"]

    def _tabla(self, recurso: Recurso) -> str:
        """Nombre real de la tabla, con el prefijo del esquema si lo hay."""
        prefijo = getattr(self._s, "esquema_prefijo", "") or ""
        return _nombre_seguro(f"{prefijo}{recurso.tabla}")

    def _tablas_hmi(self) -> Dict[str, str]:
        """Nombres reales de las tablas del esquema, con prefijo y validados."""
        prefijo = getattr(self._s, "esquema_prefijo", "") or ""
        return {n: _nombre_seguro(f"{prefijo}{n}") for n in TABLAS_HMI}

    async def _driver(self, db_id: Optional[str]):
        try:
            return await self._db._driver_de(self._db_id(db_id))
        except ErrorCrud:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ErrorCrud(f"No se pudo abrir la conexión: {exc}", 503)

    async def _columnas(self, driver, recurso: Recurso, tabla: str,
                        db_id: str) -> List[str]:
        """
        Las columnas del recurso que existen en ESTA base, en orden.

        Para un recurso sin columnas opcionales devuelve las declaradas sin
        preguntar nada. Para los demás mira la tabla una vez y descarta las
        que aún no estén: una base a la que todavía no se le ha pasado
        `POST /db/{db_id}/esquema` sigue funcionando, sin la trazabilidad.

        Si la introspección falla (permisos, tabla ausente) se asume que las
        opcionales NO están. Es la suposición segura: como mucho se pierde
        una columna de auditoría; al revés, el SELECT entero reventaría.
        """
        if not recurso.opcionales:
            return list(recurso.columnas)

        clave = (db_id, tabla)
        reales = self._columnas_reales.get(clave)
        if reales is None:
            try:
                reales = {c["nombre"].lower()
                          for c in await driver.listar_columnas(tabla)}
            except Exception:  # noqa: BLE001
                reales = set()
            self._columnas_reales[clave] = reales

        return [c for c in recurso.columnas
                if c not in recurso.opcionales or c.lower() in reales]

    # ------------------------------------------------------------------ #
    def _convertir(self, recurso: Recurso, campo: str, valor: Any,
                   motor: str) -> Any:
        """Adapta el valor al tipo declarado. Lanza si no encaja."""
        tipo = recurso.columnas.get(campo, "texto")
        if valor is None:
            return None
        try:
            if tipo == "entero":
                if isinstance(valor, bool):
                    return 1 if valor else 0
                return int(valor)
            if tipo == "numero":
                if isinstance(valor, bool):
                    return 1.0 if valor else 0.0
                return float(valor)
            if tipo == "fecha":
                return ts_para_motor(valor, motor)
            return str(valor)
        except (TypeError, ValueError):
            raise ErrorCrud(
                f"El campo '{campo}' esperaba un valor de tipo {tipo} y llegó "
                f"'{valor}'.")

    @staticmethod
    def _ahora(motor: str) -> Any:
        return ts_para_motor(datetime.now(timezone.utc), motor)

    # ================================================================== #
    # Listar
    # ================================================================== #
    async def listar(
        self,
        recurso_nombre: str,
        db_id: Optional[str] = None,
        filtros: Optional[Dict[str, Any]] = None,
        desde: Optional[str] = None,
        hasta: Optional[str] = None,
        orden: Optional[str] = None,
        descendente: bool = True,
        limite: int = 100,
        offset: int = 0,
        nulos: Optional[List[str]] = None,
        id_menor_que: Optional[int] = None,
    ) -> dict:
        """
        Lista con filtros por columna declarada, rango de fechas y página.

        `nulos` son columnas que tienen que estar VACÍAS (`IS NULL`): es lo
        que permite pedir «las alarmas sin reconocer» a la base, en vez de
        traer las últimas N de cualquier estado y descartar aquí las que no
        (que era por lo que una pendiente antigua dejaba de verse).

        `id_menor_que` deja pasar solo las filas con un `id` más bajo. Sirve
        para leer una lista larga por tramos sin `offset`: con `orden="id"`,
        cada tramo pide «las siguientes por debajo de la última que tengo», y
        da igual que entre un tramo y otro entren o salgan filas — con
        `offset` se repetirían o se saltarían. Ojo: `total` cuenta entonces
        solo lo que queda por debajo de ese id.
        """
        recurso = self._recurso(recurso_nombre)
        driver = await self._driver(db_id)
        tabla = self._tabla(recurso)
        limite = max(1, min(int(limite), MAX_LIMITE))
        offset = max(0, int(offset))

        condiciones, parametros = self._filtrar(
            recurso, driver.motor, filtros, nulos)

        if id_menor_que is not None:
            condiciones.append("id < :id_menor_que")
            parametros["id_menor_que"] = int(id_menor_que)

        # El rango de fechas se aplica sobre la columna temporal del recurso.
        col_fecha = recurso.marca_creado or recurso.orden_defecto
        if desde and recurso.columnas.get(col_fecha) == "fecha":
            condiciones.append(f"{col_fecha} >= :desde")
            parametros["desde"] = ts_para_motor(desde, driver.motor)
        if hasta and recurso.columnas.get(col_fecha) == "fecha":
            condiciones.append(f"{col_fecha} <= :hasta")
            parametros["hasta"] = ts_para_motor(hasta, driver.motor)

        where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""

        # El ORDER BY no se puede bindear: se valida contra las columnas.
        col_orden = orden if orden in recurso.columnas else recurso.orden_defecto
        direccion = "DESC" if descendente else "ASC"

        columnas = ", ".join(
            await self._columnas(driver, recurso, tabla, self._db_id(db_id)))
        # Paginación portable: SQL Server necesita OFFSET/FETCH y ORDER BY.
        if driver.motor == "mssql":
            sql = (f"SELECT {columnas} FROM {tabla}{where} "
                   f"ORDER BY {col_orden} {direccion} "
                   f"OFFSET {offset} ROWS FETCH NEXT {limite} ROWS ONLY")
        else:
            sql = (f"SELECT {columnas} FROM {tabla}{where} "
                   f"ORDER BY {col_orden} {direccion} "
                   f"LIMIT {limite} OFFSET {offset}")

        try:
            resultado = await driver.query(sql, parametros, limite)
            total = await self._contar(driver, tabla, where, parametros)
        except Exception as exc:  # noqa: BLE001
            raise self._traducir(exc, tabla)

        salida = {"ok": True, "recurso": recurso_nombre, "tabla": tabla,
                  "total": total, "limite": limite, "offset": offset}
        salida.update(resultado.to_dict())
        return salida

    def _filtrar(self, recurso: Recurso, motor: str,
                 filtros: Optional[Dict[str, Any]],
                 nulos: Optional[List[str]] = None,
                 ) -> Tuple[List[str], Dict[str, Any]]:
        """
        Las condiciones del WHERE que salen de `filtros` (columna = valor) y
        de `nulos` (columna IS NULL), con sus parámetros.

        Un filtro sobre un campo no declarado se ignora, como siempre. Una
        columna de `nulos` que no existe NO: ignorarla devolvería la tabla
        entera a quien pidió justo lo contrario, y eso no lo pide un cliente
        despistado — es un error de programa.
        """
        condiciones: List[str] = []
        parametros: Dict[str, Any] = {}
        for campo, valor in (filtros or {}).items():
            if valor is None or campo not in recurso.filtros:
                continue                    # campo no declarado: se ignora
            condiciones.append(f"{campo} = :f_{campo}")
            parametros[f"f_{campo}"] = self._convertir(
                recurso, campo, valor, motor)
        for campo in (nulos or []):
            if campo not in recurso.columnas:
                raise ErrorCrud(
                    f"'{campo}' no es una columna de {recurso.tabla}.")
            condiciones.append(f"{campo} IS NULL")
        return condiciones, parametros

    async def contar_por(
        self,
        recurso_nombre: str,
        columna: str,
        db_id: Optional[str] = None,
        filtros: Optional[Dict[str, Any]] = None,
        nulos: Optional[List[str]] = None,
    ) -> Dict[Any, int]:
        """
        Cuántas filas hay de cada valor de `columna`, con los mismos filtros
        que `listar()`: `{valor: cuántas}`.

        Es UNA consulta, tenga la tabla las filas que tenga. La usa el motor
        de alarmas para decir cuántas pendientes hay de cada gravedad cuando
        son tantas que no se leen todas.
        """
        recurso = self._recurso(recurso_nombre)
        if columna not in recurso.columnas:
            raise ErrorCrud(
                f"'{columna}' no es una columna de {recurso.tabla}.")
        driver = await self._driver(db_id)
        tabla = self._tabla(recurso)
        condiciones, parametros = self._filtrar(
            recurso, driver.motor, filtros, nulos)
        where = (" WHERE " + " AND ".join(condiciones)) if condiciones else ""
        try:
            r = await driver.query(
                f"SELECT {columna} AS clave, COUNT(*) AS n FROM {tabla}{where} "
                f"GROUP BY {columna}", parametros, 1000)
        except Exception as exc:  # noqa: BLE001
            raise self._traducir(exc, tabla)
        return {f.get("clave"): int(f.get("n") or 0) for f in r.filas}

    async def _contar(self, driver, tabla: str, where: str,
                      parametros: dict) -> int:
        try:
            r = await driver.query(
                f"SELECT COUNT(*) AS n FROM {tabla}{where}", parametros, 1)
            return int(r.filas[0]["n"]) if r.filas else 0
        except Exception:  # noqa: BLE001
            return -1               # no es crítico: -1 = desconocido

    # ================================================================== #
    # Obtener uno
    # ================================================================== #
    async def obtener(self, recurso_nombre: str, id_: int,
                      db_id: Optional[str] = None) -> dict:
        recurso = self._recurso(recurso_nombre)
        driver = await self._driver(db_id)
        tabla = self._tabla(recurso)
        columnas = ", ".join(
            await self._columnas(driver, recurso, tabla, self._db_id(db_id)))

        try:
            r = await driver.query(
                f"SELECT {columnas} FROM {tabla} WHERE id = :id", {"id": id_}, 1)
        except Exception as exc:  # noqa: BLE001
            raise self._traducir(exc, tabla)

        if not r.filas:
            raise ErrorCrud(f"No existe {recurso_nombre} con id {id_}.", 404)
        return {"ok": True, "recurso": recurso_nombre, "fila": r.filas[0]}

    # ================================================================== #
    # Autoría: quién hizo cada escritura
    # ================================================================== #
    # Columna que enlaza una fila con la persona que la creó o la tocó.
    # La tienen `alarmas` (quién la reconoció), `recetas` y
    # `receta_registros` (quién la editó).
    COLUMNA_AUTOR = "usuario_id"

    @staticmethod
    def _sellar_autor(
        recurso, datos: Dict[str, Any], usuario_id: Optional[int]
    ) -> Dict[str, Any]:
        """
        Rellena `usuario_id` con el de la SESIÓN y descarta el que venga del
        cliente.

        **Esto es una barrera de seguridad, no una comodidad.** Antes el
        cuerpo de la petición traía `usuario_id` y se insertaba tal cual: un
        operario podía reconocer una alarma poniendo `usuario_id: 1` y el
        histórico diría que la reconoció el supervisor. Firmar una acción con
        la identidad de otro es exactamente lo que una trazabilidad de planta
        tiene que impedir.

        La regla es simple: **la identidad no se pide, se deduce del token**.
        El cliente ya no tiene voz en esto; lo que mande en ese campo se
        ignora en silencio (no se rechaza la petición: la vista puede seguir
        mandándolo por costumbre sin que nada se rompa).

        Si el recurso no tiene esa columna, no se toca nada. Si no hay sesión
        (instalación sin autenticación), tampoco: la columna admite NULL y
        eso es más honesto que inventarse un autor.
        """
        columnas = getattr(recurso, "columnas", None) or {}
        if CrudManager.COLUMNA_AUTOR not in columnas:
            return datos

        salida = dict(datos or {})
        # Fuera lo que haya mandado el cliente, siempre.
        salida.pop(CrudManager.COLUMNA_AUTOR, None)
        if usuario_id:
            salida[CrudManager.COLUMNA_AUTOR] = int(usuario_id)
        return salida

    # ================================================================== #
    # Crear
    # ================================================================== #
    async def crear(self, recurso_nombre: str, datos: Dict[str, Any],
                    db_id: Optional[str] = None,
                    usuario_id: Optional[int] = None) -> dict:
        recurso = self._recurso(recurso_nombre)
        if recurso.solo_lectura:
            raise ErrorCrud(
                f"'{recurso_nombre}' es de solo lectura: la escribe el "
                f"historizador a partir de los datos del PLC.", 405)

        datos = self._sellar_autor(recurso, datos, usuario_id)

        driver = await self._driver(db_id)
        tabla = self._tabla(recurso)
        # Las que existen DE VERDAD. En una base sin migrar, `usuario_id`
        # todavía no está: se descarta en silencio en vez de reventar el
        # INSERT entero. Se pierde la firma, no la fila.
        existentes = set(
            await self._columnas(driver, recurso, tabla, self._db_id(db_id)))

        valores: Dict[str, Any] = {}
        for campo in recurso.editables():
            if campo in datos and campo in existentes:
                valores[campo] = self._convertir(
                    recurso, campo, datos[campo], driver.motor)

        faltan = [c for c in recurso.obligatorias if not valores.get(c)]
        if faltan:
            raise ErrorCrud(
                f"Faltan campos obligatorios: {', '.join(faltan)}.")

        self._validar_reglas(recurso_nombre, valores)

        ahora = self._ahora(driver.motor)
        if recurso.marca_creado:
            valores[recurso.marca_creado] = ahora
        if recurso.marca_actualizado:
            valores[recurso.marca_actualizado] = ahora

        try:
            nuevo_id = await driver.insertar(tabla, valores)
        except Exception as exc:  # noqa: BLE001
            raise self._traducir(exc, tabla)

        # Un id 0 no es un id: significa que la fila se creó pero no se pudo
        # leer cuál es. Devolverlo tal cual es peor que fallar — la vista se
        # queda con un objeto que apunta a la nada, y el error real aparece
        # tres pasos después, disfrazado ("Faltan campos obligatorios:
        # receta_id"). Se dice aquí, donde todavía se entiende.
        if not nuevo_id:
            logger.error("INSERT en '%s' sin id devuelto (motor %s).",
                         tabla, driver.motor)
            raise ErrorCrud(
                f"La fila se creó en '{tabla}', pero el servidor no devolvió "
                f"su identificador, así que no se puede seguir trabajando con "
                f"ella. Actualiza la vista para verla.", 500)

        # La fila COMPLETA, no solo el id. La tabla tiene columnas con valor
        # por defecto (`activo`, `tipo`, `max_registros`, las marcas de
        # tiempo) y quien acaba de crear la fila no las conoce: sin esto la
        # vista pinta una fila a medias y la corrige sola en el siguiente
        # refresco, que es justo el parpadeo que se nota.
        fila: Dict[str, Any] = {}
        if nuevo_id:
            try:
                fila = (await self.obtener(recurso_nombre, nuevo_id, db_id))["fila"]
            except Exception:  # noqa: BLE001
                fila = {}

        logger.info("CRUD: creado %s id=%s en %s", recurso_nombre, nuevo_id, tabla)
        return {"ok": True, "recurso": recurso_nombre, "tabla": tabla,
                "id": nuevo_id, "fila": fila,
                "mensaje": f"{recurso_nombre.rstrip('s').capitalize()} creado."}

    # ================================================================== #
    # Actualizar
    # ================================================================== #
    async def actualizar(self, recurso_nombre: str, id_: int,
                         datos: Dict[str, Any],
                         db_id: Optional[str] = None,
                         usuario_id: Optional[int] = None) -> dict:
        recurso = self._recurso(recurso_nombre)
        if recurso.solo_lectura:
            raise ErrorCrud(f"'{recurso_nombre}' es de solo lectura.", 405)

        datos = self._sellar_autor(recurso, datos, usuario_id)

        driver = await self._driver(db_id)
        tabla = self._tabla(recurso)
        existentes = set(
            await self._columnas(driver, recurso, tabla, self._db_id(db_id)))

        valores: Dict[str, Any] = {}
        for campo in recurso.editables():
            if campo in datos and campo in existentes:
                valores[campo] = self._convertir(
                    recurso, campo, datos[campo], driver.motor)

        if not valores:
            raise ErrorCrud(
                f"No se indicó ningún campo modificable. Campos válidos: "
                f"{', '.join(recurso.editables())}.")

        # Las reglas se validan contra la fila COMPLETA, no solo contra lo que
        # llega. En un PATCH parcial de una receta puede venir únicamente
        # `valor_default`: sin leer el mínimo y el máximo ya guardados, la
        # comprobación de rango no haría nada y se podría colar un valor fuera
        # de límites en una máquina real. Este fue un bug detectado en pruebas.
        efectivos = dict(valores)
        if self._necesita_fila_completa(recurso_nombre, valores):
            try:
                actual = (await self.obtener(recurso_nombre, id_, db_id))["fila"]
            except ErrorCrud:
                raise
            except Exception:  # noqa: BLE001
                actual = {}
            for campo, valor in actual.items():
                efectivos.setdefault(campo, valor)

        self._validar_reglas(recurso_nombre, efectivos, parcial=True)

        if recurso.marca_actualizado:
            valores[recurso.marca_actualizado] = self._ahora(driver.motor)

        asignaciones = ", ".join(f"{c} = :{c}" for c in valores)
        parametros = dict(valores)
        parametros["id_filtro"] = id_

        try:
            filas = await driver._ejecutar_interno(
                f"UPDATE {tabla} SET {asignaciones} WHERE id = :id_filtro",
                parametros)
        except Exception as exc:  # noqa: BLE001
            raise self._traducir(exc, tabla)

        if filas == 0:
            raise ErrorCrud(f"No existe {recurso_nombre} con id {id_}.", 404)
        return {"ok": True, "recurso": recurso_nombre, "id": id_,
                "campos_actualizados": [c for c in valores],
                "mensaje": f"Actualizado {recurso_nombre} {id_}."}

    # ================================================================== #
    # Borrar
    # ================================================================== #
    async def borrar(self, recurso_nombre: str, id_: int,
                     db_id: Optional[str] = None) -> dict:
        recurso = self._recurso(recurso_nombre)
        if recurso.solo_lectura:
            raise ErrorCrud(
                f"'{recurso_nombre}' es de solo lectura. Para depurar el "
                f"histórico, hazlo con SQL directo y a conciencia.", 405)

        driver = await self._driver(db_id)
        tabla = self._tabla(recurso)

        # Lo que el motor ya no hace por nosotros. No va en una transacción
        # única a propósito: `_ejecutar_interno()` confirma cada sentencia, y
        # si algo se corta a medias el resultado es una fila padre que sigue
        # ahí con menos hijos — repetir el borrado la termina. Lo contrario
        # (padre borrado, hijos huérfanos) sí sería irreparable, y ese orden
        # no puede ocurrir: la padre se borra la última.
        limpieza = DEPENDENCIAS.get((recurso_nombre or "").strip().lower(), ())
        if limpieza:
            nombres = self._tablas_hmi()
            for plantilla in limpieza:
                try:
                    await driver._ejecutar_interno(
                        plantilla.format(**nombres), {"id": id_})
                except Exception as exc:  # noqa: BLE001
                    raise self._traducir(exc, tabla)

        try:
            filas = await driver._ejecutar_interno(
                f"DELETE FROM {tabla} WHERE id = :id", {"id": id_})
        except Exception as exc:  # noqa: BLE001
            raise self._traducir(exc, tabla)

        if filas == 0:
            raise ErrorCrud(f"No existe {recurso_nombre} con id {id_}.", 404)
        logger.info("CRUD: borrado %s id=%s", recurso_nombre, id_)
        return {"ok": True, "recurso": recurso_nombre, "id": id_,
                "mensaje": f"Eliminado {recurso_nombre} {id_}."}

    # ================================================================== #
    # Papelera: eliminar sin borrar, y restaurar
    # ================================================================== #
    # `borrar()` de arriba es para siempre. Para una regla de alarma eso es
    # demasiado: se elimina por error con un clic, y con ella se va el número
    # con el que el histórico la identifica (`alarmas.alarma_def_id` se pone
    # a NULL). La papelera es una fecha en la propia fila: la regla deja de
    # contar —el editor la baja a su tabla de eliminadas y el motor deja de
    # evaluarla— pero sigue ahí, con su id, para poder restaurarla.
    COLUMNA_PAPELERA = "eliminado_en"

    async def _asegurar_papelera(self, driver, recurso: Recurso, tabla: str,
                                 db_id: str) -> None:
        """
        Garantiza que la tabla tiene la columna de la papelera.

        Una base creada antes de que existiera no la tiene. Se añade aquí, en
        el momento en que hace falta, en vez de exigir que alguien pase antes
        por `POST /db/{db_id}/esquema`: quien pulsa el tachito de una alarma
        no tiene por qué saber qué es una migración. Solo se toca ESA tabla.

        Si no se puede (un usuario de base sin permiso de ALTER), se lanza
        `ErrorPapelera`, con la sentencia exacta que hay que pedirle a quien
        administre la base.
        """
        if self.COLUMNA_PAPELERA in await self._columnas(
                driver, recurso, tabla, db_id):
            return

        # Import perezoso: `migraciones` solo hace falta en este camino, y
        # así el CRUD no carga con él en cada arranque.
        from app.db.migraciones import _sql_add, asegurar_columnas_hmi
        from app.db.sql_driver import tipos_motor

        prefijo = getattr(self._s, "esquema_prefijo", "") or ""
        avisos: List[str] = []
        try:
            informe = await asegurar_columnas_hmi(
                driver, prefijo, solo=[recurso.tabla])
            for entrada in informe:
                avisos.extend(entrada.get("avisos", []))
        except Exception as exc:  # noqa: BLE001
            avisos.append(str(exc))

        # Lo que se sabía de la tabla ya no vale: acaba de cambiar.
        self._columnas_reales.pop((db_id, tabla), None)
        if self.COLUMNA_PAPELERA in await self._columnas(
                driver, recurso, tabla, db_id):
            logger.info("Papelera lista: columna %s añadida a %s.",
                        self.COLUMNA_PAPELERA, tabla)
            return

        # El usuario del HMI no pudo (no tiene permiso de estructura, a
        # propósito). Antes de pedirle nada a nadie se prueba con la cuenta
        # de Windows del servidor, que es con la que el asistente suele
        # crear la base en un equipo de planta: si ella puede, la columna
        # aparece sola y quien pulsó el tachito no se entera de nada. Ver
        # `DbManager.elevar_esquema`.
        elevar = getattr(self._db, "elevar_esquema", None)
        if elevar is not None:
            try:
                await elevar(db_id, prefijo, solo=[recurso.tabla])
            except Exception as exc:  # noqa: BLE001
                avisos.append(str(exc))
            self._columnas_reales.pop((db_id, tabla), None)
            if self.COLUMNA_PAPELERA in await self._columnas(
                    driver, recurso, tabla, db_id):
                logger.info("Papelera lista: columna %s añadida a %s con la "
                            "cuenta de Windows del servidor.",
                            self.COLUMNA_PAPELERA, tabla)
                return

        # La MISMA sentencia que se acaba de intentar, tal cual, para que
        # quien sí tiene permiso la pegue en su consola sin traducir nada.
        sql = _sql_add(driver.motor, tabla, self.COLUMNA_PAPELERA,
                       tipos_motor(driver.motor)["ts"])
        raise ErrorPapelera(
            f"Esta base de datos todavía no tiene la papelera de alarmas: a "
            f"la tabla '{tabla}' le falta la columna "
            f"`{self.COLUMNA_PAPELERA}`, y el usuario con el que el HMI se "
            f"conecta a la base no tiene permiso para añadirla. Se puede "
            f"añadir desde aquí con una cuenta de administrador de la base, "
            f"o ejecutando una sola vez: {sql}",
            sql=sql, detalle="; ".join(avisos))

    async def cambiar_papelera(self, recurso_nombre: str, id_: int,
                               eliminar: bool,
                               db_id: Optional[str] = None) -> dict:
        """
        Manda una fila a la papelera (`eliminar=True`) o la saca de ella.

        Devuelve la fila tal como queda. Es idempotente: eliminar lo ya
        eliminado conserva la fecha original (es cuándo se eliminó de verdad,
        no cuándo se repitió el clic), y restaurar lo que no estaba en la
        papelera no hace nada.

        No sella `usuario_id`: esa columna dice quién CONFIGURÓ la regla, y
        pisarla con quien la eliminó perdería justo eso. Quién eliminó o
        restauró queda en la auditoría, que lo apunta quien llama.
        """
        recurso = self._recurso(recurso_nombre)
        if self.COLUMNA_PAPELERA not in recurso.columnas:
            raise ErrorCrud(
                f"'{recurso_nombre}' no tiene papelera: sus filas se borran "
                f"con DELETE /crud/{recurso_nombre}/{{id}}.", 405)

        driver = await self._driver(db_id)
        tabla = self._tabla(recurso)
        real = self._db_id(db_id)
        await self._asegurar_papelera(driver, recurso, tabla, real)

        # Se lee antes de escribir, y no se mira el número de filas del
        # UPDATE: MySQL cuenta las que CAMBIAN, no las que encuentra, así que
        # restaurar algo ya restaurado devolvería 0 y parecería un 404.
        fila = (await self.obtener(recurso_nombre, id_, db_id))["fila"]
        ya_eliminada = bool(fila.get(self.COLUMNA_PAPELERA))

        if ya_eliminada != bool(eliminar):
            valor = self._ahora(driver.motor) if eliminar else None
            try:
                await driver._ejecutar_interno(
                    f"UPDATE {tabla} SET {self.COLUMNA_PAPELERA} = :valor "
                    f"WHERE id = :id", {"valor": valor, "id": id_})
            except Exception as exc:  # noqa: BLE001
                raise self._traducir(exc, tabla)
            fila = (await self.obtener(recurso_nombre, id_, db_id))["fila"]
            logger.info("CRUD: %s id=%s %s", recurso_nombre, id_,
                        "a la papelera" if eliminar else "restaurado")

        return {
            "ok": True, "recurso": recurso_nombre, "id": id_, "fila": fila,
            "eliminado": bool(eliminar),
            "mensaje": (f"{recurso_nombre} {id_} enviado a la papelera."
                        if eliminar else
                        f"{recurso_nombre} {id_} restaurado."),
        }

    @staticmethod
    def _necesita_fila_completa(recurso: str, valores: Dict[str, Any]) -> bool:
        """
        ¿Hay que leer la fila guardada para poder validar?

        Solo cuando se tocan campos cuya regla depende de otros campos. Se
        evita así un SELECT extra en cada PATCH que no lo necesite.
        """
        if recurso == "receta_elementos":
            return bool({"valor_default", "valor_minimo", "valor_maximo"}
                        & set(valores))
        return False

    # ================================================================== #
    # Reglas de negocio
    # ================================================================== #
    @staticmethod
    def _validar_reglas(recurso: str, valores: Dict[str, Any],
                        parcial: bool = False) -> None:
        """
        Validaciones que van más allá del tipo de dato.

        La de los elementos de receta es la importante: `valor_minimo <=
        valor_maximo` y el default dentro del rango. Estos números acaban
        escribiéndose en una máquina real; un rango invertido convierte la
        última barrera de seguridad en un adorno.
        """
        if recurso == "receta_elementos":
            mn = valores.get("valor_minimo")
            mx = valores.get("valor_maximo")
            df = valores.get("valor_default")
            if mn is not None and mx is not None and mn > mx:
                raise ErrorCrud(
                    f"valor_minimo ({mn}) no puede ser mayor que valor_maximo "
                    f"({mx}).")
            if df is not None:
                if mn is not None and df < mn:
                    raise ErrorCrud(
                        f"valor_default ({df}) está por debajo del mínimo ({mn}).")
                if mx is not None and df > mx:
                    raise ErrorCrud(
                        f"valor_default ({df}) supera el máximo ({mx}).")

        if recurso == "alarmas_def":
            clase = valores.get("clase")
            if clase and clase not in CLASES_ALARMA:
                raise ErrorCrud(
                    f"clase debe ser una de: {', '.join(CLASES_ALARMA)}. "
                    f"Son las cinco de TIA Portal, en el mismo orden de "
                    f"gravedad.")
            comp = valores.get("comparador")
            if comp and comp not in COMPARADORES:
                raise ErrorCrud(
                    f"comparador debe ser uno de: {', '.join(COMPARADORES)}. "
                    f"'bit' y '!bit' son alarmas discretas (miran un bit del "
                    f"tag: activo o inactivo); el resto son analógicas y "
                    f"comparan contra `valor_limite`.")
            # AQUÍ HABÍA UNA REGLA QUE YA NO ESTÁ, Y SE QUITÓ A PROPÓSITO.
            #
            # Decía: «con un comparador analógico hace falta `valor_limite`».
            # Suena razonable y era lo que impedía cambiar la condición desde
            # el editor: allí la condición y el límite son dos celdas, cada
            # una manda su PATCH con SOLO su campo, y la del comparador llega
            # la primera. Se validaba sin el límite a la vista —que aún no se
            # había podido escribir— y se rechazaba SIEMPRE: la celda volvía
            # sola a «Bit activo» y no había forma de configurar una alarma
            # analógica. Leer la fila guardada tampoco lo arreglaba (el
            # límite sigue vacío en ese instante).
            #
            # Una analógica sin límite no es un dato inválido, es una alarma
            # A MEDIO CONFIGURAR: el motor no la evalúa (`evaluar()` devuelve
            # None y no toca nada) y el editor la marca en ámbar y la cuenta
            # en el pie, igual que las que no tienen tag.
            bit = valores.get("bit_disparo")
            if bit is not None and not (0 <= int(bit) <= 63):
                raise ErrorCrud(
                    f"bit_disparo debe estar entre 0 y 63 (llegó {bit}): es "
                    f"la posición del bit que se vigila dentro del tag.")
            # El tag de RESET: donde se escribe al reconocer. Vacío vale
            # (reconocer no escribe nada); si trae algo, tiene que ser una
            # variable `<plc>|<tag>`, como el Trigger tag, y puede llevar
            # detrás la acción y la máscara de bits:
            # `<plc>|<tag>|accion=poner_0|mascara=0x0005` (ver
            # `reset_alarma.py`). Se valida aquí para que una acción mal
            # escrita no llegue a guardarse.
            reset = valores.get("tag_reconocimiento")
            if reset is not None and str(reset).strip():
                from app.core.reset_alarma import ErrorDeReset, separar
                try:
                    separar(reset)
                except ErrorDeReset as exc:
                    raise ErrorCrud(f"tag_reconocimiento: {exc}") from exc

        if recurso == "alarmas":
            sev = valores.get("severidad")
            if sev is not None and not (1 <= int(sev) <= 5):
                raise ErrorCrud("severidad debe estar entre 1 (crítica) y 5 "
                                "(informativa).")
            estado = valores.get("estado")
            validos = {"activa", "reconocida", "normalizada"}
            if estado and estado not in validos:
                raise ErrorCrud(
                    f"estado debe ser uno de: {', '.join(sorted(validos))}.")

    @staticmethod
    def _traducir(exc: Exception, tabla: str) -> ErrorCrud:
        """Convierte errores del motor en mensajes accionables."""
        texto = str(exc).lower()
        if any(x in texto for x in ("no such table", "doesn't exist",
                                    "does not exist", "invalid object name")):
            return ErrorCrud(
                f"La tabla '{tabla}' no existe. Crea el esquema primero con "
                f"POST /db/{{db_id}}/esquema.", 409)
        # Una columna que falta NO es un misterio: es una base a la que le
        # falta la última migración. Decirlo con el comando exacto ahorra la
        # media hora de buscar el nombre de la columna en el código.
        if ("no such column" in texto or "invalid column name" in texto
                or "unknown column" in texto
                or ("column" in texto and "does not exist" in texto)):
            return ErrorCrud(
                f"A la tabla '{tabla}' le falta alguna columna del esquema "
                f"actual. Ponla al día con POST /db/{{db_id}}/esquema: añade "
                f"lo que falte sin tocar los datos que ya hay. Detalle: {exc}",
                409)
        if "foreign key" in texto or "reference" in texto:
            return ErrorCrud(
                "Hay una referencia inválida: comprueba que `usuario_id` y "
                "`plc_prg_id` existan en sus tablas.", 409)
        if "unique" in texto or "duplicate" in texto:
            return ErrorCrud("Ya existe un registro con esos datos.", 409)
        return ErrorCrud(f"Error de base de datos: {exc}", 500)

    # ------------------------------------------------------------------ #
    @staticmethod
    def catalogo() -> dict:
        """Recursos disponibles y sus campos (para la vista)."""
        return {
            "recursos": [
                {
                    "recurso": nombre,
                    "tabla": r.tabla,
                    "solo_lectura": r.solo_lectura,
                    "columnas": r.columnas,
                    "obligatorias": r.obligatorias,
                    "filtros": r.filtros,
                    "editables": r.editables(),
                }
                for nombre, r in sorted(RECURSOS.items())
            ]
        }
