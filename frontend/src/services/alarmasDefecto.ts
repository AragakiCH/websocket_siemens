// =========================================================================
// services/alarmasDefecto.ts — con qué NACE lo nuevo en el editor de alarmas.
//
// Dos elecciones, que se hacen en la barra de Alarmas (1.7.1):
//
//   · la CONDICIÓN de una alarma nueva («Agregar alarma»). De fábrica,
//     «Bit activo»: quien configura cien alarmas de «falta la señal» la
//     cambia una vez a «Bit inactivo» y no cien.
//   · QUÉ SE ESCRIBE al reconocer cuando a una alarma se le pone tag de
//     reset y no tenía. De fábrica, «Pulso».
//
// NO TOCAN NADA DE LO QUE YA EXISTE: ni la condición de las alarmas ya
// creadas ni la acción de los resets ya puestos. Solo deciden con qué
// arranca lo siguiente que se cree.
//
// Se guardan en ESTE equipo (localStorage), como la base elegida para las
// alarmas: son una comodidad de quien está configurando, no parte de la
// regla. Viajan en la copia de seguridad (`utils/preferenciasNavegador.ts`).
//
// Sin imports, a propósito: así `tools/probar_reset_vista.mjs` lo prueba con
// Node tal cual, sin construir nada.
// =========================================================================

/** La clave de localStorage. */
export const CLAVE_DEFECTOS_ALARMA = 'hmi.alarmas.defecto';

export interface DefectosAlarma<C extends string = string, A extends string = string> {
  /** La condición con la que nace una alarma nueva. */
  comparador: C;
  /** Lo que se escribe al reconocer en un reset recién puesto. */
  accionReset: A;
}

/**
 * Lo guardado -> las dos elecciones. Lo que falte, no se entienda o ya no
 * exista (una copia de otra versión, alguien que tocó el almacenamiento a
 * mano) vuelve a lo de fábrica, que es la PRIMERA de cada lista.
 */
export function leerDefectos<C extends string, A extends string>(
  guardado: string | null | undefined,
  comparadores: readonly C[],
  acciones: readonly A[]
): DefectosAlarma<C, A> {
  const fabrica: DefectosAlarma<C, A> = {
    comparador: comparadores[0],
    accionReset: acciones[0],
  };
  if (!guardado) return fabrica;
  let dato: unknown = null;
  try {
    dato = JSON.parse(guardado);
  } catch {
    return fabrica;
  }
  if (!dato || typeof dato !== 'object' || Array.isArray(dato)) return fabrica;
  const d = dato as Record<string, unknown>;
  const c = comparadores.find((x) => x === d.comparador);
  const a = acciones.find((x) => x === d.accionReset);
  return {
    comparador: c ?? fabrica.comparador,
    accionReset: a ?? fabrica.accionReset,
  };
}

/** Las dos elecciones -> lo que se guarda. */
export function escribirDefectos(d: DefectosAlarma): string {
  return JSON.stringify({ comparador: d.comparador, accionReset: d.accionReset });
}

/**
 * La acción con la que queda un reset al ponerle o cambiarle el TAG.
 *
 * Si la alarma YA tenía tag de reset, conserva la acción que tuviera: cambiar
 * de tag no es cambiar lo que se escribe. Si NO tenía, nace con la elegida
 * por defecto.
 */
export function accionAlPonerTag<A extends string>(
  tagDeAntes: string | null | undefined,
  accionDeAntes: A,
  porDefecto: A
): A {
  return (tagDeAntes ?? '').trim() !== '' ? accionDeAntes : porDefecto;
}

/** Lee las elecciones de este equipo (de fábrica si no hay almacenamiento). */
export function cargarDefectos<C extends string, A extends string>(
  comparadores: readonly C[],
  acciones: readonly A[]
): DefectosAlarma<C, A> {
  let guardado: string | null = null;
  try {
    guardado = localStorage.getItem(CLAVE_DEFECTOS_ALARMA);
  } catch {
    /* sin almacenamiento: de fábrica */
  }
  return leerDefectos(guardado, comparadores, acciones);
}

/** Guarda las elecciones en este equipo. Sin almacenamiento, duran la sesión. */
export function guardarDefectos(d: DefectosAlarma): void {
  try {
    localStorage.setItem(CLAVE_DEFECTOS_ALARMA, escribirDefectos(d));
  } catch {
    /* sin almacenamiento */
  }
}
