# Rendimiento del backend con muchas variables y muchos puestos · dic 2026

Qué frenaba al backend cuando hay varios PLC grandes y varios puestos
abiertos a la vez, qué se cambió y cómo se midió. Las cifras salen de
`tools/prueba_carga.py` contra PLC simulados (`tools/plc_simulado.py`) y
PostgreSQL 16, todo en una máquina de 4 núcleos. No se probó contra un PLC
real ni contra la base de datos de planta.

---

## 1. El síntoma

Con 2 PLC de 5.500 variables, unas 1.200 señales cambiando cada medio
segundo y 12 puestos abiertos, el proceso del backend se quedaba clavado en
un núcleo al 100 %:

| | `main` (1.5.9) |
|---|---|
| CPU del backend | 88 % de media, 100 % de pico |
| Retraso del valor entre backend y pantalla | 1,3 s de mediana, picos de 46 s |
| `/health` | 3,9 s (p95) |
| `/alarmas/pendientes` | hasta 19 s |
| Memoria | de 198 a 320 MB en dos minutos y medio, subiendo |

Con 4 PLC (22.000 variables) y 20 puestos fue peor: 97 % de CPU, 2,2 s de
mediana, y el backend **perdió la sesión con tres PLC** que estaban
perfectamente (subscription caducada por `BadTimeout`, unos 40 s sin datos).
No era la red ni el PLC: el bucle de eventos no llegaba a atender a OPC UA.

## 2. Dónde se iba el tiempo

Perfil con `py-spy` bajo esa carga:

1. **Envío por WebSocket, 36 %.** Cada cambio de cada variable era un
   mensaje propio para cada puesto, cada uno con su trama y su compresión.
2. **Una tarea de asyncio por puesto y por mensaje, 21 %.** `broadcast`
   hacía `gather` de un envío por cliente y esperaba a todos antes de seguir:
   el puesto más lento marcaba el ritmo de todos y la lectura del PLC
   esperaba detrás.
3. **El histórico, 12 %.** Cada grupo, en cada periodo, pedía la foto
   completa de todas las variables de todos los PLC para quedarse con las
   suyas.
4. `GrupoHistorizacion.interesa` buscaba cada variable en una lista (2 %).

Y un fallo que no es de CPU pero salió al medir: el histórico escribía **un
solo lote de 500 filas por grupo cada 2 s** (250 filas/s como mucho). Un
grupo de 300 variables cada segundo ya produce más que eso: el buffer de
50.000 filas se llenaba y se tiraban las muestras más antiguas **con la base
de datos sana**, y solo se veía en `filas_descartadas`.

## 3. Qué se cambió

### Envío por WebSocket (`app/core/connection_manager.py`)

- Cada puesto tiene su **cola de salida y su tarea de envío**. `broadcast`
  serializa el mensaje una vez, lo deja en las colas y vuelve: ya no espera
  a nadie, y la lectura del PLC no se frena por un puesto lento.
- **Lotes, a petición del cliente.** Quien se conecta a `/ws?lote=1` recibe
  los cambios agrupados en un solo mensaje
  `{"type":"lote","cambios":[ ... ]}`, como mucho uno cada
  `PLC_WS_LOTE_MS` (50 ms por defecto). Dentro van los mismos mensajes de
  siempre, en el mismo orden. El primero sale al instante; solo se agrupa lo
  que llega mientras tanto.
- **Quien no lo pide sigue igual.** `/ws` sin parámetro entrega un mensaje
  por cambio, como antes: un cliente antiguo o una integración externa no
  nota nada (salvo que ahora va más rápido).
- **Puesto lento.** Si un puesto no lee (red caída a medias, pestaña
  colgada) y su cola pasa de 50.000 mensajes o 64 MB, o un envío tarda más
  de 5 s, se le cierra la conexión con código 1011 y la vista reconecta sola
  y recibe la foto completa. Antes ese puesto frenaba a todos.
- `/health` trae ahora `envio_ws`: cuántos puestos van por lotes, la cola
  más larga y cuántos se han descartado por lentos.

La vista (`frontend/src/services/RealPLCService.ts`) se conecta con
`?lote=1` y desempaqueta el lote; el resto del código de la vista no cambia.
**Hay que volver a compilar el frontend** (`npm run build`) para que use los
lotes; con el compilado anterior todo sigue funcionando en modo antiguo.

`PLC_WS_LOTE_MS=0` desactiva los lotes aunque el cliente los pida.

### Histórico (`app/db/historian.py`)

- El muestreo pide **solo las variables de su grupo**
  (`PLCManager.entradas_de`), no la foto completa. Los grupos de «todas las
  variables» siguen como estaban.
- `interesa` usa un conjunto, no una lista.
- El volcado escribe **varios lotes seguidos** mientras haya filas
  pendientes y quepa en su intervalo, así que alcanza al ritmo de entrada y
  se pone al día después de un corte de la base de datos.

## 4. Antes y después

Mismo escenario, misma máquina. «Retraso» es el tiempo entre que el backend
sella el valor y el puesto lo recibe.

**2 PLC × 5.500 variables, 12 puestos, 40 pantallas de 81 widgets,
histórico de 600 variables cada segundo, 150 alarmas (150 s):**

| | `main` | rama, con lotes | rama, cliente antiguo |
|---|---|---|---|
| CPU del backend (media / pico) | 88 % / 100 % | **25 % / 34 %** | 51 % / 55 % |
| Retraso, mediana | 1.288 ms | **15 ms** | 45 ms |
| Retraso, p95 | 2.344 ms | **58 ms** | 97 ms |
| Retraso, máximo | 46,5 s | **0,4 s** | 0,5 s |
| `/health` p95 | 3.915 ms | **17 ms** | 135 ms |
| `/alarmas/pendientes` p95 | 19,3 s | **23 ms** | 124 ms |
| Cambios entregados por segundo | 13.800 (no llegaba) | 23.700 | 23.500 |
| Mensajes WebSocket por segundo | 13.800 | **131** | 23.500 |
| Memoria | 198 → 320 MB | 207 → 208 MB | 214 → 220 MB |

**4 PLC × 5.500 variables (22.000), 20 puestos, 60 pantallas de 301 widgets
(18.060), histórico de 4.000 filas/s, 500 alarmas (180 s):**

| | `main` | rama, con lotes |
|---|---|---|
| CPU del backend (media / pico) | 97 % / 100 % | **65 % / 73 %** |
| Retraso, mediana / p95 | 2.227 / 5.353 ms | **40 / 118 ms** |
| Retraso, máximo | 84,7 s | 0,8 s |
| `/health` p95 | 11,2 s | 130 ms |
| `/alarmas/pendientes` p95 | 13,6 s y 3 sin respuesta | 204 ms |
| Cambios entregados por segundo | 9.700 | 60.600 |
| Sesiones con PLC perdidas | 3 | 0 |
| Filas de histórico descartadas | (no se pudo leer el estado) | 0 |
| Memoria | 368 → 565 MB | 237 → 255 MB |

**Más puestos (rama, 2 PLC):** con 40 puestos, 79.500 cambios/s entregados,
CPU 46 % de media y 66 % de pico, retraso de 34 ms de mediana y 147 ms p95.

**Puestos que recargan la página** cada 20 s (75 conexiones en dos
minutos): CPU 27 %, memoria plana, ningún puesto descartado.

## 5. Prueba continua de dos horas

Dos horas seguidas sobre la rama, con un perfil de planta: 3 PLC de 5.500
variables (16.500 en total, unas 1.900 señales vivas cada medio segundo),
60 pantallas de 122 widgets (7.320), histórico de 1.500 variables cada
segundo en PostgreSQL, 300 alarmas, 14 puestos con la vista nueva (lotes) y
2 clientes antiguos (un mensaje por cambio). Cada puesto cambia de pantalla
cada pocos segundos y recarga la página cada 10 minutos de media. En el
minuto 60 se apagó un PLC 90 s; en el minuto 105 se detuvo PostgreSQL 20 s.

| | Resultado |
|---|---|
| Cambios entregados | 319 millones (38.800/s a los puestos con lotes, en 245 mensajes/s) |
| CPU del backend | 48 % de media, 57 % de pico; igual en el minuto 10 que en el 110 |
| Retraso, puestos con lotes | mediana 29 ms, p95 79 ms, p99 186 ms, máximo 684 ms |
| Retraso, clientes antiguos | mediana 16 ms, p95 51 ms, máximo 676 ms |
| `/health` | mediana 8 ms, p95 68 ms |
| Memoria | 208 MB al estabilizar, 217 MB durante la primera hora, 227 MB al final |
| Conexiones | 190 abiertas (recargas incluidas), ninguna caída inesperada |
| Histórico | 10,76 millones de filas escritas (2,5 GB), **0 descartadas** |
| Descriptores abiertos e hilos | 40-42 y 8 todo el tiempo |

- **Memoria.** No sube de forma continua: es plana por tramos y dio dos
  escalones, uno de 8 MB cuando el PLC volvió (foto completa a los 16
  puestos a la vez) y otro de 1 MB tras el corte de la base. Después se
  reinició ese PLC cinco veces más seguidas y la memoria no se movió.
- **PLC apagado 90 s.** Los otros dos siguieron entregando sin retraso
  añadido, ningún puesto se desconectó, y el PLC volvió solo 37 s después
  de encenderlo. Su grupo de histórico tiene 57.000 filas menos: las de los
  segundos sin PLC.
- **Base de datos caída 20 s.** El histórico guardó en memoria y se puso al
  día al volver, sin perder filas. Las alarmas pendientes se reintentaron.
  Lo único que falló fueron 2 consultas a `/alarmas/pendientes` (error 500)
  durante el corte.
- **«Cliente WS descartado por lento», 10 veces.** Todas son del cliente
  antiguo *de la prueba* al recargar: dejaba de leer antes de cerrar, el
  cierre se quedaba a medias y el backend lo cortaba a los 5 s. Un navegador
  no hace eso. Corregido el cliente de pruebas, 35 recargas seguidas dieron
  0 descartes. No se cortó ningún puesto que estuviera en uso.
- La consulta de tendencia (8 variables, 30 minutos, 1.000 puntos) tardó
  0,4 s de mediana y 1,0 s de p95 mientras se escribían 1.500 filas/s.

Para repetirla: `correr ... --duracion 7200 --reconexion 600 --tramo 60`.

## 6. Lo que queda (y no se tocó)

- **La compresión del WebSocket** (`permessage-deflate`) es lo que más CPU
  gasta ahora: un 14 % del proceso con 4 PLC y 20 puestos. En red local se
  puede apagar al arrancar uvicorn (`--ws-per-message-deflate false`) a
  cambio de más tráfico. Por una VPN o una red lenta conviene dejarla.
- **Todos los puestos reciben todos los cambios**, estén o no en su
  pantalla. La vista ya avisa de qué está viendo (`viendo`); filtrar en el
  servidor con eso bajaría mucho el tráfico por puesto, pero cambia el
  contrato del WebSocket (hoy un cliente puede contar con verlo todo).
- **La tabla del histórico no se crea sola**, aunque la descripción de
  `POST /historian` dice que sí. Si la tabla no existe, las filas se
  descartan y solo se ve en `ultimo_error`. O se crea al guardar el grupo o
  se corrige el texto.
- Con la base de datos caída, el aviso del histórico dice «La tabla … no
  existe o no es accesible» aunque el fallo sea de conexión. Despista.
- Cuando el buffer del histórico se llena se descarta con `pop(0)` sobre una
  lista de 50.000 elementos; un `deque` sería más barato. Con el volcado
  nuevo ya no se llega ahí con la base sana.
- Cada alarma que salta escribe dos líneas a nivel INFO; con cientos de
  alarmas vivas el log crece deprisa.
- `/tags` devuelve todas las variables de una vez (3,5 MB con 11.000) y la
  foto inicial de cada conexión pesa de 3 a 6 MB.

## 7. Cómo repetir las pruebas

```bash
# Lo que cubre el envío nuevo (31 comprobaciones, sin PLC ni base de datos)
python tools/probar_envio_ws.py

# La vista real contra un backend en marcha (necesita Node 22 y npm ci)
node tools/probar_vista_lotes.mjs http://127.0.0.1:8000 20

# Carga: PLC simulados + escenario + puestos
python tools/plc_simulado.py --puerto 48420 --tags 5500 --actividad 600 --periodo-actividad 0.5
python tools/prueba_carga.py preparar --url http://127.0.0.1:8000 \
    --plcs opc.tcp://127.0.0.1:48420 \
    --pg postgresql://usuario:clave@127.0.0.1:5432 --base psi_carga \
    --pantallas 40 --widgets 80 --hist-tags 300 --alarmas 150 \
    --escenario escenario.json
python tools/prueba_carga.py correr --url http://127.0.0.1:8000 \
    --escenario escenario.json --clientes 12 --procesos 2 --lote \
    --duracion 150 --pid <pid del backend> --salida resultados/
```

`correr` deja `resumen.json` (totales y percentiles) y `linea_tiempo.csv`
(un renglón por tramo: cambios/s, CPU, memoria, retraso, errores). Sin
`--lote` los puestos se conectan como un cliente antiguo. `preparar` crea la
base indicada y carga el escenario: **úsalo contra una base de pruebas, no
contra la de planta.**

## 8. Ajustes

| Variable | Por defecto | Qué hace |
|---|---|---|
| `PLC_WS_LOTE_MS` | `50` | Cada cuánto, como mucho, sale un lote hacia un puesto que los pidió. `0` los desactiva. Más alto = menos mensajes y algo más de retraso |
