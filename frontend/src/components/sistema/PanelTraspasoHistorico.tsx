// =========================================================================
// PanelTraspasoHistorico.tsx — pasar TODA una base de datos a otra
//
// (Conserva el nombre de su primera versión, que solo pasaba el histórico.)
//
// «Migrar datos de la base» (el .zip) sirve para lo que cabe en un fichero.
// Una base con el histórico del PLC son cientos de millones de filas: se
// copia directamente de una conexión a otra —de SQL Server a PostgreSQL,
// por ejemplo—, por lotes y en segundo plano, con el programa funcionando.
// Ver app/db/traspaso_historico.py.
//
// LO QUE TIENE QUE QUEDAR CLARO EN PANTALLA
//   · No hay que preparar nada en la base nueva: las tablas las crea esto.
//   · Va TODO: cuentas, alarmas, recetas, histórico y las demás tablas.
//   · No borra nada: el origen solo se lee.
//   · Se puede parar, cerrar esta pantalla o reiniciar el programa: al
//     volver a pulsar sigue donde se quedó, sin duplicar.
//   · Copiar no cambia nada en el programa. Pasar a USAR la base nueva es
//     una decisión aparte, que se puede tomar al lanzar o después de mirar
//     que todo llegó.
// =========================================================================
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircleIcon,
  ArrowRightIcon,
  CheckCircle2Icon,
  DatabaseZapIcon,
  Loader2Icon,
  PlayIcon,
  RepeatIcon,
  SquareIcon,
} from 'lucide-react';
import { cargarConexiones, type ConexionRemota } from '../flows/api';
import { fetchAuth } from '../../services/authApi';

interface TablaTraspaso {
  tabla: string;
  /** `hmi`: del programa · `historico`: lecturas del PLC · `otra`: ajena. */
  clase?: 'hmi' | 'historico' | 'otra';
  actualizadas?: number;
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
  /** Cómo se llamaban al lanzar la copia (tras un cambio de base, los ids ya son otra cosa). */
  nombre_origen?: string;
  nombre_destino?: string;
  mover_grupos?: boolean;
  cambiar?: boolean;
  /** Tras el cambio: qué conexión se usa y dónde quedó la anterior. */
  cambio?: { activa_id: string; anterior_id: string } | null;
  /** Con `error`: `sin_permiso_tablas`, `destino_con_datos`… */
  codigo?: string;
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
const CAMPO =
  'w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-navy outline-none transition focus:border-siemens focus:ring-2 focus:ring-siemens/20 disabled:opacity-60 dark:border-navy-slate dark:bg-navy dark:text-slate-100';

/** Qué pasa cuando la copia termina. */
type AlTerminar = 'nada' | 'cambiar' | 'historico';
const AL_TERMINAR: Record<AlTerminar, { titulo: string; ayuda: string }> = {
  nada: {
    titulo: 'Solo copiar',
    ayuda:
      'El programa sigue usando la base de ahora. Sirve para comprobar con calma que todo llegó; el cambio se hace después, con un botón.',
  },
  cambiar: {
    titulo: 'Copiar y pasar a usar la base nueva para todo',
    ayuda:
      'Al terminar, el programa trabaja en la base nueva: cuentas, alarmas, recetas e histórico. No hay que tocar pantallas ni grupos. La base anterior no se borra: queda guardada aparte.',
  },
  historico: {
    titulo: 'Copiar y guardar en la nueva solo el histórico',
    ayuda:
      'Los grupos del historizador pasan a guardar en la base nueva y los gráficos leen de allí. Cuentas, alarmas y recetas siguen en la de ahora.',
  },
};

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
  const [alTerminar, setAlTerminar] = useState<AlTerminar>('nada');
  // Cuenta de administrador de la base NUEVA. Solo hace falta si el usuario
  // de esa conexión no puede crear tablas. Vive en esta pantalla: no se
  // guarda en ningún sitio.
  const [conAdmin, setConAdmin] = useState(false);
  const [adminUsuario, setAdminUsuario] = useState('');
  const [adminPassword, setAdminPassword] = useState('');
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

  const leerBases = useCallback(async () => {
    try {
      const lista = await cargarConexiones();
      if (!vivo.current) return;
      setBases(lista);
      const hay = (id: string) => lista.some((b) => b.db_id === id);
      // Tras un cambio de base, la conexión de destino ya no existe con ese
      // nombre: los desplegables no pueden quedarse apuntando a ella.
      setOrigen((a) => (a && hay(a) ? a : lista[0]?.db_id || ''));
      setDestino((a) =>
        a && hay(a) ? a : lista.find((b) => b.db_id !== lista[0]?.db_id)?.db_id || ''
      );
    } catch (e: any) {
      setError(e?.message ?? 'No se pudieron listar las bases de datos.');
    }
  }, []);

  useEffect(() => {
    vivo.current = true;
    void leerEstado().then((e) => {
      // Si hay una en marcha (o la hubo), que los desplegables digan cuál.
      if (e && e.estado !== 'nunca' && e.origen && e.destino) {
        setOrigen(e.origen);
        setDestino(e.destino);
      }
      void leerBases();
    });
    return () => {
      vivo.current = false;
    };
  }, [leerEstado, leerBases]);

  // Al acabar con cambio de base, la lista de conexiones es otra.
  const cambioHecho = estado?.cambio?.anterior_id ?? '';
  useEffect(() => {
    if (cambioHecho) void leerBases();
  }, [cambioHecho, leerBases]);

  // Si lo que falló fue el permiso para crear tablas, se ofrece la cuenta de
  // administrador sin que haya que ir a buscarla.
  const faltaPermiso = estado?.estado === 'error' && estado.codigo === 'sin_permiso_tablas';
  useEffect(() => {
    if (faltaPermiso) setConAdmin(true);
  }, [faltaPermiso]);

  // Mientras corre, se pregunta cada 2 s. Corre en el servidor: cerrar esta
  // pantalla no lo para, y al volver se engancha solo.
  const enCurso = !!estado?.en_curso;
  useEffect(() => {
    if (!enCurso) return;
    const id = window.setInterval(() => void leerEstado(), 2000);
    return () => window.clearInterval(id);
  }, [enCurso, leerEstado]);

  const empezar = async (modo: AlTerminar = alTerminar) => {
    setError('');
    const o = bases.find((b) => b.db_id === origen);
    const d = bases.find((b) => b.db_id === destino);
    const despues: Record<AlTerminar, string> = {
      nada: 'Al terminar, el programa sigue usando la base de ahora.',
      cambiar:
        'Al terminar, el programa PASARÁ A USAR LA BASE NUEVA para todo. La anterior no se borra: queda guardada aparte.',
      historico:
        'Al terminar, los grupos del historizador pasarán a guardar en la base nueva. Lo demás sigue en la de ahora.',
    };
    if (
      !window.confirm(
        `¿Copiar todas las tablas de «${o?.nombre || origen}» a «${d?.nombre || destino}»?\n\n` +
          'Las tablas que falten en la base nueva se crean solas. No se borra nada del origen. ' +
          'Puede tardar (depende de cuántas filas haya) y el programa sigue funcionando mientras tanto.\n\n' +
          despues[modo]
      )
    ) {
      return;
    }
    setPidiendo(true);
    try {
      const r = (await fetchAuth('/db/traspaso-historico', {
        method: 'POST',
        body: JSON.stringify({
          origen,
          destino,
          mover_grupos: modo === 'historico',
          cambiar: modo === 'cambiar',
          admin_usuario: conAdmin ? adminUsuario.trim() : '',
          admin_password: conAdmin ? adminPassword : '',
        }),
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
  // Una tabla del programa que no está en el origen no es noticia: no se
  // enseña. Una ajena que no se pudo copiar, sí.
  const visibles = (estado?.tablas ?? []).filter(
    (t) => t.estado !== 'omitida' || t.clase === 'otra' || t.tabla === 'plc_prg'
  );
  // Copiado y sin cambiar: se puede dar el paso con un botón, sobre las
  // mismas dos bases (solo lleva lo que haya entrado desde entonces).
  const listoParaCambiar =
    !!estado &&
    estado.estado === 'terminado' &&
    !estado.cambio &&
    !(estado.grupos_movidos && estado.grupos_movidos.length > 0) &&
    estado.origen === origen &&
    estado.destino === destino &&
    !enCurso;

  return (
    <div
      data-panel="traspaso-historico"
      className="rounded-xl border border-slate-200 bg-white p-5 shadow-card dark:border-navy-slate dark:bg-navy-soft"
    >
      <div className="flex items-start gap-2.5">
        <DatabaseZapIcon className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />
        <div className="min-w-0 flex-1">
          <p className="text-[12.5px] font-semibold text-navy dark:text-slate-100">
            Pasar todo a otra base de datos
          </p>
          <p className="mt-0.5 text-[11px] leading-relaxed text-slate-400">
            Copia <strong>todas las tablas</strong> de una base a otra, directamente y sin fichero:
            de SQL Server a PostgreSQL, por ejemplo, cuando la primera se queda sin sitio. Cuentas,
            alarmas, recetas, histórico y cualquier otra tabla que haya.{' '}
            <strong>Las tablas las crea la copia</strong>: en la base nueva no hay que preparar
            nada. <strong>No borra nada</strong> del origen. Se puede parar y seguir después; nunca
            duplica.
          </p>
        </div>
      </div>

      {!hayDos ? (
        <p className="mt-4 rounded-lg bg-slate-50 px-3 py-2.5 text-[11.5px] leading-relaxed text-slate-500 dark:bg-navy dark:text-slate-400">
          Hacen falta dos bases dadas de alta: la de ahora y la nueva. La nueva se da de alta en{' '}
          <strong>Bases de datos → Añadir</strong>. Basta con que exista, aunque esté vacía: las
          tablas se crean al copiar.
        </p>
      ) : (
        <>
          <div className="mt-4 flex flex-wrap items-end gap-2">
            <label className="min-w-[180px] flex-1">
              <span className="mb-1 block text-[11px] font-medium text-slate-500 dark:text-slate-400">
                De (la que se usa hoy)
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

          <label className="mt-3 block">
            <span className="mb-1 block text-[11px] font-medium text-slate-500 dark:text-slate-400">
              Al terminar
            </span>
            <select
              data-traspaso="al-terminar"
              value={alTerminar}
              onChange={(e) => setAlTerminar(e.target.value as AlTerminar)}
              disabled={enCurso}
              className={SELECT}
            >
              {(Object.keys(AL_TERMINAR) as AlTerminar[]).map((k) => (
                <option key={k} value={k}>
                  {AL_TERMINAR[k].titulo}
                </option>
              ))}
            </select>
            <span className="mt-1 block text-[10.5px] leading-relaxed text-slate-400">
              {AL_TERMINAR[alTerminar].ayuda}
            </span>
          </label>

          {!conAdmin ? (
            <button
              type="button"
              data-traspaso="pedir-admin"
              onClick={() => setConAdmin(true)}
              disabled={enCurso}
              className="mt-2 text-left text-[10.5px] text-slate-400 underline decoration-dotted underline-offset-2 transition hover:text-siemens disabled:opacity-60"
            >
              ¿El usuario de la base nueva no puede crear tablas? Usar una cuenta de administrador
            </button>
          ) : (
            <div
              data-traspaso="admin"
              className="mt-3 rounded-lg bg-slate-50 px-3 py-2.5 dark:bg-navy"
            >
              <p className="text-[11px] leading-relaxed text-slate-500 dark:text-slate-400">
                Cuenta de <strong>administrador de la base nueva</strong> (postgres, sa, root…).
                Solo se usa para crear las tablas durante esta copia; no se guarda. Si el usuario
                de esa conexión ya puede crearlas, déjalo vacío.
              </p>
              <div className="mt-2 flex flex-wrap gap-2">
                <input
                  data-traspaso="admin-usuario"
                  value={adminUsuario}
                  onChange={(e) => setAdminUsuario(e.target.value)}
                  disabled={enCurso}
                  placeholder="Usuario administrador"
                  autoComplete="off"
                  className={`${CAMPO} min-w-[150px] flex-1`}
                />
                <input
                  data-traspaso="admin-password"
                  type="password"
                  value={adminPassword}
                  onChange={(e) => setAdminPassword(e.target.value)}
                  disabled={enCurso}
                  placeholder="Contraseña"
                  autoComplete="new-password"
                  className={`${CAMPO} min-w-[150px] flex-1`}
                />
              </div>
            </div>
          )}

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
              {estado.nombre_origen ?? nombreDe(estado.origen)} →{' '}
              {estado.nombre_destino ?? nombreDe(estado.destino)}
            </span>
          </div>

          {visibles.map((t) => {
            // Las tablas pequeñas se repasan enteras cada vez: lo que cuenta
            // es cuántas filas tienen ya en la base nueva.
            const filas =
              t.clase === 'historico' || t.clase === 'otra'
                ? `${miles(t.copiadas)} filas copiadas` +
                  (t.ya_estaban > 0 ? ` · ${miles(t.ya_estaban)} ya estaban` : '')
                : `${miles(t.copiadas)} filas copiadas` +
                  ((t.actualizadas ?? 0) > 0 ? ` · ${miles(t.actualizadas)} ya estaban` : '');
            return (
              <div
                key={t.tabla}
                className="mt-2.5"
                data-traspaso-tabla={t.tabla}
                data-traspaso-tabla-estado={t.estado}
              >
                <div className="flex flex-wrap items-baseline justify-between gap-x-3 text-[11px]">
                  <code className="text-[11px] text-slate-600 dark:text-slate-300">{t.tabla}</code>
                  <span className="text-right text-slate-400">
                    {t.estado === 'omitida'
                      ? `no se copia: ${t.aviso}`
                      : t.estado === 'pendiente' && !t.copiadas && !t.ya_estaban
                      ? 'en espera'
                      : filas + (t.aviso ? ` · ${t.aviso}` : '')}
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
            );
          })}

          {estado.estado === 'en_curso' && (
            <p className="mt-2.5 text-[11px] text-slate-500 dark:text-slate-400">
              {miles(estado.filas_s)} filas por segundo · faltan unas {miles(estado.faltan_aprox)} ·
              quedan {duracion(estado.restante_s)}
            </p>
          )}
          {estado.estado === 'terminado' && (
            <p
              data-traspaso="resultado"
              className="mt-2.5 text-[11px] leading-relaxed text-slate-500 dark:text-slate-400"
            >
              {estado.cambio ? (
                <>
                  <strong className="text-emerald-600 dark:text-emerald-400">
                    El programa usa ya la base nueva
                  </strong>{' '}
                  para todo, con la conexión de siempre («{estado.cambio.activa_id}»). La base
                  anterior no se ha tocado: queda guardada como «{estado.cambio.anterior_id}» en
                  Bases de datos, por si hay que consultar algo.
                </>
              ) : estado.grupos_movidos && estado.grupos_movidos.length > 0 ? (
                `${estado.grupos_movidos.length} grupo(s) del historizador guardan ya en la base nueva. Cuentas, alarmas y recetas siguen en la de origen, que conserva todas sus filas.`
              ) : (
                <>
                  Todo está copiado en la base nueva. <strong>El programa sigue usando la de
                  antes</strong>, que conserva todas sus filas.
                </>
              )}
            </p>
          )}
          {listoParaCambiar && (
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <button
                data-traspaso="cambiar-ahora"
                onClick={() => void empezar('cambiar')}
                disabled={pidiendo}
                className="flex items-center gap-1.5 rounded-lg border border-siemens/40 px-3 py-1.5 text-[11.5px] font-semibold text-siemens transition hover:bg-siemens/5 disabled:opacity-50"
              >
                <RepeatIcon className="h-3.5 w-3.5" />
                Pasar a usar la base nueva
              </button>
              <span className="text-[10.5px] text-slate-400">
                Lleva antes lo que haya entrado desde la copia. La base anterior no se borra.
              </span>
            </div>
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
