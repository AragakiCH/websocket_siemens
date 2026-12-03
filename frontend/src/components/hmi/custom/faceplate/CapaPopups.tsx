// =========================================================================
// custom/faceplate/CapaPopups.tsx
// Dibuja los faceplates que hay abiertos encima del sinóptico.
//
// LO QUE NO HAY AQUÍ
// Ni un motor de pintado, ni un cargador de pantallas, ni resolución de
// parámetros. Todo eso lo hace ya `PantallaEmbebida`, que es lo que dibuja un
// faceplate incrustado en el lienzo. Una ventana es esa MISMA pieza con un
// marco alrededor y `position: fixed`. Si el popup tuviera su propio camino
// de dibujo, un tipo de faceplate se vería de dos maneras distintas según
// dónde se abriera, y sólo se descubriría en planta.
//
// SE PUEDE ARRASTRAR
// Porque un faceplate no modal se abre justo para poder seguir mirando el
// proceso de debajo, y el sitio donde estorba depende de dónde esté el equipo
// en el sinóptico. Sin poder moverla, la ventana tapa precisamente lo que se
// quería vigilar.
//
// LA X ES GRANDE Y ROJA
// La misma que la de la ventana de Alarmas (`ui/Ventana.tsx`): ocupa todo el
// alto de la barra, pegada a la esquina. La de antes era un aspa de 14 px y
// en planta costaba acertarle.
//
// SE CIERRAN AL NAVEGAR
// Un faceplate pertenece a la pantalla desde la que se abrió. Dejarlo
// flotando sobre otra sección deja al operario mirando los datos de un equipo
// que ya no está en pantalla, creyendo que son del que sí está. Eso es peor
// que cerrar de más.
// =========================================================================
import { Suspense, lazy, useEffect } from 'react';
import { Loader2Icon } from 'lucide-react';
import { usePopups, cerrarPopup, cerrarTodos, type PopupAbierto } from './popups';
import { useVistaActiva, GRUPO_POR_DEFECTO } from '../navegacion/store';
import { useTamanoPantalla } from '../navegacion/PantallaEmbebida';
import { BotonCerrarVentana, useVentanaArrastrable } from '../../../ui/Ventana';

const PantallaEmbebida = lazy(() => import('../navegacion/PantallaEmbebida'));

/**
 * Alto de la barra de título, en px. Hace falta para las cuentas del
 * arrastre. (Eran 36: con 40 el botón de cerrar da para el dedo.)
 */
const BARRA = 40;

function Ventana({ popup, indice }: { popup: PopupAbierto; indice: number }) {
  const tam = useTamanoPantalla(popup.tipo);

  // El tamaño con el que se DIBUJÓ el tipo, salvo que la acción diga otro.
  // Es lo que uno espera: la ventana sale como la dibujaste, no encogida a
  // una medida genérica que obliga a mirar todo escalado.
  const ancho = popup.ancho || tam?.ancho || 520;
  const alto = (popup.alto || tam?.alto || 380) + BARRA;

  // Se arrastra por la barra (ver `ui/Ventana.tsx`).
  const { ref, pos, asa, arrastrando } = useVentanaArrastrable(ancho, BARRA);

  const z = 1000 + indice * 2;

  return (
    <>
      {popup.modal && (
        // El velo se cierra al pulsarlo. Es una ventana de consulta, no una
        // confirmación: las órdenes que hay dentro ya preguntan por su cuenta,
        // así que salir por descuido no ejecuta nada.
        <div
          onPointerDown={() => cerrarPopup(popup.id)}
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: z,
            background: 'rgba(15,23,42,0.45)',
            backdropFilter: 'blur(1px)',
          }}
        />
      )}

      {/* `data-faceplate` y `data-tags`: qué tipo es y con qué tags se abrió,
          a la vista en el DOM. Cuando alguien avisa de que «el faceplate
          enseña otro equipo», eso se resuelve mirando el elemento, sin tener
          que reproducir nada. */}
      <div
        ref={ref}
        role="dialog"
        aria-modal={popup.modal}
        aria-label={popup.titulo || 'Faceplate'}
        data-faceplate={popup.tipo}
        data-tags={JSON.stringify(popup.params)}
        className="overflow-hidden rounded-xl border border-tema-borde-suave bg-tema-superficie shadow-[0_24px_64px_-16px_rgba(15,23,42,0.45)]"
        style={{
          position: 'fixed',
          zIndex: z + 1,
          width: ancho,
          height: alto,
          maxWidth: 'calc(100vw - 24px)',
          maxHeight: 'calc(100vh - 24px)',
          boxSizing: 'border-box',
          display: 'flex',
          flexDirection: 'column',
          ...(pos
            ? { left: pos.x, top: pos.y }
            : { left: '50%', top: '50%', transform: 'translate(-50%, -50%)' }),
        }}
      >
        <div
          {...asa}
          // Sin relleno a la derecha: el botón de cerrar llega a la esquina.
          className="flex shrink-0 select-none items-center justify-between gap-2 border-b border-tema-borde-suave bg-tema-superficie-alt pl-3"
          style={{ height: BARRA, cursor: arrastrando ? 'grabbing' : 'grab', touchAction: 'none' }}
        >
          <span className="truncate text-xs font-bold text-tema-sobre-superficie">
            {popup.titulo || 'Faceplate'}
          </span>
          <BotonCerrarVentana alto={BARRA} alCerrar={() => cerrarPopup(popup.id)} />
        </div>

        <div style={{ position: 'relative', flex: 1, minHeight: 0 }}>
          <Suspense
            fallback={
              <div className="flex h-full items-center justify-center gap-2 text-xs text-tema-sobre-superficie-alt">
                <Loader2Icon className="h-3.5 w-3.5 animate-spin" />
                Cargando…
              </div>
            }
          >
            {/* La `key` lleva los tags: dos ventanas del mismo tipo con
                equipos distintos no pueden compartir estado de dibujo. */}
            <PantallaEmbebida
              key={`${popup.tipo}|${JSON.stringify(popup.params)}`}
              projectId={popup.tipo}
              modo="ajustar"
              interactivo
              mapaTags={popup.params}
            />
          </Suspense>
        </div>
      </div>
    </>
  );
}

export default function CapaPopups() {
  const popups = usePopups();
  const vista = useVistaActiva(GRUPO_POR_DEFECTO);
  const hay = popups.length > 0;

  // Cambiar de sección cierra lo que hubiera abierto. Ver la cabecera.
  useEffect(() => {
    cerrarTodos();
  }, [vista]);

  // Escape NO cierra el faceplate: se cierra con su X (o al cambiar de
  // sección). Un Escape pulsado para otra cosa lo cerraba sin querer.

  if (!hay) return null;

  return (
    <>
      {popups.map((p, i) => (
        <Ventana key={p.id} popup={p} indice={i} />
      ))}
    </>
  );
}
