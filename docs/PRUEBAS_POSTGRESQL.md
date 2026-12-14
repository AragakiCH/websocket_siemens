# PostgreSQL: primer arranque y cómo probar contra él · dic 2026

## Lo que pasó

En un equipo nuevo se creó una base en pgAdmin, se dio de alta en Psi Core
(«conectada») y al crear la primera cuenta salió **HTTP 500**, sin más
(observaciones de planta, 11 dic 2026).

La base existía y respondía, pero estaba **vacía**: no tenía `usuarios` ni
ninguna otra tabla del HMI. La pantalla de acceso la daba por buena —«todavía
no existe ninguna cuenta»— y el alta hacía el `INSERT` igualmente.

## Cómo queda

* **Al crear la primera cuenta se crean las tablas del HMI** si no están
  (`AuthManager.asegurar_tablas`). Es el primer momento en que hacen falta, y
  deja la base lista para todo lo demás: recetas, alarmas, historizador.
* Si el usuario de la conexión **no puede crear tablas**, el alta no da un
  500: responde **409** diciendo que la base está vacía, que falta el permiso
  y las dos salidas (usar un usuario que pueda, o crearlas una vez con la
  cuenta de administrador en *Configuración → Bases de datos → «Crear o
  actualizar las tablas del HMI»*).
* Intentar **entrar** en una base sin tablas se rechaza con «todavía no hay
  ninguna cuenta», no con un 500.
* **Crear las tablas con la cuenta de administrador** en PostgreSQL ahora da
  además permiso sobre ellas al usuario de la conexión
  (`DbManager._permisos_tras_admin`). En PostgreSQL una tabla es de quien la
  crea: antes se arreglaba «no existen» y quedaba «permission denied for
  table usuarios».
* Una lectura que falla con **«cached statement plan is invalid»** se repite
  una vez (`SqlDriver._con_plan_fresco`). PostgreSQL guarda el plan de cada
  consulta por conexión; si después cambia la tabla (una columna añadida al
  actualizar el programa), la primera lectura que repetía un `SELECT *` daba
  ese error y la segunda ya no.

## Probar contra un PostgreSQL de verdad

Las baterías de `tools/probar_*.py` usan SQLite por defecto. Con la variable
`PSI_PRUEBAS_PG` las mismas baterías corren contra un PostgreSQL:

```powershell
# Windows (PowerShell), con el venv activo
$env:PSI_PRUEBAS_PG = "postgresql://postgres:TU_CLAVE@localhost:5432"
python tools/probar_primer_arranque.py
python tools/probar_alarmas.py
Remove-Item Env:PSI_PRUEBAS_PG      # para volver a SQLite
```

```bash
# Linux / macOS
PSI_PRUEBAS_PG=postgresql://postgres:TU_CLAVE@localhost:5432 python tools/probar_primer_arranque.py
```

La cuenta tiene que poder crear bases de datos (la de administrador). Cada
batería crea la suya (`psi_prueba_…`, con un nombre que no se repite) y la
borra al terminar; no toca ninguna otra base del servidor. Hace falta el
driver: `pip install asyncpg==0.30.0`.

| Batería | SQLite | PostgreSQL | Qué cubre |
|---|---|---|---|
| `probar_primer_arranque.py` | ✔ | ✔ | Base vacía → primera cuenta → tablas; usuario sin permiso (solo PG) |
| `probar_importar_proyecto.py` | ✔ | ✔ | Constantes de faceplate y conexiones de los flujos al importar |
| `probar_importar_recetas.py` | ✔ | ✔ | Recetas y esquema al importar un proyecto |
| `probar_alarmas.py` | ✔ | ✔ | Motor de alarmas, papelera |
| `probar_crud_usuarios.py` | ✔ | ✔ | Gestión de cuentas |
| `probar_multiusuario.py` | ✔ | ✔ | Varios usuarios a la vez |
| `probar_permisos.py` | ✔ | ✔ | Permisos del runtime |
| `probar_trazabilidad.py` | ✔ | ✔ | Auditoría |
| `probar_traspaso.py` | ✔ | — | Copia de una base a otra (siembra en SQLite) |
| `probar_tendencias.py` | ✔ | — | Tendencias (siembra en SQLite) |
| `probar_plc_grande.py` | ✔ | — | PLC con muchos tags (no usa base) |

Las tres últimas escriben sus datos de prueba directamente en un fichero
SQLite. La copia de una base a PostgreSQL y las tendencias con 104 millones
de filas en PostgreSQL se probaron aparte (ver
[`PASAR_HISTORICO_A_POSTGRESQL.md`](PASAR_HISTORICO_A_POSTGRESQL.md) y
[`TENDENCIAS_HISTORICO.md`](TENDENCIAS_HISTORICO.md)).

Cómo elige el motor cada batería: [`tools/_motor_pruebas.py`](../tools/_motor_pruebas.py).

## Ficheros

| Fichero | Qué cambia |
|---|---|
| `app/core/auth_manager.py` | `asegurar_tablas()`; el alta y el acceso sobre una base sin tablas |
| `app/core/db_manager.py` | Permisos tras crear las tablas como administrador; el aviso de conexión en una línea |
| `app/db/sql_driver.py` | Reintento de lecturas ante «cached statement plan is invalid» |
| `tools/_motor_pruebas.py` | SQLite o PostgreSQL para las baterías |
| `tools/probar_primer_arranque.py` | La batería de este caso |
