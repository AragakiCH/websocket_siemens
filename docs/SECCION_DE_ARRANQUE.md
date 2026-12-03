# Sección de arranque y secciones quitadas del menú · 2 dic 2026

## Lo que pasaba

Se quitaron LÍNEA 2 y LÍNEA 5 del Menú Lateral y el runtime siguió
enseñando LÍNEA 2: la cabecera decía `linea-2` (el id, no el nombre), las
tarjetas de acceso salían «Sin destino» y arriba no había pestañas.

La sección abierta es estado del runtime, y nadie comprobaba que siguiera
estando en el menú. Se llegaba a una sección borrada por tres caminos:

1. **Runtime abierto mientras se edita.** Estaba en LÍNEA 2 cuando el
   Diseñador la quitó: el menú se actualizaba y la sección se quedaba.
2. **Runtime que arranca con su copia local.** Cada puesto pinta primero la
   copia que guardó la última vez (para no arrancar en blanco) y luego pide
   la del servidor. Con la copia vieja abría LÍNEA 2, y al llegar el diseño
   nuevo ya no se movía de ahí.
3. **Un botón que apuntaba a ella.** Un botón o un «Ver detalle» con la
   acción «Ir a sección» hacia una sección borrada seguía llevando a ella.

## Cómo queda

- El runtime **solo enseña secciones que están en el menú**. Si la que está
  abierta deja de estar, pasa a la de arranque en el momento, sin recargar.
- Un botón o una Tarjeta de Acceso cuyo destino ya no existe **no hace
  nada**, en vez de llevar a los restos de la sección.
- El Diseñador no cambia: ahí se sigue pudiendo abrir una sección que ya no
  está en el menú, que es como se ven y se rescatan sus widgets.

## «En mi laptop no pasa, en la PC de planta sí»

Es el camino 2, y por eso solo se ve en el otro equipo. La laptop donde se
quitaron las secciones tiene su copia local al día. La PC de planta guarda
en su navegador la copia de cuando LÍNEA 2 era la primera del menú, y
arrancaba con ella.

Pasa también cuando el proyecto llega **exportado e importado**. Si en el
equipo de destino se borra el proyecto importado la vez anterior y se
importa el fichero nuevo, sus pantallas reciben **los mismos
identificadores** que tenían (`principal_2`, `pantalla_2`…): la copia local
vieja sigue correspondiendo a esas pantallas, y era la que se pintaba.

Se arregla instalando en ese equipo una versión con este cambio (1.5.2 o
posterior); en el proyecto no hay que tocar nada. Está comprobado con ese
caso: un equipo que tiene el proyecto de antes, al que se le importa el
exportado sin LÍNEA 2 ni LÍNEA 5 y se le planta la copia local vieja. Con
la versión anterior el runtime se queda en la sección quitada, con nueve
tarjetas «Sin destino»; con esta acaba en LÍNEA 3, también al recargar.

## Cuál es la sección de arranque

**La primera sección del menú que navega**, en el orden del menú (las que
tienen «— no asignar pantalla —» no cuentan: solo despliegan). Para
cambiarla: seleccionar el Menú Lateral → Propiedades → subir la sección al
primer puesto con las flechas.

## Lo que queda en el diseño al quitar una sección

Quitar una sección del menú no borra sus widgets: se quedan con esa sección
apuntada y dejan de dibujarse. En el Diseñador, el selector de sección los
lista en **«Sin sección en el menú»**: se pueden abrir para verlos y
borrarlos, o devolverlos a «En todas». Los botones que apuntaban a la
sección quitada hay que darles otro destino o borrarlos.

## Ficheros

| Fichero | Qué cambió |
|---|---|
| `frontend/src/components/hmi/custom/navegacion/store.ts` | `declararVistas()`: el menú del runtime declara sus secciones; `setVistaActiva` no entra en una que no esté, y si la abierta desaparece se pasa a la inicial. |
| `frontend/src/components/hmi/custom/navegacion/SidebarNavegacion.tsx` | Declara sus secciones (solo en el runtime y solo el menú de la pantalla, no los de pantallas empotradas). |
