# Pasar el histórico a PostgreSQL (u otra base)

El histórico del PLC es lo que llena la base. SQL Server Express no deja
pasar de 50 GB por base de datos (10 GB en las versiones anteriores a 2025);
**PostgreSQL no tiene ese tope**: el límite es el disco del equipo, y es
gratis. Esta guía mueve **solo el histórico** a PostgreSQL y deja lo demás
—recetas, alarmas, cuentas— donde está, que ocupa poco.

No se borra nada en ningún paso.

## Lo que hace falta

1. **PostgreSQL instalado** en el equipo de planta (o en otro de la red).
   Se descarga de postgresql.org, «Windows installer». Durante la
   instalación pide una contraseña para el usuario `postgres`: apúntala, es
   la de administrador. El puerto por defecto es `5432`.
2. **Sitio en disco.** Con la tabla actual, 55 variables guardadas cada
   segundo son unos 335 GB por año en PostgreSQL (193 bytes por fila,
   medido). Cada 5 s, 67 GB por año.

## Paso 1 · Crear la base nueva

**Configuración → Bases de datos → Crear base de datos**

| Campo | Valor |
|---|---|
| Motor | PostgreSQL |
| Servidor | `localhost` (o la IP del equipo donde esté) · puerto `5432` |
| Administrador | `postgres` y su contraseña (solo se usa ahora; no se guarda) |
| Base de datos | un nombre, por ejemplo `psicore_historico` |

El asistente crea la base, sus tablas (entre ellas `plc_prg`, con su índice)
y un usuario propio del HMI, y la deja dada de alta como una conexión más.

## Paso 2 · Copiar el histórico

**Configuración → Sistema → Pasar el histórico a otra base**

* **De**: la base donde está hoy (la de SQL Server).
* **A**: la que se acaba de crear.
* Deja marcada **«Al terminar, que los grupos del historizador guarden en la
  base nueva»**. Es lo que hace efectivo el cambio.
* **Empezar a copiar.**

La copia corre en el servidor, con el programa funcionando: se puede cerrar
la pantalla y seguir trabajando. Enseña las filas copiadas, la velocidad y
lo que queda.

| | |
|---|---|
| **Cuánto tarda** | En la prueba (SQLite → PostgreSQL, 7,8 millones de filas) fue a unas 50.000 filas por segundo: 2 min y medio. A ese ritmo, 169 millones son cerca de una hora. Con SQL Server de origen no está medido |
| **Si se para** | Con «Parar», por un corte de luz o al reiniciar el programa: se vuelve a pulsar y **sigue donde se quedó**. No duplica nunca |
| **Lo que se guarda mientras copia** | También llega: al terminar da una última pasada antes y después de cambiar los grupos |
| **El origen** | No se toca. Sus filas siguen ahí |

### Qué copia

`plc_prg` y las tablas de los grupos del historizador que guardan en la base
de origen. Cada tabla tiene que existir ya en el destino (`plc_prg` la crea
el asistente del paso 1); la que no exista se salta y se dice.

## Paso 3 · Comprobar

* **Flujos → historizador**: los grupos tienen ahora la conexión nueva.
* Un gráfico de tendencia con **Filtrar histórico** en un rango antiguo
  tiene que verse igual que antes: lee ya de PostgreSQL.
* Para medir tiempos: `python tools/medir_tendencia.py --grupo <grupo>`.

Cuando esté comprobado, el histórico que quedó en SQL Server es una copia
que ya no crece. Se puede dejar como respaldo. Vaciarlo para recuperar sitio
es una decisión aparte, que el programa no toma solo.

## Preguntas

**¿Y las recetas, las alarmas y las cuentas?** Se quedan en SQL Server; no
hace falta moverlas. Si algún día se quiere todo en PostgreSQL, se llevan
con **Migrar datos de la base** (el `.zip` de esa misma pantalla), que sirve
entre motores distintos y renumera las claves.

**¿Se puede volver atrás?** Sí: lo copiado sigue en el origen. Basta volver
a poner la conexión antigua en los grupos (o lanzar el traspaso al revés,
que copiaría lo guardado desde entonces).

**¿Puedo lanzarlo otra vez más adelante?** Sí. Solo copia lo que falte.

**¿Copias de seguridad de PostgreSQL?** Con sus herramientas: `pg_dump`
para una copia puntual. La copia de la carpeta de datos de PSI Core guarda
la configuración, no el contenido de las bases.

## Cómo funciona por dentro

Lee el origen por `id`, de 5.000 en 5.000 filas (por la clave primaria: no
recorre la tabla), convierte cada fecha al formato del motor de destino y
las inserta, cada lote en su transacción.

No guarda «por dónde iba» en ningún fichero. Como copia en orden de `id`,
lo que ya está en el destino es siempre un tramo inicial del origen; al
empezar busca dónde acaba ese tramo por bisección (unas treinta consultas de
una fila, comprobando si esa lectura —mismo tag, mismo instante— está en el
destino) y sigue desde ahí.

| Fichero | Qué hace |
|---|---|
| `app/db/traspaso_historico.py` | La copia |
| `app/api/migracion_routes.py` | `POST` / `GET /db/traspaso-historico`, `POST …/parar` |
| `app/db/historian.py` | `Historizador.mover_grupos()` |
| `frontend/src/components/sistema/PanelTraspasoHistorico.tsx` | La pantalla |

```
POST /db/traspaso-historico
{ "origen": "local", "destino": "postgres", "mover_grupos": true }
```

Responde enseguida; el avance se pide con `GET /db/traspaso-historico`
(`estado`: `en_curso`, `terminado`, `cancelado`, `error`). Lanzarlo requiere
ser Supervisor.

## Probarlo

```
python tools/probar_traspaso.py
```

Con dos bases temporales comprueba que llegan todas las filas con sus
valores, que el origen no se toca, que parar y seguir no pierde ni duplica,
que repetirlo no copia nada, y que los grupos pasan a guardar en el destino.
