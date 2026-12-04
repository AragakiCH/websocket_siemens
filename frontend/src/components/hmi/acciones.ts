// =========================================================================
// acciones.ts
// Qué hace un widget cuando el operario lo pulsa.
//
// EL AGUJERO QUE TAPA
// Hasta ahora el HMI sólo leía. El backend sabía escribir desde hace tiempo
// (`POST /escritura`, con lista blanca y auditoría), pero ningún widget lo
// llamaba: el botón no tenía acciones y el interruptor sólo se pintaba — se
// movía en pantalla y el PLC ni se enteraba. Un HMI que no puede mandar nada
// no es un HMI, es un visor.
//
// LAS TRES PRIMERAS, Y POR QUÉ ESTAS
// `escribir`, `alternar` e `incrementar` cubren de una vez casi todo lo que
// TIA Portal reparte en funciones distintas —SetValue, SetBit, ResetBit,
// InvertBit, IncreaseTag, DecreaseTag— y lo que WebIQ llama `write-item`,
// `item-toggle` e `increment-item-value`. Con estas tres, un panel puede
// operar.
//
// LO QUE NO SE INVENTA AQUÍ
// La validación de verdad la hace el servidor: lista blanca, límites, tipo
// del tag y auditoría de quién escribió qué. Este módulo no la duplica, sólo
// arma la petición. Duplicar reglas de seguridad en el cliente es la forma
// segura de que las dos versiones se separen.
// =========================================================================
import { escribir, partirId } from '../../services/escrituraApi';
import type { PlcVariable } from '../../models/plc';
import { reconocerTodas } from '../../services/alarmasRuntimeApi';
import { logout } from '../../services/authApi';
import { leerTemas, guardarTemas } from '../../services/temaApi';
import {
  setVistaActiva,
  abrirEnPanel,
  volverPanel,
  irAlOrigenPanel,
  GRUPO_POR_DEFECTO,
} from './custom/navegacion/store';
import { abrirPopup, cerrarPopup, cerrarTodos } from './custom/faceplate/popups';
import { ClavePermiso, motivoSinPermiso, puede } from '../../services/permisosRuntime';
import { notificar } from './custom/recetas/avisos';
import { PREFIJO_PARAM } from '../../utils/designStorage';
import { idFinalDeSalida } from '../../utils/enlaces';
import { PREFIJO_SALIDA } from '../../utils/funciones';
import type { HmiWidget } from '../../models/widget';

export type TipoAccion =
  | 'ninguna'
  // Escriben en el PLC.
  | 'escribir'
  | 'alternar'
  | 'incrementar'
  // No escriben: mandan sobre la propia aplicación.
  | 'reconocer-alarmas'
  | 'ir-a-seccion'
  // Lo que enseña el Panel de Sección, por encima de su sección.
  | 'abrir-en-panel'
  | 'volver-panel'
  | 'modo-color'
  | 'tema'
  | 'aviso'
  | 'salir'
  // Ventanas de faceplate.
  | 'abrir-faceplate'
  | 'cerrar-faceplate';

/** Las que tocan el PLC. Son las que piden tag y lista blanca. */
export const ACCIONES_DE_PLC: TipoAccion[] = ['escribir', 'alternar', 'incrementar'];

/**
 * Lo que la acción necesita de React y no puede importar.
 *
 * Cambiar el modo de color es del contexto de la aplicación, no una función
 * suelta. Pasándolo aquí, este módulo sigue siendo una función normal —que se
 * puede leer y razonar sin montar nada— en vez de un hook.
 */
export interface EntornoAccion {
  setModoColor?: (modo: 'light' | 'dark' | 'auto') => void;
  /**
   * Traduce un id de variable al valor que tiene AHORA.
   *
   * ── POR QUÉ HIZO FALTA ───────────────────────────────────────────────
   * «Alternar» y «Sumar o restar» leen antes de escribir. Hasta ahora ese
   * valor de partida era el de la variable PRINCIPAL del widget, que es lo
   * que tenía a mano quien llamaba. Y casi siempre coincidía con el tag de la
   * acción, así que funcionaba… casi siempre.
   *
   * El día que no coincide —variable principal `A`, tag de la acción `B`— el
   * botón invertía el valor de `A` y lo escribía en `B`. Sin error, sin
   * aviso: el bit se quedaba donde estaba y volvías a pulsar. Justo lo que no
   * puede pasar con un mando de planta.
   *
   * Y con un widget importado en ZIP el problema deja de ser raro y pasa a
   * ser el caso NORMAL: un widget decorativo (`accepts: []`) no tiene
   * variable principal, así que no habría valor de partida nunca.
   *
   * Con esto, el valor de partida se busca por el tag AL QUE SE VA A
   * ESCRIBIR, que es el único que tiene sentido. Va en el entorno y no como
   * parámetro porque quién sabe resolver un id depende de dónde se dibuje:
   * en la Vista previa es buscar por id, y dentro de un faceplate hay que
   * cambiar antes `param:x` por el tag de esa instancia.
   *
   * Ausente = se usa el valor que llegue en `actual`, como siempre.
   */
  resolver?: (variableId: string | null | undefined) => PlcVariable | undefined;
  /**
   * Los tags de la instancia de faceplate que envuelve a este widget, si la
   * hay. Es lo que permite que un boton DENTRO de un faceplate abra otro
   * pasandole los mismos tags. Ver `faceplate/contexto.ts`.
   */
  mapaTags?: Record<string, string>;
  /**
   * El widget que ejecuta la acción. Para traducir `salida:x` —otra
   * variable del mismo widget— al tag al que apunta.
   */
  widget?: HmiWidget;
}

export interface AccionWidget {
  tipo: TipoAccion;
  /** `plc|tag`, el mismo id que usan las variables de la vista. */
  tag: string;
  /** Para `escribir`: lo que se manda. Texto, número o booleano. */
  valor?: string | number | boolean;
  /** Para `incrementar`: cuánto. Negativo para restar. */
  paso?: number;
  /** Pedir confirmación antes de mandar. */
  confirmar?: boolean;
  /** El texto de esa confirmación, o el aviso de la acción `aviso`. */
  mensaje?: string;
  /** Para `ir-a-seccion`. */
  seccion?: string;
  /** Grupo de navegación: `ir-a-seccion`, `abrir-en-panel` y `volver-panel`. */
  grupo?: string;
  /**
   * Para `abrir-en-panel`: el `project_id` de la pantalla que el Panel de
   * Sección de ese grupo pasa a enseñar. Se guarda el id y no el nombre, por
   * lo mismo que en `Seccion.pantalla`: el nombre se puede cambiar, el id no.
   */
  pantalla?: string;
  /**
   * Para `volver-panel`: directo al origen (lo que la sección enseña por sí
   * sola) en vez de un solo paso atrás.
   */
  alOrigen?: boolean;
  /** Para `modo-color`. */
  modo?: 'light' | 'dark' | 'auto';
  /** Para `tema`: el id del tema que pasa a estar activo. */
  temaId?: string;

  // ── Ventanas de faceplate ───────────────────────────────────
  /**
   * Para `abrir-faceplate`: el `project_id` de la pantalla marcada como tipo.
   *
   * No se llama `tipo` porque ese nombre ya lo lleva el tipo de ACCION, y dos
   * campos `tipo` en el mismo objeto es una confusion garantizada la primera
   * vez que alguien lea este fichero con prisa.
   */
  faceplate?: string;
  /**
   * Que tag va en cada parametro del tipo.
   *
   * Un valor puede ser un tag (`plc1|DB.run`) o, si este boton vive dentro de
   * otro faceplate, un parametro suyo (`param:motor`). Lo segundo se traduce
   * al ejecutar, con los tags de la instancia que lo envuelve.
   */
  params?: Record<string, string>;
  /** Lo que se lee en la barra de la ventana. */
  titulo?: string;
  /** 0 = el tamano con el que se dibujo el tipo. */
  ancho?: number;
  alto?: number;
  /** Con velo detras, que bloquea el resto de la pantalla. */
  modal?: boolean;
  /** Para `cerrar-faceplate`: todas, en vez de solo la de arriba. */
  cerrarTodas?: boolean;
}

export const ACCION_VACIA: AccionWidget = {
  tipo: 'ninguna',
  tag: '',
  paso: 1,
  confirmar: false,
  mensaje: '',
};

// =========================================================================
// SÓLO LECTURA / LECTURA Y ESCRITURA
//
// Un interruptor por widget, no por tipo de widget. Vive en `config.escritura`
// —al lado de la acción, no dentro— porque no es una acción: es en qué modo
// está ese objeto. La acción es qué pasa al pulsarlo; esto es si el objeto
// admite que le metan mano.
//
// POR QUÉ ESTÁ AQUÍ Y NO EN CADA WIDGET
// Empezó siendo un campo privado de «Valor con Unidad» (`config.modo`). En
// cuanto un segundo widget lo necesitó —un ZIP con su propio campo de
// entrada— había dos opciones: copiar el campo, o compartirlo. Copiarlo son
// dos verdades sobre lo mismo y una pregunta sin respuesta buena el día que
// discrepen. Así que se comparte, y el panel de Acción —que lo tienen todos
// los widgets— es donde se edita.
//
// POR DEFECTO, SÓLO LECTURA
// Un diseño guardado antes de que esto existiera no puede volverse escribible
// porque alguien actualizó el programa. Abrir mandos de planta sin que nadie
// lo pida es exactamente lo que la lista blanca existe para impedir.
// =========================================================================

/**
 * ¿Este widget admite que se escriba en su variable?
 *
 * `config.escritura` es el campo de hoy. `config.modo === 'escritura'` es el
 * de «Valor con Unidad» de antes, y se sigue leyendo para que los diseños ya
 * guardados con ese widget en modo entrada NO se queden mudos de golpe: el
 * primer guardado con el Inspector abierto los pasa al campo nuevo.
 */
export function permiteEscritura(config: any): boolean {
  const c = config ?? {};
  if (typeof c.escritura === 'boolean') return c.escritura;
  return c.modo === 'escritura';
}

export function leerAccion(config: any): AccionWidget {
  const a = config?.accion ?? {};
  const conocidas: TipoAccion[] = [
    'escribir', 'alternar', 'incrementar',
    'reconocer-alarmas', 'ir-a-seccion', 'abrir-en-panel', 'volver-panel',
    'modo-color', 'tema', 'aviso', 'salir',
    'abrir-faceplate', 'cerrar-faceplate',
  ];
  const tipo: TipoAccion = conocidas.includes(a.tipo) ? a.tipo : 'ninguna';
  return {
    tipo,
    tag: typeof a.tag === 'string' ? a.tag : '',
    valor: a.valor,
    paso: typeof a.paso === 'number' && Number.isFinite(a.paso) ? a.paso : 1,
    confirmar: !!a.confirmar,
    mensaje: typeof a.mensaje === 'string' ? a.mensaje : '',
    seccion: typeof a.seccion === 'string' ? a.seccion : '',
    grupo: typeof a.grupo === 'string' && a.grupo ? a.grupo : GRUPO_POR_DEFECTO,
    pantalla: typeof a.pantalla === 'string' ? a.pantalla : '',
    alOrigen: !!a.alOrigen,
    modo: ['light', 'dark', 'auto'].includes(a.modo) ? a.modo : 'auto',
    temaId: typeof a.temaId === 'string' ? a.temaId : '',
    faceplate: typeof a.faceplate === 'string' ? a.faceplate : '',
    params: leerParams(a.params),
    titulo: typeof a.titulo === 'string' ? a.titulo : '',
    ancho: Number.isFinite(a.ancho) ? Number(a.ancho) : 0,
    alto: Number.isFinite(a.alto) ? Number(a.alto) : 0,
    modal: !!a.modal,
    cerrarTodas: !!a.cerrarTodas,
  };
}

/** Solo pares texto→texto. Lo demas no significa nada como tag. */
function leerParams(x: any): Record<string, string> {
  const r: Record<string, string> = {};
  if (x && typeof x === 'object') {
    for (const [k, v] of Object.entries(x)) {
      if (typeof v === 'string') r[k] = v;
    }
  }
  return r;
}

/**
 * ¿Este widget hace algo al pulsarlo?
 *
 * Las de PLC necesitan tag; `ir-a-seccion` necesita sección. Las demás se
 * bastan solas. Sin esta distinción, un botón de «Reconocer alarmas» se
 * quedaría mudo por no tener un tag que no le hace ninguna falta.
 */
export const tieneAccion = (a: AccionWidget): boolean => {
  if (a.tipo === 'ninguna') return false;
  if (ACCIONES_DE_PLC.includes(a.tipo)) return !!a.tag;
  if (a.tipo === 'ir-a-seccion') return !!a.seccion;
  // Abrir en el panel necesita saber qué; volver no, siempre es «lo de antes».
  if (a.tipo === 'abrir-en-panel') return !!a.pantalla;
  // Cerrar no necesita decir cual: la de arriba. Abrir si necesita el tipo,
  // porque una ventana sin contenido no es nada.
  if (a.tipo === 'abrir-faceplate') return !!a.faceplate;
  return true;
};

/**
 * El valor que hay que mandar, a partir del que hay ahora.
 *
 * Separado de la ejecución para poder razonarlo —y probarlo— sin red de por
 * medio. Devuelve `null` cuando no hay nada que mandar, que NO es lo mismo
 * que mandar cero.
 */
export function valorAEscribir(
  accion: AccionWidget,
  actual: PlcVariable | undefined
): unknown | null {
  switch (accion.tipo) {
    case 'escribir':
      return accion.valor ?? null;

    case 'alternar': {
      // Sin lectura previa no se alterna: escribir «true» a ciegas sobre un
      // bit que ya estaba en true no es alternar, es imponer. Y en un mando
      // de planta esa diferencia importa.
      if (!actual) return null;
      const v = actual.value;
      // Variable conocida pero sin valor (PLC sin conexión): tampoco hay
      // lectura previa.
      if (v === null || v === undefined) return null;
      if (typeof v === 'boolean') return !v;
      return Number(v) ? 0 : 1;
    }

    case 'incrementar': {
      if (!actual || actual.value === null || actual.value === undefined) return null;
      const n = typeof actual.value === 'number' ? actual.value : Number(actual.value);
      if (!Number.isFinite(n)) return null;
      return n + (accion.paso ?? 1);
    }

    default:
      return null;
  }
}

/** Lo que se le pregunta al operario antes de mandar. */
export function textoConfirmacion(
  accion: AccionWidget,
  valor: unknown,
  etiqueta: string
): string {
  if (accion.mensaje) return accion.mensaje;
  if (ACCIONES_DE_PLC.includes(accion.tipo)) {
    const nombre = etiqueta || accion.tag;
    return `¿Escribir ${JSON.stringify(valor)} en «${nombre}»?`;
  }
  if (accion.tipo === 'reconocer-alarmas') {
    return '¿Reconocer TODAS las alarmas pendientes?';
  }
  if (accion.tipo === 'salir') return '¿Cerrar la sesión?';
  return '¿Continuar?';
}

export interface ResultadoAccion {
  ok: boolean;
  /** Qué se mandó, para poder decirlo. */
  valor?: unknown;
  error?: string;
}

/**
 * Ejecuta la acción.
 *
 * Devuelve el resultado en vez de lanzar: quien llama es un manejador de
 * clic, y una excepción ahí se pierde en la consola sin que el operario se
 * entere de que su orden no salió.
 */
export async function ejecutarAccion(
  accion: AccionWidget,
  actual: PlcVariable | undefined,
  etiqueta = '',
  entorno: EntornoAccion = {}
): Promise<ResultadoAccion> {
  if (!tieneAccion(accion)) return { ok: false, error: 'Sin acción configurada.' };

  // Lo que ESTA cuenta no puede hacer (Cuentas → Permisos en el runtime) se
  // dice antes que nada: no tiene sentido preguntar «¿Escribir 1 en…?» a
  // quien no puede escribir. El aviso va abajo de la pantalla, como los de
  // las recetas, y no dentro del widget: en un botón de 80 px el texto no
  // cabía y solo se leía el final. Se devuelve sin `error` para que el
  // widget no pinte además el suyo. El servidor lo vuelve a comprobar.
  const haceFalta: ClavePermiso | null = ACCIONES_DE_PLC.includes(accion.tipo)
    ? 'plc.escribir'
    : accion.tipo === 'abrir-faceplate'
      ? 'faceplate.abrir'
      : accion.tipo === 'reconocer-alarmas'
        ? 'alarma.reconocer'
        : null;
  if (haceFalta && !puede(haceFalta)) {
    notificar(motivoSinPermiso(haceFalta), 'aviso', 7000);
    return { ok: false, error: '' };
  }

  // La confirmación se pregunta ANTES de nada, y es común a todas. Antes sólo
  // la tenían las escrituras; reconocer todas las alarmas de golpe o cerrar
  // la sesión de un panel en marcha merecen la misma pregunta.
  //
  // `confirm` y no un modal propio: es una orden, y el diálogo del navegador
  // bloquea de verdad; uno casero se esquiva con un segundo clic.
  // El valor de partida de las acciones que leen antes de escribir. Se busca
  // por el tag DE LA ACCIÓN; ver `EntornoAccion.resolver`. Si no hay
  // resolutor, o el tag no está entre las variables leídas, se cae a `actual`,
  // que es el comportamiento de siempre.
  const base = ACCIONES_DE_PLC.includes(accion.tipo)
    ? entorno.resolver?.(accion.tag) ?? actual
    : actual;

  if (accion.confirmar && accion.tipo !== 'aviso') {
    const previo = ACCIONES_DE_PLC.includes(accion.tipo)
      ? valorAEscribir(accion, base)
      : null;
    if (!window.confirm(textoConfirmacion(accion, previo, etiqueta))) {
      return { ok: false, error: '' };
    }
  }

  // ── Las que NO escriben en el PLC ────────────────────────────
  try {
    switch (accion.tipo) {
      case 'aviso':
        window.alert(accion.mensaje || 'Aviso');
        return { ok: true };

      case 'ir-a-seccion':
        // La MISMA función que el menú, las pestañas de la barra y la
        // Tarjeta de Acceso: cuatro mandos de una sola navegación, que se
        // sincronizan solos porque comparten estado.
        setVistaActiva(accion.grupo || GRUPO_POR_DEFECTO, accion.seccion || '');
        return { ok: true };

      case 'abrir-en-panel':
        // El mismo historial que usan los botones del propio Panel de
        // Sección y sus flechas: un botón suelto del lienzo y uno de la
        // barra del panel abren por el mismo sitio y se deshacen igual.
        abrirEnPanel(accion.grupo || GRUPO_POR_DEFECTO, accion.pantalla || '');
        return { ok: true };

      case 'volver-panel':
        // Pensado para un botón «Volver» colocado DENTRO de la pantalla que el
        // panel enseña: corre con la pantalla de fuera como actual, así que
        // actúa sobre el panel que lo contiene sin saber nada de él.
        if (accion.alOrigen) irAlOrigenPanel(accion.grupo || GRUPO_POR_DEFECTO);
        else volverPanel(accion.grupo || GRUPO_POR_DEFECTO);
        return { ok: true };

      case 'modo-color':
        if (!entorno.setModoColor) {
          return { ok: false, error: 'El modo de color no está disponible aquí.' };
        }
        entorno.setModoColor(accion.modo ?? 'auto');
        return { ok: true };

      case 'tema': {
        // Cambiar el tema ACTIVO de la instalación. Se relee antes de
        // escribir para mandar la versión buena: si otro lo tocó mientras
        // tanto, el servidor responde 409 y este botón no tiene forma de
        // preguntarle nada a nadie.
        const doc = await leerTemas();
        if (!doc.temas.some((x) => x.id === accion.temaId)) {
          return { ok: false, error: `El tema «${accion.temaId}» ya no existe.` };
        }
        await guardarTemas(doc.temas, accion.temaId!, doc.version);
        return { ok: true };
      }

      case 'abrir-faceplate': {
        // Los parametros se resuelven AQUI y no en la ventana: lo que se
        // apila son tags de verdad. Asi el popup no necesita saber nada de
        // quien lo abrio, y dos ventanas del mismo tipo con equipos distintos
        // se distinguen por su contenido y no por su procedencia.
        const params: Record<string, string> = {};
        for (const [k, v0] of Object.entries(accion.params ?? {})) {
          // `salida:x`: una variable de ESTE widget → el tag al que apunta.
          // Si es una salida en modo función sin tag, queda sin asignar.
          const v = v0.startsWith(PREFIJO_SALIDA)
            ? idFinalDeSalida(entorno.widget, v0) ?? ''
            : v0;
          const real = v.startsWith(PREFIJO_PARAM)
            ? entorno.mapaTags?.[v.slice(PREFIJO_PARAM.length)]
            : v;
          // Un parametro sin resolver se deja FUERA, no vacio: dentro, el
          // widget pintara «—» en vez de un cero de mentira.
          if (real) params[k] = real;
        }
        abrirPopup({
          tipo: accion.faceplate!,
          titulo: accion.titulo || '',
          params,
          ancho: accion.ancho || 0,
          alto: accion.alto || 0,
          modal: !!accion.modal,
        });
        return { ok: true };
      }

      case 'cerrar-faceplate':
        if (accion.cerrarTodas) cerrarTodos();
        else cerrarPopup();
        return { ok: true };

      case 'reconocer-alarmas':
        await reconocerTodas();
        return { ok: true };

      case 'salir':
        await logout();
        // Recargar y no navegar: cerrar sesión tiene que dejar la aplicación
        // como recién abierta, sin estado de la sesión anterior en memoria.
        window.location.href = '/';
        return { ok: true };
    }
  } catch (e: any) {
    return { ok: false, error: e?.message ?? 'No se pudo completar la acción.' };
  }

  // ── Las que escriben en el PLC ───────────────────────────────
  const valor = valorAEscribir(accion, base);
  if (valor === null) {
    return {
      ok: false,
      error:
        accion.tipo === 'escribir'
          ? 'La acción no tiene valor que escribir.'
          : 'No hay lectura del tag todavía, así que no se puede calcular el ' +
            'valor nuevo. Comprueba que el PLC está en línea.',
    };
  }

  const { plc_id, tag } = partirId(accion.tag);
  if (!plc_id) {
    return {
      ok: false,
      error: `«${accion.tag}» no identifica un PLC, así que no se puede escribir.`,
    };
  }

  try {
    await escribir([{ plc_id, tag, valor }]);
    return { ok: true, valor };
  } catch (e: any) {
    return { ok: false, error: e?.message ?? 'No se pudo escribir.' };
  }
}
