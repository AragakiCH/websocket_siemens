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
| **Los items, para lo que se usa** | Los MonitoredItems se dan primero a las variables que el proyecto **usa**: las que están en una pantalla, en una regla de alarma, en un grupo del histórico o en una grabación en curso. Da igual en qué DB estén. |
| **Lectura por turnos** | Lo que no cabe en la subscription se lee por turnos, a ritmo constante: las que se usan, todas cada segundo; las que no usa nadie, por tandas, la vuelta completa cada 5 s. Si el PLC no da para tanto, los ciclos se alargan solos (nunca se le pide leer más de la mitad del tiempo). |
| **Lectura registrada** | Esas lecturas usan `RegisterNodes`: la CPU resuelve cada variable una vez en vez de buscarla por su nombre en cada lectura. Siemens cifra la diferencia entre 2 y 10 veces. |
| **La subscription solo se recrea con motivo** | Cuando el servidor la da por caducada, o cuando hay prueba de que no entrega (un cambio que la lectura directa vio y que, 5 s después, sigue sin llegar por ella). Si recrearla no arregla nada, la espera entre intentos se dobla. |
| **Un REAL con NaN no vacía la pantalla** | `NaN` e `Infinity` no son JSON: el navegador descartaba el mensaje entero, y en el snapshot eso son todas las variables. Ahora viajan como «sin valor» (`—`). |

Una variable que empieza a usarse (alguien enlaza un widget) pasa en menos
de 30 s al turno rápido. Darle un MonitoredItem exige rehacer la
subscription, y eso se hace con cuentagotas: como mucho cada 10 minutos, o
al minuto si de golpe son 50 o más (al importar un proyecto, por ejemplo).

## Cómo verlo

**Configuración → Conexión PLC → Enlace** (la ficha de la derecha). Cuando
el PLC tiene más variables de las que caben, aparecen dos filas más:

- **En tiempo real** · cuántas van por la subscription (el tope de la CPU).
- **Por turnos** · cuántas se leen por turnos: las del proyecto y el resto.

Mientras descubre las variables, la tarjeta del PLC dice «preparando…» y la
lista explica en qué fase está, en vez de «Sin variables todavía».

`GET /health` lleva lo mismo por PLC (aquí, el PLC simulado):

```json
{
  "plc": "127.0.0.1", "conectado": true, "fase": "en_linea",
  "num_tags": 5512, "sin_monitorizar": 4512, "en_uso": 800,
  "sondeo": { "rapidas": 0, "lentas": 4512, "ciclo_ms": 1000, "vuelta_lentas_ms": 4436 }
}
```

`fase` pasa por `conectando` → `descubriendo` → `suscribiendo` → `leyendo`
→ `en_linea`. `sondeo.rapidas` distinto de cero quiere decir que el proyecto
usa más variables de las que la CPU deja monitorizar: esas se leen cada
`ciclo_ms`.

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

Son medidas de un simulador: sirven para comparar, no para prometer. Lo que
tarda cada petición en el PLC real depende de la CPU y de su carga de
comunicación. Lo que sí se traslada tal cual es **cuántas** peticiones se
hacen, y que la subscription ya no se recrea.

## Probarlo sin PLC

```bash
# Un S7-1500 simulado con 5.500 variables (otra terminal, venv activo)
python tools/plc_simulado.py
#   Configuración → Conexión PLC → Agregar → Siemens → opc.tcp://127.0.0.1:48400

# La batería de comprobaciones (levanta su propio PLC simulado; unos 4 min)
python tools/probar_plc_grande.py
```

`plc_simulado.py --help` enseña los mandos: número de variables, lo que
tarda cada petición, el tope de items, cuántas señales se mueven solas y
los límites para probar servidores difíciles.
