// =========================================================================
// custom/trend/relleno.ts
// Rellenar con el HISTÓRICO lo que el trend en vivo no llegó a grabar.
//
// EL PROBLEMA
// El trend en vivo dibuja lo que graba el NAVEGADOR mientras la Vista Previa
// está abierta (ver buffer.ts). Si se cierra y se vuelve a abrir, entre lo de
// antes y lo de ahora queda un vacío: ese rato nadie estuvo grabando en esta
// ventana. Pero el historizador del servidor SÍ: esos datos están en la base,
// y hasta ahora solo se llegaba a ellos por el filtro del histórico.
//
// LA SOLUCIÓN
// Al cargar el trend se buscan los TRAMOS SIN NINGÚN DATO dentro de la
// memoria para retroceder (`huecosDe`), se pide ese rango al historizador y
// lo que haya se coloca en su sitio (`rejilla` + `insertar`). Desde ahí es
// un dato más del trend en vivo: se retrocede sobre él, se compacta y se
// guarda como el resto, así que la próxima vez ya no hay que pedirlo.
//
// LO QUE NO SE INVENTA
//   * Donde el historizador tampoco tiene nada (estaba parado, el PLC sin
//     conexión), el vacío se queda como vacío.
//   * Una variable que no está en ningún grupo del historizador no se
//     rellena.
//   * Un grupo que guarda POR CAMBIOS mantiene el último valor hasta el
//     siguiente cambio (es lo que significa no tener fila: no cambió). Uno
//     que guarda CADA CIERTO TIEMPO no: si le faltan muestras es que no
//     grabó, y eso es un vacío.
//
// Este archivo es SOLO LÓGICA (sin React, sin red), para poder probarlo tal
// cual: tools/probar_relleno_trend.mjs.
// =========================================================================

/** Un tramo sin datos, en segundos epoch. */
export interface Hueco {
  a: number;
  b: number;
}

/** Menos que esto no es un vacío: es una recarga de la página. */
export const HUECO_MIN_S = 12;
/** Cuántos vacíos se rellenan de una vez (los más recientes). */
export const MAX_HUECOS = 12;
/** Tope de tramos en que se reparte un vacío (cada uno da 1 o 2 filas). */
export const CELDAS_MAX = 5000;
/** Dentro de lo rellenado, menos que esto sin dato no se marca como corte. */
export const CORTE_MIN_S = 3;

/**
 * Los tramos de [inicio, ahora] en los que NINGUNA variable tiene dato.
 * `t` son los instantes del búfer (creciente) y `cols` sus columnas.
 * Devuelve como mucho `maximo`, del más reciente al más antiguo.
 */
export function huecosDe(
  t: number[],
  cols: (number | null)[][],
  inicio: number,
  ahora: number,
  minimo: number = HUECO_MIN_S,
  maximo: number = MAX_HUECOS
): Hueco[] {
  const salida: Hueco[] = [];
  let previo = inicio;
  for (let i = 0; i < t.length; i++) {
    const ti = t[i];
    if (ti <= inicio) continue;
    if (ti >= ahora) break;
    let conDato = false;
    for (const c of cols) {
      if (c[i] != null) {
        conDato = true;
        break;
      }
    }
    if (!conDato) continue;
    if (ti - previo > minimo) salida.push({ a: previo, b: ti });
    previo = ti;
  }
  if (ahora - previo > minimo) salida.push({ a: previo, b: ahora });
  return salida.slice(-maximo).reverse();
}

/** Lo que el historizador devolvió de una variable para un vacío. */
export interface SerieHistorica {
  /** Segundos epoch, creciente. */
  t: number[];
  v: number[];
  /** Último valor guardado ANTES del rango, o `null`. */
  previo: number | null;
  /**
   * Cuántos segundos vale un valor después de su instante. `Infinity` en un
   * grupo que guarda por cambios (vale hasta el siguiente).
   */
  aguante: number;
  /** Con `aguante` infinito: ¿se alarga el último valor hasta el final? */
  hastaFin: boolean;
}

/** Filas listas para meter en el búfer: un instante y una columna por serie. */
export interface Filas {
  t: number[];
  cols: (number | null)[][];
}

/**
 * Reparte las series del historizador en una REJILLA común dentro de (a, b).
 *
 * Cada serie trae sus propios instantes; el búfer quiere UNA columna de
 * tiempos. Así que el vacío se parte en tramos iguales y de cada tramo salen
 * el mínimo y el máximo de cada variable (dos filas), o una sola fila si en
 * ese tramo ninguna varió. Es el mismo resumen que el búfer hace con lo
 * viejo: los picos no se pierden.
 *
 * Varios tramos seguidos sin ningún dato dan UNA fila vacía: el corte se ve
 * como corte. Un rato sin dato más corto que `CORTE_MIN_S` no: es el segundo
 * que tarda en llegar la primera muestra, y la línea lo cruza. Si no hay ni
 * un dato en todo el vacío, no devuelve nada.
 */
export function rejilla(
  series: (SerieHistorica | null)[],
  a: number,
  b: number,
  celdasMax: number = CELDAS_MAX
): Filas {
  const vacio: Filas = { t: [], cols: series.map(() => []) };
  const largo = b - a;
  if (!(largo > 0)) return vacio;
  const paso = Math.max(1, largo / Math.max(1, celdasMax));
  const celdas = Math.ceil(largo / paso);

  const n = series.length;
  const pos = new Array<number>(n).fill(0);
  const ultimo = new Array<number | null>(n).fill(null);
  const tUltimo = new Array<number>(n).fill(-Infinity);
  series.forEach((s, k) => {
    if (!s) return;
    // El valor de antes del vacío solo dice algo en un grupo por cambios:
    // ahí «sin fila» es «no cambió». En uno por muestreo puede ser de ayer.
    if (s.previo != null && s.aguante === Infinity) {
      ultimo[k] = s.previo;
      tUltimo[k] = a;
    }
    // Lo anterior al vacío no entra en ninguna celda.
    while (pos[k] < s.t.length && s.t[pos[k]] <= a) {
      ultimo[k] = s.v[pos[k]];
      tUltimo[k] = s.t[pos[k]];
      pos[k]++;
    }
  });

  const tSalida: number[] = [];
  const cSalida: (number | null)[][] = series.map(() => []);
  const minimos = new Array<number | null>(n).fill(null);
  const maximos = new Array<number | null>(n).fill(null);
  let hayDato = false;
  // Desde cuándo no hay dato de ninguna variable (o `null` si lo hay).
  let vaciaDesde: number | null = null;
  const corteMin = Math.max(CORTE_MIN_S, paso) - 0.001;
  const cerrarVacio = (hasta: number) => {
    if (vaciaDesde == null) return;
    if (hasta - vaciaDesde >= corteMin) {
      tSalida.push((vaciaDesde + hasta) / 2);
      for (let k = 0; k < n; k++) cSalida[k].push(null);
    }
    vaciaDesde = null;
  };

  for (let c = 0; c < celdas; c++) {
    const ini = a + c * paso;
    const fin = Math.min(b, ini + paso);
    if (fin - ini < 0.02) break;
    let alguna = false;
    let varia = false;
    for (let k = 0; k < n; k++) {
      const s = series[k];
      minimos[k] = null;
      maximos[k] = null;
      if (!s) continue;
      let mn = Infinity;
      let mx = -Infinity;
      while (pos[k] < s.t.length && s.t[pos[k]] < fin) {
        const v = s.v[pos[k]];
        if (typeof v === 'number' && Number.isFinite(v)) {
          if (v < mn) mn = v;
          if (v > mx) mx = v;
          ultimo[k] = v;
          tUltimo[k] = s.t[pos[k]];
        }
        pos[k]++;
      }
      if (mn !== Infinity) {
        minimos[k] = mn;
        maximos[k] = mx;
      } else if (ultimo[k] != null) {
        const quedan = pos[k] < s.t.length;
        const vale =
          s.aguante === Infinity
            ? quedan || s.hastaFin
            : ini - tUltimo[k] < s.aguante;
        if (vale) {
          minimos[k] = ultimo[k];
          maximos[k] = ultimo[k];
        }
      }
      if (minimos[k] != null) {
        alguna = true;
        if (minimos[k] !== maximos[k]) varia = true;
      }
    }

    if (!alguna) {
      if (vaciaDesde == null) vaciaDesde = ini;
      continue;
    }
    cerrarVacio(ini);
    hayDato = true;
    if (varia) {
      tSalida.push(ini + (fin - ini) * 0.25, ini + (fin - ini) * 0.75);
      for (let k = 0; k < n; k++) cSalida[k].push(minimos[k], maximos[k]);
    } else {
      tSalida.push(ini + (fin - ini) * 0.5);
      for (let k = 0; k < n; k++) cSalida[k].push(minimos[k]);
    }
  }
  if (!hayDato) return vacio;
  cerrarVacio(b);
  return { t: tSalida, cols: cSalida };
}

/**
 * Coloca `filas` en el búfer, entre `a` y `b`, EN LUGAR de las filas vacías
 * que hubiera ahí. Devuelve los arrays nuevos (no toca los que recibe), o
 * `null` si no se puede: entre `a` y `b` ya hay algún dato (alguien grabó
 * mientras se esperaba la respuesta) o las filas no caben en orden.
 */
export function insertar(
  t: number[],
  cols: (number | null)[][],
  a: number,
  b: number,
  filas: Filas
): Filas | null {
  if (!filas.t.length) return null;
  if (!(filas.t[0] > a) || !(filas.t[filas.t.length - 1] < b)) return null;
  let lo = 0;
  let hi = t.length;
  while (lo < hi) {
    const m = (lo + hi) >> 1;
    if (t[m] <= a) lo = m + 1;
    else hi = m;
  }
  let z = lo;
  while (z < t.length && t[z] < b) {
    for (const c of cols) if (c[z] != null) return null;
    z++;
  }
  return {
    t: t.slice(0, lo).concat(filas.t, t.slice(z)),
    cols: cols.map((c, k) =>
      c.slice(0, lo).concat(
        filas.cols[k] ?? new Array(filas.t.length).fill(null),
        c.slice(z)
      )
    ),
  };
}

/** Lo que hace falta saber de un grupo del historizador. */
export interface GrupoParaRelleno {
  grupo_id: string;
  activo: boolean;
  /** Variables del grupo, como `"<plc>|<tag>"`. */
  tags: string[];
  todos_los_tags: boolean;
  /** `muestreo` (cada `periodo_ms`) o `cambios`. */
  modo?: string;
  periodo_ms?: number;
}

export interface Reparto {
  grupo: GrupoParaRelleno;
  /** Las variables del trend que se piden a este grupo. */
  ids: string[];
}

/**
 * De qué grupo del historizador sale cada variable del trend. Una variable
 * que está en varios se pide al mejor: primero uno que esté grabando, luego
 * uno que la nombre (antes que uno de «todos los tags»), luego el que guarda
 * más seguido. `canonica` iguala nombres que solo difieren en lo que no se
 * ve (espacios, mayúsculas, comillas): ver utils/claves.ts.
 */
export function repartirEnGrupos(
  ids: string[],
  grupos: GrupoParaRelleno[],
  canonica: (clave: string) => string = (c) => c
): Reparto[] {
  const indices = grupos.map((g) => new Set((g.tags ?? []).map(canonica)));
  const nota = (g: GrupoParaRelleno, nombrada: boolean): number =>
    (g.activo ? 0 : 1000) +
    (nombrada ? 0 : 100) +
    (g.modo === 'cambios' ? 50 : Math.min(49, (g.periodo_ms ?? 1000) / 1000));
  const porGrupo = new Map<number, string[]>();
  for (const id of ids) {
    const c = canonica(id);
    let mejor = -1;
    let mejorNota = Infinity;
    grupos.forEach((g, i) => {
      const nombrada = indices[i].has(c);
      if (!nombrada && !g.todos_los_tags) return;
      const n = nota(g, nombrada);
      if (n < mejorNota) {
        mejorNota = n;
        mejor = i;
      }
    });
    if (mejor < 0) continue;
    const lista = porGrupo.get(mejor);
    if (lista) lista.push(id);
    else porGrupo.set(mejor, [id]);
  }
  return Array.from(porGrupo, ([i, lista]) => ({ grupo: grupos[i], ids: lista }));
}

/** Cuánto vale una muestra de un grupo, según cómo guarda (ver cabecera). */
export function aguanteDe(
  grupo: GrupoParaRelleno,
  largoHueco: number,
  puntosPedidos: number
): number {
  if (grupo.modo === 'cambios') return Infinity;
  const periodo = Math.max(0.1, (grupo.periodo_ms ?? 1000) / 1000);
  return Math.max(5, 3 * periodo, (5 * largoHueco) / Math.max(1, puntosPedidos));
}

/** Cuántos puntos por serie pedir al historizador para un vacío. */
export function puntosPara(largoHueco: number): number {
  const paso = Math.max(1, largoHueco / CELDAS_MAX);
  return Math.max(50, Math.min(10000, Math.ceil((2 * largoHueco) / paso)));
}
