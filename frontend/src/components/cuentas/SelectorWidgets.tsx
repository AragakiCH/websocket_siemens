// =========================================================================
// SelectorWidgets.tsx
// Elegir, sobre la propia pantalla, qué widgets CONCRETOS no ve o no puede
// operar una categoría o una cuenta.
//
// POR QUÉ SE HACE AQUÍ Y NO EN EL DISEÑADOR
//
//   Lo natural habría sido una casilla en las propiedades de cada widget.
//   Se descartó a propósito (observaciones de planta, dic 2026): el día que
//   a alguien se le dan más permisos habría que abrir el Diseñador y volver
//   a pasar widget por widget. Aquí la decisión es de la CUENTA: se abre
//   esta ventana desde Cuentas, se ve la pantalla tal como es y se marca
//   encima. El diseño no se toca, así que tampoco hay que republicar nada.
//
// CÓMO SE USA
//
//   1. A la izquierda se elige el proyecto y la pantalla.
//   2. Arriba, qué hace el clic: «Ocultar», «Bloquear» o «Quitar».
//   3. Se pulsa el widget en el dibujo (o en la lista de la derecha, que
//      sirve para los que quedan tapados por otro).
//
//   oculto      no se dibuja para esa cuenta;
//   bloqueado   se ve, con su valor en vivo, pero no se puede pulsar ni
//               escribir en él.
//
//   En una CUENTA hay un cuarto mando, «Liberar»: deja el widget normal
//   para esa persona aunque su categoría lo tenga oculto o bloqueado.
//
// EL DIBUJO ES EL DISEÑO DE VERDAD
//
//   No es una captura: es la misma `PantallaEmbebida` que usa el runtime,
//   sin interacción. Encima va una lámina con un rectángulo por widget, que
//   es lo que recibe el clic. Los widgets de navegación (el menú lateral,
//   las pestañas) no salen: `PantallaEmbebida` nunca los dibuja, y ocultar
//   el menú a alguien sería dejarle sin forma de moverse.
// =========================================================================
import { Suspense, lazy, useEffect, useMemo, useRef, useState } from 'react';
import {
  EyeOffIcon,
  LockIcon,
  EraserIcon,
  UnlockIcon,
  SearchIcon,
  XIcon,
  Loader2Icon,
  MonitorIcon,
  AlertCircleIcon,
} from 'lucide-react';
import { useAppStore } from '../../context/AppStore';
import { fetchAuth } from '../../services/authApi';
import {
  EstadoDeWidget,
  WidgetsRestringidos,
  resumenDeWidgets,
} from '../../services/permisosApi';
import { ProyectoHmi, listarProyectosHmi, getUltimoProyecto } from '../../utils/proyectoStorage';
import { esWidgetDeNavegacion } from '../hmi/custom/navegacion/store';

// `lazy` por lo mismo que en la Tarjeta de Acceso: PantallaEmbebida arrastra
// todo el catálogo de widgets, y así no entra en la carga de Cuentas hasta
// que alguien abre esta ventana.
const PantallaEmbebida = lazy(() => import('../hmi/custom/navegacion/PantallaEmbebida'));

type Herramienta = 'oculto' | 'bloqueado' | 'normal' | 'quitar';

interface WidgetDeDiseno {
  id: string;
  kind: string;
  name?: string;
  text?: string;
  x: number;
  y: number;
  width: number;
  height: number;
  visible?: boolean;
  vista?: string;
  config?: any;
}

interface Diseno {
  widgets: WidgetDeDiseno[];
  canvas: { width: number; height: number };
}

interface PantallaListada {
  project_id: string;
  nombre: string;
  num_widgets: number;
  es_faceplate?: boolean;
}

interface Props {
  /** Para quién: «la categoría Usuarios», «la cuenta jmendoza». */
  paraQuien: string;
  valor: WidgetsRestringidos;
  /** Es una cuenta: se ofrece «Liberar» y se enseña lo de su categoría. */
  deCuenta?: boolean;
  /** Lo que le aplica por su categoría (solo con `deCuenta`). */
  heredado?: WidgetsRestringidos;
  /** Quien mira no es Supervisor: se ve, no se cambia. */
  soloLectura?: boolean;
  onGuardar: (valor: WidgetsRestringidos) => Promise<void>;
  onCerrar: () => void;
}

const TEXTO_ESTADO: Record<EstadoDeWidget, string> = {
  oculto: 'Oculto',
  bloqueado: 'Bloqueado',
  normal: 'Liberado',
};

/** El recuadro que se pinta encima de un widget, según su estado. */
function claseDeEstado(estado: EstadoDeWidget | undefined, heredado: boolean): string {
  const trazo = heredado ? 'border-dashed' : 'border-solid';
  if (estado === 'oculto') return `border-2 ${trazo} border-red-600 bg-red-500/35`;
  if (estado === 'bloqueado') return `border-2 ${trazo} border-amber-500 bg-amber-400/35`;
  if (estado === 'normal') return 'border-2 border-solid border-emerald-600 bg-emerald-400/25';
  return 'border border-transparent';
}

function IconoDeEstado({ estado, className }: { estado: EstadoDeWidget; className?: string }) {
  if (estado === 'oculto') return <EyeOffIcon className={className} />;
  if (estado === 'bloqueado') return <LockIcon className={className} />;
  return <UnlockIcon className={className} />;
}

export function SelectorWidgets({
  paraQuien,
  valor,
  deCuenta = false,
  heredado,
  soloLectura = false,
  onGuardar,
  onCerrar,
}: Props) {
  const { widgetLabel } = useAppStore();
  const [borrador, setBorrador] = useState<WidgetsRestringidos>(() =>
    JSON.parse(JSON.stringify(valor ?? {}))
  );
  const [sucio, setSucio] = useState(false);
  const [guardando, setGuardando] = useState(false);
  const [error, setError] = useState('');

  const [proyectos, setProyectos] = useState<ProyectoHmi[]>([]);
  const [proyectoId, setProyectoId] = useState('');
  const [pantallas, setPantallas] = useState<PantallaListada[]>([]);
  const [pantallaId, setPantallaId] = useState('');
  const [buscaPantalla, setBuscaPantalla] = useState('');
  const [diseno, setDiseno] = useState<Diseno | null>(null);
  const [cargando, setCargando] = useState(false);
  const [seccion, setSeccion] = useState('');
  const [herramienta, setHerramienta] = useState<Herramienta>('oculto');
  const [resaltado, setResaltado] = useState('');
  const [buscaWidget, setBuscaWidget] = useState('');

  // ── Proyectos y pantallas ──────────────────────────────────────
  useEffect(() => {
    let vivo = true;
    listarProyectosHmi()
      .then((lista) => {
        if (!vivo) return;
        setProyectos(lista);
        const ultimo = getUltimoProyecto();
        setProyectoId(
          lista.some((p) => p.proyecto_id === ultimo)
            ? ultimo
            : lista[0]?.proyecto_id ?? ''
        );
      })
      .catch((e: any) => vivo && setError(e?.message ?? 'No se pudieron leer los proyectos.'));
    return () => {
      vivo = false;
    };
  }, []);

  useEffect(() => {
    if (!proyectoId) return;
    let vivo = true;
    setPantallas([]);
    setPantallaId('');
    fetchAuth(`/pantallas?proyecto=${encodeURIComponent(proyectoId)}`)
      .then((d) => {
        if (!vivo) return;
        const lista: PantallaListada[] = d?.pantallas ?? [];
        setPantallas(lista);
        // Se abre por la primera que ya tenga algo marcado; si no, la primera.
        const conAlgo = lista.find((p) => borrador[p.project_id]);
        setPantallaId((conAlgo ?? lista[0])?.project_id ?? '');
      })
      .catch((e: any) => vivo && setError(e?.message ?? 'No se pudieron leer las pantallas.'));
    return () => {
      vivo = false;
    };
    // `borrador` solo se mira al cargar la lista: no debe volver a pedirla.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [proyectoId]);

  // ── El diseño de la pantalla elegida ───────────────────────────
  useEffect(() => {
    if (!pantallaId) {
      setDiseno(null);
      return;
    }
    let vivo = true;
    setCargando(true);
    setDiseno(null);
    fetchAuth(`/pantallas/${encodeURIComponent(pantallaId)}`)
      .then((d) => {
        if (!vivo) return;
        setDiseno({
          widgets: d?.widgets ?? [],
          canvas: {
            width: Number(d?.canvas?.width) || 1280,
            height: Number(d?.canvas?.height) || 760,
          },
        });
      })
      .catch((e: any) => vivo && setError(e?.message ?? 'No se pudo leer la pantalla.'))
      .finally(() => vivo && setCargando(false));
    return () => {
      vivo = false;
    };
  }, [pantallaId]);

  // Las secciones de la pantalla (solo las tiene la que lleva el menú): los
  // widgets de una sección no se ven a la vez que los de otra, así que hay
  // que elegir cuál se está mirando. Los nombres salen del propio menú.
  const secciones = useMemo(() => {
    if (!diseno) return [] as { id: string; nombre: string }[];
    const nombres = new Map<string, string>();
    for (const w of diseno.widgets) {
      const lista = w.config?.secciones;
      if (Array.isArray(lista)) {
        for (const s of lista) {
          if (s?.id) nombres.set(String(s.id), String(s.label || s.nombre || s.id));
        }
      }
    }
    const usadas: string[] = [];
    for (const w of diseno.widgets) {
      const v = (w.vista ?? '').trim();
      if (v && !usadas.includes(v)) usadas.push(v);
    }
    return usadas.map((id) => ({ id, nombre: nombres.get(id) ?? id }));
  }, [diseno]);

  useEffect(() => {
    setSeccion(secciones[0]?.id ?? '');
  }, [secciones]);

  /** Lo que se puede marcar en lo que se está viendo, en orden de dibujo. */
  const visibles = useMemo(() => {
    if (!diseno) return [] as WidgetDeDiseno[];
    return diseno.widgets.filter((w) => {
      if (w.visible === false || esWidgetDeNavegacion(w.kind)) return false;
      const v = (w.vista ?? '').trim();
      return !seccion || !v || v === seccion;
    });
  }, [diseno, seccion]);

  // ── Tamaño del dibujo ──────────────────────────────────────────
  const marco = useRef<HTMLDivElement>(null);
  const [hueco, setHueco] = useState({ ancho: 0, alto: 0 });
  useEffect(() => {
    const el = marco.current;
    if (!el) return;
    const medir = () => setHueco({ ancho: el.clientWidth, alto: el.clientHeight });
    medir();
    const ro = new ResizeObserver(medir);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const cw = diseno?.canvas.width ?? 0;
  const ch = diseno?.canvas.height ?? 0;
  const escala =
    cw > 0 && ch > 0 && hueco.ancho > 0 && hueco.alto > 0
      ? Math.min(hueco.ancho / cw, hueco.alto / ch)
      : 0;

  // ── Marcar ─────────────────────────────────────────────────────
  const propio = (wid: string): EstadoDeWidget | undefined => borrador[pantallaId]?.[wid];
  const deCategoria = (wid: string): EstadoDeWidget | undefined =>
    deCuenta ? heredado?.[pantallaId]?.[wid] : undefined;

  const aplicar = (wid: string) => {
    if (soloLectura || !pantallaId) return;
    setBorrador((prev) => {
      const dentro = { ...(prev[pantallaId] ?? {}) };
      const actual = dentro[wid];
      // Pulsar otra vez con la misma herramienta lo deshace: es más rápido
      // que ir a por «Quitar» cuando uno se pasa de widget.
      if (herramienta === 'quitar' || actual === herramienta) delete dentro[wid];
      else dentro[wid] = herramienta;
      const siguiente = { ...prev };
      if (Object.keys(dentro).length > 0) siguiente[pantallaId] = dentro;
      else delete siguiente[pantallaId];
      return siguiente;
    });
    setSucio(true);
  };

  const quitarTodosDeLaPantalla = () => {
    if (soloLectura || !pantallaId || !borrador[pantallaId]) return;
    setBorrador((prev) => {
      const siguiente = { ...prev };
      delete siguiente[pantallaId];
      return siguiente;
    });
    setSucio(true);
  };

  const guardar = async () => {
    setGuardando(true);
    setError('');
    try {
      await onGuardar(borrador);
      setSucio(false);
      onCerrar();
    } catch (e: any) {
      setError(e?.message ?? 'No se pudo guardar.');
    } finally {
      setGuardando(false);
    }
  };

  const cerrar = () => {
    if (guardando) return;
    if (sucio && !window.confirm('Hay cambios sin guardar. ¿Cerrar sin guardarlos?')) return;
    onCerrar();
  };

  useEffect(() => {
    const alPulsar = (e: KeyboardEvent) => {
      if (e.key === 'Escape') cerrar();
    };
    window.addEventListener('keydown', alPulsar);
    return () => window.removeEventListener('keydown', alPulsar);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sucio, guardando]);

  const nombreDe = (w: WidgetDeDiseno): string =>
    (w.name || '').trim() || (w.text || '').trim() || widgetLabel(w.kind as any);

  const pantallasFiltradas = pantallas.filter((p) =>
    p.nombre.toLowerCase().includes(buscaPantalla.trim().toLowerCase())
  );
  const enLista = visibles
    .filter((w) => {
      const t = buscaWidget.trim().toLowerCase();
      return !t || nombreDe(w).toLowerCase().includes(t) || w.kind.toLowerCase().includes(t);
    })
    // Primero lo marcado; el resto, de arriba abajo y de izquierda a derecha.
    .sort((a, b) => {
      const ma = propio(a.id) || deCategoria(a.id) ? 0 : 1;
      const mb = propio(b.id) || deCategoria(b.id) ? 0 : 1;
      return ma - mb || a.y - b.y || a.x - b.x;
    });

  const herramientas: { id: Herramienta; texto: string; ayuda: string; Icono: any; tono: string }[] = [
    {
      id: 'oculto',
      texto: 'Ocultar',
      ayuda: 'El widget no se dibuja',
      Icono: EyeOffIcon,
      tono: 'bg-red-600 text-white border-red-600',
    },
    {
      id: 'bloqueado',
      texto: 'Bloquear',
      ayuda: 'Se ve, pero no se puede pulsar ni escribir en él',
      Icono: LockIcon,
      tono: 'bg-amber-500 text-white border-amber-500',
    },
    ...(deCuenta
      ? [
          {
            id: 'normal' as Herramienta,
            texto: 'Liberar',
            ayuda: 'Normal para esta cuenta, aunque su categoría lo restrinja',
            Icono: UnlockIcon,
            tono: 'bg-emerald-600 text-white border-emerald-600',
          },
        ]
      : []),
    {
      id: 'quitar',
      texto: 'Quitar',
      ayuda: deCuenta ? 'Vuelve a lo que diga su categoría' : 'Vuelve a ser un widget normal',
      Icono: EraserIcon,
      tono: 'bg-slate-600 text-white border-slate-600',
    },
  ];

  const resumen = resumenDeWidgets(borrador);
  const enEstaPantalla = Object.keys(borrador[pantallaId] ?? {}).length;

  return (
    <div className="fixed inset-0 z-[60] flex items-stretch justify-center bg-navy/60 p-3 backdrop-blur-sm">
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Widgets concretos para ${paraQuien}`}
        className="flex w-full max-w-[1500px] flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl dark:border-navy-slate dark:bg-navy-soft"
      >
        {/* ------------------------------------------------ cabecera --- */}
        <header className="flex shrink-0 items-start justify-between gap-4 border-b border-slate-200 px-5 py-3 dark:border-navy-slate">
          <div className="min-w-0">
            <p className="text-sm font-bold text-navy dark:text-slate-100">
              Widgets concretos · {paraQuien}
            </p>
            <p className="mt-0.5 text-[11.5px] leading-relaxed text-slate-500 dark:text-slate-400">
              Elige la pantalla y pulsa los widgets que {paraQuien} no debe ver o
              no puede operar. No cambia el diseño: vale en cuanto se guarda.
              {soloLectura && ' Solo un Supervisor puede cambiarlo.'}
            </p>
          </div>
          <button
            type="button"
            onClick={cerrar}
            aria-label="Cerrar"
            className="rounded-lg p-1.5 text-slate-400 transition hover:bg-slate-100 hover:text-navy dark:hover:bg-navy-slate/50 dark:hover:text-slate-100"
          >
            <XIcon className="h-4 w-4" />
          </button>
        </header>

        <div className="flex min-h-0 flex-1">
          {/* ---------------------------------------------- pantallas --- */}
          <aside className="flex w-60 shrink-0 flex-col border-r border-slate-200 dark:border-navy-slate">
            <div className="space-y-2 border-b border-slate-200 p-3 dark:border-navy-slate">
              <label className="block text-[10px] font-bold uppercase tracking-wide text-slate-400">
                Proyecto
                <select
                  value={proyectoId}
                  onChange={(e) => setProyectoId(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs font-medium normal-case tracking-normal text-navy outline-none focus:border-siemens dark:border-navy-slate dark:bg-navy dark:text-slate-100"
                >
                  {proyectos.map((p) => (
                    <option key={p.proyecto_id} value={p.proyecto_id}>
                      {p.nombre}
                    </option>
                  ))}
                </select>
              </label>
              <div className="relative">
                <SearchIcon className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                <input
                  value={buscaPantalla}
                  onChange={(e) => setBuscaPantalla(e.target.value)}
                  placeholder="Buscar pantalla…"
                  className="w-full rounded-lg border border-slate-200 bg-white py-1.5 pl-7 pr-2 text-xs outline-none focus:border-siemens dark:border-navy-slate dark:bg-navy dark:text-slate-100"
                />
              </div>
            </div>
            <ul className="min-h-0 flex-1 overflow-y-auto p-1.5">
              {pantallasFiltradas.map((p) => {
                const n = Object.keys(borrador[p.project_id] ?? {}).length;
                const activa = p.project_id === pantallaId;
                return (
                  <li key={p.project_id}>
                    <button
                      type="button"
                      onClick={() => setPantallaId(p.project_id)}
                      title={p.nombre}
                      className={`flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition ${
                        activa
                          ? 'bg-siemens/10 font-semibold text-siemens-600 dark:text-siemens-300'
                          : 'text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-navy-slate/40'
                      }`}
                    >
                      <MonitorIcon className="h-3.5 w-3.5 shrink-0 opacity-60" />
                      <span className="min-w-0 flex-1 truncate">{p.nombre}</span>
                      {n > 0 && (
                        <span className="shrink-0 rounded-full bg-red-600 px-1.5 text-[10px] font-bold leading-4 text-white">
                          {n}
                        </span>
                      )}
                    </button>
                  </li>
                );
              })}
              {pantallas.length === 0 && (
                <li className="px-2 py-3 text-[11px] text-slate-400">
                  Este proyecto no tiene pantallas.
                </li>
              )}
            </ul>
          </aside>

          {/* ------------------------------------------------- dibujo --- */}
          <section className="flex min-w-0 flex-1 flex-col bg-slate-100 dark:bg-navy">
            <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-slate-200 bg-white px-3 py-2 dark:border-navy-slate dark:bg-navy-soft">
              <span className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                Al pulsar un widget:
              </span>
              {herramientas.map((h) => (
                <button
                  key={h.id}
                  type="button"
                  disabled={soloLectura}
                  onClick={() => setHerramienta(h.id)}
                  title={h.ayuda}
                  aria-pressed={herramienta === h.id}
                  className={`flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-semibold transition disabled:opacity-50 ${
                    herramienta === h.id
                      ? h.tono
                      : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50 dark:border-navy-slate dark:bg-navy dark:text-slate-300'
                  }`}
                >
                  <h.Icono className="h-3.5 w-3.5" />
                  {h.texto}
                </button>
              ))}
              {secciones.length > 0 && (
                <label className="ml-auto flex items-center gap-1.5 text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                  Sección
                  <select
                    value={seccion}
                    onChange={(e) => setSeccion(e.target.value)}
                    className="max-w-[220px] rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs font-medium text-navy outline-none focus:border-siemens dark:border-navy-slate dark:bg-navy dark:text-slate-100"
                  >
                    {secciones.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.nombre}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>

            <div ref={marco} className="relative min-h-0 flex-1 overflow-hidden p-3">
              {cargando && (
                <div className="flex h-full items-center justify-center gap-2 text-xs text-slate-400">
                  <Loader2Icon className="h-4 w-4 animate-spin" /> Cargando la pantalla…
                </div>
              )}
              {!cargando && diseno && escala > 0 && (
                <div
                  className="relative mx-auto overflow-hidden rounded bg-white shadow-lg ring-1 ring-slate-300 dark:ring-navy-slate"
                  style={{ width: cw * escala, height: ch * escala }}
                >
                  <div className="pointer-events-none absolute inset-0">
                    <Suspense fallback={null}>
                      <PantallaEmbebida
                        key={`${pantallaId}|${seccion}`}
                        projectId={pantallaId}
                        modo="ajustar"
                        interactivo={false}
                        soloVista={seccion || undefined}
                      />
                    </Suspense>
                  </div>
                  {/* La lámina que recibe el clic: un rectángulo por widget,
                      en el mismo orden en que se dibujan (el de encima gana). */}
                  <div className="absolute inset-0">
                    {visibles.map((w) => {
                      const mio = propio(w.id);
                      const deCat = deCategoria(w.id);
                      const estado = mio ?? deCat;
                      const titulo = `${nombreDe(w)}${
                        mio
                          ? ` · ${TEXTO_ESTADO[mio]}`
                          : deCat
                            ? ` · ${TEXTO_ESTADO[deCat]} por su categoría`
                            : ''
                      }`;
                      return (
                        <button
                          key={w.id}
                          type="button"
                          data-widget={w.id}
                          data-estado={estado ?? ''}
                          title={titulo}
                          onClick={() => aplicar(w.id)}
                          onMouseEnter={() => setResaltado(w.id)}
                          onMouseLeave={() => setResaltado('')}
                          className={`absolute flex items-start justify-end rounded-sm outline-none transition-colors hover:border-2 hover:border-solid hover:border-siemens ${claseDeEstado(
                            estado,
                            !mio && !!deCat
                          )} ${resaltado === w.id ? 'z-10 border-2 border-solid border-siemens bg-siemens/20' : ''} ${
                            soloLectura ? 'cursor-default' : 'cursor-pointer'
                          }`}
                          style={{
                            left: w.x * escala,
                            top: w.y * escala,
                            width: Math.max(4, w.width * escala),
                            height: Math.max(4, w.height * escala),
                          }}
                        >
                          {estado && (
                            <span
                              className={`m-0.5 rounded p-0.5 text-white ${
                                estado === 'oculto'
                                  ? 'bg-red-600'
                                  : estado === 'bloqueado'
                                    ? 'bg-amber-500'
                                    : 'bg-emerald-600'
                              }`}
                            >
                              <IconoDeEstado estado={estado} className="h-3 w-3" />
                            </span>
                          )}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}
              {!cargando && !diseno && (
                <div className="flex h-full items-center justify-center text-xs text-slate-400">
                  Elige una pantalla a la izquierda.
                </div>
              )}
            </div>
          </section>

          {/* -------------------------------------------------- lista --- */}
          <aside className="flex w-64 shrink-0 flex-col border-l border-slate-200 dark:border-navy-slate">
            <div className="space-y-2 border-b border-slate-200 p-3 dark:border-navy-slate">
              <div className="flex items-center justify-between gap-2">
                <p className="text-[10px] font-bold uppercase tracking-wide text-slate-400">
                  Widgets de esta pantalla
                </p>
                {enEstaPantalla > 0 && !soloLectura && (
                  <button
                    type="button"
                    onClick={quitarTodosDeLaPantalla}
                    className="text-[10.5px] font-semibold text-slate-400 underline-offset-2 hover:text-state-error hover:underline"
                  >
                    Quitar los {enEstaPantalla}
                  </button>
                )}
              </div>
              <div className="relative">
                <SearchIcon className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                <input
                  value={buscaWidget}
                  onChange={(e) => setBuscaWidget(e.target.value)}
                  placeholder="Buscar widget…"
                  className="w-full rounded-lg border border-slate-200 bg-white py-1.5 pl-7 pr-2 text-xs outline-none focus:border-siemens dark:border-navy-slate dark:bg-navy dark:text-slate-100"
                />
              </div>
            </div>
            <ul className="min-h-0 flex-1 overflow-y-auto p-1.5">
              {enLista.map((w) => {
                const mio = propio(w.id);
                const deCat = deCategoria(w.id);
                const estado = mio ?? deCat;
                return (
                  <li key={w.id}>
                    <button
                      type="button"
                      onClick={() => aplicar(w.id)}
                      onMouseEnter={() => setResaltado(w.id)}
                      onMouseLeave={() => setResaltado('')}
                      className={`flex w-full items-center gap-2 rounded-lg px-2 py-1 text-left text-[11.5px] transition ${
                        resaltado === w.id
                          ? 'bg-siemens/10'
                          : 'hover:bg-slate-100 dark:hover:bg-navy-slate/40'
                      }`}
                    >
                      <span
                        className={`flex h-5 w-5 shrink-0 items-center justify-center rounded ${
                          estado === 'oculto'
                            ? 'bg-red-600 text-white'
                            : estado === 'bloqueado'
                              ? 'bg-amber-500 text-white'
                              : estado === 'normal'
                                ? 'bg-emerald-600 text-white'
                                : 'bg-slate-100 text-slate-300 dark:bg-navy dark:text-slate-600'
                        } ${!mio && deCat ? 'opacity-60' : ''}`}
                      >
                        {estado ? <IconoDeEstado estado={estado} className="h-3 w-3" /> : null}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate font-medium text-navy dark:text-slate-100">
                          {nombreDe(w)}
                        </span>
                        <span className="block truncate text-[10px] text-slate-400">
                          {widgetLabel(w.kind as any)}
                          {!mio && deCat ? ` · ${TEXTO_ESTADO[deCat].toLowerCase()} por su categoría` : ''}
                        </span>
                      </span>
                    </button>
                  </li>
                );
              })}
              {diseno && enLista.length === 0 && (
                <li className="px-2 py-3 text-[11px] text-slate-400">
                  No hay widgets que coincidan.
                </li>
              )}
            </ul>
          </aside>
        </div>

        {/* ------------------------------------------------------ pie --- */}
        <footer className="flex shrink-0 items-center justify-between gap-3 border-t border-slate-200 px-5 py-3 dark:border-navy-slate">
          <div className="min-w-0 text-xs text-slate-500 dark:text-slate-400">
            {error ? (
              <span className="flex items-center gap-1.5 text-state-error">
                <AlertCircleIcon className="h-3.5 w-3.5 shrink-0" />
                {error}
              </span>
            ) : resumen ? (
              <span>
                En total, para {paraQuien}: <strong>{resumen}</strong>.
              </span>
            ) : (
              <span>Ningún widget restringido para {paraQuien}.</span>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <button
              type="button"
              onClick={cerrar}
              disabled={guardando}
              className="rounded-lg px-3 py-2 text-xs font-semibold text-slate-500 transition hover:bg-slate-100 disabled:opacity-50 dark:hover:bg-navy-slate/40"
            >
              {soloLectura ? 'Cerrar' : 'Cancelar'}
            </button>
            {!soloLectura && (
              <button
                type="button"
                onClick={() => void guardar()}
                disabled={!sucio || guardando}
                className="flex items-center gap-1.5 rounded-lg bg-siemens px-4 py-2 text-xs font-semibold text-white transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-40"
              >
                {guardando && <Loader2Icon className="h-3.5 w-3.5 animate-spin" />}
                Guardar
              </button>
            )}
          </div>
        </footer>
      </div>
    </div>
  );
}
