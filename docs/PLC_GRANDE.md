# Programas grandes por OPC UA (miles de variables)

Qué hace Psi Core cuando el PLC tiene más variables de las que su CPU deja
monitorizar, cómo verlo desde la pantalla y cómo probarlo sin tener el PLC.

## El síntoma

Con un S7-1500 de unas 5.500 variables accesibles por OPC UA se veía esto:

- Al dar de alta el PLC (o al reconectar), **«Conectado» y 0 tags durante
  unos cinco minutos**. Parecía que no reconocía las variables.
- Con todo ya cargado, **los estados tardaban en actualizarse**: de 5 a 15
  segundos según la variable, y el PLC contestaba despacio a todo.

No era la red ni el puerto (X1 / X2): era la forma de hablar con el PLC.

## Por qué pasaba

1. **El descubrimiento iba nodo a nodo.** Unas ocho peticiones por variable
   (nombre, clase, hijos, tipo, rango, dimensiones, valor) más una lectura
   suelta de cada valor al terminar. Con 300 variables no se nota; con 5.500
   son **50.000 viajes** al PLC.
2. **La CPU tiene un tope de variables monitorizadas** y Psi Core lo
   repartía por orden de llegada. Los MonitoredItems se los quedaban los
   primeros DBs del programa, fueran los de la pantalla del operario o
   reservas que nadie ha enlazado. El resto se leía cada 5 s, todo de golpe.
3. **La subscription se borraba y se volvía a crear cada 5 s.** La red de
   seguridad que la vigila daba por rota una subscription sana en cuanto
   veía dos valores distintos entre el PLC y la memoria — y en una planta en
   marcha eso pasa siempre (una temperatura, un temporizador). Cada vez, se
   le pedían al PLC otra vez los 5.500 items, de los que rechazaba 4.500.
   Es justo lo que Siemens pide no hacer: crear subscriptions es lo que más
   carga a la CPU.

## Qué hace ahora

| | |
|---|---|
| **Descubrimiento en bloque** | El árbol se baja nivel a nivel (cien nodos por petición) y los atributos se leen por lotes. Unas 150 peticiones en vez de 50.000, y **el mismo catálogo**: mismos nombres, tipos, node ids y orden. Si un servidor no admite los lotes, se parte por la mitad; si no admite ninguno, se vuelve al recorrido nodo a nodo. |
| **Las variables, a la vista en cuanto se conocen** | El catálogo se manda a las pantallas abiertas nada más terminar el descubrimiento, con sus valores, sin esperar a suscribir. |
| **Los items, para lo que se usa** | Los MonitoredItems se dan primero a las variables que el proyecto **usa**, da igual en qué DB estén. Y dentro de esas, primero a las que el servidor necesita a todas horas, haya o no alguien mirando: las de las **alarmas**, los grupos del **histórico** y las **grabaciones** en curso. Después, las de las pantallas. |
| **Lo que está en pantalla, primero** | Cada puesto le dice al servidor qué variables tiene **delante** (la pantalla abierta, los faceplates abiertos). Las que no tengan MonitoredItem se leen **en cada ciclo**, y nada más abrirse la pantalla, sin esperar turno. Ver el apartado siguiente. |
| **Lectura por turnos** | Lo demás que no cabe en la subscription se lee por turnos, a ritmo constante: las que el proyecto usa y nadie mira ahora, todas en cada ciclo si da tiempo y, si son demasiadas, por tandas; las que no usa nadie, por tandas, la vuelta completa cada 5 s. Si el PLC no da para tanto, los ciclos se alargan solos (nunca se le pide leer más de la mitad del tiempo). |
| **Las órdenes del operador, antes** | Una escritura (leer lo que había, escribir, releer) no hace cola detrás de la lectura por turnos: mientras hay una orden en marcha no sale ninguna tanda nueva. Y con una CPU lenta las tandas se achican solas (de 250 variables hasta 25) para que ninguna tenga al PLC ocupado más de una décima de segundo. |
| **Lectura registrada** | Esas lecturas usan `RegisterNodes`: la CPU resuelve cada variable una vez en vez de buscarla por su nombre en cada lectura. Siemens cifra la diferencia entre 2 y 10 veces. |
| **La subscription solo se recrea con motivo** | Cuando el servidor la da por caducada, o cuando hay prueba de que no entrega (un cambio que la lectura directa vio y que, 5 s después, sigue sin llegar por ella). Si recrearla no arregla nada, la espera entre intentos se dobla. |
| **Un REAL con NaN no vacía la pantalla** | `NaN` e `Infinity` no son JSON: el navegador descartaba el mensaje entero, y en el snapshot eso son todas las variables. Ahora viajan como «sin valor» (`—`). |

Una variable que empieza a usarse (alguien enlaza un widget) pasa en menos
de 30 s al turno rápido. Darle un MonitoredItem exige rehacer la
subscription, y eso se hace con cuentagotas: como mucho cada 10 minutos, o
al minuto si de golpe son 50 o más (al importar un proyecto, por ejemplo).

## Lo que está en pantalla va primero

Un proyecto de planta usa miles de variables repartidas en más de cien
pantallas, y el operario mira **una**. Cuando el proyecto usa más variables
de las que la CPU deja monitorizar, ya no basta con saber cuáles se usan:
hay que saber cuáles se están mirando.

**Cómo se entera el servidor.** El runtime se lo dice por el mismo
WebSocket por el que recibe los valores:

```json
{ "tipo": "viendo", "claves": ["192.168.0.2|LAZOSL34.N27.:14", "…"] }
```

Lo manda cada vez que cambia lo que hay delante: al abrir una sección, al
abrir o cerrar un faceplate, al volver de otra pantalla. Son las variables
de los widgets que **se están dibujando** —el lienzo, la pantalla del Panel
de Sección, los faceplates abiertos con los tags de su instancia—. No
cuentan las miniaturas de las Tarjetas de Acceso, ni las pantallas que el
panel guarda ocultas, ni las de un faceplate que todavía no se ha abierto.
Con varios puestos, el servidor junta lo de todos; cuando un puesto se
desconecta, lo suyo deja de contar.

**Qué hace con ello.** En cada ciclo de lectura (1 s), por este orden:

| Orden | Qué | Cada cuánto |
|---|---|---|
| — | Variables con MonitoredItem (alarmas, histórico, y las demás que quepan) | En tiempo real, por la subscription |
| 1 | **En pantalla** sin MonitoredItem, y las de alarmas/histórico que no cupieron | **En cada ciclo**, enteras |
| 2 | Las que el proyecto usa pero nadie mira ahora | Todas en cada ciclo si caben en su parte (el 40 %); si no, por tandas |
| 3 | Las que no usa nadie | Por tandas: la vuelta completa cada 5 s |

Al cambiar de pantalla no se espera al ciclo siguiente: las variables que
acaban de aparecer se leen **en el acto**. Y no se crea ni se borra ningún
MonitoredItem por navegar: tocar la subscription es lo que más carga a la
CPU, así que el reparto de items no depende de qué pantalla esté abierta.

Nada se deja de leer. Las alarmas y el histórico tienen sus variables
aunque nadie las mire, y una pantalla que se abre encuentra valores
recientes; lo único que cambia es el orden.

**Cuándo se nota.** Solo cuando el proyecto usa más variables de las que
caben en la subscription *y* leerlas todas no cabe en un ciclo. Con un
proyecto que usa 700 variables en una CPU que monitoriza 1.000, todas van
en tiempo real y este apartado no llega a actuar.

## Cómo verlo

**Configuración → Conexión PLC → Enlace** (la ficha de la derecha). Cuando
el PLC tiene más variables de las que caben, aparecen dos filas más:

- **En tiempo real** · cuántas van por la subscription (el tope de la CPU).
- **Por turnos** · cuántas se leen por turnos: las del proyecto y el resto.
- **En pantalla ahora** · cuántas variables de ese PLC tiene delante algún
  puesto, y cuántas de ellas se están leyendo en cada ciclo por no tener
  MonitoredItem. Solo aparece mientras haya algún runtime abierto.

Mientras descubre las variables, la tarjeta del PLC dice «preparando…» y la
lista explica en qué fase está, en vez de «Sin variables todavía».

`GET /health` lleva lo mismo por PLC (aquí, el PLC simulado):

```json
{
  "plc": "127.0.0.1", "conectado": true, "fase": "en_linea",
  "num_tags": 3306, "sin_monitorizar": 2306, "en_uso": 2707, "a_la_vista": 80,
  "sondeo": { "a_la_vista": 44, "fijas": 0, "rapidas": 1707, "lentas": 599,
              "ciclo_ms": 1000, "vuelta_rapidas_ms": 1044, "vuelta_lentas_ms": 5003 }
}
```

`fase` pasa por `conectando` → `descubriendo` → `suscribiendo` → `leyendo`
→ `en_linea`.

| Campo | Qué dice |
|---|---|
| `en_uso` | Variables de ese PLC que usa el proyecto |
| `a_la_vista` | Las que algún puesto tiene en pantalla ahora (con MonitoredItem o sin él) |
| `sondeo.a_la_vista` | De esas, las que no tienen MonitoredItem: se leen en cada ciclo |
| `sondeo.fijas` | De alarmas/histórico que no cupieron en la subscription: también en cada ciclo |
| `sondeo.rapidas` | Las usa el proyecto y no tienen MonitoredItem. Distinto de cero = el proyecto usa más de las que la CPU deja monitorizar |
| `sondeo.lentas` | No las usa nadie |
| `sondeo.ciclo_ms` | Lo que dura de verdad un ciclo. Por encima de 1000, el PLC tarda en contestar |
| `sondeo.vuelta_rapidas_ms` | Cada cuánto se lee una «rápida» que nadie mira. Parecido a `ciclo_ms` = caben todas en cada ciclo |
| `sondeo.vuelta_lentas_ms` | Cada cuánto se lee una que nadie usa |

En el registro (`psi_core.log`) queda una línea por conexión:

```
opcua_driver: Descubiertos 5512 tags en 157 Data Blocks (en bloque, 3.1 s).
opcua_driver: Subscription: el servidor aceptó 1000 de 5512 MonitoredItems y
  dejó fuera 4512 (BadTooManyMonitoredItems: 4512). […]
subscription_handler: [127.0.0.1] Reparto de 5512 variables: 1000 en la
  subscription (tiempo real), 0 en uso leídas cada 1000 ms, 4512 sin uso
  leídas por tandas (vuelta cada 5000 ms). El proyecto usa 800.
opcua_driver: Lectura registrada: 5512 nodos (5512 en total).
```

## Los topes de la CPU (datos de Siemens)

| | S7-1200 | CPU 1510…1513 | CPU 1515/1516 | CPU 1517/1518 |
|---|---|---|---|---|
| Variables monitorizadas (recomendado, con muestreo y publicación de 1 s) | 500 | 1.000 | 2.000 | 10.000 |
| Intervalo mínimo de publicación | 200 ms | 500 ms | 200 ms | 10 ms |
| Nodos registrables | — | 10.000 | 20.000 | 50.000 |

Fuente: Siemens, seminario web sobre OPC UA en SIMATIC S7-1500 (agosto de
2020). Los límites del servidor se configuran en TIA Portal, en las
propiedades de la CPU: **OPC UA → Servidor → Opciones**.

## Qué se puede hacer en TIA Portal

Psi Core ya se adapta solo, pero hay dos cosas que dependen del programa:

- **Publicar solo lo que hace falta.** Cada variable marcada «Accesible
  desde HMI/OPC UA» entra en el catálogo. Si un DB de reservas no se va a
  usar nunca desde el SCADA, desmarcarlo quita trabajo a la CPU y a todos.
  Desde Psi Core se puede acotar sin tocar el PLC con
  `PLC_TAGS_FILTER_DBS=DB_a,DB_b`.
- **Subir el tope de variables monitorizadas** si la CPU lo permite y la
  carga de comunicación lo aguanta (hay que cargar la configuración en el
  PLC). Con el reparto por uso solo hace falta si el proyecto usa más
  variables de las que caben.

## Ajustes

Variables de entorno (`.env`), todas opcionales:

| Variable | Por defecto | Para qué |
|---|---|---|
| `PLC_POLL_INTERVAL_MS` | `1000` | Ciclo de lectura de las variables en uso que no caben en la subscription. |
| `PLC_POLL_LENTO_INTERVAL_MS` | `5000` | Cada cuánto se da la vuelta a las que el proyecto no usa. |
| `PLC_LECTURA_REGISTRADA` | `true` | Lectura registrada (`RegisterNodes`). |
| `PLC_BROWSE_EN_BLOQUE` | `true` | Descubrimiento por lotes. `false` = nodo a nodo, como antes. |
| `PLC_SAMPLING_INTERVAL_MS` | `1000` | Muestreo de las variables monitorizadas. Bajarlo (500) acorta el retraso y sube la carga de la CPU. |
| `PLC_PUBLISHING_INTERVAL_MS` | `500` | Publicación. En una 1511/1513 el mínimo es 500. |

En **Configuración → Sistema**, la frecuencia de actualización de la vista
(1 s por defecto) es el techo de repintados por segundo: con 500 ms los
cambios se ven antes.

## Medidas

Contra el PLC simulado (`tools/plc_simulado.py`): 5.511 variables en 157
DBs, tope de 1.000 items, 6 ms por petición, 200 señales cambiando dos
veces por segundo. La segunda columna de cada versión es con un modelo de
CPU lenta (1 ms por variable leída, 0,15 ms si está registrada).

| | Antes | | Ahora | |
|---|---|---|---|---|
| Peticiones hasta tener las variables | 50.214 | 50.221 | 635 | 675 |
| Tiempo hasta verlas en pantalla | 6 min 24 s | 6 min 33 s | 6,8 s | 37 s |
| Veces que se recrea la subscription por minuto | 9 | 3 | 0 | 0 |
| Cambio en una variable usada del final del programa (media / máx.) | 2,8 / 5,9 s | 12,6 / 14,5 s | 0,27 / 0,35 s | 0,12 / 0,30 s |
| Cambio en una variable que nadie usa (media / máx.) | 2,7 / 6,4 s | 11,9 / 14,3 s | 2,3 / 4,5 s | 3,1 / 5,0 s |

### Con 3.300 variables (el tamaño de la planta)

El mismo simulador con 3.301 variables y tope de 1.000 items. «Antes» es la
versión 1.5.1.9. Cada casilla es media / máximo, en segundos, de lo que
tarda un cambio hecho en el PLC en llegar a las pantallas; la última fila,
lo que tarda una orden de escritura completa (leer lo que había, escribir y
releer).

**CPU que contesta rápido** (6 ms por petición y 0,04 ms por variable):

| | Antes | Ahora · el proyecto usa 700 | Ahora · usa 2.600, 60 en pantalla |
|---|---|---|---|
| Tiempo hasta ver las variables | 228 s (30.276 peticiones) | 5,7 s (589) | 5,7 s (590) |
| Veces que se recrea la subscription en 30 s | 5 | 0 | 0 |
| Variable con MonitoredItem | 0,22 / 0,52 | 0,29 / 0,49 | 0,25 / 0,40 |
| En pantalla, sin MonitoredItem | — | *(caben todas)* | 0,33 / 0,93 |
| En uso pero no en pantalla, sin MonitoredItem | 2,5 / 3,3 | *(caben todas)* | 0,39 / 0,99 |
| Variable que nadie usa | 2,5 / 3,3 | 2,1 / 3,2 | 1,9 / 3,7 |
| Orden de escritura | 0,05 / 0,16 | 0,03 / 0,05 | 0,03 / 0,05 |

**CPU lenta** (1 ms por variable leída, 0,15 ms si está registrada):

| | Antes | Ahora · el proyecto usa 700 | Ahora · usa 2.600, 60 en pantalla |
|---|---|---|---|
| Tiempo hasta ver las variables | 232 s | 24,5 s | 24,5 s |
| Veces que se recrea la subscription en 30 s | 2 | 0 | 0 |
| Variable con MonitoredItem | 0,28 / 0,63 | 0,20 / 0,47 | 0,30 / 0,50 |
| En pantalla, sin MonitoredItem | — | *(caben todas)* | 0,44 / 0,82 |
| En uso pero no en pantalla, sin MonitoredItem | 9,2 / 10,4 | *(caben todas)* | 0,44 / 0,77 |
| Variable que nadie usa | 9,2 / 10,4 | 1,5 / 3,2 | 1,6 / 2,5 |
| Orden de escritura | 0,46–0,72 / 1,98 | 0,03 / 0,04 | 0,04 / 0,06 |

**CPU muy lenta** (1 ms por variable aunque esté registrada), el proyecto
usa 2.600 variables y hay 60 en pantalla. Es el caso en el que leer todo lo
que el proyecto usa ya no cabe en un ciclo, y donde se ve para qué sirve
saber qué hay en pantalla:

| | |
|---|---|
| Variable con MonitoredItem | 0,21 / 0,47 |
| **En pantalla**, sin MonitoredItem | **0,42 / 0,75** |
| En uso pero no en pantalla, sin MonitoredItem | 3,7 / 5,8 |
| Variable que nadie usa | 3,4 / 4,8 |
| Orden de escritura | 0,06 / 0,16 |

Sin dar paso a las órdenes (las tandas de lectura salían una tras otra, de
250 variables) esa misma orden de escritura tardaba 0,23–0,44 s de media y
hasta 1,2 s.

Y con el proyecto real de la planta en un navegador (121 pantallas, 707
variables enlazadas más 2.000 de relleno; CPU simulada que solo monitoriza
300 y tarda 1 ms por variable): una variable de la pantalla «Error de
Lazos» sin MonitoredItem llega en 1,1 s de media (1,8 s como mucho) con esa
pantalla abierta, y en 7,3 s (8,3 s) con otra abierta. Al volver a abrirla,
el valor que cambió mientras tanto llega en menos de dos décimas de segundo.

Son medidas de un simulador: sirven para comparar, no para prometer. Lo que
tarda cada petición en el PLC real depende de la CPU y de su carga de
comunicación. Lo que sí se traslada tal cual es **cuántas** peticiones se
hacen, que la subscription ya no se recrea, y el orden en que se lee.

## Probarlo sin PLC

```bash
# Un S7-1500 simulado con 5.500 variables (otra terminal, venv activo)
python tools/plc_simulado.py
#   Configuración → Conexión PLC → Agregar → Siemens → opc.tcp://127.0.0.1:48400

# La batería de comprobaciones (levanta su propio PLC simulado; unos 6 min)
python tools/probar_plc_grande.py
python tools/probar_plc_grande.py vista     # solo «lo que está en pantalla»

# El simulador con las variables DE TU PROYECTO (mismos DBs y nombres)
python tools/plc_simulado.py --tags 3300 --proyecto proyecto-exportado.json
```

`plc_simulado.py --help` enseña los mandos: número de variables, lo que
tarda cada petición, el tope de items, cuántas señales se mueven solas y
los límites para probar servidores difíciles.

Con `--proyecto` el simulador crea, además de las suyas, las variables que
el proyecto exportado referencia en sus pantallas y alarmas, con sus mismos
nombres (`"MOTORL34"."N49".":10/0"`), para que las pantallas reales tengan
de dónde leer. `--plc` elige de qué PLC del fichero (por defecto, el que
más variables tiene) y `--actividad-proyecto` cuántas de sus palabras se
mueven solas (las de alarma y los bits no se tocan, para que no salten
alarmas por su cuenta). Al dar de alta el simulador en Psi Core su id es
`127.0.0.1`, no el del PLC de verdad: para ver las pantallas con valores hay
que importar una copia del fichero con ese id cambiado.
