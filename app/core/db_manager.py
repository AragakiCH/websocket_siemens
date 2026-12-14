# -*- coding: utf-8 -*-
"""
db_manager.py
=============
Gestor de conexiones a bases de datos, hermano de `PlcManager`.

Responsabilidades:
  * Mantener un pool abierto por cada conexión dada de alta (no se abre y
    cierra una conexión por consulta: eso mataría el rendimiento del HMI).
  * Alta y baja en caliente desde la API, con persistencia en disco.
  * Reconectar automáticamente si la BD se cayó y vuelve.
  * Ejecutar las consultas GUARDADAS por su id, con parámetros bindeados.

Diferencia clave con los PLCs: un PLC empuja datos (subscription), una BD hay
que preguntarle. Por eso aquí no hay WebSocket ni broadcast: el widget pide
y recibe. El refresco periódico lo decide el frontend llamando cada N segundos.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Dict, List, Optional

from app.db.db_driver import DbDriver, ResultadoConsulta
from app.db.diagnostico import diagnosticar
from app.db.provision import afinar_diagnostico
from app.db.sql_driver import MOTORES, SqlDriver, validar_sql_lectura
from app.db.store import ConexionGuardada, ConsultaGuardada, DbStore

logger = logging.getLogger("db_manager")


def _linea_de_diagnostico(diag: dict) -> str:
    """
    El diagnóstico de un fallo de conexión, en UNA línea.

    Es lo que se enseña donde no cabe la ficha entera (el formulario de un
    historizador en Flujos, la lista de conexiones). Cuando el fallo no se
    pudo clasificar, la ficha dice «el detalle técnico de abajo es el mensaje
    del driver»… y en esos sitios no hay ningún «abajo»: se quedaba una
    frase que remitía a un detalle que nadie veía. Aquí el detalle va DENTRO
    de la línea.
    """
    titulo = str(diag.get("titulo") or "No se pudo conectar")
    if diag.get("codigo") == "desconocido":
        detalle = " ".join(str(diag.get("detalle") or "").split())
        return f"{titulo}: {detalle[:400]}" if detalle else f"{titulo}."
    return f"{titulo}. {diag.get('sugerencia') or ''}".strip()


class DbManager:
    """Administra N conexiones a bases de datos en simultáneo."""

    def __init__(self, store: Optional[DbStore] = None) -> None:
        self._store = store or DbStore()
        # db_id -> driver con su pool abierto
        self._drivers: Dict[str, DbDriver] = {}
        # db_id -> último error de conexión (para mostrarlo en la vista)
        self._errores: Dict[str, str] = {}
        # db_id -> última revisión CONTRA EL SERVIDOR (no contra el pool).
        #
        # Hay una diferencia que se nota mucho en la vista: `self._drivers`
        # dice si TENEMOS un pool abierto, no si la base sigue estando ahí.
        # Si alguien borra la base en SQL Server, el pool puede seguir
        # marcado como vivo un buen rato y la pantalla enseña "conectada"
        # sobre una base que ya no existe. Esto guarda la última respuesta
        # real del servidor, con su código de diagnóstico.
        self._estados: Dict[str, dict] = {}
        # db_id -> cuándo falló el último intento de poner al día el esquema
        # con la cuenta de Windows. Ver `elevar_esquema`.
        self._elevacion_fallida: Dict[str, float] = {}
        self._lock = asyncio.Lock()

    @property
    def store(self) -> DbStore:
        return self._store

    # ================================================================== #
    # Arranque / parada
    # ================================================================== #
    async def start(self) -> None:
        """
        Abre los pools de las conexiones marcadas como `autoconectar`.

        Una BD caída NO impide arrancar: se registra el error y el widget
        podrá reintentar. El servicio nunca se bloquea por una BD.
        """
        for conexion in self._store.conexiones.values():
            if not conexion.autoconectar:
                continue
            try:
                await self._abrir(conexion)
            except Exception as exc:  # noqa: BLE001
                self._errores[conexion.db_id] = str(exc)
                logger.warning("No se pudo conectar a '%s': %s",
                               conexion.db_id, exc)
        logger.info("DbManager iniciado: %d/%d conexión(es) activa(s).",
                    len(self._drivers), len(self._store.conexiones))

    async def stop(self) -> None:
        """Cierra todos los pools limpiamente."""
        await asyncio.gather(
            *(d.disconnect() for d in self._drivers.values()),
            return_exceptions=True,
        )
        self._drivers.clear()
        logger.info("DbManager detenido.")

    # ================================================================== #
    # Conexiones
    # ================================================================== #
    async def _abrir(self, conexion: ConexionGuardada) -> DbDriver:
        """Crea el driver y abre su pool. Reemplaza el anterior si existía."""
        anterior = self._drivers.pop(conexion.db_id, None)
        if anterior is not None:
            try:
                await anterior.disconnect()
            except Exception:  # noqa: BLE001
                pass

        driver = SqlDriver(
            motor=conexion.motor,
            host=conexion.host,
            puerto=conexion.puerto,
            base_datos=conexion.base_datos,
            usuario=conexion.usuario,
            password=self._store.password_de(conexion.db_id),
            opciones=conexion.opciones,
        )
        await driver.connect()
        self._drivers[conexion.db_id] = driver
        self._errores.pop(conexion.db_id, None)
        return driver

    async def alta_conexion(
        self,
        db_id: str,
        motor: str,
        host: str = "",
        puerto: Optional[int] = None,
        base_datos: str = "",
        usuario: str = "",
        password: str = "",
        nombre: str = "",
        opciones: Optional[Dict[str, str]] = None,
        autoconectar: bool = True,
    ) -> dict:
        """
        Da de alta (o actualiza) una conexión y abre su pool.

        A diferencia de los PLCs, aquí la conexión se verifica ANTES de
        guardar: no tiene sentido persistir credenciales que no funcionan.

        Este servicio NO crea tablas: se conecta a una base de datos cuyo
        esquema ya existe. Las tablas se crean con `sql/esquema_hmi_*.sql`,
        ejecutado por un DBA. Es deliberado: una aplicación que puede alterar
        la estructura de la base de datos de producción es una aplicación que
        puede romperla.
        """
        db_id = (db_id or "").strip()
        if not db_id:
            return {"ok": False, "mensaje": "Indica un identificador (db_id)."}
        if motor not in MOTORES:
            return {"ok": False,
                    "mensaje": f"Motor '{motor}' no soportado. "
                               f"Opciones: {', '.join(sorted(MOTORES))}."}

        conexion = ConexionGuardada(
            db_id=db_id, motor=motor, nombre=nombre or db_id,
            host=host, puerto=puerto, base_datos=base_datos,
            usuario=usuario, opciones=opciones or {},
            autoconectar=autoconectar,
        )

        # Verificar antes de persistir: driver temporal con la contraseña en claro.
        prueba = SqlDriver(
            motor=motor, host=host, puerto=puerto, base_datos=base_datos,
            usuario=usuario, password=password, opciones=opciones or {},
        )
        try:
            await prueba.connect()
            latencia = await prueba.test()
        except Exception as exc:  # noqa: BLE001
            # El error crudo del driver no dice qué hacer: `IM002`, `10061` y
            # `18456` son tres problemas completamente distintos y ninguno se
            # explica. Se traduce a algo accionable, SIN perder el original
            # (va en `diagnostico.detalle`).
            diag = diagnosticar(
                exc, motor=motor, host=host, puerto=puerto,
                base_datos=base_datos, opciones=opciones or {},
            )
            # SQL Server manda 18456 y 4060 juntos y no se distinguen leyendo.
            # Una sonda contra `master` con las mismas credenciales lo resuelve.
            diag = await afinar_diagnostico(
                diag, motor=motor, host=host, puerto=puerto,
                base_datos=base_datos, usuario=usuario, password=password,
                opciones=opciones or {},
            )
            return {
                "ok": False, "db_id": db_id,
                "mensaje": _linea_de_diagnostico(diag),
                "diagnostico": diag,
            }
        finally:
            await prueba.disconnect()

        async with self._lock:
            self._store.guardar_conexion(conexion, password)
            await self._abrir(conexion)
            # Acabamos de verificarla arriba con `prueba.test()`: la revisión
            # anterior (que podía decir "esa base no existe") ya no vale.
            self._estados[db_id] = {
                "db_id": db_id, "ok": True, "estado": "ok",
                "titulo": "Responde correctamente.", "sugerencia": "",
                "mensaje": "Conexión verificada al guardarla.",
            }

        logger.info("Conexión '%s' dada de alta (%s).", db_id, motor)
        respuesta = {"ok": True, "db_id": db_id, "motor": motor,
                     "latencia_ms": round(latencia, 1),
                     "mensaje": f"Conexión '{db_id}' verificada y guardada."}

        # Creación opcional del esquema estándar, ya con la conexión guardada.
        # Un fallo aquí NO invalida el alta: la conexión sigue siendo válida y
        # el esquema se puede crear luego con POST /db/{db_id}/esquema.
        return respuesta

    # ================================================================== #
    # Esquema estándar del HMI
    # ================================================================== #
    async def asegurar_esquema(self, db_id: str, prefijo: str = "") -> dict:
        """
        Crea las tablas del HMI que falten en `db_id` y pone al día sus
        columnas. Idempotente: sobre una base completa no hace nada. Es el
        mismo trabajo que `POST /db/{db_id}/esquema`, para poder hacerlo
        desde dentro (importar un proyecto, el arranque del snap) sin pasar
        por HTTP.

        Devuelve `{"tablas": [...], "fallos": [...], "pendiente": [...],
        "elevado": bool}`. `pendiente` son las columnas que SIGUEN faltando
        al terminar (ver `columnas_pendientes`): lo normal es que el usuario
        del HMI no tenga permiso de estructura, y entonces lo que él no pudo
        se intenta con la cuenta de Windows del servidor (`elevar_esquema`).
        Lo que quede ahí hay que añadirlo con una cuenta de administrador,
        y la vista lo ofrece.
        """
        from app.db.migraciones import asegurar_columnas_hmi

        driver = await self._driver_de(db_id)
        creadas: list = []
        fallos: list = []
        for nombre, sentencia in driver.ddl_esquema_hmi(prefijo or ""):
            try:
                await driver._ejecutar_interno(sentencia)
                creadas.append(nombre)
            except Exception as exc:  # noqa: BLE001
                texto = str(exc).lower()
                if "duplicate key name" in texto or "already exists" in texto:
                    creadas.append(nombre)
                    continue
                fallos.append(f"{nombre}: {exc}")
        try:
            await asegurar_columnas_hmi(driver, prefijo or "")
        except Exception as exc:  # noqa: BLE001
            fallos.append(f"columnas: {exc}")

        pendiente = await self.esquema_pendiente(db_id, prefijo)
        elevado = False
        if pendiente or fallos:
            r = await self.elevar_esquema(db_id, prefijo)
            if r.get("ok") or r.get("añadidas"):
                elevado = True
                pendiente = await self.esquema_pendiente(db_id, prefijo)
                if r.get("ok"):
                    fallos = []
        if fallos:
            logger.warning("Esquema de '%s': %d sentencia(s) fallaron: %s",
                           db_id, len(fallos), fallos[0])
        if pendiente:
            logger.warning(
                "Esquema de '%s': faltan %d columna(s) que el usuario del "
                "HMI no puede añadir (%s). Hace falta una cuenta de "
                "administrador de la base.", db_id, len(pendiente),
                ", ".join(f"{x['tabla']}.{x['columna']}" for x in pendiente))
        return {"tablas": creadas, "fallos": fallos, "pendiente": pendiente,
                "elevado": elevado}

    async def esquema_pendiente(self, db_id: str, prefijo: str = "",
                                solo: Optional[List[str]] = None) -> List[dict]:
        """Columnas del HMI que le faltan a `db_id`. Solo mira; nunca lanza."""
        from app.db.migraciones import columnas_pendientes
        try:
            driver = await self._driver_de(db_id)
            return await columnas_pendientes(driver, prefijo or "", solo)
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudo revisar el esquema de '%s': %s",
                           db_id, exc)
            return []

    # Cada cuánto se vuelve a intentar con la cuenta de Windows una base en
    # la que ya falló. Un login rechazado tarda, y sin esto se repetiría en
    # cada alarma que alguien intentase eliminar.
    ESPERA_TRAS_FALLO_S = 600.0
    # Tope del intento entero: un servidor que no contesta no puede dejar
    # colgada una importación.
    TOPE_ELEVACION_S = 20.0

    def puede_windows(self, db_id: str) -> bool:
        """
        ¿Tiene sentido probar con la cuenta de Windows del proceso?

        Solo en SQL Server y solo si este proceso corre EN Windows: es la
        identidad del servicio la que entra (`Trusted_Connection`), y fuera
        de Windows no hay tal cosa.
        """
        conexion = self._store.conexiones.get(db_id)
        return bool(conexion and conexion.motor == "mssql" and os.name == "nt")

    def windows_no_pudo(self, db_id: str) -> bool:
        """
        ¿Se probó hace poco con la cuenta de Windows y no pudo? La vista lo
        usa para no volver a ofrecer como primera opción justo lo que acaba
        de fallar.
        """
        hace = time.monotonic() - self._elevacion_fallida.get(db_id, -1e9)
        return hace < self.ESPERA_TRAS_FALLO_S

    async def elevar_esquema(self, db_id: str, prefijo: str = "",
                             solo: Optional[List[str]] = None) -> dict:
        """
        Pone al día el esquema con la cuenta de WINDOWS del servidor, cuando
        el usuario del HMI no pudo. Sin contraseñas: no hay ninguna que
        pedir ni que guardar.

        Es el caso de una base creada con el asistente en un equipo de
        planta: SQL Server en la misma máquina, y el asistente entró con la
        autenticación de Windows para crearla. La cuenta que la creó puede
        ponerla al día; el usuario del HMI (`db_datareader` +
        `db_datawriter`), no, y así tiene que seguir. Solo AÑADE: tablas
        que falten y columnas que falten.

        Si no aplica (otro motor, otro sistema) o no se puede (esa cuenta
        de Windows no es administradora de la base), devuelve
        `{"ok": False}` y quien llama sigue por el camino de siempre: decir
        qué falta y ofrecer añadirlo con una cuenta de administrador.
        """
        if not self.puede_windows(db_id):
            return {"ok": False, "motivo": "no_aplica"}
        hace = time.monotonic() - self._elevacion_fallida.get(db_id, -1e9)
        if hace < self.ESPERA_TRAS_FALLO_S:
            return {"ok": False, "motivo": "fallo_reciente"}
        try:
            r = await asyncio.wait_for(
                self.actualizar_esquema_admin(db_id, prefijo,
                                              admin_windows=True, solo=solo),
                timeout=self.TOPE_ELEVACION_S)
        except Exception as exc:  # noqa: BLE001
            r = {"ok": False, "mensaje": str(exc) or type(exc).__name__}
        if not r.get("ok") and not r.get("añadidas"):
            self._elevacion_fallida[db_id] = time.monotonic()
            logger.info("Esquema de '%s': la cuenta de Windows del servidor "
                        "no pudo ponerlo al día (%s).", db_id,
                        r.get("mensaje", "sin detalle"))
        return r

    async def actualizar_esquema_admin(
        self, db_id: str, prefijo: str = "", *,
        admin_usuario: str = "", admin_password: str = "",
        admin_windows: bool = False, solo: Optional[List[str]] = None,
    ) -> dict:
        """
        Pone al día el esquema de `db_id` entrando con una cuenta de
        ADMINISTRADOR de la base, que se usa aquí y no se guarda (ver
        `app/db/provision.py`). El servidor y la base son los de la
        conexión guardada; de quien llama solo viene con qué cuenta entrar.
        """
        from app.db.provision import actualizar_esquema

        conexion = self._store.conexiones.get(db_id)
        if conexion is None:
            raise KeyError(f"No existe la conexión '{db_id}'.")
        r = await actualizar_esquema(
            motor=conexion.motor, base_datos=conexion.base_datos,
            host=conexion.host, puerto=conexion.puerto,
            admin_usuario=admin_usuario, admin_password=admin_password,
            admin_windows=admin_windows, opciones=dict(conexion.opciones or {}),
            prefijo=prefijo or "", solo=solo,
        )
        if r.get("ok"):
            self._elevacion_fallida.pop(db_id, None)
            aviso = await self._permisos_tras_admin(
                conexion, prefijo or "", admin_usuario, admin_password)
            if aviso:
                r.setdefault("avisos", []).append(aviso)
        return r

    async def _permisos_tras_admin(self, conexion, prefijo: str,
                                   admin_usuario: str, admin_password: str) -> str:
        """
        PostgreSQL: que el usuario de la conexión pueda USAR las tablas que
        acaba de crear el administrador.

        En PostgreSQL una tabla es de quien la crea, y nadie más puede ni
        leerla hasta que se le da permiso. Así que crear las tablas del HMI
        con la cuenta `postgres` arreglaba «no existen» y dejaba «permission
        denied for table usuarios»: el HMI entra con OTRO usuario. Aquí se le
        da lo justo sobre las tablas del HMI y sus contadores de id: leer,
        escribir y numerar. No estructura. (En SQL Server y MySQL el permiso
        se da sobre la base entera al crearla, y no hace falta.)

        Devuelve un aviso si no se pudo, o `""`.
        """
        if conexion.motor != "postgresql" or not admin_usuario:
            return ""
        usuario = (conexion.usuario or "").strip()
        if not usuario or usuario == admin_usuario.strip():
            return ""
        from app.db.sql_driver import SqlDriver, _nombre_seguro

        admin = SqlDriver(
            motor=conexion.motor, host=conexion.host, puerto=conexion.puerto,
            base_datos=conexion.base_datos, usuario=admin_usuario.strip(),
            password=admin_password, opciones=dict(conexion.opciones or {}))
        rol = usuario.replace('"', '""')
        try:
            await admin.connect()
            await admin._ejecutar_interno(f'GRANT USAGE ON SCHEMA public TO "{rol}"')
            for tabla in admin.tablas_esquema_hmi(prefijo):
                nombre = _nombre_seguro(tabla)
                try:
                    await admin._ejecutar_interno(
                        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {nombre} "
                        f'TO "{rol}"')
                    r = await admin.leer_crudo(
                        f"SELECT pg_get_serial_sequence('{nombre}', 'id')")
                    secuencia = r[0][0] if r and r[0][0] else None
                    if secuencia:
                        await admin._ejecutar_interno(
                            f"GRANT USAGE, SELECT, UPDATE ON SEQUENCE {secuencia} "
                            f'TO "{rol}"')
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Permisos sobre %s para '%s': %s",
                                   tabla, usuario, exc)
            logger.info("Permisos sobre las tablas del HMI dados a '%s' en '%s'.",
                        usuario, conexion.db_id)
            return ""
        except Exception as exc:  # noqa: BLE001
            logger.warning("No se pudieron dar permisos a '%s': %s", usuario, exc)
            return (f"Las tablas están creadas, pero no se pudo dar permiso "
                    f"sobre ellas al usuario '{usuario}': "
                    f"{str(exc).split('[SQL')[0].strip()[:200]}")
        finally:
            try:
                await admin.disconnect()
            except Exception:  # noqa: BLE001
                pass

    async def cambiar_base(self, actual_id: str, nueva_id: str) -> dict:
        """
        El programa deja de usar la base de `actual_id` y pasa a usar la de
        `nueva_id`, SIN que cambie el identificador que usa todo lo demás.

        Las pantallas, las consultas guardadas, los grupos del historizador
        y «la base por defecto» apuntan a una conexión por su `db_id`. Así
        que no se les cambia nada a ellos: se cambia lo que hay DETRÁS del
        id. La conexión `actual_id` pasa a tener el servidor, la base y el
        usuario de `nueva_id`; y lo que tenía antes se guarda aparte, como
        `<actual_id>_anterior`, por si hay que volver o consultar algo.

        Lo usa la copia de una base a otra (`app/db/traspaso_historico.py`)
        cuando ya está todo copiado con sus mismos `id`.

        Devuelve `{"activa_id", "anterior_id"}`.
        """
        from dataclasses import replace

        async with self._lock:
            s = self._store
            actual = s.conexiones.get(actual_id)
            nueva = s.conexiones.get(nueva_id)
            if actual is None or nueva is None:
                raise KeyError("No existe alguna de las dos conexiones.")
            anterior_id = f"{actual_id}_anterior"
            n = 2
            while anterior_id in s.conexiones:
                anterior_id = f"{actual_id}_anterior{n}"
                n += 1
            # La contraseña va cifrada con la clave del almacén, que es la
            # misma para todas: se copia tal cual, sin pasar por texto plano.
            entra = replace(nueva, db_id=actual_id, autoconectar=True)
            sale = replace(
                actual, db_id=anterior_id,
                nombre=f"{actual.nombre or actual_id} (anterior)")
            # Mismo ORDEN: la primera conexión es la de por defecto.
            orden = {}
            for db_id, c in s.conexiones.items():
                if db_id == actual_id:
                    orden[actual_id] = entra
                elif db_id != nueva_id:
                    orden[db_id] = c
            orden[anterior_id] = sale
            s.conexiones.clear()
            s.conexiones.update(orden)
            # Lo que colgaba del id de la conexión nueva la sigue.
            for consulta in s.consultas.values():
                if consulta.db_id == nueva_id:
                    consulta.db_id = actual_id
            for grupo in s.historicos.values():
                if grupo.get("db_id") == nueva_id:
                    grupo["db_id"] = actual_id
            s.guardar()
            for db_id in (actual_id, nueva_id):
                driver = self._drivers.pop(db_id, None)
                if driver is not None:
                    try:
                        await driver.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
                self._estados.pop(db_id, None)
                self._errores.pop(db_id, None)
                self._elevacion_fallida.pop(db_id, None)
        logger.info("La conexión '%s' usa ahora la base de '%s'; la anterior "
                    "queda guardada como '%s'.", actual_id, nueva_id, anterior_id)
        return {"activa_id": actual_id, "anterior_id": anterior_id}

    async def baja_conexion(self, db_id: str) -> dict:
        """Cierra el pool y borra la conexión y sus consultas."""
        async with self._lock:
            driver = self._drivers.pop(db_id, None)
            if driver is not None:
                try:
                    await driver.disconnect()
                except Exception:  # noqa: BLE001
                    pass
            self._estados.pop(db_id, None)
            self._errores.pop(db_id, None)
            n_consultas = len(self._store.consultas_de(db_id))
            if not self._store.borrar_conexion(db_id):
                return {"ok": False, "mensaje": f"No existe la conexión '{db_id}'."}

        return {"ok": True, "db_id": db_id,
                "consultas_borradas": n_consultas,
                "mensaje": f"Conexión '{db_id}' eliminada "
                           f"({n_consultas} consulta(s) asociada(s))."}

    async def probar_conexion(self, db_id: str) -> dict:
        """Comprueba que la BD responde; si el pool se cayó, lo reabre."""
        conexion = self._store.conexiones.get(db_id)
        if conexion is None:
            return {"ok": False, "mensaje": f"No existe la conexión '{db_id}'."}
        try:
            driver = await self._driver_de(db_id)
            latencia = await driver.test()
            return {"ok": True, "db_id": db_id,
                    "latencia_ms": round(latencia, 1), "mensaje": "Conexión OK."}
        except Exception as exc:  # noqa: BLE001
            # Mismo tratamiento que en el alta: el botón "Probar" es justo
            # donde alguien está intentando entender por qué no funciona, así
            # que es donde más falta hace un mensaje que diga qué mirar.
            diag = diagnosticar(
                exc, motor=conexion.motor, host=conexion.host,
                puerto=conexion.puerto, base_datos=conexion.base_datos,
                opciones=conexion.opciones or {},
            )
            diag = await afinar_diagnostico(
                diag, motor=conexion.motor, host=conexion.host,
                puerto=conexion.puerto, base_datos=conexion.base_datos,
                usuario=conexion.usuario,
                password=self._store.password_de(db_id),
                opciones=conexion.opciones or {},
            )
            # El pool que acaba de fallar no sirve para nada y, mientras
            # siga en el diccionario, `listar_conexiones()` lo cuenta como
            # conectado. Se cierra aquí: la próxima consulta lo reabrirá si
            # la base vuelve.
            muerto = self._drivers.pop(db_id, None)
            if muerto is not None:
                try:
                    await muerto.disconnect()
                except Exception:  # noqa: BLE001
                    pass
            self._errores[db_id] = _linea_de_diagnostico(diag)
            return {"ok": False, "db_id": db_id,
                    "mensaje": _linea_de_diagnostico(diag),
                    "diagnostico": diag}

    # ================================================================== #
    # Estado real: preguntarle al servidor, no al pool
    # ================================================================== #
    async def revisar_conexion(self, db_id: str,
                               espera: float = 8.0) -> Dict[str, Any]:
        """
        Comprueba CONTRA EL SERVIDOR en qué estado está esta conexión y
        cachea el resultado.

        Devuelve siempre la misma forma, con `estado` tomado de los códigos
        de `app/db/diagnostico.py`, que son estables y sirven para que la
        vista decida qué ofrecer:

            ok             -> responde; se puede entrar.
            base_no_existe -> el servidor está, la base ya no. (Alguien la
                              borró, o nunca se creó.) Esto es lo que
                              distingue "la borré en SSMS" de "el servidor
                              está apagado", que antes se veían igual.
            sin_servidor / host_desconocido / timeout -> no se llega.
            credenciales / sin_permisos -> se llega, pero no se entra.

        El `espera` está para que una conexión a un servidor remoto apagado
        no deje la pantalla del login colgada: un timeout es una respuesta
        tan válida como cualquier otra.
        """
        if db_id not in self._store.conexiones:
            estado = {"db_id": db_id, "ok": False, "estado": "no_registrada",
                      "titulo": f"No existe la conexión '{db_id}'.",
                      "sugerencia": "Dala de alta antes de usarla.",
                      "mensaje": f"No existe la conexión '{db_id}'."}
            self._estados.pop(db_id, None)
            return estado

        try:
            r = await asyncio.wait_for(self.probar_conexion(db_id), espera)
        except asyncio.TimeoutError:
            estado = {
                "db_id": db_id, "ok": False, "estado": "timeout",
                "titulo": "El servidor no contestó a tiempo.",
                "sugerencia": "Comprueba que está encendido y que el puerto "
                              "está abierto en el cortafuegos.",
                "mensaje": "El servidor no contestó a tiempo.",
            }
            self._errores[db_id] = estado["mensaje"]
            self._estados[db_id] = estado
            return estado
        except Exception as exc:  # noqa: BLE001
            estado = {"db_id": db_id, "ok": False, "estado": "desconocido",
                      "titulo": str(exc), "sugerencia": "",
                      "mensaje": str(exc)}
            self._estados[db_id] = estado
            return estado

        if r.get("ok"):
            estado = {"db_id": db_id, "ok": True, "estado": "ok",
                      "titulo": "Responde correctamente.", "sugerencia": "",
                      "mensaje": r.get("mensaje", "Conexión OK."),
                      "latencia_ms": r.get("latencia_ms")}
        else:
            diag = r.get("diagnostico") or {}
            estado = {
                "db_id": db_id, "ok": False,
                "estado": diag.get("codigo") or "desconocido",
                "titulo": diag.get("titulo") or r.get("mensaje", ""),
                "sugerencia": diag.get("sugerencia", ""),
                "mensaje": r.get("mensaje", ""),
                "diagnostico": diag or None,
            }
        self._estados[db_id] = estado
        return estado

    async def revisar_conexiones(self, espera: float = 8.0) -> List[dict]:
        """Revisa todas a la vez. En paralelo: una caída no frena a las demás."""
        ids = list(self._store.conexiones.keys())
        if not ids:
            return []
        resultados = await asyncio.gather(
            *(self.revisar_conexion(i, espera) for i in ids),
            return_exceptions=True,
        )
        salida = []
        for db_id, r in zip(ids, resultados):
            if isinstance(r, BaseException):
                r = {"db_id": db_id, "ok": False, "estado": "desconocido",
                     "titulo": str(r), "sugerencia": "", "mensaje": str(r)}
                self._estados[db_id] = r
            salida.append(r)
        return salida

    def estado_cacheado(self, db_id: str) -> Dict[str, Any]:
        """Última revisión conocida, sin tocar la red. `{}` si no hay ninguna."""
        return dict(self._estados.get(db_id) or {})

    async def _driver_de(self, db_id: str) -> DbDriver:
        """
        Devuelve el driver de `db_id`, reabriendo el pool si hace falta.

        Esto es lo que da tolerancia a fallos: si la BD estaba caída al
        arrancar y luego vuelve, la primera consulta la reconecta sola.
        """
        driver = self._drivers.get(db_id)
        if driver is not None and driver.is_connected():
            return driver

        conexion = self._store.conexiones.get(db_id)
        if conexion is None:
            raise KeyError(f"No existe la conexión '{db_id}'.")
        return await self._abrir(conexion)

    def listar_conexiones(self) -> List[dict]:
        """Conexiones guardadas con su estado (sin contraseñas)."""
        salida = []
        for c in self._store.conexiones.values():
            driver = self._drivers.get(c.db_id)
            d = c.publico()
            d["etiqueta_motor"] = MOTORES.get(c.motor, {}).get("etiqueta", c.motor)
            d["conectado"] = bool(driver and driver.is_connected())
            d["num_consultas"] = len(self._store.consultas_de(c.db_id))
            if c.db_id in self._errores:
                d["ultimo_error"] = self._errores[c.db_id]
            # Lo que dijo el SERVIDOR la última vez que se le preguntó. Manda
            # sobre el pool: si la base ya no existe, da igual que nos quedara
            # un pool abierto — la vista no debe decir "conectada".
            est = self._estados.get(c.db_id)
            if est:
                d["estado"] = est.get("estado", "")
                d["estado_titulo"] = est.get("titulo", "")
                d["estado_sugerencia"] = est.get("sugerencia", "")
                if not est.get("ok"):
                    d["conectado"] = False
            salida.append(d)
        return salida

    # ================================================================== #
    # Consultas guardadas
    # ================================================================== #
    def alta_consulta(
        self,
        query_id: str,
        db_id: str,
        sql: str,
        nombre: str = "",
        parametros: Optional[Dict[str, Dict[str, Any]]] = None,
        limite: int = 1000,
        descripcion: str = "",
    ) -> dict:
        """
        Registra una consulta. Se valida el SQL AQUÍ, no al ejecutar: así el
        error sale en el diseñador y no en la pantalla de un operario.
        """
        query_id = (query_id or "").strip()
        if not query_id:
            return {"ok": False, "mensaje": "Indica un identificador (query_id)."}
        if db_id not in self._store.conexiones:
            return {"ok": False,
                    "mensaje": f"No existe la conexión '{db_id}'. Créala primero."}
        try:
            validar_sql_lectura(sql)
        except ValueError as exc:
            return {"ok": False, "mensaje": str(exc)}

        consulta = ConsultaGuardada(
            query_id=query_id, db_id=db_id, nombre=nombre or query_id,
            sql=sql, parametros=parametros or {},
            limite=max(1, min(int(limite), 10000)), descripcion=descripcion,
        )
        self._store.guardar_consulta(consulta)
        logger.info("Consulta '%s' guardada sobre '%s'.", query_id, db_id)
        return {"ok": True, "query_id": query_id, "db_id": db_id,
                "mensaje": f"Consulta '{query_id}' guardada."}

    def baja_consulta(self, query_id: str) -> dict:
        if not self._store.borrar_consulta(query_id):
            return {"ok": False, "mensaje": f"No existe la consulta '{query_id}'."}
        return {"ok": True, "query_id": query_id,
                "mensaje": f"Consulta '{query_id}' eliminada."}

    def listar_consultas(self, db_id: Optional[str] = None) -> List[dict]:
        return [q.publico() for q in self._store.consultas_de(db_id)]

    # ================================================================== #
    # Ejecución
    # ================================================================== #
    async def ejecutar(
        self,
        query_id: str,
        parametros: Optional[Dict[str, Any]] = None,
    ) -> dict:
        """
        Ejecuta una consulta guardada. Es lo que llaman los widgets.

        Los parámetros recibidos del frontend se filtran contra los DECLARADOS
        en la consulta: si el widget manda uno que no existe, se ignora. Los
        que falten toman su valor por defecto.
        """
        consulta = self._store.consultas.get(query_id)
        if consulta is None:
            return {"ok": False, "mensaje": f"No existe la consulta '{query_id}'."}

        # Resolver parámetros: solo los declarados, con sus valores por defecto.
        recibidos = parametros or {}
        finales: Dict[str, Any] = {}
        faltantes: List[str] = []
        for nombre, cfg in consulta.parametros.items():
            if nombre in recibidos:
                finales[nombre] = recibidos[nombre]
            elif "defecto" in cfg:
                finales[nombre] = cfg["defecto"]
            else:
                faltantes.append(nombre)

        if faltantes:
            return {"ok": False, "query_id": query_id,
                    "mensaje": f"Faltan parámetros sin valor por defecto: "
                               f"{', '.join(faltantes)}."}

        try:
            driver = await self._driver_de(consulta.db_id)
            resultado: ResultadoConsulta = await driver.query(
                consulta.sql, finales, consulta.limite
            )
        except asyncio.TimeoutError:
            return {"ok": False, "query_id": query_id,
                    "mensaje": "La consulta tardó demasiado y se canceló."}
        except KeyError as exc:
            return {"ok": False, "query_id": query_id, "mensaje": str(exc)}
        except Exception as exc:  # noqa: BLE001
            self._errores[consulta.db_id] = str(exc)
            return {"ok": False, "query_id": query_id,
                    "mensaje": f"Error ejecutando la consulta: {exc}"}

        salida = {"ok": True, "query_id": query_id, "db_id": consulta.db_id,
                  "parametros": finales}
        salida.update(resultado.to_dict())
        return salida

    async def probar_sql(
        self,
        db_id: str,
        sql: str,
        parametros: Optional[Dict[str, Any]] = None,
        limite: int = 50,
    ) -> dict:
        """
        Ejecuta un SQL suelto SIN guardarlo. Es para el modo Diseñador:
        permite previsualizar el resultado antes de registrar la consulta.

        Pasa por la misma validación de solo-lectura, así que tampoco desde
        aquí se puede modificar la base de datos.
        """
        try:
            validar_sql_lectura(sql)
            driver = await self._driver_de(db_id)
            resultado = await driver.query(sql, parametros or {}, limite)
        except ValueError as exc:
            return {"ok": False, "mensaje": str(exc)}
        except KeyError as exc:
            return {"ok": False, "mensaje": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "mensaje": f"Error: {exc}"}

        salida = {"ok": True, "db_id": db_id}
        salida.update(resultado.to_dict())
        return salida

    # ================================================================== #
    # Introspección (ayuda al diseñador)
    # ================================================================== #
    async def tablas(self, db_id: str) -> dict:
        try:
            driver = await self._driver_de(db_id)
            return {"ok": True, "db_id": db_id, "tablas": await driver.listar_tablas()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "mensaje": f"Error: {exc}"}

    async def columnas(self, db_id: str, tabla: str) -> dict:
        try:
            driver = await self._driver_de(db_id)
            return {"ok": True, "db_id": db_id, "tabla": tabla,
                    "columnas": await driver.listar_columnas(tabla)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "mensaje": f"Error: {exc}"}

    def health(self) -> dict:
        """Estado agregado, para GET /health."""
        conexiones = self.listar_conexiones()
        return {
            "num_conexiones": len(conexiones),
            "conectadas": sum(1 for c in conexiones if c["conectado"]),
            "num_consultas": len(self._store.consultas),
            "conexiones": conexiones,
        }
