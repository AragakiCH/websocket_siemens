// =========================================================================
// ui/Ventana.tsx
// Las dos piezas que comparten las VENTANAS del runtime —los faceplates y la
// de Alarmas—: el botón de cerrar y el arrastre por la barra de título.
//
// POR QUÉ ESTÁN JUNTAS Y FUERA DE CADA VENTANA
// Para el operador las dos son «una ventana encima del proceso», y tienen
// que cerrarse y moverse igual. Con una copia en cada sitio, la X del
// faceplate y la de Alarmas acabarían midiendo distinto a la primera
// corrección.
//
// EL BOTÓN DE CERRAR ES GRANDE Y ROJO
// Era un aspa de 14 px en una caja de 22: en una pantalla de planta, con el
// ratón o con el dedo, había que apuntar. Ahora ocupa TODO el alto de la
// barra y 56 px de ancho, pegado a la esquina —donde se busca sin mirar—, en
// rojo y con el aspa un poco mayor. (Observaciones de planta, dic 2026.)
// =========================================================================
import { useCallback, useRef, useState } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import { XIcon } from 'lucide-react';

/** Ancho del botón de cerrar, en px. El alto es el de la barra. */
export const ANCHO_CERRAR = 56;

export function BotonCerrarVentana({
  alCerrar,
  alto,
  etiqueta = 'Cerrar',
}: {
  alCerrar: () => void;
  /** Alto de la barra de título: el botón la ocupa entera. */
  alto: number;
  etiqueta?: string;
}) {
  return (
    <button
      type="button"
      // Se cierra al BAJAR el puntero, no en `click`: es inmediato con el
      // dedo, y no hay forma de que un arrastre que empezó en la barra y
      // acabó aquí cierre la ventana sin querer. `stopPropagation` para que
      // la barra no lo tome por el comienzo de un arrastre.
      onPointerDown={(e) => {
        e.stopPropagation();
        alCerrar();
      }}
      // Con el teclado no hay puntero: Intro o Espacio llegan como un
      // `click` con `detail` a 0. El del ratón (detail ≥ 1) ya se atendió
      // arriba —y para entonces la ventana ni existe—.
      onClick={(e) => {
        if (e.detail === 0) alCerrar();
      }}
      aria-label={etiqueta}
      title={etiqueta}
      className="flex shrink-0 items-center justify-center bg-red-600 text-white outline-none transition-colors hover:bg-red-700 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-white/80 active:bg-red-800"
      style={{ width: ANCHO_CERRAR, height: alto, touchAction: 'none' }}
    >
      <XIcon className="h-5 w-5" strokeWidth={2.75} aria-hidden="true" />
    </button>
  );
}

/** Lo que queda de ventana a la vista, como mínimo, al arrastrarla fuera. */
const ASIDERO = 90;

/**
 * Arrastrar una ventana por su barra de título.
 *
 * `pos` es `null` mientras nadie la ha movido: quien la dibuja la centra.
 * Al primer arrastre pasa a coordenadas fijas, sembradas con las que tiene
 * en ese instante —sin eso daría un salto al primer movimiento—.
 *
 * `ancho` y `altoBarra` son los de la ventana: sirven para que no se pueda
 * sacar entera de la pantalla (siempre queda un trozo de barra que agarrar).
 */
export function useVentanaArrastrable(ancho: number, altoBarra: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);
  const agarre = useRef<{ dx: number; dy: number } | null>(null);

  const bajar = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    const r = ref.current?.getBoundingClientRect();
    if (!r) return;
    agarre.current = { dx: e.clientX - r.left, dy: e.clientY - r.top };
    setPos({ x: r.left, y: r.top });
    e.currentTarget.setPointerCapture(e.pointerId);
  }, []);

  const mover = useCallback(
    (e: ReactPointerEvent<HTMLElement>) => {
      const g = agarre.current;
      if (!g) return;
      const maxX = window.innerWidth - ASIDERO;
      const maxY = window.innerHeight - altoBarra;
      setPos({
        x: Math.min(Math.max(e.clientX - g.dx, ASIDERO - ancho), maxX),
        y: Math.min(Math.max(e.clientY - g.dy, 0), maxY),
      });
    },
    [ancho, altoBarra]
  );

  const soltar = useCallback((e: ReactPointerEvent<HTMLElement>) => {
    agarre.current = null;
    if (e.currentTarget.hasPointerCapture?.(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
  }, []);

  return {
    /** Va en el elemento raíz de la ventana. */
    ref,
    pos,
    /** `true` mientras se la está arrastrando (para el cursor). */
    arrastrando: agarre.current !== null,
    /** Van en la barra de título. */
    asa: {
      onPointerDown: bajar,
      onPointerMove: mover,
      onPointerUp: soltar,
      onPointerCancel: soltar,
    },
  };
}
