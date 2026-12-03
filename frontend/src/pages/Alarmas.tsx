// =========================================================================
// Alarmas.tsx  (ruta /alarmas)
// La pantalla de Alarmas como PÁGINA: a la que se llega desde el menú.
//
// La lista, las pestañas y los botones son `PanelAlarmas`, la misma pieza
// que el runtime enseña dentro de una ventana (`VentanaAlarmas`). Aquí solo
// se decide a dónde lleva la flecha de volver.
//
// LA FLECHA DE VOLVER VUELVE A DONDE SE ESTABA
//
//   No siempre al menú. Si a esta dirección se llegó desde otra pantalla
//   de la aplicación, vuelve a esa. Solo cuando no hay nada detrás (un
//   marcador, la URL escrita a mano) se va al menú.
// =========================================================================
import { useCallback } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { PanelAlarmas } from '../components/alarms/PanelAlarmas';

export function Alarmas() {
  const navigate = useNavigate();
  const location = useLocation();

  // Un paso atrás en el historial: la pantalla desde la que se entró.
  //
  // `key === 'default'` es la única entrada que NO tiene nada detrás: se
  // abrió esta dirección directamente. Ahí «atrás» sacaría de la aplicación,
  // así que se va al menú, que a su vez manda al runtime a quien no puede
  // usar el menú.
  const volver = useCallback(() => {
    if (location.key !== 'default') navigate(-1);
    else navigate('/menu');
  }, [location.key, navigate]);

  return <PanelAlarmas alVolver={volver} />;
}
