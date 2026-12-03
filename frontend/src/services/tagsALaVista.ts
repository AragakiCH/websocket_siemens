// =========================================================================
// services/tagsALaVista.ts
// Decirle al servidor QUÉ VARIABLES HAY EN PANTALLA en este puesto.
//
// PARA QUÉ
// Una CPU S7-1500 no deja monitorizar por OPC UA todas las variables de un
// programa grande (1.000 en una 1511/1513), y las que no caben se leen por
// turnos. El servidor ya reparte con criterio —primero las de alarmas e
// histórico, luego las que usa el proyecto—, pero un proyecto de planta usa
// MILES, repartidas en más de cien pantallas, y el operario solo mira una.
//
// Con esto el runtime le dice cuáles tiene delante, y el servidor las lee
// EN CADA CICLO, y nada más abrirse la pantalla, en vez de cuando les toque
// el turno. El resto se sigue leyendo (alarmas, histórico y las demás
// pantallas no se quedan sin datos); solo cambia el orden.
//
// CÓMO
// Cada cosa que DIBUJA widgets con valores en vivo declara los suyos con
// `useTagsALaVista`: el lienzo de la Vista Previa, cada pantalla empotrada
// que se está viendo y cada faceplate abierto. Aquí se juntan todos y se
// manda la unión por el WebSocket que ya hay abierto (`RealPLCService`).
//
//   * Lo que se declara son las claves `<plc>|<tag>` que hay DENTRO de los
//     widgets dibujados, a cualquier profundidad —igual que hace el servidor
//     para saber qué usa el proyecto—. Una lista de campos conocidos
//     (`variableId`, las series de un trend, las dinámicas…) se quedaría
//     atrás con cada widget nuevo. Si se cuela un texto que no es una
//     variable no pasa nada: el servidor solo atiende a las que existen.
//   * Un `param:x` (un widget dentro de un faceplate) se cambia por el tag
//     de ESA instancia, y un `receta:…` por el tag de su elemento. Es la
//     misma traducción que se hace al pintar el valor.
//   * Lo que una ACCIÓN «abrir faceplate» lleva en sus parámetros NO cuenta:
//     son las variables de una ventana que todavía no está abierta. Cuando
//     se abra, la ventana declara las suyas y el servidor las lee en el
//     acto. Contarlas antes sería pedir a cada ciclo las de los cuarenta
//     motores de la pantalla para enseñar las de ninguno.
//   * Las miniaturas (Tarjeta de Acceso) y las pantallas que el Panel de
//     Sección guarda ocultas no declaran nada: nadie lee un valor ahí.
//
// Se manda con un pequeño retardo para que un cambio de sección —que quita
// una pantalla y pone otra en el mismo instante— sea UN mensaje y no dos.
// =========================================================================
import { useEffect, useMemo, useRef } from 'react';
import { RealPLCService } from './RealPLCService';
import { idRealDeEnlace, PREFIJO_RECETA, useRevisionEnlacesReceta } from './recetaEnlace';
import { PREFIJO_PARAM } from '../utils/designStorage';

/** Una clave de variable es corta; un texto largo con una barra no lo es. */
const LARGO_MAXIMO = 400;
/** Lo mismo que admite el servidor por vista. */
const MAX_CLAVES = 5000;
/** Cuánto se espera a juntar cambios antes de avisar. */
const ESPERA_MS = 120;

const SEPARADOR = '|';
const NADA: readonly string[] = Object.freeze([]);

// ─── 1 · Qué referencias hay dentro de unos widgets ──────────────

const referenciasPorLista = new WeakMap<object, readonly string[]>();

function esReferencia(texto: string): boolean {
  if (texto.length > LARGO_MAXIMO) return false;
  return (
    texto.includes(SEPARADOR) ||
    texto.startsWith(PREFIJO_PARAM) ||
    texto.startsWith(PREFIJO_RECETA)
  );
}

/**
 * Todo lo que parece una referencia a una variable dentro de esos widgets:
 * claves `<plc>|<tag>`, parámetros `param:x` y enlaces `receta:…`, sin
 * traducir todavía.
 *
 * Se calcula UNA vez por lista (la lista de widgets de un diseño no cambia
 * de identidad mientras el diseño no cambie), así que volver a preguntar en
 * cada dibujo no cuesta nada.
 */
export function referenciasEn(widgets: readonly unknown[]): readonly string[] {
  const hecho = referenciasPorLista.get(widgets);
  if (hecho) return hecho;

  const salida = new Set<string>();
  const pila: unknown[] = [widgets];
  while (pila.length > 0) {
    const x = pila.pop();
    if (typeof x === 'string') {
      if (esReferencia(x)) salida.add(x);
    } else if (Array.isArray(x)) {
      for (const y of x) pila.push(y);
    } else if (x && typeof x === 'object') {
      const o = x as Record<string, unknown>;
      // Los parámetros de «abrir faceplate» son de una ventana que aún no
      // está abierta: ver la cabecera.
      const saltarParams = o.tipo === 'abrir-faceplate';
      for (const k in o) {
        if (saltarParams && k === 'params') continue;
        pila.push(o[k]);
      }
    }
  }
  const lista: readonly string[] = Object.freeze(Array.from(salida));
  referenciasPorLista.set(widgets, lista);
  return lista;
}

/**
 * De las referencias a las claves REALES (`<plc>|<tag>`) de PLC, ordenadas
 * y sin repetir. `mapaTags` son los tags de la instancia cuando lo dibujado
 * es un faceplate.
 */
export function clavesDe(
  referencias: readonly string[],
  mapaTags?: Record<string, string>
): string[] {
  const salida = new Set<string>();
  for (const ref of referencias) {
    const cruda = ref.startsWith(PREFIJO_PARAM)
      ? mapaTags?.[ref.slice(PREFIJO_PARAM.length)]
      : ref;
    const clave = idRealDeEnlace(cruda);
    if (!clave || clave.length > LARGO_MAXIMO) continue;
    const corte = clave.indexOf(SEPARADOR);
    if (corte <= 0 || corte === clave.length - 1) continue;
    // Las internas y las constantes viven en el servidor: no hay PLC al
    // que pedirle nada.
    const plc = clave.slice(0, corte);
    if (plc === 'interno' || plc === 'constante') continue;
    salida.add(clave);
  }
  return Array.from(salida).sort();
}

// ─── 2 · El registro: quién declara qué ──────────────────────────

const origenes = new Map<number, readonly string[]>();
let siguienteOrigen = 1;
let temporizador: ReturnType<typeof setTimeout> | null = null;

function enviar(): void {
  temporizador = null;
  const union = new Set<string>();
  for (const lista of origenes.values()) {
    for (const clave of lista) union.add(clave);
  }
  let todas = Array.from(union).sort();
  if (todas.length > MAX_CLAVES) todas = todas.slice(0, MAX_CLAVES);
  RealPLCService.declararVista(todas);
}

function programar(): void {
  if (temporizador !== null) return;
  temporizador = setTimeout(enviar, ESPERA_MS);
}

function publicar(origen: number, claves: readonly string[]): void {
  if (claves.length === 0) {
    if (!origenes.delete(origen)) return; // ya no declaraba nada
  } else {
    origenes.set(origen, claves);
  }
  programar();
}

/** Lo declarado ahora mismo, ya unido. Para pruebas y diagnóstico. */
export function tagsALaVista(): string[] {
  const union = new Set<string>();
  for (const lista of origenes.values()) {
    for (const clave of lista) union.add(clave);
  }
  return Array.from(union).sort();
}

// ─── 3 · Para React ──────────────────────────────────────────────

/**
 * Declara como «en pantalla» las variables de esos widgets mientras el
 * componente esté montado y `activo` sea true.
 *
 * `widgets` tiene que ser la lista de lo que DE VERDAD se dibuja (ya
 * filtrada por sección, visibilidad…), y conviene que no cambie de
 * identidad en cada render (un `useMemo`): es la llave de la caché.
 */
export function useTagsALaVista(
  widgets: readonly unknown[] | null | undefined,
  activo: boolean,
  mapaTags?: Record<string, string>
): void {
  // Un enlace a un elemento de receta se resuelve cuando llega su ficha:
  // la revisión sube entonces y hay que volver a traducir.
  const revRecetas = useRevisionEnlacesReceta();
  // El mapa de un faceplate empotrado se reconstruye en cada dibujo aunque
  // diga lo mismo: se compara por contenido, no por identidad.
  const firmaMapa = mapaTags ? JSON.stringify(mapaTags) : '';
  const mapaRef = useRef(mapaTags);
  mapaRef.current = mapaTags;

  const claves = useMemo<readonly string[]>(
    () =>
      activo && widgets && widgets.length > 0
        ? clavesDe(referenciasEn(widgets), mapaRef.current)
        : NADA,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [widgets, activo, firmaMapa, revRecetas]
  );
  const firma = claves.join('\n');

  const origen = useRef(0);
  useEffect(() => {
    if (!origen.current) origen.current = siguienteOrigen++;
    publicar(origen.current, claves);
    // `firma` y no `claves`: lo que importa es si dicen otra cosa.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [firma]);

  // Al desmontarse deja de declarar. Va aparte para que un cambio de lista
  // sea un solo «publicar» y no un quitar-y-poner.
  useEffect(
    () => () => {
      if (origen.current) publicar(origen.current, NADA);
    },
    []
  );
}
