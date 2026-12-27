// =========================================================================
// historicoApi.ts
// Leer lo que el historizador guardó en la base de datos.
//
// QUÉ ES UN GRUPO
// El historizador no guarda tags sueltos: guarda GRUPOS. Un grupo es «estos N
// tags, en esta conexión, en esta tabla, cada tantos ms». Se crean desde el
// Editor de Flujos; aquí sólo se leen, para que el widget de tendencia pueda
// ofrecerlos en un desplegable en vez de obligar a teclear el id.
//
// LA TABLA ES DE FORMATO LARGO
// Una fila por tag y por muestra: `ts | plc | tag | valor_num | valor_texto |
// tipo`. NO hay una columna por variable. Un mismo instante genera N filas, una
// por tag del grupo, intercaladas.
//
// ── EL LÍMITE ES GLOBAL, Y ESO DECIDE CÓMO SE PIDE ──────────────────────
// `GET /historian/{grupo}/datos` ordena por `ts DESC` y recorta a `limite`
// FILAS, no a `limite` puntos por variable (el recorte lo hace el driver con
// un `fetchmany`, no un LIMIT por tag). Consecuencias, con un grupo de 4 tags
// y `limite=1000`:
//
//   * llegan ~250 puntos de cada una, no 1000;
//   * y como recorta lo más ANTIGUO, el gráfico enseña sólo el tramo final
//     del rango aunque se haya pedido «desde ayer» — sin que se note.
//
// Con un grupo de 200 tags, el máximo de 10000 filas son 50 puntos por
// variable: inservible para una tendencia.
//
// Por eso el widget pide UNA LLAMADA POR SERIE, con `?tag=`. Son N peticiones
// en vez de una, y a cambio cada serie se lleva su propio límite y cubre el
// rango entero. Es la diferencia entre un gráfico correcto y uno que miente
// callando. Si algún día hace falta una sola llamada, lo que toca no es
// quitar el `?tag=` sino que el backend recorte POR TAG (una ventana
// `ROW_NUMBER() OVER (PARTITION BY tag ...)`) o devuelva datos diezmados.
// =========================================================================
import { fetchAuth } from './authApi';

/** Un grupo de historización, tal como lo devuelve `GET /historian`. */
export interface GrupoHistorico {
  grupo_id: string;
  nombre: string;
  db_id: string;
  tabla: string;
  activo: boolean;
  num_tags: number;
  tags: string[];
  todos_los_tags: boolean;
  /** Cómo guarda: `muestreo` (cada `periodo_ms`) o `cambios`. */
  modo?: string;
  periodo_ms?: number;
  filas_escritas: number;
  ultima_escritura: string;
  ultimo_error: string;
}

/** Los grupos configurados, con sus contadores. */
export async function listarGrupos(): Promise<GrupoHistorico[]> {
  const d = await fetchAuth('/historian');
  recordarAjustes(d);
  return Array.isArray(d?.grupos) ? d.grupos : [];
}

// ─── Cómo guarda el historizador (zona horaria y rango máximo) ───
//
// Son dos datos del SERVIDOR que el filtro del gráfico necesita antes de
// pedir nada:
//
//   * en qué hora están escritas las fechas de la tabla. Por defecto es la
//     de la planta (`PLC_HISTORICO_HORA=local`): lo que se ve en SSMS es la
//     hora del reloj de la pared. El modal enseña el rango TAL COMO ESTÁ EN
//     LA TABLA, y antes lo enseñaba siempre en UTC — cinco horas más de lo
//     que se acababa de teclear, cuando la tabla ya no guardaba UTC;
//   * cuánto rango se puede pedir de una vez (seis meses), para avisarlo
//     en el modal y no después de pulsar «Aplicar».
//
// Llegan con `GET /historian`, que el gráfico ya pide al entrar en
// histórico. Se guardan aquí y se leen sin esperar a nadie.
export interface AjustesHistorico {
  /** Zona IANA en la que están las fechas de la tabla (`America/Lima`, `UTC`). */
  zonaTabla: string;
  /** Zona IANA de la planta. */
  zonaPlanta: string;
  /** Rango máximo de una consulta de tendencia, en días. */
  maxDias: number;
  /** `false` hasta que el servidor los ha dicho: son los valores por defecto. */
  delServidor: boolean;
}

let ajustes: AjustesHistorico = {
  zonaTabla: '',
  zonaPlanta: '',
  maxDias: 186,
  delServidor: false,
};

function recordarAjustes(d: any): void {
  if (!d || typeof d !== 'object') return;
  const dias = Number(d.tendencia_max_dias);
  ajustes = {
    zonaTabla: typeof d.zona_tabla === 'string' ? d.zona_tabla : ajustes.zonaTabla,
    zonaPlanta: typeof d.zona_planta === 'string' ? d.zona_planta : ajustes.zonaPlanta,
    maxDias: Number.isFinite(dias) && dias > 0 ? dias : ajustes.maxDias,
    delServidor: true,
  };
}

/** Lo último que dijo el servidor (o los valores por defecto). */
export function ajustesHistorico(): AjustesHistorico {
  return ajustes;
}

/** Una fila del histórico. `valor_num` es `null` en tags de texto. */
export interface FilaHistorico {
  ts: string;
  ts_local?: string;
  plc: string;
  tag: string;
  valor_num: number | null;
  valor_texto: string | null;
  tipo: string;
}

export interface RespuestaHistorico {
  ok: boolean;
  grupo_id?: string;
  tabla?: string;
  filas?: FilaHistorico[];
  num_filas?: number;
  /** `true` = había más filas de las que cabían en `limite`. */
  truncado?: boolean;
  ms?: number;
  mensaje?: string;
}

export interface OpcionesHistorico {
  /** Tag SIN el prefijo del PLC. Sin él vienen todos los del grupo. */
  tag?: string;
  /** ISO 8601. */
  desde?: string;
  hasta?: string;
  limite?: number;
}

/**
 * Lee el histórico de un grupo.
 *
 * Devuelve las filas ordenadas por `ts` DESCENDENTE (lo más reciente primero).
 * Para dibujar una línea hay que invertirlas — lo hace `historico.ts`.
 *
 * Si la tabla todavía no existe —grupo recién creado, nada escrito— el backend
 * responde `ok: true` con `filas: []` y un `mensaje`, no un error. El widget
 * debe pintar «sin datos», que es lo que pasa de verdad.
 */
export async function leerHistorico(
  grupoId: string,
  o: OpcionesHistorico = {}
): Promise<RespuestaHistorico> {
  const q = new URLSearchParams();
  if (o.tag) q.set('tag', o.tag);
  if (o.desde) q.set('desde', o.desde);
  if (o.hasta) q.set('hasta', o.hasta);
  q.set('limite', String(Math.max(1, Math.min(10000, o.limite ?? 1000))));
  return fetchAuth(
    `/historian/${encodeURIComponent(grupoId)}/datos?${q.toString()}`
  );
}

// ─── Tendencia: las series de un gráfico, resumidas en el servidor ───
//
// POR QUÉ NO SE USA `leerHistorico` PARA DIBUJAR
// `…/datos` devuelve FILAS: las `limite` más recientes. Para un gráfico eso
// tiene dos problemas que no se arreglan pidiendo más:
//
//   * con el histórico guardando cada segundo, mil filas son los últimos
//     dieciséis minutos. Se pedía «el último mes» y se veía el final;
//   * y eran dos peticiones por variable (las del rango y «la anterior»),
//     treinta para un gráfico de quince, cada una ordenando en la base todo
//     lo que hubiera de ese tag.
//
// `…/tendencia` es UNA petición por gráfico. El servidor reparte los puntos
// por el rango entero y dice, de cada serie, cómo salió (`modo`).

/** Cómo salieron los puntos de una serie. */
export type ModoSerie =
  /** Todas las filas guardadas en el rango, tal cual. */
  | 'completo'
  /** Se leyeron todas; quedan el mínimo y el máximo de cada tramo. */
  | 'resumido'
  /** Hay demasiadas para leerlas: una muestra por tramo. */
  | 'muestreado';

export interface SerieTendencia {
  tag: string;
  modo: ModoSerie;
  /** Segundos desde época (UTC), ascendente. */
  t: number[];
  /** Los valores, en el mismo orden que `t`. */
  v: number[];
  /** Último valor guardado ANTES del rango, o `null`. */
  previo: number | null;
  /** Filas guardadas en el rango; `null` = más de las que se cuentan. */
  filas: number | null;
  /** Solo si el rango entero salió vacío: último registro del tag (s). */
  ultimo?: number | null;
}

export interface RespuestaTendencia {
  ok: boolean;
  mensaje?: string;
  /** `rango_excesivo` cuando se pide más de `max_dias`. */
  codigo?: string;
  max_dias?: number;
  series?: SerieTendencia[];
  ms?: number;
}

export interface OpcionesTendencia {
  /** Tags SIN el prefijo del PLC, en el orden de las series del gráfico. */
  tags: string[];
  /** ISO 8601 con zona. */
  desde: string;
  hasta: string;
  /** Puntos por serie que se quieren dibujar. */
  puntos: number;
}

/**
 * Las series de un gráfico de tendencia entre dos instantes.
 *
 * `señal` deja cancelar la petición cuando el rango cambia antes de que
 * llegue: sin ella, dos filtros seguidos dejaban dos consultas vivas.
 */
export async function leerTendencia(
  grupoId: string,
  o: OpcionesTendencia,
  señal?: AbortSignal
): Promise<RespuestaTendencia> {
  return fetchAuth(`/historian/${encodeURIComponent(grupoId)}/tendencia`, {
    method: 'POST',
    body: JSON.stringify({
      tags: o.tags,
      desde: o.desde,
      hasta: o.hasta,
      puntos: Math.max(50, Math.min(10000, Math.round(o.puntos || 1000))),
    }),
    signal: señal,
  });
}

