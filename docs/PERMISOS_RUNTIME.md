# Permisos en el runtime

Qué puede hacer cada cuenta **cuando opera las pantallas**: abrir la ventana de
«Nueva receta», escribir en un campo de receta, abrir un faceplate, ver un
widget concreto.

Se configura en **Cuentas → Permisos en el runtime**. No en los widgets.

## Por qué en Cuentas y no en cada widget

La forma obvia era una casilla en las propiedades de cada widget («quién puede
usar esto»). Se descartó a propósito (observaciones de planta, dic 2026): el
día que a un operador se le dan más permisos habría que abrir el Diseñador y
repasar pantalla por pantalla, widget por widget. Y este programa se queda en
la planta con quien no lo diseñó.

Aquí el permiso es de la **cuenta**. Darle o quitarle algo a alguien es mover
un interruptor en un solo sitio, vale para todas las pantallas a la vez y se
aplica al instante, también a quien ya está dentro. El diseño no se toca.

## Las dos clases de permiso

### 1 · Acciones (por tipo, no por widget)

Una fila por acción, una columna por categoría. Un interruptor vale para
**todos** los widgets de ese tipo, en todos los proyectos.

| Acción | Qué controla | De fábrica |
|---|---|---|
| Crear recetas | Abrir «Nueva receta» y guardar un Data record nuevo | Supervisor, Administradores |
| Guardar y modificar recetas | Abrir «Guardar receta» y escribir encima de uno que ya existe | Supervisor, Administradores |
| Cargar recetas | Abrir «Cargar receta» y enviar sus valores al PLC | Supervisor, Administradores |
| Eliminar recetas | Abrir «Eliminar receta» y borrar un Data record | Supervisor, Administradores |
| Escribir en los campos de receta | Teclear en un «Campo de receta» y usar «Aplicar todos» | Supervisor, Administradores |
| Operar: escribir en el PLC | Botones, entradas y demás widgets que mandan un valor al PLC | Supervisor, Administradores |
| Abrir faceplates | Abrir la ventana de detalle de un equipo | todos |
| Reconocer alarmas | Reconocer una alarma o todas las pendientes | Supervisor, Administradores, Usuarios |

«De fábrica» es lo que ya podía cada categoría antes de que existiera esta
pantalla, con una excepción pedida desde planta: **crear y guardar recetas**
bastaba con ser `Usuarios`, y ahora un operador no puede hasta que alguien se
lo dé.

Los botones de receta **se ven siempre**, para todo el mundo. Lo que cambia es
lo que pasa al pulsarlos: a quien no tiene el permiso no se le abre la ventana
y se le dice cuál le falta y quién se lo da. Un campo de receta blanco se
sigue viendo blanco, con su valor; simplemente no admite teclado.

### 2 · Widgets concretos (oculto / bloqueado)

Para lo que no es un tipo sino **ese** widget: «la entrada de la lavadora no
la ve un operador».

En la fila «Widgets concretos», el botón **Elegir…** de una categoría abre la
pantalla tal como es. Se elige el proyecto y la pantalla, arriba qué hace el
clic, y se pulsan los widgets:

* **Ocultar** — no se dibuja para esa categoría.
* **Bloquear** — se ve, con su valor en vivo, pero no se puede pulsar ni
  escribir en él.
* **Quitar** — vuelve a ser un widget normal.

La lista de la derecha sirve para los widgets que quedan tapados por otro.
Vale en cuanto se guarda; no hay que republicar nada.

Lo que se marca en un **tipo de faceplate** vale para todas sus instancias.
Los widgets de navegación (el menú lateral) no se pueden marcar: ocultarle el
menú a alguien sería dejarle sin forma de moverse.

## A una persona, por encima de su categoría

En la pestaña **Cuentas**, el escudo de cada fila abre «Permisos en el
runtime» de esa cuenta. Cada acción tiene tres posiciones:

* **Según categoría** — lo que le toque (se dice si hoy es sí o no);
* **Sí** / **No** — para esta cuenta, diga lo que diga su categoría.

Así «a Juan, que es Usuarios, déjale además cargar recetas» es un interruptor
en su ficha, sin cambiarle la categoría. Con los widgets concretos pasa lo
mismo, y hay un mando más, **Liberar**: deja el widget normal para esa persona
aunque su categoría lo tenga oculto o bloqueado.

Las cuentas con algo propio se listan al pie de la pestaña de permisos.
Renombrar una cuenta se lleva lo suyo; borrarla lo quita.

## El Supervisor

Lo puede todo, siempre, y ve todos los widgets. No tiene interruptores: es la
cuenta con la que se arregla cualquier error de esta misma tabla, igual que no
se puede borrar al último Supervisor.

## Dónde se aplica de verdad

Que la ventana no se abra es comodidad. Lo que **mueve algo** se comprueba en
el servidor, y quien mande la petición a mano se lleva un 403:

| Qué | Dónde | Permiso |
|---|---|---|
| Escribir en el PLC | `POST /escritura`, `write` del WebSocket | «Operar», o un permiso de receta si el tag es un elemento de receta |
| Crear un Data record | `POST /crud/receta_registros` | «Crear recetas» |
| Modificarlo | `PATCH /crud/receta_registros`, `receta_valores` | «Guardar y modificar recetas» |
| Eliminarlo | `DELETE /crud/receta_registros` | «Eliminar recetas» |
| Reconocer una alarma | `POST /alarmas/{id}/reconocer`, `/reconocer-todas` | «Reconocer alarmas» |
| El reset al reconocer | (escribe en el PLC) | «Operar» |

Quien tiene «Escribir en los campos de receta» o «Cargar recetas» pero **no**
«Operar» puede escribir en los tags que son elementos de alguna receta, y en
ningún otro.

Lo que es de la pantalla lo aplica la pantalla: que un faceplate no se abra,
que un widget no se dibuje o no se pueda pulsar.

Habilitar un tag para escritura y ponerle límites (Configuración → Escritura)
no cambia: sigue siendo cosa de `Administradores`, y un tag sin habilitar no
se escribe con ningún permiso.

## Viajan con el proyecto

«Exportar proyecto» se lleva los permisos: las acciones, y de los widgets
concretos, los de las pantallas de ese proyecto. Al importar **no se pisa lo
de aquí**:

* los widgets restringidos entran para las pantallas nuevas, con el id que
  tengan aquí;
* las acciones de una categoría entran solo si aquí nadie las ha tocado
  todavía; si ya se configuraron, mandan las de aquí (y el resumen de la
  importación lo dice).

Borrar un proyecto o una pantalla se lleva sus widgets restringidos.

Como todo lo de la carpeta de datos, también van en la copia de seguridad.

## API

| Método | Ruta | Rol |
|---|---|---|
| `GET` | `/permisos` | Administradores |
| `GET` | `/permisos/mios` | cualquiera con sesión |
| `PUT` | `/permisos/categorias/{categoria}` | Supervisor |
| `PUT` | `/permisos/cuentas/{usuario}` | Supervisor |
| `DELETE` | `/permisos/cuentas/{usuario}` | Supervisor |
| `POST` | `/permisos/restablecer` | Supervisor |

```json
PUT /permisos/categorias/Usuarios
{
  "acciones": { "receta.cargar": true },
  "widgets":  { "linea_3_lavadora": { "w_17": "oculto", "w_22": "bloqueado" } }
}
```

Cada mitad es opcional: la que no se manda no se toca. `GET /auth/me` trae en
`runtime` lo que le toca a la sesión, ya resuelto. Cada cambio se difunde por
el WebSocket (`config.updated` · `permisos`) y las pantallas abiertas vuelven
a preguntar.

## Dónde vive

`datos/permisos.json`. Solo guarda lo que se **aparta** de lo de fábrica: un
fichero vacío —o que no existe— es el comportamiento de siempre.

| Fichero | Qué hace |
|---|---|
| `app/core/permisos_store.py` | El catálogo, el modelo y el fichero |
| `app/api/permisos_routes.py` | La API |
| `app/api/auth_routes.py` | `exigir_permiso()`, `puede_en_runtime()` |
| `app/api/escritura_routes.py`, `crud_routes.py`, `alarm_routes.py` | Donde se exige |
| `frontend/src/services/permisosRuntime.ts` | Lo que le toca a esta sesión |
| `frontend/src/components/cuentas/` | La tabla, lo de una cuenta y el selector de widgets |
| `frontend/src/components/hmi/Bloqueado.tsx` | Un widget que se ve y no se opera |

## Probarlo

```
python tools/probar_permisos.py
```

Levanta un servidor aislado (SQLite temporal) y comprueba, contra la API, que
cada permiso se cumple en el servidor: de fábrica, por categoría, por cuenta,
los widgets, que viajan con el proyecto y que sobreviven a un reinicio.
