# Proyectos y pantallas

## Qué cambió

Antes una instalación era **un solo HMI** con varias pantallas: la barra de
pestañas del Diseñador las enseñaba todas juntas, y para montar un segundo HMI
había que mezclar sus pantallas con las del primero.

Ahora hay dos niveles:

```
Proyecto "Planta Norte"        Proyecto "Línea 2"
├── Pantalla 1                 ├── Pantalla 1     <- vuelve a empezar por 1
├── Pantalla 2                 └── Pantalla 2
└── Pantalla 3
```

Cada proyecto tiene sus pantallas, su numeración empezando por 1 y su propia
memoria de "dónde estabas". Se cambia de proyecto con el selector de la
cabecera del Diseñador, junto al título.

## Qué NO se separa, y por qué

**Flujos, alarmas y recetas siguen siendo comunes.** No cuelgan del diseño sino
de los tags del PLC: la alarma "temperatura alta" es la misma mire quien la
mire, y duplicarla por proyecto multiplicaría las reglas que evalúa el motor
sin que nadie lo haya pedido. Si algún día hace falta separarlas, el sitio es
la tabla de cada una, no este nivel.

## El lío de nombres, dicho de frente

Cuando solo había un nivel, a cada **pantalla** se la llamó "proyecto". De ahí
vienen `project_id`, `datos/proyectos/<id>.json`, el lock `designer:<id>` y el
evento `project.updated`. Renombrar todo aquello habría tocado el bloqueo de
edición, el WebSocket, la caché de cada navegador y los ficheros ya guardados
de la instalación, así que **la frontera se puso en la API**, que es lo que se
lee de verdad:

| Concepto | HTTP | Backend | Frontend |
|---|---|---|---|
| **Proyecto** (agrupa pantallas) | `/proyectos` | `app/db/proyecto_store.py`, `app/api/proyecto_routes.py` | `utils/proyectoStorage.ts`, `proyectoId` |
| **Pantalla** (un diseño) | `/pantallas` | `app/db/project_store.py`, `app/api/project_routes.py` | `utils/designStorage.ts`, `projectId` |

Dentro del código Python y TypeScript, `project_id` / `projectId` (en inglés)
significa siempre **pantalla**; `proyecto` / `proyectoId` significa siempre el
nivel de arriba.

> `/pantallas` **es** el antiguo `/proyectos`, renombrado. No hay alias: la
> instalación sirve backend y frontend juntos, y mantener dos nombres para lo
> mismo habría dejado el lío para siempre.

## API

```
GET    /proyectos              lista, con num_pantallas de cada uno
GET    /proyectos/{id}         el proyecto + la lista de sus pantallas
POST   /proyectos              crear (crea también su primera pantalla)  [Administradores]
PATCH  /proyectos/{id}         renombrar                                 [Administradores]
DELETE /proyectos/{id}         borrar CON TODAS SUS PANTALLAS            [Supervisor]
GET    /proyectos/{id}/exportar   el proyecto entero en un .json
POST   /proyectos/importar        crear uno desde ese .json                 [Administradores]

GET    /pantallas/{id}/exportar   la pantalla en un .json
POST   /pantallas/importar?proyecto=<id>   crearla en ese proyecto            [Administradores]

GET    /pantallas?proyecto=<id>   las de un proyecto (sin el filtro, todas)
POST   /pantallas                 {project_id, nombre, proyecto}
...el resto igual que antes, con /pantallas en vez de /proyectos
```

Los cambios se difunden por el mismo WebSocket que el resto:
`proyecto.updated` y `proyecto.removed`, con `proyecto_id`.

## Llevarse un proyecto a otro equipo

En el selector, cada proyecto tiene un botón de **exportar** (baja un `.json`
que se guarda donde uno quiera) y abajo hay **Importar**, que crea un proyecto
a partir de ese fichero.

### Qué viaja en el fichero

El proyecto, sus pantallas con todos sus widgets, y **la definición de los
widgets personalizados que use** (el HTML/CSS/JS de los `.zip` importados).
Sin lo último, abrir el proyecto en otro equipo dejaría cajas vacías donde
había un widget, sin ningún error que lo explicara: el diseño sabe que ahí va
un `custom:manometro`, pero ese equipo no tiene ni idea de qué es eso.

Viajan también, porque sin ellos el proyecto llega a medias: las variables
internas, los PLC con su catálogo (sin contraseñas), las carpetas de la barra,
las constantes de faceplate, los flujos y —en `datos_bd`— las **cuentas, las
reglas de alarma y las recetas** de la base, y en `permisos` los
[permisos del runtime](PERMISOS_RUNTIME.md). Todo ello entra **fusionando**:
lo que ya exista aquí con el mismo nombre se deja como está.

**No viajan** los valores del PLC, el histórico ni los eventos de alarma: son
de la instalación. Para mover una instalación entera está la copia de
seguridad de Configuración (`GET /sistema/datos/backup`).

Es un `.json` y no un `.zip` a propósito: se puede abrir con cualquier editor
para ver qué trae antes de meterlo en un equipo de planta, y se versiona en git
como cualquier otro fichero de texto.

```json
{
  "formato": "psicore.proyecto",
  "version": 1,
  "exportado_en": "2026-09-10T20:14:03Z",
  "proyecto":  { "proyecto_id": "linea_2", "nombre": "Línea 2" },
  "pantallas": [ { "project_id": "...", "nombre": "...", "canvas": {}, "widgets": [] } ],
  "widgets_personalizados": [ { "kind": "manometro", "html": "...", "css": "...", "js": "..." } ]
}
```

### Importar no sobrescribe NADA

Es la regla de la que cuelga todo lo demás. Importar siempre crea un proyecto
**nuevo**; reimportar el mismo fichero deja los dos, no pisa el primero.

* Si el `proyecto_id` del fichero está libre, se conserva; si no, el importado
  nace con sufijo (`linea_2_2`) y su nombre se marca como *(importado)* solo
  cuando choca con el de otro.
* Igual con los ids de las pantallas. **Y si alguno cambia, los enlaces entre
  pantallas se reescriben**: un Menú Lateral cuya sección apuntaba a
  `linea_2_detalle` pasa a apuntar a `linea_2_detalle_2`, es decir, a la copia
  del proyecto importado y no a la del original. Sin esto, importar dos veces
  dejaría el segundo proyecto navegando a las pantallas del primero, y ese
  fallo no da ningún error: simplemente se abre la pantalla equivocada.
* Los widgets personalizados que **ya existan** en el equipo se dejan como
  están. Reemplazarlos cambiaría el aspecto de otros proyectos que los usen.
* Si algo falla a mitad, se deshace lo creado. Mejor no importar que dejar
  medio proyecto.

Se conservan los ids originales siempre que se pueda porque eso hace que el
caso normal —llevar el proyecto a un equipo que no lo tiene— no toque
absolutamente nada: mismos ficheros, mismos enlaces.

### Las constantes de los faceplates

Una constante es de UN tipo de faceplate. En un equipo que ya tiene el
proyecto original, su id está ocupado por la constante del faceplate
original, así que la importada nace con un id nuevo y **los enlaces
`constante|<id>` de los widgets se reescriben**, estén donde estén: bajo
`variableId` o —que es donde más se usan— en los «tags de esta ventana» de la
acción «Abrir un faceplate» (`accion.params`) y del widget Faceplate
(`config.params`). Antes solo se reescribían los primeros, y los parámetros
del botón salían como `constante|k8d82d12075 (no disponible)`
(observaciones de planta, dic 2026).

En esos mismos mapas `params` se reescriben también los tags de un PLC que
cambió de id al importar, y de ahí se sacan las variables internas que hay
que llevarse. El fichero incluye además las constantes que usan sus widgets
aunque pertenezcan a un faceplate de otro proyecto.

### Las conexiones de los flujos

Las conexiones a base de datos viajan sin contraseña. Al importar:

* si aquí ya hay una conexión **que lleva a esa misma base** (mismo motor,
  servidor, puerto y base; da igual su `db_id` y el usuario), se usa esa:
  los grupos del historizador y las consultas del fichero apuntan a ella;
* si no, entra una nueva, desactivada y sin contraseña (`<db_id>_importada`
  cuando el id ya está ocupado por otra base).

Antes se miraba solo el `db_id`, y cada importación del mismo proyecto
dejaba una conexión más a la misma base (`local_importada`, `_2`… `_7`),
todas sin contraseña, con los grupos del historizador apuntando a una que no
conecta. Los grupos y consultas que una importación anterior dejó en una de
esas se pasan solos a la conexión que sí sirve, y el aviso lo dice.

`python tools/probar_importar_proyecto.py` comprueba las dos cosas.

### Las recetas de los widgets siguen siendo las suyas

Un widget enlazado a una receta —un «Campo de receta», «Nueva receta»,
«Guardar», «Cargar», «Aplicar todos», «Eliminar», el contador— guarda el
**número** de su receta y de su elemento (`receta: {id: 10}`,
`receta:10:50`). Las recetas viven en la base de datos, y al importar entran
renumeradas: la receta 10 de la mesa de diseño puede ser aquí la 1, y la 10 de
aquí, otra distinta.

Por eso, después de meter las recetas en la base, la importación **reescribe
los widgets** con los números que esas recetas y esos elementos tienen aquí.
Sin ese paso cada campo amanecía enlazado a la receta que casualmente tuviera
su número viejo: el proyecto se importaba «bien» y enseñaba otra receta.

* Se va **por id**, nunca por el nombre que guarda el widget: ese nombre es el
  del día que se eligió la receta, y si se renombró después es el viejo. De
  paso se pone al día.
* Reimportar no duplica nada: las recetas que ya están (mismo nombre) se
  reutilizan, y los widgets se enlazan a ellas.
* **Lo que no está en el proyecto no se cuela.** Si el fichero trae varias
  bases de datos (se exportan todas las dadas de alta), las recetas salen solo
  de la que usan los widgets; las de una base antigua que siga conectada en el
  equipo de origen no entran. Un widget que apuntaba a una receta borrada en
  origen queda **sin receta**, en vez de enlazado a otra.
* Las recetas entran **en la base con la que trabaja las recetas quien
  importa** (la elegida en la vista de Recetas de su navegador; se manda como
  `?db_recetas=`), que es donde las va a buscar y de donde las leen sus
  widgets. Antes iban siempre a la base principal: en un equipo con dos
  bases (la de SQL Server y la nueva de PostgreSQL) y la vista puesta en la
  segunda, el proyecto «se importaba» y en Recetas no aparecía nada nuevo.
  Las reglas de alarma y las cuentas siguen yendo a la principal.
* Una receta que ya está aquí **se pone al día**: la receta y sus elementos
  (tag, tipo, límites, orden) quedan como vienen en el proyecto **si los del
  proyecto se modificaron después** (`actualizado_en`). Es lo que hace que
  los tags asignados en la mesa de diseño lleguen aunque la receta ya
  existiera; y que importar un proyecto de hace un mes no deshaga lo que
  aquí se cambió ayer. Los registros y sus valores (lo que ajusta un
  operador) no se tocan desde un proyecto. El aviso de importar dice cuántos
  se actualizaron y cuántos se dejaron por ser distintos; para traer TODO lo
  del origen, valores incluidos, está «Migrar datos de la base» con
  «actualizar lo que ya existe» (ver `MIGRACION_DATOS.md`).
* Si una receta ya estaba aquí con elementos que el proyecto no trae, **no se
  tocan** (pueden tener valores guardados), pero el resumen de la importación
  los nombra para poder quitarlos en Recetas si son antiguos.

El resumen dice cuántos enlaces se reescribieron
(`recetas_enlazadas` en la respuesta). Con `python tools/probar_importar_recetas.py`
se comprueba todo esto contra una base de verdad.

### La base de datos se pone al día al importar

Si a la base de aquí le falta alguna tabla o columna del HMI —una base creada
con una versión anterior no tiene, por ejemplo, la columna de la papelera de
alarmas—, la importación la añade. Cuando el usuario con el que el HMI se
conecta no puede (solo lee y escribe filas, a propósito), se prueba con la
cuenta de Windows del servidor si es SQL Server en el mismo equipo; y si
tampoco, al terminar se abre **«Poner al día la base de datos»**, que la
añade con una cuenta de administrador que no se guarda. Ver
[`ALARMAS.md`](ALARMAS.md) → «Eliminar y restaurar».

### El catálogo de widgets se refresca en el acto

Los widgets personalizados que trae el fichero entran en el servidor durante la
importación, pero el lienzo y el panel de widgets los resuelven contra una
caché del navegador que **solo se llenaba al arrancar**. El resultado era
desconcertante: el servidor tenía el widget, el proyecto lo usaba, y en
pantalla salía una caja vacía hasta recargar la página — como si la
importación se hubiera dejado algo, cuando ya estaba todo guardado.

Ahora, al terminar de importar se vuelve a pedir el catálogo (`GET /widgets`) y
el almacén emite `hmi:widgets-personalizados`; el panel de widgets y el lienzo
lo escuchan y se repintan. Lo mismo vale para subir o borrar un `.zip`: antes
solo se enteraba el panel desde el que se hizo.

Si el proyecto usa un widget que **no venía en el fichero ni está en este
equipo**, se dice por su nombre al terminar. Eso pasa cuando el fichero se
exportó desde un equipo al que también le faltaba la definición: exportar no
puede llevarse lo que allí tampoco estaba.

### Rechazos, y por qué se leen

| Situación | Respuesta |
|---|---|
| No es un `.json` válido | Se detecta en el navegador, sin subir nada |
| `formato` distinto de `psicore.proyecto` | «Este fichero no es un proyecto exportado desde la aplicación» |
| `version` mayor que la del servidor | «Se exportó con una versión más nueva del programa. Actualiza este equipo» |
| Sin pantallas, o más de 200 | 400 con el motivo |

Lo de la versión importa: leer a medias un formato que no se entiende y crear
un proyecto incompleto es mucho peor que no importarlo.

## Llevarse UNA pantalla

Además del proyecto entero, cada pantalla se puede exportar por separado
(botones **Exportar** e **Importar** en la barra de pestañas). Sirve para
mover la sinóptica de un equipo a otro proyecto —o a otra instalación— sin
arrastrar el HMI completo.

Viaja lo mismo que en un proyecto, a su escala: la pantalla con sus widgets y
la definición de los widgets personalizados que use. Si borras la pantalla
**y** su widget personalizado y luego importas el fichero, vuelven los dos.

| | Proyecto | Pantalla |
|---|---|---|
| Fichero | `psicore.proyecto` | `psicore.pantalla` |
| Dónde | Selector de proyecto | Barra de pestañas |
| Crea | Un proyecto nuevo con sus pantallas | Una pantalla en el proyecto abierto |
| Enlaces entre pantallas | Se conservan (viajan todas) | Ver abajo |

### Los enlaces a las hermanas, que es lo único distinto

Una pantalla puede enlazar a otras del mismo proyecto desde su Menú Lateral.
Al llevarse **una sola**, esos destinos no van dentro del fichero, y hay tres
salidas posibles de las que solo una es aceptable:

* dejar el id tal cual → si en el equipo de destino existe una pantalla con ese
  id **de otro proyecto**, el Panel de Sección cargaría el diseño del HMI de al
  lado sin decir nada. Es el peor final: no falla, miente;
* borrarlo en silencio → el usuario pierde su intención sin enterarse;
* **borrarlo y decirlo**, que es lo que se hace. La sección se queda como una
  sección normal y el aviso dice cuántas se quedaron sin destino, para volver a
  elegirla en el Inspector.

Un enlace que **sí** apunta a una pantalla del proyecto de destino no se toca:
ese es el caso de reimportar una pantalla junto a sus hermanas, y ahí funciona
sin más. Y lo que la pantalla enlazaba **a sí misma** sigue a la copia, no al
original: si no, dos pantallas distintas acabarían enseñando lo mismo, que es
justo lo contrario de duplicar.

### Dónde vive el código común

`app/api/intercambio.py` tiene las piezas que comparten las dos operaciones:
cómo se elige un id libre, qué widgets viajan, qué se hace con los enlaces.
Están juntas a propósito — son exactamente las decisiones que se rompen cuando
se copian y pegan: se arregla un caso, el otro se queda atrás, y nadie se
entera hasta que alguien importa algo raro.

## Reglas que impone el servidor

* **Un proyecto nunca está vacío.** Al crearlo se crea su primera pantalla, y
  no se deja borrar la última que le quede: un proyecto sin pantallas es una
  pestaña en la que no se puede ni soltar un widget.
* **El proyecto `principal` no se borra.** Es el destino al que vuelve el
  Diseñador cuando cualquier otro desaparece. Se puede vaciar.
* **La pantalla `principal` tampoco.** Mismo motivo, un nivel más abajo.
* **Los ids de pantalla son únicos en toda la instalación**, porque cada uno es
  un fichero en la misma carpeta. Por eso la vista antepone el id del proyecto:
  `linea_2_pantalla_1` y `horno_pantalla_1` pueden llamarse las dos
  "Pantalla 1" de cara al usuario. Los **nombres** sí se repiten, a propósito.
* **El `proyecto_id` no cambia nunca** al renombrar: está escrito dentro del
  JSON de cada una de sus pantallas.

## Migración de una instalación que ya existía

No hay que hacer nada. Al arrancar:

1. `proyecto_store` crea `datos/proyectos_hmi.json` con el proyecto
   `principal` si no existe;
2. toda pantalla sin campo `proyecto` lo recibe apuntando a `principal` —es
   exactamente donde estaba— y **se reescribe en disco**, para que el fichero
   diga a qué proyecto pertenece y no solo la memoria;
3. si alguna pantalla apunta a un proyecto que no existe (se restauró una copia
   a medias, alguien borró el JSON a mano), la adopta `principal`. Sin eso
   quedaría invisible: no sale en ninguna lista pero sigue ocupando su id.

Es decir: quien ya tenía tres pantallas se encuentra un proyecto "Proyecto
principal" con esas mismas tres, en el mismo orden.

## Dónde vive cada cosa

```
datos/
├── proyectos_hmi.json        <- los PROYECTOS (un solo fichero: son 4 campos)
└── proyectos/                <- las PANTALLAS (un fichero por pantalla)
    ├── principal.json            { "proyecto": "principal", widgets... }
    └── linea_2_pantalla_1.json   { "proyecto": "linea_2",   widgets... }
```

Un fichero único para los proyectos y una carpeta para las pantallas no es una
incoherencia: un proyecto son cuatro campos y se escribe entero de una vez; una
pantalla son decenas de KB de widgets que se guardan en cada arrastre.

## En el navegador

| Clave de `localStorage` | Para qué |
|---|---|
| `hmi.proyecto.ultimo` | En qué proyecto estabas |
| `hmi.design.ultima.<proyecto>` | Qué pantalla mirabas **en ese proyecto** |
| `hmi.design.<pantalla>` | Caché del diseño (la verdad está en el servidor) |

La última pantalla se recuerda **por proyecto** a propósito: con una sola
memoria, volver al proyecto A te dejaría en una pantalla del B que ni siquiera
está en sus pestañas.
