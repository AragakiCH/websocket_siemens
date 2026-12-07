# Pasar todo a PostgreSQL (u otra base)

El histórico del PLC es lo que llena la base. SQL Server Express no deja
pasar de 50 GB por base de datos (10 GB en las versiones anteriores a 2025);
**PostgreSQL no tiene ese tope**: el límite es el disco del equipo, y es
gratis.

Desde **Configuración → Sistema → Pasar todo a otra base de datos** se copia
la base **entera** —cuentas, alarmas, recetas, histórico y cualquier otra
tabla que haya— y, cuando se quiera, el programa pasa a trabajar en la nueva.

* **No hay que crear tablas.** Basta con que la base nueva exista, aunque
  esté vacía: las tablas las crea la copia.
* **No se borra nada** en ningún paso. La base anterior se queda como está.
* **Se puede parar y seguir**, y repetir: nunca duplica.

(El fichero y la ruta de la API conservan el nombre de la primera versión,
que solo pasaba el histórico.)

## Lo que hace falta

1. **PostgreSQL instalado** en el equipo de planta (o en otro de la red).
   Durante la instalación pide una contraseña para el usuario `postgres`:
   apúntala, es la de administrador. El puerto por defecto es `5432`.
2. **Una base de datos vacía** en ese PostgreSQL. Se crea en pgAdmin
   (clic derecho en *Databases → Create → Database*) o la crea PSI Core al
   dar de alta la conexión (paso 1).
3. **Sitio en disco.** Con la tabla actual, 55 variables guardadas cada
   segundo son unos 335 GB por año en PostgreSQL (193 bytes por fila,
   medido). Cada 5 s, 67 GB por año.

## Paso 1 · Dar de alta la base nueva

**Configuración → Bases de datos → Añadir** («Nueva conexión»): motor
PostgreSQL, `localhost` · `5432`, el nombre de la base y un usuario.

* Si la base **ya existe** (creada en pgAdmin), la conexión se guarda y ya
  está. No hace falta pulsar nada más: ni «crear tablas» ni nada.
* Si **no existe**, el programa ofrece crearla con la cuenta de
  administrador (`postgres`), que solo se usa para eso y no se guarda.

Si el motor PostgreSQL da un error de driver, falta su paquete en el
entorno de Python: `pip install asyncpg==0.30.0` y reiniciar el programa.

## Paso 2 · Copiar

**Configuración → Sistema → Pasar todo a otra base de datos**

* **De**: la base que se usa hoy (la de SQL Server).
* **A**: la nueva.
* **Al terminar**: déjalo en **«Solo copiar»** la primera vez.
* **Empezar a copiar.**

La copia corre en el servidor, con el programa funcionando: se puede cerrar
la pantalla y seguir trabajando. Enseña cada tabla, las filas copiadas, la
velocidad y lo que queda.

| | |
|---|---|
| **Qué copia** | Todas las tablas de la base de origen: las del programa (`usuarios`, `alarmas_def`, `alarmas`, `recetas`, `receta_elementos`, `receta_registros`, `receta_valores`, `plc_prg`), las de los grupos del historizador y cualquier otra que haya |
| **Las tablas** | Las que falten en la base nueva se crean solas, con el mismo esquema que crea el asistente |
| **Los `id`** | Cada fila entra **con su mismo `id`**. Por eso las pantallas (que guardan el `id` de su receta), los eventos de alarma y todo lo demás siguen apuntando a la misma fila |
| **El orden** | Primero lo pequeño (cuentas, alarmas, recetas: segundos) y el histórico al final, salvo que alguna receta o alarma apunte a una lectura concreta del histórico; entonces el histórico va antes |
| **Cuánto tarda** | En la prueba (SQLite → PostgreSQL, 7,8 millones de filas) fue a unas 40.000 filas por segundo: 3 min. A ese ritmo, 169 millones son algo más de una hora. Con SQL Server de origen no está medido |
| **Si se para** | Con «Parar», por un corte de luz o al reiniciar el programa: se vuelve a pulsar y **sigue donde se quedó** |
| **El origen** | No se toca. Solo se lee |

### Las tablas que no son del programa

Si en la base de origen hay tablas de otra cosa, también se copian: se crea
en la nueva una tabla con las mismas columnas (con tipos equivalentes; los
propios de un motor no existen en otro) y su clave primaria, y se copian las
filas. No se copian índices secundarios, claves foráneas, vistas ni
procedimientos. Si una tabla no se deja copiar, se salta, se dice cuál y por
qué, y se sigue con las demás.

### Si el usuario de la base nueva no puede crear tablas

La copia se para al principio y lo dice. En el mismo panel aparece dónde
escribir la **cuenta de administrador de la base nueva** (`postgres`); se
vuelve a pulsar y sigue. Esa cuenta se usa durante la copia para crear las
tablas y dar permiso sobre ellas al usuario de la conexión, y no se guarda.

## Paso 3 · Comprobar y pasar a usar la base nueva

Al terminar, el panel dice «Todo está copiado en la base nueva. El programa
sigue usando la de antes». Es el momento de mirar en pgAdmin que las tablas
están y tienen sus filas.

Después, **«Pasar a usar la base nueva»** (o elegir «Copiar y pasar a usar
la base nueva para todo» en *Al terminar*). Eso:

1. lleva lo que haya entrado en la base anterior desde la copia;
2. hace que la conexión de siempre (por ejemplo `local`) apunte a la base
   nueva. Como las pantallas, las consultas y los grupos del historizador
   usan la conexión por su nombre, **no hay que tocar nada en ellos**;
3. guarda la conexión anterior aparte, como `local_anterior`.

Desde ese momento se entra con las mismas cuentas y contraseñas, las recetas
y las alarmas son las mismas, los gráficos leen de la base nueva y el
historizador guarda en ella.

La tercera opción de *Al terminar*, **«guardar en la nueva solo el
histórico»**, deja cuentas, alarmas y recetas en la base de ahora y mueve
solo los grupos del historizador.

## Lo que se niega a hacer

* **Copiar sobre una base que ya tiene datos propios** (otras cuentas, otras
  recetas con los mismos `id`): los mezclaría. Para juntar dos bases está
  **Migrar datos de la base** (el `.zip` de esa misma pantalla), que fusiona
  y renumera.
* **Copiar la base anterior encima de la que ya se usa**, después del
  cambio: pisaría lo nuevo con lo viejo.

## Preguntas

**¿Se puede volver atrás?** Antes del paso 3, no ha cambiado nada. Después,
la base anterior sigue entera en `local_anterior`; lo que se haya guardado
desde el cambio está solo en la nueva.

**¿Puedo lanzar la copia otra vez más adelante?** Sí, mientras no se haya
cambiado. Las tablas grandes solo copian lo que falte; las pequeñas se
repasan enteras (lo nuevo se añade y lo que cambió se actualiza).

**¿Y la base de SQL Server?** Se queda como respaldo. Vaciarla o borrarla
es una decisión aparte, que el programa no toma.

**¿Y el `.exe`?** Lleva el driver de PostgreSQL solo si `asyncpg` estaba
instalado al construirlo (`pip install -r requirements-desktop.txt`).

**¿Copias de seguridad de PostgreSQL?** Con sus herramientas: `pg_dump`
para una copia puntual. La copia de la carpeta de datos de PSI Core guarda
la configuración, no el contenido de las bases.

## Cómo funciona por dentro

Las tablas del programa pequeñas se leen por `id`, de 1.000 en 1.000, y
cada fila se inserta con su `id` o, si ya estaba, se actualiza. Antes se
comprueba que lo que ya haya en el destino sea lo mismo que en el origen.

Las de histórico se leen por `id`, de 5.000 en 5.000 (por la clave
primaria: no recorre la tabla), y se sigue desde el último `id` que haya en
el destino. No se guarda «por dónde iba» en ningún fichero. Si el destino
ya tenía otras lecturas (el historizador llevaba tiempo guardando allí),
los `id` no se pueden conservar: entran con uno nuevo y el punto por donde
seguir se busca por bisección, comprobando si cada lectura —mismo tag,
mismo instante— está ya.

Cada fecha se convierte al formato del motor de destino, y `ts_local` se
recalcula de `ts`. En PostgreSQL, al acabar cada tabla se pone su contador
de `id` detrás del último copiado, para que la siguiente fila nueva no
choque.

El cambio no toca pantallas ni grupos: cambia lo que hay detrás del `db_id`
(`DbManager.cambiar_base`).

| Fichero | Qué hace |
|---|---|
| `app/db/traspaso_historico.py` | La copia |
| `app/core/db_manager.py` | `cambiar_base()`, `asegurar_esquema()` |
| `app/api/migracion_routes.py` | `POST` / `GET /db/traspaso-historico`, `POST …/parar` |
| `app/db/historian.py` | `Historizador.mover_grupos()`, `olvidar_columnas()` |
| `frontend/src/components/sistema/PanelTraspasoHistorico.tsx` | La pantalla |

```
POST /db/traspaso-historico
{ "origen": "local", "destino": "postgres", "cambiar": false,
  "mover_grupos": false, "admin_usuario": "", "admin_password": "" }
```

Responde enseguida; el avance se pide con `GET /db/traspaso-historico`
(`estado`: `en_curso`, `terminado`, `cancelado`, `error`; con `error`,
`codigo` puede ser `sin_permiso_tablas` o `destino_con_datos`). Lanzarlo
requiere ser Supervisor. La cuenta de administrador no se guarda ni queda en
la auditoría.

## Probarlo

```
python tools/probar_traspaso.py
```

Con bases temporales comprueba que un destino sin tablas acaba con todas,
que llegan todas las filas con sus mismos `id` y valores (también las
tablas ajenas), que el origen no se toca, que parar y seguir no pierde ni
duplica, que repetirlo no copia nada, y que tras el cambio el programa
trabaja en la base nueva con las mismas cuentas, recetas y grupos.

Probado aparte de SQLite a PostgreSQL 16 con 7,8 millones de lecturas, 264
reglas de alarma y 14 recetas con 381 elementos. **Con SQL Server como
origen no se ha podido probar** en el entorno de desarrollo.
