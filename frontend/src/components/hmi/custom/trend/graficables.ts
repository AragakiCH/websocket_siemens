// custom/trend/graficables.ts
//
// Qué variables se pueden dibujar en una tendencia y con qué número.
//
// Hasta la 1.6.5 solo entraban las numéricas (`int` y `double`). Desde la
// 1.6.6 también los BOOLEANOS: en planta se quiere ver cuándo una marcha, un
// permiso o un final de carrera estuvo a 1 al lado de las señales analógicas.
// Un bool se dibuja como 0 o 1 y EN ESCALÓN (ver `construirOpciones` en
// Trend.tsx): entre dos lecturas el estado no pasa por 0,5.
//
// Módulo sin React ni DOM: lo ejecuta tal cual `tools/probar_vista_grande.mjs`.

/** Tipos de variable (`PlcVariable.type`) que una tendencia puede dibujar. */
export function esGraficable(tipo: string | undefined | null): boolean {
  return tipo === 'int' || tipo === 'double' || tipo === 'bool';
}

/**
 * El valor de una variable como número para el gráfico, o `null` si no hay
 * dato. `true` es 1 y `false` es 0. Sin valor (PLC sin conexión) es `null` y
 * no 0: `Number(null)` daría 0 y dibujaría una caída que nunca ocurrió.
 */
export function aNumeroGraficable(valor: unknown): number | null {
  if (valor === null || valor === undefined) return null;
  if (typeof valor === 'number') return Number.isFinite(valor) ? valor : null;
  if (typeof valor === 'boolean') return valor ? 1 : 0;
  if (typeof valor === 'string') {
    const t = valor.trim().toLowerCase();
    if (t === 'true') return 1;
    if (t === 'false') return 0;
    if (t === '') return null;
  }
  const n = Number(valor);
  return Number.isFinite(n) ? n : null;
}
