/**
 * LA VENTANA DE ESCRITORIO, VISTA DESDE LA PÁGINA
 * ===============================================
 *
 * Cuando Psi Core se abre en su ventana propia (y no en un navegador), el
 * programa publica en la página `window.pywebview.api`: unas pocas órdenes
 * para la VENTANA que la página no puede dar por sí sola. Ver
 * `desktop/puente_ventana.py`.
 *
 *   pantalla_completa()   pone o quita la pantalla completa de la ventana.
 *                         En un navegador basta `requestFullscreen()`; en la
 *                         ventana del programa eso no agranda nada.
 *   confirmar_cierre(b)   con `true`, cerrar la ventana pregunta antes.
 *   estado()              cómo está la ventana ahora.
 *
 * En un navegador normal ese objeto no existe: `apiEscritorio()` da `null` y
 * la vista sigue con lo de siempre.
 *
 * El objeto se inyecta DESPUÉS de cargar la página (lo anuncia el evento
 * `pywebviewready`), así que quien lo necesite al arrancar usa
 * `alHaberEscritorio`, que avisa en cuanto esté.
 */

export interface EstadoEscritorio {
  pantalla_completa: boolean;
  confirmar_cierre: boolean;
}

export interface ApiEscritorio {
  /** Sin argumento alterna. Devuelve cómo queda. */
  pantallaCompleta(activar?: boolean): Promise<boolean>;
  confirmarCierre(activo: boolean): Promise<boolean>;
  estado(): Promise<EstadoEscritorio>;
}

interface ApiCruda {
  pantalla_completa?: (...a: unknown[]) => Promise<unknown>;
  confirmar_cierre?: (...a: unknown[]) => Promise<unknown>;
  estado?: () => Promise<unknown>;
}

function cruda(): ApiCruda | null {
  const w = window as unknown as { pywebview?: { api?: ApiCruda } };
  const api = w.pywebview?.api;
  return api && typeof api.pantalla_completa === 'function' ? api : null;
}

// Cada orden la atiende el programa en un hilo aparte: dos seguidas
// («confirma» y «ya no confirmes») podrían llegar cruzadas. Se mandan de una
// en una: la siguiente sale cuando la anterior ha contestado.
let cola: Promise<unknown> = Promise.resolve();

function enCola<T>(orden: () => Promise<T>): Promise<T> {
  const r = cola.then(orden, orden);
  cola = r.catch(() => undefined);
  return r;
}

const API: ApiEscritorio = {
  pantallaCompleta(activar) {
    return enCola(async () => {
      const api = cruda();
      if (!api?.pantalla_completa) return false;
      const r =
        activar === undefined
          ? await api.pantalla_completa()
          : await api.pantalla_completa(activar);
      return r === true;
    });
  },
  confirmarCierre(activo) {
    return enCola(async () => {
      const api = cruda();
      if (!api?.confirmar_cierre) return false;
      return (await api.confirmar_cierre(activo)) === true;
    });
  },
  estado() {
    return enCola(async () => {
      const api = cruda();
      const r = (api?.estado ? await api.estado() : null) as
        | Partial<EstadoEscritorio>
        | null;
      return {
        pantalla_completa: r?.pantalla_completa === true,
        confirmar_cierre: r?.confirmar_cierre === true,
      };
    });
  },
};

/** Las órdenes para la ventana, o `null` si esto es un navegador. */
export function apiEscritorio(): ApiEscritorio | null {
  return cruda() ? API : null;
}

/**
 * Llama a `f` con las órdenes de la ventana en cuanto existan: ya mismo si
 * están, o cuando el programa las anuncie. En un navegador no llama nunca.
 * Devuelve cómo dejar de esperar.
 */
export function alHaberEscritorio(f: (api: ApiEscritorio) => void): () => void {
  const ya = apiEscritorio();
  if (ya) {
    f(ya);
    return () => undefined;
  }
  const alAnunciar = () => {
    const api = apiEscritorio();
    if (!api) return;
    window.removeEventListener('pywebviewready', alAnunciar);
    f(api);
  };
  window.addEventListener('pywebviewready', alAnunciar);
  return () => window.removeEventListener('pywebviewready', alAnunciar);
}
