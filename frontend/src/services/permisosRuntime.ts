// =========================================================================
// permisosRuntime.ts
// Lo que ESTA cuenta puede hacer en el runtime: abrir la ventana de «Nueva
// receta», escribir en un campo de receta, abrir un faceplate, ver un widget.
//
// DE DÓNDE SALE
//
//   Lo decide un Supervisor en Cuentas → «Permisos en el runtime», por
//   categoría y por cuenta, y el servidor lo entrega ya resuelto en
//   `GET /auth/me` (campo `runtime`). No se configura en los widgets: quien
//   se queda con la planta puede darle o quitarle algo a un operador sin
//   abrir el Diseñador.
//
// POR QUÉ ES UN MÓDULO Y NO ESTADO DE REACT
//
//   Lo preguntan sitios que no son componentes —`ejecutarAccion()` antes de
//   abrir un faceplate— y cientos de widgets a la vez (cada «Campo de
//   receta» de una pantalla de 150). Un contexto volvería a dibujarlos
//   todos por cualquier cambio de sesión; aquí cada uno se suscribe y solo
//   se redibuja cuando cambian los permisos.
//
// SE APLICA EN CALIENTE
//
//   Cuando alguien cambia los permisos (o la categoría de una cuenta), el
//   servidor avisa por el WebSocket (`config.updated` · `permisos`) y este
//   módulo vuelve a preguntar. Nadie tiene que salir y volver a entrar.
//
// ESTO ES COMODIDAD, NO SEGURIDAD
//
//   Que la ventana no se abra o el campo no deje teclear evita el paseo
//   hasta el error. Lo que de verdad lo impide está en el servidor: escribir
//   en el PLC, crear / modificar / eliminar una receta y reconocer una
//   alarma se vuelven a comprobar allí.
// =========================================================================
import { createContext, useContext, useSyncExternalStore } from 'react';
import { fetchAuth, getToken } from './authApi';

/** Las acciones del catálogo (`app/core/permisos_store.py`). */
export type ClavePermiso =
  | 'receta.crear'
  | 'receta.guardar'
  | 'receta.cargar'
  | 'receta.eliminar'
  | 'receta.escribir'
  | 'plc.escribir'
  | 'faceplate.abrir'
  | 'alarma.reconocer';

/** Cómo queda un widget concreto para esta cuenta. */
export type EstadoWidget = 'oculto' | 'bloqueado';

export interface PermisosRuntime {
  acciones: Record<string, boolean>;
  /** pantalla -> id del widget -> estado. Solo lo que NO es normal. */
  widgets: Record<string, Record<string, EstadoWidget>>;
  revision?: number;
}

// `null` = no hay nada que aplicar: sin sesión (instalación sin inicio de
// sesión) o un servidor anterior que no manda el campo. Entonces todo vale,
// que es lo que pasaba antes de que esto existiera.
let actual: PermisosRuntime | null = null;
let version = 0;
const oyentes = new Set<() => void>();

function avisar(): void {
  version += 1;
  oyentes.forEach((fn) => fn());
}

/** Lo pone la sesión al entrar (y lo quita al salir, con `null`). */
export function fijarPermisosRuntime(p: PermisosRuntime | null | undefined): void {
  const nuevo =
    p && typeof p === 'object'
      ? { acciones: p.acciones ?? {}, widgets: p.widgets ?? {}, revision: p.revision }
      : null;
  if (JSON.stringify(nuevo) === JSON.stringify(actual)) return;
  actual = nuevo;
  avisar();
}

/**
 * ¿Esta cuenta puede hacer esto?
 *
 * Una clave que el servidor no manda cuenta como SÍ: un servidor más viejo
 * que esta vista no puede dejar a nadie sin trabajar por un permiso que él
 * no conoce (y que, por lo mismo, tampoco va a exigir).
 */
export function puede(clave: ClavePermiso): boolean {
  if (!actual) return true;
  return actual.acciones[clave] !== false;
}

/** `'oculto'`, `'bloqueado'` o `undefined` (normal) para ese widget. */
export function estadoDeWidget(
  pantalla: string | null | undefined,
  widgetId: string
): EstadoWidget | undefined {
  if (!actual || !pantalla) return undefined;
  return actual.widgets[pantalla]?.[widgetId];
}

/** ¿Hay algún widget restringido en esa pantalla? Para no filtrar en balde. */
export function hayWidgetsRestringidos(pantalla: string | null | undefined): boolean {
  return !!(actual && pantalla && actual.widgets[pantalla]);
}

// ─── Lo que se le dice a quien no puede ──────────────────────────

const QUE_ES: Record<ClavePermiso, string> = {
  'receta.crear': 'crear recetas',
  'receta.guardar': 'guardar ni modificar recetas',
  'receta.cargar': 'cargar recetas',
  'receta.eliminar': 'eliminar recetas',
  'receta.escribir': 'escribir en los campos de receta',
  'plc.escribir': 'escribir en el PLC',
  'faceplate.abrir': 'abrir faceplates',
  'alarma.reconocer': 'reconocer alarmas',
};

/** El aviso, igual en todas partes: qué no puede y quién se lo da. */
export function motivoSinPermiso(clave: ClavePermiso): string {
  return `Tu cuenta no tiene permiso para ${QUE_ES[clave]}. Lo da un Supervisor en Cuentas → Permisos en el runtime.`;
}

// ─── Para React ──────────────────────────────────────────────────

function suscribir(fn: () => void): () => void {
  oyentes.add(fn);
  return () => oyentes.delete(fn);
}

/**
 * Cambia cuando cambian los permisos. Quien lo usa se vuelve a dibujar y
 * pregunta de nuevo con `puede()` / `estadoDeWidget()`.
 */
export function useRevisionPermisos(): number {
  return useSyncExternalStore(suscribir, () => version, () => version);
}

/** `puede(clave)`, al día. */
export function usePuede(clave: ClavePermiso): boolean {
  useRevisionPermisos();
  return puede(clave);
}

/**
 * «Esto es el runtime», para lo que se dibuja SIN poder operarse.
 *
 * Una pantalla empotrada sabe si se opera (`interactivo`), y con eso basta
 * para casi todo. Pero la miniatura de una Tarjeta de Acceso no se opera ni
 * en el runtime ni en el Diseñador, y solo en el runtime tiene que respetar
 * lo oculto: en el Diseñador se está editando el diseño entero. La Vista
 * Previa envuelve lo suyo con este contexto y la pantalla empotrada lo lee.
 */
export const ContextoRuntime = createContext(false);
export const useEnRuntime = (): boolean => useContext(ContextoRuntime);

// ─── Mantenerse al día ───────────────────────────────────────────

let pidiendo: Promise<void> | null = null;

/** Vuelve a preguntarle al servidor qué le toca a esta cuenta. */
export function refrescarPermisosRuntime(): Promise<void> {
  if (pidiendo) return pidiendo;
  if (!getToken()) return Promise.resolve();
  pidiendo = fetchAuth('/permisos/mios')
    .then((d) => fijarPermisosRuntime(d?.runtime ?? null))
    .catch(() => {
      // Sin respuesta se deja lo que hubiera: lo que no se puede, el
      // servidor lo va a seguir rechazando igual.
    })
    .finally(() => {
      pidiendo = null;
    });
  return pidiendo;
}

try {
  window.addEventListener('hmi:ws', ((ev: CustomEvent) => {
    const m = ev.detail;
    if (m?.type === 'config.updated' && m.recurso === 'permisos') {
      void refrescarPermisosRuntime();
    }
  }) as EventListener);
} catch {
  /* sin `window` (pruebas) */
}
