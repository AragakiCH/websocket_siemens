// =========================================================================
// CasillaMascara — la casilla «Bits» del reset al reconocer.
//
// Cuando el tag de reset es un ENTERO, aquí se dice qué bits toca la acción
// (pulso, poner a 1, poner a 0 o invertir); los demás bits del entero se
// quedan como estén. Vacía = se escribe en el tag entero.
//
// Se teclea como se piensa en planta —las posiciones: `0, 3, 5-7`— o como
// está en TIA —el valor: `16#00E9`—. Al salir de la casilla (o con Enter) se
// lee, y lo que queda escrito son siempre las posiciones, que es lo que se
// reconoce de un vistazo; el valor en hexadecimal va en el `title`.
//
// Lo que NO se entiende no se guarda: la casilla se pone en rojo, dice por
// qué debajo, y la alarma se queda con la máscara que tenía.
// =========================================================================
import { useEffect, useRef, useState } from 'react';
import {
  bitsDeMascara,
  hexDeMascara,
  leerMascara,
  mascaraCabe,
} from '../../services/resetAlarma';

interface Props {
  /** La máscara guardada (`0x00E9`), o `''`. */
  mascara: string;
  /** Bits del tag (8, 16, 32, 64), o 0 si no se sabe. */
  bits: number;
  /** Por qué esa máscara no vale AHÍ (el tag no es un entero), o `''`. */
  aviso?: string;
  /** Para el lector de pantalla: «Bits del reset de la alarma 12». */
  etiqueta: string;
  onCambiar: (mascara: string) => void;
  /** Ancho y demás, según dónde va (celda de la tabla o barra en bloque). */
  className?: string;
  /** Fondo blanco (barra en bloque) en vez de transparente (celda). */
  conFondo?: boolean;
}

export function CasillaMascara({
  mascara,
  bits,
  aviso = '',
  etiqueta,
  onCambiar,
  className = '',
  conFondo = false,
}: Props) {
  const [texto, setTexto] = useState(() => bitsDeMascara(mascara));
  const [error, setError] = useState('');
  // Mientras se teclea no se pisa lo escrito con lo guardado: un guardado
  // que vuelve a mitad de palabra borraría lo que se está escribiendo.
  const tecleando = useRef(false);

  useEffect(() => {
    if (tecleando.current) return;
    setTexto(bitsDeMascara(mascara));
    setError('');
  }, [mascara]);

  const confirmar = () => {
    tecleando.current = false;
    const leida = leerMascara(texto);
    if (leida.error) {
      setError(leida.error);
      return;
    }
    if (!mascaraCabe(leida.mascara, bits)) {
      setError(
        `No cabe: el tag tiene ${bits} bits, del 0 al ${bits - 1}.`
      );
      return;
    }
    setError('');
    setTexto(bitsDeMascara(leida.mascara));
    if (leida.mascara !== mascara) onCambiar(leida.mascara);
  };

  const problema = error || aviso;
  const ayuda = problema
    ? problema
    : mascara
      ? `Solo se tocan los bits ${bitsDeMascara(mascara)} del entero ` +
        `(${hexDeMascara(mascara)}); los demás se quedan como estén. ` +
        'Vacía = se escribe en el tag entero.'
      : 'Máscara de bits, para un tag ENTERO: la acción toca solo estos bits ' +
        'y deja los demás como estén. Se escriben las posiciones (0, 3, 5-7; ' +
        'el bit 0 es el de menos peso) o el valor (16#00E9). Vacía = se ' +
        'escribe en el tag entero.';

  return (
    <div className={`min-w-0 ${className}`}>
      <input
        type="text"
        inputMode="text"
        spellCheck={false}
        autoComplete="off"
        value={texto}
        onChange={(e) => {
          tecleando.current = true;
          setTexto(e.target.value);
          setError('');
        }}
        onBlur={confirmar}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            (e.target as HTMLInputElement).blur();
          } else if (e.key === 'Escape') {
            tecleando.current = false;
            setTexto(bitsDeMascara(mascara));
            setError('');
          }
        }}
        placeholder="Bits: todos"
        aria-label={etiqueta}
        aria-invalid={problema ? true : undefined}
        title={ayuda}
        className={`w-full rounded-md border py-1 px-1.5 font-mono text-[11px] outline-none transition placeholder:font-sans placeholder:text-slate-400 focus:ring-2 dark:placeholder:text-slate-500 ${
          conFondo ? 'bg-white dark:bg-navy' : 'bg-transparent hover:bg-white focus:bg-white dark:hover:bg-navy dark:focus:bg-navy'
        } ${
          problema
            ? 'border-state-error/70 text-state-error focus:border-state-error focus:ring-state-error/20'
            : 'border-slate-200 text-navy focus:border-siemens focus:ring-siemens/20 dark:border-navy-slate dark:text-slate-100'
        }`}
      />
      {problema && (
        <p role="alert" className="mt-0.5 text-[10px] leading-tight text-state-error">
          {problema}
        </p>
      )}
    </div>
  );
}
