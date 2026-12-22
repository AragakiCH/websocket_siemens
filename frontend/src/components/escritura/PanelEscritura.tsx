// =========================================================================
// PanelEscritura.tsx
// La LISTA BLANCA de escritura: qué tags del PLC puede tocar el HMI.
//
// QUÉ DECIDE ESTA PANTALLA
// El backend no escribe en un tag porque el servidor OPC UA lo declare
// escribible — declara escribibles muchísimas más variables de las que tiene
// sentido tocar desde un HMI. Escribe en los que alguien dio de alta AQUÍ, con
// sus límites. Hasta ahora eso solo se podía hacer por Swagger.
//
// LA REGLA QUE NO SE VE EN NINGÚN ENDPOINT, Y QUE ES LA IMPORTANTE
// Un tag solo es escribible DE VERDAD si el programa del PLC no le asigna
// nada. Si el programa hace `rVar33 := ...` en cada ciclo, la escritura entra
// y el siguiente scan la machaca: el valor vive milisegundos. El backend
// avisa —relee el tag y devuelve `coincide: false`— pero para entonces ya se
// habilitó algo que no debía.
//
// Peor aún: ese valor vive un ciclo, y en ESE ciclo otra parte del programa
// puede leerlo. Por eso el aviso está arriba del todo y no en una ayuda
// escondida: la división es consignas y comandos (del HMI) contra medidas,
// estados y calculados (del PLC).
//
// POR QUÉ HABILITAR CUESTA MÁS CLICS QUE DESHABILITAR
// Deshabilitar hace el sistema MÁS seguro: un clic y fuera. Habilitar abre la
// puerta a que alguien mueva algo en planta, así que pide abrir el formulario,
// poner límites y confirmar. La asimetría es deliberada.
//
// LOS LÍMITES NO SON DECORACIÓN
// El tipo ya impide que un Int16 desborde, pero que un valor QUEPA en un Int16
// no significa que la máquina lo admita: 32000 cabe de sobra en una consigna
// de temperatura cuyo máximo real son 90 °C. Los límites son la segunda red.
// =========================================================================
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { AnimatePresence, motion } from 'framer-motion';
import {
  AlertTriangleIcon,
  CheckIcon,
  InfoIcon,
  Loader2Icon,
  PencilIcon,
  RefreshCwIcon,
  SearchIcon,
  ShieldCheckIcon,
  XIcon } from
'lucide-react';
import {
  candidatos as pedirCandidatos,
  habilitar as habilitarTag,
  deshabilitar as deshabilitarTag,
  habilitarLote,
  deshabilitarLote,
  releerVariables,
  fijarAutoNuevas,
  EVENTO_PERMITIDOS,
  type TagCandidato } from
'../../services/escrituraApi';

/** Lo que el panel le cuenta a la página para la insignia del menú. */
export interface EstadoEscritura {
  habilitados: number;
  candidatos: number;
}

interface Props {
  /** PLCs disponibles: `id` es el que va al endpoint. */
  plcs: { id: string; nombre: string; conectado: boolean }[];
  onEstado?: (e: EstadoEscritura) => void;
  /**
   * Tag con el que arrancar el buscador.
   *
   * Lo trae quien llega desde el Diseñador pulsando «Habilitar este tag»: con
   * 206 candidatos, dejarlo en la lista entera es obligarle a teclear otra vez
   * el nombre que acababa de tener delante.
   */
  buscaInicial?: string;
}

/**
 * Tipos que NO llevan límites: el servidor los ignora en booleanos y textos.
 * Enseñar dos campos que no hacen nada es peor que no enseñarlos.
 */
const esNumerico = (t: string): boolean =>
!/^(bool|boolean|string|char|wstring|byte|time|date)/i.test(t.trim());

/**
 * Tope de filas dibujadas.
 *
 * Un PLC de planta puede traer miles de tags escribibles. Dibujarlos todos
 * deja el buscador pegajoso justo cuando más se usa. Se corta y se dice — un
 * corte anunciado se entiende; una lista incompleta y muda, no.
 */
const TOPE_FILAS = 300;

// ── Piezas ───────────────────────────────────────────────────────

function Insignia({ texto, tono }: {texto: string;tono: 'tipo' | 'db';}) {
  return (
    <span
      className={`inline-block max-w-full truncate rounded px-1.5 py-0.5 font-mono text-[10.5px] ${
      tono === 'tipo' ?
      'bg-siemens/10 text-siemens dark:bg-siemens/15 dark:text-siemens-200' :
      'bg-slate-100 text-slate-500 dark:bg-navy dark:text-slate-400'}`
      }>
      {texto}
    </span>);

}

/** El interruptor. Mismo gesto en las dos direcciones, distinto peso detrás. */
function Interruptor({
  activo,
  onClick,
  titulo,
  ocupado
}: {activo: boolean;onClick: () => void;titulo: string;ocupado?: boolean;}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={activo}
      aria-label={titulo}
      title={titulo}
      disabled={ocupado}
      onClick={onClick}
      className={`relative h-5 w-9 shrink-0 rounded-full outline-none transition focus-visible:ring-2 focus-visible:ring-siemens/40 disabled:opacity-50 ${
      activo ? 'bg-siemens' : 'bg-slate-300 dark:bg-navy-slate'}`
      }>
      <span
        className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${
        activo ? 'left-[1.125rem]' : 'left-0.5'}`
        } />
    </button>);

}

/**
 * El formulario de alta, desplegado DENTRO de la fila.
 *
 * En un diálogo aparte se pierde de vista el tag que se está habilitando, que
 * es justo el dato que hay que tener delante para no equivocarse de fila.
 */
function FormularioAlta({
  cand,
  onGuardar,
  onCancelar,
  guardando,
  error
}: {
  cand: TagCandidato;
  onGuardar: (v: {minimo: number | null;maximo: number | null;descripcion: string;}) => void;
  onCancelar: () => void;
  guardando: boolean;
  error: string;
}) {
  const numerico = esNumerico(cand.data_type);
  const [min, setMin] = useState(cand.minimo == null ? '' : String(cand.minimo));
  const [max, setMax] = useState(cand.maximo == null ? '' : String(cand.maximo));
  const [desc, setDesc] = useState(cand.descripcion ?? '');
  const primero = useRef<HTMLInputElement>(null);

  // El foco entra solo en el primer campo útil: se abre con un clic en el
  // interruptor, y obligar a un segundo clic para empezar a escribir sobra.
  useEffect(() => {
    primero.current?.focus();
  }, []);

  const nMin = min.trim() === '' ? null : Number(min);
  const nMax = max.trim() === '' ? null : Number(max);
  const minMal = nMin !== null && !Number.isFinite(nMin);
  const maxMal = nMax !== null && !Number.isFinite(nMax);
  // El servidor también lo rechaza con un 400, pero decirlo aquí ahorra el
  // viaje y señala CUÁL de los dos campos está mal.
  const alReves = nMin !== null && nMax !== null && nMin > nMax;
  const puede = !guardando && !minMal && !maxMal && !alReves;

  const enviar = () => {
    if (!puede) return;
    onGuardar({
      minimo: numerico ? nMin : null,
      maximo: numerico ? nMax : null,
      descripcion: desc.trim()
    });
  };

  const alTeclear = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      enviar();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      onCancelar();
    }
  };

  const claseCampo =
  'w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-navy outline-none transition placeholder:text-slate-300 focus:border-siemens focus:ring-2 focus:ring-siemens/20 dark:border-navy-slate dark:bg-navy dark:text-slate-100';

  return (
    <div
      onKeyDown={alTeclear}
      className="border-l-2 border-siemens bg-siemens/[0.04] px-4 py-3 dark:bg-siemens/[0.07]">

      <div className="flex flex-wrap items-end gap-3">
        {numerico ?
        <>
            <label className="min-w-[7rem] flex-1">
              <span className="mb-1 block text-[10px] font-bold uppercase tracking-wider text-slate-400">
                Mínimo
              </span>
              <input
              ref={primero}
              value={min}
              onChange={(e) => setMin(e.target.value)}
              inputMode="decimal"
              placeholder="sin tope"
              className={`${claseCampo} ${minMal || alReves ? 'border-state-error' : ''}`} />

            </label>
            <label className="min-w-[7rem] flex-1">
              <span className="mb-1 block text-[10px] font-bold uppercase tracking-wider text-slate-400">
                Máximo
              </span>
              <input
              value={max}
              onChange={(e) => setMax(e.target.value)}
              inputMode="decimal"
              placeholder="sin tope"
              className={`${claseCampo} ${maxMal || alReves ? 'border-state-error' : ''}`} />

            </label>
          </> :

        <p className="flex-1 text-[11px] leading-relaxed text-slate-400">
            <InfoIcon className="mr-1 inline h-3 w-3" />
            Es de tipo <span className="font-mono">{cand.data_type}</span>: los
            límites no aplican y el servidor los ignora.
          </p>
        }

        <label className="min-w-[12rem] flex-[2]">
          <span className="mb-1 block text-[10px] font-bold uppercase tracking-wider text-slate-400">
            Descripción
          </span>
          <input
            ref={numerico ? undefined : primero}
            value={desc}
            onChange={(e) => setDesc(e.target.value)}
            placeholder="Consigna de temperatura · Cuba 1"
            className={claseCampo} />

        </label>

        <div className="flex shrink-0 items-center gap-1.5 pb-0.5">
          <button
            type="button"
            onClick={enviar}
            disabled={!puede}
            className="flex items-center gap-1.5 rounded-lg bg-siemens px-3 py-1.5 text-xs font-semibold text-white outline-none transition hover:bg-siemens-600 focus-visible:ring-2 focus-visible:ring-siemens/50 disabled:cursor-not-allowed disabled:opacity-40">
            {guardando ?
            <Loader2Icon className="h-3.5 w-3.5 animate-spin" /> :
            <CheckIcon className="h-3.5 w-3.5" />}
            Habilitar
          </button>
          <button
            type="button"
            onClick={onCancelar}
            className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs text-slate-500 transition hover:bg-slate-50 dark:border-navy-slate dark:text-slate-400 dark:hover:bg-navy-slate/40">
            Cancelar
          </button>
        </div>
      </div>

      {/* Un solo renglón de aviso, y el más urgente primero: el del servidor
          manda sobre el de validación local. */}
      {(error || alReves) &&
      <p className="mt-2 flex items-start gap-1.5 text-[11px] font-semibold text-state-error">
          <AlertTriangleIcon className="mt-px h-3 w-3 shrink-0" />
          {error || 'El mínimo no puede ser mayor que el máximo.'}
        </p>
      }

      {/* La descripción es para el operario, no para el que configura: sale en
          el Inspector del Diseñador y en el aviso del widget. */}
      {!error && !alReves &&
      <p className="mt-2 text-[11px] leading-relaxed text-slate-400">
          Deja los topes vacíos para no poner límite. La descripción se verá en
          el Diseñador al enlazar un widget con este tag.
        </p>
      }
    </div>);

}

// ── Panel ────────────────────────────────────────────────────────

export function PanelEscritura({ plcs, onEstado, buscaInicial = '' }: Props) {
  const [plcId, setPlcId] = useState('');
  const [lista, setLista] = useState<TagCandidato[]>([]);
  const [soporta, setSoporta] = useState(true);
  // ¿Las variables NUEVAS de este PLC se habilitan solas? Lo decide el
  // servidor (se activa con «Habilitar todas»); aquí solo se enseña y se
  // deja cambiar con su interruptor.
  const [autoNuevas, setAutoNuevas] = useState(false);
  const [cambiandoAuto, setCambiandoAuto] = useState(false);
  const [cargando, setCargando] = useState(false);
  const [error, setError] = useState('');
  const [sinPermiso, setSinPermiso] = useState(false);

  const [busca, setBusca] = useState(buscaInicial);
  const [soloActivos, setSoloActivos] = useState(false);

  /** Tag cuyo formulario está abierto. Solo uno a la vez, a propósito. */
  const [editando, setEditando] = useState<string | null>(null);
  const [guardando, setGuardando] = useState('');
  const [errorFila, setErrorFila] = useState('');

  // «Habilitar todas / Deshabilitar todas»: la confirmación abierta, si la
  // hay, y el resultado del último lote.
  const [confirmarLote, setConfirmarLote] = useState<null | 'habilitar' | 'deshabilitar'>(null);
  const [aplicandoLote, setAplicandoLote] = useState(false);
  const [resultadoLote, setResultadoLote] = useState('');
  // El aviso del resultado se va solo a los 3 s (sigue pudiendo cerrarse a mano).
  useEffect(() => {
    if (!resultadoLote) return;
    const reloj = window.setTimeout(() => setResultadoLote(''), 3000);
    return () => window.clearTimeout(reloj);
  }, [resultadoLote]);

  // El primer PLC en cuanto se sepa cuáles hay. Con uno solo —el caso normal—
  // la pantalla llega ya cargada y no hay que elegir nada.
  useEffect(() => {
    if (!plcId && plcs.length) setPlcId(plcs[0].id);
  }, [plcs, plcId]);

  /**
   * `silencioso`: la recarga la pide un aviso del servidor y no quien mira la
   * pantalla. Entonces no se enseña el indicador de carga ni se vacía la
   * tabla si la petición falla: lo que había sigue valiendo hasta la próxima.
   */
  const cargar = useCallback(async (id: string, silencioso = false) => {
    if (!id) return;
    if (silencioso) {
      try {
        const d = await pedirCandidatos(id);
        setLista(d.candidatos ?? []);
        setSoporta(d.soporta_escritura !== false);
        setAutoNuevas(d.auto_nuevas === true);
      } catch {
        /* se queda lo que había */
      }
      return;
    }
    setCargando(true);
    setError('');
    setSinPermiso(false);
    try {
      const d = await pedirCandidatos(id);
      setLista(d.candidatos ?? []);
      setSoporta(d.soporta_escritura !== false);
      setAutoNuevas(d.auto_nuevas === true);
    } catch (e: any) {
      // El 403 es el caso previsible, no una avería: el endpoint pide rol
      // `Administradores`. Merece su propio mensaje y no un error rojo.
      if (e?.status === 403) {
        setSinPermiso(true);
        setLista([]);
      } else {
        setError(e?.message ?? 'No se pudieron leer los tags de este PLC.');
        setLista([]);
      }
    } finally {
      setCargando(false);
    }
  }, []);

  useEffect(() => {
    void cargar(plcId);
  }, [plcId, cargar]);

  /**
   * LA TABLA SE PONE AL DÍA SOLA.
   *
   * Antes solo se leía al abrir la sección y al pulsar «Recargar». Si otra
   * persona habilitaba un tag desde su equipo, o el PLC traía variables
   * nuevas tras reconectar, esta pantalla seguía enseñando lo de antes sin
   * decir que era viejo. Ahora se recarga cuando:
   *   · cambia la lista blanca (`EVENTO_PERMITIDOS`: lo dispara el aviso del
   *     servidor, venga de quien venga);
   *   · llega un catálogo nuevo del PLC (`snapshot` por el WebSocket, que el
   *     servidor manda al terminar de descubrir las variables).
   *
   * Mientras ESTA pantalla está guardando algo no se recarga por aviso: ya lo
   * hace ella al terminar, y dos recargas cruzadas pintarían la intermedia.
   * Las ráfagas (varios avisos seguidos) se juntan en una sola petición.
   */
  const enAccion = useRef(false);
  useEffect(() => {
    if (!plcId) return;
    let reloj: number | null = null;
    const programar = () => {
      if (enAccion.current) return;
      if (reloj !== null) window.clearTimeout(reloj);
      reloj = window.setTimeout(() => {
        reloj = null;
        if (!enAccion.current) void cargar(plcId, true);
      }, 400);
    };
    const alLlegar = ((ev: CustomEvent) => {
      if (ev.detail?.type === 'snapshot') programar();
    }) as EventListener;
    window.addEventListener(EVENTO_PERMITIDOS, programar);
    window.addEventListener('hmi:ws', alLlegar);
    return () => {
      if (reloj !== null) window.clearTimeout(reloj);
      window.removeEventListener(EVENTO_PERMITIDOS, programar);
      window.removeEventListener('hmi:ws', alLlegar);
    };
  }, [plcId, cargar]);

  // «Buscar variables nuevas»: releer el catálogo del PLC.
  const [releyendo, setReleyendo] = useState(false);
  const buscarNuevas = async () => {
    if (!plcId || releyendo) return;
    // `confirm` y no un modal propio: mismo criterio que al escribir. Esto
    // deja sin valores a TODAS las pantallas de ese PLC durante un rato.
    if (
      !window.confirm(
        'Se va a reconectar con el PLC para leer de nuevo sus variables.\n\n' +
          'Mientras dura, los valores de este PLC se quedan en pausa en todas ' +
          'las pantallas (unos segundos; más con un programa grande).\n\n¿Continuar?'
      )
    )
      return;
    setReleyendo(true);
    setErrorFila('');
    try {
      const r = await releerVariables(plcId);
      if (r?.ok === false) setErrorFila(r?.mensaje ?? 'No se pudieron releer las variables.');
      else setResultadoLote(r?.mensaje ?? 'Releyendo las variables del PLC.');
    } catch (e: any) {
      setErrorFila(e?.message ?? 'No se pudieron releer las variables.');
    } finally {
      setReleyendo(false);
    }
  };

  const habilitados = useMemo(() => lista.filter((c) => c.habilitado).length, [lista]);

  useEffect(() => {
    onEstado?.({ habilitados, candidatos: lista.length });
  }, [habilitados, lista.length, onEstado]);

  const filtrados = useMemo(() => {
    const q = busca.trim().toLowerCase();
    return lista.filter((c) => {
      if (soloActivos && !c.habilitado) return false;
      if (!q) return true;
      return (
        c.tag.toLowerCase().includes(q) ||
        c.db_name?.toLowerCase().includes(q) ||
        c.descripcion?.toLowerCase().includes(q));

    });
  }, [lista, busca, soloActivos]);

  const visibles = filtrados.slice(0, TOPE_FILAS);

  // Lo que cambiaría cada botón: TODO lo que coincide con el filtro (PLC,
  // buscador, «Solo habilitados»), no solo las 300 filas que se dibujan.
  const porHabilitar = useMemo(() => filtrados.filter((c) => !c.habilitado), [filtrados]);
  const porQuitar = useMemo(() => filtrados.filter((c) => c.habilitado), [filtrados]);
  const plcNombre = plcs.find((p) => p.id === plcId)?.nombre ?? plcId;

  const aplicarLote = async (modo: 'habilitar' | 'deshabilitar') => {
    enAccion.current = true;
    setAplicandoLote(true);
    setErrorFila('');
    setResultadoLote('');
    try {
      if (modo === 'habilitar') {
        const r = await habilitarLote(plcId, porHabilitar.map((c) => c.tag));
        setResultadoLote(
          `${r.habilitados} habilitada${r.habilitados === 1 ? '' : 's'}` +
            (r.omitidos.length
              ? ` · ${r.omitidos.length} saltada${r.omitidos.length === 1 ? '' : 's'} ` +
                `(${r.omitidos.slice(0, 3).map((o) => `${o.tag}: ${o.motivo}`).join('; ')}` +
                `${r.omitidos.length > 3 ? '…' : ''})`
              : '') +
            (r.auto_nuevas ? ' · las variables nuevas también quedarán habilitadas' : '')
        );
      } else {
        const r = await deshabilitarLote(plcId, porQuitar.map((c) => c.tag));
        setResultadoLote(`${r.quitados} deshabilitada${r.quitados === 1 ? '' : 's'}`);
      }
      setEditando(null);
      setConfirmarLote(null);
      await cargar(plcId);
    } catch (e: any) {
      setErrorFila(e?.message ?? 'El servidor rechazó el cambio.');
      setConfirmarLote(null);
    } finally {
      enAccion.current = false;
      setAplicandoLote(false);
    }
  };

  /** El interruptor «Habilitar también las variables nuevas». */
  const cambiarAuto = async () => {
    if (!plcId || cambiandoAuto) return;
    const quiere = !autoNuevas;
    enAccion.current = true;
    setCambiandoAuto(true);
    setErrorFila('');
    try {
      setAutoNuevas(await fijarAutoNuevas(plcId, quiere));
    } catch (e: any) {
      setErrorFila(e?.message ?? 'El servidor rechazó el cambio.');
    } finally {
      enAccion.current = false;
      setCambiandoAuto(false);
    }
  };

  /**
   * Alta o cambio de límites.
   *
   * Se recarga la lista entera en vez de parchear la fila en memoria: el
   * servidor normaliza lo que se le manda (recorta la descripción, ajusta
   * tipos) y quedarse con lo que YO creía haber guardado es cómo se acaba
   * enseñando una cosa distinta de la que hay.
   */
  const guardar = async (
  cand: TagCandidato,
  v: {minimo: number | null;maximo: number | null;descripcion: string;}) =>
  {
    enAccion.current = true;
    setGuardando(cand.tag);
    setErrorFila('');
    try {
      await habilitarTag({ plc_id: plcId, tag: cand.tag, ...v });
      setEditando(null);
      await cargar(plcId);
    } catch (e: any) {
      setErrorFila(e?.message ?? 'El servidor rechazó el alta.');
    } finally {
      enAccion.current = false;
      setGuardando('');
    }
  };

  /** Baja. Un clic y fuera: quitar permisos nunca necesita confirmación. */
  const quitar = async (cand: TagCandidato) => {
    enAccion.current = true;
    setGuardando(cand.tag);
    setErrorFila('');
    try {
      await deshabilitarTag(plcId, cand.tag);
      if (editando === cand.tag) setEditando(null);
      await cargar(plcId);
    } catch (e: any) {
      setErrorFila(e?.message ?? 'No se pudo quitar de la lista.');
    } finally {
      enAccion.current = false;
      setGuardando('');
    }
  };

  // ── Estados que no son «hay tabla que dibujar» ─────────────────

  if (!plcs.length) {
    return (
      <div className="rounded-xl border border-dashed border-slate-300 py-12 text-center dark:border-navy-slate">
        <p className="text-sm font-semibold text-slate-500">
          No hay ningún controlador configurado.
        </p>
        <p className="mt-1 text-xs text-slate-400">
          Agrega un PLC en «Conexión PLC» y vuelve aquí.
        </p>
      </div>);

  }

  return (
    <div className="space-y-4">
      {/* ── EL AVISO QUE MÁS VALE ─────────────────────────────────
          Va arriba y siempre, no detrás de un icono de ayuda: es la decisión
          que se toma en esta pantalla, y el error caro se comete antes de
          leer nada. */}
      <div className="flex items-start gap-3 rounded-xl border border-state-warn/30 bg-state-warn/[0.07] px-4 py-3">
        <ShieldCheckIcon className="mt-0.5 h-4 w-4 shrink-0 text-state-warn" />
        <div className="min-w-0 text-[12px] leading-relaxed text-slate-600 dark:text-slate-300">
          <p className="font-semibold text-state-warn">
            Habilita solo lo que el programa del PLC NO escriba.
          </p>
          <p className="mt-0.5">
            Consignas, comandos y modos son del HMI. Medidas, estados y valores
            calculados los gobierna el autómata: si el programa les asigna algo
            en cada ciclo, tu valor dura milisegundos y en ese ciclo otra parte
            del programa puede leerlo.
          </p>
        </div>
      </div>

      {/* ── Barra: PLC, buscador, filtro, recargar ─────────────── */}
      <div className="flex flex-wrap items-center gap-2">
        {/* Con un solo PLC no hay nada que elegir: se enseña cuál es y ya. */}
        {plcs.length > 1 ?
        <select
          value={plcId}
          onChange={(e) => {
            setPlcId(e.target.value);
            setEditando(null);
          }}
          className="rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs font-semibold text-navy outline-none transition focus:border-siemens focus:ring-2 focus:ring-siemens/20 dark:border-navy-slate dark:bg-navy-soft dark:text-slate-100">
            {plcs.map((p) =>
          <option key={p.id} value={p.id}>
                {p.nombre} {p.conectado ? '' : '· sin conexión'}
              </option>
          )}
          </select> :

        <span className="rounded-lg bg-slate-100 px-2.5 py-2 text-xs font-semibold text-slate-500 dark:bg-navy dark:text-slate-400">
            {plcs[0].nombre}
          </span>
        }

        <div className="relative min-w-[12rem] flex-1">
          <SearchIcon className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
          <input
            value={busca}
            onChange={(e) => setBusca(e.target.value)}
            placeholder="Buscar por tag, bloque o descripción…"
            className="w-full rounded-lg border border-slate-200 bg-white py-2 pl-8 pr-2.5 text-xs text-navy outline-none transition placeholder:text-slate-300 focus:border-siemens focus:ring-2 focus:ring-siemens/20 dark:border-navy-slate dark:bg-navy-soft dark:text-slate-100" />

        </div>

        {/* Con cientos de candidatos, «enséñame solo lo que ya di de alta» es
            la pregunta que más se repite: revisar qué está abierto. */}
        <button
          type="button"
          onClick={() => setSoloActivos((v) => !v)}
          className={`flex items-center gap-1.5 rounded-lg px-2.5 py-2 text-xs font-semibold transition ${
          soloActivos ?
          'bg-siemens/10 text-siemens ring-1 ring-siemens/25' :
          'text-slate-500 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-navy-slate/40'}`
          }>
          <CheckIcon className="h-3.5 w-3.5" />
          Solo habilitados
        </button>

        <button
          type="button"
          onClick={() => void cargar(plcId)}
          disabled={cargando}
          title="Volver a leer los tags de este PLC"
          aria-label="Recargar"
          className="flex h-8 w-8 items-center justify-center rounded-lg text-slate-400 transition hover:bg-slate-100 hover:text-siemens disabled:opacity-40 dark:hover:bg-navy-slate/40">
          <RefreshCwIcon className={`h-4 w-4 ${cargando ? 'animate-spin' : ''}`} />
        </button>

        {/* «Recargar» vuelve a leer lo que el servidor YA conoce. Esto otro
            le pide que vuelva a mirar el PLC: es lo que hace falta cuando se
            cargó un programa con variables nuevas y no salen en la lista. Va
            con texto, y pregunta antes, porque pausa los valores de ese PLC
            en todas las pantallas mientras dura. */}
        <button
          type="button"
          onClick={() => void buscarNuevas()}
          disabled={releyendo || cargando}
          title="Reconecta con el PLC para leer de nuevo sus variables (por si se cargó un programa con variables nuevas)"
          className="flex items-center gap-1.5 rounded-lg px-2.5 py-2 text-xs font-semibold text-slate-500 transition hover:bg-slate-100 hover:text-siemens disabled:opacity-40 dark:text-slate-400 dark:hover:bg-navy-slate/40">
          <SearchIcon className="h-3.5 w-3.5" />
          Buscar variables nuevas
        </button>
      </div>

      {/* El driver no sabe escribir: nada de lo de abajo va a funcionar, y hay
          que decirlo antes de que alguien dé de alta veinte tags. */}
      {!soporta && !sinPermiso &&
      <p className="flex items-start gap-2 rounded-lg bg-state-error/10 px-3 py-2 text-xs font-semibold text-state-error">
          <AlertTriangleIcon className="mt-px h-3.5 w-3.5 shrink-0" />
          El driver de este controlador no sabe escribir. Puedes dar de alta
          tags, pero toda escritura se rechazará.
        </p>
      }

      {errorFila &&
      <p className="flex items-start gap-2 rounded-lg bg-state-error/10 px-3 py-2 text-xs font-semibold text-state-error">
          <AlertTriangleIcon className="mt-px h-3.5 w-3.5 shrink-0" />
          {errorFila}
        </p>
      }

      {/* Aviso FLOTANTE abajo al centro (no ocupa sitio en la página):
          entra subiendo, se va solo a los 3 s y se puede cerrar con la X. */}
      {createPortal(
      <AnimatePresence>
          {resultadoLote &&
        <motion.div
          key="aviso-lote"
          role="status"
          initial={{ opacity: 0, y: 16, x: '-50%' }}
          animate={{ opacity: 1, y: 0, x: '-50%' }}
          exit={{ opacity: 0, y: 16, x: '-50%' }}
          transition={{ duration: 0.18 }}
          className="fixed bottom-6 left-1/2 z-[9999] flex max-w-[min(92vw,560px)] items-start gap-2 rounded-xl border border-siemens/30 bg-white px-4 py-2.5 text-xs font-semibold text-siemens shadow-2xl dark:bg-navy-soft">
              <CheckIcon className="mt-px h-4 w-4 shrink-0" />
              <span className="min-w-0 text-navy dark:text-slate-100">{resultadoLote}</span>
              <button type="button" onClick={() => setResultadoLote('')} aria-label="Cerrar" className="ml-1 shrink-0 text-slate-400 hover:text-slate-600 dark:hover:text-slate-200">
                <XIcon className="h-3.5 w-3.5" />
              </button>
            </motion.div>
        }
        </AnimatePresence>,
      document.body
    )}

      {/* ── Resumen + «Habilitar / Deshabilitar todas» ─────────── */}
      {!sinPermiso && !error &&
      <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="text-[11.5px] text-slate-400">
          <span className="font-bold text-siemens tabular-nums">{habilitados}</span>
          {' '}habilitado{habilitados === 1 ? '' : 's'} de{' '}
          <span className="tabular-nums">{lista.length}</span> tag
          {lista.length === 1 ? '' : 's'} escribible
          {lista.length === 1 ? '' : 's'}
          {busca || soloActivos ?
        <> · <span className="tabular-nums">{filtrados.length}</span> en el filtro</> :
        null}
        </p>
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={cargando || aplicandoLote || porHabilitar.length === 0}
            onClick={() => setConfirmarLote('habilitar')}
            title={busca || soloActivos ? 'Habilitar todas las del filtro' : 'Habilitar todas las de este PLC'}
            className="rounded-lg border border-siemens/40 bg-siemens/10 px-2.5 py-1.5 text-[11.5px] font-semibold text-siemens transition hover:bg-siemens/20 disabled:cursor-not-allowed disabled:opacity-40">
            Habilitar todas ({porHabilitar.length})
          </button>
          <button
            type="button"
            disabled={cargando || aplicandoLote || porQuitar.length === 0}
            onClick={() => setConfirmarLote('deshabilitar')}
            title={busca || soloActivos ? 'Deshabilitar todas las del filtro' : 'Deshabilitar todas las de este PLC'}
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-[11.5px] font-semibold text-slate-600 transition hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-40 dark:border-navy-slate dark:text-slate-300 dark:hover:bg-navy-slate/40">
            Deshabilitar todas ({porQuitar.length})
          </button>
        </div>
      </div>
      }

      {/* ── Variables nuevas ── lo que pasa con lo que traiga un programa
          cargado DESPUÉS. Sin esto, «Habilitar todas» valía solo para las
          variables del día en que se pulsó, y las nuevas se leían pero no
          dejaban escribir hasta habilitarlas a mano. */}
      {!sinPermiso && !error && soporta &&
      <div className="flex items-start justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 dark:border-navy-slate">
          <div className="min-w-0">
            <p className="text-[12.5px] font-semibold text-navy dark:text-slate-100">
              Habilitar también las variables nuevas
            </p>
            <p className="mt-0.5 text-[11.5px] leading-relaxed text-slate-500 dark:text-slate-400">
              {autoNuevas ?
            'Si se carga en el PLC un programa con variables nuevas, quedan habilitadas para escritura en cuanto se reconocen, sin límites.' :
            'Las variables que traiga un programa nuevo se podrán leer, pero no escribir hasta habilitarlas aquí. Se activa solo al usar «Habilitar todas».'}
            </p>
          </div>
          <button
          type="button"
          role="switch"
          aria-checked={autoNuevas}
          aria-label="Habilitar también las variables nuevas"
          disabled={cargando || cambiandoAuto || aplicandoLote}
          onClick={() => void cambiarAuto()}
          className={`relative mt-0.5 h-5 w-9 shrink-0 rounded-full transition disabled:cursor-not-allowed disabled:opacity-50 ${
          autoNuevas ? 'bg-siemens' : 'bg-slate-300 dark:bg-navy-slate'}`
          }>
            <span
            className={`absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all ${
            autoNuevas ? 'left-[18px]' : 'left-0.5'}`
            } />
          </button>
        </div>
      }

      {/* ── Confirmación del lote ── siempre: habilitar miles de tags de
          golpe es justo lo que el aviso de arriba pide pensar dos veces. */}
      {confirmarLote &&
      <div
        className="fixed inset-0 z-[9999] flex items-center justify-center bg-black/50 p-4"
        onMouseDown={(e) => {
          if (e.target === e.currentTarget && !aplicandoLote) setConfirmarLote(null);
        }}>
          <div
          role="dialog"
          aria-label={confirmarLote === 'habilitar' ? 'Habilitar todas' : 'Deshabilitar todas'}
          className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-5 shadow-2xl dark:border-navy-slate dark:bg-navy-soft">
            <h3 className="text-base font-bold text-navy dark:text-slate-100">
              {confirmarLote === 'habilitar' ? 'Habilitar para escritura' : 'Deshabilitar escritura'}
            </h3>
            <p className="mt-2 text-[13px] leading-relaxed text-slate-600 dark:text-slate-300">
              {confirmarLote === 'habilitar' ?
            <>Se habilitarán <b>{porHabilitar.length}</b> tag{porHabilitar.length === 1 ? '' : 's'}</> :
            <>Se deshabilitarán <b>{porQuitar.length}</b> tag{porQuitar.length === 1 ? '' : 's'}</>}{' '}
              de <b>{plcNombre}</b>
              {busca || soloActivos ? ' (los que coinciden con el filtro)' : ''}.
            </p>
            {confirmarLote === 'habilitar' ?
          <p className="mt-2 rounded-lg border border-state-warn/30 bg-state-warn/[0.07] px-3 py-2 text-[12px] leading-relaxed text-slate-600 dark:text-slate-300">
                <b className="text-state-warn">Habilita solo lo que el programa del PLC NO escriba.</b>{' '}
                Las nuevas entran sin límites; las que ya estaban conservan los suyos.
                {!busca && !soloActivos ?
            ' Las variables que traiga después un programa nuevo también quedarán habilitadas; se puede apagar con el interruptor de esta pantalla.' :
            ''}
              </p> :
          <p className="mt-2 text-[12px] leading-relaxed text-slate-500 dark:text-slate-400">
                Desde ese momento el HMI no podrá escribir en ellos. No cambia nada en el PLC.
              </p>
          }
            <div className="mt-4 flex justify-end gap-2">
              <button
              type="button"
              disabled={aplicandoLote}
              onClick={() => setConfirmarLote(null)}
              className="rounded-lg border border-slate-300 px-3.5 py-1.5 text-sm font-semibold text-navy transition hover:bg-slate-100 disabled:opacity-50 dark:border-navy-slate dark:text-slate-100 dark:hover:bg-navy-slate/40">
                Cancelar
              </button>
              <button
              type="button"
              disabled={aplicandoLote}
              onClick={() => void aplicarLote(confirmarLote)}
              className={`flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-sm font-semibold text-white transition disabled:opacity-60 ${
              confirmarLote === 'habilitar' ? 'bg-siemens hover:brightness-110' : 'bg-state-error hover:brightness-110'}`
              }>
                {aplicandoLote && <Loader2Icon className="h-3.5 w-3.5 animate-spin" />}
                {confirmarLote === 'habilitar' ? 'Habilitar' : 'Deshabilitar'}
              </button>
            </div>
          </div>
        </div>
      }

      {/* ── Contenido ──────────────────────────────────────────── */}
      {sinPermiso ?
      <div className="rounded-xl border border-dashed border-slate-300 py-12 text-center dark:border-navy-slate">
          <ShieldCheckIcon className="mx-auto mb-3 h-8 w-8 text-slate-300" />
          <p className="text-sm font-semibold text-slate-500">
            Necesitas rol «Administradores»
          </p>
          <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-slate-400">
            Decidir en qué se puede escribir mueve cosas en la planta, así que
            el servidor lo reserva a ese rol. Puedes seguir viendo el resto de
            la configuración.
          </p>
        </div> :
      error ?
      <div className="rounded-xl border border-dashed border-state-error/40 py-12 text-center">
          <AlertTriangleIcon className="mx-auto mb-3 h-8 w-8 text-state-error/60" />
          <p className="text-sm font-semibold text-state-error">{error}</p>
          <button
          type="button"
          onClick={() => void cargar(plcId)}
          className="mt-3 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-500 transition hover:bg-slate-50 dark:border-navy-slate dark:hover:bg-navy-slate/40">
            Reintentar
          </button>
        </div> :
      cargando && !lista.length ?
      <div className="py-16 text-center">
          <Loader2Icon className="mx-auto h-6 w-6 animate-spin text-siemens" />
          <p className="mt-3 text-xs text-slate-400">Leyendo los tags del PLC…</p>
        </div> :
      !lista.length ?
      <div className="rounded-xl border border-dashed border-slate-300 py-12 text-center dark:border-navy-slate">
          <p className="text-sm font-semibold text-slate-500">
            Este controlador no tiene tags escribibles.
          </p>
          <p className="mx-auto mt-1 max-w-md text-xs leading-relaxed text-slate-400">
            Estructuras, arrays y binarios quedan fuera a propósito. Si esperabas
            ver alguno, comprueba que el PLC esté conectado y que sus tags estén
            cargados.
          </p>
        </div> :
      !filtrados.length ?
      // Sin resultados NO es lo mismo que sin tags, y la salida es distinta:
      // aquí lo que hay que hacer es limpiar el filtro.
      <div className="rounded-xl border border-dashed border-slate-300 py-12 text-center dark:border-navy-slate">
          <p className="text-sm font-semibold text-slate-500">
            Ningún tag coincide con el filtro.
          </p>
          <button
          type="button"
          onClick={() => {
            setBusca('');
            setSoloActivos(false);
          }}
          className="mt-3 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-500 transition hover:bg-slate-50 dark:border-navy-slate dark:hover:bg-navy-slate/40">
            Limpiar filtro
          </button>
        </div> :

      <div className="overflow-hidden rounded-xl border border-slate-200 dark:border-navy-slate">
          <div className="mp-scroll mp-scroll-dark max-h-[52vh] overflow-y-auto">
            <table className="w-full border-collapse text-xs">
              <thead className="sticky top-0 z-10">
                <tr>
                  <th
                  scope="col"
                  className="whitespace-nowrap border-b border-slate-200 bg-slate-50 px-4 py-2.5 text-left text-[10px] font-bold uppercase tracking-wider text-slate-400 dark:border-navy-slate dark:bg-navy">
                    Tag
                  </th>
                  <th
                  scope="col"
                  className="hidden whitespace-nowrap border-b border-slate-200 bg-slate-50 px-4 py-2.5 text-left text-[10px] font-bold uppercase tracking-wider text-slate-400 sm:table-cell dark:border-navy-slate dark:bg-navy">
                    Tipo
                  </th>
                  <th
                  scope="col"
                  className="hidden whitespace-nowrap border-b border-slate-200 bg-slate-50 px-4 py-2.5 text-left text-[10px] font-bold uppercase tracking-wider text-slate-400 lg:table-cell dark:border-navy-slate dark:bg-navy">
                    Bloque
                  </th>
                  <th
                  scope="col"
                  className="whitespace-nowrap border-b border-slate-200 bg-slate-50 px-4 py-2.5 text-left text-[10px] font-bold uppercase tracking-wider text-slate-400 dark:border-navy-slate dark:bg-navy">
                    Límites
                  </th>
                  <th
                  scope="col"
                  className="w-24 whitespace-nowrap border-b border-slate-200 bg-slate-50 px-4 py-2.5 text-right text-[10px] font-bold uppercase tracking-wider text-slate-400 dark:border-navy-slate dark:bg-navy">
                    Escritura
                  </th>
                </tr>
              </thead>
              <tbody>
                {visibles.map((c) => {
                const abierto = editando === c.tag;
                const ocupado = guardando === c.tag;
                return (
                  <React.Fragment key={c.tag}>
                      <tr
                      className={`border-b border-slate-100 transition last:border-0 dark:border-navy-slate/60 ${
                      c.habilitado ?
                      'bg-siemens/[0.035]' :
                      'hover:bg-slate-50 dark:hover:bg-navy-slate/25'}`
                      }>
                        <td className="max-w-0 px-4 py-2.5">
                          <p
                          className={`truncate font-mono text-[12px] ${
                          c.habilitado ?
                          'font-semibold text-navy dark:text-slate-100' :
                          'text-slate-500 dark:text-slate-400'}`
                          }
                          title={c.tag}>
                            {c.tag}
                          </p>
                          {c.descripcion &&
                        <p
                          className="truncate text-[11px] text-slate-400"
                          title={c.descripcion}>
                              {c.descripcion}
                            </p>
                        }
                        </td>
                        <td className="hidden px-4 py-2.5 sm:table-cell">
                          <Insignia texto={c.data_type} tono="tipo" />
                        </td>
                        <td className="hidden max-w-[10rem] px-4 py-2.5 lg:table-cell">
                          {c.db_name ? <Insignia texto={c.db_name} tono="db" /> : null}
                        </td>
                        <td className="whitespace-nowrap px-4 py-2.5 text-slate-500 dark:text-slate-400">
                          {!c.habilitado ?
                        <span className="text-slate-300 dark:text-slate-600">—</span> :
                        !esNumerico(c.data_type) ?
                        <span className="text-[11px] text-slate-400">no aplica</span> :
                        c.minimo == null && c.maximo == null ?
                        <span className="text-[11px] text-slate-400">sin tope</span> :

                        <span className="font-mono text-[11.5px] tabular-nums">
                                {c.minimo ?? '−∞'} … {c.maximo ?? '+∞'}
                              </span>
                        }
                        </td>
                        <td className="px-4 py-2.5">
                          <div className="flex items-center justify-end gap-1.5">
                            {/* El lápiz solo aparece en lo ya habilitado: en lo
                                demás no hay límites que cambiar todavía. */}
                            {c.habilitado &&
                          <button
                            type="button"
                            onClick={() => setEditando(abierto ? null : c.tag)}
                            title="Cambiar límites o descripción"
                            aria-label="Editar límites"
                            className="rounded p-1 text-slate-400 transition hover:bg-slate-100 hover:text-siemens dark:hover:bg-navy-slate/40">
                                {abierto ?
                            <XIcon className="h-3.5 w-3.5" /> :
                            <PencilIcon className="h-3.5 w-3.5" />}
                              </button>
                          }
                            {ocupado ?
                          <Loader2Icon className="h-4 w-4 animate-spin text-siemens" /> :

                          <Interruptor
                            activo={c.habilitado}
                            ocupado={!!guardando}
                            titulo={
                            c.habilitado ?
                            `Quitar «${c.tag}» de la lista blanca` :
                            `Habilitar «${c.tag}» para escritura`
                            }
                            onClick={() => {
                              if (c.habilitado) void quitar(c);else
                              {
                                setErrorFila('');
                                setEditando(abierto ? null : c.tag);
                              }
                            }} />

                          }
                          </div>
                        </td>
                      </tr>

                      {abierto &&
                    <tr>
                          <td colSpan={5} className="p-0">
                            <FormularioAlta
                          cand={c}
                          guardando={ocupado}
                          error={errorFila}
                          onCancelar={() => {
                            setEditando(null);
                            setErrorFila('');
                          }}
                          onGuardar={(v) => void guardar(c, v)} />

                          </td>
                        </tr>
                    }
                    </React.Fragment>);

              })}
              </tbody>
            </table>
          </div>

          {filtrados.length > TOPE_FILAS &&
        <p className="border-t border-slate-200 bg-slate-50 px-4 py-2 text-[11px] text-slate-400 dark:border-navy-slate dark:bg-navy">
              Se enseñan {TOPE_FILAS} de {filtrados.length}. Afina la búsqueda
              para ver el resto.
            </p>
        }
        </div>
      }
    </div>);

}
