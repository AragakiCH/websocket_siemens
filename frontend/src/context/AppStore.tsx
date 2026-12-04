import { contar } from '../utils/traza';
import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  createContext,
  useContext } from
'react';
import {
  AppConfig,
  PlcVariable,
  UpdateRate,
  ThemeMode,
  Language,
  PlcConnection,
  PlcVendor,
  InfoPlc } from
'../models/plc';
import { HmiWidget, WidgetKind, BuiltInWidgetKind } from '../models/widget';
import { RealPLCService as MockPLCService } from '../services/RealPLCService';
import { sincronizarWidgets, EVENTO_WIDGETS } from '../services/zipWidgetLoader';
import { createTranslator, widgetLabel as widgetLabelFn, TFn } from '../i18n';
import { customByKind, zipByKind } from '../components/hmi/custom/registry';
import {
  TOKEN_KEY,
  me as fetchMe,
  logout as apiLogout,
  UsuarioSesion,
  Permisos } from
'../services/authApi';
import { fijarPermisosRuntime } from '../services/permisosRuntime';
import {
  cargarProyecto,
  listarPantallas,
  loadDesign,
  getUltimaPantalla,
  setUltimaPantalla,
  ResumenPantalla } from
'../utils/designStorage';
import { aplicarCambio, versionEncaja } from '../utils/aplicarCambio';
import {
  listarProyectosHmi,
  getUltimoProyecto,
  setUltimoProyecto,
  ProyectoHmi,
  PROYECTO_HMI_POR_DEFECTO } from
'../utils/proyectoStorage';
interface AppStore {
  // auth / conexión al PLC
  connected: boolean;
  plcIp: string;
  /** Marca del PLC al que se conectó ('siemens' | 'rexroth'). */
  plcVendor: PlcVendor;
  /**
   * Da de alta el PLC en el backend (POST /plcs). Para Siemens basta la IP;
   * para Rexroth se envían además usuario, contraseña, app y programa.
   * Lanza si el backend responde con error, para que el Login lo muestre.
   */
  connect: (conn: PlcConnection) => Promise<void>;
  disconnect: () => void;
  // variables
  variables: PlcVariable[];
  /**
   * Quién es cada PLC conectado, por `plc_id`: marca, nombre y estado.
   *
   * Llega en el snapshot del WebSocket, en el mismo mensaje que los valores.
   * Lo usan las listas de variables para poder decir de qué autómata sale
   * cada tag — el `plc_id` ya estaba dentro del id de la variable, pero la
   * MARCA no estaba en ninguna parte del cliente.
   */
  plcs: Record<string, InfoPlc>;
  selectedVariables: PlcVariable[];
  toggleVariable: (id: string, selected: boolean) => void;
  // config
  config: AppConfig;
  setUpdateRate: (rate: UpdateRate) => void;
  setTheme: (theme: ThemeMode) => void;
  setLanguage: (lang: Language) => void;
  saveConfig: () => void;
  // effective theme (resolves 'auto', reacts to OS changes)
  isDark: boolean;
  // i18n
  language: Language;
  t: TFn;
  widgetLabel: (kind: WidgetKind) => string;
  // ---- MULTIUSUARIO ----
  /** Sesión activa, o null si nadie ha entrado. */
  sesion: UsuarioSesion | null;
  /** Qué puede hacer esta persona. El backend lo aplica de verdad. */
  permisos: Permisos | null;
  /** Vuelve a preguntar al servidor quién soy (tras entrar o salir). */
  refrescarSesion: () => Promise<void>;
  /** True si el backend exige sesión (`PLC_AUTH_REQUERIDA`). */
  authRequerida: boolean;
  /** True mientras se resuelve quién soy, al arrancar. */
  comprobandoSesion: boolean;
  /**
   * ¿Esta pantalla es un VISOR (otro equipo de la red) o la ventana del
   * propio servidor?
   *
   * Lo dice el SERVIDOR mirando por dónde entra la petición (ver
   * `app/api/origen.py`); aquí no se decide nada. Un visor va directo al
   * runtime al entrar y no ve el menú ni las pantallas de administración.
   * `null` mientras no se ha preguntado.
   */
  esVisor: boolean | null;
  cerrarSesion: () => Promise<void>;
  /** Quién más está mirando ahora mismo. */
  presentes: {usuario: string;categoria: string;}[];
  // ---- PROYECTOS ----
  //
  // Un PROYECTO agrupa pantallas: es un HMI distinto, con su numeración
  // empezando por 1. Ojo con los nombres, que vienen de cuando solo había un
  // nivel: `projectId` (en inglés) es una PANTALLA; `proyectoId` es el
  // proyecto que la contiene. La nota larga está en `proyectoStorage.ts`.
  /** Proyecto abierto ahora mismo. */
  proyectoId: string;
  /** Todos los proyectos, para el selector del Diseñador. */
  proyectos: ProyectoHmi[];
  /**
   * El proyecto abierto, ya resuelto. `null` mientras no ha llegado la lista
   * o si el que había guardado ya no existe.
   */
  proyectoActivo: ProyectoHmi | null;
  /** Vuelve a pedir la lista al servidor (tras crear, borrar o renombrar). */
  refrescarProyectos: () => Promise<void>;
  /**
   * Cambia de proyecto. La pantalla que se abre la decide el store: la última
   * que se estuvo mirando en ESE proyecto, o la primera si es la primera vez.
   */
  abrirProyecto: (proyectoId: string) => void;

  /** Pantalla abierta y su versión (para el control de conflictos). */
  projectId: string;
  projectVersion: number;
  setProjectVersion: (v: number) => void;
  /**
   * Pantalla cuyos widgets están AHORA en `widgets`.
   *
   * No es lo mismo que `projectId`: entre que alguien cambia de pestaña y
   * llega la respuesta del servidor hay una ventana en la que `projectId` ya
   * es la nueva y `widgets` todavía son los de la anterior. Guardar en esa
   * ventana escribiría el diseño de una pantalla encima de otra, así que el
   * Diseñador NO guarda mientras estos dos no coincidan.
   *
   * Cadena vacía = cargando.
   */
  pantallaCargada: string;
  /**
   * Las pantallas DEL PROYECTO ABIERTO, para la barra de pestañas.
   *
   * Filtradas en el servidor, no aquí: enseñar las de otro proyecto sería
   * justo lo que se quiso separar, y la lista se pide en cada cambio.
   */
  pantallas: ResumenPantalla[];
  /** Vuelve a pedir la lista al servidor (tras crear, borrar o renombrar). */
  refrescarPantallas: () => Promise<ResumenPantalla[] | null>;
  /**
   * Estado de esa lista. Hacen falta los tres: una barra de pestañas vacía
   * puede ser "todavía no ha llegado" o "no llegó", y son cosas muy
   * distintas. Sin distinguirlas, un fallo de red se ve igual que un
   * instante de carga y el usuario se queda mirando una barra vacía sin
   * saber si esperar o revisar el servidor.
   */
  estadoPantallas: 'cargando' | 'ok' | 'error';
  /** Cambia la pantalla activa del Diseñador. */
  abrirPantalla: (projectId: string) => void;

  /**
   * Sube en cada cambio del catálogo de widgets personalizados.
   *
   * No se lee: existe para que el árbol se vuelva a dibujar. El lienzo
   * resuelve cada `custom:` contra una caché que se lee de forma síncrona, así
   * que un widget que llega a media sesión (al importar un proyecto) no se
   * pintaría hasta el siguiente render por cualquier otro motivo.
   */
  widgetsVersion: number;

  // canvas widgets
  widgets: HmiWidget[];
  setWidgets: React.Dispatch<React.SetStateAction<HmiWidget[]>>;
}
const Ctx = createContext<AppStore | null>(null);
const systemPrefersDark = () =>
typeof window !== 'undefined' &&
typeof window.matchMedia === 'function' &&
window.matchMedia('(prefers-color-scheme: dark)').matches;
export function AppStoreProvider({ children }: {children: React.ReactNode;}) {
  // Login deshabilitado — auto-conectado con IP por defecto
  const [connected, setConnected] = useState(true);
  const [plcIp, setPlcIp] = useState('192.168.0.1');
  const [plcVendor, setPlcVendor] = useState<PlcVendor>('siemens');
  const [variables, setVariables] = useState<PlcVariable[]>(() =>
  MockPLCService.getVariables()
  );
  const [config, setConfig] = useState<AppConfig>({
    updateRate: 1000,
    theme: 'dark',
    language: 'es'
  });
  // El diseño arranca desde la CACHÉ local para pintar al instante, y se
  // reconcilia con el servidor en cuanto responde (ver el efecto de abajo).
  const [widgets, setWidgets] = useState<HmiWidget[]>(
    () => loadDesign(getUltimaPantalla(getUltimoProyecto()))?.widgets ?? []
  );
  const [sesion, setSesion] = useState<UsuarioSesion | null>(null);
  const [permisos, setPermisos] = useState<Permisos | null>(null);
  // ¿El backend exige sesión? Si no, la aplicación se comporta como
  // siempre y las rutas no bloquean nada.
  const [authRequerida, setAuthRequerida] = useState(false);
  // True mientras se pregunta al servidor quién soy. Sin esta bandera, al
  // recargar la página con una sesión válida las rutas protegidas rebotan
  // al login durante el instante en que `sesion` todavía es null.
  const [comprobandoSesion, setComprobandoSesion] = useState(true);
  const [esVisor, setEsVisor] = useState<boolean | null>(null);
  const [presentes, setPresentes] = useState<{usuario: string;categoria: string;}[]>([]);
  // Arranca con lo que el servicio ya tenga: este contexto puede montarse
  // DESPUÉS de que el WebSocket haya recibido su primer snapshot (al navegar
  // entre páginas), y entonces el evento ya pasó y no volvería a dispararse.
  const [plcs, setPlcs] = useState<Record<string, InfoPlc>>(
    () => MockPLCService.getPlcs()
  );
  // El último proyecto y la última pantalla se recuerdan por navegador: al
  // recargar vuelves a donde estabas, no al principio. La pantalla se guarda
  // POR PROYECTO, porque si no, volver al proyecto A te dejaría en una
  // pantalla del B que ni siquiera está en sus pestañas.
  const [proyectoId, setProyectoId] = useState<string>(getUltimoProyecto);
  const [proyectos, setProyectos] = useState<ProyectoHmi[]>([]);
  // Cadena vacía = todavía no se sabe. La resuelve el efecto que carga las
  // pantallas del proyecto: la recordada, o la primera que haya.
  const [projectId, setProjectId] = useState<string>(() =>
  getUltimaPantalla(getUltimoProyecto())
  );
  const [pantallaCargada, setPantallaCargada] = useState<string>('');
  const [pantallas, setPantallas] = useState<ResumenPantalla[]>([]);
  const [estadoPantallas, setEstadoPantallas] =
  useState<'cargando' | 'ok' | 'error'>('cargando');
  const [projectVersion, setProjectVersion] = useState<number>(0);
  const [osDark, setOsDark] = useState<boolean>(systemPrefersDark);
  const [widgetsVersion, setWidgetsVersion] = useState(0);
  // Subscribe to the emulated PLC value stream.
  useEffect(() => {
    const unsub = MockPLCService.subscribe((v) => {
      // Cuántas lecturas llegan y de cuántas variables: es el ruido de fondo
      // contra el que compite cualquier pintado. Ver utils/traza.ts.
      contar('plc.lecturas', v.length);
      setVariables(v);
    });
    MockPLCService.start(config.updateRate);
    return () => {
      unsub();
      MockPLCService.stop();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    MockPLCService.setRate(config.updateRate);
  }, [config.updateRate]);
  // Quién es cada PLC. Lo emite `RealPLCService` al llegar cada snapshot y
  // cuando un PLC cambia de estado o se quita.
  useEffect(() => {
    const alCambiar = (ev: Event) =>
    setPlcs((ev as CustomEvent).detail ?? {});
    window.addEventListener('hmi:plcs', alCambiar as EventListener);
    // Por si el snapshot llegó entre el primer render y este efecto.
    setPlcs(MockPLCService.getPlcs());
    return () =>
    window.removeEventListener('hmi:plcs', alCambiar as EventListener);
  }, []);

  // Keep the OS color-scheme preference live so 'auto' reacts in real time.
  useEffect(() => {
    if (
    typeof window === 'undefined' ||
    typeof window.matchMedia !== 'function')
    return;
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const handler = (e: MediaQueryListEvent) => setOsDark(e.matches);
    setOsDark(mq.matches);
    mq.addEventListener('change', handler as EventListener);
    return () => mq.removeEventListener('change', handler as EventListener);
  }, []);
  const isDark = config.theme === 'dark' || config.theme === 'auto' && osDark;
  // Apply the resolved theme + language to the document root.
  useEffect(() => {
    if (typeof document === 'undefined') return;
    const root = document.documentElement;
    root.classList.toggle('dark', isDark);
    root.style.colorScheme = isDark ? 'dark' : 'light';
    root.setAttribute('lang', config.language);
  }, [isDark, config.language]);
  const connect = useCallback(async (conn: PlcConnection) => {
    const vendor: PlcVendor = conn.vendor ?? 'siemens';

    // El backend ignora los campos de Rexroth cuando vendor='siemens', así que
    // se puede mandar siempre el mismo cuerpo.
    const body = {
      host: conn.ip,
      puerto: conn.puerto ?? 4840,
      vendor,
      usuario: conn.usuario ?? '',
      password: conn.password ?? '',
      app: conn.app ?? 'Application',
      programa: conn.programa ?? '',
    };

    const r = await fetch('/plcs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });

    const data = await r.json().catch(() => null);
    if (!r.ok) {
      throw new Error(data?.detail ?? `HTTP ${r.status}`);
    }
    // El backend responde ok:false cuando el PLC ya existía o faltan datos.
    if (data && data.ok === false) {
      throw new Error(data.mensaje ?? 'No se pudo agregar el PLC.');
    }

    setPlcIp(conn.ip);
    setPlcVendor(vendor);
    setConnected(true);
  }, []);
  // ================================================================ //
  // MULTIUSUARIO: sesión
  // ================================================================ //
  const refrescarSesion = useCallback(async () => {
    try {
      const d = await fetchMe();
      setSesion(d.autenticado ? d.sesion ?? null : null);
      setPermisos(d.permisos ?? null);
      // Lo que esta cuenta puede hacer en el runtime. Sin sesión, nada que
      // aplicar (ver `services/permisosRuntime.ts`).
      fijarPermisosRuntime(d.autenticado ? d.runtime ?? null : null);
      if (typeof d.auth_requerida === 'boolean') {
        setAuthRequerida(d.auth_requerida);
        // El servicio del WebSocket necesita saberlo para decidir si abre el
        // socket sin token (instalación sin inicio de sesión).
        MockPLCService.setAuthRequerida(d.auth_requerida);
      }
      // Un backend anterior no manda el campo: se asume servidor, que es el
      // comportamiento de siempre (todo visible).
      setEsVisor(d.es_visor === true);
    } catch {
      setSesion(null);
      setPermisos(null);
      fijarPermisosRuntime(null);
    }
  }, []);

  const cerrarSesion = useCallback(async () => {
    await apiLogout();
    setSesion(null);
    setPermisos(null);
    fijarPermisosRuntime(null);
  }, []);

  // Al arrancar: ¿hay una sesión guardada de antes que siga siendo válida?
  // Los widgets personalizados viven en el SERVIDOR (ver widget_store.py).
  // Se traen una vez al arrancar y se dejan en la caché local, que es lo que
  // leen de forma síncrona el catálogo, el registry y el lienzo. Sin esto,
  // un widget importado desde otra máquina o en otra sesión no aparecería.
  //
  // Depende de la SESIÓN, no sólo del montaje: este contexto se monta en la
  // pantalla de acceso, cuando todavía no hay token, y esa primera llamada se
  // queda sin permiso. Sin volver a pedirlo al entrar, el catálogo se quedaba
  // vacío toda la sesión y los widgets propios no aparecían en la paleta.
  useEffect(() => {
    void sincronizarWidgets();
  }, [sesion?.usuario]);

  // El catálogo puede cambiar a media sesión: al subir un `.zip`, al borrar
  // uno, o al importar un proyecto que trae los suyos. Repintar entonces es
  // la diferencia entre ver el widget y ver una caja vacía hasta recargar.
  useEffect(() => {
    const alCambiar = () => setWidgetsVersion((v) => v + 1);
    window.addEventListener(EVENTO_WIDGETS, alCambiar);
    return () => window.removeEventListener(EVENTO_WIDGETS, alCambiar);
  }, []);

  useEffect(() => {
    void refrescarSesion().finally(() => setComprobandoSesion(false));
  }, [refrescarSesion]);

  // El token puede caducar o ser revocado (un supervisor desactiva la cuenta).
  // `authApi` avisa con este evento y aquí se limpia la sesión sin recargar.
  useEffect(() => {
    const alCaducar = () => {
      setSesion(null);
      setPermisos(null);
      fijarPermisosRuntime(null);
    };
    window.addEventListener('hmi:sesion-caducada', alCaducar);
    return () => window.removeEventListener('hmi:sesion-caducada', alCaducar);
  }, []);

  // Otra pestaña del MISMO navegador puede entrar con otra cuenta. El token
  // vive en `localStorage`, que es compartido por todo el origen, así que esta
  // pestaña empieza a hablar con el servidor como el usuario nuevo sin
  // enterarse: se vio en pruebas con el Diseñador abierto y editable mientras
  // el token ya era el de un operario, y el primer guardado fallando con 403.
  //
  // `storage` sólo llega a las OTRAS pestañas —nunca a la que escribió—, que
  // son exactamente las que hay que avisar. Al refrescar la sesión se
  // recalculan los permisos, y las rutas protegidas reaccionan solas.
  useEffect(() => {
    const alCambiarToken = (e: StorageEvent) => {
      // `key === null` es un `localStorage.clear()`: afecta al token también.
      if (e.key !== null && e.key !== TOKEN_KEY) return;
      void refrescarSesion();
    };
    window.addEventListener('storage', alCambiarToken);
    return () => window.removeEventListener('storage', alCambiarToken);
  }, [refrescarSesion]);

  // ================================================================ //
  // MULTIUSUARIO: proyecto compartido
  // ================================================================ //
  const refrescarPantallas = useCallback(
    async (proyecto: string = proyectoId) => {
      setEstadoPantallas('cargando');
      try {
        const lista = await listarPantallas(proyecto);
        setPantallas(lista);
        setEstadoPantallas('ok');
        return lista;
      } catch (e) {
        setEstadoPantallas('error');
        console.warn('[pantallas] no se pudo pedir la lista:', e);
        // Sin lista, la barra se queda con lo último que sabía. Es preferible
        // a vaciarla: perder las pestañas por un backend que parpadeó
        // asustaría más que un dato de un minuto atrás.
        return null;
      }
    },
    [proyectoId]
  );

  const refrescarProyectos = useCallback(async () => {
    try {
      setProyectos(await listarProyectosHmi());
    } catch {
      // Igual que con las pantallas: mejor la lista de hace un minuto que
      // un selector vacío.
    }
  }, []);

  useEffect(() => {
    void refrescarProyectos();
  }, [refrescarProyectos]);

  const abrirPantalla = useCallback(
    (destino: string) => {
      if (!destino) return;
      setUltimaPantalla(destino, proyectoId);
      setProjectId(destino);
    },
    [proyectoId]
  );

  const abrirProyecto = useCallback(
    (destino: string) => {
      if (!destino || destino === proyectoId) return;
      setUltimoProyecto(destino);
      setProyectoId(destino);
      // Qué pantalla se abre NO se decide aquí: todavía no se sabe cuáles
      // tiene el proyecto destino. De eso se encarga el efecto de abajo, en
      // cuanto llega su lista.
    },
    [proyectoId]
  );

  // La pantalla activa, en una ref, para poder consultarla desde el efecto
  // del proyecto sin que ese efecto se vuelva a disparar cada vez que se
  // cambia de pestaña. Con `projectId` en las dependencias, cambiar de
  // pantalla relanzaría la carga entera del proyecto.
  const projectIdRef = useRef(projectId);
  projectIdRef.current = projectId;

  // ── AL ABRIR UN PROYECTO ──────────────────────────────────────
  //
  // Se piden sus pantallas y se decide cuál mirar:
  //
  //   1. si la que ya está abierta es de este proyecto, no se toca nada
  //      (es el caso normal al arrancar, y evita un salto de pestaña);
  //   2. si no, la última que se estuvo mirando EN ESTE proyecto;
  //   3. y si es la primera vez, la primera de la lista.
  //
  // Un proyecto sin pantallas no debería existir —el servidor no deja borrar
  // la última—, pero si pasara, `projectId` se queda vacío y el Diseñador
  // enseña que no hay nada abierto en vez de intentar cargar "".
  useEffect(() => {
    let vivo = true;
    void (async () => {
      const lista = await refrescarPantallas(proyectoId);
      if (!vivo || !lista) return;
      if (lista.some((p) => p.project_id === projectIdRef.current)) return;
      const recordada = getUltimaPantalla(proyectoId);
      const destino =
      lista.find((p) => p.project_id === recordada) ?? lista[0];
      if (destino) abrirPantalla(destino.project_id);else
      setProjectId('');
    })();
    return () => {
      vivo = false;
    };
  }, [proyectoId, refrescarPantallas, abrirPantalla]);

  // El proyecto guardado en este navegador puede haber desaparecido mientras
  // tanto (otro usuario lo borró). Sin esto, el selector se quedaría
  // señalando a la nada y la barra de pestañas, vacía para siempre.
  useEffect(() => {
    if (proyectos.length === 0) return;
    if (proyectos.some((p) => p.proyecto_id === proyectoId)) return;
    console.warn('[proyecto] «%s» ya no existe; se abre el principal.',
    proyectoId);
    abrirProyecto(PROYECTO_HMI_POR_DEFECTO);
  }, [proyectos, proyectoId, abrirProyecto]);

  // Hidratación de la pantalla activa. Se dispara también al CAMBIAR de
  // pestaña, y por eso el orden importa:
  //
  //   1. `pantallaCargada = ''`  -> el Diseñador deja de guardar AHORA MISMO.
  //   2. se pintan los widgets de la caché local de la pantalla destino, para
  //      que el cambio se vea instantáneo aunque la red tarde.
  //   3. llega el servidor -> widgets y versión reales.
  //   4. `pantallaCargada = projectId` -> se vuelve a permitir guardar.
  //
  // Sin el paso 1, un arrastre a medio guardar podría escribirse en la
  // pantalla equivocada al cambiar de pestaña.
  useEffect(() => {
    let vivo = true;
    setPantallaCargada('');
    setProjectVersion(0);

    // Proyecto recién abierto del que todavía no se sabe la pantalla, o
    // proyecto sin ninguna. Pedir `/pantallas/` sin id sería un 404 y dejaría
    // el Diseñador en "Cargando…" para siempre.
    if (!projectId) {
      setWidgets([]);
      return;
    }

    setWidgets(loadDesign(projectId)?.widgets ?? []);

    void (async () => {
      try {
        const p = await cargarProyecto(projectId);
        if (!vivo) return;
        if (p) {
          setWidgets(p.widgets);
          setProjectVersion(p.version);
        } else {
          // La pantalla ya no existe en el servidor: mejor vacía que con los
          // restos de su caché, que es lo que hacía antes.
          setWidgets([]);
        }
      } catch (e) {
        // `cargarProyecto` ahora propaga los errores del servidor (401, 403,
        // 5xx) en vez de tragárselos y devolver la caché. Aquí hay que
        // capturarlos SÍ O SÍ: sin este catch, un 401 dejaría
        // `setPantallaCargada` sin ejecutar y el Diseñador se quedaría
        // "Cargando…" para siempre, sin decir por qué.
        //
        // De un 401 ya se encarga `fetchAuth`, que limpia el token y emite
        // `hmi:sesion-caducada` para volver al login.
        if (!vivo) return;
        console.warn('[proyecto] no se pudo abrir «%s»:', projectId, e);
      } finally {
        if (vivo) setPantallaCargada(projectId);
      }
    })();

    return () => {
      vivo = false;
    };
  }, [projectId]);

  // Lo último conocido, en refs: el manejador del WebSocket de abajo se
  // registra una vez por dependencias y no puede leer `widgets` ni
  // `projectVersion` de su closure sin volver a suscribirse en cada render.
  const widgetsRef = useRef(widgets);
  widgetsRef.current = widgets;
  const projectVersionRef = useRef(projectVersion);
  projectVersionRef.current = projectVersion;

  // Cambios hechos por OTRA persona. Llegan por el WebSocket, reenviados por
  // RealPLCService como evento del navegador.
  useEffect(() => {
    const alEvento = async (ev: Event) => {
      const msg = (ev as CustomEvent).detail;
      if (!msg) return;

      if (msg.type === 'presence') {
        setPresentes(msg.usuarios ?? []);
        return;
      }

      // Alguien creó, renombró o borró un PROYECTO (el nivel de arriba).
      if (msg.type === 'proyecto.updated') {
        void refrescarProyectos();
        // Crear un proyecto crea también su primera pantalla. Si el proyecto
        // tocado es el que tengo abierto, esa pantalla es una pestaña nueva
        // que tiene que aparecer sin recargar.
        if (msg.proyecto_id === proyectoId) void refrescarPantallas();
        return;
      }

      // Se borró un proyecto entero, con sus pantallas. Si era el mío, no
      // puedo quedarme dentro de algo que ya no existe.
      if (msg.type === 'proyecto.removed') {
        void refrescarProyectos();
        if (msg.proyecto_id === proyectoId) {
          abrirProyecto(PROYECTO_HMI_POR_DEFECTO);
        }
        return;
      }

      // Alguien borró una pantalla. Si era la que yo tenía abierta, no puedo
      // quedarme mirando un diseño que ya no existe: se salta a otra del
      // mismo proyecto (el servidor no deja borrar la última, así que
      // siempre queda alguna).
      if (msg.type === 'project.removed') {
        void (async () => {
          const lista = await refrescarPantallas();
          if (msg.project_id !== projectId) return;
          const destino = lista?.[0];
          if (destino) abrirPantalla(destino.project_id);
        })();
        return;
      }

      if (msg.type === 'project.updated') {
        const accion = msg.cambio?.accion;
        // Cambios que alteran la LISTA (no el contenido de mi pantalla):
        // hay que repintar las pestañas aunque el cambio sea de otra pantalla.
        if (accion === 'proyecto_creado' || accion === 'proyecto_renombrado') {
          void refrescarPantallas();
        }
      }

      if (msg.type === 'project.updated' && msg.project_id === projectId) {
        // El eco de mi propio cambio se ignora: ya lo tengo pintado, y
        // reaplicarlo provocaría un parpadeo mientras arrastro.
        const miNombre = sesion?.usuario ?? '';
        if (miNombre && msg.por === miNombre) {
          setProjectVersion(msg.version);
          return;
        }

        // Aplicación quirúrgica: solo lo que cambió (un widget del PATCH, el
        // id del DELETE o el `diff` del PUT), sin volver a pedir la pantalla.
        // Solo si la versión del evento es la siguiente a la mía: con un
        // hueco (el socket estuvo caído) se recarga entero, que es lo único
        // que garantiza no quedarse a medias.
        const aplicado = versionEncaja(projectVersionRef.current, msg.version)
          ? aplicarCambio({ widgets: widgetsRef.current, canvas: { width: 0, height: 0 } }, msg)
          : null;
        if (aplicado) {
          setWidgets(aplicado.widgets);
        } else {
          // Cambio grande sin diff, backend antiguo o versión desfasada: se
          // recarga entero. Con try/catch porque esto corre dentro de un
          // manejador de evento: una promesa rechazada aquí no la recoge
          // nadie y se pierde en la consola como "unhandled rejection".
          try {
            const p = await cargarProyecto(projectId);
            if (p) {
              setWidgets(p.widgets);
              setProjectVersion(p.version);
              return;
            }
          } catch (e) {
            console.warn('[proyecto] no se pudo recargar tras un cambio:', e);
          }
        }
        setProjectVersion(msg.version);
      }
    };
    window.addEventListener('hmi:ws', alEvento as EventListener);
    return () => window.removeEventListener('hmi:ws', alEvento as EventListener);
  }, [projectId, proyectoId, sesion, refrescarPantallas, refrescarProyectos,
  abrirPantalla, abrirProyecto]);

  const disconnect = useCallback(() => setConnected(false), []);
  const toggleVariable = useCallback((id: string, selected: boolean) => {
    MockPLCService.toggleSelected(id, selected);
  }, []);
  const setUpdateRate = useCallback(
    (updateRate: UpdateRate) =>
    setConfig((c) => ({
      ...c,
      updateRate
    })),
    []
  );
  const setTheme = useCallback(
    (theme: ThemeMode) =>
    setConfig((c) => ({
      ...c,
      theme
    })),
    []
  );
  const setLanguage = useCallback(
    (language: Language) =>
    setConfig((c) => ({
      ...c,
      language
    })),
    []
  );
  const saveConfig = useCallback(() => {
    // emulated persistence
  }, []);
  const t = useMemo(() => createTranslator(config.language), [config.language]);
  const widgetLabel = useCallback(
    (kind: WidgetKind) => {
      if (kind.startsWith('custom:')) {
        return customByKind(kind)?.label ?? zipByKind(kind)?.meta.label ?? kind.replace('custom:', '');
      }
      return widgetLabelFn(config.language, kind as BuiltInWidgetKind);
    },
    [config.language]
  );
  // Las CONSTANTES de faceplate (`constante|<id>`) no entran: solo se
  // ofrecen en los desplegables de parámetros de un faceplate, que las piden
  // aparte (ver components/hmi/custom/faceplate/Constantes.tsx). Siguen en
  // `variables`, que es de donde los widgets leen el valor.
  const selectedVariables = useMemo(
    () => variables.filter((v) => v.selected && !v.id.startsWith('constante|')),
    [variables]
  );
  const proyectoActivo = useMemo(
    () => proyectos.find((p) => p.proyecto_id === proyectoId) ?? null,
    [proyectos, proyectoId]
  );
  const value: AppStore = {
    connected,
    plcIp,
    plcVendor,
    connect,
    disconnect,
    variables,
    plcs,
    selectedVariables,
    toggleVariable,
    config,
    setUpdateRate,
    setTheme,
    setLanguage,
    saveConfig,
    isDark,
    language: config.language,
    t,
    widgetLabel,
    sesion,
    permisos,
    refrescarSesion,
    cerrarSesion,
    authRequerida,
    comprobandoSesion,
    esVisor,
    presentes,
    estadoPantallas,
    proyectoId,
    proyectos,
    proyectoActivo,
    refrescarProyectos,
    abrirProyecto,
    projectId,
    projectVersion,
    setProjectVersion,
    pantallaCargada,
    pantallas,
    refrescarPantallas,
    abrirPantalla,
    widgetsVersion,
    widgets,
    setWidgets
  };
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
export function useAppStore(): AppStore {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error('useAppStore must be used within AppStoreProvider');
  return ctx;
}