#!/usr/bin/env node
// =========================================================================
// probar_vista_navegador.mjs
//
// LA VISTA DE VERDAD, EN UN NAVEGADOR DE VERDAD, CON UN PLC GRANDE.
//
// Arranca el servidor, un PLC simulado de 8.319 variables que cambia cientos
// de valores cada medio segundo (tools/plc_simulado.py) y un Chrome sin
// ventana. Abre la aplicación construida (frontend/dist) y hace lo que en
// planta iba lento con la 1.6.5:
//
//   1. Configuración → Controladores: la tabla de variables y la lectura en
//      vivo. Antes pintaba una fila por variable (8.319) y las repintaba con
//      cada lectura del PLC.
//   2. Escribir en el buscador de variables, con el PLC mandando datos.
//   3. «Marcar todas» y «Quitar todas»: antes guardaba la selección entera
//      una vez POR variable.
//   4. El Diseñador con las 8.319 variables en uso: se suelta un widget y se
//      cuenta cuántas opciones pintan los desplegables de tags del panel de
//      propiedades (antes, una por variable y por desplegable).
//   5. Movimientos rápidos: saltar de pantalla en pantalla sin esperar.
//   6. Cerrar y abrir: recargar la aplicación varias veces seguidas.
//
// En cada paso se mide cuánto tiempo seguido se queda el navegador sin poder
// atender al ratón o al teclado (el «bloqueo» más largo del hilo principal),
// que es lo que la persona nota como lentitud.
//
// Uso (hace falta haber construido la vista y tener Chrome):
//     cd frontend && npm ci && npm run build && cd ..
//     node tools/probar_vista_navegador.mjs
//     node tools/probar_vista_navegador.mjs --tags 20000 --saltos 80
//
// Variables de entorno: CHROME_BIN (ruta de Chrome), PYTHON (intérprete).
// Necesita Node 22 o posterior. No toca nada fuera de una carpeta temporal.
// =========================================================================
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const RAIZ = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'vista_navegador_'));
const P_SIM = 48960;
const P_API = 8099;
const BASE = `http://127.0.0.1:${P_API}`;

function opcion(nombre, defecto) {
  const i = process.argv.indexOf(`--${nombre}`);
  return i > 0 && process.argv[i + 1] ? Number(process.argv[i + 1]) : defecto;
}
const TAGS = opcion('tags', 8319);
const ACTIVIDAD = opcion('actividad', 400);
const SALTOS = opcion('saltos', 40);
const RECARGAS = opcion('recargas', 5);

// Límites. Un bloqueo de más de medio segundo es lo que se nota como «se
// queda pegado»; con la 1.6.5 y este mismo PLC eran varios segundos.
const BLOQUEO_MAX_MS = 500;
const TECLA_MAX_MS = 250;

let fallos = 0;
function ck(desc, cond, extra = '') {
  console.log(`${cond ? '  OK    ' : '  FALLA '}${desc}${extra !== '' ? `   [${extra}]` : ''}`);
  if (!cond) fallos += 1;
  return !!cond;
}
const info = (t) => console.log(`        ${t}`);
const titulo = (t) => console.log(`\n${t}`);
const dormir = (ms) => new Promise((r) => setTimeout(r, ms));

async function esperar(fn, segundos, paso = 200) {
  const fin = Date.now() + segundos * 1000;
  for (;;) {
    let v = null;
    try { v = await fn(); } catch { v = null; }
    if (v || Date.now() >= fin) return v;
    await dormir(paso);
  }
}

// ---------------------------------------------------------------------- //
// Procesos: PLC simulado, servidor y Chrome
// ---------------------------------------------------------------------- //
const procesos = [];
const PYTHON = process.env.PYTHON
  || (spawnSync('python', ['--version']).status === 0 ? 'python' : 'python3');

const ENTORNO = Object.fromEntries(
  Object.entries(process.env).filter(([k]) => !k.toUpperCase().startsWith('PLC_')
    && !/^(https?|all|wss?)_proxy$/i.test(k)));
Object.assign(ENTORNO, {
  PLC_AUTOSTART_PLCS: 'false', PLC_DISCOVERY_ENABLED: 'false',
  PLC_AUTH_REQUERIDA: 'false', PLC_AI_ENABLED: 'false',
  PLC_DATOS_DIR: path.join(TMP, 'datos'), PLC_MIGRAR_DATOS: 'false',
  PYTHONPATH: [RAIZ, process.env.PYTHONPATH].filter(Boolean).join(path.delimiter),
  PYTHONWARNINGS: 'ignore', PYTHONIOENCODING: 'utf-8',
});

function lanzar(nombre, orden, args, opciones = {}) {
  const registro = path.join(TMP, `${nombre}.log`);
  const salida = fs.openSync(registro, 'a');
  const p = spawn(orden, args, { cwd: TMP, env: ENTORNO, stdio: ['ignore', salida, salida], ...opciones });
  procesos.push(p);
  return { p, registro };
}
const cola = (ruta, n = 4000) => {
  try { return fs.readFileSync(ruta, 'utf8').slice(-n); } catch { return '(sin registro)'; }
};

async function api(metodo, ruta, cuerpo) {
  const r = await fetch(BASE + ruta, {
    method: metodo,
    headers: { 'Content-Type': 'application/json' },
    body: cuerpo === undefined ? undefined : JSON.stringify(cuerpo),
  });
  let datos = null;
  try { datos = await r.json(); } catch { datos = null; }
  return [r.status, datos];
}

function buscarChrome() {
  const candidatos = [process.env.CHROME_BIN, 'google-chrome', 'google-chrome-stable',
    'chromium', 'chromium-browser'].filter(Boolean);
  for (const c of candidatos) {
    if (c.includes(path.sep) && fs.existsSync(c)) return c;
    const r = spawnSync('which', [c]);
    if (r.status === 0) return String(r.stdout).trim();
  }
  return '';
}

// ---------------------------------------------------------------------- //
// Chrome por su protocolo de depuración (sin dependencias)
// ---------------------------------------------------------------------- //
class Pagina {
  constructor(ws) {
    this.ws = ws;
    this.n = 0;
    this.pendientes = new Map();
    this.excepciones = [];
    ws.addEventListener('message', (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && this.pendientes.has(m.id)) {
        const { ok, mal } = this.pendientes.get(m.id);
        this.pendientes.delete(m.id);
        if (m.error) mal(new Error(m.error.message)); else ok(m.result);
      } else if (m.method === 'Runtime.exceptionThrown') {
        const d = m.params.exceptionDetails || {};
        this.excepciones.push(
          String((d.exception && d.exception.description) || d.text || '').slice(0, 400));
      }
    });
  }

  enviar(metodo, params = {}) {
    const id = ++this.n;
    return new Promise((ok, mal) => {
      this.pendientes.set(id, { ok, mal });
      this.ws.send(JSON.stringify({ id, method: metodo, params }));
      setTimeout(() => {
        if (this.pendientes.delete(id)) mal(new Error(`sin respuesta a ${metodo} en 60 s`));
      }, 60000);
    });
  }

  /** Evalúa una expresión en la página y devuelve su valor. */
  async ev(expresion) {
    const r = await this.enviar('Runtime.evaluate', {
      expression: expresion, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) {
      throw new Error((r.exceptionDetails.exception && r.exceptionDetails.exception.description)
        || r.exceptionDetails.text);
    }
    return r.result.value;
  }

  async ir(ruta) {
    await this.enviar('Page.navigate', { url: BASE + ruta });
  }

  /** Cambia de pantalla como lo hace un clic en el menú: sin recargar. */
  async saltar(ruta) {
    await this.ev(`(history.pushState({}, '', ${JSON.stringify(ruta)}),
      dispatchEvent(new PopStateEvent('popstate')), true)`);
  }

  async memoria() {
    await this.enviar('HeapProfiler.collectGarbage');
    const r = await this.enviar('Runtime.getHeapUsage');
    return r.usedSize / 1048576;
  }
}

// Lo que mide dentro de la página: tareas largas del hilo principal y cuánto
// se retrasa un temporizador de 50 ms (las dos cosas dicen lo mismo por dos
// caminos: cuánto rato seguido no se atiende a la persona).
const MEDIDOR = `(() => {
  const m = { peor: 0, bloqueado: 0, tareas: 0, retraso: 0, desde: performance.now() };
  try {
    new PerformanceObserver((l) => {
      for (const e of l.getEntries()) {
        m.tareas += 1; m.bloqueado += e.duration;
        if (e.duration > m.peor) m.peor = e.duration;
      }
    }).observe({ entryTypes: ['longtask'] });
  } catch (e) { /* sin longtask: queda el temporizador */ }
  let antes = performance.now();
  setInterval(() => {
    const a = performance.now();
    const r = a - antes - 50;
    if (r > m.retraso) m.retraso = r;
    antes = a;
  }, 50);
  window.__reiniciar = () => {
    m.peor = 0; m.bloqueado = 0; m.tareas = 0; m.retraso = 0;
    m.desde = performance.now(); antes = performance.now();
  };
  window.__medida = () => ({
    peor: Math.round(Math.max(m.peor, m.retraso)),
    bloqueado: Math.round(m.bloqueado),
    ms: Math.round(performance.now() - m.desde),
    tareas: m.tareas,
  });
})();`;

async function medir(pagina, segundos) {
  await pagina.ev('(window.__reiniciar(), true)');
  await dormir(segundos * 1000);
  const m = await pagina.ev('window.__medida()');
  m.parte = m.ms > 0 ? Math.round((100 * m.bloqueado) / m.ms) : 0;
  return m;
}
const textoMedida = (m) =>
  `bloqueo más largo ${m.peor} ms · ${m.parte}% del tiempo en tareas largas (${m.tareas})`;

const BUSCADOR = 'input[placeholder="Buscar variable…"]';
const FILAS = `document.querySelectorAll('tbody tr input[type=checkbox]').length`;
const MARCADAS = `document.querySelectorAll('tbody tr input[type=checkbox]:checked').length`;
const pulsar = (texto) => `(() => {
  const b = [...document.querySelectorAll('button')].find((x) => x.textContent.trim() === ${JSON.stringify(texto)});
  if (!b) return false; b.click(); return true; })()`;

async function tablaLista(pagina, segundos = 40) {
  return esperar(() => pagina.ev(`!!document.querySelector(${JSON.stringify(BUSCADOR)}) && ${FILAS} > 0`), segundos);
}

// ---------------------------------------------------------------------- //
async function pruebas() {
  if (!fs.existsSync(path.join(RAIZ, 'frontend', 'dist', 'index.html'))) {
    throw new Error('Falta construir la vista: cd frontend && npm ci && npm run build');
  }
  const chrome = buscarChrome();
  if (!chrome) throw new Error('No encuentro Chrome. Indica su ruta en CHROME_BIN.');

  titulo(`0 · PLC simulado de ${TAGS} variables, ${ACTIVIDAD} cambios cada medio segundo`);
  const sim = lanzar('sim', PYTHON, [path.join(RAIZ, 'tools', 'plc_simulado.py'),
    '--puerto', String(P_SIM), '--tags', String(TAGS), '--udts', '3',
    '--tope-items', '1000', '--actividad', String(ACTIVIDAD), '--periodo-actividad', '0.5']);
  if (!await esperar(() => cola(sim.registro).includes('LISTO') || sim.p.exitCode !== null, 300)
      || sim.p.exitCode !== null) {
    throw new Error(`El PLC simulado no arrancó:\n${cola(sim.registro)}`);
  }
  const srv = lanzar('api', PYTHON, ['-m', 'uvicorn', 'app.main:app', '--port', String(P_API),
    '--host', '127.0.0.1', '--log-level', 'warning']);
  if (!await esperar(async () => (await fetch(`${BASE}/auth/estado`)).ok, 60)) {
    throw new Error(`El servidor no arranca:\n${cola(srv.registro)}`);
  }
  const [s, r] = await api('POST', '/plcs', { host: `opc.tcp://127.0.0.1:${P_SIM}`, vendor: 'siemens' });
  if (!ck('alta del PLC', s === 200 && r && r.ok, `${s} ${JSON.stringify(r).slice(0, 200)}`)) return;
  const enLinea = await esperar(async () => {
    const [, h] = await api('GET', '/health');
    const p = ((h && h.plcs) || []).find((x) => x.plc === r.plc_id);
    return p && p.fase === 'en_linea' && p.num_tags >= TAGS ? p : null;
  }, 240, 500);
  if (!ck('el PLC está en línea con todas sus variables', !!enLinea, cola(srv.registro, 1500))) return;
  const total = enLinea.num_tags;

  const perfil = path.join(TMP, 'chrome');
  lanzar('chrome', chrome, ['--headless=new', '--no-sandbox', '--disable-gpu',
    '--disable-dev-shm-usage', '--remote-debugging-port=0', '--remote-allow-origins=*',
    `--user-data-dir=${perfil}`, '--window-size=1600,1000', '--no-first-run',
    '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
    '--disable-backgrounding-occluded-windows', 'about:blank']);
  const puerto = await esperar(() => {
    const f = path.join(perfil, 'DevToolsActivePort');
    return fs.existsSync(f) ? fs.readFileSync(f, 'utf8').split('\n')[0].trim() : '';
  }, 40);
  if (!puerto) throw new Error(`Chrome no abrió su puerto de depuración:\n${cola(path.join(TMP, 'chrome.log'))}`);
  const destino = await esperar(async () => {
    const lista = await (await fetch(`http://127.0.0.1:${puerto}/json/list`)).json();
    return lista.find((x) => x.type === 'page');
  }, 20);
  const ws = new WebSocket(destino.webSocketDebuggerUrl);
  await new Promise((ok, mal) => {
    ws.addEventListener('open', ok, { once: true });
    ws.addEventListener('error', () => mal(new Error('no conecta con Chrome')), { once: true });
  });
  const pagina = new Pagina(ws);
  await pagina.enviar('Runtime.enable');
  await pagina.enviar('Page.enable');
  await pagina.enviar('HeapProfiler.enable');
  await pagina.enviar('Page.addScriptToEvaluateOnNewDocument', { source: MEDIDOR });

  // ── 1. Configuración → Controladores ───────────────────────────────
  titulo('1 · Configuración → Controladores con el PLC mandando datos');
  let t0 = Date.now();
  await pagina.ir('/config');
  if (!ck('aparece la tabla de variables', await tablaLista(pagina, 60),
    `${Date.now() - t0} ms`)) {
    info(await pagina.ev('document.body.innerText.slice(0, 600)'));
    return;
  }
  info(`la tabla aparece a los ${Date.now() - t0} ms`);
  await dormir(1500);
  const filas = await pagina.ev(FILAS);
  ck(`de ${total} variables se pintan solo las primeras (antes, todas)`,
    filas > 0 && filas <= 400, `${filas} filas`);
  ck('y la página dice cuántas hay y que el buscador mira en todas',
    await pagina.ev(`document.body.innerText.includes('de ${total}')`),
    await pagina.ev(`(document.body.innerText.match(/Se muestran[^\\n]*/) || [''])[0]`));
  const nodos = await pagina.ev(`document.getElementsByTagName('*').length`);
  ck('la página entera tiene menos de 25.000 elementos (con una fila por variable pasaba de 80.000)',
    nodos < 25000, `${nodos} elementos`);
  let m = await medir(pagina, 10);
  ck(`10 s recibiendo datos: ningún bloqueo de más de ${BLOQUEO_MAX_MS} ms`,
    m.peor < BLOQUEO_MAX_MS, textoMedida(m));
  ck('y menos de la mitad del tiempo ocupado en tareas largas', m.parte < 50, `${m.parte}%`);

  // ── 2. El buscador ─────────────────────────────────────────────────
  titulo('2 · Escribir en el buscador de variables');
  const nombreUltima = await pagina.ev(`(async () => {
    const r = await (await fetch('/tags?plc=' + encodeURIComponent(${JSON.stringify(r.plc_id)}))).json();
    return r.tags[r.tags.length - 1].tag;
  })()`);
  const tiempos = await pagina.ev(`(async () => {
    const i = document.querySelector(${JSON.stringify(BUSCADOR)});
    const pon = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    const texto = ${JSON.stringify(nombreUltima)};
    const tiempos = [];
    let escrito = '';
    i.focus();
    for (const c of texto) {
      escrito += c;
      const t0 = performance.now();
      pon.call(i, escrito);
      i.dispatchEvent(new Event('input', { bubbles: true }));
      await new Promise((ok) => requestAnimationFrame(() => setTimeout(ok, 0)));
      tiempos.push(Math.round(performance.now() - t0));
      await new Promise((ok) => setTimeout(ok, 40));
    }
    return tiempos;
  })()`);
  const peorTecla = Math.max(...tiempos);
  ck(`cada letra aparece en menos de ${TECLA_MAX_MS} ms (${tiempos.length} letras seguidas)`,
    peorTecla < TECLA_MAX_MS,
    `peor ${peorTecla} ms, media ${Math.round(tiempos.reduce((a, b) => a + b, 0) / tiempos.length)} ms`);
  t0 = Date.now();
  const encontrada = await esperar(async () => {
    const n = await pagina.ev(FILAS);
    return n >= 1 && n <= 5 ? n : 0;
  }, 5, 50);
  ck('y encuentra la última variable del PLC (la búsqueda mira en las ' + total + ')',
    !!encontrada, `${encontrada} fila(s) a los ${Date.now() - t0} ms · «${nombreUltima}»`);
  await pagina.ev(`(() => {
    const i = document.querySelector(${JSON.stringify(BUSCADOR)});
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(i, '');
    i.dispatchEvent(new Event('input', { bubbles: true })); return true; })()`);
  await esperar(async () => (await pagina.ev(FILAS)) >= 100, 5, 50);

  // ── 3. Marcar y quitar todas ───────────────────────────────────────
  titulo(`3 · «Quitar todas» y «Marcar todas» con ${total} variables`);
  for (const [boton, todas] of [['Quitar todas', false], ['Marcar todas', true],
    ['Quitar todas', false], ['Marcar todas', true]]) {
    await pagina.ev('(window.__reiniciar(), true)');
    t0 = Date.now();
    if (!ck(`botón «${boton}»`, await pagina.ev(pulsar(boton)))) break;
    const hecho = await esperar(async () => {
      const [n, c] = await pagina.ev(`[${FILAS}, ${MARCADAS}]`);
      return n > 0 && (todas ? c === n : c === 0);
    }, 30, 25);
    const ms = Date.now() - t0;
    await dormir(600);
    const b = await pagina.ev('window.__medida()');
    ck(`«${boton}» termina en menos de 2 s (antes, un guardado por variable)`,
      !!hecho && ms < 2000, `${ms} ms · bloqueo más largo ${b.peor} ms`);
  }
  const [, salud] = await api('GET', '/health');
  const usoServidor = (((salud && salud.plcs) || [])[0] || {}).en_uso;
  info(`el servidor cuenta ${usoServidor} variables en uso`);
  if (await pagina.ev(pulsar('Mostrar más'))) {
    await dormir(800);
    const mas = await pagina.ev(FILAS);
    ck('«Mostrar más» añade un tramo de filas, no todas de golpe', mas > filas && mas <= 1500, `${mas} filas`);
  }

  // ── 4. El Diseñador ────────────────────────────────────────────────
  titulo(`4 · El Diseñador con ${total} variables en uso`);
  t0 = Date.now();
  await pagina.saltar('/designer');
  const lienzo = await esperar(() => pagina.ev(`!!document.querySelector('main > div')`), 40);
  ck('el Diseñador abre', !!lienzo, `${Date.now() - t0} ms`);
  if (lienzo) {
    await dormir(2500);
    m = await medir(pagina, 8);
    ck(`8 s con el lienzo abierto: ningún bloqueo de más de ${BLOQUEO_MAX_MS} ms`,
      m.peor < BLOQUEO_MAX_MS, textoMedida(m));

    // Soltar un widget en el lienzo, como al arrastrarlo desde la paleta.
    const soltado = await pagina.ev(`(() => {
      const lienzo = document.querySelector('main > div');
      const antes = document.querySelectorAll('select').length;
      const c = lienzo.getBoundingClientRect();
      const dt = new DataTransfer();
      dt.setData('widget-kind', 'gaugeCircular');
      const donde = { bubbles: true, cancelable: true, dataTransfer: dt,
        clientX: c.left + 260, clientY: c.top + 200 };
      lienzo.dispatchEvent(new DragEvent('dragover', donde));
      lienzo.dispatchEvent(new DragEvent('drop', donde));
      return antes;
    })()`);
    const conPanel = await esperar(async () => {
      const n = await pagina.ev(`document.querySelectorAll('select').length`);
      return n > soltado ? n : 0;
    }, 8);
    if (!conPanel) {
      info('No se pudo soltar un widget en esta pantalla (sin pantalla editable): '
        + 'el panel de propiedades no se mide aquí.');
    } else {
      await dormir(1200);
      const d = await pagina.ev(`(() => {
        const s = [...document.querySelectorAll('select')];
        const o = s.map((x) => x.options.length);
        return { selects: s.length, mayor: Math.max(0, ...o), total: o.reduce((a, b) => a + b, 0),
          buscadores: document.querySelectorAll('input[type=search], input[placeholder*="Buscar"]').length };
      })()`);
      ck(`con un widget elegido, ningún desplegable pinta más de 300 opciones (antes, ${total} cada uno)`,
        d.mayor > 1 && d.mayor <= 300,
        `${d.selects} desplegables, el mayor con ${d.mayor} opciones, ${d.total} en total`);
      m = await medir(pagina, 8);
      ck(`8 s con el panel de propiedades abierto: ningún bloqueo de más de ${BLOQUEO_MAX_MS} ms`,
        m.peor < BLOQUEO_MAX_MS, textoMedida(m));
      // Buscar un tag dentro del desplegable más grande.
      const busca = await pagina.ev(`(async () => {
        const sel = [...document.querySelectorAll('select')].sort((a, b) => b.options.length - a.options.length)[0];
        let caja = null;
        for (let n = sel.parentElement, i = 0; n && i < 4 && !caja; n = n.parentElement, i += 1) {
          caja = n.querySelector('input[type=search], input[placeholder*="Buscar"], input[type=text]');
        }
        if (!caja) return null;
        const pon = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        const tiempos = [];
        let escrito = '';
        for (const c of 'velocidad') {
          escrito += c;
          const t0 = performance.now();
          pon.call(caja, escrito);
          caja.dispatchEvent(new Event('input', { bubbles: true }));
          await new Promise((ok) => requestAnimationFrame(() => setTimeout(ok, 0)));
          tiempos.push(Math.round(performance.now() - t0));
          await new Promise((ok) => setTimeout(ok, 40));
        }
        await new Promise((ok) => setTimeout(ok, 500));
        return { tiempos, opciones: sel.options.length };
      })()`);
      if (busca) {
        ck(`el buscador de tags del panel responde en menos de ${TECLA_MAX_MS} ms por letra`,
          Math.max(...busca.tiempos) < TECLA_MAX_MS,
          `peor ${Math.max(...busca.tiempos)} ms · quedan ${busca.opciones} opciones`);
      } else {
        info('El desplegable más grande no tiene buscador a la vista: no se mide la escritura.');
      }
    }
  }

  // ── 5. Movimientos rápidos ─────────────────────────────────────────
  titulo(`5 · ${SALTOS} saltos de pantalla seguidos, sin esperar a que cargue`);
  const antesMb = await pagina.memoria();
  const rutas = ['/menu', '/config', '/designer', '/preview', '/alarmas', '/config', '/designer'];
  await pagina.ev('(window.__reiniciar(), true)');
  for (let i = 0; i < SALTOS; i += 1) {
    await pagina.saltar(rutas[i % rutas.length]);
    await dormir(i % 3 === 0 ? 40 : 150);
  }
  await pagina.saltar('/config');
  t0 = Date.now();
  ck('después de los saltos la tabla de variables vuelve a salir',
    await tablaLista(pagina, 30), `${Date.now() - t0} ms`);
  const tras = await pagina.ev('window.__medida()');
  ck('durante los saltos, ningún bloqueo de más de 1,5 s', tras.peor < 1500, `${tras.peor} ms`);
  await dormir(1500);
  const despuesMb = await pagina.memoria();
  ck('la memoria del navegador no se dispara con los saltos (menos de 250 MB de más)',
    despuesMb - antesMb < 250, `${antesMb.toFixed(0)} MB → ${despuesMb.toFixed(0)} MB`);
  m = await medir(pagina, 6);
  ck(`y la página sigue ágil: ningún bloqueo de más de ${BLOQUEO_MAX_MS} ms`,
    m.peor < BLOQUEO_MAX_MS, textoMedida(m));

  // ── 6. Cerrar y abrir ──────────────────────────────────────────────
  titulo(`6 · Recargar la aplicación ${RECARGAS} veces seguidas`);
  const cargas = [];
  for (let i = 0; i < RECARGAS; i += 1) {
    t0 = Date.now();
    await pagina.ir(i % 2 ? '/config' : '/config?v=' + i);
    if (!await tablaLista(pagina, 40)) { cargas.push(-1); break; }
    cargas.push(Date.now() - t0);
    if (i === 1) await dormir(50); else await dormir(700);
  }
  ck('todas las veces vuelve a salir la tabla con las variables',
    cargas.length === RECARGAS && cargas.every((x) => x > 0), cargas.join(' ms, ') + ' ms');
  ck('y ninguna tarda más de 10 s', cargas.every((x) => x > 0 && x < 10000),
    `peor ${Math.max(...cargas)} ms`);
  const [, saludFinal] = await api('GET', '/health');
  ck('el servidor sigue con el PLC en línea',
    ((((saludFinal && saludFinal.plcs) || [])[0]) || {}).fase === 'en_linea');
  ck('ni un error de programa sin atender en la página en toda la prueba',
    pagina.excepciones.length === 0, pagina.excepciones.slice(0, 3).join(' | '));
}

let codigo = 0;
try {
  await pruebas();
} catch (e) {
  console.log(`\nLa prueba no pudo seguir: ${e && e.stack ? e.stack : e}`);
  fallos += 1;
}
for (const p of procesos.reverse()) {
  try { p.kill('SIGTERM'); } catch { /* ya no está */ }
}
if (fallos) {
  console.log(`\n${fallos} comprobación(es) fallaron.`);
  console.log(`\n── registro del servidor ──\n${cola(path.join(TMP, 'api.log'), 5000)}`);
  codigo = 1;
} else {
  console.log('\nTodo bien.');
}
setTimeout(() => process.exit(codigo), 500);
