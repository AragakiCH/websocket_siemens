// probar_vista_lotes.mjs
// ======================
// Comprueba que el servicio de datos en vivo de la VISTA (el mismo
// `RealPLCService.ts` que usa el navegador) entiende los cambios agrupados
// del backend (`/ws?lote=1`) y deja cada variable con su valor.
//
//     cd frontend && npm install            (una vez)
//     node tools/probar_vista_lotes.mjs http://127.0.0.1:8000 [segundos]
//
// Necesita Node 22 o posterior (trae WebSocket) y un backend en marcha con
// algún PLC en línea (vale el simulado). No abre ningún navegador: empaqueta
// el servicio con esbuild y lo ejecuta aquí con lo mínimo de `window`.
import { execFileSync } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const RAIZ = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const base = new URL(process.argv[2] || 'http://127.0.0.1:8000');
const segundos = Number(process.argv[3] || 20);

// --- Lo mínimo del navegador que usa el servicio ---------------------- //
const almacen = () => {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)),
           removeItem: (k) => m.delete(k) };
};
const eventos = new EventTarget();
globalThis.localStorage = almacen();
globalThis.sessionStorage = almacen();
globalThis.window = {
  location: { protocol: base.protocol, host: base.host },
  dispatchEvent: (e) => eventos.dispatchEvent(e),
  addEventListener: (...a) => eventos.addEventListener(...a),
  removeEventListener: (...a) => eventos.removeEventListener(...a),
};
const marcos = { total: 0, lotes: 0, cambios: 0 };
const WSReal = globalThis.WebSocket;
globalThis.WebSocket = class extends WSReal {
  constructor(url, ...resto) {
    super(url, ...resto);
    marcos.url = String(url);
    this.addEventListener('message', (ev) => {
      marcos.total += 1;
      if (typeof ev.data === 'string' && ev.data.startsWith('{"type":"lote"')) {
        marcos.lotes += 1;
        marcos.cambios += JSON.parse(ev.data).cambios.length;
      } else if (typeof ev.data === 'string' && ev.data.length < 4000 && ev.data.includes('"tag"')) {
        marcos.cambios += 1;
      }
    });
  }
};

// --- Empaquetar el servicio tal cual está en el repositorio ----------- //
const salida = join(mkdtempSync(join(tmpdir(), 'psi_vista_')), 'servicio.mjs');
execFileSync(join(RAIZ, 'frontend', 'node_modules', '.bin', 'esbuild'),
  [join(RAIZ, 'frontend', 'src', 'services', 'RealPLCService.ts'),
   '--bundle', '--format=esm', '--platform=neutral', `--outfile=${salida}`, '--log-level=error']);
const { RealPLCService } = await import(pathToFileURL(salida).href);

let fallos = 0;
const ck = (desc, cond, extra = '') => {
  if (!cond) fallos += 1;
  console.log(`  ${cond ? '✓' : '✗'} ${desc}${extra ? '  ' + extra : ''}`);
};

let emisiones = 0;
let ultimas = [];
RealPLCService.subscribe((vars) => { emisiones += 1; ultimas = vars; });
RealPLCService.setAuthRequerida(false);
RealPLCService.start(500);

await new Promise((r) => setTimeout(r, 3000));
const antes = new Map(ultimas.map((v) => [v.id, v.value]));
await new Promise((r) => setTimeout(r, segundos * 1000));
const despues = new Map(ultimas.map((v) => [v.id, v.value]));
const parada = Date.now();
RealPLCService.stop();

// Lo que dice el backend por REST, para comparar.
const plcs = await (await fetch(new URL('/plcs', base))).json();
const ids = (plcs.plcs || plcs || [])
  .map((p) => (typeof p === 'string' ? p : p.plc_id || p.id)).filter(Boolean);
let deRest = 0;
let iguales = 0;
let comparadas = 0;
const distintas = [];
for (const id of ids) {
  const r = await (await fetch(new URL(`/tags?plc=${encodeURIComponent(id)}`, base))).json();
  const lista = r.tags || r;
  for (const t of lista) {
    deRest += 1;
    const clave = `${id}|${t.tag ?? t.name}`;
    if (!despues.has(clave)) continue;
    // Solo se comparan las que no se movieron durante la prueba: las vivas
    // cambian entre una lectura y la otra.
    if (antes.get(clave) !== despues.get(clave)) continue;
    // Ni las que el backend actualizó DESPUÉS de parar la vista (el margen
    // de 1 s cubre lo que estaba de camino).
    const marca = Date.parse(t.timestamp || '');
    if (Number.isFinite(marca) && marca > parada - 1000) continue;
    comparadas += 1;
    if (String(despues.get(clave)) === String(t.value)) iguales += 1;
    else if (distintas.length < 5) distintas.push(`${clave}: vista=${despues.get(clave)} rest=${t.value} (${t.timestamp})`);
  }
}
let movidas = 0;
for (const [k, v] of despues) if (antes.get(k) !== v) movidas += 1;

console.log(`\nVista contra ${base.href} durante ${segundos} s`);
ck('la vista conecta pidiendo lotes', (marcos.url || '').includes('lote=1'), marcos.url || '');
ck('recibe el catálogo completo', despues.size >= deRest && deRest > 0,
   `${despues.size} variables en la vista, ${deRest} por REST`);
ck('los cambios llegan agrupados', marcos.lotes > 0 && marcos.cambios > marcos.total,
   `${marcos.cambios} cambios en ${marcos.total} marcos (${marcos.lotes} lotes)`);
ck('las variables vivas se mueven en la vista', movidas > 0, `${movidas} cambiaron de valor`);
ck('las quietas coinciden con lo que da el backend por REST',
   comparadas > 0 && iguales === comparadas,
   `${iguales} de ${comparadas}${distintas.length ? ' · ' + distintas.join(' · ') : ''}`);
ck('la vista repinta al ritmo pedido (cada 500 ms), no por cada mensaje',
   emisiones <= (segundos + 3) * 2 + 10, `${emisiones} repintados`);
console.log(fallos ? `\n${fallos} comprobación(es) fallida(s).` : '\nTodo correcto.');
process.exit(fallos ? 1 : 0);
