import React from 'react';
import {
  avisoOcultas,
  filtrarGrupos,
  mismoCatalogo,
  UMBRAL_BUSCADOR,
  type FichaVariable,
  type GrupoOpciones,
  type ResultadoFiltro } from
'./opciones';
// Compact labeled control row used across the app (inspector, config, login).
const inputBase =
'w-full rounded-lg border border-slate-200 bg-white text-navy outline-none transition focus:border-siemens focus:ring-2 focus:ring-siemens/20 dark:border-navy-slate dark:bg-navy dark:text-slate-100 dark:placeholder-slate-500';
const labelBase =
'mb-1 block text-xs font-medium text-slate-500 dark:text-slate-400';
export function TextField({
  label,
  value,
  onChange,
  type = 'text',
  placeholder,
  icon







}: {label?: string;value: string;onChange: (v: string) => void;type?: string;placeholder?: string;icon?: React.ReactNode;}) {
  return (
    <label className="block">
      {label && <span className={labelBase}>{label}</span>}
      <div className="relative">
        {icon &&
        <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400">
            {icon}
          </span>
        }
        <input
          type={type}
          value={value}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
          className={`${inputBase} py-2 ${icon ? 'pl-10 pr-3' : 'px-3'} text-sm`} />
        
      </div>
    </label>);

}
export function NumberField({
  label,
  value,
  onChange,
  step = 1





}: {label: string;value: number;onChange: (v: number) => void;step?: number;}) {
  return (
    <label className="block">
      <span className={labelBase}>{label}</span>
      <input
        type="number"
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className={`${inputBase} px-3 py-2 text-sm`} />
      
    </label>);

}
export function SelectField<T extends string | number>({
  label,
  value,
  options,
  onChange








}: {label: string;value: T;options: {label: string;value: T;}[];onChange: (v: T) => void;}) {
  return (
    <label className="block">
      <span className={labelBase}>{label}</span>
      <select
        value={String(value)}
        onChange={(e) => {
          const raw = e.target.value;
          const match = options.find((o) => String(o.value) === raw);
          if (match) onChange(match.value);
        }}
        className={`${inputBase} px-3 py-2 text-sm`}>
        
        {options.map((o) =>
        <option key={String(o.value)} value={String(o.value)}>
            {o.label}
          </option>
        )}
      </select>
    </label>);

}

// ─── Buscar dentro de un desplegable ─────────────────────────────

// Buscar en las opciones y decidir cuántas se pintan vive en `opciones.ts`
// (sin React, para poder probarlo solo). Aquí se reexporta lo que ya se
// importaba desde este archivo.
export { normalizarBusqueda, filtrarGrupos } from './opciones';

/**
 * Lo que se pinta de un desplegable de variables para lo escrito en su
 * buscador.
 *
 * El texto se aplica con prioridad BAJA (`useDeferredValue`): cada tecla se
 * ve al instante en el campo, y la lista se rehace cuando el navegador tiene
 * un hueco. Con miles de variables, rehacerla en cada pulsación dejaba el
 * cuadro de texto a trompicones.
 */
export function useFiltroOpciones(
  grupos: GrupoOpciones[],
  busca: string,
  valorActual: string,
): ResultadoFiltro {
  const texto = React.useDeferredValue(busca);
  return React.useMemo(
    () => filtrarGrupos(grupos, texto, valorActual),
    [grupos, texto, valorActual],
  );
}

/**
 * La lista con las mismas variables que la de la lectura anterior mientras
 * no cambie el catálogo (ids, nombres, tipos). Sirve de dependencia para
 * todo lo que solo depende de QUÉ variables hay y no de cuánto valen.
 */
export function useCatalogoEstable<T extends FichaVariable>(lista: T[]): T[] {
  const ref = React.useRef(lista);
  if (ref.current !== lista && !mismoCatalogo(ref.current, lista)) {
    ref.current = lista;
  }
  return ref.current;
}

/** Las <option> de unos grupos ya filtrados, con el aviso de las que faltan. */
export function OpcionesDeGrupos({
  grupos,
  ocultas,
}: {grupos: GrupoOpciones[];ocultas: number;}) {
  return (
    <>
      {grupos.map((g, i) => {
        if (g.options.length === 0) return null;
        const opciones = g.options.map((o) =>
        <option key={o.value} value={o.value}>
            {o.label}
          </option>
        );
        // Grupo sin título: opciones sueltas arriba de todo (el "Ninguna").
        if (!g.label) return <React.Fragment key={`_sueltas${i}`}>{opciones}</React.Fragment>;
        return (
          <optgroup key={g.label} label={g.label}>
            {opciones}
          </optgroup>);

      })}
      {ocultas > 0 &&
      <option disabled value="__ocultas__">
          {avisoOcultas(ocultas)}
        </option>
      }
    </>);

}

/**
 * El campo de búsqueda que va ENCIMA de un desplegable de variables.
 *
 * Encima y no dentro: el desplegable es el nativo del navegador, que no
 * admite nada dentro, y con doscientas variables de un PLC bajar con la
 * rueda hasta `PLC_PRG.rVar87` no es manera.
 */
export function BuscadorOpciones({
  valor,
  onCambiar,
  coinciden,
  total,
  marcador = 'Buscar variable…',
  compacto



}: {valor: string;onCambiar: (v: string) => void;coinciden: number;total: number;marcador?: string;compacto?: boolean;}) {
  const buscando = valor.trim() !== '';
  return (
    <div className="relative mb-1.5">
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400">

        <circle cx="11" cy="11" r="7" />
        <path d="m21 21-4.3-4.3" />
      </svg>
      <input
        type="text"
        value={valor}
        placeholder={marcador}
        spellCheck={false}
        onChange={(e) => onCambiar(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Escape') onCambiar('');
        }}
        className={`${inputBase} ${compacto ? 'py-1 text-[11px]' : 'py-1.5 text-xs'} pl-8 ${
        buscando ? 'pr-[4.6rem]' : 'pr-2'}`
        } />

      {buscando &&
      <span className="absolute right-1.5 top-1/2 flex -translate-y-1/2 items-center gap-1">
          <span
          className={`text-[10px] tabular-nums ${
          coinciden === 0 ? 'font-semibold text-amber-500' : 'text-slate-400'}`
          }>

            {coinciden}/{total}
          </span>
          <button
          type="button"
          onClick={() => onCambiar('')}
          title="Limpiar la búsqueda"
          className="flex h-5 w-5 items-center justify-center rounded text-slate-400 transition hover:bg-slate-100 hover:text-navy dark:hover:bg-navy-slate dark:hover:text-slate-100">

            ×
          </button>
        </span>
      }
    </div>);

}

/**
 * Igual que SelectField pero con las opciones repartidas en <optgroup>.
 *
 * Existe para el enlace de variables del Inspector: hace falta separar las
 * compatibles de las que no lo son SIN sacar a estas últimas de la lista.
 * Un grupo vacío no se dibuja, así que cuando todas las variables calzan se
 * ve exactamente igual que un select normal.
 *
 * Con `buscable` lleva encima un campo para filtrar la lista. Sin él queda
 * exactamente como estaba.
 */
export function SelectGroupField({
  label,
  value,
  groups,
  onChange,
  buscable




}: {label: string;value: string;groups: GrupoOpciones[];onChange: (v: string) => void;buscable?: boolean;}) {
  const [busca, setBusca] = React.useState('');
  const filtro = useFiltroOpciones(groups, busca, value);
  // Un desplegable con cientos de opciones lleva buscador aunque no lo pida:
  // sin él no habría forma de llegar a las que el tope deja sin pintar.
  const conBuscador = buscable || filtro.total > UMBRAL_BUSCADOR;

  const desplegable =
  <select
    value={value}
    onChange={(e) => onChange(e.target.value)}
    className={`${inputBase} px-3 py-2 text-sm`}>

      <OpcionesDeGrupos grupos={filtro.grupos} ocultas={filtro.ocultas} />
    </select>;


  if (!conBuscador) {
    return (
      <label className="block">
        <span className={labelBase}>{label}</span>
        {desplegable}
      </label>);

  }

  // Con buscador NO va todo dentro de un <label>: pulsar el rótulo enfocaría
  // el primer control, que sería el buscador y no el desplegable.
  return (
    <div className="block">
      <span className={labelBase}>{label}</span>
      <BuscadorOpciones
        valor={busca}
        onCambiar={setBusca}
        coinciden={filtro.coinciden}
        total={filtro.total} />

      {desplegable}
    </div>);

}
export function ColorField({
  label,
  value,
  onChange




}: {label: string;value: string;onChange: (v: string) => void;}) {
  return (
    <label className="flex items-center justify-between gap-2">
      <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
        {label}
      </span>
      <div className="flex items-center gap-2">
        <span className="font-mono text-[11px] text-slate-400">{value}</span>
        <input
          type="color"
          value={value.length === 7 ? value : '#009999'}
          onChange={(e) => onChange(e.target.value)}
          className="h-7 w-9 cursor-pointer rounded border border-slate-200 bg-white p-0.5 dark:border-navy-slate dark:bg-navy" />
        
      </div>
    </label>);

}
export function ToggleField({
  label,
  value,
  onChange




}: {label: string;value: boolean;onChange: (v: boolean) => void;}) {
  return (
    <div className="flex items-center justify-between">
      <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
        {label}
      </span>
      <button
        type="button"
        onClick={() => onChange(!value)}
        className={`relative h-5 w-9 rounded-full transition-colors ${value ? 'bg-siemens' : 'bg-slate-300 dark:bg-navy-slate'}`}>
        
        <span
          className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${value ? 'left-4' : 'left-0.5'}`} />
        
      </button>
    </div>);

}
export function SliderField({
  label,
  value,
  min,
  max,
  step = 1,
  onChange,
  suffix








}: {label: string;value: number;min: number;max: number;step?: number;onChange: (v: number) => void;suffix?: string;}) {
  // MIENTRAS SE ARRASTRA, el valor que se ve es uno local.
  //
  // Antes cada paso del deslizador llamaba a `onChange`, que cambia el
  // diseño y obliga a repintar el lienzo entero y el Inspector ANTES de que
  // el tirador pudiera moverse otra vez: con un proyecto grande el tirador
  // iba a saltos detrás del ratón. Ahora el tirador y el número se mueven al
  // instante con el valor local, y el cambio al diseño se pide como
  // TRANSICIÓN (prioridad baja, y como mucho uno por fotograma): React lo
  // pinta en los huecos y descarta los pasos intermedios que ya no hacen
  // falta. Al soltar, el valor final se aplica siempre.
  const [local, setLocal] = React.useState<number | null>(null);
  const ultimo = React.useRef<number | null>(null);
  const cuadro = React.useRef(0);
  const alCambiar = React.useRef(onChange);
  alCambiar.current = onChange;

  const aplicar = () => {
    cuadro.current = 0;
    const v = ultimo.current;
    if (v !== null) React.startTransition(() => alCambiar.current(v));
  };
  const pedir = (v: number) => {
    ultimo.current = v;
    if (!cuadro.current) cuadro.current = requestAnimationFrame(aplicar);
  };
  // Al soltar (ratón, tecla o foco) el valor final se aplica YA, no como
  // transición: así el diseño y el tirador quedan iguales en el mismo
  // pintado y el tirador no rebota al valor de antes.
  const soltar = () => {
    const v = ultimo.current;
    if (v === null) return;
    if (cuadro.current) cancelAnimationFrame(cuadro.current);
    cuadro.current = 0;
    ultimo.current = null;
    alCambiar.current(v);
    setLocal(null);
  };
  React.useEffect(() => () => {
    // Si el Inspector se cierra a medio arrastre, lo último no se pierde.
    if (cuadro.current) cancelAnimationFrame(cuadro.current);
    const v = ultimo.current;
    ultimo.current = null;
    if (v !== null) alCambiar.current(v);
  }, []);

  const visto = local ?? value;
  return (
    <label className="block">
      <div className="mb-1 flex items-center justify-between">
        <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
          {label}
        </span>
        <span className="text-[11px] font-semibold text-navy dark:text-slate-100">
          {visto}
          {suffix}
        </span>
      </div>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={visto}
        onChange={(e) => {
          const v = Number(e.target.value);
          setLocal(v);
          pedir(v);
        }}
        onPointerUp={soltar}
        onKeyUp={soltar}
        onBlur={soltar}
        className="w-full accent-siemens" />
      
    </label>);

}
