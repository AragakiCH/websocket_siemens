# -*- coding: utf-8 -*-
"""
provision.py
============
Crear la base de datos, su esquema y el usuario del HMI — una sola vez, con
credenciales de administrador que NO se guardan.

EL PRINCIPIO QUE NO SE ROMPE
----------------------------
Este proyecto repite en tres documentos que el backend no crea ni altera
estructura, y por eso `hmi_app` tiene `db_datareader` + `db_datawriter` y nada
más. Ese principio sigue intacto, porque aquí hay **dos actos distintos con
privilegios distintos**:

    OPERAR        el HMI, siempre     con `hmi_app`, solo filas
    PROVISIONAR   una persona, una vez  con `sa` / `root` / `postgres`

Lo que hace este módulo es dejar que la aplicación **pida prestada** una
credencial de administrador para una operación concreta, la use y la olvide.

Nada de lo que llega aquí se persiste: las credenciales de administrador viven
en memoria durante una petición y no entran en `conexiones.json`, ni en el log,
ni en la auditoría. Lo que se guarda después —si el usuario decide guardarlo—
es la conexión del HMI, con su usuario limitado, por la vía normal de
`POST /db`.

LO QUE NUNCA HACE
-----------------
* `DROP` de nada. Ni bases, ni tablas, ni usuarios.
* Cambiar o quitar algo de una tabla que ya existe. El DDL es `IF NOT
  EXISTS`, y lo único que se le hace a una tabla que ya está es AÑADIRLE las
  columnas que el esquema ganó después de crearla (`actualizar_esquema`).
* Dar permisos de estructura al usuario del HMI. Solo lectura y escritura de
  filas, que es lo que necesita para funcionar.

PONER AL DÍA UNA BASE QUE YA EXISTE
-----------------------------------
El mismo principio tiene una consecuencia: cuando una versión nueva del
programa necesita una columna más (la papelera de alarmas es
`alarmas_def.eliminado_en`), el usuario del HMI NO puede añadírsela a una
base creada antes. `actualizar_esquema()` es la misma idea de siempre —pedir
prestada una cuenta de administrador para una operación concreta— aplicada a
ese caso: entra con ella, crea las tablas que falten, añade las columnas que
falten y se va. En SQL Server sobre Windows esa cuenta puede ser la del
propio proceso (`Trusted_Connection`), que es como se suele crear la base en
un equipo de planta, y entonces no hay que escribir ninguna contraseña.

DE DÓNDE SALE EL ESQUEMA
------------------------
De `SqlDriver.ddl_esquema_hmi()`, el MISMO generador que produce
`sql/esquema_hmi_*.sql`. No hay una segunda copia del DDL que pueda quedarse
atrás: si mañana cambia una columna, cambian los dos a la vez.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.diagnostico import diagnosticar
from app.db.sql_driver import MOTORES, SqlDriver

logger = logging.getLogger("provision")

# Base a la que hay que conectarse para poder crear OTRA base. No se puede
# crear una base estando conectado a ella, así que hace falta una de servicio.
BASE_MANTENIMIENTO = {
    "mssql": "master",
    "postgresql": "postgres",
    "mysql": "",          # MySQL admite conectarse sin base seleccionada
}

# Collation por defecto. En español importa: con la de fábrica, buscar
# "valvula" no encuentra "Válvula" y la ñ no ordena donde debe.
COLLATION_DEFECTO = {
    "mssql": "Modern_Spanish_CI_AS",
    "mysql": "utf8mb4_unicode_ci",
    "postgresql": "",     # se hereda de la plantilla del cluster
}

_RE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_RE_COLLATION = re.compile(r"^[A-Za-z0-9_]{1,64}$")


def _ident(nombre: str, que: str) -> str:
    """
    Valida un identificador con lista blanca.

    Los nombres de base y de usuario NO se pueden pasar como parámetros
    bindeados —SQL no lo permite para identificadores—, así que van
    interpolados en el texto. La única defensa posible es no dejar pasar
    nada que no sea letras, dígitos y guion bajo.
    """
    nombre = (nombre or "").strip()
    if not _RE_IDENT.match(nombre):
        raise ValueError(
            f"{que} inválido: '{nombre}'. Solo letras, dígitos y guion bajo, "
            f"empezando por letra, hasta 63 caracteres."
        )
    return nombre


def _literal(valor: str, motor: str) -> str:
    """
    Escapa una contraseña para meterla en un literal SQL.

    Tampoco se puede bindear: `CREATE LOGIN ... WITH PASSWORD = :p` no es SQL
    válido en ningún motor. Se duplican las comillas simples y, en MySQL,
    también las barras invertidas, que ahí sí son carácter de escape.
    """
    v = (valor or "").replace("'", "''")
    if motor == "mysql":
        v = v.replace("\\", "\\\\")
    return v


def _url(
    motor: str, host: str, puerto: Optional[int], base: str,
    usuario: str, password: str, opciones: Optional[Dict[str, str]],
) -> str:
    """URL SQLAlchemy, reutilizando la construcción que ya sabe hacer SqlDriver."""
    return SqlDriver(
        motor=motor, host=host, puerto=puerto, base_datos=base,
        usuario=usuario, password=password, opciones=opciones or {},
    ).url()


def _motor_autocommit(url: str):
    """
    Engine en AUTOCOMMIT.

    `CREATE DATABASE` **no puede ejecutarse dentro de una transacción** ni en
    SQL Server ni en PostgreSQL, y SQLAlchemy 2.0 abre una por defecto. Sin
    esto el paso falla con un error que habla de transacciones y no de lo que
    de verdad se estaba intentando.
    """
    return create_async_engine(url, future=True).execution_options(
        isolation_level="AUTOCOMMIT"
    )


class Pasos:
    """Parte de lo ocurrido, paso a paso, para que la vista lo enseñe tal cual."""

    def __init__(self) -> None:
        self.items: List[Dict[str, Any]] = []

    def ok(self, paso: str, mensaje: str) -> None:
        self.items.append({"paso": paso, "ok": True, "mensaje": mensaje})
        logger.info("provision · %s: %s", paso, mensaje)

    def info(self, paso: str, mensaje: str) -> None:
        self.items.append({"paso": paso, "ok": True, "mensaje": mensaje,
                           "omitido": True})
        logger.info("provision · %s: %s", paso, mensaje)


# ====================================================================== #
# Deshacer el empate 18456 + 4060
# ====================================================================== #
async def afinar_diagnostico(
    diag: Dict[str, Any],
    *,
    motor: str,
    host: str,
    puerto: Optional[int],
    base_datos: str,
    usuario: str,
    password: str,
    opciones: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Convierte un diagnóstico ambiguo en uno cierto, preguntándole al servidor.

    SQL Server manda `Login failed (18456)` y `Cannot open database (4060)`
    **a la vez** en dos situaciones distintas:

        * el login no existe o la contraseña está mal
        * el login es correcto, pero la base no existe (o no tiene acceso)

    Leyendo el texto no se pueden separar, y equivocarse tiene consecuencias:
    ofrecer "¿creo la base?" cuando el problema es una contraseña manda a la
    persona a crear algo que ya existe.

    La forma de saberlo es la que usaría cualquier DBA: **probar esas mismas
    credenciales contra `master`**, que existe siempre.

        conecta a master  -> las credenciales valen  -> el problema es la base
        no conecta        -> las credenciales no valen

    Cuesta una conexión de más, y solo se paga cuando el diagnóstico quedó
    marcado como ambiguo. El resultado lleva una `nota` explicando cómo se
    supo: un diagnóstico que afirma más de lo que dice el error tiene que
    enseñar en qué se basa.
    """
    if motor == "sqlite" or not diag.get("ambiguo"):
        return diag

    mantenimiento = BASE_MANTENIMIENTO.get(motor, "")
    sonda = SqlDriver(
        motor=motor, host=host, puerto=puerto, base_datos=mantenimiento,
        usuario=usuario, password=password, opciones=opciones or {},
    )
    try:
        await sonda.connect()
        credenciales_ok = True
    except Exception:  # noqa: BLE001
        credenciales_ok = False
    finally:
        try:
            await sonda.disconnect()
        except Exception:  # noqa: BLE001
            pass

    etiqueta = mantenimiento or "el servidor"
    estado_bd = ""
    if credenciales_ok:
        # Las credenciales valen. Queda una tercera posibilidad que el `4060`
        # tampoco distingue: que la base EXISTA pero no se pueda abrir
        # —OFFLINE, RESTORING, SUSPECT, SINGLE_USER...—. Ofrecer "¿la creo?"
        # ahí sería absurdo: está delante, solo que no operativa.
        estado_bd = await _estado_base(
            motor, host, puerto, usuario, password, opciones or {}, base_datos)

        if estado_bd and estado_bd.upper() != "ONLINE":
            nota = (f"Comprobado: la base existe pero su estado es "
                    f"{estado_bd}.")
            forzar = "base_no_accesible"
        elif estado_bd == "ONLINE":
            # Existe, está sana y las credenciales valen: entonces lo que
            # falta es un USER mapeado dentro de ella o sus permisos.
            nota = (f"Comprobado: la base existe y está en línea, y este "
                    f"usuario entra en '{etiqueta}'.")
            forzar = "sin_permisos"
        else:
            nota = (f"Comprobado: con este usuario sí se puede entrar a "
                    f"'{etiqueta}', y esa base no aparece en el servidor.")
            forzar = "base_no_existe"
    else:
        nota = (f"Comprobado: con este usuario tampoco se puede entrar a "
                f"'{etiqueta}', así que el problema son las credenciales y no "
                f"la base de datos.")
        forzar = "credenciales"

    # Se reconstruye desde el MISMO texto de error, para no duplicar mensajes.
    class _Envuelto(Exception):
        pass

    return diagnosticar(
        _Envuelto(diag.get("detalle", "")),
        motor=motor, host=host, puerto=puerto,
        base_datos=base_datos,
        opciones=opciones or {}, forzar=forzar, nota=nota,
        estado_bd=estado_bd,
    )


async def _estado_base(
    motor: str, host: str, puerto: Optional[int], usuario: str,
    password: str, opciones: Dict[str, str], base_datos: str,
) -> str:
    """
    Estado de una base vista desde fuera, sin abrirla.

    Devuelve `"ONLINE"`, el estado real (`OFFLINE`, `RESTORING`, `SUSPECT`,
    `SINGLE_USER`…) o `""` si no existe. Cadena vacía también si no se pudo
    averiguar: es mejor no afirmar nada que afirmar de más.

    Solo SQL Server distingue estos estados; en MySQL y PostgreSQL una base o
    está o no está, así que ahí basta con comprobar la existencia.
    """
    mantenimiento = BASE_MANTENIMIENTO.get(motor, "")
    try:
        eng = _motor_autocommit(
            _url(motor, host, puerto, mantenimiento, usuario, password, opciones))
        try:
            async with eng.connect() as conn:
                if motor == "mssql":
                    q = text(
                        "SELECT state_desc, user_access_desc FROM sys.databases "
                        "WHERE name = :n")
                    fila = (await conn.execute(q, {"n": base_datos})).first()
                    if fila is None:
                        return ""
                    estado, acceso = str(fila[0] or ""), str(fila[1] or "")
                    # Una base ONLINE pero en SINGLE_USER/RESTRICTED_USER
                    # tampoco se puede abrir: para quien lo sufre es el mismo
                    # problema, así que el acceso manda sobre el estado.
                    if acceso.upper() not in ("MULTI_USER", ""):
                        return acceso
                    return estado
                return "ONLINE" if await _existe_base(conn, motor, base_datos) else ""
        finally:
            await eng.dispose()
    except Exception:  # noqa: BLE001
        return ""


# ====================================================================== #
# SQLite: no hay servidor, "crear la base" es crear un fichero
# ====================================================================== #
async def _provisionar_sqlite(ruta: str, crear_esquema: bool) -> Dict[str, Any]:
    pasos = Pasos()
    ruta = (ruta or "").strip()
    if not ruta:
        return {"ok": False, "mensaje": "Indica la ruta del fichero .db.",
                "pasos": pasos.items}

    carpeta = os.path.dirname(os.path.abspath(ruta))
    if carpeta and not os.path.isdir(carpeta):
        # ESTE es el fallo real de SQLite: el motor crea el fichero solo, pero
        # no la carpeta que lo contiene.
        os.makedirs(carpeta, exist_ok=True)
        pasos.ok("carpeta", f"Carpeta creada: {carpeta}")
    else:
        pasos.info("carpeta", "La carpeta ya existía.")

    driver = SqlDriver(motor="sqlite", base_datos=ruta)
    await driver.connect()          # crea el fichero si no estaba
    pasos.ok("base", f"Base de datos disponible en {ruta}")
    try:
        if crear_esquema:
            for nombre, sentencia in driver.ddl_esquema_hmi():
                await driver._ejecutar_interno(sentencia)
            pasos.ok("esquema", "Tablas del HMI creadas (o ya existían).")
        pasos.info("usuario", "SQLite no tiene usuarios: no hay nada que crear.")
        n = await _contar_tablas(driver, "sqlite")
        pasos.ok("verificacion",
                 f"El fichero se abre y contiene {n} tabla(s).")
    finally:
        await driver.disconnect()

    return {"ok": True, "pasos": pasos.items,
            "mensaje": "Base SQLite lista."}


# ====================================================================== #
# Motores con servidor
# ====================================================================== #
async def provisionar(
    *,
    motor: str,
    base_datos: str,
    host: str = "",
    puerto: Optional[int] = None,
    admin_usuario: str = "",
    admin_password: str = "",
    admin_windows: bool = False,
    opciones: Optional[Dict[str, str]] = None,
    crear_esquema: bool = True,
    usuario_hmi: str = "",
    password_hmi: str = "",
    usuario_verificar: str = "",
    password_verificar: str = "",
    collation: str = "",
) -> Dict[str, Any]:
    """
    Crea lo que falte, en orden, y devuelve el parte de cada paso.

        1. CREATE DATABASE (si no existe)
        2. Las tablas del HMI              (opcional)
        3. Usuario del HMI + permisos      (opcional)
        4. VERIFICAR entrando como ese usuario

    El paso 4 no es adorno: es la diferencia entre "se ejecutó el DDL" y "el
    HMI puede trabajar". Reproduce lo que un DBA hace a mano al final de una
    instalación —entrar con la cuenta de la aplicación, no con la de
    administrador, y contar las tablas— porque los tres pasos anteriores
    pueden salir bien y aun así la aplicación no poder entrar: un GRANT que no
    se aplicó, un usuario sin mapear, un rol mal asignado.

    Es IDEMPOTENTE: ejecutarlo dos veces no falla ni pisa nada. Los pasos ya
    hechos se informan como omitidos, no como error — que es lo correcto
    cuando alguien reintenta tras arreglar un fallo de un paso posterior.
    """
    motor = (motor or "").strip().lower()
    if motor not in MOTORES:
        return {"ok": False, "mensaje": f"Motor '{motor}' no soportado."}

    if motor == "sqlite":
        return await _provisionar_sqlite(base_datos, crear_esquema)

    try:
        base = _ident(base_datos, "Nombre de base de datos")
        usuario_hmi = _ident(usuario_hmi, "Usuario del HMI") if usuario_hmi else ""
    except ValueError as exc:
        return {"ok": False, "mensaje": str(exc)}

    if admin_windows and motor != "mssql":
        return {"ok": False,
                "mensaje": "La autenticación de Windows solo existe en SQL "
                           "Server."}

    if not admin_usuario and not admin_windows:
        return {"ok": False,
                "mensaje": "Hacen falta credenciales de administrador del "
                           "servidor (sa, root, postgres...) para crear una "
                           "base de datos."}

    if usuario_hmi and len(password_hmi or "") < 8:
        return {"ok": False,
                "mensaje": "La contraseña del usuario del HMI debe tener al "
                           "menos 8 caracteres."}

    coll = (collation or COLLATION_DEFECTO.get(motor, "")).strip()
    if coll and not _RE_COLLATION.match(coll):
        return {"ok": False, "mensaje": f"Collation inválida: '{coll}'."}

    pasos = Pasos()
    opciones = dict(opciones or {})
    mantenimiento = BASE_MANTENIMIENTO.get(motor, "")

    # Autenticación de Windows: en vez de usuario y contraseña, el driver ODBC
    # usa la identidad del PROCESO que abre la conexión, o sea la del backend.
    #
    # Es la mejor opción cuando el backend corre en la misma máquina que SQL
    # Server con una cuenta que ya es sysadmin: no hay que activar `sa`, no
    # hay contraseña de administrador viajando por la red, y no queda ninguna
    # credencial privilegiada que pueda filtrarse.
    #
    # El matiz importante: la identidad es la del BACKEND, no la de quien está
    # mirando el navegador. Si el servicio corre en otra máquina o con otra
    # cuenta, entrará como esa otra cuenta.
    if admin_windows:
        opciones["Trusted_Connection"] = "yes"
        admin_usuario, admin_password = "", ""

    url_admin = _url(motor, host, puerto, mantenimiento,
                     admin_usuario, admin_password, opciones)

    # ---------------- 1 · La base de datos ----------------------------
    # Se guarda fuera del `try` porque los mensajes de los pasos 2, 3 y 4 la
    # citan: decir "la base se creó" cuando el paso 1 acaba de decir "ya
    # existía" son dos afirmaciones contradictorias en la misma pantalla, y
    # quien lo lee no sabe a cuál creer.
    existe = False
    try:
        eng = _motor_autocommit(url_admin)
        try:
            async with eng.connect() as conn:
                existe = await _existe_base(conn, motor, base)
                if existe:
                    pasos.info("base", f"La base '{base}' ya existía; no se toca.")
                else:
                    await conn.execute(text(_sql_crear_base(motor, base, coll)))
                    pasos.ok("base", f"Base '{base}' creada"
                                     + (f" con collation {coll}." if coll else "."))
        finally:
            await eng.dispose()
    except Exception as exc:  # noqa: BLE001
        diag = diagnosticar(exc, motor=motor, host=host, puerto=puerto,
                            base_datos=mantenimiento, opciones=opciones)
        return {"ok": False, "pasos": pasos.items, "diagnostico": diag,
                "mensaje": f"{diag['titulo']}. {diag['sugerencia']}"}

    # Lo que de verdad pasó con la base. Se cita literal más abajo.
    hecho_base = (f"La base '{base}' ya existía"
                  if existe else f"La base '{base}' se creó")

    # ---------------- 2 · Las tablas ----------------------------------
    if crear_esquema:
        driver = SqlDriver(motor=motor, host=host, puerto=puerto,
                           base_datos=base, usuario=admin_usuario,
                           password=admin_password, opciones=opciones)

        # CONECTAR y CREAR TABLAS son dos fallos distintos y hasta ahora se
        # contaban como el mismo. `diagnosticar()` sabe leer errores de
        # conexión; un error de DDL ("Msg 1785 · may cause cycles or multiple
        # cascade paths") no lo entiende y caía en el cajón de "No se pudo
        # conectar" — que era justo lo contrario de lo que pasaba, porque
        # estábamos dentro de la base. Separarlos es la diferencia entre
        # "revisa tus credenciales" y "la sentencia que crea 'X' falló".
        try:
            await driver.connect()
        except Exception as exc:  # noqa: BLE001
            diag = diagnosticar(exc, motor=motor, host=host, puerto=puerto,
                                base_datos=base, opciones=opciones)
            return {"ok": False, "pasos": pasos.items, "diagnostico": diag,
                    "mensaje": f"{hecho_base}, pero no se pudo entrar en ella "
                               f"para crear las tablas. {diag['titulo']}."}

        objeto = ""
        columnas_nuevas: List[str] = []
        try:
            for nombre, sentencia in driver.ddl_esquema_hmi():
                objeto = nombre
                await driver._ejecutar_interno(sentencia)
            # Sobre una base que YA existía el DDL de arriba no hace nada
            # (`IF NOT EXISTS`), así que las columnas que el esquema ganó
            # después no llegarían nunca. Aquí se entra como administrador:
            # es el momento de añadirlas, que el usuario del HMI no podrá.
            if existe:
                from app.db.migraciones import asegurar_columnas_hmi
                objeto = "las columnas nuevas"
                for entrada in await asegurar_columnas_hmi(driver):
                    columnas_nuevas += [f"{entrada['tabla']}.{c}"
                                        for c in entrada["añadidas"]]
        except Exception as exc:  # noqa: BLE001
            diag = diagnosticar(exc, motor=motor, host=host, puerto=puerto,
                                base_datos=base, opciones=opciones)
            # El diagnóstico de conexión no aplica: se sobreescribe con lo
            # que de verdad ocurrió, conservando el texto literal del motor
            # en `detalle`, que es lo único que se puede buscar.
            diag = {
                **diag,
                "codigo": "ddl",
                "titulo": f"Falló la creación de '{objeto}'",
                "mensaje": (
                    f"Se entró en '{base}' sin problema, pero el servidor "
                    f"rechazó la sentencia que crea '{objeto}'. No es un "
                    f"problema de conexión ni de permisos de acceso."
                ),
                "sugerencia": (
                    "El detalle técnico de abajo es el mensaje literal del "
                    "motor. Si menciona permisos, esa cuenta puede entrar "
                    "pero no crear objetos: hace falta db_owner o dbcreator. "
                    "Si menciona 'cycles or multiple cascade paths', el "
                    "esquema es el problema, no tú."
                ),
            }
            return {"ok": False, "pasos": pasos.items, "diagnostico": diag,
                    "mensaje": f"{hecho_base}, pero falló al crear "
                               f"'{objeto}'. Mira el detalle técnico."}
        finally:
            await driver.disconnect()

        pasos.ok("esquema", "Tablas del HMI creadas (o ya existían): "
                            "usuarios, plc_prg, alarmas_def, alarmas, "
                            "recetas, receta_elementos, receta_registros, "
                            "receta_valores."
                 + (f" Columnas añadidas: {', '.join(columnas_nuevas)}."
                    if columnas_nuevas else ""))
    else:
        pasos.info("esquema", "No se pidió crear las tablas.")

    # ---------------- 3 · El usuario del HMI --------------------------
    if usuario_hmi:
        try:
            notas = await _crear_usuario(motor, host, puerto, base,
                                         admin_usuario, admin_password,
                                         opciones, usuario_hmi, password_hmi)
            pasos.ok("usuario", " ".join(notas))
        except Exception as exc:  # noqa: BLE001
            diag = diagnosticar(exc, motor=motor, host=host, puerto=puerto,
                                base_datos=base, opciones=opciones)
            # Msg 15118: SQL Server aplica la política de contraseñas de
            # Windows (mayúscula, minúscula, número, símbolo, y que no
            # contenga el nombre del usuario). El texto del driver viene en
            # inglés y habla de «operating system policy», que no orienta a
            # nadie: se dice en claro qué contraseña hace falta.
            if "15118" in str(exc) or "not complex enough" in str(exc):
                diag = {
                    **diag,
                    "codigo": "password_debil",
                    "titulo": "SQL Server rechazó la contraseña del usuario",
                    "mensaje": (
                        f"La contraseña de '{usuario_hmi}' no cumple la "
                        f"política de contraseñas de Windows que aplica este "
                        f"SQL Server. La base y las tablas ya están: solo "
                        f"falta el usuario."
                    ),
                    "sugerencia": (
                        "Escribe arriba una contraseña con mayúscula, "
                        "minúscula, número y símbolo, de 8 o más caracteres, "
                        "y que NO contenga el nombre del usuario "
                        f"('{usuario_hmi}'). Ejemplo: Scada2026!Hmi. Luego "
                        "pulsa «Crear el usuario» otra vez."
                    ),
                }
            return {"ok": False, "pasos": pasos.items, "diagnostico": diag,
                    "mensaje": f"{hecho_base} y las tablas están, pero no se "
                               f"pudo crear el usuario: {diag['titulo']}."}
    else:
        pasos.info("usuario", "No se pidió crear usuario; se usará uno que ya "
                              "exista.")

    # ---------------- 4 · Verificación con la cuenta de la aplicación ---
    # Con la cuenta del HMI, NO con la de administrador. Es la única prueba
    # que representa lo que va a pasar en producción: sa entra siempre, y eso
    # no demuestra nada sobre si `hmi_app` puede.
    usuario_prueba = usuario_verificar or usuario_hmi
    password_prueba = password_verificar or password_hmi
    if usuario_prueba and password_prueba:
        # SIN `Trusted_Connection`. Con «autenticación de Windows» marcada,
        # `opciones` lleva `Trusted_Connection=yes`, y ODBC entonces IGNORA
        # usuario y contraseña y entra con la cuenta de Windows: la prueba
        # decía «'administrador' entra y ve 8 tablas» en un servidor en modo
        # «solo Windows» donde ese login no podía entrar, y un segundo
        # después la conexión real fallaba con 18456. La verificación tiene
        # que hacerse EXACTAMENTE como va a conectar el HMI.
        opciones_prueba = {k: v for k, v in opciones.items()
                           if k.lower() not in ("trusted_connection", "trustedconnection")}
        try:
            comprobante = SqlDriver(
                motor=motor, host=host, puerto=puerto, base_datos=base,
                usuario=usuario_prueba, password=password_prueba,
                opciones=opciones_prueba,
            )
            await comprobante.connect()
            try:
                n = await _contar_tablas(comprobante, motor)
            finally:
                await comprobante.disconnect()
            pasos.ok(
                "verificacion",
                f"'{usuario_prueba}' entra en '{base}' y ve {n} tabla(s). "
                f"La conexión del HMI va a funcionar.",
            )
        except Exception as exc:  # noqa: BLE001
            diag = diagnosticar(exc, motor=motor, host=host, puerto=puerto,
                                base_datos=base, opciones=opciones)
            return {
                "ok": False, "pasos": pasos.items, "diagnostico": diag,
                "mensaje": (
                    f"{hecho_base} y las tablas están, pero "
                    f"'{usuario_prueba}' todavía no puede entrar: "
                    f"{diag['titulo']}."
                ),
            }
    else:
        pasos.info("verificacion",
                   "Sin credenciales del HMI que probar; se verificará al "
                   "guardar la conexión.")

    return {"ok": True, "pasos": pasos.items, "base_datos": base,
            "mensaje": f"'{base}' lista para usar."}


async def actualizar_esquema(
    *,
    motor: str,
    base_datos: str,
    host: str = "",
    puerto: Optional[int] = None,
    admin_usuario: str = "",
    admin_password: str = "",
    admin_windows: bool = False,
    opciones: Optional[Dict[str, str]] = None,
    prefijo: str = "",
    solo: Optional[List[str]] = None,
    crear_tablas: bool = True,
) -> Dict[str, Any]:
    """
    Pone al día el esquema del HMI de una base que YA existe, entrando con
    una cuenta de administrador prestada (ver la cabecera del módulo).

        1. Las tablas que falten   (`CREATE ... IF NOT EXISTS`; opcional)
        2. Las columnas que falten (`ALTER TABLE ... ADD`, solo añadir)

    `solo` limita el paso 2 a esas tablas. Nada se guarda: las credenciales
    viven lo que dura la llamada. Devuelve
    `{ok, mensaje, columnas: <informe>, añadidas: [tabla.columna], ...}`.
    Nunca lanza: un fallo vuelve como `ok: False` con su diagnóstico.
    """
    # Import perezoso: `migraciones` importa de `sql_driver`, igual que este
    # módulo; así no hay ciclo y no se carga si nadie actualiza nada.
    from app.db.migraciones import asegurar_columnas_hmi, resumir

    motor = (motor or "").strip().lower()
    if motor not in MOTORES:
        return {"ok": False, "mensaje": f"Motor '{motor}' no soportado."}
    if motor == "sqlite":
        return {"ok": False,
                "mensaje": "En SQLite no hay cuenta de administrador: quien "
                           "abre el fichero ya puede cambiar su estructura."}
    if admin_windows and motor != "mssql":
        return {"ok": False,
                "mensaje": "La autenticación de Windows solo existe en SQL "
                           "Server."}
    if not admin_usuario and not admin_windows:
        return {"ok": False,
                "mensaje": "Hace falta una cuenta de administrador de la "
                           "base (sa, root, postgres...) para cambiar su "
                           "estructura."}

    opciones = dict(opciones or {})
    if admin_windows:
        opciones["Trusted_Connection"] = "yes"
        admin_usuario, admin_password = "", ""
    else:
        # Con usuario y contraseña, `Trusted_Connection` haría que ODBC los
        # IGNORASE y entrara con la cuenta de Windows (ver el paso 4 de
        # `provisionar`): se entraría con una cuenta distinta de la escrita.
        opciones = {k: v for k, v in opciones.items()
                    if k.lower() not in ("trusted_connection",
                                         "trustedconnection")}

    driver = SqlDriver(motor=motor, host=host, puerto=puerto,
                       base_datos=base_datos, usuario=admin_usuario,
                       password=admin_password, opciones=opciones)
    try:
        await driver.connect()
    except Exception as exc:  # noqa: BLE001
        diag = diagnosticar(exc, motor=motor, host=host, puerto=puerto,
                            base_datos=base_datos, opciones=opciones)
        return {"ok": False, "diagnostico": diag,
                "mensaje": f"No se pudo entrar en '{base_datos}' con esa "
                           f"cuenta: {diag['titulo']}. {diag['sugerencia']}"}

    fallos: List[str] = []
    try:
        if crear_tablas:
            for nombre, sentencia in driver.ddl_esquema_hmi(prefijo or ""):
                try:
                    await driver._ejecutar_interno(sentencia)
                except Exception as exc:  # noqa: BLE001
                    texto = str(exc).lower()
                    if ("duplicate key name" in texto
                            or "already exists" in texto):
                        continue
                    fallos.append(f"{nombre}: {exc}")
        informe = await asegurar_columnas_hmi(driver, prefijo or "", solo=solo)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False,
                "mensaje": f"Se entró en '{base_datos}', pero la revisión "
                           f"de columnas falló: {exc}"}
    finally:
        await driver.disconnect()

    añadidas = [f"{e['tabla']}.{c}" for e in informe for c in e["añadidas"]]
    # Un aviso de «no se pudo añadir» es un fallo; el de una clave foránea
    # que no entró, no: la columna está y el programa funciona.
    no_pudo = [a for e in informe for a in e["avisos"]
               if a.startswith("No se pudo añadir")]
    ok = not fallos and not no_pudo
    mensaje = resumir(informe)
    if fallos:
        mensaje += f" {len(fallos)} tabla(s) no se pudieron crear: {fallos[0]}"
    if no_pudo:
        mensaje += (" Esa cuenta tampoco tiene permiso para cambiar la "
                    "estructura: " + no_pudo[0])
    if añadidas:
        logger.info("Esquema de '%s' puesto al día con una cuenta de "
                    "administrador%s: %s.", base_datos,
                    " (la de Windows del servidor)" if admin_windows else "",
                    ", ".join(añadidas))
    return {"ok": ok, "mensaje": mensaje, "columnas": informe,
            "añadidas": añadidas, "fallos": fallos + no_pudo,
            "con_windows": bool(admin_windows)}


async def _contar_tablas(driver: SqlDriver, motor: str) -> int:
    """Cuántas tablas ve ese usuario. Equivale al SELECT final de un DBA."""
    if motor == "mssql":
        sql = "SELECT COUNT(*) AS n FROM sys.tables"
    elif motor == "mysql":
        sql = ("SELECT COUNT(*) AS n FROM information_schema.tables "
               "WHERE table_schema = DATABASE()")
    elif motor == "postgresql":
        sql = ("SELECT COUNT(*) AS n FROM information_schema.tables "
               "WHERE table_schema = 'public'")
    else:
        sql = ("SELECT COUNT(*) AS n FROM sqlite_master "
               "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
    r = await driver.query(sql, limite=1)
    return int(r.filas[0]["n"]) if r.filas else 0


# ---------------------------------------------------------------------- #
# SQL por motor
# ---------------------------------------------------------------------- #
async def _existe_base(conn, motor: str, base: str) -> bool:
    if motor == "mssql":
        q = text("SELECT 1 FROM sys.databases WHERE name = :n")
    elif motor == "postgresql":
        q = text("SELECT 1 FROM pg_database WHERE datname = :n")
    else:  # mysql
        q = text("SELECT 1 FROM information_schema.schemata "
                 "WHERE schema_name = :n")
    r = await conn.execute(q, {"n": base})
    return r.first() is not None


def _sql_crear_base(motor: str, base: str, coll: str) -> str:
    if motor == "mssql":
        # `base` y `coll` están validados con lista blanca: ver _ident().
        return f"CREATE DATABASE [{base}]" + (f" COLLATE {coll}" if coll else "")
    if motor == "mysql":
        cs = "utf8mb4"
        return (f"CREATE DATABASE IF NOT EXISTS `{base}` "
                f"CHARACTER SET {cs}" + (f" COLLATE {coll}" if coll else ""))
    # PostgreSQL: no tiene IF NOT EXISTS, por eso se comprueba antes.
    #
    # Sin LC_COLLATE a propósito: en PostgreSQL la collation se hereda de la
    # plantilla del cluster, y forzar otra distinta exige que exista una
    # plantilla compatible — si no, falla con "new collation is incompatible".
    # Heredar es lo que funciona en el 99 % de las instalaciones.
    return f'CREATE DATABASE "{base}"' 


async def _crear_usuario(
    motor: str, host: str, puerto: Optional[int], base: str,
    admin_usuario: str, admin_password: str, opciones: Dict[str, str],
    usuario: str, password: str,
) -> List[str]:
    """
    Crea el usuario del HMI y le da lectura/escritura de FILAS sobre `base`.

    Deliberadamente **sin** permisos de estructura: ni `db_ddladmin` en SQL
    Server, ni `CREATE`/`ALTER`/`DROP` en MySQL, ni `OWNER` en PostgreSQL. El
    HMI escribe datos; las tablas ya están hechas cuando llega aquí.

    **Si el usuario ya existe NO se le cambia la contraseña.** Es una decisión
    a propósito: alguien que se equivoca al teclear su contraseña y pulsa
    "crear usuario" esperaría que le dijeran que ya existe, no que le
    reescribieran la credencial de una cuenta en uso. Lo que sí se hace es
    (re)aplicar los permisos, que es idempotente y arregla el caso de un
    usuario creado a mano al que se le olvidó el GRANT.

    Devuelve la lista de lo que ocurrió, para que el parte diga la verdad en
    vez de un "creado" genérico.
    """
    pwd = _literal(password, motor)
    notas: List[str] = []

    if motor == "mssql":
        # El login vive en el servidor (master) y el usuario dentro de la base:
        # son dos objetos distintos y hacen falta los dos.
        #
        # ...salvo que el login sea ADMINISTRADOR DEL SERVIDOR (`sa` o
        # cualquier miembro de `sysadmin`). Esos entran en todas las bases
        # como `dbo` sin estar mapeados, y SQL Server se niega a mapearlos:
        #
        #   Msg 15405 · Cannot use the special principal 'sa'.
        #
        # Así que con ellos no hay usuario que crear ni rol que dar. Lo único
        # que puede hacer falta es ENCENDERLOS: cuando SQL Server se instala
        # en modo "solo Windows" (lo que hace, por ejemplo, el instalador de
        # TIA Portal con su instancia TEW_SQLEXPRESS), `sa` queda deshabilitado
        # y con una contraseña aleatoria que nadie conoce. Habilitarlo sin
        # ponerle contraseña sería dejarlo igual de inservible, por eso en ese
        # caso —y SOLO en ese, con la cuenta muerta— sí se le pone la que el
        # usuario acaba de escribir. Un login activo no se toca, como siempre.
        es_sysadmin = False
        eng = _motor_autocommit(
            _url(motor, host, puerto, "master", admin_usuario,
                 admin_password, opciones))
        try:
            async with eng.connect() as conn:
                # `sid = 0x01` es `sa` aunque lo hayan renombrado; el resto de
                # sysadmin se mira por pertenencia al rol, no por nombre.
                fila = (await conn.execute(text(
                    "SELECT p.is_disabled, "
                    "  CASE WHEN p.sid = 0x01 OR EXISTS ("
                    "    SELECT 1 FROM sys.server_role_members rm "
                    "    JOIN sys.server_principals r "
                    "      ON r.principal_id = rm.role_principal_id "
                    "    WHERE rm.member_principal_id = p.principal_id "
                    "      AND r.name = 'sysadmin') THEN 1 ELSE 0 END "
                    "FROM sys.server_principals p WHERE p.name = :n"),
                    {"n": usuario})).first()
                es_sysadmin = fila is not None and int(fila[1] or 0) == 1
                if fila is None:
                    await conn.execute(text(
                        f"CREATE LOGIN [{usuario}] WITH PASSWORD = N'{pwd}', "
                        f"DEFAULT_DATABASE = [{base}]"))
                    notas.append(f"Login '{usuario}' creado.")
                elif es_sysadmin:
                    if bool(fila[0]):
                        await conn.execute(text(
                            f"ALTER LOGIN [{usuario}] ENABLE"))
                        if pwd:
                            await conn.execute(text(
                                f"ALTER LOGIN [{usuario}] WITH PASSWORD = "
                                f"N'{pwd}'"))
                        notas.append(
                            f"El login '{usuario}' estaba DESHABILITADO "
                            f"(típico de una instalación en modo 'solo "
                            f"Windows'): se ha habilitado y se le ha puesto "
                            f"la contraseña indicada.")
                    else:
                        notas.append(f"El login '{usuario}' ya existía y está "
                                     f"activo (no se toca su contraseña).")
                    notas.append(
                        f"'{usuario}' es administrador del servidor "
                        f"(sysadmin): entra en '{base}' como dbo con todos "
                        f"los permisos, así que no hace falta mapearlo ni "
                        f"darle roles. Para producción conviene una cuenta "
                        f"limitada, pero funcionar, funciona.")
                else:
                    notas.append(f"El login '{usuario}' ya existía "
                                 f"(no se toca su contraseña).")

                # Un login de SQL (con contraseña) no sirve de nada si el
                # servidor solo admite autenticación de Windows: el intento
                # de entrar fallaría con 18456 por mucho que exista. Se
                # comprueba aquí, que es donde todavía se puede avisar con
                # contexto; cambiarlo exige tocar el registro y REINICIAR el
                # servicio, cosa que un backend no debe hacer por su cuenta.
                modo = (await conn.execute(text(
                    "SELECT CONVERT(int, SERVERPROPERTY("
                    "'IsIntegratedSecurityOnly'))"))).scalar()
                if int(modo or 0) == 1:
                    notas.append(
                        "ATENCIÓN: este SQL Server está en modo de "
                        "autenticación 'solo Windows', así que NINGÚN login "
                        "con contraseña (ni este) podrá entrar hasta activar "
                        "el modo mixto: en SSMS → clic derecho en el servidor "
                        "→ Propiedades → Seguridad → 'Modo de autenticación "
                        "de SQL Server y Windows', y reinicia el servicio. O "
                        "marca 'Usar la autenticación de Windows' en la "
                        "conexión del HMI y olvídate de la contraseña.")
        finally:
            await eng.dispose()

        if es_sysadmin:
            return notas

        eng = _motor_autocommit(
            _url(motor, host, puerto, base, admin_usuario,
                 admin_password, opciones))
        try:
            async with eng.connect() as conn:
                existe = await conn.execute(
                    text("SELECT 1 FROM sys.database_principals WHERE name = :n"),
                    {"n": usuario})
                if existe.first() is None:
                    await conn.execute(text(
                        f"CREATE USER [{usuario}] FOR LOGIN [{usuario}]"))
                    notas.append(f"Usuario '{usuario}' mapeado dentro de "
                                 f"'{base}'.")
                await conn.execute(text(
                    f"ALTER ROLE db_datareader ADD MEMBER [{usuario}]"))
                await conn.execute(text(
                    f"ALTER ROLE db_datawriter ADD MEMBER [{usuario}]"))
                notas.append("Permisos de lectura y escritura de filas "
                             "aplicados (sin permisos de estructura).")
        finally:
            await eng.dispose()
        return notas

    if motor == "mysql":
        eng = _motor_autocommit(
            _url(motor, host, puerto, "", admin_usuario,
                 admin_password, opciones))
        try:
            async with eng.connect() as conn:
                # '%' = desde cualquier host. El backend puede estar en otra
                # máquina que la base, que es lo normal en planta.
                existe = await conn.execute(
                    text("SELECT 1 FROM mysql.user WHERE user = :n"),
                    {"n": usuario})
                if existe.first() is None:
                    await conn.execute(text(
                        f"CREATE USER '{usuario}'@'%' IDENTIFIED BY '{pwd}'"))
                    notas.append(f"Usuario '{usuario}' creado.")
                else:
                    notas.append(f"El usuario '{usuario}' ya existía "
                                 f"(no se toca su contraseña).")
                await conn.execute(text(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE "
                    f"ON `{base}`.* TO '{usuario}'@'%'"))
                await conn.execute(text("FLUSH PRIVILEGES"))
                notas.append(f"Permisos de lectura y escritura sobre "
                             f"'{base}' aplicados.")
        finally:
            await eng.dispose()
        return notas

    # PostgreSQL: el rol es del cluster; los permisos, de la base.
    eng = _motor_autocommit(
        _url(motor, host, puerto, "postgres", admin_usuario,
             admin_password, opciones))
    try:
        async with eng.connect() as conn:
            existe = await conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :n"),
                {"n": usuario})
            if existe.first() is None:
                await conn.execute(text(
                    f"CREATE ROLE \"{usuario}\" LOGIN PASSWORD '{pwd}'"))
                notas.append(f"Rol '{usuario}' creado.")
            else:
                notas.append(f"El rol '{usuario}' ya existía "
                             f"(no se toca su contraseña).")
            await conn.execute(text(
                f'GRANT CONNECT ON DATABASE "{base}" TO "{usuario}"'))
    finally:
        await eng.dispose()

    eng = _motor_autocommit(
        _url(motor, host, puerto, base, admin_usuario,
             admin_password, opciones))
    try:
        async with eng.connect() as conn:
            await conn.execute(text(
                f'GRANT USAGE ON SCHEMA public TO "{usuario}"'))
            await conn.execute(text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES "
                f'IN SCHEMA public TO "{usuario}"'))
            # Las claves son BIGSERIAL: cada INSERT pide el siguiente número
            # a una SECUENCIA, y en PostgreSQL eso es un permiso aparte del
            # de la tabla. Sin él el usuario del HMI puede leer pero no
            # insertar ni una fila («permission denied for sequence
            # usuarios_id_seq» al crear la primera cuenta). Es permiso de
            # usar la numeración, no de estructura.
            await conn.execute(text(
                f"GRANT USAGE, SELECT ON ALL SEQUENCES "
                f'IN SCHEMA public TO "{usuario}"'))
            await conn.execute(text(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                f'GRANT USAGE, SELECT ON SEQUENCES TO "{usuario}"'))
            # Para las tablas que se creen DESPUÉS: sin esto, añadir una tabla
            # mañana dejaría al HMI sin acceso a ella y el fallo aparecería
            # semanas más tarde.
            await conn.execute(text(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES "
                f'TO "{usuario}"'))
            notas.append(f"Permisos de lectura y escritura sobre '{base}' "
                         f"aplicados, incluidas las tablas futuras.")
    finally:
        await eng.dispose()
    return notas
