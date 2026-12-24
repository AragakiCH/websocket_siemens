// components/ui/opciones.ts
//
// Las opciones de un desplegable de variables: buscar en ellas y decidir
// cuántas se pintan.
//
// POR QUÉ HAY UN TOPE (desde 1.6.6)
// Los desplegables son el <select> nativo, y hasta la 1.6.5 llevaban dentro
// una <option> por cada variable seleccionada en Controladores. Con un
// programa de planta de 8.000 variables eso eran 8.000 nodos POR desplegable;
// el Inspector tiene varios y «Configurar modo función» uno por entrada. Y
// todo el Inspector se vuelve a pintar con cada lectura del PLC, con cada
// letra del buscador y con cada paso de un deslizador: decenas de miles de
// nodos comparados varias veces por segundo. Eso era la lentitud.
//
// Ahora un desplegable pinta como mucho `TOPE_OPCIONES`; el resto se alcanza
// escribiendo en el buscador que lleva encima, que busca en TODAS. Nadie baja
// con la rueda hasta la variable 6.000.
//
// Módulo sin React ni DOM: lo ejecuta tal cual `tools/probar_vista_grande.mjs`.

export type Opcion = { label: string; value: string };
export type GrupoOpciones = { label: string; options: Opcion[] };

/** Opciones que un desplegable pinta como mucho (sin contar la puesta). */
export const TOPE_OPCIONES = 200;

/** A partir de cuántas opciones un desplegable lleva buscador aunque no lo pida. */
export const UMBRAL_BUSCADOR = 40;

/** Minúsculas y sin tildes: «valvula» encuentra «Válvula». */
export function normalizarBusqueda(texto: string): string {
  return (texto ?? '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .trim();
}

// La etiqueta normalizada de cada opción, recordada. Normalizar 8.000 textos
// en cada tecla era la mitad del coste de buscar; las opciones son objetos
// estables (el Inspector las construye una vez por catálogo), así que basta
// hacerlo la primera vez que se busca.
const normalizadas = new WeakMap<Opcion, string>();

function etiquetaNormalizada(o: Opcion): string {
  let n = normalizadas.get(o);
  if (n === undefined) {
    n = normalizarBusqueda(o.label);
    normalizadas.set(o, n);
  }
  return n;
}

export interface ResultadoFiltro {
  grupos: GrupoOpciones[];
  /** Cuántas coinciden con la búsqueda (se pinten o no). */
  coinciden: number;
  /** Cuántas hay en total. */
  total: number;
  /** Cuántas coinciden pero no se pintan por el tope. */
  ocultas: number;
}

/**
 * Los grupos de un desplegable, quedándose con lo que coincide y sin pasar
 * del tope.
 *
 * DOS OPCIONES NO SE QUITAN NUNCA, ni por el filtro ni por el tope:
 *   * la de valor vacío («Ninguna»): tiene que poder elegirse siempre;
 *   * la que está PUESTA ahora: un <select> cuyo valor no está entre sus
 *     opciones enseña la primera, y parecería que el enlace se perdió.
 *
 * Se puede escribir más de una palabra: «bvar 192» pide las dos.
 */
export function filtrarGrupos(
  grupos: GrupoOpciones[],
  texto: string,
  valorActual: string,
  tope: number = TOPE_OPCIONES,
): ResultadoFiltro {
  const palabras = normalizarBusqueda(texto).split(/\s+/).filter(Boolean);
  const sinFiltro = palabras.length === 0;

  let total = 0;
  for (const g of grupos) {
    for (const o of g.options) if (o.value !== '') total += 1;
  }
  // Lo normal en un proyecto pequeño: nada que buscar y cabe todo. Se
  // devuelven los mismos grupos, sin copiar ni recorrer nada más.
  if (sinFiltro && total <= tope) {
    return { grupos, coinciden: total, total, ocultas: 0 };
  }

  let coinciden = 0;
  let pintadas = 0;
  let ocultas = 0;
  const filtrados = grupos.map((g) => {
    const options: Opcion[] = [];
    for (const o of g.options) {
      if (o.value === '') {
        options.push(o);
        continue;
      }
      let casa = true;
      if (!sinFiltro) {
        const etiqueta = etiquetaNormalizada(o);
        for (const w of palabras) {
          if (!etiqueta.includes(w)) {
            casa = false;
            break;
          }
        }
      }
      if (casa) coinciden += 1;
      if (o.value === valorActual) {
        options.push(o);
        continue;
      }
      if (!casa) continue;
      if (pintadas < tope) {
        options.push(o);
        pintadas += 1;
      } else {
        ocultas += 1;
      }
    }
    return { ...g, options };
  });
  return { grupos: filtrados, coinciden, total, ocultas };
}

/** El texto de la línea que avisa de que hay más opciones de las pintadas. */
export function avisoOcultas(ocultas: number): string {
  return `… y ${ocultas.toLocaleString('es-PE')} más: escribe en el buscador para verlas`;
}

// ── Catálogo estable ────────────────────────────────────────────────
//
// La lista de variables llega NUEVA con cada lectura del PLC (cambian los
// valores), pero lo que un desplegable enseña —id, nombre y tipo— no cambia
// casi nunca. Comparar eso deja reconstruir las opciones solo cuando de
// verdad cambió el catálogo, y no varias veces por segundo.

export interface FichaVariable {
  id: string;
  name: string;
  type: string;
}

/** ¿Las dos listas enseñan lo mismo en un desplegable? (ignora los valores) */
export function mismoCatalogo(
  a: readonly FichaVariable[],
  b: readonly FichaVariable[],
): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    const x = a[i];
    const y = b[i];
    if (x === y) continue;
    if (x.id !== y.id || x.name !== y.name || x.type !== y.type) return false;
  }
  return true;
}
