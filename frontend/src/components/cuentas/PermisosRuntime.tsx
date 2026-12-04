// =========================================================================
// PermisosRuntime.tsx
// Cuentas → «Permisos en el runtime».
//
// QUÉ SE DECIDE AQUÍ
//
//   Qué puede hacer cada cuenta cuando OPERA las pantallas: abrir «Nueva
//   receta», escribir en un campo de receta, abrir un faceplate, ver un
//   widget concreto. Se decide aquí —y no en las propiedades de cada
//   widget— para que darle o quitarle algo a un operador sea mover un
//   interruptor, no abrir el Diseñador y repasar pantalla por pantalla
//   (observaciones de planta, dic 2026). Este programa se queda en la
//   planta con quien no lo diseñó.
//
// DOS PIEZAS
//
//   `PanelPermisos`    la tabla: una fila por acción, una columna por
//                      categoría. Un interruptor vale para TODOS los widgets
//                      de ese tipo, en todos los proyectos. Debajo, los
//                      widgets concretos (ocultos / bloqueados) de cada
//                      categoría, y las cuentas con algo propio.
//
//   `PermisosDeCuenta` lo de UNA persona, por encima de su categoría: «a
//                      Juan, que es Usuarios, déjale además cargar recetas».
//                      Se abre desde el escudo de su fila en la lista de
//                      cuentas.
//
// SE GUARDA AL MOVER EL INTERRUPTOR
//
//   Sin botón «Guardar»: cada cambio va al servidor en el momento y las
//   pantallas abiertas lo reciben en caliente. El Supervisor no aparece
//   como editable: lo puede todo, siempre — es la cuenta con la que se
//   arregla cualquier error de esta misma tabla.
//
// QUIÉN LO VE Y QUIÉN LO CAMBIA
//
//   Como el resto de Cuentas: un Administrador lo ve todo y solo un
//   Supervisor lo cambia. Es comodidad; el servidor responde 403 igual.
// =========================================================================
import React, { useCallback, useEffect, useState } from 'react';
import { motion } from 'framer-motion';
import {
  CheckIcon,
  Loader2Icon,
  RotateCcwIcon,
  ShieldCheckIcon,
  LayoutGridIcon,
  XIcon,
  PencilIcon,
  Trash2Icon,
  MinusIcon,
} from 'lucide-react';
import { Rol } from '../../services/authApi';
import {
  AccionPermiso,
  DocumentoPermisos,
  WidgetsRestringidos,
  fijarPermisosDeCategoria,
  fijarPermisosDeCuenta,
  leerPermisos,
  quitarPermisosDeCuenta,
  restablecerPermisos,
  resumenDeWidgets,
} from '../../services/permisosApi';
import { SelectorWidgets } from './SelectorWidgets';

const mensaje = (e: unknown): string =>
  (e as any)?.message ?? 'No se pudo completar la operación.';

/** Las acciones del catálogo, agrupadas en el orden en que llegan. */
function porGrupo(catalogo: AccionPermiso[]): { grupo: string; acciones: AccionPermiso[] }[] {
  const salida: { grupo: string; acciones: AccionPermiso[] }[] = [];
  for (const a of catalogo) {
    const ultimo = salida[salida.length - 1];
    if (ultimo && ultimo.grupo === a.grupo) ultimo.acciones.push(a);
    else salida.push({ grupo: a.grupo, acciones: [a] });
  }
  return salida;
}

/** Interruptor sí / no. */
function Interruptor({
  activo,
  onCambio,
  deshabilitado,
  titulo,
}: {
  activo: boolean;
  onCambio: (v: boolean) => void;
  deshabilitado?: boolean;
  titulo: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={activo}
      aria-label={titulo}
      title={titulo}
      disabled={deshabilitado}
      onClick={() => onCambio(!activo)}
      className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full outline-none transition focus-visible:ring-2 focus-visible:ring-siemens/40 disabled:cursor-not-allowed disabled:opacity-50 ${
        activo ? 'bg-siemens' : 'bg-slate-300 dark:bg-navy-slate'
      }`}
    >
      <span
        className={`inline-block h-4 w-4 rounded-full bg-white shadow transition ${
          activo ? 'translate-x-[18px]' : 'translate-x-0.5'
        }`}
      />
    </button>
  );
}

// ===================================================================== //
// La tabla por categorías
// ===================================================================== //
export function PanelPermisos({
  soySupervisor,
  onAviso,
  onEditarCuenta,
  revision,
}: {
  soySupervisor: boolean;
  onAviso: (tipo: 'ok' | 'error', texto: string) => void;
  /** Abrir lo propio de una cuenta (la ventana vive en la página). */
  onEditarCuenta: (usuario: string) => void;
  /** Cambia cuando otra parte de la página tocó los permisos: se relee. */
  revision: number;
}) {
  const [doc, setDoc] = useState<DocumentoPermisos | null>(null);
  const [error, setError] = useState('');
  const [guardando, setGuardando] = useState('');
  const [eligiendo, setEligiendo] = useState<string | null>(null);

  const cargar = useCallback(() => {
    leerPermisos()
      .then((d) => {
        setDoc(d);
        setError('');
      })
      .catch((e) => setError(mensaje(e)));
  }, []);
  useEffect(cargar, [cargar, revision]);

  // Otro Supervisor, en otro equipo, puede estar cambiándolos a la vez.
  useEffect(() => {
    const alAviso = (ev: Event) => {
      const m = (ev as CustomEvent).detail;
      if (m?.type === 'config.updated' && m.recurso === 'permisos') cargar();
    };
    window.addEventListener('hmi:ws', alAviso);
    return () => window.removeEventListener('hmi:ws', alAviso);
  }, [cargar]);

  const cambiar = async (categoria: string, clave: string, valor: boolean) => {
    if (!doc) return;
    setGuardando(`${categoria}|${clave}`);
    try {
      const acciones = { ...doc.categorias[categoria].acciones, [clave]: valor };
      setDoc(await fijarPermisosDeCategoria(categoria, { acciones }));
    } catch (e) {
      onAviso('error', mensaje(e));
    } finally {
      setGuardando('');
    }
  };

  const restablecer = async () => {
    if (
      !window.confirm(
        'Se borra todo lo configurado: los permisos de cada categoría, los de cada cuenta y los widgets ocultos o bloqueados. ¿Volver a los permisos de fábrica?'
      )
    ) {
      return;
    }
    try {
      setDoc(await restablecerPermisos());
      onAviso('ok', 'Permisos del runtime restablecidos a los de fábrica.');
    } catch (e) {
      onAviso('error', mensaje(e));
    }
  };

  if (error) {
    return (
      <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-200">
        No se pudieron leer los permisos: {error}
      </div>
    );
  }
  if (!doc) {
    return (
      <div className="flex items-center gap-2 py-10 text-xs text-slate-400">
        <Loader2Icon className="h-4 w-4 animate-spin" /> Cargando permisos…
      </div>
    );
  }

  const roles = doc.roles;
  const grupos = porGrupo(doc.catalogo);
  const cuentas = Object.entries(doc.cuentas).sort((a, b) => a[0].localeCompare(b[0]));
  const algoCambiado =
    cuentas.length > 0 ||
    roles.some((r) => {
      const c = doc.categorias[r];
      return (
        Object.keys(c.widgets).length > 0 ||
        doc.catalogo.some((a) => c.acciones[a.clave] !== c.de_fabrica[a.clave])
      );
    });

  return (
    <div className="space-y-5">
      <div className="flex items-start gap-2.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2.5 text-xs text-slate-500 dark:border-navy-slate dark:bg-navy-soft dark:text-slate-400">
        <ShieldCheckIcon className="mt-px h-4 w-4 shrink-0 text-siemens" />
        <p className="leading-relaxed">
          Qué puede hacer cada categoría <strong>al operar las pantallas</strong>.
          Cada interruptor vale para todos los widgets de ese tipo, en todos los
          proyectos: no hay que tocar ningún widget. Se guarda al moverlo y se
          aplica al instante, también a quien ya está dentro.
          {!soySupervisor && ' Estás en modo consulta: solo un Supervisor puede cambiarlos.'}
        </p>
      </div>

      {/* ------------------------------------------------- la tabla --- */}
      <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white dark:border-navy-slate dark:bg-navy-soft">
        <table className="w-full min-w-[720px] text-xs" data-tabla="permisos">
          <thead>
            <tr className="border-b border-slate-200 text-left dark:border-navy-slate">
              <th className="px-4 py-2.5 font-semibold text-slate-500 dark:text-slate-400">
                En el runtime puede…
              </th>
              {roles.map((r) => (
                <th
                  key={r}
                  className="w-[130px] px-3 py-2.5 text-center font-semibold text-navy dark:text-slate-100"
                >
                  {r}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {grupos.map((g) => (
              <React.Fragment key={g.grupo}>
                <tr className="bg-slate-50 dark:bg-navy/60">
                  <td
                    colSpan={roles.length + 1}
                    className="px-4 py-1.5 text-[10px] font-bold uppercase tracking-wide text-slate-400"
                  >
                    {g.grupo}
                  </td>
                </tr>
                {g.acciones.map((a) => (
                  <tr
                    key={a.clave}
                    data-accion={a.clave}
                    className="border-t border-slate-100 dark:border-navy-slate/60"
                  >
                    <td className="px-4 py-2.5">
                      <p className="font-semibold text-navy dark:text-slate-100">{a.nombre}</p>
                      <p className="mt-0.5 text-[11px] leading-snug text-slate-400">{a.detalle}</p>
                    </td>
                    {roles.map((r) => {
                      const c = doc.categorias[r];
                      const vale = !!c.acciones[a.clave];
                      const cambiado = vale !== c.de_fabrica[a.clave];
                      return (
                        <td key={r} className="px-3 py-2.5 text-center" data-categoria={r}>
                          {c.fija ? (
                            <span
                              title="El Supervisor lo puede todo, siempre"
                              className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-siemens/10 text-siemens"
                            >
                              <CheckIcon className="h-3.5 w-3.5" />
                            </span>
                          ) : (
                            <span className="inline-flex items-center gap-1.5">
                              {guardando === `${r}|${a.clave}` ? (
                                <Loader2Icon className="h-4 w-4 animate-spin text-slate-400" />
                              ) : (
                                <Interruptor
                                  activo={vale}
                                  deshabilitado={!soySupervisor || guardando !== ''}
                                  titulo={`${a.nombre} · ${r}: ${vale ? 'sí' : 'no'}${
                                    cambiado ? ' (cambiado; de fábrica es ' + (vale ? 'no' : 'sí') + ')' : ''
                                  }`}
                                  onCambio={(v) => void cambiar(r, a.clave, v)}
                                />
                              )}
                              {/* El punto dice «esto no es lo de fábrica». */}
                              <span
                                className={`h-1.5 w-1.5 rounded-full ${
                                  cambiado ? 'bg-state-warn' : 'bg-transparent'
                                }`}
                              />
                            </span>
                          )}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </React.Fragment>
            ))}

            {/* --------------------------------- widgets concretos --- */}
            <tr className="bg-slate-50 dark:bg-navy/60">
              <td
                colSpan={roles.length + 1}
                className="px-4 py-1.5 text-[10px] font-bold uppercase tracking-wide text-slate-400"
              >
                Widgets concretos
              </td>
            </tr>
            <tr className="border-t border-slate-100 dark:border-navy-slate/60" data-accion="widgets">
              <td className="px-4 py-2.5">
                <p className="font-semibold text-navy dark:text-slate-100">
                  Ocultar o bloquear widgets determinados
                </p>
                <p className="mt-0.5 text-[11px] leading-snug text-slate-400">
                  Se eligen sobre la propia pantalla. Oculto: no se dibuja.
                  Bloqueado: se ve, pero no se puede operar.
                </p>
              </td>
              {roles.map((r) => {
                const c = doc.categorias[r];
                const resumen = resumenDeWidgets(c.widgets);
                return (
                  <td key={r} className="px-3 py-2.5 text-center align-top" data-categoria={r}>
                    {c.fija ? (
                      <span className="text-[11px] text-slate-400">Los ve todos</span>
                    ) : (
                      <div className="flex flex-col items-center gap-1">
                        <button
                          type="button"
                          onClick={() => setEligiendo(r)}
                          className="flex items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1 text-[11.5px] font-semibold text-slate-600 transition hover:border-siemens hover:text-siemens dark:border-navy-slate dark:text-slate-300"
                        >
                          <LayoutGridIcon className="h-3.5 w-3.5" />
                          {soySupervisor ? 'Elegir…' : 'Ver…'}
                        </button>
                        <span className="text-[10.5px] leading-tight text-slate-400">
                          {resumen || 'Ninguno'}
                        </span>
                      </div>
                    )}
                  </td>
                );
              })}
            </tr>
          </tbody>
        </table>
      </div>

      {/* ------------------------------------ cuentas con algo propio --- */}
      <div className="rounded-xl border border-slate-200 bg-white dark:border-navy-slate dark:bg-navy-soft">
        <div className="border-b border-slate-200 px-4 py-2.5 dark:border-navy-slate">
          <p className="text-xs font-bold text-navy dark:text-slate-100">
            Cuentas con permisos propios
          </p>
          <p className="mt-0.5 text-[11px] text-slate-400">
            A una persona se le puede dar o quitar algo por encima de su
            categoría. Se hace desde el escudo de su fila, en la pestaña Cuentas.
          </p>
        </div>
        {cuentas.length === 0 ? (
          <p className="px-4 py-3 text-xs text-slate-400">
            Ninguna: todas las cuentas tienen exactamente lo de su categoría.
          </p>
        ) : (
          <ul>
            {cuentas.map(([usuario, d]) => {
              const dadas = doc.catalogo.filter((a) => d.acciones[a.clave] === true);
              const quitadas = doc.catalogo.filter((a) => d.acciones[a.clave] === false);
              const widgets = resumenDeWidgets(d.widgets);
              return (
                <li
                  key={usuario}
                  data-cuenta={usuario}
                  className="flex items-center gap-3 border-t border-slate-100 px-4 py-2 text-xs first:border-t-0 dark:border-navy-slate/60"
                >
                  <span className="w-40 shrink-0 truncate font-semibold text-navy dark:text-slate-100">
                    {usuario}
                  </span>
                  <span className="min-w-0 flex-1 text-[11.5px] leading-snug text-slate-500 dark:text-slate-400">
                    {dadas.length > 0 && (
                      <span>
                        <strong className="text-state-ok">Puede</strong>{' '}
                        {dadas.map((a) => a.nombre.toLowerCase()).join(', ')}.{' '}
                      </span>
                    )}
                    {quitadas.length > 0 && (
                      <span>
                        <strong className="text-state-error">No puede</strong>{' '}
                        {quitadas.map((a) => a.nombre.toLowerCase()).join(', ')}.{' '}
                      </span>
                    )}
                    {widgets && <span>Widgets: {widgets}.</span>}
                  </span>
                  <button
                    type="button"
                    onClick={() => onEditarCuenta(usuario)}
                    title={soySupervisor ? 'Cambiar' : 'Ver'}
                    className="flex h-7 w-7 items-center justify-center rounded-lg text-slate-400 transition hover:bg-slate-100 hover:text-navy dark:hover:bg-navy-slate/40 dark:hover:text-slate-100"
                  >
                    <PencilIcon className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    disabled={!soySupervisor}
                    onClick={async () => {
                      try {
                        setDoc(await quitarPermisosDeCuenta(usuario));
                        onAviso('ok', `${usuario} vuelve a tener lo de su categoría.`);
                      } catch (e) {
                        onAviso('error', mensaje(e));
                      }
                    }}
                    title={
                      soySupervisor
                        ? 'Quitar lo propio: vuelve a lo de su categoría'
                        : 'Solo un Supervisor puede cambiarlo'
                    }
                    className="flex h-7 w-7 items-center justify-center rounded-lg text-slate-400 transition hover:bg-state-error/10 hover:text-state-error disabled:cursor-not-allowed disabled:opacity-30"
                  >
                    <Trash2Icon className="h-3.5 w-3.5" />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {soySupervisor && algoCambiado && (
        <button
          type="button"
          onClick={() => void restablecer()}
          className="flex items-center gap-1.5 text-[11.5px] font-semibold text-slate-400 underline-offset-2 transition hover:text-state-error hover:underline"
        >
          <RotateCcwIcon className="h-3.5 w-3.5" />
          Volver a los permisos de fábrica
        </button>
      )}

      {eligiendo && (
        <SelectorWidgets
          paraQuien={`la categoría ${eligiendo}`}
          valor={doc.categorias[eligiendo].widgets}
          soloLectura={!soySupervisor}
          onCerrar={() => setEligiendo(null)}
          onGuardar={async (widgets: WidgetsRestringidos) => {
            setDoc(await fijarPermisosDeCategoria(eligiendo, { widgets }));
            onAviso('ok', `Widgets de la categoría ${eligiendo} guardados.`);
          }}
        />
      )}
    </div>
  );
}

// ===================================================================== //
// Lo propio de UNA cuenta
// ===================================================================== //
type Tres = 'categoria' | 'si' | 'no';

function TresEstados({
  valor,
  deCategoria,
  onCambio,
  deshabilitado,
}: {
  valor: Tres;
  /**
   * Lo que le toca por su categoría: lo que significa «Según categoría».
   * `undefined` = no se sabe cuál es su categoría (no se dice ni sí ni no).
   */
  deCategoria?: boolean;
  onCambio: (v: Tres) => void;
  deshabilitado?: boolean;
}) {
  const opciones: { id: Tres; texto: string; activo: string }[] = [
    {
      id: 'categoria',
      texto:
        deCategoria === undefined
          ? 'Según categoría'
          : `Según categoría (${deCategoria ? 'sí' : 'no'})`,
      activo: 'bg-slate-600 text-white',
    },
    { id: 'si', texto: 'Sí', activo: 'bg-state-ok text-white' },
    { id: 'no', texto: 'No', activo: 'bg-state-error text-white' },
  ];
  return (
    <div className="inline-flex shrink-0 overflow-hidden rounded-lg border border-slate-200 dark:border-navy-slate">
      {opciones.map((o) => (
        <button
          key={o.id}
          type="button"
          disabled={deshabilitado}
          aria-pressed={valor === o.id}
          data-opcion={o.id}
          onClick={() => onCambio(o.id)}
          className={`px-2.5 py-1 text-[11px] font-semibold transition disabled:cursor-not-allowed disabled:opacity-60 ${
            valor === o.id
              ? o.activo
              : 'bg-white text-slate-500 hover:bg-slate-50 dark:bg-navy dark:text-slate-400'
          }`}
        >
          {o.texto}
        </button>
      ))}
    </div>
  );
}

export function PermisosDeCuenta({
  usuario,
  categoria,
  soySupervisor,
  onCerrar,
  onCambio,
  onAviso,
}: {
  usuario: string;
  /** Su categoría, si se conoce (desde la lista de cuentas sí). */
  categoria?: Rol;
  soySupervisor: boolean;
  onCerrar: () => void;
  /** Se guardó algo: quien tenga la tabla abierta debe releerla. */
  onCambio: () => void;
  onAviso: (tipo: 'ok' | 'error', texto: string) => void;
}) {
  const [doc, setDoc] = useState<DocumentoPermisos | null>(null);
  const [error, setError] = useState('');
  const [guardando, setGuardando] = useState(false);
  const [eligiendo, setEligiendo] = useState(false);
  const cuenta = usuario.trim().toLowerCase();

  useEffect(() => {
    leerPermisos()
      .then(setDoc)
      .catch((e) => setError(mensaje(e)));
  }, []);

  useEffect(() => {
    const alPulsar = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !eligiendo) onCerrar();
    };
    window.addEventListener('keydown', alPulsar);
    return () => window.removeEventListener('keydown', alPulsar);
  }, [onCerrar, eligiendo]);

  const esSupervisor = categoria === 'Supervisor';
  const propio = doc?.cuentas[cuenta] ?? { acciones: {}, widgets: {} };
  const deSuCategoria = categoria && doc ? doc.categorias[categoria] : undefined;

  const cambiar = async (clave: string, v: Tres) => {
    if (!doc) return;
    setGuardando(true);
    try {
      const acciones = { ...propio.acciones };
      if (v === 'categoria') delete acciones[clave];
      else acciones[clave] = v === 'si';
      setDoc(await fijarPermisosDeCuenta(cuenta, { acciones }));
      onCambio();
    } catch (e) {
      onAviso('error', mensaje(e));
    } finally {
      setGuardando(false);
    }
  };

  const grupos = doc ? porGrupo(doc.catalogo) : [];
  const resumenWidgets = resumenDeWidgets(propio.widgets);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        onClick={onCerrar}
        className="absolute inset-0 bg-navy/50 backdrop-blur-sm"
      />
      <motion.div
        initial={{ opacity: 0, y: 12, scale: 0.98 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        exit={{ opacity: 0, y: 12, scale: 0.98 }}
        role="dialog"
        aria-modal="true"
        aria-label={`Permisos en el runtime de ${usuario}`}
        className="relative z-10 flex max-h-[90vh] w-full max-w-xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl dark:border-navy-slate dark:bg-navy-soft"
      >
        <header className="flex shrink-0 items-start justify-between gap-3 border-b border-slate-200 px-5 py-3 dark:border-navy-slate">
          <div className="min-w-0">
            <p className="truncate text-sm font-bold text-navy dark:text-slate-100">
              Permisos en el runtime · {usuario}
            </p>
            <p className="mt-0.5 text-[11.5px] leading-relaxed text-slate-500 dark:text-slate-400">
              {categoria ? `Categoría: ${categoria}. ` : ''}
              Lo que se marque aquí vale para esta cuenta por encima de lo que
              diga su categoría. Se guarda al pulsar.
            </p>
          </div>
          <button
            type="button"
            onClick={onCerrar}
            aria-label="Cerrar"
            className="rounded-lg p-1.5 text-slate-400 transition hover:bg-slate-100 hover:text-navy dark:hover:bg-navy-slate/50 dark:hover:text-slate-100"
          >
            <XIcon className="h-4 w-4" />
          </button>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-3">
          {error && (
            <p className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-500/25 dark:bg-red-500/10 dark:text-red-200">
              {error}
            </p>
          )}
          {!doc && !error && (
            <p className="flex items-center gap-2 py-6 text-xs text-slate-400">
              <Loader2Icon className="h-4 w-4 animate-spin" /> Cargando…
            </p>
          )}
          {doc && esSupervisor && (
            <p className="flex items-start gap-2 rounded-lg bg-siemens/10 px-3 py-2.5 text-xs leading-relaxed text-siemens-600 dark:text-siemens-300">
              <ShieldCheckIcon className="mt-px h-4 w-4 shrink-0" />
              Esta cuenta es Supervisor: lo puede todo y ve todos los widgets.
              No hay nada que darle ni que quitarle.
            </p>
          )}
          {doc && !esSupervisor && (
            <>
              {grupos.map((g) => (
                <div key={g.grupo} className="mb-3">
                  <p className="mb-1 text-[10px] font-bold uppercase tracking-wide text-slate-400">
                    {g.grupo}
                  </p>
                  <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200 dark:divide-navy-slate/60 dark:border-navy-slate">
                    {g.acciones.map((a) => {
                      const mio = propio.acciones[a.clave];
                      const valor: Tres = mio === undefined ? 'categoria' : mio ? 'si' : 'no';
                      return (
                        <li
                          key={a.clave}
                          data-accion={a.clave}
                          className="flex items-center justify-between gap-3 px-3 py-2"
                        >
                          <div className="min-w-0">
                            <p className="text-xs font-semibold text-navy dark:text-slate-100">
                              {a.nombre}
                            </p>
                            <p className="text-[10.5px] leading-snug text-slate-400">{a.detalle}</p>
                          </div>
                          <TresEstados
                            valor={valor}
                            deCategoria={deSuCategoria?.acciones[a.clave]}
                            deshabilitado={!soySupervisor || guardando}
                            onCambio={(v) => void cambiar(a.clave, v)}
                          />
                        </li>
                      );
                    })}
                  </ul>
                </div>
              ))}

              <p className="mb-1 text-[10px] font-bold uppercase tracking-wide text-slate-400">
                Widgets concretos
              </p>
              <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 dark:border-navy-slate">
                <div className="min-w-0 text-xs">
                  <p className="font-semibold text-navy dark:text-slate-100">
                    Ocultos, bloqueados o liberados solo para esta cuenta
                  </p>
                  <p className="text-[10.5px] leading-snug text-slate-400">
                    {resumenWidgets || 'Ninguno propio'}
                    {deSuCategoria && resumenDeWidgets(deSuCategoria.widgets)
                      ? ` · por su categoría: ${resumenDeWidgets(deSuCategoria.widgets)}`
                      : ''}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setEligiendo(true)}
                  className="flex shrink-0 items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1 text-[11.5px] font-semibold text-slate-600 transition hover:border-siemens hover:text-siemens dark:border-navy-slate dark:text-slate-300"
                >
                  <LayoutGridIcon className="h-3.5 w-3.5" />
                  {soySupervisor ? 'Elegir…' : 'Ver…'}
                </button>
              </div>
            </>
          )}
        </div>

        <footer className="flex shrink-0 items-center justify-between gap-2 border-t border-slate-200 px-5 py-3 dark:border-navy-slate">
          {doc && !esSupervisor && soySupervisor && doc.cuentas[cuenta] ? (
            <button
              type="button"
              onClick={async () => {
                try {
                  setDoc(await quitarPermisosDeCuenta(cuenta));
                  onCambio();
                  onAviso('ok', `${usuario} vuelve a tener lo de su categoría.`);
                } catch (e) {
                  onAviso('error', mensaje(e));
                }
              }}
              className="flex items-center gap-1.5 text-[11.5px] font-semibold text-slate-400 underline-offset-2 transition hover:text-state-error hover:underline"
            >
              <MinusIcon className="h-3.5 w-3.5" />
              Quitar todo lo propio
            </button>
          ) : (
            <span />
          )}
          <button
            type="button"
            onClick={onCerrar}
            className="rounded-lg bg-siemens px-4 py-2 text-xs font-semibold text-white transition hover:brightness-110"
          >
            Hecho
          </button>
        </footer>
      </motion.div>

      {eligiendo && doc && (
        <SelectorWidgets
          paraQuien={`la cuenta ${usuario}`}
          valor={propio.widgets}
          deCuenta
          heredado={deSuCategoria?.widgets}
          soloLectura={!soySupervisor}
          onCerrar={() => setEligiendo(false)}
          onGuardar={async (widgets: WidgetsRestringidos) => {
            setDoc(await fijarPermisosDeCuenta(cuenta, { widgets }));
            onCambio();
            onAviso('ok', `Widgets de ${usuario} guardados.`);
          }}
        />
      )}
    </div>
  );
}
