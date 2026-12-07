# Tendencias sobre el histórico

Cómo lee el gráfico de tendencia lo que guardó el historizador cuando la
tabla tiene **decenas o cientos de millones de filas**, qué enseña y qué no,
y cuánto ocupa todo eso en la base.

## Qué pasaba (pruebas en planta, dic 2026)

Con 169 millones de filas en `plc_prg` (55 variables cada 10 s, un año), el
gráfico se quedaba en «Consultando el histórico…» aunque se pidiera **un
minuto**. Con 1,5 millones, un rango de un año tardaba diez minutos.

El motivo no era la cantidad de datos del rango, sino cómo se pedían:

* por cada variable del gráfico se lanzaban dos consultas —«las filas del
  rango» y «la última fila anterior al rango»—, treinta para un gráfico de
  quince variables, todas a la vez;
* el límite (`1000`) **no iba en el SQL**: el programa pedía
  `SELECT … ORDER BY ts DESC` y se quedaba con las mil primeras filas que
  llegaban. El motor no sabía que solo se querían mil, así que planificaba
  para devolverlas todas: «la última fila de este tag antes de las 11:00»
  era, para él, «todas las filas de este tag antes de las 11:00,
  ordenadas» — millones;
* y aunque llegaran, mil filas guardando cada segundo son los últimos
  dieciséis minutos: se pedía un mes y se veía el final.

## Cómo se lee ahora

El gráfico hace **una sola petición** (`POST /historian/{grupo}/tendencia`)
y el servidor reparte los puntos por el rango **entero**. Ninguna consulta
recorre la tabla: todas llevan su límite dentro del SQL (`TOP` en SQL Server,
`LIMIT` en los demás) y van por el índice `(tag, ts)`.

De cada variable se mira cuántas filas hay en el rango —contando solo hasta
un tope, que es leer un trozo de índice— y según salga:

| Sale | Cuándo | Qué se dibuja |
|---|---|---|
| **completo** | Las filas caben en «Puntos por serie» | Todas, tal cual |
| **resumido** | Hay más, hasta 30.000 por variable | Se leen todas y quedan el **mínimo y el máximo de cada tramo**: no se pierde ningún pico |
| **muestreado** | Hay más de 30.000 | **Una muestra por tramo**, repartidas por todo el rango. Cuesta lo mismo con un mes que con seis |

30.000 filas son 8 horas guardando cada segundo, o tres días y medio cada
10 s. Por debajo de eso el gráfico es fiel a todo lo guardado; por encima es
una vista de conjunto, y lo que dure menos que la separación entre dos
puntos puede no verse. **Para ver el detalle de un tramo se acorta el
rango.**

Cuando lo que se ve es un resumen, la barra del gráfico lo dice con el
rótulo **RESUMEN**; al pulsarlo explica cuál de los dos.

Además, de cada variable se trae su último valor **anterior** al rango, para
que la línea empiece en el borde izquierdo y no en su primer registro.

### «Puntos por serie»

Cuántos puntos se dibujan de **cada** variable, repartidos por todo el
rango. Con más puntos se ve más detalle y tarda un poco más (en modo
muestreado, cada punto es una búsqueda en la base). Mil es de sobra para la
anchura de una pantalla; diez mil es el máximo.

### Rango máximo: seis meses

Un filtro no puede abarcar más de seis meses (`PLC_TENDENCIA_MAX_DIAS=186`).
El modal lo avisa antes de aplicar y el servidor lo vuelve a comprobar.

### Lo que tarda

Medido con **104 millones de filas** en `plc_prg` (PostgreSQL 16, 55
variables cada 10 s durante seis meses, y encima 15 de ellas **cada
segundo** los últimos 14 días), gráfico de 15 variables, 1000 puntos:

| Rango | Antes | Ahora |
|---|---|---|
| 1 minuto | no carga: 24 de las 30 consultas caducan a los 30 s | 0,04 s |
| 1 hora | no carga (24 de 30) | 0,15 s |
| 8 horas (28.800 filas por variable) | no carga (24 de 30) | 1,2 – 1,7 s |
| 24 horas | no carga (24 de 30) | 0,5 – 0,7 s |
| 30 días | no carga (30 de 30) | 0,5 – 1,4 s |
| 6 meses | no carga (23 de 30) | 0,5 – 1,3 s |

El intervalo es «con la base ya en memoria» y «recién arrancada». «Antes» es
la versión 1.5.4 contra la misma base: basta una consulta caducada para que
el gráfico no pinte nada.

> **Esto está medido en PostgreSQL y en SQLite, no en SQL Server.** El SQL
> es el mismo salvo `TOP`/`LIMIT`, y en SQL Server el nombre del tag se
> convierte al tipo de la columna para que el índice sirva siempre (ver
> `SqlDriver.marca_texto`). Para medirlo con la base de planta:
>
> ```
> python tools/medir_tendencia.py --grupo l3trend1 --hasta "2026-12-04 12:00"
> ```
>
> Usa la conexión que ya tiene el programa, solo lee, y enseña la misma
> tabla de arriba con los números de esa base.

### Si va lento

Todo descansa en que la tabla tenga su índice por `(tag, ts)`. Lo crea el
asistente («Crear base de datos») y el historizador en sus tablas propias;
una tabla hecha a mano puede no tenerlo. Para comprobarlo en SQL Server:

```sql
SELECT i.name, c.name AS columna, ic.key_ordinal
FROM sys.indexes i
JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
WHERE i.object_id = OBJECT_ID('plc_prg')
ORDER BY i.name, ic.key_ordinal;
```

Tiene que salir un índice con `tag` primero y `ts` después. Si falta:

```sql
CREATE INDEX idx_plc_prg_tag_ts ON plc_prg (tag, ts);
```

## El filtro

**Las horas coinciden.** El modal enseña el rango «tal como está en la
tabla». Antes lo enseñaba siempre en UTC —cinco horas más de lo tecleado—,
de cuando la tabla guardaba UTC. Desde que guarda la hora de la planta
(`PLC_HISTORICO_HORA=local`, el valor por defecto) esa línea decía una hora
que no estaba en ningún sitio. Ahora sale en la zona de la tabla: con la de
la planta es lo mismo que se teclea y que luego dice la barra del gráfico;
si la base se guarda en UTC, sale en UTC y lo dice.

**Se abre con el rango entero a la vista** (desde el primer dato real). La
regla anterior —abrir en cinco minutos— era de cuando se traía un trozo
denso del final; con los puntos repartidos por todo el rango, cinco minutos
de un mes enseñarían rayas planas.

## La tabla de abajo

Enseña **siempre el valor en vivo** de cada variable, también al pasar el
ratón por el gráfico y también con un rango del histórico en pantalla (y
entonces lo rotula: «Valores en vivo»). El valor del instante señalado sale
en la caja que acompaña al cursor.

Deja ver **8 filas** (16 variables) sin desplazarla; se cambia en el
Inspector, «Filas de la tabla de valores». No pasa del 45 % del alto del
gráfico.

## Cuánto ocupa el histórico

Es lo que más llena la base, con diferencia. Con la tabla `plc_prg` tal
como es hoy:

| | Bytes por fila | 55 variables cada segundo, un año |
|---|---|---|
| SQL Server (medido en planta: 169 M de filas = 25 GB) | ~150 | **~260 GB** |
| PostgreSQL (medido aquí: 104 M de filas = 19 GB) | ~193 | ~335 GB |

De esos ~150 bytes, el dato en sí (fecha y valor) son 16. El resto es el
nombre del tag y el del PLC **repetidos en cada fila**, el `id`, `ts_local`,
y dos índices que vuelven a guardar el nombre del tag o el del PLC.

**Límite de SQL Server Express:** 50 GB por base de datos en SQL Server 2025;
**10 GB** en 2022 y anteriores. Al llegar, la base deja de aceptar
escrituras. Con el diseño actual, 55 variables cada segundo llenan 50 GB en
unos **70 días** (y 10 GB en dos semanas).

No hay una sola salida; son palancas que se suman, de la más barata a la
más cara:

| Palanca | Ahorro | Qué cuesta |
|---|---|---|
| **Guardar cada 5 s** en vez de cada segundo (`periodo_ms` del grupo) | ×5 | Resolución. Para temperaturas de cubas, nada que se note |
| **Guardar solo lo que cambia** (modo «cambios» con banda muerta) | ×5 – ×20 en señales lentas | Elegir la banda de cada grupo. Ya existe: Flujos → grupo → modo |
| **Retención**: borrar lo que pase de N meses | El tamaño deja de crecer | Lo borrado no vuelve (salvo copia). Hoy no existe: hay que hacerla |
| **Quitar el índice `(plc_id, ts)`**, que las tendencias no usan | ~20 % | Las consultas propias que filtren por PLC y fecha irían más lentas. `DROP INDEX idx_plc_prg_plc_ts ON plc_prg` |
| **Compresión de página** (SQL Server 2016 SP1 o posterior, también Express) | Habitualmente 50 – 70 % en tablas así | Un poco de CPU. `ALTER INDEX ALL ON plc_prg REBUILD WITH (DATA_COMPRESSION = PAGE)` |
| **Tabla compacta** (un número por tag en vez de su nombre, sin `id` ni `ts_local`) | ×5 – ×6 (~25 bytes por fila) | Cambio de programa y migración de lo guardado |
| **Otro motor**: PostgreSQL (el programa ya lo admite) o SQL Server Standard | Sin tope de tamaño: el límite es el disco | Instalación; licencia en el caso de Standard. La base entera se pasa desde Configuración: [`PASAR_HISTORICO_A_POSTGRESQL.md`](PASAR_HISTORICO_A_POSTGRESQL.md) |

Los dos comandos de SQL Server son de administrador de la base, tardan
(reconstruyen la tabla) y **no se han probado aquí**: primero en una copia.

Las cuentas, con la tabla de hoy (150 bytes por fila) y 55 variables:

| | Seis meses |
|---|---|
| Cada segundo | ~130 GB — no cabe en ninguna Express |
| Cada 5 s | ~26 GB — cabe en una Express 2025 (50 GB), no en las anteriores |
| Cada 10 s | ~13 GB |

Es decir: guardando cada 5 s y borrando lo que pase de seis meses —que es
justo lo que deja filtrar el gráfico— cabe en una Express 2025 con margen
para recetas y alarmas. La banda muerta, la compresión y quitar el índice
bajan de ahí. A un segundo, con la tabla actual, no caben ni seis meses.

## Ajustes

| Variable | Por defecto | Qué hace |
|---|---|---|
| `PLC_TENDENCIA_MAX_DIAS` | `186` | Rango máximo de un filtro, en días |
| `PLC_TENDENCIA_FILAS_EXACTAS` | `30000` | Filas por variable que se leen enteras (modo resumido). Con más, se muestrea |
| `PLC_HISTORICO_HORA` | `local` | En qué hora se escriben las fechas en la tabla: la de la planta o `utc` |
| `PLC_TIMEZONE` | `America/Lima` | La zona de la planta |

## API

```
POST /historian/l3trend1/tendencia
{
  "tags":  ["LAZOSL34.N13.:14", "LAZOSL34.N14.:14"],
  "desde": "2026-12-04T05:00:00Z",
  "hasta": "2026-12-04T13:00:00Z",
  "puntos": 1000
}
```

```json
{
  "ok": true, "grupo_id": "l3trend1", "tabla": "plc_prg",
  "desde": "2026-12-04T05:00:00Z", "hasta": "2026-12-04T13:00:00Z",
  "puntos": 1000, "max_dias": 186, "ms": 182.4, "consultas": 6,
  "series": [
    { "tag": "LAZOSL34.N13.:14", "modo": "resumido", "filas": 28800,
      "previo": 52.8, "t": [1796360400.0, 1796360429.0], "v": [52.9, 53.4] }
  ]
}
```

`t` son segundos desde época (UTC) y `v` los valores, en el mismo orden.
`filas` es `null` cuando hay más de las que se cuentan (modo muestreado).
Si el rango entero sale vacío, cada serie trae `ultimo`: cuándo se guardó
esa variable por última vez. Más de seis meses responde `ok: false` con
`codigo: "rango_excesivo"`.

`GET /historian` dice además `zona_tabla`, `zona_planta` y
`tendencia_max_dias`.

`GET /historian/{grupo}/datos` (filas sueltas: lo que usan la descarga a
Excel y el asistente) sigue igual por fuera. Por dentro lleva ahora el
límite en el SQL y hace una lectura por variable; y sin `tag` devuelve las
variables **del grupo**, no la tabla entera.

## Dónde vive

| Fichero | Qué hace |
|---|---|
| `app/db/historian.py` | `Historizador.tendencia()`, `_LectorTendencia`, `resumir_min_max()` y `leer()` |
| `app/db/sql_driver.py` | `sql_primeras()`, `marca_texto()`, `leer_crudo()` |
| `app/api/historian_routes.py` | `POST /historian/{grupo}/tendencia` |
| `frontend/src/services/historicoApi.ts` | `leerTendencia()`, `ajustesHistorico()` |
| `frontend/src/components/hmi/custom/trend/historico.ts` | `useHistorico()`, `ventanaEnTabla()` |
| `frontend/src/components/hmi/custom/trend/FiltroHistorico.tsx` | El modal del filtro |
| `frontend/src/components/hmi/custom/trend/Trend.tsx` | La tabla de abajo, el rótulo RESUMEN, la vista inicial |

## Probarlo

```
python tools/probar_tendencias.py
```

Levanta un servidor aislado con una SQLite temporal de 460.000 filas y
comprueba los tres modos, que un pico de una sola muestra no se pierde, las
horas, los límites y que el Excel y `…/datos` siguen funcionando.

```
python tools/medir_tendencia.py --grupo <grupo>
```

Mide los tiempos contra la base de verdad (ver «Lo que tarda»).
