# Alarmas

Cómo se configura una alarma, qué pasa cuando salta y dónde la ve el operador.

---

## 1. Las dos tablas

Es lo primero que hay que tener claro, porque todo lo demás sale de aquí.

| Tabla | Qué guarda | Quién la escribe |
|---|---|---|
| `alarmas_def` | La **regla**: qué vigilar. *«Si `DB1.temp` pasa de 80, es un Error y dice “Temperatura alta”»* | Una persona, desde el editor |
| `alarmas` | El **evento**: qué pasó. *«El 7/9 a las 14:32 saltó con 83.4; Ana la reconoció a las 14:35»* | El motor, nunca una persona |

Una regla se escribe una vez y no cambia en meses. Los eventos crecen sin parar.

Meterlo todo en una tabla obligaría a repetir el texto y la clase en cada evento, y haría imposible responder *«¿qué alarmas tengo configuradas?»* sin que hayan saltado al menos una vez. Es la misma separación que hacen TIA Portal y WinCC, por el mismo motivo.

---

## 2. Configurar una alarma

**Diseñador → Alarmas.** Las columnas:

| Columna | Para qué |
|---|---|
| **ID** | El número de la alarma. Lo da la base de datos y no cambia: es el que luego se ve en el runtime cuando salta |
| **Name** | Nombre corto. Solo para reconocerla en la lista |
| **Alarm text** | Lo que ve el operador cuando salta. Es lo que importa |
| **Alarm class** | `Critical` · `Error` · `Warning` · `Maintenance` · `Information` |
| **Trigger tag** | **La variable del PLC.** Se elige de la lista |
| **Condición** | Cómo se evalúa: un bit (activo o inactivo), o una comparación contra un límite |
| **Banda** | Histéresis. Solo en analógicas |
| **Reset al reconocer** | Opcional. La variable del PLC en la que se escribe cuando alguien **reconoce** esta alarma: es lo que desenclava la falla en la máquina. Debajo del tag se elige **qué** se escribe (pulso, poner a 1, poner a 0 o invertir) y, si es un entero, en qué **bits**. Ver más abajo |
| **On** | Silenciarla sin eliminarla |
| *(acciones)* | Duplicar y **eliminar** (el tachito). Siempre a la vista, pegadas al borde derecho |

### El Trigger tag

El desplegable trae **las variables reales de todos los PLCs conectados**, descubiertas por browse OPC UA. Cada línea muestra el nombre del tag, el PLC y el Data Block (o el POU en Rexroth), y **el último valor recibido** — que es lo que confirma que es el tag correcto cuando hay varios con nombres parecidos.

Se guarda en formato `plc_id|tag`, el mismo que usan el WebSocket y el historizador. Con dos PLCs, cada uno con un `Temperatura`, no hay ambigüedad posible.

**También se puede teclear a mano.** La lista solo existe tras un browse correcto, y configurar alarmas desde la oficina con la máquina apagada tiene que ser posible. Si el tag que escribes no está entre los descubiertos, el campo te lo dice sin tratarlo como un error.

> **El fallo silencioso de esta pantalla.** Una alarma sin Trigger tag se ve **exactamente igual** que una que funciona: tiene nombre, texto y clase. El motor la ignora por completo. El pie de la tabla cuenta cuántas hay en ese estado (el dato también está en `GET /alarmas/estado`, `reglas_sin_tag`). Lo mismo con una comparación a la que aún no se le ha puesto límite: su celda se marca en ámbar y el pie la cuenta.

### La condición

Ocho opciones, en este orden. La primera es la de arranque: una alarma nueva nace en `Bit activo`.

| Condición | Salta cuando… |
|---|---|
| `Bit activo (TRUE / 1)` | el bit está a 1. La discreta de TIA |
| `Bit inactivo (FALSE / 0)` | el bit está a 0. La alarma de *«falta la señal»*: el permisivo que se cae, la marcha que no llega |
| `Mayor que` · `Mayor o igual` · `Menor que` · `Menor o igual` · `Igual a` · `Distinto de` | el valor cumple la comparación contra el **límite** |

**Lo que se ofrece depende del tipo del Trigger tag:**

| El tag es… | Condiciones | ¿Se elige el bit? |
|---|---|---|
| **Bool** | Solo `Bit activo` y `Bit inactivo` | No: un Bool es un solo bit. La casilla sale deshabilitada |
| **Entero** (Int, DInt, Word…) | Las ocho | Sí, pero solo con `Bit activo` / `Bit inactivo`. Con una comparación, en su lugar va el límite |
| **Decimal** (Real, LReal) | Solo las seis comparaciones | No: un decimal no tiene bits |
| *No se sabe* (tag escrito a mano, PLC apagado) | Las ocho | Sí |

Al **elegir el tag de la lista**, si la condición que había no existe para su tipo, pasa sola a la primera que sí se ofrece (`Mayor que` al poner un decimal, `Bit activo` al poner un Bool). Mientras se **teclea** el tag no se toca nada: si al terminar la condición no encaja con el tipo, la celda se marca en ámbar para que se corrija a mano.

Cambiar la condición es **un** cambio: el límite de una comparación se escribe después, en su celda. Mientras falte, la alarma no se evalúa.

### El reset al reconocer

En muchas máquinas una falla **se queda enclavada**: aunque la causa desaparezca, el equipo no vuelve a arrancar hasta que alguien pulsa *reset*. Reconocer la alarma en la pantalla y, aparte, ir a resetear la máquina son dos gestos para una sola intención.

Con un tag en la columna **Reset al reconocer**, reconocer la alarma hace las dos cosas:

1. El servidor **escribe en ese tag** lo que la alarma tenga elegido (ver *Qué se escribe*, justo debajo). De fábrica es un **pulso**: lo pone a `1` (o `true`) y, pasado un segundo, lo devuelve a `0`, el mismo gesto que un pulsador de reset.
2. Solo si la escritura salió bien, la alarma queda reconocida.

Es el equivalente a la *HMI acknowledgment tag* de TIA Portal, con el pulso hecho por el servidor para que el programa del PLC no tenga que bajar el bit.

**Cómo se configura.** En la celda se elige el tag igual que el Trigger tag. Sirven los `Bool` y los enteros. Varias alarmas pueden compartir el mismo tag —es lo normal: un reset general por máquina o por línea—, y para eso está **«En bloque»**, en la cabecera de la columna: pone (o quita) el mismo tag, con la misma acción y los mismos bits, en todas las alarmas que haya en la lista en ese momento, así que primero se filtra con el buscador y después se aplica.

**Lo que nace por defecto (desde la 1.7.1).** En la barra de arriba de Alarmas hay dos desplegables pequeños:

- **Condición por defecto**: la condición con la que nace una alarma al pulsar **«Agregar alarma»**. De fábrica es «Bit activo»; quien va a configurar una tanda de alarmas de «falta la señal» la pone una vez en «Bit inactivo» y cada alarma nueva ya sale así. Con una comparación («Mayor que»…) la alarma nace **sin límite**, marcada en ámbar hasta que se le escribe.
- **Reset por defecto**: lo que se escribe al reconocer (Pulso, Poner a 1, Poner a 0 o Invertir) cuando a una alarma **que no tenía** tag de reset se le pone uno, eligiéndolo de la lista o escribiéndolo. De fábrica es «Pulso». La barra «En bloque» también se abre con esa acción ya elegida.

Ninguna de las dos **cambia nada de lo que ya existe**: ni la condición de las alarmas ya creadas, ni la acción de los resets ya puestos (cambiarle el tag a un reset que ya estaba conserva su acción). Duplicar una alarma copia la condición de la original, no la de por defecto. Las dos elecciones se recuerdan **en el equipo** donde se eligen (como la base de datos elegida para las alarmas) y viajan en la copia de seguridad; no son parte de la regla ni se guardan en la base.

**Escribirlo a mano.** También se puede teclear, con el PLC apagado o sin haber descubierto todavía sus variables. La forma es `<plc>|<tag>`: el PLC delante, una barra vertical y el nombre del tag (`PLC_1|DB_Alarmas.Reset_L3`). Lo que se teclea **no se guarda mientras se escribe**: se guarda al **elegir de la lista**, al pulsar **Enter** o al **salir de la casilla**. Lo que se escribe sin el PLC delante sirve para buscar en la lista (`reset_l3`), pero no es un tag: si se sale así, la casilla se marca en rojo, dice qué falta y **conserva lo escrito** para terminarlo; la alarma se queda mientras tanto con el reset que tenía. Con la casilla vacía, al salir se quita el reset.

Hasta la 1.7.0 la casilla mandaba al servidor lo que hubiera escrito cada vez que se paraba de teclear más de medio segundo. Un tag a medias se rechazaba («No se pudo guardar»), la pantalla volvía a leer todas las alarmas —la lista desaparecía un momento— y la casilla volvía a lo guardado: no había forma de terminar de escribir el tag. Desde la 1.7.1, además, un guardado que el servidor rechaza **ya no esconde la lista**: solo la fila rechazada vuelve a lo que hay guardado, el aviso dice de qué alarma era, y los cambios de las demás filas se guardan igual.

#### Qué se escribe: pulso, poner a 1, poner a 0 o invertir (desde la 1.7.0)

En cuanto la celda tiene un tag aparece debajo un desplegable con la **acción**:

| Acción | Qué hace al reconocer |
|---|---|
| **Pulso** | Pone el tag a `1` y, pasado un segundo, lo devuelve a `0`. Es lo de siempre, y lo que hacen las alarmas que ya estaban configuradas antes de la 1.7.0: al actualizar no cambia nada en ellas |
| **Poner a 1** | Lo deja a `1` y no lo baja. Para cuando es el programa del PLC quien lo baja |
| **Poner a 0** | Lo deja a `0` |
| **Invertir** | Lee lo que vale y escribe lo contrario |

**Cuándo hace falta «Poner a 0».** Cuando el reset es **el mismo tag de la alarma**: un bit que el PLC (o alguien forzándolo) pone a `1` y que hay que bajar para darla por atendida. Con «Pulso», el `1` del pulso vuelve a disparar la alarma que se acaba de reconocer, y aparece otra vez. Con «Poner a 0» el bit baja y la alarma no vuelve.

#### Los bits de un entero (la máscara)

Si el tag es un **entero** (`Int`, `Word`, `DInt`, `DWord`…), al lado de la acción aparece la casilla **Bits**. Vacía («todos») el entero se trata como un todo: se escribe `1`, `0`, o —al invertir— `0` si valía algo y `1` si valía `0`. Con bits puestos, la acción toca **solo esos bits** y deja los demás como estén:

| Acción | Con los bits `0` y `2` marcados, sobre un `Word` que vale `16#00F0` |
|---|---|
| Poner a 1 | queda `16#00F5` |
| Poner a 0 | (desde `16#00F5`) queda `16#00F0` |
| Invertir | queda `16#00F5`, y a la siguiente vuelve a `16#00F0` |
| Pulso | sube esos bits (`16#00F5`) y al segundo los baja (`16#00F0`) |

En la casilla se escribe de cualquiera de estas formas, y al salir se queda como lista de bits (el valor en hexadecimal sale al pasar el ratón por encima):

| Se escribe | Qué es |
|---|---|
| `0, 3, 5-7` | Posiciones de bit, contando desde el `0` (el de menos peso). Valen rangos (`5-7`) |
| `15` | Un número solo es **una posición de bit** (el bit 15), no un valor |
| `16#00E9` o `0x00E9` | El valor de la máscara en hexadecimal |
| `2#1110_1001` | El valor en binario |

Lo que no se entiende, o no cabe en el tag (el bit 16 en un `Word`, que tiene del 0 al 15), no se guarda: la casilla se pone en rojo y dice por qué.

**Límites de la máscara, para que no sorprendan:**

- Es **solo para enteros**. En un `Bool` no hay bits que elegir, y en un decimal tampoco: si una alarma tiene bits puestos y su tag no es un entero, el reset se rechaza y la alarma **no** se reconoce, con el motivo a la vista.
- El servidor **lee el entero, cambia los bits y lo escribe**. Son tres pasos, no uno: si el programa del PLC cambia **otro** bit de ese mismo entero justo en ese hueco, ese cambio se pierde. Y el hueco puede llegar a una décima de segundo: el servidor OPC UA de un S7-1500 contesta las lecturas con una copia que refresca cada 100 ms de fábrica. OPC UA no tiene escritura de un bit suelto de un entero. Para un reset que comparte palabra con bits que el PLC mueve muy seguido es mejor un `Bool` propio. Los resets que manda PSI Core sobre un mismo tag sí van de uno en uno: dos personas reconociendo a la vez no se pisan los bits.
- Si el tag tiene mínimo y máximo en **Configuración → Escritura**, se aplican al **valor entero completo** que resulta, no al bit.
- En un entero con signo (`Int`, `DInt`) el bit más alto es el de signo: marcarlo en un `Int` que vale `0` lo deja en `-32768`. Es el mismo bit; solo cambia cómo se lee el número.

**El tag tiene que estar habilitado para escritura.** El reset es una escritura en el PLC como cualquier otra: pasa por la lista de **Configuración → Escritura** y queda en el registro de actividad con el nombre de quien reconoció. Al elegir el tag de la lista se habilita solo; si se tecleó a mano, o lo puso alguien sin permiso para habilitarlo, la celda enseña un **escudo ámbar** que lo habilita con un clic.

**Quién puede.**

| Acción | Categoría |
|---|---|
| Poner, cambiar o quitar el tag de reset de una alarma | `Administradores` |
| Reconocer una alarma **con** reset | `Administradores` (la misma que para escribir en el PLC) |
| Reconocer una alarma sin reset | `Usuarios`, como siempre |

**Si el reset no se puede mandar, la alarma NO se reconoce**, y quien pulsó ve el motivo: el PLC está sin conexión, el tag no existe o no está habilitado, o su categoría no permite escribir. Una alarma que apareciera como reconocida con la máquina todavía enclavada sería peor que el aviso.

**Detalles que se han cuidado:**

- **«Reconocer todas»** manda cada reset **una** vez, aunque veinte alarmas compartan el mismo. «El mismo reset» es el mismo tag con la misma acción y los mismos bits: veinte alarmas que **invierten** el mismo bit lo invierten una vez, no veinte. Las alarmas cuyo reset falla se quedan pendientes y la respuesta dice cuántas y por qué; las demás se reconocen. Son **todas** las pendientes, por antiguas que sean (hasta la 1.6.3 solo llegaba a los últimos 500 eventos), y a las pantallas se les avisa una sola vez al terminar.
- Dos personas que reconocen a la vez no cortan el pulso a medias: el segundo reconocimiento lo **alarga**.
- Reconocer dos veces la misma alarma no manda un segundo reset.
- **La última orden manda.** Si un tag está en mitad de un pulso y otra alarma lo pone a 1, a 0 o lo invierte (los mismos bits), el `0` que quedaba pendiente del pulso ya no se manda.
- Si el servicio se detiene con un pulso a medias, el bit se baja antes de salir.
- La duración del pulso se cambia con `PLC_ALARMAS_PULSO_RESET_MS` (1000 por defecto). Con `0` el bit se queda a `1` y es el programa del PLC quien lo baja. Solo cuenta para la acción «Pulso».
- **Un reset en un tag entero ya sale.** Hasta la 1.6 el servidor mandaba un booleano, que un tag entero rechaza: la alarma no se podía reconocer. Desde la 1.7.0 se escribe el número (`1` y `0`) en el tipo del tag.

En la base es la columna `alarmas_def.tag_reconocimiento`, que ya existía (`NULL` = sin reset); **no hay columnas nuevas**, así que al actualizar no hace falta tocar el esquema. La acción y los bits van detrás del tag:

```
plc_id|tag                                   pulso (lo de antes, tal cual)
plc_id|tag|accion=poner_0                    poner_1, poner_0 o invertir
plc_id|tag|mascara=0x0005                    pulso sobre los bits 0 y 2
plc_id|tag|accion=invertir|mascara=0x8000    la máscara, en hexadecimal
```

Una acción o una máscara que no se entienden no se guardan (`400`). Si aun así la columna tuviera algo ilegible —escrito a mano en la base—, esa alarma no se puede reconocer hasta corregirla en el editor, y lo dice: reconocerla sin mandar el reset que alguien quiso configurar sería peor. Viaja con «Exportar proyecto», como el resto de la regla.

### Eliminar y restaurar

El tachito **no borra** la alarma: la manda a la tabla **«Alarmas eliminadas»**, debajo de la principal.

- El motor deja de vigilarla al momento. Si tenía una alarma **activa**, ese evento se cierra (normalizado), porque ya nadie iba a normalizarlo; sigue pendiente de reconocer si nadie lo había visto.
- **Restaurar** la devuelve a la tabla tal como estaba: mismo ID, mismo tag, misma condición.
- Los eventos que ya provocó conservan su número de alarma.
- **Borrar para siempre** se hace desde esa tabla y pide confirmación. Ahí sí se va la fila: sus eventos siguen en el histórico, pero sin número de alarma.

En la base es una fecha, `alarmas_def.eliminado_en` (`NULL` = en uso). «Exportar proyecto» no se lleva las eliminadas; «Migrar datos de la base» sí, y llegan eliminadas.

**Una base creada antes de que existiera esa columna** la recibe sola: al importar un proyecto, o la primera vez que se elimina una alarma. Solo hay un caso en que no puede ser «sola», y es el más habitual en planta: el usuario con el que el HMI se conecta a la base —el que crea el asistente— puede leer y escribir filas pero **no cambiar la estructura**, a propósito. Entonces:

1. Si es SQL Server y el servidor corre en el mismo equipo con Windows, se añade con la **cuenta de Windows del servidor**, sin pedir nada. Es la misma con la que el asistente suele crear la base.
2. Si eso no basta, el aviso ofrece **«Añadir la columna ahora»**: pide una cuenta de administrador de la base (`sa`, `postgres`, `root`…), la usa para añadir lo que falta y **no la guarda**. La alarma que se quería eliminar va a la papelera a continuación.
3. La sentencia SQL sigue a la vista, para quien prefiera ejecutarla a mano.

Lo mismo está en Configuración → Bases de datos → «Poner al día». Solo se añade: no se borra ni se cambia nada, y el usuario del HMI sigue sin permisos de estructura.

Hace falta categoría `Administradores`, igual que para borrar.

### La banda muerta

Con `Mayor que 80` y banda `2`:

```
    dispara al pasar de ......... 80
    NO se normaliza hasta bajar de 78
```

**Solo se aplica para apagar, nunca para disparar.** Es histéresis, no tolerancia: aplicarla también al disparar retrasaría la alarma hasta 82, que es lo contrario de lo que se quiere.

Sin banda muerta, un valor oscilando entre 79.9 y 80.1 genera **cientos de eventos por minuto** y llena el histórico de ruido hasta hacerlo inútil. Si el tag es una medida analógica ruidosa, pon banda.

---

## 3. Qué pasa cuando salta

El motor vive **en el backend**, en el mismo proceso que ya recibe los valores de los PLCs. Se cuelga del flujo existente (`ConnectionManager.registrar_observador`): no abre una segunda sesión OPC UA ni añade una sola lectura al autómata.

```
  PLC ──OPC UA──► backend ──┬──► historizador   (guarda la curva)
                            ├──► motor alarmas  (compara con las reglas)
                            └──► WebSocket      (los navegadores)
                                     │
      cuando una regla se cumple:    │
        1. INSERT en `alarmas`       │
        2. broadcast ────────────────┘──► widget + ventana, sin recargar
```

### Por qué en el backend y no en el navegador

Evaluar en el frontend habría sido mucho más corto: los valores ya llegan allí. Y habría estado mal, en orden de gravedad:

1. **Una alarma que solo salta cuando alguien mira no es una alarma.** El turno de noche cierra el navegador y el reactor se calienta sin que quede constancia.
2. **Con tres PCs abiertos, los tres escribirían el mismo evento.** El histórico tendría cada alarma por triplicado y *«¿cuántas veces saltó?»* dejaría de tener respuesta.
3. El reloj del evento sería el del PC del operador, no el del servidor.

### Flancos

El evento se crea en el **flanco**, no mientras la condición se cumple. Un valor que lleva media hora por encima del límite genera **un** evento, no uno cada 100 ms.

### Reinicio del servicio

Al arrancar, el motor relee los eventos que quedaron **abiertos** y los adopta. Sin eso, reiniciar con una alarma activa dejaría el evento anterior colgado para siempre y crearía uno nuevo al primer valor.

---

## 4. Dónde la ve el operador

### Ya no hay franja arriba

Hubo una franja roja que aparecía sobre cualquier pantalla al saltar una alarma y **empujaba** el contenido hacia abajo. En planta pidieron quitarla (observaciones de diciembre de 2026): movía el sinóptico justo en el momento en que el operador lo estaba mirando.

Las alarmas se ven en dos sitios: el **widget de Alarmas** de la propia pantalla y la **ventana de Alarmas** que abre su botón «Ver todas».

> **Consecuencia para quien diseña.** Una pantalla **sin** widget de Alarmas ya no enseña ningún aviso cuando salta una. Si el operador pasa tiempo en una sección, esa sección —o el marco común a todas— tiene que llevar el widget.

### El widget de alarmas

En la paleta del Diseñador, **Datos → Alarmas**. Es la lista de pendientes *dentro* de la pantalla del HMI, filtrable por gravedad, por área y por texto del tag.

Cada fila enseña, en este orden: **símbolo e ID** de la alarma · **fecha** · **hora** · **mensaje** · **usuario** (quién la reconoció) · y la columna **Acción**, con el **✓** para reconocerla. Con menos de 440 px de ancho las columnas no caben y cada alarma pasa a dos líneas, con los mismos datos. Qué columnas salen se elige en el panel del widget.

**Separación entre columnas** (en el panel del widget): *Compacta*, *Normal* o *Amplia*. La tabla le da al mensaje todo lo que sobra, así que en un widget ancho las demás columnas quedaban pegadas a la izquierda; con *Normal* —el valor por defecto, también para los widgets que ya estaban colocados— se abren solas según el ancho. Por debajo de 500 px no cambia nada, y la columna de reconocer va sin título: ahí el sitio es del mensaje.

En la cabecera, el botón **«Ver todas»** abre la **ventana de Alarmas** encima del proceso, sin salir de la pantalla. Reconocer y «Ver todas» solo actúan en la vista previa, no en el lienzo del Diseñador.

**«Ver todas» no se puede tapar con un adorno.** En el lienzo cada widget ocupa su caja entera, también donde no pinta nada, y el que está encima se queda con el clic: un panel decorativo cuya caja pisaba la esquina del widget dejaba el botón sin respuesta en esas pantallas, aunque se viera perfectamente. Ahora un widget importado que es **solo dibujo** deja pasar el puntero mientras pise al widget de Alarmas. Es solo dibujo si su CSS apaga `pointer-events` y no lo enciende en ningún sitio, no trae botones, campos ni un script que escuche al operador, y no tiene acción configurada. Un widget con mandos (un botón, un campo) colocado encima conserva su clic, como siempre: si es ese el que estorba, se recoloca o se trae el de Alarmas al frente. La regla vive en `frontend/src/components/hmi/puntero.ts`.

### La ventana de Alarmas

Es lo que abre «Ver todas»: una ventana **encima** del sinóptico, como el *Alarm Summary* del SCADA anterior. El proceso sigue debajo, en la misma sección, y al cerrarla se está donde se estaba.

- Se **cierra** con la **X** roja de su esquina (grande, para acertarle con el dedo) o pulsando fuera de ella. `Esc` no la cierra: en pantalla completa esa tecla ya es la que sale de pantalla completa.
- Se **mueve** arrastrándola por la barra del título, para ver lo que tapa.
- Los botones de la barra (**Actualizar**, **Reconocer todas**) y las pestañas siguen ahí.

Lo mismo existe como página, en `/alarmas`, para llegar desde el menú principal; ahí lleva una flecha de volver en vez de la X. Las dos enseñan exactamente lo mismo (`PanelAlarmas`).

Dos pestañas:

- **Pendientes** — la lista de trabajo, la más reciente primero (desde la 1.6.3; antes iba por gravedad y, dentro de cada una, la más antigua arriba). La clase y el color de cada fila siguen diciendo cuál es grave. Salen **todas las que están sin reconocer, por antiguas que sean** (desde la 1.6.4; antes solo se miraban los últimos 200 eventos, y una alarma sin reconocer con más de 200 eventos por delante dejaba de verse y de contarse). El número de la pestaña y el de «Reconocer todas» son el total de verdad. Con muchas pendientes la tabla pinta las 500 más recientes y, debajo, un botón **Mostrar más antiguas** trae las siguientes; así la pantalla no se vuelve lenta.
- **Histórico** — todo, con filtros por clase y estado.

Las dos con las mismas columnas:

| Clase | ID | Fecha y hora | Mensaje | Tag y valor | Situación | Usuario | Acción / Reconocida |
|---|---|---|---|---|---|---|---|

- **ID** es el número de la **alarma** (el de la tabla de configuración), no el del evento: la misma alarma lleva el mismo número cada vez que salta.
- **Usuario** es quién la reconoció. En *Pendientes* va vacío por definición —pendiente es que nadie la ha reconocido—; en el *Histórico* aparece el nombre.
- La última columna es lo único que cambia: el botón **Reconocer** en Pendientes, y **cuándo** se reconoció en el Histórico.

Arriba, el **diagnóstico del motor**: reglas activas, tags vigilados, disparadas ahora y eventos escritos.

En la página, la **flecha de volver** devuelve a la pantalla desde la que se entró, no al menú.

### Reconocer

Deja constancia de que alguien la vio. Queda firmado con el nombre de la sesión — el `usuario_id` lo pone el servidor desde el token, nunca el cliente.

Hace falta categoría `Usuarios` o superior. Consultar no pide nada: en una planta, el estado de las alarmas es lo primero que cualquiera tiene que poder ver.

Si la alarma tiene **tag de reset**, reconocerla escribe además en la máquina (el pulso, o lo que la alarma tenga elegido), y entonces hace falta la categoría que permite escribir en el PLC. Ver *El reset al reconocer*, en el apartado 2. Cuando el reconocimiento se rechaza, el widget y la ventana dicen por qué.

---

## 5. «Pendiente» no es «sigue activa»

Es la parte que más se equivoca la gente, y la que más importa.

> **Una alarma que se normaliza sola NO desaparece.**

Si la temperatura sube, dispara y baja mientras nadie mira, el evento se normaliza **pero sigue pendiente** hasta que alguien lo reconozca. En la lista aparece como **«Normalizada»**.

El motivo se ve pensando en el turno siguiente: si las alarmas transitorias se borraran solas, la información de que hubo un problema se perdería **justo en el caso en que nadie lo vio** — que es precisamente cuando hace falta.

Por eso el filtro es `ts_reconocimiento IS NULL` y no `estado != 'normalizada'`. La columna `estado` guarda la última transición, que es otra pregunta:

| Situación | `estado` | `ts_normalizacion` | `ts_reconocimiento` | ¿Pendiente? |
|---|---|---|---|---|
| Saltó y sigue | `activa` | — | — | **Sí** |
| Sigue, pero la vieron | `activa` | — | ✓ | No |
| Se arregló sola, nadie la vio | `normalizada` | ✓ | — | **Sí** ← |
| Cerrada del todo | `reconocida` | ✓ | ✓ | No |

---

## 6. Probarlo

### Sin PLC

```bash
python tools/probar_alarmas.py
```

Más de cien comprobaciones contra una SQLite real: flancos, banda muerta, pendientes y su orden (la más reciente primero), que una pendiente antigua siga saliendo con cientos de eventos más nuevos encima (y que «reconocer todas» llegue hasta ella), reinicio sin duplicar y recarga sin cerrar en falso; cambiar la condición campo a campo, `Bit inactivo`, la papelera (eliminar, restaurar, una base antigua sin la columna), silenciar con la alarma activa y el nombre de quien reconoce; y el **reset al reconocer** contra un PLC de mentira (el pulso sube y baja, un pulso por tag en «reconocer todas», sin permiso o sin PLC la alarma se queda pendiente, reconocer dos veces no repite el pulso; y desde la 1.7.0 poner a 1, poner a 0, invertir y la máscara de bits). No toca tu configuración.

```bash
python tools/probar_reset.py          # las cuentas: qué valor se escribe, tipo por tipo
node tools/probar_reset_vista.mjs     # el editor: cómo se guarda y cómo se lee la casilla «Bits»
node tools/probar_reset_teclear.mjs   # el editor en un Chrome sin ventana: teclear el tag de reset a mano
python tools/probar_reset_plc.py      # de punta a punta: el servidor, una SQLite y el PLC simulado
```

La última arranca el servidor de verdad y `tools/plc_simulado.py`, reconoce cada alarma por la API y mira lo que quedó escrito **en el PLC simulado**: el caso del reset sobre el propio tag de la alarma (con «Pulso» vuelve a saltar; con «Poner a 0», no), poner a 1, invertir, el pulso en un entero, la máscara (también en el bit de signo, y sin pisar un bit que el PLC cambia durante el pulso), lo que se rechaza y «reconocer todas». Un PLC de verdad no lo sustituye.

### Con PLC

1. **Diseñador → Alarmas → Agregar alarma.**
2. Elige un `Bool` cualquiera en **Trigger tag** (el desplegable muestra su valor actual).
3. Deja la condición en `Bit activo (TRUE / 1)`.
4. Fuerza ese bit a `true` desde el PLC.

Debe aparecer en el **widget de Alarmas** de la pantalla (y en la ventana de «Ver todas») **en menos de un segundo**, en todos los puestos abiertos a la vez.

Para probar el reset: pon en **Reset al reconocer** un `Bool` que puedas ver desde el PLC, reconoce la alarma y mira cómo ese bit sube a `1` y vuelve a `0` al cabo de un segundo. Cambia la acción a «Poner a 0», «Poner a 1» o «Invertir» y repite. Para la máscara, usa un `Word` o un `Int`, marca un par de bits y mira en una tabla de observación que los demás no se mueven.

### Si no salta

Mira primero el pie del editor de alarmas: avisa de las que no tienen Trigger tag y de las comparaciones sin límite, que no se evalúan nunca.

Después, el diagnóstico del motor. En la ventana de Alarmas están los cuatro datos de operación; el resto se pide con `GET /alarmas/estado`:

| Dato | Qué significa si está mal |
|---|---|
| `valores_evaluados` **= 0** | No llega nada del PLC. El problema es la conexión, no la alarma |
| `reglas_sin_tag` **> 0** | Alguna regla no tiene Trigger tag. No se evalúa nunca |
| `Tags vigilados` **= 0** | Ninguna regla activa tiene tag |
| `Último error` | Falla la escritura en la base de datos |
| `reglas_con_reset` / `resets_enviados` | Cuántas alarmas tienen tag de reset y cuántos resets se han mandado desde que arrancó el servicio |

Si todo eso está bien y sigue sin saltar, casi siempre es el **bit de disparo**: la palabra de estado sí cambia, pero el bit que vigilas no es el que se activa.

---

## 7. Ajustes

| Variable | Por defecto | Para qué |
|---|---|---|
| `PLC_ALARMAS_ENABLED` | `true` | `false` silencia la evaluación **sin borrar ninguna regla** |
| `PLC_ALARMAS_DB_ID` | *(la de por defecto)* | Si las alarmas van en otra base que el histórico |
| `PLC_ALARMAS_PULSO_RESET_MS` | `1000` | Cuánto dura el pulso del reset al reconocer (solo la acción «Pulso»). `0` = el bit se queda a 1 y lo baja el PLC |

Al guardar en el editor se llama a `POST /alarmas/recargar`, así que un cambio se aplica al momento. El motor además relee las reglas cada minuto por si alguien las cambió desde SSMS o desde otra instancia. Recargar **conserva el estado**: editar el texto de una alarma no cierra las que están activas.

---

## 8. Endpoints

| | |
|---|---|
| `GET /alarmas/pendientes` | Lo que hay que atender, la más reciente primero: todas las que están sin reconocer. `peor` trae aparte la más grave |
| `GET /alarmas/historico` | Todo, con filtros |
| `GET /alarmas/estado` | Diagnóstico del motor |
| `POST /alarmas/{id}/reconocer` | Darse por enterado — `Usuarios`. Si la alarma tiene tag de reset escribe antes en el PLC: `403` si la categoría no permite escribir, `409` si el reset no se pudo mandar o está mal configurado (y la alarma sigue pendiente). La respuesta trae `reset: {tag, accion}`, con `mascara` si la tiene y `pulso_ms` si es un pulso |
| `POST /alarmas/reconocer-todas` | En bloque, tras una parada — `Usuarios`. Responde `reconocidas`, `sin_reconocer` y, si alguna se quedó pendiente, `motivos` |
| `POST /alarmas/recargar` | Releer las reglas — `Administradores` |
| `POST /alarmas/definiciones/{id}/eliminar` | Mandar una regla a la papelera — `Administradores` |
| `POST /alarmas/definiciones/{id}/restaurar` | Sacarla de la papelera — `Administradores` |

`/pendientes` y `/historico` devuelven en cada evento `alarma_def_id` (el número de la alarma) y `usuario` (el **nombre** de quien la reconoció, además de su `usuario_id`).

`/pendientes` devuelve además `total` (cuántas hay sin reconocer en la base), `por_severidad` y `peor`, los tres calculados sobre **todas** las pendientes. La lista lleva como mucho las 5000 más recientes (o las que diga `?limite=`); si hay más, `truncado` es `true` y faltan las más antiguas, pero `total`, `por_severidad` y `peor` las siguen contando. Con `?limite=1` se obtiene el número sin traer la lista, que es lo que hace la tarjeta de Alarmas del menú.

Por WebSocket llegan `alarma.activada`, `alarma.normalizada` y `alarma.reconocida`, con el evento **completo** — no un «algo cambió, vuelve a preguntar». Con veinte alarmas saltando a la vez y veinte clientes, eso serían cuatrocientas consultas contra la base en un segundo. La excepción es «reconocer todas»: manda **un** `alarma.reconocida` al terminar, con `todas: true` y `cuantas`, en vez de uno por alarma.

---

## 9. Lo que todavía no hace

- **Alarmas de comunicación** (*«se perdió el PLC»*). La tabla las contempla (`tipo='comunicacion'`); el sitio natural es `PlcManager`, no el motor.
- **Reconocimiento DESDE el PLC.** Lo que hay es el camino contrario: reconocer en la pantalla escribe en el PLC (`tag_reconocimiento`). Que un pulsador físico de la máquina reconozca la alarma en el HMI no está hecho; `bit_reconocimiento` sigue sin usarse.
- **Retardo de activación** — un valor que cruza el límite medio segundo. La banda muerta cubre la oscilación, que es el caso frecuente; un retardo temporal es otra cosa y no hay columna para él.
- **Agrupación por áreas.** La columna `area` existe y se guarda, pero no hay dónde editarla.

---

## 10. Ficheros

| | |
|---|---|
| `app/core/alarm_engine.py` | El motor: evaluación, flancos, eventos, difusión |
| `app/api/alarm_routes.py` | Los endpoints |
| `frontend/src/components/alarms/AlarmsEditor.tsx` | Configurar las reglas |
| `frontend/src/components/alarms/PanelAlarmas.tsx` | Pendientes e histórico: el contenido común a la ventana y a la página |
| `frontend/src/components/alarms/VentanaAlarmas.tsx` · `estadoVentanaAlarmas.ts` | La ventana del runtime y quién la abre |
| `frontend/src/components/ui/Ventana.tsx` | La X roja y el arrastre, compartidos con los faceplates |
| `frontend/src/components/hmi/custom/alarmas/Alarmas.tsx` | El widget de alarmas del lienzo |
| `frontend/src/components/hmi/puntero.ts` | Quién se queda con el clic cuando un adorno pisa al widget |
| `frontend/src/pages/Alarmas.tsx` | La página `/alarmas` |
| `frontend/src/services/alarmasApi.ts` | Las reglas |
| `frontend/src/services/alarmasRuntimeApi.ts` | Los eventos |
| `tools/probar_alarmas.py` | La prueba |
