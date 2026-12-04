// =========================================================================
// PonerBaseAlDia.tsx
// A la base de datos le faltan columnas que el HMI no puede añadir por sí
// mismo. Esta ventana las añade con una cuenta de administrador.
//
// POR QUÉ HACE FALTA
//
//   El usuario con el que el HMI se conecta a la base solo puede leer y
//   escribir FILAS: nunca cambiar la estructura. Es a propósito, y así lo
//   deja el asistente «Crear base de datos». La consecuencia es que, cuando
//   una versión nueva del programa necesita una columna más —la papelera de
//   alarmas es `alarmas_def.eliminado_en`—, una base creada antes no la
//   tiene y el HMI no puede dársela.
//
//   Hasta ahora eso se resolvía enseñando la sentencia SQL para que alguien
//   la pegara en la consola de la base. En una planta, ese «alguien» no
//   suele existir.
//
// QUÉ HACE
//
//   Lo mismo que se hizo para CREAR la base: pedir prestada una cuenta de
//   administrador, usarla para esta operación y olvidarla. No se guarda en
//   ningún sitio. Solo AÑADE lo que falta: no borra ni cambia nada.
//
//   En SQL Server, con el servidor en el mismo equipo, casi nunca hay que
//   escribir nada: el servidor ya lo intenta solo con la cuenta de Windows
//   (que es con la que el asistente suele crear la base). Esta ventana es
//   para cuando eso no basta.
//
// DÓNDE SE USA
//
//   * Editor de alarmas, al eliminar una alarma en una base sin papelera.
//   * Al importar un proyecto, si la base de aquí se quedó sin poner al día.
//   * Configuración → Bases de datos.
// =========================================================================
import { useEffect, useState } from 'react';
import {
  AlertTriangleIcon,
  CheckCircle2Icon,
  DatabaseIcon,
  Loader2Icon,
} from 'lucide-react';
import {
  ColumnaPendiente,
  EsquemaPendiente,
  actualizarEsquemaComoAdmin,
  esquemaPendiente,
} from '../flows/api';

interface Props {
  /** La conexión a poner al día. */
  dbId: string;
  /** Por qué se abre, en una frase, para quien no sabe qué es una columna. */
  motivo?: string;
  /** Lo que ya se sabe que falta (si no, se pregunta al abrir). */
  pendiente?: ColumnaPendiente[];
  onCerrar: () => void;
  /** Ya no falta nada. Quien abrió la ventana puede reintentar lo suyo. */
  onHecho?: () => void;
}

export function PonerBaseAlDia({ dbId, motivo, pendiente, onCerrar, onHecho }: Props) {
  const [info, setInfo] = useState<EsquemaPendiente | null>(null);
  const [faltan, setFaltan] = useState<ColumnaPendiente[]>(pendiente ?? []);
  const [conWindows, setConWindows] = useState(false);
  const [usuario, setUsuario] = useState('');
  const [clave, setClave] = useState('');
  const [trabajando, setTrabajando] = useState(false);
  const [error, setError] = useState('');
  const [hecho, setHecho] = useState<string[] | null>(null);

  // Qué falta de verdad AHORA, y qué formas de entrar hay.
  useEffect(() => {
    let vivo = true;
    esquemaPendiente(dbId)
      .then((d) => {
        if (!vivo) return;
        setInfo(d);
        setFaltan(d.pendiente ?? []);
        // La cuenta de Windows va marcada si se puede usar... salvo que el
        // servidor ya la haya probado él solo y no pudiera: entonces lo que
        // hace falta es otra cuenta, y se pide directamente.
        setConWindows(!!d.admite_windows && !d.windows_no_pudo);
        setUsuario(
          d.motor === 'mssql' ? 'sa' : d.motor === 'postgresql' ? 'postgres' : 'root'
        );
      })
      .catch((e: any) => {
        if (vivo) setError(e?.message ?? 'No se pudo consultar la base de datos.');
      });
    return () => {
      vivo = false;
    };
  }, [dbId]);

  useEffect(() => {
    const alPulsar = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !trabajando) onCerrar();
    };
    window.addEventListener('keydown', alPulsar);
    return () => window.removeEventListener('keydown', alPulsar);
  }, [onCerrar, trabajando]);

  const anadir = async () => {
    setTrabajando(true);
    setError('');
    try {
      const r = await actualizarEsquemaComoAdmin(dbId, {
        admin_windows: conWindows,
        admin_usuario: conWindows ? '' : usuario.trim(),
        admin_password: conWindows ? '' : clave,
      });
      setFaltan(r.pendiente ?? []);
      if ((r.pendiente ?? []).length === 0 && r.ok !== false) {
        setHecho(r.añadidas ?? []);
        setClave('');
        onHecho?.();
      } else {
        setError(r.mensaje || 'No se pudo poner al día la base de datos.');
      }
    } catch (e: any) {
      setError(e?.message ?? 'No se pudo poner al día la base de datos.');
    } finally {
      setTrabajando(false);
    }
  };

  const campo =
    'w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none transition focus:border-siemens focus:ring-2 focus:ring-siemens/20 dark:border-navy-slate dark:bg-navy dark:text-slate-100';
  const sinNadaQueHacer = info !== null && faltan.length === 0 && hecho === null;
  const noAdmite = info !== null && !info.admite_admin;

  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center p-4">
      <div
        onClick={() => !trabajando && onCerrar()}
        className="absolute inset-0 bg-navy/50 backdrop-blur-sm"
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Poner al día la base de datos"
        className="relative z-10 w-full max-w-md overflow-hidden rounded-xl border border-slate-200 bg-white text-left shadow-2xl dark:border-navy-slate dark:bg-navy-soft"
      >
        <div className="px-5 py-4">
          <div className="mb-3 flex items-center gap-2.5">
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-siemens/10 text-siemens">
              <DatabaseIcon className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <p className="text-sm font-bold text-navy dark:text-slate-100">
                Poner al día la base de datos
              </p>
              <p className="truncate text-[11px] text-slate-500 dark:text-slate-400">
                {info ? `${info.base_datos || dbId} · conexión «${dbId}»` : `Conexión «${dbId}»`}
              </p>
            </div>
          </div>

          {hecho !== null ? (
            <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2.5 text-xs leading-relaxed text-emerald-900 dark:border-emerald-500/25 dark:bg-emerald-500/10 dark:text-emerald-100">
              <p className="flex items-center gap-2 font-semibold">
                <CheckCircle2Icon className="h-4 w-4 shrink-0" />
                La base de datos ya está al día
              </p>
              <p className="mt-1">
                {hecho.length > 0
                  ? `Se añadió: ${hecho.join(', ')}.`
                  : 'No faltaba nada.'}{' '}
                La cuenta de administrador no se ha guardado.
              </p>
            </div>
          ) : sinNadaQueHacer ? (
            <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-300">
              A esta base no le falta ninguna columna: ya está al día.
            </p>
          ) : (
            <>
              <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-300">
                {motivo ? `${motivo} ` : ''}
                A esta base le {faltan.length === 1 ? 'falta una columna' : `faltan ${faltan.length || 'unas'} columnas`}{' '}
                que esta versión del programa necesita, y el usuario con el
                que el HMI se conecta no puede {faltan.length === 1 ? 'añadirla' : 'añadirlas'}:
                solo lee y escribe datos, a propósito.
              </p>
              {faltan.length > 0 && (
                <ul className="mt-2 space-y-0.5 rounded-lg bg-slate-50 px-3 py-2 font-mono text-[11px] text-navy dark:bg-navy dark:text-slate-200">
                  {faltan.map((c) => (
                    <li key={`${c.tabla}.${c.columna}`} title={c.sql}>
                      {c.tabla}.{c.columna}
                    </li>
                  ))}
                </ul>
              )}

              {noAdmite ? (
                <p className="mt-3 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
                  Esta base es un fichero SQLite: no tiene cuenta de
                  administrador. Si no se pudo añadir, el fichero está
                  protegido contra escritura.
                </p>
              ) : (
                <>
                  <p className="mt-3 text-xs leading-relaxed text-slate-600 dark:text-slate-300">
                    {faltan.length === 1 ? 'Se añade' : 'Se añaden'} desde aquí con una cuenta de{' '}
                    <strong>administrador de la base</strong>, la misma con
                    la que se creó. Se usa para esta operación y{' '}
                    <strong>no se guarda</strong>. Solo se añade lo que
                    falta: no se borra ni se cambia nada.
                  </p>

                  {info?.motor === 'mssql' && (
                    <label className="mt-3 flex cursor-pointer items-start gap-2 text-xs text-slate-700 dark:text-slate-200">
                      <input
                        type="checkbox"
                        className="mt-0.5"
                        checked={conWindows}
                        onChange={(e) => setConWindows(e.target.checked)}
                      />
                      <span>
                        Entrar con la cuenta de Windows de este servidor
                        <span className="block text-[11px] text-slate-500 dark:text-slate-400">
                          {info.windows_no_pudo
                            ? 'Ya se probó y esa cuenta no tiene permiso en esta base: usa una cuenta de administrador de SQL Server.'
                            : 'Sin contraseña. Vale si SQL Server está en el mismo equipo y la base se creó así.'}
                        </span>
                      </span>
                    </label>
                  )}

                  {!conWindows && (
                    <div className="mt-3 grid grid-cols-2 gap-2">
                      <label className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                        Usuario administrador
                        <input
                          value={usuario}
                          onChange={(e) => setUsuario(e.target.value)}
                          autoComplete="off"
                          className={`mt-1 ${campo}`}
                        />
                      </label>
                      <label className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                        Contraseña
                        <input
                          type="password"
                          value={clave}
                          onChange={(e) => setClave(e.target.value)}
                          autoComplete="new-password"
                          autoFocus
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' && usuario.trim() && !trabajando) void anadir();
                          }}
                          className={`mt-1 ${campo}`}
                        />
                      </label>
                    </div>
                  )}
                </>
              )}
            </>
          )}

          {error && (
            <p className="mt-3 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs leading-relaxed text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-200">
              <AlertTriangleIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{error}</span>
            </p>
          )}
        </div>

        <footer className="flex items-center justify-end gap-2 border-t border-slate-200 px-5 py-3 dark:border-navy-slate">
          <button
            type="button"
            onClick={onCerrar}
            disabled={trabajando}
            className="rounded-lg px-3 py-2 text-xs font-semibold text-slate-500 transition hover:bg-slate-100 disabled:opacity-50 dark:hover:bg-navy-slate/40"
          >
            {hecho !== null || sinNadaQueHacer || noAdmite ? 'Cerrar' : 'Ahora no'}
          </button>
          {hecho === null && !sinNadaQueHacer && !noAdmite && (
            <button
              type="button"
              onClick={() => void anadir()}
              disabled={trabajando || info === null || (!conWindows && !usuario.trim())}
              className="flex items-center gap-1.5 rounded-lg bg-siemens px-4 py-2 text-xs font-semibold text-white transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {trabajando && <Loader2Icon className="h-3.5 w-3.5 animate-spin" />}
              {faltan.length === 1 ? 'Añadir la columna' : 'Añadir las columnas'}
            </button>
          )}
        </footer>
      </div>
    </div>
  );
}
