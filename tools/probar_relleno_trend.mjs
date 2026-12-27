// probar_relleno_trend.mjs
// ========================
// Comprueba la lógica que rellena con el HISTÓRICO el vacío que deja el
// trend en vivo cuando la Vista Previa estuvo cerrada
// (`frontend/src/components/hmi/custom/trend/relleno.ts`, el mismo archivo
// que usa la vista).
//
//     node tools/probar_relleno_trend.mjs
//
// No necesita servidor, PLC ni navegador. Con `frontend/node_modules`
// instalado empaqueta el archivo con esbuild (vale cualquier Node); sin él,
// lo importa tal cual, y para eso hace falta Node 22.18 o posterior.
//
// Lo que vigila (pedido de planta, versión 1.6.8): al volver a abrir el
// runtime, lo que el historizador guardó mientras estuvo cerrado se ve al
// retroceder en el trend en vivo; donde el historizador tampoco tiene nada,
// el vacío sigue siendo un vacío.
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const RAIZ = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const FUENTE = join(
  RAIZ, 'frontend', 'src', 'components', 'hmi', 'custom', 'trend', 'relleno.ts');
const ESBUILD = join(RAIZ, 'frontend', 'node_modules', '.bin', 'esbuild');

let ruta = FUENTE;
if (existsSync(ESBUILD)) {
  ruta = join(mkdtempSync(join(tmpdir(), 'psi_relleno_')), 'relleno.mjs');
  execFileSync(ESBUILD,
    [FUENTE, '--bundle', '--format=esm', '--platform=neutral', `--outfile=${ruta}`,
     '--log-level=error']);
}
const {
  huecosDe, rejilla, insertar, repartirEnGrupos, aguanteDe, puntosPara,
  HUECO_MIN_S, MAX_HUECOS, CELDAS_MAX,
} = await import(pathToFileURL(ruta).href);

let fallos = 0;
const ck = (que, bien, extra = '') => {
  if (!bien) fallos += 1;
  console.log(`${bien ? 'OK   ' : 'FALLA'} ${que}${extra ? `  (${extra})` : ''}`);
};
const creciente = (t) => t.every((x, i) => i === 0 || x > t[i - 1]);

// Un día cualquiera, en segundos.
const T0 = 1_800_000_000;

/** Un búfer como el del trend: `n` filas, una por segundo, desde `desde`. */
function tramo(desde, n, valor) {
  const t = [];
  const c = [];
  for (let i = 0; i < n; i++) {
    t.push(desde + i);
    c.push(typeof valor === 'function' ? valor(desde + i) : valor);
  }
  return { t, c };
}

// ── 1 · Dónde están los vacíos ────────────────────────────────────────────
console.log('\n1 · Dónde están los vacíos');
{
  // Se grabó 10 min, se cerró el runtime 30 min, lleva abierto 1 min.
  const antes = tramo(T0, 600, 5);
  const T1 = T0 + 599;
  const T2 = T1 + 1800;
  const ahora = T2 + 60;
  const vivo = tramo(T2, 60, 7);
  const t = [...antes.t, T1 + 0.001, ...vivo.t];
  const a = [...antes.c, null, ...vivo.c];
  const b = [...antes.c.map(() => 1), null, ...vivo.c.map(() => 0)];

  let h = huecosDe(t, [a, b], T0 - 5, ahora);
  ck('el rato cerrado es UN vacío, de la última muestra a la primera en vivo',
     h.length === 1 && h[0].a === T1 && h[0].b === T2, JSON.stringify(h));

  h = huecosDe(t, [a, b], ahora - 7200, ahora);
  ck('con más memoria para retroceder, también lo de antes de empezar a grabar',
     h.length === 2 && h[0].a === T1 && h[1].a === ahora - 7200 && h[1].b === T0,
     JSON.stringify(h));

  h = huecosDe(t, [a, b], ahora - 600, ahora);
  ck('con menos memoria, solo lo que cabe en ella',
     h.length === 1 && h[0].a === ahora - 600 && h[0].b === T2, JSON.stringify(h));

  // Recargar la página (5 s) no es un vacío.
  const r = tramo(T0, 100, 1);
  const r2 = tramo(T0 + 105, 100, 1);
  h = huecosDe([...r.t, ...r2.t], [[...r.c, ...r2.c]], T0, T0 + 205);
  ck(`una recarga de la página (menos de ${HUECO_MIN_S} s) no cuenta`, h.length === 0,
     JSON.stringify(h));

  // Abierto pero sin datos (filas con todo vacío): también es un vacío.
  const nulas = tramo(T0 + 100, 120, null);
  const luego = tramo(T0 + 220, 50, 3);
  h = huecosDe([...r.t, ...nulas.t, ...luego.t], [[...r.c, ...nulas.c, ...luego.c]],
               T0, T0 + 270);
  ck('un rato abierto pero sin ningún dato también es un vacío',
     h.length === 1 && h[0].a === T0 + 99 && h[0].b === T0 + 220, JSON.stringify(h));

  // Nunca se grabó nada: toda la memoria es un vacío.
  h = huecosDe([], [[]], T0, T0 + 1800);
  ck('sin nada grabado, toda la memoria para retroceder',
     h.length === 1 && h[0].a === T0 && h[0].b === T0 + 1800, JSON.stringify(h));

  // Muchos vacíos: los más recientes primero, con tope.
  const tt = [];
  const cc = [];
  for (let k = 0; k < 30; k++) { tt.push(T0 + k * 100); cc.push(1); }
  h = huecosDe(tt, [cc], T0 - 1, T0 + 2950);
  ck(`como mucho ${MAX_HUECOS} de una vez, del más reciente al más antiguo`,
     h.length === MAX_HUECOS && h[0].a === T0 + 2900 && h[1].b === T0 + 2900
     && h.every((x, i) => i === 0 || x.b <= h[i - 1].a), `${h.length}`);
}

// ── 2 · Un grupo que guarda cada segundo ──────────────────────────────────
console.log('\n2 · Histórico por muestreo (una fila cada periodo)');
{
  const a = T0;
  const b = T0 + 600;
  const grupo = { grupo_id: 'g', activo: true, tags: [], todos_los_tags: true,
                  modo: 'muestreo', periodo_ms: 1000 };
  const puntos = puntosPara(b - a);
  const aguante = aguanteDe(grupo, b - a, puntos);
  // Dos variables, cada una con sus propios instantes (microsegundos aparte).
  const s1 = { t: [], v: [], previo: -7, aguante, hastaFin: true };
  const s2 = { t: [], v: [], previo: null, aguante, hastaFin: true };
  for (let i = 1; i < 600; i++) {
    s1.t.push(a + i + 0.0001); s1.v.push(i);
    s2.t.push(a + i + 0.0007); s2.v.push(i % 2);
  }
  const f = rejilla([s1, s2], a, b);
  ck('las filas caen dentro del vacío y en orden',
     f.t.length > 0 && f.t[0] > a && f.t[f.t.length - 1] < b && creciente(f.t),
     `${f.t.length} filas`);
  ck('una sola línea de tiempo para las dos variables',
     f.cols.length === 2 && f.cols.every((c) => c.length === f.t.length));
  ck('una muestra por segundo da una fila por segundo, no dos',
     f.t.length >= 595 && f.t.length <= 601, `${f.t.length}`);
  const con1 = f.cols[0].filter((v) => v != null);
  ck('con los valores del histórico',
     con1[0] === 1 && con1[con1.length - 1] === 599 && Math.max(...con1) === 599);
  ck('el valor de ANTES del vacío no se arrastra en un grupo por muestreo',
     !f.cols[0].includes(-7));
  ck('sin filas vacías si el histórico lo cubre todo',
     f.cols[0].filter((v) => v == null).length === 0,
     `${f.cols[0].filter((v) => v == null).length}`);

  // El historizador estuvo parado dos minutos en medio.
  const cortada = { t: [], v: [], previo: null, aguante, hastaFin: true };
  for (let i = 1; i < 600; i++) {
    if (i >= 200 && i < 320) continue;
    cortada.t.push(a + i); cortada.v.push(10);
  }
  const g = rejilla([cortada], a, b);
  const nulos = g.cols[0].map((v, i) => (v == null ? g.t[i] : null)).filter((x) => x != null);
  ck('donde el histórico tampoco tiene nada queda UN vacío, no una recta',
     nulos.length === 1 && nulos[0] > a + 203 && nulos[0] < a + 320,
     JSON.stringify(nulos.map((x) => Math.round(x - a))));
  const justoAntes = g.t.filter((x, i) => g.cols[0][i] != null && x < a + 320 && x > a + 199);
  ck('y el último valor no se alarga más de unos segundos',
     justoAntes.length <= 6, `${justoAntes.length} filas de más`);

  // Nada de nada.
  const nada = rejilla([{ t: [], v: [], previo: 4, aguante, hastaFin: true }, null], a, b);
  ck('si el histórico no tiene nada de ese rato, no se toca el búfer',
     nada.t.length === 0);
}

// ── 3 · Un grupo que guarda por cambios ───────────────────────────────────
console.log('\n3 · Histórico por cambios (una fila cuando el valor cambia)');
{
  const a = T0;
  const b = T0 + 3600;
  const s = { t: [a + 1000, a + 2000], v: [20, 30], previo: 10,
              aguante: Infinity, hastaFin: true };
  const f = rejilla([s], a, b);
  const en = (seg) => {
    let v = null;
    for (let i = 0; i < f.t.length; i++) if (f.t[i] <= a + seg) v = f.cols[0][i];
    return v;
  };
  ck('el valor de antes del vacío vale hasta el primer cambio', en(500) === 10);
  ck('cada cambio vale hasta el siguiente', en(1500) === 20 && en(2500) === 30);
  ck('con el grupo grabando, el último vale hasta el final', en(3590) === 30);
  const pausado = rejilla([{ ...s, hastaFin: false }], a, b);
  const ultimoConDato = pausado.t.filter((_, i) => pausado.cols[0][i] != null).pop();
  ck('con el grupo parado, la línea acaba en su último registro',
     ultimoConDato < a + 2010 && pausado.cols[0][pausado.cols[0].length - 1] == null,
     `${Math.round(ultimoConDato - a)} s`);
}

// ── 4 · Un vacío de una semana ────────────────────────────────────────────
console.log('\n4 · Una semana cerrada');
{
  const a = T0;
  const b = T0 + 7 * 86400;
  const puntos = puntosPara(b - a);
  ck('se piden como mucho 10.000 puntos por variable', puntos === 10000, `${puntos}`);
  const grupo = { grupo_id: 'g', activo: true, tags: [], todos_los_tags: true,
                  modo: 'muestreo', periodo_ms: 1000 };
  const aguante = aguanteDe(grupo, b - a, puntos);
  // El servidor devuelve mínimo y máximo de cada tramo: 10.000 puntos.
  const s = { t: [], v: [], previo: null, aguante, hastaFin: true };
  const ancho = (b - a) / 5000;
  for (let i = 0; i < 5000; i++) {
    s.t.push(a + i * ancho + ancho * 0.3); s.v.push(50);
    s.t.push(a + i * ancho + ancho * 0.6); s.v.push(i === 2500 ? 999 : 55);
  }
  const t0 = performance.now();
  const f = rejilla([s, s, s, s, s, s, s, s], a, b);
  const ms = performance.now() - t0;
  ck('caben en el búfer', f.t.length <= 2 * CELDAS_MAX + 2 && creciente(f.t),
     `${f.t.length} filas`);
  ck('el pico no se pierde', Math.max(...f.cols[0].filter((v) => v != null)) === 999);
  ck('sin vacíos inventados', f.cols[0].filter((v) => v == null).length === 0);
  ck('y se arma en un momento', ms < 500, `${ms.toFixed(0)} ms con 8 variables`);
}

// ── 5 · Colocarlo en el búfer ─────────────────────────────────────────────
console.log('\n5 · Colocar las filas en el búfer');
{
  const antes = tramo(T0, 300, 5);
  const T1 = T0 + 299;
  const T2 = T1 + 900;
  const vivo = tramo(T2, 30, 7);
  const t = [...antes.t, T1 + 0.001, ...vivo.t];
  const c1 = [...antes.c, null, ...vivo.c];
  const c2 = [...antes.c, null, ...vivo.c];
  const grupo = { grupo_id: 'g', activo: true, tags: [], todos_los_tags: true,
                  modo: 'muestreo', periodo_ms: 1000 };
  const aguante = aguanteDe(grupo, T2 - T1, puntosPara(T2 - T1));
  const s = { t: [], v: [], previo: null, aguante, hastaFin: true };
  for (let x = T1 + 1; x < T2; x++) { s.t.push(x); s.v.push(6); }
  const filas = rejilla([s, null], T1, T2);
  const r = insertar(t, [c1, c2], T1, T2, filas);
  ck('entran entre lo de antes y lo de ahora, en lugar de la fila vacía',
     r != null && creciente(r.t) && r.cols.every((c) => c.length === r.t.length)
     && r.t.length === t.length - 1 + filas.t.length, r ? `${r.t.length} filas` : 'null');
  ck('lo de antes y lo de ahora quedan como estaban',
     r != null && r.cols[0][0] === 5 && r.cols[0][r.t.length - 1] === 7
     && r.t[0] === T0 && r.t[r.t.length - 1] === T2 + 29);
  ck('después ya no queda vacío que rellenar',
     r != null && huecosDe(r.t, r.cols, T0, T2 + 30).length === 0);
  ck('una variable que no está en el histórico queda vacía en ese rato',
     r != null && r.cols[1].slice(300, 300 + filas.t.length).every((v) => v == null));
  ck('no se pisa un rato en el que ya hay datos',
     insertar(t, [c1, c2], T0 + 10, T2, filas) === null);
  ck('ni se coloca nada fuera del vacío',
     insertar(t, [c1, c2], T1, T1 + 5, filas) === null);
}

// ── 6 · De qué grupo sale cada variable ───────────────────────────────────
console.log('\n6 · De qué grupo del historizador sale cada variable');
{
  const canon = (c) => c.toLowerCase().replace(/\s+/g, ' ').replace(/"/g, '');
  const grupos = [
    { grupo_id: 'parado', activo: false, tags: ['plc|A', 'plc|B'], todos_los_tags: false,
      modo: 'muestreo', periodo_ms: 1000 },
    { grupo_id: 'todos', activo: true, tags: [], todos_los_tags: true,
      modo: 'muestreo', periodo_ms: 5000 },
    { grupo_id: 'fino', activo: true, tags: ['plc|A', 'plc|Nivel  Tanque'],
      todos_los_tags: false, modo: 'muestreo', periodo_ms: 1000 },
  ];
  let r = repartirEnGrupos(['plc|A', 'plc|B', 'plc|nivel tanque'], grupos, canon);
  const de = (id) => r.find((x) => x.ids.includes(id))?.grupo.grupo_id;
  ck('prefiere un grupo que está grabando y que nombra la variable', de('plc|A') === 'fino');
  ck('si no, uno que guarda todos los tags', de('plc|B') === 'todos');
  ck('un nombre que solo difiere en espacios o mayúsculas es la misma variable',
     de('plc|nivel tanque') === 'fino');
  r = repartirEnGrupos(['plc|Z'], [grupos[0], grupos[2]], canon);
  ck('una variable que no está en ningún grupo no se pide', r.length === 0);
  r = repartirEnGrupos(['plc|B'], [grupos[0]], canon);
  ck('un grupo parado sirve si es el único que la tiene',
     r.length === 1 && r[0].grupo.grupo_id === 'parado');
  ck('un grupo por cambios mantiene el valor; uno por muestreo, unos segundos',
     aguanteDe({ ...grupos[0], modo: 'cambios' }, 600, 1200) === Infinity
     && aguanteDe(grupos[2], 600, 1200) === 5
     && aguanteDe(grupos[1], 600, 1200) === 15);
}

console.log();
if (fallos) {
  console.log(`${fallos} comprobación(es) fallida(s).`);
  process.exit(1);
}
console.log('Todo bien.');
