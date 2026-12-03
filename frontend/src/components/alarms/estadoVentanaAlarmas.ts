// =========================================================================
// alarms/estadoVentanaAlarmas.ts
// ¿Está abierta la ventana de Alarmas del runtime?
//
// FUERA DE REACT, como `faceplate/popups.ts` y por lo mismo: quien la abre es
// el botón «Ver todas» de un widget de alarmas —que puede estar en el lienzo
// o tres niveles dentro de una pantalla empotrada— y quien la dibuja es la
// vista del runtime. Con el estado aquí no hace falta pasar nada de uno a
// otro: el botón llama a `abrirVentanaAlarmas()` y la ventana se entera.
//
// SOLO SE ABRE DONDE HAY QUIEN LA DIBUJE
// La ventana la monta el runtime (`VentanaAlarmas`). Si el widget se pinta
// en otro sitio, `abrirVentanaAlarmas()` devuelve `false` y el botón hace lo
// de siempre: ir a la página `/alarmas`.
// =========================================================================
import { useSyncExternalStore } from 'react';

let abierta = false;
let anfitriones = 0;
const oyentes = new Set<() => void>();

function avisar(): void {
  for (const fn of Array.from(oyentes)) fn();
}

function suscribir(fn: () => void): () => void {
  oyentes.add(fn);
  return () => {
    oyentes.delete(fn);
  };
}

/**
 * Abre la ventana. `false` si en esta pantalla no hay nadie que la dibuje
 * (entonces quien llama decide qué hacer: lo normal, ir a `/alarmas`).
 */
export function abrirVentanaAlarmas(): boolean {
  if (anfitriones <= 0) return false;
  if (!abierta) {
    abierta = true;
    avisar();
  }
  return true;
}

export function cerrarVentanaAlarmas(): void {
  if (!abierta) return;
  abierta = false;
  avisar();
}

export function useVentanaAlarmasAbierta(): boolean {
  return useSyncExternalStore(suscribir, () => abierta);
}

/**
 * Lo llama quien dibuja la ventana, al montarse. Devuelve la función que lo
 * da de baja. Al irse el último, la ventana se cierra: si no, volvería a
 * aparecer abierta la próxima vez que se entrara al runtime.
 */
export function registrarAnfitrionAlarmas(): () => void {
  anfitriones += 1;
  return () => {
    anfitriones = Math.max(0, anfitriones - 1);
    if (anfitriones === 0) cerrarVentanaAlarmas();
  };
}
