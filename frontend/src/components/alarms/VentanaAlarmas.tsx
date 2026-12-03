// =========================================================================
// alarms/VentanaAlarmas.tsx
// Las alarmas, en una VENTANA encima del proceso.
//
// QUÉ SE PIDIÓ
// Que «Ver todas» no sacara al operador del sinóptico a otra pantalla, sino
// que la lista saliera encima, como la ventana «Alarm Summary» del SCADA que
// había antes: se mira, se reconoce, se cierra, y debajo sigue la misma
// sección con sus valores en vivo. (Observaciones de planta, dic 2026.)
//
// QUÉ ES
// El mismo `PanelAlarmas` de la página `/alarmas` —pendientes, histórico,
// reconocer una o todas—, metido en un marco flotante:
//
//   · MODAL. Lleva un velo detrás: mientras está abierta no se opera el
//     sinóptico de debajo por accidente. Pulsar el velo la cierra —es una
//     ventana de consulta, igual que un faceplate modal—.
//   · SE ARRASTRA por su barra, para apartarla y mirar lo que tapa.
//   · SE CIERRA con la X grande y roja de la esquina (`ui/Ventana.tsx`).
//     Escape NO la cierra: en pantalla completa Escape ya significa otra
//     cosa, y en los faceplates se quitó por cerrarlos sin querer.
//
// La monta el runtime, una vez, y se abre desde `estadoVentanaAlarmas.ts`.
// =========================================================================
import { useEffect } from 'react';
import { BARRA_VENTANA_ALARMAS, PanelAlarmas } from './PanelAlarmas';
import {
  cerrarVentanaAlarmas,
  registrarAnfitrionAlarmas,
  useVentanaAlarmasAbierta,
} from './estadoVentanaAlarmas';
import { useVentanaArrastrable } from '../ui/Ventana';

/** Tamaño de la ventana. La tabla pide 1.100 px; se le da algo más. */
const ANCHO = 1280;
const ALTO = 780;
/** Por encima de los faceplates (que van de 1000 en adelante). */
const Z = 3000;

function Marco() {
  const { ref, pos, asa, arrastrando } = useVentanaArrastrable(
    ANCHO,
    BARRA_VENTANA_ALARMAS
  );

  return (
    <>
      <div
        onPointerDown={cerrarVentanaAlarmas}
        // Velo tenue y SIN desenfoque: lo de debajo es el proceso, y tiene
        // que seguir leyéndose con la ventana apartada a un lado.
        style={{
          position: 'fixed',
          inset: 0,
          zIndex: Z,
          background: 'rgba(15,23,42,0.32)',
        }}
      />
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label="Alarmas"
        data-ventana="alarmas"
        className="overflow-hidden rounded-xl border border-slate-300 bg-white shadow-[0_24px_64px_-16px_rgba(15,23,42,0.55)] dark:border-navy-slate dark:bg-navy"
        style={{
          position: 'fixed',
          zIndex: Z + 1,
          width: ANCHO,
          height: ALTO,
          maxWidth: 'calc(100vw - 24px)',
          maxHeight: 'calc(100vh - 24px)',
          boxSizing: 'border-box',
          ...(pos
            ? { left: pos.x, top: pos.y }
            : { left: '50%', top: '50%', transform: 'translate(-50%, -50%)' }),
        }}
      >
        <PanelAlarmas
          ventana={{ alCerrar: cerrarVentanaAlarmas, asa, arrastrando }}
        />
      </div>
    </>
  );
}

export default function VentanaAlarmas() {
  const abierta = useVentanaAlarmasAbierta();

  // Mientras esta pieza esté montada, «Ver todas» abre la ventana en vez de
  // ir a la página. Al desmontarse (se sale del runtime) se cierra.
  useEffect(() => registrarAnfitrionAlarmas(), []);

  // `Marco` aparte y montado SOLO con la ventana abierta: así su posición
  // (dónde la dejó el arrastre) y lo que cargó el panel empiezan de cero
  // cada vez que se abre, y cerrada no pide nada al servidor.
  return abierta ? <Marco /> : null;
}
