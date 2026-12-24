/**
 * Claves de tag (`<plc>|<tag>`) escritas A MANO: cómo saber si una clave que
 * no existe tal cual es, en realidad, un tag que el PLC sí publica.
 *
 * El histórico deja pegar las claves en una caja de texto, y ahí llegan
 * diferencias que no se ven en pantalla: dos espacios seguidos (el navegador
 * los pinta como uno), un espacio duro o un tabulador copiados de una hoja de
 * cálculo, mayúsculas distintas, o las comillas con las que TIA Portal
 * escribe los nombres con espacios (`"DB"."velocidad de motor in"`).
 *
 * Es el gemelo de `app/core/claves.py`: el servidor hace esta misma
 * comparación al guardar, así que una clave que aquí sale como «corregible»
 * se guarda igual. Módulo sin React ni DOM a propósito: lo ejecuta tal cual
 * `tools/probar_claves_historico.mjs`.
 */

const INVISIBLES = /[\u200b\u200c\u200d\u2060\ufeff\u00ad]/g;
const COMILLAS = /["'`´“”„‘’«»]/g;

/** El texto sin las diferencias que no se ven en pantalla. */
export function formaCanonica(texto: string): string {
  let s = String(texto ?? '').normalize('NFKC');
  s = s.replace(INVISIBLES, '').replace(COMILLAS, '');
  s = s.split(/\s+/).filter(Boolean).join(' ');
  if (s.includes(' .') || s.includes('. ')) {
    s = s.split('.').map((p) => p.trim()).join('.');
  }
  return s.toLowerCase();
}

/** Forma canónica de una clave entera, tratando PLC y tag por separado. */
export function claveCanonica(clave: string): string {
  const i = clave.indexOf('|');
  if (i < 0) return formaCanonica(clave);
  return `${formaCanonica(clave.slice(0, i))}|${formaCanonica(clave.slice(i + 1))}`;
}

/** Último tramo del nombre (`DB.Grupo.campo` → `campo`), en forma canónica. */
function hoja(clave: string): string {
  const tag = clave.slice(clave.indexOf('|') + 1);
  return formaCanonica(tag.slice(tag.lastIndexOf('.') + 1));
}

export interface IndiceClaves {
  exactas: Set<string>;
  /** Forma canónica → clave real; `null` si dos claves reales la comparten. */
  canonicas: Map<string, string | null>;
  /** Último tramo del nombre → claves reales que terminan así. */
  porHoja: Map<string, string[]>;
}

/** Prepara el catálogo (las claves que los PLC publican) para consultarlo. */
export function crearIndiceClaves(claves: Iterable<string>): IndiceClaves {
  const exactas = new Set<string>(claves);
  const canonicas = new Map<string, string | null>();
  const porHoja = new Map<string, string[]>();
  for (const clave of exactas) {
    const c = claveCanonica(clave);
    canonicas.set(c, canonicas.has(c) ? null : clave);
    const h = hoja(clave);
    const lista = porHoja.get(h);
    if (lista) lista.push(clave);
    else porHoja.set(h, [clave]);
  }
  return { exactas, canonicas, porHoja };
}

export interface ClaveCorregible {
  configurada: string;
  real: string;
}

export interface ClaveHuerfana {
  clave: string;
  /** Tags reales cuyo último tramo se llama igual: candidatos a ser el bueno. */
  parecidas: string[];
}

export interface RevisionClaves {
  /** No existen tal cual, pero sí con otra escritura: se guardan igual. */
  corregibles: ClaveCorregible[];
  /** No existen de ninguna forma: de estas no se guarda nada. */
  huerfanas: ClaveHuerfana[];
}

const MAX_PARECIDAS = 3;

/** Compara las claves configuradas con el catálogo. */
export function revisarClaves(
  seleccion: readonly string[],
  indice: IndiceClaves,
): RevisionClaves {
  const corregibles: ClaveCorregible[] = [];
  const huerfanas: ClaveHuerfana[] = [];
  for (const clave of seleccion) {
    if (indice.exactas.has(clave)) continue;
    const real = indice.canonicas.get(claveCanonica(clave));
    if (real) {
      corregibles.push({ configurada: clave, real });
      continue;
    }
    const plc = formaCanonica(clave.slice(0, Math.max(0, clave.indexOf('|'))));
    const candidatas = indice.porHoja.get(hoja(clave)) ?? [];
    // Primero las del mismo PLC: es lo que casi seguro se quiso escribir.
    const mismas = candidatas.filter(
      (c) => formaCanonica(c.slice(0, c.indexOf('|'))) === plc,
    );
    const resto = candidatas.filter((c) => !mismas.includes(c));
    huerfanas.push({
      clave,
      parecidas: [...mismas, ...resto].slice(0, MAX_PARECIDAS),
    });
  }
  return { corregibles, huerfanas };
}

/**
 * Las líneas de la caja de texto, como claves. Se quita el retorno de carro
 * que deja Windows al pegar y las líneas en blanco; lo demás se respeta tal
 * cual (un nombre de tag puede llevar espacios por dentro).
 */
export function clavesDeTexto(texto: string): string[] {
  return texto
    .split('\n')
    .map((l) => l.replace(/\r$/, ''))
    .filter((l) => l.trim());
}
