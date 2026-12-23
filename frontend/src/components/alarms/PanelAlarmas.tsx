// =========================================================================
// PanelAlarmas.tsx
// Lo que está pasando en la planta, no lo que está configurado.
//
//   PENDIENTES  lo que hay que atender. Es la pestaña de trabajo.
//   HISTÓRICO   qué pasó, con filtros. Para revisar un turno o investigar.
//
// SE DIBUJA EN DOS SITIOS, Y ES EL MISMO
//
//   · En el runtime, dentro de una VENTANA encima del proceso
//     (`VentanaAlarmas.tsx`): es lo que abre «Ver todas» del widget de
//     alarmas. Así se pidió en planta, y así era en el SCADA anterior: la
//     lista sale sobre el sinóptico y al cerrarla se sigue donde se estaba.
//   · Como página (`/alarmas`), a la que se llega desde el menú.
//
//   Lo único que cambia entre los dos es la CABECERA: la ventana lleva su
//   barra de título —por la que se arrastra— con la X; la página, la flecha
//   de volver. La lista, las pestañas y los botones son esta misma pieza.
//
// PENDIENTE NO ES "SIGUE ACTIVA"
//
//   Es SIN RECONOCER. Una alarma que saltó de madrugada y se normalizó sola
//   sigue aquí por la mañana, marcada como «Normalizada». Si desapareciera al
//   normalizarse, quien entra al turno no sabría que hubo un problema — y esa
//   es exactamente la información que se necesita.
//
//   Por eso la columna de situación tiene TRES valores y no dos, y el de en
//   medio es el que suele faltar en estas pantallas.
//
// POR QUÉ NO HAY POLLING
//
//   Los eventos llegan por el WebSocket que ya tiene abierto el
//   RealPLCService. Con cinco PCs abiertos, preguntar cada dos segundos
//   serían 150 consultas por minuto contra la base para recibir lo mismo casi
//   siempre. El botón de refrescar queda para cuando alguien quiere estar
//   seguro.
//
// LAS COLUMNAS, IGUALES EN LAS DOS PESTAÑAS
//
//   Clase · ID · Fecha y hora · Mensaje · Tag y valor · Situación · Usuario
//   y la última, que es lo único que cambia: «Acción» (reconocer) en
//   Pendientes, «Reconocida» (cuándo) en el Histórico.
//
//   ID es el NÚMERO DE LA ALARMA —el de Configuración → Alarmas—, no el del
//   evento: es por el que la gente se refiere a ella. USUARIO es quién la
//   reconoció; en Pendientes va vacío por definición, porque pendiente es
//   justamente que nadie la ha reconocido todavía.
// =========================================================================
import { useCallback, useEffect, useMemo, useState } from 'react';
import type { HTMLAttributes } from 'react';
import { motion } from 'framer-motion';
import {
  ArrowLeftIcon,
  RefreshCwIcon,
  BellIcon,
  BellRingIcon,
  BellOffIcon,
  CheckIcon,
  CheckCheckIcon,
  HistoryIcon,
  AlertCircleIcon,
  ActivityIcon,
  Loader2Icon,
  TagIcon,
  InfoIcon,
  UserIcon,
} from 'lucide-react';
import {
  CLASE_DE_SEVERIDAD,
  alRecibirAlarma,
  fechaHora,
  fetchEstadoMotor,
  fetchHistorico,
  fetchPendientes,
  haceCuanto,
  motivoDeRechazo,
  nombreUsuario,
  partesTag,
  reconocer,
  reconocerTodas,
  situacion,
  tonoSeveridad,
  unaCadaVez,
  type EstadoMotor,
  type EventoAlarma,
} from '../../services/alarmasRuntimeApi';
import { BotonCerrarVentana } from '../ui/Ventana';

type Pestana = 'pendientes' | 'historico';

/**
 * Cuántas filas de pendientes se DIBUJAN de entrada, y cuántas más con cada
 * «Mostrar más». La lista llega entera (todas las que están sin reconocer),
 * pero pintar miles de filas de golpe —y repintarlas con cada alarma que
 * salta— deja la ventana a tirones. Con menos de estas, no se nota nada: se
 * ven todas y no hay botón.
 */
const TRAMO_PENDIENTES = 500;

/** Alto de la barra de título cuando va dentro de la ventana, en px. */
export const BARRA_VENTANA_ALARMAS = 52;

export interface PropsPanelAlarmas {
  /**
   * Dentro de la ventana del runtime. Trae lo que la barra de título
   * necesita: cómo se cierra y los manejadores del arrastre.
   * Sin esto se dibuja como página, con la flecha de `alVolver`.
   */
  ventana?: {
    alCerrar: () => void;
    asa: HTMLAttributes<HTMLElement>;
    arrastrando: boolean;
  };
  /** Solo como página: la flecha de arriba a la izquierda. */
  alVolver?: () => void;
}

// ===================================================================== //
// Piezas
// ===================================================================== //
function Severidad({ n }: { n: number }) {
  const t = tonoSeveridad(n);
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[11px] font-semibold ${t.fondo} ${t.borde} ${n <= 1 ? t.texto : t.texto}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${t.punto}`} />
      {CLASE_DE_SEVERIDAD[n] ?? `Sev. ${n}`}
    </span>
  );
}

function Situacion({ a }: { a: EventoAlarma }) {
  const s = situacion(a);
  const clase =
    s.clave === 'activa'
      ? 'bg-state-error/10 text-state-error ring-state-error/25'
      : s.clave === 'sin_ver'
        ? 'bg-state-warn/10 text-state-warn ring-state-warn/25'
        : 'bg-slate-100 text-slate-400 ring-slate-200 dark:bg-navy-slate/40 dark:ring-navy-slate';
  return (
    <span
      title={s.ayuda}
      className={`inline-flex cursor-help items-center rounded-md px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset ${clase}`}
    >
      {s.etiqueta}
    </span>
  );
}

function Tag({ tag }: { tag: string | null }) {
  const { plc, tag: t } = partesTag(tag);
  if (!t) {
    return (
      <span
        className="text-[11px] italic text-slate-400"
        title="Este evento no vino de una regla con tag: lo generó el sistema."
      >
        sin tag
      </span>
    );
  }
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <TagIcon className="h-3 w-3 shrink-0 text-slate-400" />
      <span className="min-w-0">
        <span className="block truncate font-mono text-[11px] text-navy dark:text-slate-200">
          {t}
        </span>
        {plc && (
          <span className="block truncate text-[10px] text-slate-400">{plc}</span>
        )}
      </span>
    </span>
  );
}

/** Columnas de la tabla. Lo usan las filas que ocupan el ancho entero. */
const COLUMNAS = 8;

/**
 * El número de la alarma: el ID con el que se configuró.
 *
 * NO es el id del evento. «Ha saltado la 12» se refiere a la alarma 12 de
 * Configuración → Alarmas, y esa es la que se enseña: la misma alarma lleva
 * el mismo número cada vez que salta.
 */
function IdAlarma({ a }: { a: EventoAlarma }) {
  if (a.alarma_def_id === null || a.alarma_def_id === undefined) {
    return (
      <span
        className="cursor-help text-slate-400"
        title="Este evento no está ligado a ninguna alarma configurada: lo generó el sistema, o su alarma se borró para siempre."
      >
        —
      </span>
    );
  }
  return (
    <span className="font-mono text-[12px] font-semibold tabular-nums text-navy dark:text-slate-100">
      {a.alarma_def_id}
    </span>
  );
}

/** Quién reconoció la alarma. Vacío mientras nadie lo haya hecho. */
function Usuario({ a }: { a: EventoAlarma }) {
  const nombre = nombreUsuario(a);
  if (!nombre) {
    return (
      <span
        className="cursor-help text-slate-400"
        title={
          a.ts_reconocimiento
            ? 'Se reconoció sin una sesión iniciada: no quedó apuntado quién.'
            : 'Todavía no la ha reconocido nadie.'
        }
      >
        —
      </span>
    );
  }
  return (
    <span
      className="flex min-w-0 items-center gap-1.5 text-slate-600 dark:text-slate-300"
      title={
        a.ts_reconocimiento
          ? `${nombre} la reconoció el ${fechaHora(a.ts_reconocimiento)}`
          : nombre
      }
    >
      <UserIcon className="h-3 w-3 shrink-0 text-slate-400" />
      <span className="truncate">{nombre}</span>
    </span>
  );
}

/** Un dato del panel de diagnóstico. */
function Dato({
  etiqueta, valor, ayuda, alerta = false,
}: {
  etiqueta: string;
  valor: string | number;
  ayuda?: string;
  alerta?: boolean;
}) {
  return (
    <div title={ayuda} className={ayuda ? 'cursor-help' : ''}>
      <p className="text-[10.5px] uppercase tracking-wide text-slate-400">
        {etiqueta}
      </p>
      <p
        className={`font-mono text-sm font-semibold tabular-nums ${
          alerta ? 'text-state-warn' : 'text-navy dark:text-slate-100'
        }`}
      >
        {valor}
      </p>
    </div>
  );
}

// ===================================================================== //
// El panel
// ===================================================================== //
export function PanelAlarmas({ ventana, alVolver }: PropsPanelAlarmas) {
  const [pestana, setPestana] = useState<Pestana>('pendientes');

  const [pendientes, setPendientes] = useState<EventoAlarma[]>([]);
  // Lo que dice el servidor de TODAS las pendientes: cuántas son (puede
  // haber más de las que vienen en la lista), cuántas de cada gravedad y si
  // la lista viene recortada. Los contadores salen de aquí, no de contar
  // filas.
  const [totalPend, setTotalPend] = useState(0);
  const [porSeveridad, setPorSeveridad] = useState<Record<string, number>>({});
  const [truncado, setTruncado] = useState(false);
  const [aLaVista, setALaVista] = useState(TRAMO_PENDIENTES);
  const [historico, setHistorico] = useState<EventoAlarma[]>([]);
  const [totalHist, setTotalHist] = useState(0);
  const [motor, setMotor] = useState<EstadoMotor | null>(null);

  const [cargando, setCargando] = useState(true);
  const [ocupado, setOcupado] = useState<number | 'todas' | null>(null);
  const [error, setError] = useState('');

  const [fSeveridad, setFSeveridad] = useState<number | ''>('');
  const [fEstado, setFEstado] = useState('');

  // ── Carga ─────────────────────────────────────────────────────
  const cargarAhora = useCallback(async () => {
    setCargando(true);
    try {
      const [p, e] = await Promise.all([
        // Sin tope: todas las que están sin reconocer, por antiguas que
        // sean. (Antes «200», que además eran los últimos 200 eventos.)
        fetchPendientes(),
        // El estado del motor se pide junto, para el panel de arriba. Un
        // fallo aquí no debe tumbar la lista.
        fetchEstadoMotor().catch(() => null),
      ]);
      setPendientes(p.alarmas);
      setTotalPend(Math.max(p.total, p.alarmas.length));
      setPorSeveridad(p.por_severidad);
      setTruncado(p.truncado);
      setMotor(e);
      setError('');
    } catch (ex: any) {
      setError(ex?.message ?? 'No se pudo leer el estado de las alarmas.');
    } finally {
      setCargando(false);
    }
  }, []);

  // Nunca dos recargas a la vez: con una ráfaga de alarmas, cada aviso pedía
  // la lista entera y quedaba en pantalla la respuesta que llegara última.
  const cargar = useMemo(() => unaCadaVez(cargarAhora), [cargarAhora]);

  const cargarHistorico = useCallback(async () => {
    try {
      const r = await fetchHistorico({
        severidad: fSeveridad === '' ? undefined : Number(fSeveridad),
        estado: fEstado || undefined,
        limite: 200,
      });
      setHistorico(r.filas);
      setTotalHist(r.total);
    } catch (ex: any) {
      setError(ex?.message ?? 'No se pudo leer el histórico.');
    }
  }, [fSeveridad, fEstado]);

  useEffect(() => {
    void cargar();
  }, [cargar]);

  useEffect(() => {
    if (pestana === 'historico') void cargarHistorico();
  }, [pestana, cargarHistorico]);

  // En vivo: el motor difunde cada activación, normalización y
  // reconocimiento. Se recarga en vez de tocar la lista a mano — las reglas
  // de qué sigue pendiente y en qué orden viven en el backend, y duplicarlas
  // aquí es garantizar que un día digan cosas distintas.
  useEffect(() => {
    return alRecibirAlarma(() => {
      void cargar();
      if (pestana === 'historico') void cargarHistorico();
    });
  }, [cargar, cargarHistorico, pestana]);

  // ── Acciones ──────────────────────────────────────────────────
  const alReconocer = async (id: number) => {
    setOcupado(id);
    try {
      await reconocer(id);
      await cargar();
      setError('');
    } catch (ex: any) {
      // Si el motivo es el RESET (no salió, o falta permiso de escritura),
      // la alarma sigue pendiente y aquí se dice por qué, con el tag.
      setError(motivoDeRechazo(ex));
    } finally {
      setOcupado(null);
    }
  };

  const alReconocerTodas = async () => {
    setOcupado('todas');
    try {
      const r = await reconocerTodas();
      await cargar();
      // Las que mandan un reset que no salió se quedan pendientes: se dice
      // cuántas y por qué, en vez de dejar la lista a medias sin explicar.
      setError(
        r.sin_reconocer > 0
          ? `Se ${r.reconocidas === 1 ? 'reconoció 1' : `reconocieron ${r.reconocidas}`}. ` +
              `${r.sin_reconocer === 1 ? 'Queda 1 pendiente' : `Quedan ${r.sin_reconocer} pendientes`}` +
              (r.motivos.length ? `: ${r.motivos.join(' · ')}` : '.')
          : ''
      );
    } catch (ex: any) {
      setError(ex?.message ?? 'No se pudieron reconocer las alarmas.');
    } finally {
      setOcupado(null);
    }
  };

  // ── Derivados ─────────────────────────────────────────────────
  const filas =
    pestana === 'pendientes' ? pendientes.slice(0, aLaVista) : historico;
  // Las que están en la lista pero aún no se han dibujado.
  const sinDibujar = Math.max(0, pendientes.length - aLaVista);

  // Critical y Error, de TODAS las pendientes: el servidor las cuenta aunque
  // no quepan en la lista.
  const criticas = (porSeveridad['1'] ?? 0) + (porSeveridad['2'] ?? 0);

  const campo =
    'rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none transition focus:border-siemens focus:ring-2 focus:ring-siemens/20 dark:border-navy-slate dark:bg-navy-soft dark:text-slate-100';

  // Los dos botones de arriba, iguales en la ventana y en la página.
  const acciones = (
    <>
      <button
        onClick={() => {
          void cargar();
          if (pestana === 'historico') void cargarHistorico();
        }}
        disabled={cargando}
        className="flex min-h-[34px] items-center gap-1.5 rounded-lg border border-slate-200 px-3 text-xs font-semibold text-slate-600 outline-none transition hover:bg-slate-100 focus-visible:ring-2 focus-visible:ring-siemens/40 disabled:opacity-50 dark:border-navy-slate dark:text-slate-300 dark:hover:bg-navy-slate/40"
      >
        <RefreshCwIcon className={`h-3.5 w-3.5 ${cargando ? 'animate-spin' : ''}`} />
        Actualizar
      </button>
      {totalPend > 0 && (
        <button
          onClick={() => void alReconocerTodas()}
          disabled={ocupado !== null}
          title="Reconocer todo lo pendiente. Cada fila queda firmada con tu nombre igual que si las reconocieras una a una."
          className="flex min-h-[34px] items-center gap-1.5 rounded-lg bg-siemens px-3.5 text-xs font-semibold text-white outline-none transition hover:bg-siemens-600 focus-visible:ring-2 focus-visible:ring-siemens/40 disabled:opacity-50"
        >
          {ocupado === 'todas' ? (
            <Loader2Icon className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <CheckCheckIcon className="h-3.5 w-3.5" />
          )}
          Reconocer todas ({totalPend})
        </button>
      )}
    </>
  );

  return (
    <div className="flex h-full w-full flex-col bg-slate-50 dark:bg-navy">
      {/* ───────────────────────────────────────────── cabecera ── */}
      {ventana ? (
        // EN LA VENTANA: la barra de título. Se arrastra por ella, y la X
        // —grande y roja, la misma de los faceplates— llega a la esquina.
        <header
          {...ventana.asa}
          className="flex shrink-0 select-none items-center justify-between gap-4 border-b border-slate-200 bg-white pl-4 dark:border-navy-slate dark:bg-navy-soft"
          style={{
            height: BARRA_VENTANA_ALARMAS,
            cursor: ventana.arrastrando ? 'grabbing' : 'grab',
            touchAction: 'none',
          }}
        >
          <div className="flex min-w-0 items-center gap-2.5">
            <BellRingIcon
              className={`h-[18px] w-[18px] shrink-0 ${
                criticas > 0 ? 'text-state-error' : 'text-siemens'
              }`}
            />
            <p className="truncate text-[15px] font-bold text-navy dark:text-slate-100">
              Alarmas
            </p>
          </div>
          <div className="flex h-full shrink-0 items-center gap-3">
            {/* Los botones no arrastran: sin esto la barra capturaría el
                puntero al pulsarlos y el clic no les llegaría. */}
            <div
              className="flex items-center gap-2"
              onPointerDown={(e) => e.stopPropagation()}
            >
              {acciones}
            </div>
            <BotonCerrarVentana
              alto={BARRA_VENTANA_ALARMAS}
              alCerrar={ventana.alCerrar}
              etiqueta="Cerrar las alarmas"
            />
          </div>
        </header>
      ) : (
        <header className="flex shrink-0 items-center justify-between gap-4 border-b border-slate-200 bg-white px-5 py-3 dark:border-navy-slate dark:bg-navy-soft">
          <div className="flex min-w-0 items-center gap-3">
            <button
              onClick={alVolver}
              aria-label="Volver a la pantalla anterior"
              title="Volver a la pantalla anterior"
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-slate-500 outline-none transition hover:bg-slate-100 hover:text-navy focus-visible:ring-2 focus-visible:ring-siemens/40 dark:hover:bg-navy-slate/40 dark:hover:text-slate-100"
            >
              <ArrowLeftIcon className="h-5 w-5" />
            </button>
            <div className="min-w-0">
              <p className="truncate text-[15px] font-bold text-navy dark:text-slate-100">
                Alarmas
              </p>
              <p className="truncate text-[11.5px] text-slate-400">
                Lo que está pasando en la planta
              </p>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">{acciones}</div>
        </header>
      )}

      {/* ───────────────────────────────────────── pestañas ────── */}
      <div className="flex shrink-0 items-center gap-1 border-b border-slate-200 bg-white px-5 dark:border-navy-slate dark:bg-navy-soft">
        {([
          ['pendientes', 'Pendientes', BellIcon, totalPend],
          ['historico', 'Histórico', HistoryIcon, totalHist],
        ] as const).map(([id, txt, Icono, n]) => (
          <button
            key={id}
            onClick={() => setPestana(id)}
            className={`flex items-center gap-1.5 border-b-2 px-3 py-2.5 text-xs font-semibold transition ${
              pestana === id
                ? 'border-siemens text-siemens'
                : 'border-transparent text-slate-400 hover:text-navy dark:hover:text-slate-200'
            }`}
          >
            <Icono className="h-3.5 w-3.5" />
            {txt}
            {n > 0 && (
              <span
                className={`rounded px-1.5 py-px text-[10px] tabular-nums ${
                  id === 'pendientes' && criticas > 0
                    ? 'bg-state-error/15 text-state-error'
                    : 'bg-slate-100 text-slate-500 dark:bg-navy-slate/50 dark:text-slate-300'
                }`}
              >
                {n}
              </span>
            )}
          </button>
        ))}
      </div>

      <div className="mp-scroll mp-scroll-dark flex-1 overflow-y-auto p-5">
        {error && (
          <div className="mb-4 flex items-start gap-2.5 rounded-lg border border-state-error/30 bg-state-error/5 px-3.5 py-2.5 text-xs text-state-error">
            <AlertCircleIcon className="mt-px h-4 w-4 shrink-0" />
            <p className="leading-relaxed">{error}</p>
          </div>
        )}

        {/* Diagnóstico del motor: lo que le sirve a quien opera. Cuántas
            reglas vigila, sobre cuántos tags, cuántas se cumplen ahora y
            cuánto lleva escrito. («Sin tag» y «Valores evaluados» se
            quitaron de aquí: son datos de quien configura, y el primero ya
            lo avisa el editor de alarmas en su pie. Siguen en
            `GET /alarmas/estado` para cuando haga falta diagnosticar.) */}
        {motor && (
          <div className="mb-4 rounded-xl border border-slate-200 bg-white px-4 py-3 dark:border-navy-slate dark:bg-navy-soft">
            <div className="mb-2.5 flex items-center gap-2">
              <ActivityIcon className="h-3.5 w-3.5 text-siemens" />
              <p className="text-[11.5px] font-semibold text-navy dark:text-slate-100">
                Motor de alarmas
              </p>
            </div>
            <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
              <Dato etiqueta="Reglas activas" valor={motor.reglas_activas}
                ayuda="Cuántas definiciones está vigilando ahora mismo." />
              <Dato etiqueta="Tags vigilados" valor={motor.tags_vigilados}
                ayuda="Variables distintas del PLC que el motor está mirando." />
              <Dato etiqueta="Disparadas" valor={motor.disparadas_ahora}
                ayuda="Reglas cuya condición se cumple en este instante." />
              <Dato etiqueta="Eventos escritos" valor={motor.eventos_abiertos}
                ayuda="Alarmas registradas en la tabla desde el arranque." />
            </div>
            {motor.ultimo_error && (
              <p className="mt-2.5 flex items-start gap-1.5 border-t border-slate-100 pt-2.5 text-[11px] leading-relaxed text-state-error dark:border-navy-slate">
                <AlertCircleIcon className="mt-px h-3 w-3 shrink-0" />
                {motor.ultimo_error}
              </p>
            )}
          </div>
        )}

        {/* Filtros — solo en el histórico. En pendientes no hay nada que
            filtrar: si hay algo pendiente, hay que verlo. */}
        {pestana === 'historico' && (
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <select value={fSeveridad}
              onChange={(e) => setFSeveridad(e.target.value === '' ? '' : Number(e.target.value))}
              className={campo}>
              <option value="">Todas las clases</option>
              {[1, 2, 3, 4, 5].map((n) => (
                <option key={n} value={n}>{CLASE_DE_SEVERIDAD[n]}</option>
              ))}
            </select>
            <select value={fEstado} onChange={(e) => setFEstado(e.target.value)}
              className={campo}>
              <option value="">Todos los estados</option>
              <option value="activa">Activa</option>
              <option value="reconocida">Reconocida</option>
              <option value="normalizada">Normalizada</option>
            </select>
            {(fSeveridad !== '' || fEstado) && (
              <button
                onClick={() => { setFSeveridad(''); setFEstado(''); }}
                className="rounded-lg px-2.5 py-1.5 text-xs font-semibold text-slate-500 transition hover:bg-slate-100 dark:hover:bg-navy-slate/40"
              >
                Quitar filtros
              </button>
            )}
          </div>
        )}

        {/* ─────────────────────────────────────────── la lista ── */}
        <motion.div
          initial={{ opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          className="overflow-hidden rounded-xl border border-slate-200 bg-white dark:border-navy-slate dark:bg-navy-soft"
        >
          <div className="overflow-x-auto">
            <table className="w-full min-w-[1100px] text-xs">
              <thead className="border-b border-slate-200 bg-slate-50 text-[11px] uppercase tracking-wide text-slate-400 dark:border-navy-slate dark:bg-navy/40">
                <tr>
                  <th className="w-[128px] px-3 py-2 text-left font-semibold">Clase</th>
                  <th
                    className="w-[64px] cursor-help px-3 py-2 text-left font-semibold"
                    title="El número de la alarma: el ID que tiene en Configuración → Alarmas."
                  >
                    ID
                  </th>
                  <th className="w-[160px] px-3 py-2 text-left font-semibold">Fecha y hora</th>
                  <th className="px-3 py-2 text-left font-semibold">Mensaje</th>
                  <th className="w-[190px] px-3 py-2 text-left font-semibold">Tag y valor</th>
                  <th className="w-[124px] px-3 py-2 text-left font-semibold">Situación</th>
                  <th
                    className="w-[130px] cursor-help px-3 py-2 text-left font-semibold"
                    title="Quién reconoció la alarma. Vacío mientras nadie la haya reconocido."
                  >
                    Usuario
                  </th>
                  <th className="w-[124px] px-3 py-2 text-right font-semibold">
                    {pestana === 'pendientes' ? 'Acción' : 'Reconocida'}
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-navy-slate/60">
                {cargando && filas.length === 0 && (
                  <tr>
                    <td colSpan={COLUMNAS} className="px-3 py-10 text-center text-slate-400">
                      <Loader2Icon className="mx-auto mb-2 h-5 w-5 animate-spin" />
                      Leyendo las alarmas…
                    </td>
                  </tr>
                )}

                {!cargando && filas.length === 0 && (
                  <tr>
                    <td colSpan={COLUMNAS} className="px-3 py-14 text-center">
                      <BellOffIcon className="mx-auto mb-3 h-9 w-9 text-slate-300 dark:text-slate-600" />
                      <p className="text-sm font-semibold text-slate-500 dark:text-slate-300">
                        {pestana === 'pendientes'
                          ? 'Nada pendiente'
                          : 'No hay eventos con esos filtros'}
                      </p>
                      <p className="mx-auto mt-1 max-w-sm text-[11.5px] leading-relaxed text-slate-400">
                        {pestana === 'pendientes'
                          ? 'Todas las alarmas están reconocidas. Cuando salte ' +
                            'una, aparecerá aquí sin que haya que recargar.'
                          : 'Prueba a quitar algún filtro.'}
                      </p>
                    </td>
                  </tr>
                )}

                {filas.map((a) => (
                  <tr key={a.id}
                    className="transition hover:bg-slate-50/70 dark:hover:bg-navy/40">
                    <td className="px-3 py-2.5">
                      <Severidad n={a.severidad} />
                    </td>
                    <td className="px-3 py-2.5">
                      <IdAlarma a={a} />
                    </td>
                    <td className="px-3 py-2.5">
                      <p className="text-slate-600 dark:text-slate-300">
                        {haceCuanto(a.ts_activacion)}
                      </p>
                      <p className="text-[10.5px] text-slate-400">
                        {fechaHora(a.ts_activacion)}
                      </p>
                    </td>
                    <td className="px-3 py-2.5">
                      <p className="font-medium text-navy dark:text-slate-100">
                        {a.mensaje}
                      </p>
                      {a.area && (
                        <p className="text-[10.5px] text-slate-400">{a.area}</p>
                      )}
                    </td>
                    <td className="px-3 py-2.5">
                      <Tag tag={a.tag} />
                      {a.valor_disparo !== null && (
                        <p className="mt-0.5 font-mono text-[10.5px] tabular-nums text-slate-400">
                          disparó con {a.valor_disparo}
                        </p>
                      )}
                    </td>
                    <td className="px-3 py-2.5">
                      <Situacion a={a} />
                    </td>
                    <td className="px-3 py-2.5">
                      <Usuario a={a} />
                    </td>
                    <td className="px-3 py-2.5 text-right">
                      {a.ts_reconocimiento ? (
                        <span
                          className="inline-flex items-center gap-1 text-[11px] text-slate-400"
                          title={`Reconocida el ${fechaHora(a.ts_reconocimiento)}`}
                        >
                          <CheckIcon className="h-3 w-3 text-state-ok" />
                          {haceCuanto(a.ts_reconocimiento)}
                        </span>
                      ) : (
                        <button
                          onClick={() => void alReconocer(a.id)}
                          disabled={ocupado !== null}
                          title="Dejar constancia de que la has visto. Queda firmado con tu nombre. Si la alarma tiene tag de reset, además manda el reset a la máquina."
                          className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-semibold text-slate-600 transition hover:border-siemens hover:bg-siemens/5 hover:text-siemens disabled:opacity-40 dark:border-navy-slate dark:text-slate-300"
                        >
                          {ocupado === a.id ? (
                            <Loader2Icon className="h-3 w-3 animate-spin" />
                          ) : (
                            <CheckIcon className="h-3 w-3" />
                          )}
                          Reconocer
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Más pendientes de las que se dibujan de entrada: el resto está
              ya en memoria, a un clic. Con pocas (lo normal) esto no sale. */}
          {pestana === 'pendientes' && sinDibujar > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-200 px-3.5 py-2.5 text-[11.5px] text-slate-500 dark:border-navy-slate dark:text-slate-400">
              <span>
                Se ven las {filas.length} más recientes de {totalPend} pendientes.
              </span>
              <button
                onClick={() => setALaVista((n) => n + TRAMO_PENDIENTES)}
                className="rounded-lg border border-slate-200 px-3 py-1.5 text-[11.5px] font-semibold text-slate-600 outline-none transition hover:border-siemens hover:bg-siemens/5 hover:text-siemens focus-visible:ring-2 focus-visible:ring-siemens/40 dark:border-navy-slate dark:text-slate-300"
              >
                Mostrar {Math.min(TRAMO_PENDIENTES, sinDibujar)} más antiguas
              </button>
            </div>
          )}
        </motion.div>

        {/* Miles sin reconocer: el servidor manda las más recientes y lo
            dice. El número de arriba sigue siendo el de TODAS, y «Reconocer
            todas» las reconoce todas, también las que no caben aquí. */}
        {pestana === 'pendientes' && truncado && sinDibujar === 0 && (
          <div className="mt-3 flex items-start gap-2 rounded-lg border border-state-warn/40 bg-state-warn/5 px-3.5 py-2.5 text-[11px] leading-relaxed text-slate-600 dark:text-slate-300">
            <InfoIcon className="mt-px h-3.5 w-3.5 shrink-0 text-state-warn" />
            <p>
              Hay <strong>{totalPend}</strong> alarmas sin reconocer y aquí
              caben las {pendientes.length} más recientes. Las más antiguas
              irán apareciendo según se reconozcan estas; «Reconocer todas»
              las reconoce todas, también las que no se ven.
            </p>
          </div>
        )}

        {/* La explicación de por qué una alarma que ya pasó sigue en la
            lista. Va escrita porque es lo primero que se pregunta quien ve
            «Normalizada» entre las pendientes, y no es evidente sin conocer
            el modelo. */}
        {pestana === 'pendientes' && pendientes.some((a) => a.ts_normalizacion) && (
          <div className="mt-3 flex items-start gap-2 rounded-lg border border-slate-200 bg-white px-3.5 py-2.5 text-[11px] leading-relaxed text-slate-500 dark:border-navy-slate dark:bg-navy-soft dark:text-slate-400">
            <InfoIcon className="mt-px h-3.5 w-3.5 shrink-0 text-slate-400" />
            <p>
              Las marcadas <strong>«Normalizada»</strong> ya volvieron a la
              normalidad por sí solas, pero siguen aquí porque nadie las ha
              reconocido. Es a propósito: si desaparecieran, el turno
              siguiente no sabría que hubo un problema.
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
