// =========================================================================
// avisoCampo.ts
// El texto del aviso que saca un «Campo de receta» cuando se pulsa Enter y
// el valor NO llega al PLC.
//
// POR QUÉ ESTÁ APARTE
//
//   Es solo texto, sin React ni red: así `tools/probar_aviso_campo.mjs` lo
//   comprueba caso por caso sin abrir ninguna pantalla.
//
// LOS CASOS
//
//   * El campo tiene a dónde enviar y aun así no se envió (tipo equivocado,
//     fuera de límites, el servidor lo rechazó…):
//         «No se envió: <motivo>.»
//
//   * El campo NO tiene a dónde enviar (sin tag):
//
//       - Está enlazado a un elemento de una receta, y ese elemento no tiene
//         TAG. El valor sigue sirviendo para la receta, y se dice:
//             «"Kd": no tiene TAG, así que no hay a dónde enviarlo. Asígnale
//              uno en la vista de Recetas. El valor queda escrito y sí se
//              puede guardar en la receta.»
//
//       - No está enlazado a nada y tiene «Habilitar receta» encendido en el
//         Inspector: se está montando para una receta, y se dice lo mismo:
//             «Este campo: el campo no está enlazado a ningún tag del PLC.
//              El valor queda escrito y sí se puede guardar en la receta.»
//
//       - No está enlazado a nada y «Habilitar receta» está APAGADO: el
//         campo no tiene que ver con ninguna receta, así que hablar de
//         guardarla solo confunde. Se dice lo justo:
//             «Este campo: el campo no está enlazado a ningún tag del PLC.»
// =========================================================================

/** Sin tag, y el campo no es de ningún elemento de receta. */
export const MOTIVO_SIN_TAG_LIBRE = 'el campo no está enlazado a ningún tag del PLC';

/** Sin tag, y el campo es de un elemento de receta que no lo tiene puesto. */
export const MOTIVO_SIN_TAG_ELEMENTO =
  'no tiene TAG, así que no hay a dónde enviarlo. Asígnale uno en la vista de Recetas';

const SE_PUEDE_GUARDAR = 'El valor queda escrito y sí se puede guardar en la receta.';

export interface DatosAvisoNoEnviado {
  /** Por qué no se envió, tal como lo devuelve el campo (sin punto final). */
  motivo: string;
  /** El campo no tiene a dónde enviar: ni tag propio ni el del elemento. */
  sinTag: boolean;
  /** El campo está enlazado a un elemento de una receta. */
  deReceta: boolean;
  /** El nombre de ese elemento, si se conoce. */
  nombreElemento?: string;
  /** «Habilitar receta» está encendido en el Inspector del campo. */
  recetaHabilitada: boolean;
}

/** El aviso de «pulsaste Enter y el valor no llegó al PLC». */
export function avisoNoEnviado(d: DatosAvisoNoEnviado): string {
  if (!d.sinTag) return `No se envió: ${d.motivo}.`;
  const quien = d.deReceta ? `«${d.nombreElemento || 'Este elemento'}»` : 'Este campo';
  const base = `${quien}: ${d.motivo}.`;
  if (!d.deReceta && !d.recetaHabilitada) return base;
  return `${base} ${SE_PUEDE_GUARDAR}`;
}
