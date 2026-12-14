// =========================================================================
// proyectoStorage.ts
// Los PROYECTOS del HMI: el nivel que agrupa pantallas.
//
// EL LIO DE NOMBRES, DICHO DE FRENTE
// Cuando solo habia un nivel, a cada PANTALLA se la llamaba "proyecto": de
// ahi `projectId`, `hmi.design.<projectId>` y el evento `project.updated`.
// Al aparecer un nivel de verdad por encima se decidio no renombrar aquello
// —esta escrito en el lock, en el WebSocket y en la cache de cada
// navegador— y poner la frontera donde se lee, que es la API:
//
//   /pantallas   -> una pantalla   (designStorage.ts, `projectId`)
//   /proyectos   -> un PROYECTO    (este fichero,     `proyectoId`)
//
// QUE ES UN PROYECTO
// Un HMI distinto: sus pantallas, su numeracion empezando por 1, y nada que
// ver con las del de al lado. Flujos, alarmas y recetas NO se separan: no
// cuelgan del diseno sino de los tags del PLC.
//
// UN PROYECTO NUNCA ESTA VACIO
// Al crearlo, el servidor crea tambien su primera pantalla, y no deja borrar
// la ultima que le quede. Un proyecto sin pantallas seria una pestana en la
// que no se puede ni soltar un widget.
// =========================================================================
import { fetchAuth } from '../services/authApi';
import { descargarJson, hoy, leerJsonDeFichero } from './descargas';
import { RealPLCService } from '../services/RealPLCService';
import { baseDeRecetas } from '../services/recetaEnlace';

/** Proyecto que el backend garantiza que existe. No se puede borrar. */
export const PROYECTO_HMI_POR_DEFECTO = 'principal';

export interface ProyectoHmi {
  proyecto_id: string;
  nombre: string;
  /** Cuando se creo. Es lo que da el orden del selector. */
  creado_en?: string;
  actualizado_en: string;
  actualizado_por: string;
  /** Cuantas pantallas tiene. Lo calcula el servidor al listar. */
  num_pantallas: number;
}

// ===================================================================== //
// Preferencia local: en que proyecto estaba
// ===================================================================== //
//
// Es una preferencia de ESTE navegador, no configuracion compartida: dos
// personas pueden estar trabajando en proyectos distintos de la misma
// instalacion, y al recargar cada una debe volver al suyo. Por eso no vive
// en el servidor.
const PROYECTO_KEY = 'hmi.proyecto.ultimo';

export function getUltimoProyecto(): string {
  try {
    return localStorage.getItem(PROYECTO_KEY) ?? PROYECTO_HMI_POR_DEFECTO;
  } catch {
    return PROYECTO_HMI_POR_DEFECTO;
  }
}

export function setUltimoProyecto(proyectoId: string): void {
  try {
    if (proyectoId) localStorage.setItem(PROYECTO_KEY, proyectoId);
  } catch {
    /* sin storage: se abrira el proyecto por defecto */
  }
}

/**
 * Convierte un nombre escrito por una persona en un `proyecto_id` valido.
 *
 * El backend valida contra `^[A-Za-z0-9_-]{1,64}$`, y ademas este id se
 * antepone al de cada pantalla del proyecto, asi que se recorta a 32: un id
 * larguisimo dejaria sin sitio al nombre de la pantalla.
 */
export function idDesdeNombreProyecto(nombre: string): string {
  const base = (nombre || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')   // quita acentos
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 32);
  return base || `proyecto_${Date.now().toString(36)}`;
}

// ===================================================================== //
// Servidor
// ===================================================================== //
/** Todos los proyectos, ordenados como los pinta el selector. */
export async function listarProyectosHmi(): Promise<ProyectoHmi[]> {
  const d = await fetchAuth('/proyectos');
  return d.proyectos ?? [];
}

/**
 * Crea un proyecto y su primera pantalla, en una sola llamada.
 *
 * Si el id derivado del nombre ya existe se le anade un sufijo en vez de
 * fallar: llamar "Linea 2" a dos proyectos es perfectamente razonable, y que
 * el segundo rebote con "ya existe" seria hacerle pagar al usuario un detalle
 * de implementacion que no eligio.
 */
export async function crearProyectoHmi(
  nombre: string,
  pantallaNombre = 'Pantalla 1'
): Promise<ProyectoHmi & { pantalla?: { project_id: string; nombre: string } }> {
  const base = idDesdeNombreProyecto(nombre);
  let intento = base;
  for (let i = 2; i <= 50; i++) {
    try {
      const d = await fetchAuth('/proyectos', {
        method: 'POST',
        body: JSON.stringify({
          proyecto_id: intento,
          nombre,
          pantalla_nombre: pantallaNombre,
        }),
      });
      return {
        proyecto_id: d.proyecto_id,
        nombre: d.nombre,
        creado_en: d.creado_en,
        actualizado_en: d.actualizado_en,
        actualizado_por: d.actualizado_por,
        num_pantallas: d.num_pantallas ?? 1,
        pantalla: d.pantalla,
      };
    } catch (e: any) {
      // 409 = id repetido. Cualquier otro error (403, 503...) se propaga:
      // reintentar con otro nombre no lo arreglaria y solo haria 50 llamadas.
      if (e?.status !== 409) throw e;
      intento = `${base}_${i}`.slice(0, 32);
    }
  }
  throw new Error('No se pudo encontrar un identificador libre para el proyecto.');
}

/** Cambia la etiqueta visible. El `proyecto_id` no cambia nunca. */
export async function renombrarProyectoHmi(
  proyectoId: string,
  nombre: string
): Promise<ProyectoHmi> {
  const d = await fetchAuth(`/proyectos/${encodeURIComponent(proyectoId)}`, {
    method: 'PATCH',
    body: JSON.stringify({ nombre }),
  });
  return d as ProyectoHmi;
}

/**
 * Borra un proyecto Y TODAS SUS PANTALLAS. Exige rol Supervisor.
 *
 * Devuelve los ids de las pantallas que se llevo por delante, para poder
 * limpiar sus caches locales: si no, reaparecerian en el siguiente arranque
 * como fantasmas de un diseno que ya no existe en ningun servidor.
 */
export async function borrarProyectoHmi(proyectoId: string): Promise<string[]> {
  const d = await fetchAuth(`/proyectos/${encodeURIComponent(proyectoId)}`, {
    method: 'DELETE',
  });
  const borradas: string[] = d.pantallas_borradas ?? [];
  try {
    localStorage.removeItem(`hmi.design.ultima.${proyectoId}`);
  } catch {
    /* la preferencia local es prescindible */
  }
  return borradas;
}

// ===================================================================== //
// Exportar / importar
// ===================================================================== //
//
// QUE VIAJA EN EL FICHERO
// El proyecto, sus pantallas con sus widgets y la DEFINICION de los widgets
// personalizados que use. Sin lo ultimo, abrir el proyecto en otro equipo
// dejaria cajas vacias donde habia un widget, sin ningun error que lo
// explicara.
//
// SI viajan TODAS las variables INTERNAS del equipo (no solo las enlazadas:
// quien disena alli las va a necesitar), y los PLC con su catalogo de
// variables y su lista de escritura con limites. Los VALORES del PLC no
// viajan: existen porque existe el automata. Y viaja la seleccion de
// variables de Configuracion, que vive en este navegador (localStorage) y
// por eso la pone y la lee la vista, no el servidor.
//
// NO viajan alarmas, recetas, flujos ni conexiones a base de datos: son de la
// instalacion, no del diseno. Para mover una instalacion entera esta la copia
// de seguridad de Configuracion.

export interface ProyectoExportado {
  formato: string;
  version: number;
  exportado_en?: string;
  exportado_por?: string;
  proyecto: { proyecto_id: string; nombre: string };
  pantallas: unknown[];
  widgets_personalizados: unknown[];
  /**
   * Las variables INTERNAS a las que estan enlazados los widgets.
   *
   * Opcional a proposito: un fichero exportado antes de que existieran no lo
   * trae, y tiene que seguir importandose igual.
   */
  variables_internas?: unknown[];
  /** PLC dados de alta (sin contrasenas), con `tags` y `escritura`. */
  plcs?: unknown[];
  /** Carpetas de la barra de pestanas y en cual cae cada pantalla. */
  grupos?: { grupos?: unknown[]; asignaciones?: Record<string, string> };
  /**
   * Flujos: conexiones a BD (sin contrasena), grupos de historizacion y
   * consultas guardadas (servidor), mas el dibujo del lienzo (`lienzo`),
   * que vive en este navegador y lo pone/aplica la vista.
   */
  flujos?: {
    conexiones?: unknown[];
    grupos?: unknown[];
    consultas?: unknown[];
    lienzo?: LienzoFlujos;
  };
  /** Cuentas, reglas de alarma y recetas de las bases del HMI. */
  datos_bd?: {
    db_id?: string;
    tablas?: Record<string, unknown[]>;
    bases?: Record<string, Record<string, unknown[]>>;
  };
  /** Constantes de los faceplates de este proyecto. */
  constantes?: unknown[];
  /** Categorias de la paleta de widgets y donde va cada widget. */
  categorias?: { categorias?: unknown[]; asignaciones?: Record<string, string> };
  /**
   * Seleccion de variables de Configuracion (`<plc>|<tag>` -> marcada).
   * La pone la vista al descargar y la aplica al importar: el servidor no la
   * conoce, vive en el navegador.
   */
  seleccion_variables?: Record<string, boolean>;
}

/** El dibujo del lienzo de Flujos, tal como lo guarda FlowEditor. */
export interface LienzoFlujos {
  nodes: Array<{ id: string; type: string; config?: Record<string, unknown>; [k: string]: unknown }>;
  connections: Array<{ id: string; from: string; to: string; [k: string]: unknown }>;
}

/** Misma clave que usa FlowEditor para guardar el lienzo. */
const CLAVE_LIENZO_FLUJOS = 'srx_flow_editor';

/** Un PLC del fichero que no se pudo dar de alta, y por que. */
export interface PlcOmitido {
  plc_id: string;
  motivo: string;
}

/** Una variable del fichero cuyo tipo NO coincide con el de aqui. */
export interface ConflictoVariable {
  nombre: string;
  tipo_aqui?: string;
  tipo_del_fichero?: string;
  error?: string;
}

export interface ResultadoImportacion {
  proyecto_id: string;
  nombre: string;
  num_pantallas: number;
  /** Pantallas que cambiaron de id porque ya habia una con el suyo. */
  renombradas: Record<string, string>;
  widgets_importados: string[];
  widgets_ya_existentes: string[];
  widgets_con_error: string[];
  /** Variables internas que no habia aqui y se han creado. */
  variables_importadas: string[];
  /** Las que ya existian: se respeta la de este equipo, no se pisa. */
  variables_ya_existentes: string[];
  /**
   * Las que existen aqui con OTRO tipo.
   *
   * Hay que ensenarlas. El widget se enlaza igual —la clave es el nombre— y
   * mostrara algo sin sentido sin dar ningun error: una consigna que alli era
   * un decimal y aqui es un si/no. Es el unico caso de la importacion en que
   * callarse hace dano.
   */
  variables_en_conflicto: ConflictoVariable[];
  /** PLC dados de alta a partir del fichero. */
  plcs_creados: string[];
  /** PLC que ya estaban aqui (mismo endpoint) y se reutilizan. */
  plcs_ya_existentes: string[];
  /** PLC que no se pudieron crear (un Rexroth sin contrasena, p. ej.). */
  plcs_omitidos: PlcOmitido[];
  /** Ids de PLC que cambiaron (ya habia otro con ese id). Enlaces reescritos. */
  plcs_renombrados: Record<string, string>;
  /** Cuantos PLC adoptaron el catalogo de variables del fichero. */
  catalogos_importados: number;
  /** Tags habilitados para escritura que no lo estaban aqui. */
  escritura_habilitada: number;
  /** Constantes de faceplate creadas, y las que cambiaron de id (enlaces ya reescritos). */
  constantes_importadas: string[];
  constantes_renombradas: Record<string, string>;
  constantes_en_conflicto: Array<{ id: string; nombre?: string; error?: string }>;
  /** Categorias propias de la paleta recreadas y widgets colocados. */
  categorias_importadas: number;
  widgets_categorizados: number;
  /** Carpetas de la barra recreadas en el proyecto importado. */
  grupos_importados: number;
  /** Pantallas colocadas en su carpeta. */
  pantallas_agrupadas: number;
  /** Flujos: conexiones a BD que entraron (desactivadas, sin contrasena). */
  conexiones_nuevas: string[];
  conexiones_existentes: string[];
  /** `db_id` del fichero -> `db_id` aqui, cuando ya habia otra base con ese id. */
  conexiones_renombradas: Record<string, string>;
  grupos_historian_nuevos: string[];
  grupos_historian_existentes: string[];
  /** Grupos pasados de una conexión importada sin contraseña a la que sí sirve. */
  grupos_historian_reapuntados: Array<{ grupo_id: string; de: string; a: string }>;
  consultas_nuevas: string[];
  consultas_existentes: string[];
  flujos_omitidos: Array<{ tipo: string; id: string; motivo: string }>;
  /** Alarmas y recetas: informe de la migracion a la base de aqui. */
  datos_bd: {
    ok: boolean;
    db_id: string;
    /** La base en la que entraron las recetas (la de quien importa). */
    db_recetas: string;
    mensaje: string;
    totales: {
      insertadas?: number;
      reutilizadas?: number;
      actualizadas?: number;
      distintas?: number;
      omitidas?: number;
    };
    tablas: Array<{
      tabla: string;
      insertadas: number;
      reutilizadas: number;
      /** De las que ya existían: las que se pusieron como en el proyecto. */
      actualizadas?: number;
      /** De las que ya existían: las que aquí son distintas y no se tocaron. */
      distintas?: number;
      omitidas: number;
      avisos?: string[];
    }>;
    /**
     * Columnas que a la base de aqui le faltan y el HMI no pudo anadir (su
     * usuario no tiene permiso de estructura). La vista ofrece anadirlas con
     * una cuenta de administrador (`PonerBaseAlDia`).
     */
    esquema_pendiente: Array<{ tabla: string; columna: string; sql: string }>;
  };
  /**
   * Los widgets de receta guardan el id de su receta y de su elemento, y al
   * importar esos ids cambian: aqui va cuantos se reenlazaron a las recetas
   * de ESTE equipo y lo que conviene decir.
   */
  recetas_enlazadas: {
    /** De que base del fichero se tomaron las recetas ('' = no traia). */
    base: string;
    /** Widgets con su receta reenlazada. */
    recetas: number;
    /** Variables `receta:<r>:<e>` reenlazadas. */
    enlaces: number;
    /** Apuntaban a algo que el fichero no trae: se dejaron sin receta. */
    sin_destino: number;
    /** Su receta venia pero no entro en la base de aqui. */
    sin_importar: number;
    pantallas: number;
    /** Bases del fichero cuyas recetas no se trajeron (el proyecto no las usa). */
    no_importadas: string[];
    /** Recetas que ya estaban aqui con elementos que el fichero no trae. */
    sobrantes: Array<{ receta: string; elementos: string[] }>;
    /** Recetas de la base de aqui que el fichero no trae (no se tocan). */
    solo_aqui: string[];
  };
  /** Permisos del runtime que traia el fichero: que entro y que se respeto. */
  permisos: {
    widgets: number;
    categorias: string[];
    categorias_respetadas: string[];
    cuentas: string[];
    cuentas_respetadas: string[];
  };
}

/**
 * Pide el documento del proyecto. Es el contenido del fichero.
 *
 * `db_recetas` es la base con la que ESTE navegador trabaja las recetas: los
 * widgets guardan ids de esa base, y apuntarlo en el fichero es lo que deja
 * saber, al importar, de cual de las bases exportadas son.
 */
export async function exportarProyecto(
  proyectoId: string
): Promise<ProyectoExportado> {
  const base = baseDeRecetas();
  const q = base ? `?db_recetas=${encodeURIComponent(base)}` : '';
  return fetchAuth(`/proyectos/${encodeURIComponent(proyectoId)}/exportar${q}`);
}

/** Nombre del fichero: reconocible en la carpeta de Descargas dentro de un mes. */
export function nombreDeFichero(nombreProyecto: string): string {
  return `proyecto-${idDesdeNombreProyecto(nombreProyecto)}-${hoy()}.json`;
}

/**
 * Descarga el proyecto como fichero, donde el usuario elija guardarlo.
 *
 * Devuelve el nombre con el que se guardo.
 */
export async function descargarProyecto(
  proyectoId: string,
  nombreProyecto: string
): Promise<string> {
  const doc = await exportarProyecto(proyectoId);
  // La seleccion de Configuracion es de este navegador: el servidor no la
  // tiene, asi que se anade aqui, justo antes de escribir el fichero.
  doc.seleccion_variables = RealPLCService.seleccionActual();
  // Lo mismo con el dibujo del lienzo de Flujos.
  const lienzo = leerLienzoFlujos();
  if (lienzo) doc.flujos = { ...(doc.flujos ?? {}), lienzo };
  return descargarJson(doc, nombreDeFichero(nombreProyecto || proyectoId));
}

/**
 * Lee un fichero elegido por el usuario y comprueba que sea un proyecto.
 *
 * Las comprobaciones se hacen AQUI ademas de en el servidor a proposito: es
 * la diferencia entre "ese fichero no es un proyecto" al instante y esperar a
 * que suban 8 MB para recibir un 400.
 */
export function leerFicheroDeProyecto(archivo: File): Promise<ProyectoExportado> {
  return leerJsonDeFichero<ProyectoExportado>(
    archivo,
    'psicore.proyecto',
    'Este fichero no es un proyecto exportado desde la aplicacion. Debe ser ' +
      'el .json que genera «Exportar proyecto».'
  );
}

/** Crea un proyecto nuevo a partir del documento. Nunca sobrescribe nada. */
export async function importarProyecto(
  doc: ProyectoExportado,
  nombre?: string
): Promise<ResultadoImportacion> {
  // Las recetas del proyecto entran en la base con la que ESTE navegador
  // trabaja las recetas (la de la vista de Recetas): es donde se van a
  // buscar y de donde las leen los widgets. Solo lo sabe el navegador.
  const params = new URLSearchParams();
  if (nombre) params.set('nombre', nombre);
  const baseRecetas = baseDeRecetas();
  if (baseRecetas) params.set('db_recetas', baseRecetas);
  const q = params.toString() ? `?${params.toString()}` : '';
  const d = await fetchAuth(`/proyectos/importar${q}`, {
    method: 'POST',
    body: JSON.stringify(doc),
  });
  return {
    proyecto_id: d.proyecto_id,
    nombre: d.nombre,
    num_pantallas: d.num_pantallas ?? 0,
    renombradas: d.renombradas ?? {},
    widgets_importados: d.widgets_importados ?? [],
    widgets_ya_existentes: d.widgets_ya_existentes ?? [],
    widgets_con_error: d.widgets_con_error ?? [],
    variables_importadas: d.variables_importadas ?? [],
    variables_ya_existentes: d.variables_ya_existentes ?? [],
    variables_en_conflicto: d.variables_en_conflicto ?? [],
    plcs_creados: d.plcs_creados ?? [],
    plcs_ya_existentes: d.plcs_ya_existentes ?? [],
    plcs_omitidos: d.plcs_omitidos ?? [],
    plcs_renombrados: d.plcs_renombrados ?? {},
    catalogos_importados: d.catalogos_importados ?? 0,
    escritura_habilitada: d.escritura_habilitada ?? 0,
    constantes_importadas: d.constantes_importadas ?? [],
    constantes_renombradas: d.constantes_renombradas ?? {},
    constantes_en_conflicto: d.constantes_en_conflicto ?? [],
    categorias_importadas: d.categorias_importadas ?? 0,
    widgets_categorizados: d.widgets_categorizados ?? 0,
    grupos_importados: d.grupos_importados ?? 0,
    pantallas_agrupadas: d.pantallas_agrupadas ?? 0,
    conexiones_nuevas: d.conexiones_nuevas ?? [],
    conexiones_existentes: d.conexiones_existentes ?? [],
    conexiones_renombradas: d.conexiones_renombradas ?? {},
    grupos_historian_nuevos: d.grupos_historian_nuevos ?? [],
    grupos_historian_existentes: d.grupos_historian_existentes ?? [],
    grupos_historian_reapuntados: d.grupos_historian_reapuntados ?? [],
    consultas_nuevas: d.consultas_nuevas ?? [],
    consultas_existentes: d.consultas_existentes ?? [],
    flujos_omitidos: d.flujos_omitidos ?? [],
    datos_bd: {
      ok: Boolean(d.datos_bd?.ok),
      db_id: d.datos_bd?.db_id ?? '',
      db_recetas: d.datos_bd?.db_recetas ?? d.datos_bd?.db_id ?? '',
      mensaje: d.datos_bd?.mensaje ?? '',
      totales: d.datos_bd?.totales ?? {},
      tablas: d.datos_bd?.tablas ?? [],
      esquema_pendiente: d.datos_bd?.esquema_pendiente ?? [],
    },
    recetas_enlazadas: {
      base: d.recetas_enlazadas?.base ?? '',
      recetas: d.recetas_enlazadas?.recetas ?? 0,
      enlaces: d.recetas_enlazadas?.enlaces ?? 0,
      sin_destino: d.recetas_enlazadas?.sin_destino ?? 0,
      sin_importar: d.recetas_enlazadas?.sin_importar ?? 0,
      pantallas: d.recetas_enlazadas?.pantallas ?? 0,
      no_importadas: d.recetas_enlazadas?.no_importadas ?? [],
      sobrantes: d.recetas_enlazadas?.sobrantes ?? [],
      solo_aqui: d.recetas_enlazadas?.solo_aqui ?? [],
    },
    permisos: {
      widgets: d.permisos?.widgets ?? 0,
      categorias: d.permisos?.categorias ?? [],
      categorias_respetadas: d.permisos?.categorias_respetadas ?? [],
      cuentas: d.permisos?.cuentas ?? [],
      cuentas_respetadas: d.permisos?.cuentas_respetadas ?? [],
    },
  };
}

function leerLienzoFlujos(): LienzoFlujos | null {
  try {
    const raw = localStorage.getItem(CLAVE_LIENZO_FLUJOS);
    if (!raw) return null;
    const d = JSON.parse(raw);
    if (!d || !Array.isArray(d.nodes)) return null;
    return { nodes: d.nodes, connections: Array.isArray(d.connections) ? d.connections : [] };
  } catch {
    return null;
  }
}

/**
 * Anade al lienzo de Flujos de este navegador los nodos que traia el
 * fichero. Se MEZCLA con lo que haya: un nodo cuyo id ya exista aqui entra
 * con otro id (y sus cables con el). Los `db_id` que el servidor renombro
 * al importar se traducen en la configuracion de los nodos, para que el
 * dibujo apunte a la conexion que de verdad entro. Devuelve cuantos nodos
 * se anadieron.
 */
export function aplicarLienzoImportado(
  doc: ProyectoExportado,
  conexionesRenombradas: Record<string, string>
): number {
  const traido = doc.flujos?.lienzo;
  if (!traido || !Array.isArray(traido.nodes) || traido.nodes.length === 0) return 0;
  const actual = leerLienzoFlujos() ?? { nodes: [], connections: [] };
  const ocupados = new Set(actual.nodes.map((n) => n.id));
  const mapaIds: Record<string, string> = {};
  const nuevos: LienzoFlujos['nodes'] = [];
  let n = 0;
  for (const nodo of traido.nodes) {
    if (!nodo || typeof nodo.id !== 'string') continue;
    let id = nodo.id;
    let i = 2;
    while (ocupados.has(id)) id = `${nodo.id}_imp${i++}`;
    ocupados.add(id);
    mapaIds[nodo.id] = id;
    const config: Record<string, unknown> = { ...(nodo.config ?? {}) };
    const dbId = typeof config.db_id === 'string' ? config.db_id : '';
    if (dbId && conexionesRenombradas[dbId]) config.db_id = conexionesRenombradas[dbId];
    // Un nodo recien llegado no ha "guardado" nada aqui todavia.
    nuevos.push({ ...nodo, id, config, status: 'idle', statusMsg: undefined });
    n += 1;
  }
  const cables = (traido.connections ?? [])
    .filter((c) => c && mapaIds[c.from] && mapaIds[c.to])
    .map((c) => ({ ...c, id: `${c.id}_${Date.now()}`, from: mapaIds[c.from], to: mapaIds[c.to] }));
  try {
    localStorage.setItem(
      CLAVE_LIENZO_FLUJOS,
      JSON.stringify({ nodes: [...actual.nodes, ...nuevos], connections: [...actual.connections, ...cables] })
    );
  } catch {
    return 0;
  }
  return n;
}

/**
 * Aplica en este navegador la seleccion de variables que traia el fichero,
 * con los ids de PLC ya traducidos si el servidor los renombro. Devuelve
 * cuantas marcas cambiaron. Se llama DESPUES de importar, cuando ya se
 * sabe que ids tienen los PLC aqui.
 */
export function aplicarSeleccionImportada(
  doc: ProyectoExportado,
  renombrados: Record<string, string>
): number {
  const origen = doc.seleccion_variables;
  if (!origen || typeof origen !== 'object') return 0;
  const traducida: Record<string, boolean> = {};
  for (const [clave, sel] of Object.entries(origen)) {
    const sep = clave.indexOf('|');
    if (sep < 0) continue;
    const plc = clave.slice(0, sep);
    const tag = clave.slice(sep + 1);
    traducida[`${renombrados[plc] ?? plc}|${tag}`] = sel;
  }
  return RealPLCService.aplicarSeleccion(traducida);
}
