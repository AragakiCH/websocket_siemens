// =========================================================================
// resetAlarma.ts — QUÉ se escribe en el tag de reset al reconocer una alarma.
//
// Es el espejo de `app/core/reset_alarma.py`, que es quien manda: ahí está
// explicado por qué existen las acciones y la máscara, y por qué se guardan
// como sufijo del tag en la columna de siempre (`tag_reconocimiento`) en vez
// de en columnas nuevas:
//
//     <plc>|<tag>                              pulso (lo de antes, tal cual)
//     <plc>|<tag>|accion=poner_0
//     <plc>|<tag>|mascara=0x0005               pulso sobre los bits 0 y 2
//     <plc>|<tag>|accion=invertir|mascara=0x8000
//
// Aquí solo hay lo que la tabla de alarmas necesita: separar lo guardado en
// sus tres partes (tag, acción, máscara), volver a componerlo, y LEER LO QUE
// ESCRIBE UNA PERSONA en la casilla de la máscara.
//
// Sin imports a propósito: así `tools/probar_reset_vista.mjs` lo prueba
// entero con Node, sin navegador.
// =========================================================================

/** Lo que se le hace al tag de reset al reconocer. */
export type AccionReset = 'pulso' | 'poner_1' | 'poner_0' | 'invertir';

/** Las cuatro, en el orden en que se ofrecen. La primera es la de siempre. */
export const ACCIONES_RESET: ReadonlyArray<{
  id: AccionReset;
  /** Lo que se lee en el desplegable. */
  etiqueta: string;
  /** Qué hace, en una frase, para el `title`. */
  ayuda: string;
}> = [
  {
    id: 'pulso',
    etiqueta: 'Pulso',
    ayuda: 'Escribe 1 y, pasado un momento, 0. Es lo que hace un pulsador de reset.',
  },
  {
    id: 'poner_1',
    etiqueta: 'Poner a 1',
    ayuda: 'Lo deja a 1 y no lo baja.',
  },
  {
    id: 'poner_0',
    etiqueta: 'Poner a 0',
    ayuda:
      'Lo deja a 0. Es la que hace falta cuando el reset es el mismo tag que dispara la alarma.',
  },
  {
    id: 'invertir',
    etiqueta: 'Invertir',
    ayuda: 'Lee el tag y escribe lo contrario: si estaba a 1 lo pone a 0, y al revés.',
  },
];

const IDS: readonly string[] = ACCIONES_RESET.map((a) => a.id);

export function esAccionReset(v: unknown): v is AccionReset {
  return typeof v === 'string' && IDS.includes(v);
}

/** Lo que hay guardado en `tag_reconocimiento`, ya en sus tres partes. */
export interface ResetGuardado {
  /** `<plc>|<tag>`, sin sufijos. Vacío = reconocer no escribe nada. */
  tag: string;
  accion: AccionReset;
  /** Canónica: `0x00E9`. Vacía = el tag entero. */
  mascara: string;
}

const PREFIJO_ACCION = 'accion=';
const PREFIJO_MASCARA = 'mascara=';
const MAXIMA = (1n << 64n) - 1n;

/** `233n` -> `"0x00E9"`: hexadecimal, en mayúsculas, a 4, 8 o 16 cifras. */
function aHex(n: bigint): string {
  let ancho = 4;
  while (n >= 1n << BigInt(ancho * 4)) ancho *= 2;
  return '0x' + n.toString(16).toUpperCase().padStart(ancho, '0');
}

/** `"0x00E9"` (o `"233"`) -> `233n`; `null` si no es una máscara válida. */
function deGuardada(texto: string): bigint | null {
  const t = texto.trim().replace(/_/g, '');
  let n: bigint;
  try {
    if (/^0x[0-9a-f]+$/i.test(t)) n = BigInt(t);
    else if (/^16#[0-9a-f]+$/i.test(t)) n = BigInt('0x' + t.slice(3));
    else if (/^\d+$/.test(t)) n = BigInt(t);
    else return null;
  } catch {
    return null;
  }
  return n > 0n && n <= MAXIMA ? n : null;
}

/**
 * La columna -> sus tres partes.
 *
 * No lanza nunca: si lo guardado no se entiende (alguien lo escribió a mano
 * en la base), se devuelve entero como `tag` para que SE VEA en la casilla
 * tal cual está, en vez de esconderlo detrás de un «Pulso» que no es verdad.
 * El servidor es quien lo rechaza al reconocer.
 */
export function separarReset(guardado: string | null | undefined): ResetGuardado {
  const entero = (guardado ?? '').trim();
  let resto = entero;
  let accion: AccionReset | null = null;
  let mascara: string | null = null;
  for (;;) {
    const corte = resto.lastIndexOf('|');
    if (corte < 0) break;
    const cola = resto.slice(corte + 1);
    if (cola.startsWith(PREFIJO_ACCION) && accion === null) {
      const a = cola.slice(PREFIJO_ACCION.length).trim().toLowerCase();
      if (!esAccionReset(a)) return { tag: entero, accion: 'pulso', mascara: '' };
      accion = a;
    } else if (cola.startsWith(PREFIJO_MASCARA) && mascara === null) {
      const n = deGuardada(cola.slice(PREFIJO_MASCARA.length));
      if (n === null) return { tag: entero, accion: 'pulso', mascara: '' };
      mascara = aHex(n);
    } else {
      break;
    }
    resto = resto.slice(0, corte);
  }
  return { tag: resto, accion: accion ?? 'pulso', mascara: mascara ?? '' };
}

/**
 * Las tres partes -> lo que se guarda. Sin tag no hay reset (ni acción ni
 * máscara que guardar), y un pulso sin máscara se guarda como el tag a
 * secas: exactamente igual que antes de que hubiera acciones.
 */
export function componerReset(
  tag: string,
  accion: AccionReset = 'pulso',
  mascara: string = ''
): string {
  const t = tag.trim();
  if (!t) return '';
  let texto = t;
  if (accion !== 'pulso') texto += `|${PREFIJO_ACCION}${accion}`;
  const n = mascara ? deGuardada(mascara) : null;
  if (n !== null) texto += `|${PREFIJO_MASCARA}${aHex(n)}`;
  return texto;
}

// ─── El tag, escrito a mano ──────────────────────────────────────

/**
 * ¿Qué le falta a un tag de reset ESCRITO A MANO para poder guardarse?
 * Devuelve la razón, o `''` si tiene la forma que pide el servidor.
 *
 * Es la misma regla que aplica `separar()` en `reset_alarma.py`: una
 * variable es `<plc>|<tag>`, con las dos partes. La celda la pregunta ANTES
 * de mandar nada: hasta la 1.7.0 el texto se enviaba a medio escribir («192»,
 * «Reset_L3» sin el PLC delante), el servidor lo rechazaba, y la pantalla
 * releía la lista entera y tiraba lo que se estaba tecleando.
 *
 * Vacío vale: es «sin reset».
 */
export function faltaEnTagDeReset(texto: string): string {
  const t = separarReset(texto).tag.trim();
  if (!t) return '';
  const corte = t.indexOf('|');
  const plc = corte < 0 ? '' : t.slice(0, corte).trim();
  const tag = corte < 0 ? '' : t.slice(corte + 1).trim();
  if (corte < 0 || !plc) {
    return 'Sin guardar: falta el PLC delante. Se escribe <plc>|<tag>, o se elige de la lista.';
  }
  if (!tag) {
    return 'Sin guardar: falta el nombre del tag detrás del PLC (<plc>|<tag>).';
  }
  return '';
}

// ─── La casilla de la máscara ────────────────────────────────────

/** Lo que salió de leer la casilla. */
export interface LecturaMascara {
  /** Canónica (`0x00E9`), o vacía si la casilla está vacía o no se entiende. */
  mascara: string;
  /** Por qué no se entiende. Vacío = todo bien. */
  error: string;
}

/**
 * Lee lo que alguien tecleó en la casilla «Bits».
 *
 * Se admiten las tres formas en que se piensa una máscara en planta:
 *
 *   · POSICIONES de bit, que es la más natural: `0`, `0,3`, `5-7`,
 *     `0, 3, 5-7`. El bit 0 es el de menos peso.
 *   · HEXADECIMAL, como en TIA o en C: `16#00E9`, `0x00E9`.
 *   · BINARIO: `2#1110_1001`, `0b11101001`.
 *
 * UN NÚMERO SUELTO ES UNA POSICIÓN, NO UN VALOR: `5` es «el bit 5», no la
 * máscara 5 (que serían los bits 0 y 2). Para dar el valor hay que decirlo
 * con `16#` o `0x`. La casilla enseña al lado cómo lo entendió.
 */
export function leerMascara(texto: string): LecturaMascara {
  const t = texto.trim();
  if (!t) return { mascara: '', error: '' };
  const limpio = t.replace(/[_\s]/g, '');
  let n: bigint | null = null;
  try {
    if (/^(16#|0x)[0-9a-f]+$/i.test(limpio)) {
      n = BigInt('0x' + limpio.replace(/^(16#|0x)/i, ''));
    } else if (/^(2#|0b)[01]+$/i.test(limpio)) {
      n = BigInt('0b' + limpio.replace(/^(2#|0b)/i, ''));
    }
  } catch {
    n = null;
  }
  if (n === null) {
    if (/^(16#|0x|2#|0b)/i.test(limpio)) {
      return {
        mascara: '',
        error: `«${t}» no se entiende. En hexadecimal es 16#00E9 y en binario 2#1010.`,
      };
    }
    // Posiciones: `0, 3, 5-7` (comas, punto y coma o espacios).
    n = 0n;
    for (const trozo of t.split(/[,;\s]+/).filter(Boolean)) {
      const m = /^(\d{1,2})(?:(?:-|\.\.)(\d{1,2}))?$/.exec(trozo);
      if (!m) {
        return {
          mascara: '',
          error:
            `«${trozo}» no es un bit. Se escriben las posiciones (0, 3, 5-7) ` +
            `o el valor en hexadecimal (16#00E9).`,
        };
      }
      const a = Number(m[1]);
      const b = m[2] === undefined ? a : Number(m[2]);
      if (a > 63 || b > 63) {
        return { mascara: '', error: 'Los bits van del 0 al 63.' };
      }
      for (let i = Math.min(a, b); i <= Math.max(a, b); i++) n |= 1n << BigInt(i);
    }
  }
  if (n === 0n) {
    return {
      mascara: '',
      error: 'Eso no marca ningún bit. Deja la casilla vacía para escribir en el tag entero.',
    };
  }
  if (n > MAXIMA) {
    return { mascara: '', error: 'Son más de 64 bits: no hay entero tan ancho.' };
  }
  return { mascara: aHex(n), error: '' };
}

/** `"0x00E9"` -> `"0, 3, 5-7"`: los bits marcados, los seguidos juntos. */
export function bitsDeMascara(mascara: string): string {
  const n = mascara ? deGuardada(mascara) : null;
  if (n === null) return '';
  const bits: number[] = [];
  for (let i = 0; i < 64; i++) if ((n >> BigInt(i)) & 1n) bits.push(i);
  const tramos: string[] = [];
  for (let i = 0; i < bits.length; ) {
    let j = i;
    while (j + 1 < bits.length && bits[j + 1] === bits[j] + 1) j++;
    tramos.push(i === j ? `${bits[i]}` : `${bits[i]}-${bits[j]}`);
    i = j + 1;
  }
  return tramos.join(', ');
}

/** `"0x00E9"` -> `"16#00E9"`, que es como se lee en TIA. */
export function hexDeMascara(mascara: string): string {
  const n = mascara ? deGuardada(mascara) : null;
  return n === null ? '' : '16#' + aHex(n).slice(2);
}

/**
 * Bits de un entero según su tipo (OPC UA o IEC), o 0 si no se sabe o no es
 * un entero. Sirve para avisar YA de una máscara que no cabe, sin esperar a
 * que lo diga el servidor el día que alguien reconozca.
 */
export function anchoDeEntero(tipoOpc: string | null | undefined): number {
  switch ((tipoOpc ?? '').trim().toUpperCase()) {
    case 'SBYTE': case 'BYTE': case 'SINT': case 'USINT':
      return 8;
    case 'INT16': case 'UINT16': case 'INT': case 'UINT': case 'WORD':
      return 16;
    case 'INT32': case 'UINT32': case 'DINT': case 'UDINT': case 'DWORD':
      return 32;
    case 'INT64': case 'UINT64': case 'LINT': case 'ULINT': case 'LWORD':
      return 64;
    default:
      return 0;
  }
}

/** ¿Cabe esa máscara en un entero de `bits` bits? (0 bits = no se sabe: sí). */
export function mascaraCabe(mascara: string, bits: number): boolean {
  const n = mascara ? deGuardada(mascara) : null;
  if (n === null || bits <= 0) return true;
  return n < 1n << BigInt(bits);
}
