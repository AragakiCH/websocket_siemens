// =========================================================================
// escrituraApi.ts
// Mandar valores al PLC desde la vista.
//
// POR QUÉ NO EXISTÍA
// Hasta ahora el HMI sólo LEÍA. El backend sabía escribir desde hace tiempo
// (`POST /escritura`, con lista blanca y auditoría), pero ningún widget lo
// llamaba: el botón no tenía acciones y el interruptor sólo se pintaba — se
// movía en pantalla y el PLC ni se enteraba.
//
// LA LISTA BLANCA NO ES UN ADORNO
// El backend sólo escribe tags dados de alta en `/escritura/permitidos`, con
// sus límites. Aquí se lee esa lista para OFRECER sólo lo habilitado: dejar
// configurar un botón contra un tag que el servidor va a rechazar es un fallo
// que no se descubre en el Diseñador sino en planta, pulsando.
//
// La comprobación de verdad la sigue haciendo el servidor. Esto es comodidad,
// no seguridad: quien llame al endpoint a mano se topa con la misma barrera.
// =========================================================================
import { fetchAuth } from './authApi';

/** Un tag habilitado para escritura, con sus límites. */
export interface TagPermitido {
  plc_id: string;
  tag: string;
  minimo?: number | null;
  maximo?: number | null;
  descripcion?: string;
}

export interface RespuestaPermitidos {
  tags: TagPermitido[];
  num_tags: number;
  por_plc?: Record<string, number>;
}

/** Los tags que el servidor acepta escribir. */
export async function listarPermitidos(): Promise<TagPermitido[]> {
  const d: RespuestaPermitidos = await fetchAuth('/escritura/permitidos');
  return d.tags ?? [];
}

export interface UnaEscritura {
  plc_id: string;
  tag: string;
  valor: unknown;
}

/**
 * Escribe uno o varios tags.
 *
 * Varios a la vez son ATÓMICOS del lado del servidor: si uno falla, los ya
 * escritos se restauran. Por eso conviene mandarlos juntos cuando forman una
 * misma orden —una consigna y su bit de validación— en vez de encadenar dos
 * llamadas y arriesgarse a dejar el PLC a medias.
 */
export async function escribir(
  escrituras: UnaEscritura[],
  opciones: {
    /**
     * Solo los widgets de receta: la base donde están sus recetas. Con ella
     * el servidor comprueba que el tag es un elemento de receta, que es lo
     * que deja escribir a quien tiene permiso de recetas pero no el de
     * operar el resto (Cuentas → Permisos en el runtime).
     */
    dbRecetas?: string;
  } = {}
): Promise<any> {
  try {
    return await fetchAuth('/escritura', {
      method: 'POST',
      body: JSON.stringify(
        opciones.dbRecetas ? { escrituras, db_recetas: opciones.dbRecetas } : { escrituras }
      ),
    });
  } catch (e: any) {
    // Un 403 puede querer decir que la lista blanca cambió y esta vista aún
    // no lo sabe (alguien quitó el tag desde otro equipo). Se vuelve a pedir
    // para que las marcas y los avisos digan lo mismo que el servidor.
    if (e?.status === 403) void revalidarPermitidos();
    throw e;
  }
}

/**
 * El id que usa la vista para un tag (`plc|tag`), partido en sus dos mitades.
 *
 * `RealPLCService` guarda los valores bajo `${plc}|${tag}` y ése es el
 * `variableId` que llevan los widgets. El endpoint, en cambio, quiere los dos
 * campos por separado. Esta función es la costura entre ambos.
 *
 * Un id sin `|` se devuelve con el PLC vacío en lugar de reventar: así el
 * Inspector puede avisar de que ese enlace no sirve para escribir, que es más
 * útil que una excepción a mitad de un clic.
 */
export function partirId(variableId: string): { plc_id: string; tag: string } {
  const i = variableId.indexOf('|');
  if (i < 0) return { plc_id: '', tag: variableId };
  return { plc_id: variableId.slice(0, i), tag: variableId.slice(i + 1) };
}

/** El id de la vista a partir de las dos mitades. */
export const unirId = (plc_id: string, tag: string) => `${plc_id}|${tag}`;

// =========================================================================
// LA CACHÉ DE LA LISTA BLANCA
//
// Vive aquí y no en el widget que la estrenó. Un sinóptico puede llevar veinte
// campos de entrada; sin caché serían veinte peticiones idénticas al abrir la
// pantalla, por la misma red que lleva los datos del proceso. Se pide una vez
// y la comparten todos.
//
// Y al estar aquí la comparten TAMBIÉN los demás: el inspector de acciones y
// la pantalla de configuración. Con una caché por fichero, habilitar un tag
// dejaba al widget enseñando la lista vieja hasta que alguien recargaba.
//
// Aunque quedara vieja no se rompe nada: el servidor valida cada escritura por
// su cuenta. Lo único que se perdería es el aviso anticipado.
// =========================================================================
//
// LA COPIA CADUCA, Y EL SERVIDOR AVISA (1.6.1)
// Antes esta copia se pedía una vez y duraba lo que durase la pestaña: solo
// la tiraba `olvidarPermitidos()`, que solo se llama desde ESTA pestaña al
// habilitar o quitar un tag. Si la lista cambiaba por cualquier otro camino
// —otro equipo, otra ventana, importar un proyecto— aquí el tag seguía
// saliendo como «no habilitado para escritura» hasta recargar, o hasta que
// alguien lo quitaba y lo volvía a poner en Configuración (que era lo que
// tiraba la copia). Ahora:
//   · el servidor avisa por el WebSocket cada vez que la lista cambia
//     (`config.updated` · `escritura`) y todas las vistas la vuelven a pedir;
//   · por si ese aviso se pierde (socket caído en ese momento), la copia se
//     contrasta con el servidor al volver a la ventana, al recuperar la
//     conexión, y se da por vieja a los 30 s.
// =========================================================================
let cachePermitidos: TagPermitido[] | null = null;
let cacheEn = 0;
let enVuelo: Promise<TagPermitido[]> | null = null;

/** Lo que una copia tarda en darse por vieja aunque nadie haya avisado. */
const VIGENCIA_MS = 30_000;
/** Al volver a la ventana no se contrasta si se acaba de hacer. */
const MIN_ENTRE_CONTRASTES_MS = 3_000;

/** Lo que distingue una lista de otra: tags y límites, en orden estable. */
function firma(l: TagPermitido[]): string {
  return l
    .map((x) => `${x.plc_id}|${x.tag}|${x.minimo ?? ''}|${x.maximo ?? ''}|${x.descripcion ?? ''}`)
    .sort()
    .join('\n');
}

function pedirLista(): Promise<TagPermitido[]> {
  if (!enVuelo) {
    // Con qué se compara la respuesta: si había copia y la nueva es distinta,
    // hay vistas enseñando la vieja y se les avisa. Una vez por petición, no
    // una por cada widget que la estuviera esperando.
    const antes = cachePermitidos ? firma(cachePermitidos) : null;
    const esta: Promise<TagPermitido[]> = listarPermitidos()
      .then((l) => {
        // Si entre tanto alguien tiró la caché, esta respuesta puede ser de
        // ANTES del cambio: no se guarda, y quien la pidió vuelve a preguntar
        // al recibir el aviso.
        if (enVuelo === esta) {
          cachePermitidos = l;
          cacheEn = Date.now();
          if (antes !== null && firma(l) !== antes) avisarCambio();
        }
        return l;
      })
      .finally(() => {
        if (enVuelo === esta) enVuelo = null;
      });
    enVuelo = esta;
  }
  return enVuelo;
}

/** La lista blanca, de la caché si está y es reciente; si no, del servidor. */
export function permitidosCacheados(): Promise<TagPermitido[]> {
  if (cachePermitidos && Date.now() - cacheEn < VIGENCIA_MS) {
    return Promise.resolve(cachePermitidos);
  }
  const vieja = cachePermitidos;
  return pedirLista().catch((e) => {
    // Sin red un momento: mejor la copia vieja que quedarse sin marcas.
    if (vieja) return vieja;
    throw e;
  });
}

/**
 * Contrasta la copia con el servidor y, SOLO si cambió, avisa a quien la usa.
 *
 * A diferencia de `olvidarPermitidos()`, no tira la copia antes de tener la
 * nueva: si no hay cambios no se repinta nada, y si la red falla se queda la
 * que había.
 */
export async function revalidarPermitidos(): Promise<void> {
  if (!cachePermitidos) return; // nadie la ha pedido: no hay nada que contrastar
  try {
    await pedirLista(); // compara y avisa ella
  } catch {
    /* sin red: se queda la copia que había */
  }
}

function avisarCambio(): void {
  try {
    window.dispatchEvent(new CustomEvent(EVENTO_PERMITIDOS));
  } catch {
    /* sin `window` (pruebas, SSR) */
  }
}

/**
 * Tira la caché y avisa a quien la esté usando.
 *
 * Lo llama la pantalla de Configuración después de habilitar o deshabilitar.
 * Sin esto, el Diseñador seguía diciendo «este tag no admite escritura» sobre
 * un tag recién habilitado hasta que alguien pulsaba F5 — y el fallo parecía
 * del backend, que era justo el único que estaba bien.
 *
 * El evento va por `window` a propósito: quien escucha son componentes de
 * módulos que no importan a este de vuelta, y un evento no crea esa
 * dependencia. Es el mismo canal que ya usa `RealPLCService` con `hmi:ws`.
 */
export const EVENTO_PERMITIDOS = 'hmi:permitidos';

export function olvidarPermitidos(): void {
  cachePermitidos = null;
  cacheEn = 0;
  enVuelo = null;
  // Sin `window` (pruebas, SSR) la caché ya está limpia, que es lo que importa.
  avisarCambio();
}

// Quién más puede haber cambiado la lista, y cuándo conviene contrastarla.
try {
  // 1. El servidor lo dice: alguien habilitó o quitó tags (desde cualquier
  //    equipo), o se importó un proyecto que traía los suyos.
  window.addEventListener('hmi:ws', ((ev: CustomEvent) => {
    const m = ev.detail;
    if (m?.type === 'config.updated' && m.recurso === 'escritura') olvidarPermitidos();
  }) as EventListener);

  // 2. El socket estuvo caído y ha vuelto: los avisos de ese rato se perdieron.
  window.addEventListener('hmi:conexion', ((ev: CustomEvent) => {
    if (ev.detail?.vivo) void revalidarPermitidos();
  }) as EventListener);

  // 3. Se vuelve a esta ventana después de estar en otra.
  const alVolver = () => {
    if (document.visibilityState === 'hidden') return;
    if (Date.now() - cacheEn < MIN_ENTRE_CONTRASTES_MS) return;
    void revalidarPermitidos();
  };
  window.addEventListener('focus', alVolver);
  document.addEventListener('visibilitychange', alVolver);
} catch {
  /* sin `window` (pruebas, SSR) */
}

// =========================================================================
// LISTA BLANCA: administrarla
//
// Los tres endpoints que faltaban. Los usa la sección «Escritura» de
// Configuración; ningún widget los llama —ni debe—: un widget opera la planta,
// no decide en qué se puede escribir.
//
// Los tres exigen rol `Administradores` en el servidor. La interfaz los
// esconde de quien no lo tiene, pero eso es cortesía: la barrera es el 403.
// =========================================================================

/** Un tag del PLC que PODRÍA habilitarse, y si ya lo está. */
export interface TagCandidato {
  tag: string;
  node_id: string;
  data_type: string;
  db_name: string;
  habilitado: boolean;
  minimo: number | null;
  maximo: number | null;
  descripcion: string;
}

export interface RespuestaCandidatos {
  plc_id: string;
  num_candidatos: number;
  /** `false` = el driver de ese PLC no sabe escribir. Nada de esto servirá. */
  soporta_escritura: boolean;
  /**
   * `true` = las variables NUEVAS de ese PLC (las que traiga un programa
   * cargado después) quedan habilitadas solas. Un servidor anterior a la
   * 1.6.2 no lo manda.
   */
  auto_nuevas?: boolean;
  candidatos: TagCandidato[];
}

/** Los tags de un PLC cuyo tipo admite escritura. `GET /escritura/candidatos` */
export async function candidatos(plcId: string): Promise<RespuestaCandidatos> {
  return fetchAuth(`/escritura/candidatos?plc_id=${encodeURIComponent(plcId)}`);
}

/**
 * Pide al servidor que vuelva a descubrir las variables de un PLC.
 * `POST /plcs/<id>/releer`
 *
 * Para cuando se cargó en el PLC un programa con bloques o variables nuevas
 * y aquí todavía no aparecen. El servidor reconecta con ese PLC —sus valores
 * se quedan en pausa mientras tanto— y, al terminar, manda el catálogo nuevo
 * por el WebSocket. No espera a que acabe.
 */
export async function releerVariables(
  plcId: string
): Promise<{ ok: boolean; en_curso?: boolean; mensaje?: string }> {
  return fetchAuth(`/plcs/${encodeURIComponent(plcId)}/releer`, { method: 'POST' });
}

/**
 * Habilita un tag, o cambia sus límites si ya lo estaba. `PUT`.
 *
 * `minimo`/`maximo` van como `null` cuando no hay tope — que es distinto de 0.
 * En tags booleanos o de texto el servidor los ignora.
 */
export async function habilitar(entrada: {
  plc_id: string;
  tag: string;
  minimo: number | null;
  maximo: number | null;
  descripcion: string;
}): Promise<any> {
  const r = await fetchAuth('/escritura/permitidos', {
    method: 'PUT',
    body: JSON.stringify(entrada),
  });
  olvidarPermitidos();
  return r;
}

/**
 * Saca un tag de la lista blanca.
 *
 * Va por `POST /escritura/permitidos/quitar` con el tag en el CUERPO, no en la
 * ruta. Antes era `DELETE /escritura/permitidos/<plc>/<tag>`, y un tag con `/`
 * en el nombre («…LINEA 3/4») fallaba con 405: aunque se codifique como
 * `%2F`, el servidor lo decodifica antes de buscar la ruta, la dirección queda
 * con un tramo de más y cae en la de la página del HMI, que solo admite GET.
 */
export async function deshabilitar(plcId: string, tag: string): Promise<any> {
  return deshabilitarLote(plcId, [tag]);
}

/**
 * Decide si las variables nuevas de un PLC se habilitan solas.
 * `PUT /escritura/automatico`
 *
 * No toca lo que ya hay en la lista: solo cambia qué pasa con lo que
 * aparezca a partir de ahora.
 */
export async function fijarAutoNuevas(plcId: string, activo: boolean): Promise<boolean> {
  const r = await fetchAuth('/escritura/automatico', {
    method: 'PUT',
    body: JSON.stringify({ plc_id: plcId, activo }),
  });
  return r?.auto_nuevas === true;
}

export interface ResultadoLoteAlta {
  habilitados: number;
  ya_estaban: number;
  omitidos: { tag: string; motivo: string }[];
  /** Tras el lote, ¿las variables nuevas de ese PLC se habilitan solas? */
  auto_nuevas: boolean;
}

/** «Habilitar todas»: varios tags de un PLC en una sola petición. */
export async function habilitarLote(plcId: string, tags: string[]): Promise<ResultadoLoteAlta> {
  const r = await fetchAuth('/escritura/permitidos/lote', {
    method: 'PUT',
    body: JSON.stringify({ plc_id: plcId, tags }),
  });
  olvidarPermitidos();
  return {
    habilitados: Number(r?.habilitados) || 0,
    ya_estaban: Number(r?.ya_estaban) || 0,
    omitidos: Array.isArray(r?.omitidos) ? r.omitidos : [],
    auto_nuevas: r?.auto_nuevas === true,
  };
}

/** «Deshabilitar todas» (y el interruptor de una fila): tags en el cuerpo. */
export async function deshabilitarLote(
  plcId: string,
  tags: string[]
): Promise<{ quitados: number; no_estaban: number }> {
  const r = await fetchAuth('/escritura/permitidos/quitar', {
    method: 'POST',
    body: JSON.stringify({ plc_id: plcId, tags }),
  });
  olvidarPermitidos();
  return { quitados: Number(r?.quitados) || 0, no_estaban: Number(r?.no_estaban) || 0 };
}
