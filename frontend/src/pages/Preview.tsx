// =========================================================================
// Preview.tsx  (ruta /preview)
// La pantalla tal y como la verá el operador: sin cuadrícula, sin
// herramientas de edición, con las medidas exactas del diseño y los valores
// del PLC en vivo.
//
// SE ABRE SIEMPRE POR LA PRIMERA PANTALLA, Y NO SE PUEDE CAMBIAR DESDE AQUÍ
// Antes había un selector arriba y la pantalla salía de `?pantalla=` o de la
// última que hubieras abierto en este navegador. Eso era razonable cuando
// cada pantalla era una isla; ya no lo es.
//
// Ahora el HMI tiene UN punto de entrada —la primera pantalla, la que el
// backend garantiza que existe— y desde su Menú Lateral se llega al resto:
// una sección puede apuntar a otra pantalla, que se dibuja dentro del Panel
// de Sección sin que el menú se mueva de sitio. Con eso, un selector de
// pantallas en la barra sería un segundo mando compitiendo con el menú, y
// además le daría al operador una navegación que su HMI no tiene.
//
// El operador no elige por dónde entra. Entra por donde arranca el HMI.
//
// CON VARIOS PROYECTOS: LA PRIMERA PANTALLA DE **SU** PROYECTO
// Un proyecto es un HMI distinto, con sus propias pantallas (ver
// `docs/PROYECTOS.md`). Así que «la primera pantalla» tiene que ser la
// primera DEL PROYECTO que se está usando en este navegador, y no la primera
// que devuelva el servidor: si no, abrir la vista previa mientras montas
// «Línea 2» te enseñaría el HMI del proyecto de al lado, sin ningún aviso y
// con una pinta perfectamente normal.
//
// El proyecto sale del SERVIDOR (`GET /runtime`): es el que el supervisor
// tiene abierto en el Diseñador del equipo servidor, y cuando lo cambia
// llega `runtime.changed` por el WebSocket y esta vista salta con él. La
// preferencia local (`hmi.proyecto.ultimo`) queda solo para el primer
// pintado desde la caché y como respaldo si el backend no responde.
//
// LA BARRA DE ARRIBA ES DEL OPERADOR, NO DEL DISEÑADOR
// Por eso enseña lo que hace falta en planta y nada más: la marca, en qué
// pantalla y en qué sección estás, si el enlace con el backend está vivo, y
// la fecha y la hora, grandes. Nada que se pueda tocar, y SIN PESTAÑAS: de
// una sección a otra se va con el Menú Lateral, que ya enseña todas. Las
// pestañas de «secciones hermanas» que hubo aquí repetían ese mismo menú en
// pequeño, y en planta pidieron quitarlas (observaciones de dic 2026).
//
// SU ALTO ES FIJO (`ALTO_BARRA`). Antes medía una cosa con pestañas y otra
// sin ellas, así que al cambiar de sección la barra crecía o encogía y el
// sinóptico entero se reescalaba un poco. Ahora mide siempre lo mismo —lo
// que medía con pestañas, que es el alto que se dio por bueno—.
//
// DE DÓNDE SALEN LOS DATOS
//   * El diseño, del SERVIDOR (`/pantallas/<id>`), con la caché local como
//     respaldo si el backend no responde: es preferible enseñar el último
//     diseño conocido que una pantalla en blanco delante de un operario —
//     pero DICIÉNDOLO, que es lo que hace el aviso «copia local».
//   * Los valores, de `useAppStore().variables`: al montar este contexto el
//     RealPLCService abre su WebSocket y el snapshot llega solo.
// =========================================================================
import { idRealDeEnlace, useRevisionEnlacesReceta } from '../services/recetaEnlace';
import {
  ContextoRuntime,
  estadoDeWidget,
  useRevisionPermisos,
} from '../services/permisosRuntime';
import { Bloqueado } from '../components/hmi/Bloqueado';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Loader2Icon,
  AlertTriangleIcon,
  MaximizeIcon,
  MinimizeIcon,
  LogOutIcon,
} from 'lucide-react';
import { useAppStore } from '../context/AppStore';
import { WidgetRenderer } from '../components/hmi/WidgetRenderer';
import { Logo } from '../components/ui/Logo';
import { RealPLCService } from '../services/RealPLCService';
import CapaPopups from '../components/hmi/custom/faceplate/CapaPopups';
import VentanaAlarmas from '../components/alarms/VentanaAlarmas';
import { dejanPasarElPuntero } from '../components/hmi/puntero';
import {
  precargarPantallas,
  precargarModulos,
} from '../components/hmi/custom/navegacion/PantallaEmbebida';
import { pantallasReferenciadas } from '../components/hmi/custom/navegacion/referencias';
import { indiceDe } from '../components/hmi/rendimiento';
import {
  useVistaActiva,
  usePanel,
  sigueConPanelAbierto,
  useRutaDeVista,
  publicarPantallas,
  esNivel,
  setPantalla,
  esWidgetDeNavegacion,
  GRUPO_POR_DEFECTO,
} from '../components/hmi/custom/navegacion/store';

import {
  cargarProyecto,
  listarPantallas,
  loadDesign,
  saveDesign,
  PANTALLA_POR_DEFECTO,
  SavedDesign,
  ResumenPantalla,
} from '../utils/designStorage';
import {
  getUltimoProyecto,
  listarProyectosHmi,
  PROYECTO_HMI_POR_DEFECTO,
} from '../utils/proyectoStorage';
import {
  aplicarCambio,
  versionEncaja,
  type MensajeProjectUpdated,
} from '../utils/aplicarCambio';
import { fetchRuntime, type RuntimeChanged } from '../services/runtimeApi';
import { useTagsALaVista } from '../services/tagsALaVista';
import { alHaberEscritorio, type ApiEscritorio } from '../utils/escritorio';

// ─── Reloj ───────────────────────────────────────────────────────

/**
 * Hora y fecha, refrescadas cada segundo.
 *
 * Se formatea a mano en vez de con `toLocaleTimeString`: el resultado de esa
 * depende del idioma del navegador, y en un panel de planta la hora tiene que
 * verse igual en el equipo del turno de día que en el del de noche, aunque
 * uno tenga Windows en inglés.
 */
function useReloj(): { hora: string; fecha: string } {
  const [ahora, setAhora] = useState(() => new Date());

  useEffect(() => {
    const id = setInterval(() => setAhora(new Date()), 1000);
    return () => clearInterval(id);
  }, []);

  return useMemo(() => {
    const dd = (n: number) => String(n).padStart(2, '0');
    return {
      hora: `${dd(ahora.getHours())}:${dd(ahora.getMinutes())}:${dd(ahora.getSeconds())}`,
      fecha: `${dd(ahora.getDate())}/${dd(ahora.getMonth() + 1)}/${ahora.getFullYear()}`,
    };
  }, [ahora]);
}

// ─── Estado del enlace ───────────────────────────────────────────

/**
 * ¿Está vivo el WebSocket con el backend?
 *
 * Lo dice el propio `RealPLCService`, que es quien lo tiene abierto. NO se usa
 * `AppStore.connected`: ese solo indica si se dio de alta un PLC, y un cartel
 * de «EN VIVO» que no comprueba el enlace es peor que no tener cartel — dice
 * que hay datos justo cuando dejó de haberlos.
 */
function useEnVivo(): boolean {
  const [vivo, setVivo] = useState(() => RealPLCService.estaConectado());

  useEffect(() => {
    const alCambiar = (ev: Event) =>
      setVivo(!!(ev as CustomEvent).detail?.vivo);
    window.addEventListener('hmi:conexion', alCambiar as EventListener);
    // Por si el socket se abrió entre el primer render y este efecto.
    setVivo(RealPLCService.estaConectado());
    return () =>
      window.removeEventListener('hmi:conexion', alCambiar as EventListener);
  }, []);

  return vivo;
}

// ─── Piezas de la barra ──────────────────────────────────────────

/**
 * Alto de la barra de operación, en px (sin contar su línea inferior).
 *
 * FIJO. Es lo que medía cuando llevaba la fila de pestañas —el alto que se
 * dio por bueno en planta—, y ahora lo mide en todas las secciones. Con un
 * alto que dependiera del contenido, cambiar de sección movería la barra y
 * reescalaría el sinóptico de debajo.
 */
const ALTO_BARRA = 74;

function Separador() {
  return (
    <span
      aria-hidden="true"
      className="h-6 w-px shrink-0 bg-tema-borde-suave"
    />
  );
}

/**
 * Dónde está el operador: «GENERAL / DETALLES» arriba y el nombre de la
 * sección debajo.
 *
 * La ruta la da `useRutaDeVista()`, que resuelve los niveles del menú. Si la
 * pantalla no tiene navegación montada no se dibuja nada: un breadcrumb vacío
 * ocupa sitio para no decir nada.
 */
/**
 * El camino hasta la vista abierta, y debajo dónde estás.
 *
 * Un SOLO camino, de fuera hacia dentro:
 *
 *     PROYECTO / PANTALLA / SECCIÓN / SUBSECCIÓN
 *     Subsección
 *
 * Antes los mismos niveles estaban repartidos: el nombre de la pantalla como
 * una etiqueta suelta y, tras un separador, la ruta de secciones. Nada decía
 * que lo segundo colgara de lo primero, y el proyecto —que en esta versión es
 * un nivel de verdad, un HMI distinto— no salía por ningún lado.
 *
 * Los niveles se van apagando hacia la izquierda y el último va en el color
 * de marca: de un vistazo se ve cuánto has profundizado y por dónde llegaste.
 */
/**
 * Los dos primeros segmentos de la barra.
 *
 *     PROYECTO / PANTALLA / NIVEL        <- dónde está la pestaña abierta
 *     Vista · Nivel                      <- qué vista es, y de quién cuelga
 *
 * El camino NO repite la vista al final: termina en el nivel que la contiene,
 * porque el nombre va justo debajo. Antes se leía dos veces lo mismo, una
 * línea encima de la otra, y el camino no añadía nada al título.
 *
 * El «· Nivel» del título es lo que hace el ejemplo con la línea: el nombre
 * solo («Lavado», «Detalles») se repite entre zonas, y saber de cuál cuelga
 * es la mitad del dato.
 */
function Ruta({
  direccion,
  titulo,
  nivel,
}: {
  direccion: string[];
  titulo: string;
  nivel: string;
}) {
  const camino = direccion.filter(Boolean);
  if (!titulo && camino.length === 0) return null;

  return (
    <div className="flex min-w-0 flex-col justify-center leading-tight">
      {/* `mb-1.5`: sin él, el camino y el título quedaban pegados. */}
      <span className="mb-1.5 flex min-w-0 items-center gap-1 font-mono text-[10px] uppercase tracking-wider text-tema-sobre-superficie-alt">
        {camino.map((label, i) => (
          <span key={`${label}-${i}`} className="flex min-w-0 items-center gap-1">
            {i > 0 && <span className="text-slate-300 dark:text-navy-slate">/</span>}
            <span className="truncate">{label}</span>
          </span>
        ))}
      </span>
      <span className="flex min-w-0 items-baseline gap-1.5">
        <span className="truncate text-[15px] font-bold text-tema-sobre-superficie">
          {titulo}
        </span>
        {nivel && (
          <span className="shrink-0 truncate text-[12px] text-tema-sobre-superficie-alt">
            · {nivel}
          </span>
        )}
      </span>
    </div>
  );
}

function PastillaEnVivo({ vivo }: { vivo: boolean }) {
  return (
    <span
      title={
        vivo
          ? 'Enlace con el servidor abierto: los valores llegan en tiempo real.'
          : 'Sin enlace con el servidor. Los valores que se ven son los últimos que llegaron.'
      }
      // GRANDE (era de 10 px): es lo que dice, desde el otro lado de la
      // sala, si lo que se ve en pantalla es de ahora o se quedó congelado.
      className={`flex shrink-0 items-center gap-2 rounded-full border-2 px-4 py-1.5 font-mono text-[15px] font-bold uppercase tracking-wider transition ${
        vivo
          ? 'border-tema-ok bg-tema-ok-fondo text-tema-sobre-ok-fondo'
          : 'border-tema-error bg-tema-error-fondo text-tema-sobre-error-fondo'
      }`}
    >
      <span
        aria-hidden="true"
        className={`h-2.5 w-2.5 rounded-full ${
          vivo ? 'animate-pulse bg-tema-ok' : 'bg-tema-error'
        }`}
      />
      {vivo ? 'En vivo' : 'Sin señal'}
    </span>
  );
}

/**
 * La hora y, debajo, la fecha. GRANDES: en planta se miran desde lejos, y
 * es con lo que el operador apunta cuándo pasó algo. (Eran de 15 y 10 px;
 * pidieron agrandarlas, y la fecha una segunda vez: ahora 26 y 20.) La
 * barra tiene alto de sobra desde que no lleva pestañas, así que crecen
 * sin quitarle sitio a nadie.
 */
function Reloj() {
  const { hora, fecha } = useReloj();
  return (
    <div
      className="flex shrink-0 flex-col items-end leading-none"
      aria-label={`${hora}, ${fecha}`}
    >
      <span className="font-mono text-[26px] font-bold tabular-nums text-navy dark:text-slate-100">
        {hora}
      </span>
      <span className="mt-1.5 font-mono text-[20px] font-bold tabular-nums text-tema-sobre-superficie-alt">
        {fecha}
      </span>
    </div>
  );
}

// ─── La vista ────────────────────────────────────────────────────

export function Preview() {
  const { variables, esVisor, sesion, cerrarSesion } = useAppStore();
  const navigate = useNavigate();

  /**
   * Buscar una variable por su id.
   *
   * Se le pasa a cada widget para que resuelva sus variables CON NOMBRE. Va
   * en un `useCallback` atado a `variables` y no suelto en el render: sin él
   * cambiaría de identidad en cada dibujo y obligaría a rehacer la búsqueda
   * de todos los widgets de la pantalla aunque no hubiera llegado ni una
   * lectura nueva.
   */
  // Un enlace a un ELEMENTO DE RECETA (`receta:…`) se cambia por el tag de
  // ese elemento antes de buscar el valor. `revRecetas` sube cuando se
  // entera de un tag nuevo, y es lo que hace repetir la búsqueda.
  const revRecetas = useRevisionEnlacesReceta();
  // Por índice y no con `find`: con cientos de tags y cientos de widgets,
  // recorrer la lista por cada enlace en cada lectura era la mayor parte del
  // trabajo de cada tick. El índice se calcula una vez por lista.
  const indice = useMemo(() => indiceDe(variables), [variables]);
  const resolverVariable = useCallback(
    (id: string | null | undefined) => {
      const real = idRealDeEnlace(id);
      return real ? indice.get(real) : undefined;
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [indice, revRecetas]
  );

  // Vista abierta en la navegación. Al pulsar un botón del Menú Lateral
  // cambia, y este componente se vuelve a dibujar mostrando solo los widgets
  // de esa sección.
  const vistaActiva = useVistaActiva(GRUPO_POR_DEFECTO);
  // Qué enseña el Panel de Sección POR ENCIMA de la sección: una pantalla
  // abierta con un botón del panel (o con la acción «Mostrar pantalla en el
  // Panel de Sección»). Mientras haya una, los widgets de la sección se
  // esconden; ver el filtro de abajo.
  const panel = usePanel(GRUPO_POR_DEFECTO);
  const ruta = useRutaDeVista(GRUPO_POR_DEFECTO);
  const enVivo = useEnVivo();

  // ── Qué proyecto es este HMI ────────────────────────────────────
  //
  // EL QUE ESTÁ PUBLICADO EN EL SERVIDOR (`GET /runtime`), no el de la
  // preferencia local. Es lo que hace que un visor recién instalado abra el
  // proyecto que el supervisor tiene delante, y que si el supervisor cambia
  // de proyecto en el Diseñador, todos los puestos salten con él —llega por
  // el WebSocket como `runtime.changed`, sin recargar.
  //
  // La preferencia local solo sirve para el PRIMER pintado (desde la caché,
  // antes de que el servidor conteste) y como respaldo si el backend es
  // anterior a `/runtime` o no responde.
  const [proyecto, setProyecto] = useState<string>(() => getUltimoProyecto());

  // El nombre legible del proyecto, para encabezar el camino. Viene con el
  // runtime; si el servidor no contesta se cae en el id: un camino que
  // empieza por «principal» en vez de «Planta Norte» se entiende igual.
  const [nombreProyecto, setNombreProyecto] = useState('');

  // ── Qué pantalla se abre ────────────────────────────────────────
  //
  // La lista manda: cuando llega, se abre `pantallas[0]`, que es la
  // definición literal de «la primera del proyecto».
  //
  // Antes de que llegue hay una suposición, y solo sirve para pintar desde la
  // caché en el primer render en vez de enseñar un hueco en blanco. En el
  // proyecto por defecto se puede suponer: su primera pantalla es
  // `principal`, que el backend garantiza (`ProjectStore` la crea y borrarla
  // está prohibido). En cualquier otro proyecto NO se puede adivinar el id de
  // su primera pantalla, y suponer `principal` sería peor que esperar:
  // pintaría durante un instante la pantalla de otro HMI.
  const arranque =
    proyecto === PROYECTO_HMI_POR_DEFECTO ? PANTALLA_POR_DEFECTO : '';

  // ── Ajuste al hueco disponible ─────────────────────────────────
  //
  // El sinóptico se diseña en píxeles fijos, pero la pantalla donde se mira
  // no siempre los tiene. Se mide el hueco y se escala lo que haga falta,
  // hacia abajo (para que quepa) y hacia arriba (para que lo llene).
  const hueco = useRef<HTMLDivElement>(null);
  const [medida, setMedida] = useState({ ancho: 0, alto: 0 });

  /**
   * Pantalla completa: se va el navegador, NO la barra de PsiCore.
   *
   * Antes esta misma acción escondía también la barra, para que un diseño de
   * 1920x1080 cupiera clavado en un monitor de 1920x1080. Era un mal negocio:
   * la barra es lo que dice dónde estás, qué hora es y si los datos están en
   * vivo, y lleva el botón para SALIR de pantalla completa: escondiéndola,
   * el operario se quedaba sin nada de eso.
   *
   * Y lo que se ganaba era poco: el lienzo ya se escala solo al hueco que
   * tenga, así que sin la barra ese diseño se ve al 100 % y con ella al 87 %.
   * Ver un 13 % más pequeño se arregla acercándose; no poder navegar, no.
   */
  const [pantallaCompleta, setPantallaCompleta] = useState(false);

  // ── EN LA VENTANA DEL PROGRAMA ────────────────────────────────────────
  // Un usuario que solo opera entra directo a esta vista dentro de la
  // ventana de Psi Core, no en un navegador. Ahí `requestFullscreen()` no
  // agranda nada (lo tendría que hacer el programa que contiene la página),
  // así que la pantalla completa se le pide a la ventana. Y mientras esta
  // vista esté en pantalla, cerrar la ventana pregunta antes: es el runtime
  // de la planta. Ver `utils/escritorio.ts`.
  const [escritorio, setEscritorio] = useState<ApiEscritorio | null>(null);
  useEffect(() => alHaberEscritorio(setEscritorio), []);
  useEffect(() => {
    if (!escritorio) return;
    let vivo = true;
    void escritorio.confirmarCierre(true).catch(() => undefined);
    // Tras recargar la página la ventana puede seguir a pantalla completa.
    void escritorio
      .estado()
      .then((e) => {
        if (vivo) setPantallaCompleta(e.pantalla_completa);
      })
      .catch(() => undefined);
    return () => {
      vivo = false;
      // Al salir del runtime (cerrar sesión, volver al diseño) la ventana
      // vuelve a ser la de siempre: con su marco y sin preguntar al cerrar.
      void escritorio.pantallaCompleta(false).catch(() => undefined);
      void escritorio.confirmarCierre(false).catch(() => undefined);
    };
  }, [escritorio]);

  // Salir con Esc lo gestiona el navegador, no esta aplicación. Sin escuchar
  // el cambio, el botón se quedaría enseñando «salir» con la ventana ya
  // restaurada.
  useEffect(() => {
    if (escritorio) return;
    const alCambiar = () => setPantallaCompleta(!!document.fullscreenElement);
    document.addEventListener('fullscreenchange', alCambiar);
    return () => document.removeEventListener('fullscreenchange', alCambiar);
  }, [escritorio]);

  // En la ventana del programa, Esc sale de la pantalla completa igual que
  // en un navegador (allí lo hace el navegador; aquí no lo hace nadie).
  useEffect(() => {
    if (!escritorio || !pantallaCompleta) return;
    const alPulsar = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      void escritorio
        .pantallaCompleta(false)
        .then(setPantallaCompleta)
        .catch(() => undefined);
    };
    window.addEventListener('keydown', alPulsar);
    return () => window.removeEventListener('keydown', alPulsar);
  }, [escritorio, pantallaCompleta]);

  const alternarPantallaCompleta = useCallback(async () => {
    try {
      if (escritorio) {
        // Lo que contesta la ventana es cómo ha quedado de verdad.
        setPantallaCompleta(await escritorio.pantallaCompleta());
        return;
      }
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else {
        // Puede fallar —un permiso, un navegador incrustado—. Se ignora: el
        // estado real lo pone `fullscreenchange`, así que si no entró, el
        // botón sigue ofreciendo entrar en vez de mentir.
        await document.documentElement.requestFullscreen();
      }
    } catch {
      /* lo dice el navegador; aquí no hay nada que hacer */
    }
  }, [escritorio]);

  useEffect(() => {
    const el = hueco.current;
    if (!el) return;
    // ResizeObserver y no el evento `resize` de la ventana: lo que importa
    // es lo que mide el hueco, y puede cambiar sin que la ventana se mueva
    // (un aviso que aparece arriba, por ejemplo); ahí `resize` no se dispara.
    const ro = new ResizeObserver(([e]) => {
      const r = e.contentRect;
      setMedida({ ancho: r.width, alto: r.height });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const [pantallaId, setPantallaId] = useState<string>(arranque);
  const [pantallas, setPantallas] = useState<ResumenPantalla[]>([]);
  // La misma lista, legible desde `cargar` sin volver a crearlo cada vez
  // que cambie (es lo que precalienta el resto del proyecto).
  const pantallasRef = useRef<ResumenPantalla[]>([]);
  pantallasRef.current = pantallas;

  // El catálogo de pantallas hace falta también AQUÍ, no sólo en el
  // Diseñador: lo lee todo el que tenga que poner el NOMBRE de una pantalla
  // en vez de su id —la Tarjeta de Acceso, por ejemplo, que enseña a dónde
  // lleva—. Sin esto se veía «acc_horno» donde debía poner «Horno».
  useEffect(() => {
    publicarPantallas(pantallas);
  }, [pantallas]);
  const [design, setDesign] = useState<SavedDesign | null>(() =>
    arranque ? loadDesign(arranque) : null
  );
  const [cargando, setCargando] = useState(true);

  // `true` mientras lo pintado venga de la caché del navegador y no del
  // servidor. Empieza en true porque el primer render ES la caché: hasta que
  // el servidor conteste, no se puede afirmar que esté en vivo.
  const [desfasado, setDesfasado] = useState(true);

  // Sesión caducada o ausente. Antes esto acababa mostrando en silencio un
  // diseño viejo de la caché; ahora se dice, porque son cosas distintas.
  const [sinSesion, setSinSesion] = useState(false);

  // La lista no llegó y no había suposición de arranque (un proyecto que no
  // es el de por defecto). Sin esta bandera, ese caso se queda en «Cargando…»
  // para siempre: no hay id que pedir, así que nadie vuelve a poner
  // `cargando` en false y el operador mira una pantalla que no avanza sin
  // saber si esperar o avisar a alguien.
  const [sinCatalogo, setSinCatalogo] = useState(false);

  /**
   * Cuánto hay que escalar el sinóptico para que llene el hueco sin
   * deformarse.
   *
   * Se toma el MENOR de los dos factores: el que quepa en los dos ejes. Usar
   * cada eje por su cuenta estiraría el dibujo, y un depósito ovalado o un
   * motor achatado es exactamente lo que no puede pasar en un sinóptico.
   *
   * Mientras no se ha medido (`ancho` en 0, el primer render) se deja en 1:
   * pintar a escala 0 sería un parpadeo en negro en cada carga.
   */
  const escala = useMemo(() => {
    if (!design || !medida.ancho || !medida.alto) return 1;
    const { width, height } = design.canvas;
    if (!width || !height) return 1;
    return Math.min(medida.ancho / width, medida.alto / height);
  }, [design, medida.ancho, medida.alto]);

  // ── Navegación por pantalla ─────────────────────────────────────
  // La navegación se guarda por pantalla: sin esto, dos pantallas
  // compartirían una sola y la segunda heredaría la sección abierta en la
  // primera. En `useLayoutEffect` para que ese estado intermedio no se pinte.
  useLayoutEffect(() => {
    setPantalla(pantallaId);
  }, [pantallaId]);

  // Versión de lo que hay pintado. 0 = desconocida (viene de la caché). Es
  // lo que permite aplicar un `project.updated` encima sin volver a pedir la
  // pantalla: solo si el evento es justo la versión siguiente.
  const versionRef = useRef(0);

  // ── Aplicar un proyecto (el publicado, o el de respaldo) ────────
  //
  // Recibe el id y sus pantallas y deja la vista en la primera. Sirve tanto
  // para la carga inicial como para el salto en vivo cuando el supervisor
  // cambia de proyecto: en los dos casos la regla es la misma, «la primera
  // pantalla del proyecto».
  const aplicarProyecto = useCallback(
    (id: string, lista: ResumenPantalla[], nombre = '') => {
      setSinCatalogo(false);
      setProyecto(id);
      setNombreProyecto(nombre);
      setPantallas(lista);
      const primera = lista[0]?.project_id ?? '';
      setPantallaId((prev) => (prev === primera ? prev : primera));
      if (!primera) {
        // Proyecto sin pantallas (no debería pasar: el servidor no deja
        // borrar la última). Mejor vacío que con el HMI del proyecto anterior.
        setDesign(null);
        setCargando(false);
      }
    },
    []
  );

  // ── El proyecto publicado ───────────────────────────────────────
  //
  // Se pide al montar y cada vez que el WebSocket vuelve (mientras estuvo
  // caído pudo cambiar). Si el backend no tiene `/runtime` (404: versión
  // anterior) se cae al comportamiento de siempre: el proyecto local, su
  // lista de pantallas y su nombre.
  const sincronizarRuntime = useCallback(async () => {
    try {
      const rt = await fetchRuntime();
      aplicarProyecto(rt.proyecto_id, rt.pantallas, rt.nombre);
      return;
    } catch (e) {
      const status = (e as { status?: number })?.status;
      if (status === 401 || status === 403) {
        setSinSesion(true);
        return;
      }
      // 404 = backend antiguo sin /runtime; sin status = no responde. En
      // los dos casos, lo de siempre.
    }
    try {
      const local = getUltimoProyecto();
      const lista = await listarPantallas(local);
      let nombre = '';
      try {
        nombre =
          (await listarProyectosHmi()).find((x) => x.proyecto_id === local)
            ?.nombre ?? '';
      } catch {
        /* sin lista: el camino arranca por la pantalla */
      }
      aplicarProyecto(local, lista, nombre);
    } catch {
      // Sin lista se sigue con la suposición de arranque. Si no la había,
      // aquí se acaba el camino y hay que decirlo.
      setSinCatalogo(true);
    }
  }, [aplicarProyecto]);

  useEffect(() => {
    void sincronizarRuntime();
  }, [sincronizarRuntime]);

  // ── Carga del diseño ────────────────────────────────────────────
  //
  // Distingue los TRES finales posibles, que es de donde salen los avisos:
  // un `null` (la pantalla ya no existe en el servidor) no puede dejar
  // pintado lo anterior, y una excepción no puede reventar sin dejar rastro.
  const cargar = useCallback(async (id: string) => {
    setCargando(true);
    try {
      const p = await cargarProyecto(id);
      setSinSesion(false);
      if (p) {
        setDesign({ widgets: p.widgets, canvas: p.canvas });
        setDesfasado(p.desdeCache === true);
        versionRef.current = p.desdeCache ? 0 : p.version;
        // ── PRECALENTAR ──────────────────────────────────────────
        // Lo que esta pantalla puede abrir dentro de un panel se pide ya,
        // en segundo plano, para que el primer clic no espere al servidor.
        // Primero lo referenciado desde aquí; luego el resto del proyecto.
        // Ver `precargarPantallas` en PantallaEmbebida.tsx.
        precargarModulos();
        precargarPantallas([
          ...pantallasReferenciadas(p.widgets, id),
          ...pantallasRef.current.map((x) => x.project_id).filter((x) => x !== id),
        ]);
      } else {
        // null = la pantalla ya no existe en el servidor. Antes se quedaba
        // lo que hubiera pintado, que es como enseñar algo ya borrado.
        setDesign(null);
        setDesfasado(false);
        versionRef.current = 0;
      }
    } catch (e) {
      const status = (e as { status?: number })?.status;
      if (status === 401 || status === 403) {
        // Es el caso que producía los "widgets fantasma": el servidor está
        // bien y pide sesión. NO se pinta la caché — sería el diseño de otra
        // sesión, y no habría forma de saberlo mirando la pantalla.
        setSinSesion(true);
        setDesign(null);
      } else {
        setDesfasado(true);
      }
      versionRef.current = 0;
    } finally {
      setCargando(false);
    }
  }, []);

  useEffect(() => {
    // Sin id todavía (un proyecto que no es el de por defecto, esperando su
    // lista). Pedir `/pantallas/` sin id sería un 404 y dejaría la vista en
    // «Cargando…» para siempre.
    if (!pantallaId) return;
    // Se pinta la caché al instante y se reconcilia con el servidor: no debe
    // quedar un hueco en blanco mientras llega el fetch.
    versionRef.current = 0;
    setDesign(loadDesign(pantallaId));
    void cargar(pantallaId);
  }, [pantallaId, cargar]);

  // El diseño en una ref, para que el manejador de abajo lo lea sin tener
  // que volver a suscribirse en cada repintado.
  const designRef = useRef(design);
  designRef.current = design;

  // ── Cambios de otros, en vivo ───────────────────────────────────
  //
  // Llegan por el WebSocket que ya tiene abierto el RealPLCService, reemitidos
  // como evento del navegador. Es lo que hace que mover un widget en el
  // Diseñador se vea aquí sin recargar, incluso desde otro equipo.
  //
  // SIN VOLVER A PEDIR LA PANTALLA cuando se puede evitar: el evento trae
  // el widget que cambió (o el diff del guardado completo) y se aplica en
  // sitio. Con diez visores, que cada uno descargara la pantalla entera por
  // cada movimiento del ratón era lo que hacía que el arrastre se viera a
  // saltos en los puestos. Solo se recarga cuando el evento no trae datos o
  // la versión no encaja (se perdió alguno con el socket caído).
  useEffect(() => {
    const alEvento = (ev: Event) => {
      const msg = (ev as CustomEvent).detail;
      if (!msg?.type) return;

      // El supervisor cambió de proyecto (o se borró el que se veía).
      if (msg.type === 'runtime.changed') {
        const rt = msg as RuntimeChanged;
        if (!rt.proyecto_id) return;
        aplicarProyecto(rt.proyecto_id, rt.pantallas ?? [], rt.nombre ?? '');
        return;
      }

      // Cambió la lista de pantallas de MI proyecto (una nueva, un nombre):
      // se refresca el catálogo. Barato y poco frecuente.
      if (
        msg.type === 'project.updated' &&
        (msg.cambio?.accion === 'proyecto_creado' ||
          msg.cambio?.accion === 'proyecto_renombrado')
      ) {
        void sincronizarRuntime();
        if (msg.project_id !== pantallaId) return;
      }

      // Se borró la pantalla que se estaba viendo: se vuelve a la primera
      // que quede (el servidor no deja borrar la última del proyecto).
      if (msg.type === 'project.removed') {
        if (msg.project_id === pantallaId) void sincronizarRuntime();
        return;
      }

      if (msg.type !== 'project.updated' || msg.project_id !== pantallaId) return;

      const aplicado = versionEncaja(versionRef.current, msg.version)
        ? aplicarCambio(designRef.current, msg as MensajeProjectUpdated)
        : null;
      if (aplicado) {
        versionRef.current = msg.version;
        setDesign(aplicado);
        setDesfasado(false);
        // La caché local también, o al recargar se pintaría lo de antes.
        saveDesign(aplicado, pantallaId);
      } else {
        void cargar(pantallaId);
      }
    };
    window.addEventListener('hmi:ws', alEvento as EventListener);
    return () => window.removeEventListener('hmi:ws', alEvento as EventListener);
  }, [pantallaId, cargar, aplicarProyecto, sincronizarRuntime]);

  // ── Al volver el enlace, RESINCRONIZAR ──────────────────────────
  //
  // Mientras el WebSocket estuvo caído se perdieron los eventos: el
  // supervisor pudo cambiar de proyecto o mover veinte widgets. El snapshot
  // que manda el servidor al reconectar solo cubre los valores de los tags,
  // no el diseño, así que aquí se vuelve a pedir el runtime y la pantalla.
  // Sin esto, un visor que perdió la red medio minuto se quedaba con un HMI
  // viejo y el cartel «En vivo» encendido.
  useEffect(() => {
    const alCambiar = (ev: Event) => {
      if (!(ev as CustomEvent).detail?.vivo) return;
      void sincronizarRuntime();
      if (pantallaId) void cargar(pantallaId);
    };
    window.addEventListener('hmi:conexion', alCambiar as EventListener);
    return () =>
      window.removeEventListener('hmi:conexion', alCambiar as EventListener);
  }, [pantallaId, cargar, sincronizarRuntime]);

  // Salir desde un VISOR abierto en un NAVEGADOR (otra dirección de la red).
  // Ahí no hay menú, y sin este botón no habría forma de cambiar de cuenta.
  const salir = useCallback(async () => {
    await cerrarSesion();
    navigate('/', { replace: true });
  }, [cerrarSesion, navigate]);

  // ── CERRAR SESIÓN EN LA VENTANA DEL PROGRAMA ──────────────────────────
  // Una cuenta que solo opera entra DIRECTO a esta vista dentro de la
  // ventana de Psi Core (en el visor siempre; en el servidor, las cuentas
  // sin permiso de diseño). No tiene menú al que volver, así que sin este
  // botón la única manera de entrar con otra cuenta era apagar el programa
  // desde el icono de junto al reloj y abrirlo otra vez (planta, dic 2026).
  //
  // Se enseña SOLO en la ventana del programa (`escritorio`), sea servidor o
  // visor. En un navegador no: quien abre la vista previa en un navegador
  // viene del propio Psi Core y sale desde su menú.
  //
  // Pregunta antes. Está pegado al de pantalla completa y se toca con el
  // dedo: un toque de más dejaría la pantalla de planta en el inicio de
  // sesión, y el operario puede no ser quien sabe la contraseña.
  const [preguntaSalir, setPreguntaSalir] = useState(false);
  const [saliendo, setSaliendo] = useState(false);
  const cerrarSesionEnVentana = useCallback(async () => {
    if (saliendo) return;
    setSaliendo(true);
    // La ventana vuelve a ser la de siempre ANTES de irse: con su marco y
    // sin preguntar al cerrar (ya no hay runtime en pantalla). Se pide aquí
    // y no se deja a la limpieza del efecto de arriba, porque lo que viene
    // después es una recarga y en una recarga esa limpieza no corre. Con un
    // tope de tiempo: que la ventana tarde en contestar no puede dejar a
    // nadie sin poder salir de su cuenta.
    if (escritorio) {
      const tope = new Promise<void>((r) => window.setTimeout(r, 2500));
      await Promise.race([
        (async () => {
          await escritorio.pantallaCompleta(false).catch(() => undefined);
          await escritorio.confirmarCierre(false).catch(() => undefined);
        })(),
        tope,
      ]);
    }
    await cerrarSesion();
    // Recarga en el inicio de sesión, no un cambio de ruta: quien entre
    // ahora es OTRA persona, y no puede heredar nada de la anterior que
    // siga en memoria (valores, permisos, el WebSocket abierto con su
    // sesión). Es lo mismo que hace la acción «salir» de un botón del HMI.
    window.location.replace('/');
  }, [saliendo, escritorio, cerrarSesion]);

  // Esc cierra la pregunta (y no saca de la pantalla completa: va primero).
  useEffect(() => {
    if (!preguntaSalir) return;
    const alPulsar = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || saliendo) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      setPreguntaSalir(false);
    };
    window.addEventListener('keydown', alPulsar, true);
    return () => window.removeEventListener('keydown', alPulsar, true);
  }, [preguntaSalir, saliendo]);

  // Respaldo para el caso local: dos pestañas del MISMO navegador, con el
  // backend caído. El evento `storage` solo se dispara en las otras pestañas.
  //
  // Ojo con la clave: el Diseñador escribe en `hmi.design.<pantalla>`, no en
  // `hmi.design`. Comparar contra la clave sin sufijo significaría que este
  // efecto no se dispara nunca.
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (!e.key || !e.key.startsWith('hmi.design')) return;
      if (e.key.endsWith(`.${pantallaId}`) || e.key === 'hmi.design') {
        setDesign(loadDesign(pantallaId));
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, [pantallaId]);

  const nombreActual =
    pantallas.find((p) => p.project_id === pantallaId)?.nombre ?? pantallaId;

  /**
   * Los dos segmentos de la barra.
   *
   *   `direccion` — dónde está la sección abierta: proyecto, pantalla y los
   *                 niveles por los que se ha bajado. SIN la vista actual,
   *                 que va en el segundo segmento.
   *   `titulo`    — la vista abierta.
   *   `nivel`     — de quién cuelga. El nivel más cercano por encima; si no
   *                 hay ninguno, la pantalla, que es el contenedor de todo.
   */
  const cabecera = useMemo(() => {
    const actual = ruta.length > 0 ? ruta[ruta.length - 1] : null;
    const ancestros = ruta.slice(0, -1);
    const nivelPadre = [...ancestros].reverse().find(esNivel);

    return {
      direccion: [
        nombreProyecto,
        nombreActual,
        ...ancestros.map((s) => s.label || s.id),
      ],
      titulo: actual ? actual.label || actual.id : nombreActual,
      nivel: actual
        ? nivelPadre
          ? nivelPadre.label || nivelPadre.id
          : nombreActual
        : '',
    };
  }, [nombreProyecto, nombreActual, ruta]);
  // Variable de cada widget por id, en O(1) (igual que en el Diseñador): con
  // muchos widgets y muchos tags, un `find` por widget en cada dato del PLC
  // era la parte más cara de repintar la pantalla.
  // El mismo índice que usa `resolverVariable` (y las pantallas empotradas):
  // un `Map` por lista, compartido. Antes se construía aquí OTRO con todas
  // las variables en cada lectura del PLC.
  const variablePorId = indice;

  // ¿Esta pantalla lleva navegación (menú, panel)? Si la lleva,
  // hasta que el menú publique su primera vista no se sabe qué sección
  // toca, y pintar «todo» mientras tanto es montar las 172 piezas de una
  // pantalla principal —cuarenta tarjetas con sus miniaturas— para tirar
  // tres cuartas partes un instante después. En ese hueco se pintan solo
  // las piezas de todas las vistas y la propia navegación, que es la que
  // tiene que montarse para decidir. Sin navegación, todo, como siempre.
  const conNavegacion = useMemo(
    () => (design?.widgets ?? []).some((w) => esWidgetDeNavegacion(w.kind)),
    [design]
  );

  // ── Lo que se dibuja en el lienzo ───────────────────────────────
  //
  // En un `useMemo` y no suelto en el JSX porque hace falta en dos sitios:
  // para pintarlo, y para decirle al servidor qué variables hay delante
  // (abajo). Las reglas son las de siempre.
  const panelAbierto = panel.abierta;
  // Los permisos de la cuenta cambian en caliente: hay que volver a filtrar.
  const revPermisos = useRevisionPermisos();
  const dibujados = useMemo(
    () =>
      (design?.widgets ?? [])
        .filter((w) => w.visible !== false)
        // Lo que ESTA cuenta no debe ver: los widgets que un Supervisor
        // marcó como ocultos para su categoría o para ella (Cuentas →
        // Permisos en el runtime). No está en el widget, así que el mismo
        // diseño sirve para todos.
        .filter((w) => estadoDeWidget(pantallaId, w.id) !== 'oculto')
        // Navegación: aquí SÍ se ocultan los de otras vistas. Es lo que ve
        // el operador, y ver a la vez el contenido de las tres secciones
        // amontonado no tendría ningún sentido.
        .filter((w) => {
          const v = (w.vista ?? '').trim();
          if (!v) return true;          // "En todas"
          // Aún sin vista: con navegación, solo el armazón (ver
          // `conNavegacion`); sin ella, todo.
          if (!vistaActiva) return !conNavegacion || esWidgetDeNavegacion(w.kind);
          if (v !== vistaActiva) return false;
          // Es de la sección abierta. Pero si el Panel de Sección está
          // enseñando OTRA pantalla por encima —abierta con uno de sus
          // botones—, los widgets de la sección se apartan: son vecinos del
          // panel, no están dentro de él, y quedarían dibujados encima de
          // la pantalla empotrada. Al volver al origen reaparecen tal cual.
          // Los de «En todas» (el menú, un logo, el propio panel) ya
          // salieron arriba y se quedan, y el Botón de Pantalla también: es
          // con lo que se vuelve.
          return !panelAbierto || sigueConPanelAbierto(w.kind);
        }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [design, vistaActiva, conNavegacion, panelAbierto, pantallaId, revPermisos]
  );
  // Un widget que es SOLO DIBUJO y pisa al de Alarmas no se queda con el
  // clic. La caja de un adorno llega más lejos de lo que pinta, y «Ver
  // todas» dejaba de responder justo en las pantallas donde esa caja le
  // caía encima. Ver puntero.ts. SIN `useMemo`: la función lleva su propia
  // caché (por lista y por versión de los ZIP cargados), y memorizarla aquí
  // dejaría el resultado viejo cuando un ZIP termina de cargarse.
  const sinPuntero = dejanPasarElPuntero(dibujados);

  // LO QUE HAY EN PANTALLA SE LEE PRIMERO. Con un programa de miles de
  // variables el PLC no deja monitorizarlas todas, y el servidor lee en cada
  // ciclo las que alguna vista le dice que tiene delante. Aquí van las del
  // lienzo; cada pantalla empotrada y cada faceplate declaran las suyas
  // (ver `services/tagsALaVista.ts`).
  useTagsALaVista(dibujados, !sinSesion);

  return (
    /* Todo lo de dentro sabe que es el runtime: ver `ContextoRuntime`. */
    <ContextoRuntime.Provider value>
    <div className="relative flex h-full w-full flex-col bg-tema-fondo">
      {/* Las ventanas de faceplate. Van aqui, en la raiz del runtime, y no
          dentro del lienzo: flotan sobre TODO —cabecera incluida— y no las
          recorta ni las escala el `transform` del lienzo. */}
      <CapaPopups />

      {/* La ventana de Alarmas: lo que abre «Ver todas» del widget de
          alarmas. Encima del proceso, sin salir de él. */}
      <VentanaAlarmas />

      {/* La pregunta antes de cerrar la sesión. Encima de todo, cabecera y
          faceplates incluidos. */}
      {preguntaSalir && sesion && (
        <div
          className="fixed inset-0 z-[10000] flex items-center justify-center bg-slate-900/50 p-4"
          onClick={() => {
            if (!saliendo) setPreguntaSalir(false);
          }}
        >
          <div
            role="alertdialog"
            aria-modal="true"
            aria-label="Cerrar sesión"
            data-pregunta-cerrar-sesion
            onClick={(e) => e.stopPropagation()}
            className="w-[440px] max-w-full rounded-xl border border-tema-borde-suave bg-tema-superficie p-6 text-tema-sobre-superficie shadow-2xl"
          >
            <div className="flex items-center gap-3">
              <LogOutIcon className="h-7 w-7 shrink-0 text-tema-primario" strokeWidth={2.25} />
              <p className="text-xl font-bold">¿Cerrar la sesión?</p>
            </div>
            <p className="mt-3 text-[15px] leading-relaxed text-tema-sobre-superficie-alt">
              Se cerrará la sesión de{' '}
              <b className="text-tema-sobre-superficie">{sesion.usuario}</b> y
              se volverá a la pantalla donde se pide usuario y contraseña.
              Psi Core sigue en marcha.
            </p>
            <div className="mt-6 flex justify-end gap-3">
              <button
                type="button"
                data-cerrar-sesion-no
                autoFocus
                disabled={saliendo}
                onClick={() => setPreguntaSalir(false)}
                className="min-h-[44px] rounded-lg border-2 border-tema-borde-suave bg-tema-superficie px-5 text-sm font-semibold text-tema-sobre-superficie transition hover:border-tema-primario active:scale-95 disabled:opacity-50"
              >
                Cancelar
              </button>
              <button
                type="button"
                data-cerrar-sesion-si
                disabled={saliendo}
                onClick={() => void cerrarSesionEnVentana()}
                className="flex min-h-[44px] items-center gap-2 rounded-lg border-2 border-tema-primario bg-tema-primario px-5 text-sm font-semibold text-tema-sobre-primario transition hover:opacity-90 active:scale-95 disabled:opacity-60"
              >
                {saliendo && <Loader2Icon className="h-4 w-4 animate-spin" />}
                Cerrar sesión
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Barra de operación ────────────────────────────────────
          Sin un solo control: es informativa de principio a fin. Lo único
          que se puede tocar en esta vista es el HMI. */}
      <header className="shrink-0 border-b border-tema-borde-suave bg-tema-superficie px-4">
        {/* Tres columnas en UNA fila de alto fijo: el logotipo, dónde estás
            y, a la derecha, los avisos y el reloj. Todo centrado en vertical.
            El alto no depende de lo que haya dentro: ver `ALTO_BARRA`. */}
        <div
          className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3"
          style={{ height: ALTO_BARRA }}
        >
        <div className="flex items-center gap-3">
          <Logo variante="barra" />
          <Separador />
        </div>

        {/* Dónde está el operador, y qué vista es —con el nivel del que
            cuelga—. */}
        <div className="min-w-0">
        <Ruta
          direccion={cabecera.direccion}
          titulo={cabecera.titulo}
          nivel={cabecera.nivel}
        />
        </div>

        {/* Tercera columna: los avisos y el reloj. */}
        <div className="flex shrink-0 items-center gap-3">
          {/* Lo que se ve NO viene del servidor. Decirlo no es un adorno: sin
              este aviso, una pantalla en caché es indistinguible de una en
              vivo, y alguien puede decidir algo mirando un diseño que ya no
              existe. */}
          {desfasado && !sinSesion && (
            <span
              className="flex items-center gap-1.5 rounded-md bg-tema-aviso-fondo px-2 py-1 text-[11px] font-semibold text-tema-sobre-aviso-fondo"
              title="No se pudo contactar con el servidor. Se muestra la última copia guardada en este navegador, que puede estar desfasada."
            >
              <AlertTriangleIcon className="h-3.5 w-3.5" />
              Copia local
            </span>
          )}

          {cargando && (
            <Loader2Icon className="h-3.5 w-3.5 animate-spin text-slate-400" />
          )}

          <PastillaEnVivo vivo={enVivo} />

          {/* El ⛶ del proyecto de ejemplo. Quita el marco del navegador y
              deja el sinóptico con todo el monitor; esta barra se queda,
              porque es la única forma de navegar que tiene el operario.

              Con BORDE y de 40 px (fue un icono suelto de 16): al lado de
              «EN VIVO» y del reloj no se veía, y con el dedo no se
              acertaba. Mide lo que la pastilla, para que hagan fila. */}
          <button
            type="button"
            onClick={() => void alternarPantallaCompleta()}
            title={
              pantallaCompleta
                ? 'Salir de pantalla completa (Esc)'
                : 'Pantalla completa (Esc para salir)'
            }
            aria-label={
              pantallaCompleta ? 'Salir de pantalla completa' : 'Pantalla completa'
            }
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border-2 border-tema-borde-suave bg-tema-superficie text-tema-sobre-superficie transition hover:border-tema-primario hover:text-tema-primario active:scale-95"
          >
            {pantallaCompleta ? (
              <MinimizeIcon className="h-6 w-6" strokeWidth={2.25} />
            ) : (
              <MaximizeIcon className="h-6 w-6" strokeWidth={2.25} />
            )}
          </button>

          {/* Cerrar sesión, SOLO en la ventana del programa (servidor o
              visor) y al lado del de pantalla completa, con su mismo alto y
              su mismo borde. Como el «Salir» del menú principal: el icono y
              la palabra. En un navegador no se dibuja. */}
          {escritorio && sesion && (
            <button
              type="button"
              data-cerrar-sesion
              onClick={() => setPreguntaSalir(true)}
              title={`Cerrar la sesión de ${sesion.usuario}`}
              aria-label="Cerrar sesión"
              className="flex h-10 shrink-0 items-center justify-center gap-2 rounded-lg border-2 border-tema-borde-suave bg-tema-superficie px-3 text-sm font-semibold text-tema-sobre-superficie transition hover:border-tema-primario hover:text-tema-primario active:scale-95"
            >
              <LogOutIcon className="h-5 w-5" strokeWidth={2.25} />
              Salir
            </button>
          )}

          <Reloj />

          {/* Un visor abierto en un NAVEGADOR (otra dirección de la red, sin
              la ventana del programa): este icono es su única forma de
              salir de la cuenta, y se queda como estaba. En la ventana del
              programa lo sustituye el botón de arriba. */}
          {esVisor && sesion && !escritorio && (
            <button
              type="button"
              onClick={() => void salir()}
              title={`Salir (${sesion.usuario})`}
              aria-label="Cerrar sesión"
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-tema-sobre-superficie-alt transition hover:text-tema-primario"
            >
              <LogOutIcon className="h-4 w-4" />
            </button>
          )}
        </div>

        </div>
      </header>

      {/* Ya no hace falta un botón flotante para salir: la barra sigue ahí y
          su propio botón hace las dos cosas. */}

      {/* ── El lienzo ─────────────────────────────────────────────── */}
      {/* `overflow-hidden` y no `auto`: ahora el sinóptico SIEMPRE cabe, así
          que una barra de desplazamiento aquí sólo podría significar que el
          cálculo de escala se ha equivocado. Que se note. */}
      <div
        ref={hueco}
        className="mp-scroll mp-scroll-dark flex min-h-0 flex-1 items-center justify-center overflow-hidden"
      >
        {sinSesion ? (
          <div className="max-w-md text-center text-sm text-slate-500 dark:text-slate-400">
            <p className="font-semibold text-slate-700 dark:text-slate-200">
              Esta pestaña no tiene sesión iniciada
            </p>
            <p className="mt-2 text-xs leading-relaxed">
              La sesión vive en el navegador que la abrió. Si estabas usando
              la aplicación de escritorio y has copiado esta dirección a otro
              navegador, aquí eres otra persona distinta para el servidor.
            </p>
            <p className="mt-2 text-xs leading-relaxed">
              Entra desde este mismo navegador y vuelve a abrir la vista.
            </p>
            <a
              href="/"
              className="mt-4 inline-block rounded-lg bg-siemens px-4 py-2 text-xs font-semibold text-white transition hover:opacity-90"
            >
              Ir al inicio de sesión
            </a>
          </div>
        ) : !design || design.widgets.length === 0 ? (
          <div className="max-w-sm text-center text-sm text-slate-500 dark:text-slate-400">
            {sinCatalogo && !pantallaId ? (
              <>
                <p className="font-semibold">No se pudo abrir el HMI</p>
                <p className="mt-1 text-xs leading-relaxed">
                  El servidor no responde, así que no se sabe por qué pantalla
                  arranca este proyecto. Comprueba que el servicio está en
                  marcha y vuelve a cargar.
                </p>
              </>
            ) : cargando ? (
              <span className="flex items-center justify-center gap-2">
                <Loader2Icon className="h-4 w-4 animate-spin" />
                {nombreActual ? `Cargando «${nombreActual}»…` : 'Cargando…'}
              </span>
            ) : (
              <>
                <p className="font-semibold">«{nombreActual}» está vacía</p>
                <p className="mt-1 text-xs leading-relaxed">
                  Es la pantalla por la que arranca el HMI. Arrastra widgets
                  sobre su lienzo en el Diseñador y vuelve aquí.
                </p>
              </>
            )}
          </div>
        ) : (
          /* El envoltorio ocupa el tamaño YA ESCALADO. Sin él, el navegador
             seguiría reservando el tamaño original —`transform` no cambia la
             caja de maquetación— y el centrado saldría torcido con barras de
             desplazamiento fantasma. */
          <div
            style={{
              width: design.canvas.width * escala,
              height: design.canvas.height * escala,
            }}
          >
          <div
            // SIN `rounded-*`, igual que en el Diseñador: esto es la pantalla
            // del panel. Redondearla aquí y no allí, además, haría que el
            // operador viera algo distinto de lo que se diseñó.
            //
            // El fondo elegido en el Diseñador manda; si no hay ninguno se cae
            // en el color del tema.
            className={`relative shrink-0 overflow-hidden shadow-xl ${
              design.canvas.fondo ? '' : 'bg-tema-superficie'
            }`}
            style={{
              width: design.canvas.width,
              height: design.canvas.height,
              background: design.canvas.fondo || undefined,
              // El lienzo mantiene su tamaño CSS real y sólo se escala al
              // pintar: los widgets siguen midiendo lo que se diseñó.
              transform: `scale(${escala})`,
              transformOrigin: 'top left',
            }}
          >
            {dibujados.map((w) => {
                // El adorno que pisa al widget de Alarmas deja pasar el
                // clic: ver `sinPuntero`, arriba.
                const dejaPasar = sinPuntero.has(w.id);
                // Se ve, pero esta cuenta no puede operarlo.
                const bloqueado = estadoDeWidget(pantallaId, w.id) === 'bloqueado';
                const dibujo = (
                  <WidgetRenderer
                    widget={w}
                    variable={
                      w.variableId ? variablePorId.get(idRealDeEnlace(w.variableId)) : undefined
                    }
                    // Aquí el widget se OPERA: el trend escucha el arrastre
                    // para moverse en el tiempo. En el Diseñador no, porque
                    // allí el arrastre sirve para colocarlo.
                    interactivo
                    resolver={resolverVariable}
                    dejaPasar={dejaPasar}
                  />
                );
                return (
                  <div
                    key={w.id}
                    style={{
                      position: 'absolute',
                      left: w.x,
                      top: w.y,
                      width: w.width,
                      height: w.height,
                      pointerEvents: dejaPasar ? 'none' : undefined,
                    }}
                  >
                    {bloqueado ? <Bloqueado>{dibujo}</Bloqueado> : dibujo}
                  </div>
                );
              })}
          </div>
          </div>
        )}
      </div>
    </div>
    </ContextoRuntime.Provider>
  );
}
