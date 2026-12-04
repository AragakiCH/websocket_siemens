// =========================================================================
// Bloqueado.tsx
// Un widget que esta cuenta puede VER pero no OPERAR.
//
// Lo decide un Supervisor en Cuentas → «Permisos en el runtime» → «Widgets
// concretos», no el widget: ahí se elige, pantalla por pantalla, qué widgets
// quedan ocultos o bloqueados para una categoría o para una cuenta (ver
// `services/permisosRuntime.ts`). Los ocultos ni se dibujan; los bloqueados
// pasan por aquí.
//
// CÓMO SE BLOQUEA
//
//   El widget se dibuja igual —sigue enseñando su valor en vivo— dentro de
//   una caja `inert`: ni el ratón ni el teclado entran (un Tab no puede
//   colarse en su campo). Encima va una lámina transparente que se queda
//   con el clic y explica por qué no pasa nada; sin ella, un botón que no
//   responde parece una avería.
//
//   Vale para cualquier widget, también los ZIP (van en un iframe): lo que
//   se bloquea es la caja, no lo de dentro.
// =========================================================================
import React, { useEffect, useRef } from 'react';
import { notificar } from './custom/recetas/avisos';

const AVISO =
  'Tu cuenta no puede operar este widget. Lo decide un Supervisor en Cuentas → Permisos en el runtime.';

export function Bloqueado({ children }: { children: React.ReactNode }) {
  const caja = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // `inert` todavía no está en los tipos de React 18: se pone a mano.
    const el = caja.current as (HTMLDivElement & { inert?: boolean }) | null;
    if (el) el.inert = true;
  }, []);
  return (
    <div style={{ position: 'relative', width: '100%', height: '100%' }}>
      <div
        ref={caja}
        aria-disabled
        style={{ width: '100%', height: '100%', pointerEvents: 'none' }}
      >
        {children}
      </div>
      <div
        data-widget-bloqueado
        title={AVISO}
        onClick={(e) => {
          e.stopPropagation();
          notificar(AVISO, 'aviso', 6000);
        }}
        style={{ position: 'absolute', inset: 0, cursor: 'not-allowed' }}
      />
    </div>
  );
}
