// =========================================================================
// PanelTraspasoHistorico.tsx — pasar el HISTÓRICO de una base a otra
//
// «Migrar datos de la base» (el .zip) sirve para lo que cabe en un fichero:
// recetas, alarmas, cuentas. El histórico del PLC son cientos de millones de
// filas y es lo que llena la base: se copia directamente de una conexión a
// otra —de SQL Server a PostgreSQL, por ejemplo—, por lotes y en segundo
// plano, con el programa funcionando. Ver app/db/traspaso_historico.py.
//
// LO QUE TIENE QUE QUEDAR CLARO EN PANTALLA
//   · No borra nada: el origen solo se lee.
//   · Se puede parar, cerrar esta pantalla o reiniciar el programa: al
//     volver a pulsar sigue donde se quedó, sin duplicar.
//   · Con la casilla marcada, al terminar los grupos del historizador pasan
//     a guardar en la base nueva. Es el paso que hace efectivo el cambio.
// =========================================================================
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircleIcon,
  ArrowRightIcon,
  CheckCircle2Icon,
  DatabaseZapIcon,
  Loader2Icon,
  PlayIcon,
  SquareIcon,
} from 'lucide-react';
import { cargarConexiones, type ConexionRemota } from '../flows/api';
import { fetchAuth } from '../../services/authApi';

interface TablaTraspaso {
  tabla: string;
  estado: 'pendiente' | 'en_curso' | 'hecha' | 'omitida';
  aviso: string;
  id_min: number | null;
  id_max: number | null;
  ultimo_id: number | null;
  copiadas: number;
  ya_estaban: number;
}

interface EstadoTraspaso {
  estado: 'nunca' | 'en_curso' | 'terminado' | 'cancelado' | 'error';
  en_curso: boolean;
  origen?: string;
  destino?: string;
  mover_grupos?: boolean;
  quien?: string;
  inicio?: string;
  fin?: string | null;
  fase?: string;
  tablas: TablaTraspaso[];
  copiadas?: number;
  grupos_movidos?: string[];
  error?: string;
  filas_s?: number;
  faltan_aprox?: number;
  restante_s?: number | null;
  ok?: boolean;
  mensaje?: string;
}

const SELECT =
  'w-full cursor-pointer rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-navy outline-none transition focus:border-siemens focus:ring-2 focus:ring-siemens/20 disabled:opacity-60 dark:border-navy-slate dark:bg-navy dark:text-slate-100';
const CHECK =
  'h-3.5 w-3.5 rounded border-slate-300 text-siemens focus:ring-2 focus:ring-siemens/40 dark:border-navy-slate dark:bg-navy';

const miles = (n: number | undefined | null) =>
  (n ?? 0).toLocaleString('es-PE', { maximumFractionDigits: 0 });

/** «3 h 12 min», «8 min», «40 s». */
function duracion(seg: number | null | undefined): string {
  if (seg == null || !Number.isFinite(seg)) return '—';
  if (seg < 60) return `${Math.max(1, Math.round(seg))} s`;
  if (seg < 3600) return `${Math.round(seg / 60)} min`;
  const h = Math.floor(seg / 3600);
  return `${h} h ${Math.round((seg - h * 3600) / 60)} min`;
}

/** Avance de una tabla, de 0 a 1, por el `id` por el que va. */
function avance(t: TablaTraspaso): number {
  if (t.estado === 'hecha') return 1;
  if (t.id_min == null || t.id_max == null || t.ultimo_id == null) return 0;
  const total = t.id_max - t.id_min + 1;
  return total > 0 ? Math.min(1, Math.max(0, (t.ultimo_id - t.id_min + 1) / total)) : 1;
}

export function PanelTraspasoHistorico() {
  const [bases, setBases] = useState<ConexionRemota[]>([]);
  const [origen, setOrigen] = useState('');
  const [destino, setDestino] = useState('');
  const [mover, setMover] = useState(true);
  const [estado, setEstado] = useState<EstadoTraspaso | null>(null);
  const [error, setError] = useState('');
  const [pidiendo, setPidiendo] = useState(false);
  const vivo = useRef(true);

  const leerEstado = useCallback(async () => {
    try {
      const e = (await fetchAuth('/db/traspaso-historico')) as EstadoTraspaso;
      if (vivo.current) setEstado(e);
      return e;
    } catch {
      // Un servidor anterior no tiene esta ruta: el panel se queda sin estado.
      return null;
    }
  }, []);

  useEffect(() => {
    vivo.current = true;
    cargarConexiones()
      .then((lista) => {
        if (!vivo.current) return;
        setBases(lista);
        setOrigen((a) => a || lista[0]?.db_id || '');
        setDestino((a) => a || lista.find((b) => b.db_id !== lista[0]?.db_id)?.db_id || '');
      })
      .catch((e: any) => setError(e?.message ?? 'No se pudieron listar las bases de datos.'));
    void leerEstado().then((e) => {
      // Si hay uno en marcha (o lo hubo), que los desplegables digan cuál.
      if (e && e.estado !== 'nunca' && e.origen && e.destino) {
        setOrigen(e.origen);
        setDestino(e.destino);
      }
    });
    return () => {
      vivo.current = false;
    };
  }, [leerEstado]);

  // Mientras corre, se pregunta cada 2 s. Corre en el servidor: cerrar esta
  // pantalla no lo para, y al volver se engancha solo.
  const enCurso = !!estado?.en_curso;
  useEffect(() => {
    if (!enCurso) return;
    const id = window.setInterval(() => void leerEstado(), 2000);
    return () => window.clearInterval(id);
  }, [enCurso, leerEstado]);

  const empezar = async () => {
    setError('');
    const o = bases.find((b) => b.db_id === origen);
    const d = bases.find((b) => b.db_id === destino);
    if (
      !window.confirm(
        `¿Copiar el histórico de «${o?.nombre || origen}» a «${d?.nombre || destino}»?\n\n` +
          'No se borra nada del origen. Puede tardar (depende de cuántas filas haya) ' +
          'y el programa sigue funcionando mientras tanto.' +
          (mover
            ? '\n\nAl terminar, los grupos del historizador pasarán a guardar en la base de destino.'
            : '')
      )
    ) {
      return;
    }
    setPidiendo(true);
    try {
      const r = (await fetchAuth('/db/traspaso-historico', {
        method: 'POST',
        body: JSON.stringify({ origen, destino, mover_grupos: mover }),
      })) as EstadoTraspaso;
      if (r?.ok === false) setError(r.mensaje ?? 'No se pudo empezar.');
      else setEstado(r);
    } catch (e: any) {
      setError(e?.message ?? 'No se pudo empezar.');
    } finally {
      setPidiendo(false);
    }
  };

  const parar = async () => {
    setPidiendo(true);
    try {
      setEstado((await fetchAuth('/db/traspaso-historico/parar', { method: 'POST' })) as EstadoTraspaso);
    } catch (e: any) {
      setError(e?.message ?? 'No se pudo parar.');
    } finally {
      setPidiendo(false);
    }
  };

  const nombreDe = (id?: string) => {
    const b = bases.find((x) => x.db_id === id);
    return b ? `${b.nombre || b.db_id} · ${b.etiqueta_motor || b.motor}` : id ?? '';
  };
  const opcion = (b: ConexionRemota) => (
    <option key={b.db_id} value={b.db_id}>
      {b.nombre || b.db_id} · {b.etiqueta_motor || b.motor}
      {b.base_datos ? ` · ${b.base_datos}` : ''}
    </option>
  );

  const hayDos = bases.length >= 2;
  const puede = hayDos && !!origen && !!destino && origen !== destino && !enCurso && !pidiendo;
  // «Seguir» en vez de «Empezar» cuando el último se quedó a medias con
  // estas mismas dos bases: es lo que va a hacer, y dicho así no asusta.
  const aMedias =
    !!estado &&
    (estado.estado === 'cancelado' || estado.estado === 'error') &&
    estado.origen === origen &&
    estado.destino === destino;
  const visibles = (estado?.tablas ?? []).filter((t) => t.estado !== 'omitida' || t.tabla === 'plc_prg');

  return (
    <div
      data-panel="traspaso-historico"
      className="rounded-xl border border-slate-200 bg-white p-5 shadow-card dark:border-navy-slate dark:bg-navy-soft"
    >
      <div className="flex items-start gap-2.5">
        <DatabaseZapIcon className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />
        <div className="min-w-0 flex-1">
          <p className="text-[12.5px] font-semibold text-navy dark:text-slate-100">
            Pasar el histórico a otra base
          </p>
          <p className="mt-0.5 text-[11px] leading-relaxed text-slate-400">
            Copia el histórico del PLC de una base a otra, directamente y sin fichero: de SQL
            Server a PostgreSQL, por ejemplo, cuando la primera se queda sin sitio.{' '}
            <strong>No borra nada</strong> del origen. Se puede parar y seguir después; nunca
            duplica.
          </p>
        </div>
      </div>

      {!hayDos ? (
        <p className="mt-4 rounded-lg bg-slate-50 px-3 py-2.5 text-[11.5px] leading-relaxed text-slate-500 dark:bg-navy dark:text-slate-400">
          Hacen falta dos bases dadas de alta: la que tiene el histórico y la nueva. La nueva se
          crea en <strong>Bases de datos → Crear base de datos</strong> (ahí se crean también sus
          tablas).
        </p>
      ) : (
        <>
          <div className="mt-4 flex flex-wrap items-end gap-2">
            <label className="min-w-[180px] flex-1">
              <span className="mb-1 block text-[11px] font-medium text-slate-500 dark:text-slate-400">
                De (donde está hoy)
              </span>
              <select
                data-traspaso="origen"
                value={origen}
                onChange={(e) => setOrigen(e.target.value)}
                disabled={enCurso}
                className={SELECT}
              >
                {bases.map(opcion)}
              </select>
            </label>
            <ArrowRightIcon className="mb-2 h-4 w-4 shrink-0 text-slate-400" />
            <label className="min-w-[180px] flex-1">
              <span className="mb-1 block text-[11px] font-medium text-slate-500 dark:text-slate-400">
                A (la base nueva)
              </span>
              <select
                data-traspaso="destino"
                value={destino}
                onChange={(e) => setDestino(e.target.value)}
                disabled={enCurso}
                className={SELECT}
              >
                {bases.map(opcion)}
              </select>
            </label>
          </div>
          {origen === destino && (
            <p className="mt-1.5 text-[11px] text-amber-600 dark:text-amber-400">
              Elige dos bases distintas.
            </p>
          )}

          <label className="mt-3 flex items-start gap-2 text-[11.5px] leading-relaxed text-slate-600 dark:text-slate-300">
            <input
              type="checkbox"
              checked={mover}
              onChange={(e) => setMover(e.target.checked)}
              disabled={enCurso}
              className={`${CHECK} mt-0.5`}
            />
            <span>
              Al terminar, que los grupos del historizador <strong>guarden en la base nueva</strong>.
              <span className="block text-[10.5px] text-slate-400">
                Es lo que hace efectivo el cambio: lo nuevo se guarda allí y los gráficos de
                tendencia leen de allí. Sin marcar, solo se copia.
              </span>
            </span>
          </label>

          <div className="mt-4 flex flex-wrap items-center gap-2">
            {!enCurso ? (
              <button
                data-traspaso="empezar"
                onClick={() => void empezar()}
                disabled={!puede}
                className="flex items-center gap-1.5 rounded-lg bg-siemens px-3 py-2 text-xs font-semibold text-white transition hover:bg-siemens-600 disabled:opacity-50"
              >
                {pidiendo ? <Loader2Icon className="h-3.5 w-3.5 animate-spin" /> : <PlayIcon className="h-3.5 w-3.5" />}
                {aMedias ? 'Seguir donde se quedó' : 'Empezar a copiar'}
              </button>
            ) : (
              <button
                data-traspaso="parar"
                onClick={() => void parar()}
                disabled={pidiendo}
                className="flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-600 transition hover:border-red-300 hover:text-red-600 disabled:opacity-50 dark:border-navy-slate dark:text-slate-300"
              >
                <SquareIcon className="h-3.5 w-3.5" />
                Parar
              </button>
            )}
            {enCurso && (
              <span className="text-[11px] text-slate-400">
                Corre en el servidor: puedes cerrar esta pantalla.
              </span>
            )}
          </div>
        </>
      )}

      {error && (
        <p className="mt-3 flex items-start gap-1.5 rounded-lg bg-red-50 px-3 py-2 text-[11.5px] leading-relaxed text-red-700 dark:bg-red-500/10 dark:text-red-400">
          <AlertCircleIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          {error}
        </p>
      )}

      {/* ── Cómo va (o cómo acabó el último) ───────────────────── */}
      {estado && estado.estado !== 'nunca' && (
        <div
          data-traspaso-estado={estado.estado}
          className="mt-4 rounded-lg border border-slate-200 px-3 py-3 dark:border-navy-slate"
        >
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px]">
            {estado.estado === 'en_curso' && <Loader2Icon className="h-3.5 w-3.5 animate-spin text-siemens" />}
            {estado.estado === 'terminado' && <CheckCircle2Icon className="h-3.5 w-3.5 text-emerald-500" />}
            {estado.estado === 'error' && <AlertCircleIcon className="h-3.5 w-3.5 text-red-500" />}
            <span className="font-semibold text-navy dark:text-slate-100">{estado.fase}</span>
            <span className="text-slate-400">
              {nombreDe(estado.origen)} → {nombreDe(estado.destino)}
            </span>
          </div>

          {visibles.map((t) => (
            <div key={t.tabla} className="mt-2.5" data-traspaso-tabla={t.tabla}>
              <div className="flex flex-wrap items-baseline justify-between gap-x-3 text-[11px]">
                <code className="text-[11px] text-slate-600 dark:text-slate-300">{t.tabla}</code>
                <span className="text-slate-400">
                  {t.estado === 'omitida'
                    ? `no se copia: ${t.aviso}`
                    : `${miles(t.copiadas)} filas copiadas` +
                      (t.ya_estaban > 0 ? ` · ${miles(t.ya_estaban)} ya estaban` : '') +
                      (t.aviso ? ` · ${t.aviso}` : '')}
                </span>
              </div>
              {t.estado !== 'omitida' && (
                <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-navy">
                  <div
                    className={`h-full rounded-full transition-all ${t.estado === 'hecha' ? 'bg-emerald-500' : 'bg-siemens'}`}
                    style={{ width: `${(avance(t) * 100).toFixed(1)}%` }}
                  />
                </div>
              )}
            </div>
          ))}

          {estado.estado === 'en_curso' && (
            <p className="mt-2.5 text-[11px] text-slate-500 dark:text-slate-400">
              {miles(estado.filas_s)} filas por segundo · faltan unas {miles(estado.faltan_aprox)} ·
              quedan {duracion(estado.restante_s)}
            </p>
          )}
          {estado.estado === 'terminado' && (
            <p className="mt-2.5 text-[11px] leading-relaxed text-slate-500 dark:text-slate-400">
              {estado.grupos_movidos && estado.grupos_movidos.length > 0
                ? `${estado.grupos_movidos.length} grupo(s) del historizador guardan ya en la base nueva. `
                : estado.mover_grupos
                ? 'No había grupos del historizador que cambiar. '
                : 'Los grupos del historizador siguen guardando en la base de origen. '}
              El origen conserva todas sus filas.
            </p>
          )}
          {estado.estado === 'error' && estado.error && (
            <p className="mt-2.5 break-words text-[11px] leading-relaxed text-red-600 dark:text-red-400">
              {estado.error}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
