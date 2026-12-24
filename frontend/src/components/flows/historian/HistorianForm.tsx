import React, { useCallback, useDeferredValue, useEffect, useMemo, useState } from 'react';
import {
  RefreshCwIcon,
  SearchIcon,
  AlertTriangleIcon,
  Loader2Icon,
  PencilIcon,
  ListChecksIcon,
} from 'lucide-react';
import { FlowNodeData, TABLA_HISTORICO_POR_DEFECTO } from '../types';
import {
  ConexionRemota,
  PlcRemoto,
  TagRemoto,
  cargarConexiones,
  cargarPlcs,
  cargarTags,
  claveTag,
} from '../api';
import { etiquetaVendor } from '../../../models/plc';
import {
  clavesDeTexto,
  crearIndiceClaves,
  revisarClaves,
  type RevisionClaves,
} from '../../../utils/claves';

interface Props {
  config: Record<string, any>;
  connectionNodes: FlowNodeData[];
  onChange: (patch: Record<string, any>) => void;
}

type ModoTags = 'todos' | 'seleccion';

/** Casillas de tag que se pintan como mucho en la lista (el filtro da el resto). */
const MAX_FILAS_LISTA = 300;
/** Avisos de tag con problema que se listan como mucho. */
const MAX_AVISOS = 50;

/** Una conexión ofrecible en el select, venga de donde venga. */
interface OpcionConexion {
  db_id: string;
  etiqueta: string;
  /** `true` en el servidor, `false` solo dibujada, `null` no se sabe. */
  conectado: boolean | null;
  origen: 'servidor' | 'lienzo' | 'desconocida';
  error?: string;
}

/**
 * Cuántas filas al día va a generar el grupo en modo muestreo, para que el
 * volumen se vea ANTES de guardar: 45 tags cada segundo son casi cuatro
 * millones de filas diarias, y eso hay que saberlo al elegir el periodo.
 */
function ritmo(config: Record<string, any>): string {
  const periodo = Math.max(100, parseInt(config.periodo_ms) || 1000);
  const tags = config.modo_tags === 'seleccion' ? (config.tags || []).length : 0;
  const porDia = Math.round((86_400_000 / periodo) * Math.max(tags, 1));
  const texto = porDia >= 1_000_000
    ? `${(porDia / 1_000_000).toFixed(1)} M`
    : porDia.toLocaleString('es');
  return tags > 0
    ? `~${texto} filas/día con ${tags} tag(s).`
    : `~${texto} filas/día POR TAG (modo «todos»: multiplica por los que haya).`;
}

export function HistorianForm({ config, connectionNodes, onChange }: Props) {
  // Modo de selección de tags. Los nodos creados antes de esta pantalla no
  // tienen `modo_tags`, así que se deduce: si traían tags, era una selección.
  const modo: ModoTags =
    config.modo_tags ?? ((config.tags || []).length > 0 ? 'seleccion' : 'todos');

  const seleccion: string[] = Array.isArray(config.tags) ? config.tags : [];
  const seleccionSet = useMemo(() => new Set(seleccion), [seleccion]);

  // ── Conexiones reales (GET /db) ───────────────────────────────
  const [conexiones, setConexiones] = useState<ConexionRemota[]>([]);
  const [cargandoConex, setCargandoConex] = useState(false);
  const [errorConex, setErrorConex] = useState('');

  const recargarConexiones = useCallback(async () => {
    setCargandoConex(true);
    setErrorConex('');
    try {
      setConexiones(await cargarConexiones());
    } catch (err: any) {
      setErrorConex(err?.message || 'No se pudieron cargar las conexiones.');
      setConexiones([]);
    } finally {
      setCargandoConex(false);
    }
  }, []);

  useEffect(() => { recargarConexiones(); }, [recargarConexiones]);

  /**
   * Fusiona tres orígenes, en este orden de prioridad:
   *   1. Lo que el backend tiene guardado (`GET /db`) — la verdad.
   *   2. Nodos Conexión del lienzo con `db_id` puesto pero aún sin Guardar.
   *      Sin esto se rompe el flujo natural: dibujas la conexión, dibujas el
   *      historian, y quieres elegirla ANTES de guardar la primera.
   *   3. El `db_id` que ya tenía el nodo, si no aparece en ninguno de los dos.
   *      Si no se añadiera, el <select> se vería vacío y parecería que se
   *      borró solo.
   *
   * Los nodos del lienzo SIN `db_id` se descartan a propósito: antes se
   * ofrecían con `value={n.id}`, que mandaba el id interno del nodo
   * (`connection_1787…`) al backend y siempre fallaba.
   */
  const opciones = useMemo<OpcionConexion[]>(() => {
    const mapa = new Map<string, OpcionConexion>();

    for (const c of conexiones) {
      mapa.set(c.db_id, {
        db_id: c.db_id,
        etiqueta: `${c.db_id}${c.nombre && c.nombre !== c.db_id ? ` · ${c.nombre}` : ''} (${c.motor})`,
        conectado: c.conectado,
        origen: 'servidor',
        error: c.ultimo_error,
      });
    }

    for (const n of connectionNodes) {
      const id = (n.config?.db_id || '').trim();
      if (!id || mapa.has(id)) continue;
      mapa.set(id, {
        db_id: id,
        etiqueta: `${id} (${n.config?.motor || '?'})`,
        conectado: null,
        origen: 'lienzo',
      });
    }

    const actual = (config.db_id || '').trim();
    if (actual && !mapa.has(actual)) {
      mapa.set(actual, {
        db_id: actual, etiqueta: actual, conectado: null, origen: 'desconocida',
      });
    }

    return Array.from(mapa.values());
  }, [conexiones, connectionNodes, config.db_id]);

  const delServidor = opciones.filter((o) => o.origen === 'servidor');
  const delLienzo = opciones.filter((o) => o.origen === 'lienzo');
  const desconocidas = opciones.filter((o) => o.origen === 'desconocida');
  const conexionActual = opciones.find((o) => o.db_id === (config.db_id || '').trim());

  // ── Tags disponibles (GET /tags) ──────────────────────────────
  const [disponibles, setDisponibles] = useState<TagRemoto[]>([]);
  const [cargando, setCargando] = useState(false);
  const [errorTags, setErrorTags] = useState('');
  const [yaCargado, setYaCargado] = useState(false);
  const [filtro, setFiltro] = useState('');
  const [manual, setManual] = useState(false);
  // Lo que hay ESCRITO en la caja manual, mientras se escribe. La lista de
  // claves se saca de aquí quitando las líneas en blanco; si la caja mostrara
  // esa lista ya limpia, el salto de línea recién tecleado desaparecería en
  // la misma pulsación y no habría forma de empezar otra línea con Enter
  // (solo se podía pegar, que es justo por donde entran los espacios raros).
  const [textoManual, setTextoManual] = useState<string | null>(null);
  // El filtro se aplica con prioridad baja: con miles de tags, rehacer la
  // lista en cada tecla dejaba el cuadro de texto a trompicones.
  const filtroDiferido = useDeferredValue(filtro);

  // Quién es cada PLC, para poder poner la MARCA en la cabecera de su grupo.
  //
  // `GET /tags` dice de qué `plc_id` es cada tag pero no de qué marca, así
  // que la ficha se pide aparte. Va en la MISMA función que los tags —y con
  // `Promise.all`— para que sea un solo viaje de ida y vuelta: pedirlas en
  // serie dejaría la cabecera cambiando de texto un instante después de
  // pintarse la lista, que se ve como un parpadeo sin motivo.
  //
  // Si `/health` falla, `cargarPlcs()` devuelve `{}` y las cabeceras quedan
  // como estaban: con el id a secas. No poder leer la marca no puede impedir
  // elegir los tags.
  const [fichasPlc, setFichasPlc] = useState<Record<string, PlcRemoto>>({});

  const recargar = useCallback(async () => {
    setCargando(true);
    setErrorTags('');
    try {
      const [tags, fichas] = await Promise.all([cargarTags(), cargarPlcs()]);
      setFichasPlc(fichas);
      setDisponibles(tags);
    } catch (err: any) {
      setErrorTags(err?.message || 'No se pudieron cargar los tags.');
      setDisponibles([]);
    } finally {
      setCargando(false);
      setYaCargado(true);
    }
  }, []);

  // Se cargan al entrar en modo selección, una sola vez (el botón recarga).
  useEffect(() => {
    if (modo === 'seleccion' && !yaCargado && !cargando) recargar();
  }, [modo, yaCargado, cargando, recargar]);

  const cambiarModo = (nuevo: ModoTags) => {
    // La selección NO se borra al pasar a "todos": si el usuario vuelve,
    // encuentra sus tags como los dejó. Lo que se manda al backend lo decide
    // `modo_tags` en FlowConfigPanel.
    onChange({ modo_tags: nuevo });
  };

  const alternarTag = (clave: string) => {
    const nueva = seleccionSet.has(clave)
      ? seleccion.filter((c) => c !== clave)
      : [...seleccion, clave];
    setTextoManual(null);
    onChange({ tags: nueva });
  };

  /** Cambia claves mal escritas por la que el PLC publica de verdad. */
  const corregir = (cambios: { configurada: string; real: string }[]) => {
    const mapa = new Map(cambios.map((c) => [c.configurada, c.real]));
    const nueva: string[] = [];
    const vistas = new Set<string>();
    for (const c of seleccion) {
      const real = mapa.get(c) ?? c;
      if (vistas.has(real)) continue; // ya estaba también bien escrita
      vistas.add(real);
      nueva.push(real);
    }
    setTextoManual(null);
    onChange({ tags: nueva });
  };

  // ── Agrupación por PLC + filtro ───────────────────────────────
  const grupos = useMemo(() => {
    const texto = filtroDiferido.trim().toLowerCase();
    const porPlc = new Map<string, TagRemoto[]>();
    for (const t of disponibles) {
      if (texto && !`${t.plc} ${t.tag}`.toLowerCase().includes(texto)) continue;
      const lista = porPlc.get(t.plc);
      if (lista) lista.push(t);
      else porPlc.set(t.plc, [t]);
    }
    return Array.from(porPlc.entries());
  }, [disponibles, filtroDiferido]);

  // Con un programa de miles de variables, pintar una casilla por tag (8.000
  // filas) dejaba el panel entero lento. Se pintan las primeras de cada PLC
  // y el resto se alcanza con el filtro; «todos» sigue marcando el PLC
  // entero, se vean o no.
  const filasPorPlc = Math.max(
    20, Math.floor(MAX_FILAS_LISTA / Math.max(1, grupos.length)),
  );

  // Tags elegidos que no coinciden TAL CUAL con ninguno del catálogo. Se
  // separan en dos, porque no son el mismo problema:
  //   · corregibles: existen, pero escritos distinto (un espacio de más, un
  //     espacio duro pegado desde otra aplicación, otras mayúsculas, las
  //     comillas de TIA Portal). El servidor los guarda igual, con el nombre
  //     real; aquí se ofrece dejarlos bien escritos;
  //   · huérfanas: no hay ningún tag así. De esas no se guarda nada.
  const revision = useMemo((): RevisionClaves => {
    if (!yaCargado || disponibles.length === 0) {
      return { corregibles: [], huerfanas: [] };
    }
    return revisarClaves(seleccion, crearIndiceClaves(disponibles.map(claveTag)));
  }, [seleccion, disponibles, yaCargado]);

  const seleccionarGrupo = (tags: TagRemoto[], marcar: boolean) => {
    const claves = new Set(tags.map(claveTag));
    const nueva = marcar
      ? Array.from(new Set([...seleccion, ...claves]))
      : seleccion.filter((c) => !claves.has(c));
    setTextoManual(null);
    onChange({ tags: nueva });
  };

  return (
    <div className="space-y-3">
      {/* grupo_id */}
      <Field label="ID Grupo" required>
        <input
          type="text"
          value={config.grupo_id || ''}
          onChange={(e) => onChange({ grupo_id: e.target.value })}
          placeholder="ej: proceso"
          className="input-field"
        />
      </Field>

      {/* db_id — conexiones reales del backend + las dibujadas en el lienzo */}
      <Field label="Conexión BD" required>
        <div className="flex items-center gap-1.5">
          {opciones.length > 0 ? (
            <select
              value={config.db_id || ''}
              onChange={(e) => onChange({ db_id: e.target.value })}
              className="input-field flex-1"
            >
              <option value="">— Seleccionar —</option>
              {delServidor.length > 0 && (
                <optgroup label="En el servidor">
                  {delServidor.map((o) => (
                    <option key={o.db_id} value={o.db_id}>{o.etiqueta}</option>
                  ))}
                </optgroup>
              )}
              {delLienzo.length > 0 && (
                <optgroup label="En el lienzo (sin guardar)">
                  {delLienzo.map((o) => (
                    <option key={o.db_id} value={o.db_id}>{o.etiqueta}</option>
                  ))}
                </optgroup>
              )}
              {desconocidas.length > 0 && (
                <optgroup label="No está en el servidor">
                  {desconocidas.map((o) => (
                    <option key={o.db_id} value={o.db_id}>{o.etiqueta}</option>
                  ))}
                </optgroup>
              )}
            </select>
          ) : (
            <input
              type="text"
              value={config.db_id || ''}
              onChange={(e) => onChange({ db_id: e.target.value })}
              placeholder="ID de conexión (POST /db)"
              className="input-field flex-1"
            />
          )}
          <button
            type="button"
            onClick={recargarConexiones}
            disabled={cargandoConex}
            title="Recargar desde GET /db"
            className="shrink-0 rounded-md p-1.5 text-slate-400 transition hover:bg-slate-100 hover:text-siemens disabled:opacity-40 dark:hover:bg-navy-slate/40"
          >
            {cargandoConex
              ? <Loader2Icon className="h-3.5 w-3.5 animate-spin" />
              : <RefreshCwIcon className="h-3.5 w-3.5" />}
          </button>
        </div>

        {/* Estado de la conexión elegida */}
        {conexionActual && (
          <div className="mt-1 flex items-start gap-1.5 text-[10px]">
            <span
              className={`mt-1 h-1.5 w-1.5 shrink-0 rounded-full ${
                conexionActual.conectado === true
                  ? 'bg-green-500'
                  : conexionActual.conectado === false
                  ? 'bg-red-500'
                  : 'bg-slate-300 dark:bg-slate-600'
              }`}
            />
            <span className="min-w-0 break-words text-slate-500 dark:text-slate-400">
              {conexionActual.origen === 'lienzo' && 'Dibujada en el lienzo, todavía no guardada en el servidor.'}
              {conexionActual.origen === 'desconocida' && 'El servidor no conoce este db_id — el historizador lo rechazará.'}
              {conexionActual.origen === 'servidor' && (
                conexionActual.conectado ? 'Conectada.' : 'Guardada, pero el pool no está abierto.'
              )}
            </span>
          </div>
        )}

        {conexionActual?.error && (
          <p className="mt-1 break-words text-[10px] text-red-500">
            {conexionActual.error}
          </p>
        )}

        {errorConex && (
          <p className="mt-1 break-words text-[10px] text-amber-500">
            No se pudo leer GET /db ({errorConex}). Se muestran solo las del lienzo.
          </p>
        )}
      </Field>

      {/* ── Tags: dos modos ───────────────────────────────────── */}
      <Field label="Tags a historizar">
        <div className="grid grid-cols-2 gap-1">
          <button
            type="button"
            onClick={() => cambiarModo('todos')}
            className={`rounded-md px-2 py-1.5 text-[11px] font-medium transition ${
              modo === 'todos'
                ? 'bg-siemens text-white'
                : 'bg-slate-100 text-slate-600 hover:bg-slate-200 dark:bg-navy-slate/40 dark:text-slate-400 dark:hover:bg-navy-slate/60'
            }`}
          >
            Todos los tags
          </button>
          <button
            type="button"
            onClick={() => cambiarModo('seleccion')}
            className={`rounded-md px-2 py-1.5 text-[11px] font-medium transition ${
              modo === 'seleccion'
                ? 'bg-siemens text-white'
                : 'bg-slate-100 text-slate-600 hover:bg-slate-200 dark:bg-navy-slate/40 dark:text-slate-400 dark:hover:bg-navy-slate/60'
            }`}
          >
            Seleccionar
          </button>
        </div>
      </Field>

      {/* ── Modo TODOS ────────────────────────────────────────── */}
      {modo === 'todos' && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 dark:border-amber-500/20 dark:bg-amber-500/5">
          <div className="flex gap-2">
            <AlertTriangleIcon className="mt-px h-3.5 w-3.5 shrink-0 text-amber-500" />
            <div className="min-w-0 space-y-1 text-[11px] text-amber-700 dark:text-amber-400">
              <p className="font-semibold">Se guardará cada cambio de todos los tags.</p>
              <p>
                Se envía <code className="font-mono">tags: []</code>, que para el
                backend significa <b>todos los tags de todos los PLCs</b> —
                incluidos los PLCs que agregues después.
              </p>
              <p>
                Un tag que cambia cada 100 ms genera ~864.000 filas al día. Si el
                volumen se dispara, usa banda muerta o intervalo mínimo abajo.
              </p>
            </div>
          </div>
        </div>
      )}

      {/* ── Modo SELECCIÓN ────────────────────────────────────── */}
      {modo === 'seleccion' && (
        <div className="space-y-2">
          {/* Barra de acciones */}
          <div className="flex items-center gap-1.5">
            <div className="relative flex-1">
              <SearchIcon className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-400" />
              <input
                type="text"
                value={filtro}
                onChange={(e) => setFiltro(e.target.value)}
                placeholder="Filtrar…"
                className="input-field !pl-7 text-[11px]"
              />
            </div>
            <button
              type="button"
              onClick={recargar}
              disabled={cargando}
              title="Recargar desde GET /tags"
              className="rounded-md p-1.5 text-slate-400 transition hover:bg-slate-100 hover:text-siemens disabled:opacity-40 dark:hover:bg-navy-slate/40"
            >
              {cargando
                ? <Loader2Icon className="h-3.5 w-3.5 animate-spin" />
                : <RefreshCwIcon className="h-3.5 w-3.5" />}
            </button>
            <button
              type="button"
              onClick={() => setManual((m) => !m)}
              title={manual ? 'Volver a la lista' : 'Escribir tags a mano'}
              className={`rounded-md p-1.5 transition hover:bg-slate-100 dark:hover:bg-navy-slate/40 ${
                manual ? 'text-siemens' : 'text-slate-400 hover:text-siemens'
              }`}
            >
              {manual
                ? <ListChecksIcon className="h-3.5 w-3.5" />
                : <PencilIcon className="h-3.5 w-3.5" />}
            </button>
          </div>

          {/* Entrada manual (fallback) */}
          {manual ? (
            <>
              <textarea
                value={textoManual ?? seleccion.join('\n')}
                onChange={(e) => {
                  setTextoManual(e.target.value);
                  onChange({ tags: clavesDeTexto(e.target.value) });
                }}
                onBlur={() => setTextoManual(null)}
                placeholder={'192.168.50.1|DB_snap7.temperatura\n192.168.100.31|PLC_PRG.AI_Sensor_mA'}
                rows={5}
                className="input-field resize-none font-mono text-[11px]"
              />
              <p className="text-[10px] text-slate-400">
                Formato <code className="font-mono">plc_id|tag</code>, uno por línea.
              </p>
            </>
          ) : (
            <>
              {/* Estados de carga / error / vacío */}
              {cargando && (
                <p className="flex items-center gap-1.5 py-2 text-[11px] text-slate-400">
                  <Loader2Icon className="h-3 w-3 animate-spin" />
                  Cargando tags…
                </p>
              )}

              {!cargando && errorTags && (
                <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-[11px] text-red-600 dark:border-red-500/20 dark:bg-red-500/5 dark:text-red-400">
                  <p className="whitespace-pre-wrap break-words">{errorTags}</p>
                </div>
              )}

              {!cargando && !errorTags && disponibles.length === 0 && yaCargado && (
                <div className="rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-500 dark:border-navy-slate dark:bg-navy-slate/30 dark:text-slate-400">
                  <p className="font-medium">Ningún PLC ha publicado tags todavía.</p>
                  <p className="mt-1">
                    La lista se llena tras un browse OPC UA exitoso. Conecta un PLC
                    y recarga, o escríbelos a mano con el lápiz.
                  </p>
                </div>
              )}

              {/* Lista agrupada por PLC */}
              {!cargando && grupos.length > 0 && (
                <div className="mp-scroll mp-scroll-dark max-h-64 space-y-2 overflow-y-auto overscroll-contain rounded-lg border border-slate-200 p-2 dark:border-navy-slate">
                  {grupos.map(([plc, tags]) => {
                    const marcados = tags.filter((t) => seleccionSet.has(claveTag(t))).length;
                    const todos = marcados === tags.length;
                    const visibles = tags.length > filasPorPlc ? tags.slice(0, filasPorPlc) : tags;
                    return (
                      <div key={plc}>
                        <div className="mb-1 flex items-center justify-between gap-2">
                          <p className="truncate text-[10px] font-bold uppercase tracking-wider text-slate-400">
                            {plc}
                            {/* La MARCA, si se conoce. En minúscula y con
                                menos contraste que el id: lo que se busca al
                                recorrer la lista es la IP, y la marca es el
                                dato que confirma que es la que uno creía. */}
                            {etiquetaVendor(fichasPlc[plc]?.vendor ?? '') && (
                              <span className="ml-1.5 font-medium normal-case tracking-normal text-slate-500 dark:text-slate-500">
                                · {etiquetaVendor(fichasPlc[plc].vendor)}
                              </span>
                            )}
                          </p>
                          <button
                            type="button"
                            onClick={() => seleccionarGrupo(tags, !todos)}
                            className="shrink-0 text-[10px] font-medium text-siemens hover:underline"
                          >
                            {todos ? 'ninguno' : 'todos'} ({marcados}/{tags.length})
                          </button>
                        </div>
                        {visibles.map((t) => {
                          const clave = claveTag(t);
                          return (
                            <label
                              key={clave}
                              title={clave}
                              className="flex cursor-pointer items-center gap-2 rounded px-1 py-0.5 hover:bg-slate-50 dark:hover:bg-navy-slate/30"
                            >
                              <input
                                type="checkbox"
                                checked={seleccionSet.has(clave)}
                                onChange={() => alternarTag(clave)}
                                className="shrink-0 rounded border-slate-300 text-siemens focus:ring-siemens"
                              />
                              <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-slate-600 dark:text-slate-300">
                                {t.tag}
                              </span>
                              {t.type && (
                                <span className="shrink-0 text-[9px] text-slate-400">
                                  {t.type}
                                </span>
                              )}
                            </label>
                          );
                        })}
                        {visibles.length < tags.length && (
                          <p className="px-1 py-1 text-[10px] text-slate-400">
                            Se muestran {visibles.length} de {tags.length.toLocaleString('es-PE')}.
                            Escribe en el filtro para encontrar los demás.
                          </p>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}

              {!cargando && disponibles.length > 0 && grupos.length === 0 && (
                <p className="py-2 text-center text-[11px] text-slate-400">
                  Ningún tag coincide con «{filtro}».
                </p>
              )}
            </>
          )}

          {/* Tags escritos distinto a como los publica el PLC */}
          {revision.corregibles.length > 0 && (
            <div className="rounded-md border border-sky-200 bg-sky-50 px-3 py-2 text-[11px] text-sky-700 dark:border-sky-500/20 dark:bg-sky-500/5 dark:text-sky-300">
              <div className="flex items-center justify-between gap-2">
                <p className="font-semibold">
                  {revision.corregibles.length} tag(s) escritos distinto a como los publica el PLC:
                </p>
                {revision.corregibles.length > 1 && (
                  <button
                    type="button"
                    onClick={() => corregir(revision.corregibles)}
                    className="shrink-0 text-[10px] font-medium hover:underline"
                  >
                    corregir todos
                  </button>
                )}
              </div>
              <ul className="mt-1 space-y-0.5">
                {revision.corregibles.slice(0, MAX_AVISOS).map((c) => (
                  <li key={c.configurada} className="flex items-center justify-between gap-2">
                    <span className="min-w-0 truncate font-mono text-[10px]" title={`${c.configurada}\n→ ${c.real}`}>
                      {c.real}
                    </span>
                    <button
                      type="button"
                      onClick={() => corregir([c])}
                      className="shrink-0 text-[10px] font-medium hover:underline"
                    >
                      corregir
                    </button>
                  </li>
                ))}
              </ul>
              <p className="mt-1">
                La diferencia está en espacios, mayúsculas o comillas, que no se
                ven en pantalla. Se guardan igual, con el nombre del PLC;
                «corregir» deja la lista escrita como en el PLC.
              </p>
            </div>
          )}

          {/* Tags seleccionados que no existen en ningún catálogo */}
          {revision.huerfanas.length > 0 && (
            <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-700 dark:border-amber-500/20 dark:bg-amber-500/5 dark:text-amber-400">
              <p className="font-semibold">
                {revision.huerfanas.length} tag(s) que ningún PLC publica:
              </p>
              <ul className="mt-1 space-y-1">
                {revision.huerfanas.slice(0, MAX_AVISOS).map((h) => (
                  <li key={h.clave}>
                    <div className="flex items-center justify-between gap-2">
                      <span className="min-w-0 break-all font-mono text-[10px]" title={h.clave}>{h.clave}</span>
                      <button
                        type="button"
                        onClick={() => alternarTag(h.clave)}
                        className="shrink-0 text-[10px] font-medium hover:underline"
                      >
                        quitar
                      </button>
                    </div>
                    {h.parecidas.map((real) => (
                      <button
                        key={real}
                        type="button"
                        onClick={() => corregir([{ configurada: h.clave, real }])}
                        title={`Cambiar por ${real}`}
                        className="mt-0.5 block w-full truncate text-left font-mono text-[10px] underline decoration-dotted hover:decoration-solid"
                      >
                        ¿es {real}?
                      </button>
                    ))}
                  </li>
                ))}
              </ul>
              <p className="mt-1">
                En el catálogo de los PLC no hay ningún tag con ese nombre, ni
                siquiera cambiando espacios o mayúsculas, así que de esos no se
                guarda nada. Búscalo con el filtro de la lista y márcalo ahí
                (el botón del lápiz vuelve a la lista), o recarga si el PLC
                acaba de conectar.
              </p>
            </div>
          )}

          {/* Contador */}
          <p
            className={`text-[11px] font-medium ${
              seleccion.length === 0 ? 'text-red-500' : 'text-slate-500 dark:text-slate-400'
            }`}
          >
            {seleccion.length === 0
              ? 'Sin tags seleccionados — marca al menos uno para poder guardar.'
              : `${seleccion.length} tag(s) seleccionado(s).`}
          </p>
        </div>
      )}

      {/* Tabla */}
      {/* `?? ''` y no `|| TABLA_...`: con `||`, borrar la última letra deja
          la cadena vacía —que es falsa— y el campo se rellenaba solo con el
          nombre por defecto en la misma pulsación. Vaciarlo era imposible. El
          valor por defecto se enseña como marcador y lo pone el POST al
          guardar, que es donde de verdad hace falta. */}
      <Field label="Tabla destino">
        <input
          type="text"
          value={config.tabla ?? ''}
          onChange={(e) => onChange({ tabla: e.target.value })}
          placeholder={TABLA_HISTORICO_POR_DEFECTO}
          className="input-field"
        />
      </Field>

      {/* Nombre */}
      <Field label="Nombre (etiqueta)">
        <input
          type="text"
          value={config.nombre || ''}
          onChange={(e) => onChange({ nombre: e.target.value })}
          placeholder="Opcional"
          className="input-field"
        />
      </Field>

      {/* Modo de captura */}
      <Field label="Cómo se guarda">
        <select
          value={config.modo === 'cambios' ? 'cambios' : 'muestreo'}
          onChange={(e) => onChange({ modo: e.target.value })}
          className="input-field"
        >
          <option value="muestreo">Cada N ms, cambie o no (continuo)</option>
          <option value="cambios">Solo cuando el valor cambia</option>
        </select>
        <p className="mt-0.5 text-[10px] text-slate-400">
          {config.modo === 'cambios'
            ? 'Ahorra filas, pero un tag que no cambia se guarda UNA vez (su valor inicial) y no vuelve a aparecer.'
            : 'Todos los tags del grupo se guardan en cada periodo con la misma hora, estén quietos o no. Es el histórico sin huecos.'}
        </p>
      </Field>

      {config.modo !== 'cambios' && (
        <Field label="Periodo de muestreo (ms)">
          <input
            type="number"
            value={config.periodo_ms ?? 1000}
            onChange={(e) => onChange({ periodo_ms: parseInt(e.target.value) || 1000 })}
            min={100}
            step={100}
            className="input-field"
          />
          <p className="mt-0.5 text-[10px] text-slate-400">
            Mínimo 100. Volumen: {ritmo(config)}
          </p>
        </Field>
      )}

      {config.modo === 'cambios' && (
      <>
      {/* Banda muerta */}
      <Field label="Banda muerta">
        <input
          type="number"
          value={config.banda_muerta ?? 0}
          onChange={(e) => onChange({ banda_muerta: parseFloat(e.target.value) || 0 })}
          min={0}
          step={0.1}
          className="input-field"
        />
        <p className="mt-0.5 text-[10px] text-slate-400">
          0 = desactivada. Ignora cambios menores a este valor.
        </p>
      </Field>

      {/* Intervalo mínimo */}
      <Field label="Intervalo mínimo (ms)">
        <input
          type="number"
          value={config.intervalo_min_ms ?? 0}
          onChange={(e) => onChange({ intervalo_min_ms: parseInt(e.target.value) || 0 })}
          min={0}
          step={100}
          className="input-field"
        />
        <p className="mt-0.5 text-[10px] text-slate-400">
          0 = sin límite. Con 1000, máx 1 fila/seg por tag.
        </p>
      </Field>
      </>
      )}

      {/* Activo */}
      <label className="flex items-center gap-2 text-xs text-slate-600 dark:text-slate-400">
        <input
          type="checkbox"
          checked={config.activo ?? true}
          onChange={(e) => onChange({ activo: e.target.checked })}
          className="rounded border-slate-300 text-siemens focus:ring-siemens"
        />
        Iniciar captura inmediatamente
      </label>
    </div>
  );
}

function Field({ label, required, children }: { label: string; required?: boolean; children: React.ReactNode }) {
  return (
    <div>
      <label className="mb-1 block text-[11px] font-semibold text-slate-500 dark:text-slate-400">
        {label}
        {required && <span className="ml-0.5 text-red-400">*</span>}
      </label>
      {children}
    </div>
  );
}
