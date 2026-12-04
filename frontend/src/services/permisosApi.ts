// =========================================================================
// permisosApi.ts
// La configuración de los permisos del RUNTIME (Cuentas → «Permisos en el
// runtime»): qué puede hacer cada categoría y cada cuenta al operar.
//
//   GET    /permisos                        catálogo + configuración
//   PUT    /permisos/categorias/{categoria} cambiar una categoría
//   PUT    /permisos/cuentas/{usuario}      lo propio de una cuenta
//   DELETE /permisos/cuentas/{usuario}      la cuenta vuelve a su categoría
//   POST   /permisos/restablecer            todo de fábrica
//
// Leer exige `Administradores`; cambiar, `Supervisor`. Lo aplica el
// servidor: esconder el interruptor no es lo que lo impide.
//
// El modelo y el porqué están en `app/core/permisos_store.py`. Lo que le
// toca a la cuenta que está usando ESTA pantalla es otra cosa y vive en
// `permisosRuntime.ts`.
// =========================================================================
import { fetchAuth, Rol } from './authApi';

/** Una acción del catálogo. */
export interface AccionPermiso {
  clave: string;
  /** «Recetas» | «Operación»: bajo qué título se enseña. */
  grupo: string;
  nombre: string;
  detalle: string;
  /** Categorías que la tienen de fábrica. */
  por_defecto: string[];
}

/** Cómo queda un widget concreto. `normal` solo vale en una cuenta. */
export type EstadoDeWidget = 'oculto' | 'bloqueado' | 'normal';

/** pantalla -> id del widget -> estado. */
export type WidgetsRestringidos = Record<string, Record<string, EstadoDeWidget>>;

export interface PermisosDeCategoria {
  /** `true` en Supervisor: lo puede todo y no se cambia. */
  fija: boolean;
  /** Lo que vale HOY cada acción. */
  acciones: Record<string, boolean>;
  /** Lo que valdría de fábrica (para marcar lo que se ha cambiado). */
  de_fabrica: Record<string, boolean>;
  widgets: WidgetsRestringidos;
}

export interface PermisosDeCuenta {
  /** Solo lo que esta cuenta tiene DISTINTO de su categoría. */
  acciones: Record<string, boolean>;
  widgets: WidgetsRestringidos;
}

export interface DocumentoPermisos {
  revision: number;
  roles: Rol[];
  catalogo: AccionPermiso[];
  categorias: Record<string, PermisosDeCategoria>;
  cuentas: Record<string, PermisosDeCuenta>;
}

export interface CambioPermisos {
  acciones?: Record<string, boolean>;
  widgets?: WidgetsRestringidos;
}

export function leerPermisos(): Promise<DocumentoPermisos> {
  return fetchAuth('/permisos');
}

export function fijarPermisosDeCategoria(
  categoria: string,
  cambio: CambioPermisos
): Promise<DocumentoPermisos> {
  return fetchAuth(`/permisos/categorias/${encodeURIComponent(categoria)}`, {
    method: 'PUT',
    body: JSON.stringify(cambio),
  });
}

export function fijarPermisosDeCuenta(
  usuario: string,
  cambio: CambioPermisos
): Promise<DocumentoPermisos> {
  return fetchAuth(`/permisos/cuentas/${encodeURIComponent(usuario)}`, {
    method: 'PUT',
    body: JSON.stringify(cambio),
  });
}

export function quitarPermisosDeCuenta(usuario: string): Promise<DocumentoPermisos> {
  return fetchAuth(`/permisos/cuentas/${encodeURIComponent(usuario)}`, {
    method: 'DELETE',
  });
}

export function restablecerPermisos(): Promise<DocumentoPermisos> {
  return fetchAuth('/permisos/restablecer', { method: 'POST' });
}

/** Cuántos widgets hay de cada estado. */
export function contarWidgets(w: WidgetsRestringidos | undefined): {
  ocultos: number;
  bloqueados: number;
  normales: number;
  total: number;
} {
  let ocultos = 0;
  let bloqueados = 0;
  let normales = 0;
  for (const dentro of Object.values(w ?? {})) {
    for (const estado of Object.values(dentro)) {
      if (estado === 'oculto') ocultos += 1;
      else if (estado === 'bloqueado') bloqueados += 1;
      else normales += 1;
    }
  }
  return { ocultos, bloqueados, normales, total: ocultos + bloqueados + normales };
}

/** «2 ocultos · 1 bloqueado», o `''` si no hay ninguno. */
export function resumenDeWidgets(w: WidgetsRestringidos | undefined): string {
  const c = contarWidgets(w);
  const partes: string[] = [];
  if (c.ocultos) partes.push(`${c.ocultos} oculto${c.ocultos === 1 ? '' : 's'}`);
  if (c.bloqueados) partes.push(`${c.bloqueados} bloqueado${c.bloqueados === 1 ? '' : 's'}`);
  if (c.normales) partes.push(`${c.normales} liberado${c.normales === 1 ? '' : 's'}`);
  return partes.join(' · ');
}
