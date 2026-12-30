// =========================================================================
// CeldaTagReset — la casilla del tag en la columna «Reset al reconocer».
//
// Es el mismo `SelectorTagPlc` de siempre, pero lo que se TECLEA se queda en
// la casilla hasta que se termina: se guarda al ELEGIR de la lista, al
// pulsar Enter o al salir de la casilla. Mientras se escribe no se manda
// nada.
//
// POR QUÉ
//
//   Hasta la 1.7.0 cada tecla iba a la cola de guardado, y a los 600 ms de
//   parar de escribir salía un PATCH con lo que hubiera en ese momento. El
//   servidor exige que el tag de reset sea `<plc>|<tag>` (decide dónde se
//   ESCRIBE en la máquina al reconocer; no es un texto libre como el
//   nombre), así que un texto a medias —«192», «Reset_L3» sin el PLC
//   delante, lo que se escribe para buscar en la lista— se rechazaba: salía
//   «No se pudo guardar», la pantalla releía todas las alarmas (la lista
//   desaparecía un momento) y la casilla volvía a lo que hubiera guardado.
//   No había forma de terminar de escribir el tag.
//
//   Además, un tag de reset a medio escribir que SÍ tuviera la forma
//   (`plc|Reset_L`) se guardaba un instante como reset de la alarma. Ahí no
//   debe haber nunca un tag que nadie ha terminado de elegir.
//
// LO QUE NO SE PUEDE GUARDAR
//
//   Si al salir lo escrito no tiene la forma `<plc>|<tag>`, no se manda: la
//   casilla se marca en rojo, dice qué falta, y CONSERVA lo escrito para
//   seguir. La alarma se queda con el reset que tenía.
// =========================================================================
import { useEffect, useRef, useState } from 'react';
import { SelectorTagPlc } from '../recipes/SelectorTagPlc';
import type { TagRemoto } from '../flows/api';
import { faltaEnTagDeReset } from '../../services/resetAlarma';

interface Props {
  /** El tag de reset guardado (`<plc>|<tag>`), o `''`. */
  guardado: string;
  tags: TagRemoto[];
  cargando: boolean;
  sinPlcs: boolean;
  /** Para el lector de pantalla: «Tag de reset de la alarma 12». */
  etiqueta: string;
  /**
   * El tag ya decidido. `deLaLista` es `true` cuando se eligió entre los
   * descubiertos y `false` cuando se escribió a mano. `''` = quitar el reset.
   */
  onConfirmar: (tag: string, deLaLista: boolean) => void;
}

export function CeldaTagReset({
  guardado,
  tags,
  cargando,
  sinPlcs,
  etiqueta,
  onConfirmar,
}: Props) {
  // Lo que se está escribiendo y todavía no se ha guardado. `null` = la
  // casilla enseña lo guardado.
  const [borrador, setBorrador] = useState<string | null>(null);
  const [falta, setFalta] = useState('');
  // En un ref además del estado: salir de la casilla y elegir de la lista
  // pueden llegar seguidos, y el segundo no debe leer un borrador viejo.
  const borradorRef = useRef<string | null>(null);

  const poner = (v: string | null) => {
    borradorRef.current = v;
    setBorrador(v);
  };

  // Si lo guardado cambia desde fuera (el reset «en bloque», o la fila que
  // se restaura tras un guardado rechazado), manda lo guardado.
  useEffect(() => {
    borradorRef.current = null;
    setBorrador(null);
    setFalta('');
  }, [guardado]);

  const confirmar = () => {
    const escrito = borradorRef.current;
    if (escrito === null) return;
    const t = escrito.trim();
    if (t === guardado.trim()) {
      poner(null);
      setFalta('');
      return;
    }
    const problema = faltaEnTagDeReset(t);
    if (problema) {
      // No se manda y no se borra: se puede seguir escribiendo.
      setFalta(problema);
      return;
    }
    poner(null);
    setFalta('');
    onConfirmar(t, false);
  };

  return (
    <div
      data-celda-reset
      data-sin-guardar={borrador !== null ? '1' : undefined}
      onBlur={(e) => {
        // Solo al salir de la casilla de verdad: pasar el foco a algo de
        // dentro (la lista de sugerencias) no es terminar de escribir.
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) confirmar();
      }}
      onKeyDown={(e) => {
        // Enter sin sugerencia que elegir (el selector ya se quedó con el
        // Enter si eligió una): se da por terminado lo escrito.
        if (e.key === 'Enter' && !e.defaultPrevented) confirmar();
      }}
    >
      <div
        className={
          falta ? 'rounded-md ring-1 ring-state-error/70' : undefined
        }
      >
        <SelectorTagPlc
          valor={borrador ?? guardado}
          tags={tags}
          cargando={cargando}
          sinPlcs={sinPlcs}
          placeholder="Sin reset"
          etiqueta={etiqueta}
          onElegir={(tag, _tipoTia, deLaLista) => {
            if (deLaLista === true) {
              poner(null);
              setFalta('');
              onConfirmar(tag, true);
            } else {
              poner(tag);
              setFalta('');
            }
          }}
        />
      </div>
      {falta && (
        <p
          role="alert"
          data-falta-reset
          className="mt-0.5 pl-1 text-[10px] leading-tight text-state-error"
        >
          {falta}
        </p>
      )}
    </div>
  );
}
