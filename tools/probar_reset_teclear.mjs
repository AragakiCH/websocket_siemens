#!/usr/bin/env node
// =========================================================================
// probar_reset_teclear.mjs
//
// ESCRIBIR A MANO EL TAG DE «RESET AL RECONOCER» (1.7.1).
//
// Lo que pasaba en planta con la 1.7.0: al escribir en la casilla del tag
// de reset de una alarma no se podía terminar el tag. Cada pausa de más de
// 0,6 s mandaba al servidor lo que hubiera escrito hasta ese momento; el
// servidor exige `<plc>|<tag>` y un texto a medias («MOTOR», «192») no lo
// es, así que lo rechazaba: salía «No se pudo guardar», la pantalla releía
// TODAS las alarmas (la lista desaparecía, con «Leyendo las alarmas de la
// base de datos…» en su lugar) y la casilla volvía a lo que había guardado.
//
// Aquí se hace lo mismo que hizo la persona, con el servidor de verdad (con
// cuentas y SQLite) y la vista construida (frontend/dist) en un Chrome sin
// ventana: se entra, se abre Diseñador → Alarmas y se TECLEA en la casilla,
// letra a letra y con pausas, mirando qué se le pide al servidor.
//
//   A. Escribir a mano, con pausas: no se manda nada a medias, la lista no
//      desaparece y lo escrito sigue en la casilla. Al salir sin el PLC
//      delante no se guarda y se dice qué falta, sin borrar lo escrito. Con
//      el tag completo y Enter, se guarda UNA vez y entero.
//   B. Escribir para buscar y elegir de la lista; y con el tag escrito
//      entero, Enter se lleva ESE y no otro que lo contenga.
//   C. Cambiar el tag de una alarma que ya tenía reset (la acción se
//      conserva) y quitarlo vaciando la casilla.
//   D. Un guardado que el servidor rechaza de verdad: la lista sigue en
//      pantalla, la fila rechazada vuelve a lo guardado y los cambios de las
//      DEMÁS filas de la misma tanda sí se guardan.
//   E. «En bloque»: con un tag a medias no deja aplicarlo a todas.
//   F. Las dos elecciones «por defecto» de la barra de Alarmas (también de
//      la 1.7.1): la condición con la que nace una alarma nueva y lo que se
//      escribe en un reset recién puesto. Elegirlas no cambia ninguna alarma
//      que ya exista ni ningún reset ya puesto, y se recuerdan al volver a
//      abrir la pantalla.
//
// Lo que se IMITA: la lista de variables del PLC (`/tags`) y la de tags
// habilitados para escritura. No hay PLC: lo que se prueba es la casilla y
// lo que guarda, no la escritura en la máquina (eso es probar_reset_plc.py).
//
// Uso (hace falta haber construido la vista y tener Chrome):
//     cd frontend && npm ci && npm run build && cd ..
//     node tools/probar_reset_teclear.mjs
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
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'reset_teclear_'));
const P_API = 8098;
const LOCAL = `http://127.0.0.1:${P_API}`;

const CUENTA = { usuario: 'hugo', clave: 'Planta2026!' };
const N_ALARMAS = 30;

// Las variables «descubiertas» que se le enseñan a la página. La «_Old» va
// la primera a propósito: contiene entero el nombre de «Reset_L2».
const PLC = 'plc1';
const TAGS = [
  ['DB_Alarmas.Reset_L2_Old', 'Boolean', false],
  ['DB_Alarmas.Reset_L1', 'Boolean', false],
  ['DB_Alarmas.Reset_L2', 'Boolean', false],
  ['DB_Alarmas.Reset_L3', 'Boolean', false],
  ['DB_Alarmas.Ordenes', 'Int16', 0],
  ['DB_Proceso.Temperatura', 'Float', 23.7],
].map(([tag, type, value]) => ({
  plc: PLC, tag, name: tag.split('.').pop(), db: tag.split('.')[0],
  node_id: `ns=3;s="${tag}"`, type, value, timestamp: null,
}));

let fallos = 0;
function ck(desc, cond, extra = '') {
  console.log(`${cond ? '  OK    ' : '  FALLA '}${desc}${extra !== '' ? `   [${extra}]` : ''}`);
  if (!cond) fallos += 1;
  return !!cond;
}
const info = (t) => console.log(`        ${t}`);
const titulo = (t) => console.log(`\n${t}`);
const dormir = (ms) => new Promise((r) => setTimeout(r, ms));
const j = (v) => JSON.stringify(v);

async function esperar(fn, segundos, paso = 100) {
  const fin = Date.now() + segundos * 1000;
  for (;;) {
    let v = null;
    try { v = await fn(); } catch { v = null; }
    if (v || Date.now() >= fin) return v;
    await dormir(paso);
  }
}

// ---------------------------------------------------------------------- //
// Procesos: servidor y Chrome
// ---------------------------------------------------------------------- //
const procesos = [];
const PYTHON = process.env.PYTHON
  || (spawnSync('python', ['--version']).status === 0 ? 'python' : 'python3');

const ENTORNO = Object.fromEntries(
  Object.entries(process.env).filter(([k]) => !k.toUpperCase().startsWith('PLC_')
    && !/^(https?|all|wss?|no)_proxy$/i.test(k)));
Object.assign(ENTORNO, {
  PLC_AUTOSTART_PLCS: 'false', PLC_DISCOVERY_ENABLED: 'false',
  PLC_AUTH_REQUERIDA: 'true', PLC_AI_ENABLED: 'false',
  PLC_DATOS_DIR: path.join(TMP, 'datos'), PLC_MIGRAR_DATOS: 'false',
  PYTHONPATH: [RAIZ, process.env.PYTHONPATH].filter(Boolean).join(path.delimiter),
  PYTHONWARNINGS: 'ignore', PYTHONIOENCODING: 'utf-8',
});

function lanzar(nombre, orden, args) {
  const registro = path.join(TMP, `${nombre}.log`);
  const salida = fs.openSync(registro, 'a');
  const p = spawn(orden, args, { cwd: TMP, env: ENTORNO, stdio: ['ignore', salida, salida] });
  procesos.push(p);
  return { p, registro };
}
const cola = (ruta, n = 4000) => {
  try { return fs.readFileSync(ruta, 'utf8').slice(-n); } catch { return '(sin registro)'; }
};

let TOKEN_API = '';
async function api(metodo, ruta, cuerpo) {
  const r = await fetch(LOCAL + ruta, {
    method: metodo,
    headers: {
      'Content-Type': 'application/json',
      ...(TOKEN_API ? { Authorization: `Bearer ${TOKEN_API}` } : {}),
    },
    body: cuerpo === undefined ? undefined : JSON.stringify(cuerpo),
  });
  let datos = null;
  try { datos = await r.json(); } catch { datos = null; }
  return [r.status, datos];
}

/** Lo que hay guardado en la base para esa alarma. */
async function fila(id) {
  const [s, r] = await api('GET', `/crud/alarmas_def/${id}`);
  return s === 200 && r && r.fila ? r.fila : null;
}
const resetDe = async (id) => ((await fila(id)) || {}).tag_reconocimiento ?? null;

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
class Canal {
  constructor(ws) {
    this.ws = ws;
    this.n = 0;
    this.pendientes = new Map();
    this.excepciones = [];
    this.oyentes = [];
    ws.addEventListener('message', (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && this.pendientes.has(m.id)) {
        const { ok, mal } = this.pendientes.get(m.id);
        this.pendientes.delete(m.id);
        if (m.error) mal(new Error(m.error.message)); else ok(m.result);
        return;
      }
      if (m.method === 'Runtime.exceptionThrown') {
        const d = m.params.exceptionDetails || {};
        this.excepciones.push(
          String((d.exception && d.exception.description) || d.text || '').slice(0, 400));
      }
      for (const f of this.oyentes) {
        try { f(m); } catch { /* un oyente roto no para la prueba */ }
      }
    });
  }

  enviar(metodo, params = {}, sessionId = undefined) {
    const id = ++this.n;
    return new Promise((ok, mal) => {
      this.pendientes.set(id, { ok, mal });
      this.ws.send(JSON.stringify({ id, method: metodo, params, ...(sessionId ? { sessionId } : {}) }));
      setTimeout(() => {
        if (this.pendientes.delete(id)) mal(new Error(`sin respuesta a ${metodo} en 60 s`));
      }, 60000);
    });
  }
}

/**
 * Vigila, desde dentro de la página y cada 20 ms, si la TABLA de alarmas
 * deja de estar en pantalla (que es lo que se veía en planta: la lista
 * cambiada por «Leyendo las alarmas de la base de datos…»). Un vistazo
 * desde fuera cada cierto tiempo podría perdérselo; esto no.
 */
const VIGIA = `(() => {
  window.__v = { activo: false, sinTabla: 0, leyendo: 0 };
  setInterval(() => {
    const v = window.__v;
    if (!v.activo) return;
    if (!document.querySelector('table')) v.sinTabla += 1;
    const m = document.querySelector('main') || document.body;
    if (m && m.textContent.includes('Leyendo las alarmas de la base de datos')) v.leyendo += 1;
  }, 20);
})();`;

class Pagina {
  constructor(canal, sessionId, base) {
    this.canal = canal;
    this.sessionId = sessionId;
    this.base = base;
    /** Todo lo que la página le pide al servidor, en orden. */
    this.peticiones = [];
    const porId = new Map();
    canal.oyentes.push((m) => {
      if (m.sessionId !== sessionId) return;
      if (m.method === 'Network.requestWillBeSent') {
        const q = m.params.request;
        const p = { metodo: q.method, url: q.url, cuerpo: q.postData ?? null, estado: null };
        porId.set(m.params.requestId, p);
        this.peticiones.push(p);
      } else if (m.method === 'Network.responseReceived') {
        const p = porId.get(m.params.requestId);
        if (p) p.estado = m.params.response.status;
      } else if (m.method === 'Fetch.requestPaused') {
        void this.#interceptar(m.params);
      }
    });
  }

  /** Las dos listas que se imitan; todo lo demás sigue al servidor. */
  async #interceptar(p) {
    const ruta = new URL(p.request.url).pathname;
    let cuerpo = null;
    if (p.request.method === 'GET' && ruta === '/tags') {
      cuerpo = { plc: null, tags: TAGS };
    } else if (p.request.method === 'GET' && ruta === '/escritura/permitidos') {
      cuerpo = {
        tags: TAGS.map((t) => ({ plc_id: t.plc, tag: t.tag, minimo: null, maximo: null, descripcion: '' })),
        num_tags: TAGS.length,
      };
    }
    try {
      if (cuerpo) {
        await this.enviar('Fetch.fulfillRequest', {
          requestId: p.requestId, responseCode: 200,
          responseHeaders: [{ name: 'Content-Type', value: 'application/json' }],
          body: Buffer.from(JSON.stringify(cuerpo), 'utf8').toString('base64'),
        });
      } else {
        await this.enviar('Fetch.continueRequest', { requestId: p.requestId });
      }
    } catch { /* la página ya se fue */ }
  }

  enviar(metodo, params = {}) {
    return this.canal.enviar(metodo, params, this.sessionId);
  }

  async ev(expresion) {
    const r = await this.enviar('Runtime.evaluate', {
      expression: expresion, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) {
      throw new Error((r.exceptionDetails.exception && r.exceptionDetails.exception.description)
        || r.exceptionDetails.text);
    }
    return r.result.value;
  }

  /** Como `ev`, pero una página a medio cargar cuenta como «todavía no». */
  async mira(expresion) {
    try { return await this.ev(expresion); } catch { return null; }
  }

  async ir(ruta) {
    await this.enviar('Page.navigate', { url: this.base + ruta });
  }

  ruta() {
    return this.mira('location.pathname');
  }

  /**
   * Un clic de verdad (con el ratón) en el centro de lo que devuelva la
   * expresión, después de traerlo a la vista.
   */
  async clicEn(expresion) {
    const c = await this.mira(`(() => {
      const e = ${expresion};
      if (!e) return null;
      e.scrollIntoView({ block: 'center', inline: 'center' });
      const r = e.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    })()`);
    if (!c) return false;
    await dormir(60);
    for (const type of ['mousePressed', 'mouseReleased']) {
      await this.enviar('Input.dispatchMouseEvent', {
        type, x: c.x, y: c.y, button: 'left', clickCount: 1 });
    }
    return true;
  }

  clic(selector) {
    return this.clicEn(`document.querySelector(${j(selector)})`);
  }

  /** Letra a letra, como una persona. */
  async teclear(texto, pausa = 60) {
    for (const letra of texto) {
      await this.enviar('Input.insertText', { text: letra });
      await dormir(pausa);
    }
  }

  async tecla(key, vk, text = undefined) {
    const comun = { key, code: key, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk };
    await this.enviar('Input.dispatchKeyEvent', {
      type: text ? 'keyDown' : 'rawKeyDown', ...comun,
      ...(text ? { text, unmodifiedText: text } : {}) });
    await this.enviar('Input.dispatchKeyEvent', { type: 'keyUp', ...comun });
  }
  enter() { return this.tecla('Enter', 13, '\r'); }
  tab() { return this.tecla('Tab', 9); }
  borrar() { return this.tecla('Backspace', 8); }
}

// ---------------------------------------------------------------------- //
// Lo que se mira en la página
// ---------------------------------------------------------------------- //
const FORMULARIO = `(() => {
  const u = document.querySelector('#usuario');
  const c = document.querySelector('#password');
  const visible = (e) => !!e && e.getBoundingClientRect().width > 0;
  return visible(u) && visible(c) && !document.querySelector('#confirmar');
})()`;

const SEL_RESET = (id) => `input[aria-label="Tag de reset de la alarma ${id}"]`;
const SEL_NOMBRE = (id) => `input[aria-label="Nombre de la alarma ${id}"]`;
const SEL_ACCION = (id) => `select[aria-label="Qué se escribe en el tag de reset de la alarma ${id}"]`;
const SEL_CONDICION = (id) => `select[aria-label="Cómo se evalúa la alarma ${id}"]`;
const SEL_DEF_CONDICION = 'select[aria-label="Condición por defecto de una alarma nueva"]';
const SEL_DEF_RESET = 'select[aria-label="Acción por defecto del reset al reconocer"]';
const SEL_ACCION_BLOQUE = 'select[aria-label="Qué se escribe en el tag de reset, en bloque"]';

/** Lo elegido en un desplegable, y lo que ofrece. */
const DESPLEGABLE = (selector) => `(() => {
  const s = document.querySelector(${j(selector)});
  return s ? { valor: s.value, opciones: [...s.options].map((o) => o.value) } : null;
})()`;

/**
 * Elegir en un desplegable. No se puede con el ratón (la lista de un
 * <select> la pinta el sistema, fuera de la página): se le pone el valor y
 * se avisa con el mismo `change` que da el navegador al elegir.
 */
const ELEGIR = (selector, valor) => `(() => {
  const s = document.querySelector(${j(selector)});
  if (!s) return false;
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, ${j(valor)});
  s.dispatchEvent(new Event('change', { bubbles: true }));
  return true;
})()`;

/** Los ids de las alarmas que hay en la tabla, en su orden. */
const IDS_EN_TABLA = `[...document.querySelectorAll(
  'tbody input[aria-label^="Tag de reset de la alarma"]')]
  .map((e) => Number(e.getAttribute('aria-label').split(' ').pop()))`;

/** Cómo está la casilla del tag de reset de esa alarma. */
const CASILLA = (id) => `(() => {
  const e = document.querySelector(${j(SEL_RESET(id))});
  if (!e) return null;
  const celda = e.closest('td');
  const falta = celda.querySelector('[data-falta-reset]');
  const accion = document.querySelector(${j(SEL_ACCION(id))});
  return {
    valor: e.value,
    conFoco: document.activeElement === e,
    falta: falta ? falta.textContent.trim() : '',
    accion: accion ? accion.value : null,
    opciones: [...celda.querySelectorAll('[role="option"]')].map((o) => o.textContent.trim()),
  };
})()`;

/** Cómo está la pantalla entera. */
const PANTALLA = `(() => {
  const v = window.__v || {};
  const t = document.querySelector('table');
  const cuerpo = document.body.innerText;
  return {
    mismaTabla: !!t && t === window.__tabla,
    filas: t ? t.querySelectorAll('tbody input[aria-label^="Tag de reset de la alarma"]').length : 0,
    sinTabla: v.sinTabla || 0,
    leyendo: v.leyendo || 0,
    noSePudo: cuerpo.includes('No se pudo guardar'),
    aviso: (document.querySelector('[role="alert"]:not([data-falta-reset])') || {}).textContent || '',
  };
})()`;

async function entrar(pagina, cuenta) {
  if (!await esperar(() => pagina.mira(FORMULARIO), 40)) return false;
  for (const [sel, texto] of [['#usuario', cuenta.usuario], ['#password', cuenta.clave]]) {
    const ok = await pagina.ev(`(() => {
      const e = document.querySelector(${j(sel)});
      if (!e) return false;
      e.focus();
      e.select && e.select();
      return document.activeElement === e;
    })()`);
    if (!ok) return false;
    await pagina.enviar('Input.insertText', { text: texto });
  }
  return pagina.clic('button[type="submit"]');
}

/** Foco en la casilla con un clic, y todo su texto seleccionado. */
async function entrarEnCasilla(pagina, selector) {
  if (!await pagina.clic(selector)) return false;
  await dormir(120);
  return pagina.ev(`(() => {
    const e = document.querySelector(${j(selector)});
    if (!e || document.activeElement !== e) return false;
    e.select();
    return true;
  })()`);
}

// ---------------------------------------------------------------------- //
// La prueba
// ---------------------------------------------------------------------- //
async function pruebas() {
  if (!fs.existsSync(path.join(RAIZ, 'frontend', 'dist', 'index.html'))) {
    throw new Error('Falta construir la vista: cd frontend && npm ci && npm run build');
  }
  const chrome = buscarChrome();
  if (!chrome) throw new Error('No encuentro Chrome. Indica su ruta en CHROME_BIN.');

  titulo(`0 · Servidor con una cuenta y ${N_ALARMAS} alarmas en la base`);
  const srv = lanzar('api', PYTHON, ['-m', 'uvicorn', 'app.main:app', '--port', String(P_API),
    '--host', '127.0.0.1', '--log-level', 'warning']);
  if (!await esperar(async () => (await fetch(`${LOCAL}/auth/estado`)).ok, 90)) {
    throw new Error(`El servidor no arranca:\n${cola(srv.registro)}`);
  }
  const base = path.join(TMP, 'd.db');
  await api('POST', '/db/provision', { motor: 'sqlite', base_datos: base, crear_esquema: true });
  await api('POST', '/db', { db_id: 'local', motor: 'sqlite', base_datos: base });
  const [sReg, rReg] = await api('POST', '/auth/registro',
    { usuario: CUENTA.usuario, password: CUENTA.clave });
  const [sLog, rLog] = await api('POST', '/auth/login',
    { usuario: CUENTA.usuario, password: CUENTA.clave });
  if (!ck('la cuenta se crea y entra', sLog === 200 && rLog && !!rLog.token,
    `registro ${sReg} ${j(rReg).slice(0, 160)} · login ${sLog} ${j(rLog).slice(0, 160)}`)) {
    return;
  }
  TOKEN_API = rLog.token;

  // Las alarmas. La segunda ya trae reset, con «Poner a 0».
  const ids = [];
  for (let i = 1; i <= N_ALARMAS; i++) {
    const cuerpo = {
      nombre: `Alarma_${i}`, texto: `Falla ${i} de la línea`, clase: 'Error',
      tag: `${PLC}|DB_Alarmas.Falla_${i}`, comparador: 'bit', bit_disparo: 0, activo: 1,
    };
    if (i === 2) cuerpo.tag_reconocimiento = `${PLC}|DB_Alarmas.Reset_L1|accion=poner_0`;
    const [s, r] = await api('POST', '/crud/alarmas_def', cuerpo);
    if (!(s === 200 && r && r.id != null)) {
      ck(`crear la alarma ${i}`, false, `${s} ${j(r).slice(0, 200)}`);
      return;
    }
    ids.push(Number(r.id));
  }
  const [A, B, C, D, E, F] = ids;
  ck(`hay ${N_ALARMAS} alarmas, y la ${B} ya tiene reset con «Poner a 0»`,
    ids.length === N_ALARMAS
      && (await resetDe(B)) === `${PLC}|DB_Alarmas.Reset_L1|accion=poner_0`
      && (await resetDe(A)) === null, j(await resetDe(B)));

  const perfil = path.join(TMP, 'chrome');
  lanzar('chrome', chrome, ['--headless=new', '--no-sandbox', '--disable-gpu',
    '--disable-dev-shm-usage', '--remote-debugging-port=0', '--remote-allow-origins=*',
    `--user-data-dir=${perfil}`, '--window-size=1920,1080', '--no-first-run',
    '--no-proxy-server',
    '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
    '--disable-backgrounding-occluded-windows', 'about:blank']);
  const puerto = await esperar(() => {
    const f = path.join(perfil, 'DevToolsActivePort');
    return fs.existsSync(f) ? fs.readFileSync(f, 'utf8').split('\n') : null;
  }, 40);
  if (!puerto) throw new Error(`Chrome no abrió su puerto de depuración:\n${cola(path.join(TMP, 'chrome.log'))}`);
  const ws = new WebSocket(`ws://127.0.0.1:${puerto[0].trim()}${puerto[1].trim()}`);
  await new Promise((ok, mal) => {
    ws.addEventListener('open', ok, { once: true });
    ws.addEventListener('error', () => mal(new Error('no conecta con Chrome')), { once: true });
  });
  const canal = new Canal(ws);

  const { browserContextId } = await canal.enviar('Target.createBrowserContext');
  const { targetId } = await canal.enviar('Target.createTarget', {
    url: 'about:blank', browserContextId });
  const { sessionId } = await canal.enviar('Target.attachToTarget', { targetId, flatten: true });
  const p = new Pagina(canal, sessionId, LOCAL);
  await p.enviar('Runtime.enable');
  await p.enviar('Page.enable');
  await p.enviar('Network.enable');
  await p.enviar('Fetch.enable', { patterns: [
    { urlPattern: '*/tags', requestStage: 'Request' },
    { urlPattern: '*/tags?*', requestStage: 'Request' },
    { urlPattern: '*/escritura/permitidos', requestStage: 'Request' },
  ] });
  await p.enviar('Page.addScriptToEvaluateOnNewDocument', { source: VIGIA });

  /** Los PATCH a `alarmas_def` desde la petición número `desde`. */
  const parches = (desde = 0) => p.peticiones.slice(desde)
    .filter((q) => q.metodo === 'PATCH' && q.url.includes('/crud/alarmas_def/'))
    .map((q) => {
      let cuerpo = null;
      try { cuerpo = JSON.parse(q.cuerpo); } catch { cuerpo = q.cuerpo; }
      return {
        id: Number(new URL(q.url).pathname.split('/').pop()),
        cuerpo, estado: q.estado,
      };
    });
  /** Espera a que haya `n` PATCH respondidos desde `desde`. */
  const esperarParches = (desde, n, segundos = 8) => esperar(() => {
    const l = parches(desde);
    return l.length >= n && l.every((x) => x.estado !== null) ? l : null;
  }, segundos);
  /** Cuántas veces se ha pedido la lista entera de alarmas. */
  const lecturas = (desde = 0) => p.peticiones.slice(desde)
    .filter((q) => q.metodo === 'GET' && /\/crud\/alarmas_def(\?|$)/.test(q.url)).length;

  titulo('1 · Entrar y abrir Diseñador → Alarmas');
  await p.ir('/');
  ck('la cuenta entra con su usuario y contraseña', await entrar(p, CUENTA));
  ck('llega al menú', !!await esperar(async () => (await p.ruta()) === '/menu', 30), await p.ruta());
  await p.ir('/designer');
  const PESTANA = `[...document.querySelectorAll('header button')]
    .find((b) => b.textContent.trim() === 'Alarmas')`;
  if (!ck('el Diseñador abre, con su pestaña «Alarmas»',
    !!await esperar(() => p.mira(`!!(${PESTANA})`), 40),
    `${await p.ruta()} · ${String(await p.mira('document.body.innerText')).slice(0, 200)}`)) {
    return;
  }
  await p.clicEn(PESTANA);
  const lista = await esperar(async () => {
    const n = await p.mira(
      `document.querySelectorAll('tbody input[aria-label^="Tag de reset de la alarma"]').length`);
    return n >= N_ALARMAS ? n : null;
  }, 40);
  if (!ck(`la tabla enseña las ${N_ALARMAS} alarmas`, lista === N_ALARMAS,
    `${lista} · ${String(await p.mira('document.body.innerText')).slice(0, 300)}`)) {
    return;
  }
  // Desde aquí se vigila que la tabla no deje de estar, y que sea LA MISMA.
  await p.ev(`(() => { window.__tabla = document.querySelector('table');
    window.__v.sinTabla = 0; window.__v.leyendo = 0; window.__v.activo = true; })()`);
  await dormir(1500);          // que termine de pedir las listas de tags
  const casB = await p.ev(CASILLA(B));
  ck(`la alarma ${B} enseña su reset y su acción («Poner a 0»)`,
    casB && casB.valor === `${PLC}|DB_Alarmas.Reset_L1` && casB.accion === 'poner_0', j(casB));

  // ── A. Escribir a mano, con pausas ─────────────────────────────────
  titulo(`A · Escribir el tag a mano, con pausas (alarma ${A})`);
  let n0 = p.peticiones.length;
  ck('clic en la casilla del tag de reset: toma el foco', await entrarEnCasilla(p, SEL_RESET(A)));
  await p.teclear('MOTOR');
  await dormir(1300);                    // más que los 0,6 s del guardado
  await p.teclear('L34.RESET');
  await dormir(1300);
  let cas = await p.ev(CASILLA(A));
  let pan = await p.ev(PANTALLA);
  ck('A: mientras se escribe NO se manda nada al servidor',
    parches(n0).length === 0, j(parches(n0)));
  ck('A: la lista de alarmas no desaparece ni se vuelve a leer',
    pan.mismaTabla && pan.sinTabla === 0 && pan.leyendo === 0 && pan.filas === N_ALARMAS
      && lecturas(n0) === 0,
    `${j(pan)} · lecturas ${lecturas(n0)}`);
  ck('A: lo escrito sigue en la casilla, y el cursor en ella',
    !!cas && cas.valor === 'MOTORL34.RESET' && cas.conFoco, j(cas));
  ck('A: no sale «No se pudo guardar»', pan.noSePudo === false, pan.aviso.slice(0, 160));

  // Salir de la casilla sin el PLC delante: ni se manda ni se pierde.
  await p.tab();
  await dormir(1300);
  cas = await p.ev(CASILLA(A));
  pan = await p.ev(PANTALLA);
  ck('A: al salir sin el PLC delante no se manda nada',
    parches(n0).length === 0 && (await resetDe(A)) === null,
    `${j(parches(n0))} · en la base: ${j(await resetDe(A))}`);
  ck('A: la casilla dice qué falta, y conserva lo escrito',
    !!cas && /falta el PLC/.test(cas.falta) && cas.valor === 'MOTORL34.RESET' && !cas.conFoco,
    j(cas));
  ck('A: y la lista sigue en su sitio, sin aviso de error',
    pan.mismaTabla && pan.sinTabla === 0 && pan.noSePudo === false, j(pan));

  // Ahora entero, con una pausa justo cuando YA tiene forma de tag.
  ck('A: se vuelve a la casilla', await entrarEnCasilla(p, SEL_RESET(A)));
  await p.teclear(`${PLC}|MOT`);
  await dormir(1300);
  ck('A: un tag a medias que ya tiene la forma tampoco se guarda mientras se escribe',
    parches(n0).length === 0 && (await resetDe(A)) === null, j(parches(n0)));
  await p.teclear('ORL34.RESET_FALLAS');
  await p.enter();
  let hechos = await esperarParches(n0, 1);
  await dormir(900);
  cas = await p.ev(CASILLA(A));
  pan = await p.ev(PANTALLA);
  ck('A: con Enter se guarda UNA vez, y el tag entero',
    !!hechos && parches(n0).length === 1 && hechos[0].id === A && hechos[0].estado === 200
      && hechos[0].cuerpo && hechos[0].cuerpo.tag_reconocimiento === `${PLC}|MOTORL34.RESET_FALLAS`,
    j(parches(n0)));
  ck('A: en la base queda ese tag',
    (await resetDe(A)) === `${PLC}|MOTORL34.RESET_FALLAS`, j(await resetDe(A)));
  ck('A: la casilla lo enseña, sin aviso, y aparece debajo qué se escribe (Pulso)',
    !!cas && cas.valor === `${PLC}|MOTORL34.RESET_FALLAS` && cas.falta === ''
      && cas.accion === 'pulso' && cas.opciones.length === 0, j(cas));
  ck('A: todo sin que la lista desaparezca',
    pan.mismaTabla && pan.sinTabla === 0 && pan.leyendo === 0 && pan.noSePudo === false
      && lecturas(n0) === 0, `${j(pan)} · lecturas ${lecturas(n0)}`);

  // ── B. Buscar y elegir de la lista ─────────────────────────────────
  titulo(`B · Escribir para buscar y elegir de la lista (alarmas ${C} y ${D})`);
  n0 = p.peticiones.length;
  ck('B: clic en la casilla', await entrarEnCasilla(p, SEL_RESET(C)));
  await p.teclear('reset_l');
  await dormir(1300);
  await p.teclear('3');
  await dormir(1300);
  cas = await p.ev(CASILLA(C));
  ck('B: lo escrito filtra la lista y no se manda nada',
    !!cas && cas.valor === 'reset_l3' && cas.opciones.length === 1
      && cas.opciones[0].includes('DB_Alarmas.Reset_L3') && parches(n0).length === 0,
    `${j(cas)} · ${j(parches(n0))}`);
  await p.clicEn(`document.querySelector(${j(SEL_RESET(C))}).closest('td').querySelector('[role="option"]')`);
  hechos = await esperarParches(n0, 1);
  await dormir(900);
  cas = await p.ev(CASILLA(C));
  ck('B: al elegirlo se guarda ese tag, una vez',
    !!hechos && parches(n0).length === 1 && hechos[0].id === C && hechos[0].estado === 200
      && hechos[0].cuerpo.tag_reconocimiento === `${PLC}|DB_Alarmas.Reset_L3`
      && (await resetDe(C)) === `${PLC}|DB_Alarmas.Reset_L3`,
    `${j(parches(n0))} · en la base: ${j(await resetDe(C))}`);
  ck('B: la casilla enseña el tag elegido y la lista se recoge',
    !!cas && cas.valor === `${PLC}|DB_Alarmas.Reset_L3` && cas.opciones.length === 0
      && cas.falta === '', j(cas));

  n0 = p.peticiones.length;
  ck('B: otra alarma, y se escribe ENTERO un tag que otro contiene',
    await entrarEnCasilla(p, SEL_RESET(D)));
  await p.teclear(`${PLC}|DB_Alarmas.Reset_L2`);
  await dormir(1300);
  cas = await p.ev(CASILLA(D));
  ck('B: la lista ofrece los dos, con el que está escrito entero el primero',
    !!cas && cas.opciones.length === 2 && /Reset_L2(?!_Old)/.test(cas.opciones[0])
      && cas.opciones[1].includes('Reset_L2_Old') && parches(n0).length === 0,
    `${j(cas)} · ${j(parches(n0))}`);
  await p.enter();
  hechos = await esperarParches(n0, 1);
  await dormir(900);
  ck('B: Enter se lleva el que está escrito, no el «_Old»',
    !!hechos && parches(n0).length === 1 && hechos[0].estado === 200
      && hechos[0].cuerpo.tag_reconocimiento === `${PLC}|DB_Alarmas.Reset_L2`
      && (await resetDe(D)) === `${PLC}|DB_Alarmas.Reset_L2`,
    `${j(parches(n0))} · en la base: ${j(await resetDe(D))}`);

  // ── C. Cambiar y quitar un reset que ya estaba ─────────────────────
  titulo(`C · Cambiar y quitar el reset de una alarma que ya lo tenía (alarma ${B})`);
  n0 = p.peticiones.length;
  ck('C: clic en la casilla', await entrarEnCasilla(p, SEL_RESET(B)));
  await p.teclear(`${PLC}|DB_Alarmas.Reset_L`);
  await dormir(1300);
  ck('C: mientras se cambia, en la base sigue el reset de antes',
    parches(n0).length === 0
      && (await resetDe(B)) === `${PLC}|DB_Alarmas.Reset_L1|accion=poner_0`,
    `${j(parches(n0))} · ${j(await resetDe(B))}`);
  await p.teclear('3');
  // Con la lista abierta y sugerencias a la vista: Tab SALE de la casilla.
  await p.tab();
  hechos = await esperarParches(n0, 1);
  await dormir(900);
  cas = await p.ev(CASILLA(B));
  ck('C: al salir con Tab se guarda el tag nuevo, y conserva «Poner a 0»',
    !!hechos && parches(n0).length === 1 && hechos[0].estado === 200
      && hechos[0].cuerpo.tag_reconocimiento === `${PLC}|DB_Alarmas.Reset_L3|accion=poner_0`
      && (await resetDe(B)) === `${PLC}|DB_Alarmas.Reset_L3|accion=poner_0`,
    `${j(parches(n0))} · en la base: ${j(await resetDe(B))}`);
  ck('C: Tab sacó el foco de la casilla (no se quedó en la lista de sugerencias)',
    !!cas && !cas.conFoco && cas.valor === `${PLC}|DB_Alarmas.Reset_L3` && cas.accion === 'poner_0'
      && cas.opciones.length === 0
      && await p.ev(`!document.activeElement.closest('[role="listbox"]')`), j(cas));

  n0 = p.peticiones.length;
  ck('C: se vuelve a la casilla y se vacía', await entrarEnCasilla(p, SEL_RESET(B)));
  await p.borrar();
  await dormir(1300);
  cas = await p.ev(CASILLA(B));
  ck('C: vacía pero sin salir, todavía no se ha quitado nada',
    !!cas && cas.valor === '' && parches(n0).length === 0
      && (await resetDe(B)) === `${PLC}|DB_Alarmas.Reset_L3|accion=poner_0`,
    `${j(cas)} · ${j(parches(n0))}`);
  await p.clic(SEL_NOMBRE(B));           // salir con el ratón, a otra casilla
  hechos = await esperarParches(n0, 1);
  await dormir(900);
  cas = await p.ev(CASILLA(B));
  ck('C: al salir con la casilla vacía, el reset se quita',
    !!hechos && parches(n0).length === 1 && hechos[0].estado === 200
      && hechos[0].cuerpo.tag_reconocimiento === null && (await resetDe(B)) === null,
    `${j(parches(n0))} · en la base: ${j(await resetDe(B))}`);
  ck('C: y desaparece lo de «qué se escribe»',
    !!cas && cas.valor === '' && cas.accion === null && cas.falta === '', j(cas));

  // ── D. Un guardado que el servidor rechaza ─────────────────────────
  titulo(`D · Un guardado que el servidor rechaza (alarma ${E}), con otro cambio en la misma tanda (alarma ${F})`);
  n0 = p.peticiones.length;
  // Se lleva la tabla abajo del todo antes: así se ve también que no vuelve
  // arriba (que es lo que pasaba al releerla entera).
  const MALO = `${PLC}|DB_Alarmas.Reset_L1|accion=borrar`;
  ck('D: clic en la casilla del reset', await entrarEnCasilla(p, SEL_RESET(E)));
  await p.enviar('Input.insertText', { text: MALO });    // pegado, de una vez
  await p.enter();
  // Y enseguida, antes de que salga el guardado, otro cambio en OTRA fila.
  await p.ev(`(() => { const e = document.querySelector(${j(SEL_NOMBRE(F))}); e.focus();
    e.setSelectionRange(e.value.length, e.value.length); })()`);
  await p.enviar('Input.insertText', { text: '_cambiada' });
  hechos = await esperarParches(n0, 2);
  await dormir(1500);
  pan = await p.ev(PANTALLA);
  cas = await p.ev(CASILLA(E));
  const delMalo = (hechos || []).find((x) => x.id === E);
  const delBueno = (hechos || []).find((x) => x.id === F);
  ck('D: el servidor rechaza la acción que no existe (400)',
    !!delMalo && delMalo.estado === 400, j(parches(n0)));
  ck('D: el cambio de la otra fila, que iba detrás en la misma tanda, SÍ se guarda',
    !!delBueno && delBueno.estado === 200 && delBueno.cuerpo.nombre === `Alarma_6_cambiada`
      && ((await fila(F)) || {}).nombre === 'Alarma_6_cambiada',
    `${j(parches(n0))} · en la base: ${j(((await fila(F)) || {}).nombre)}`);
  ck('D: se avisa de qué alarma no se guardó y por qué',
    pan.noSePudo && pan.aviso.includes(`alarma ${E}`) && /no es una acción de reset/.test(pan.aviso),
    pan.aviso.slice(0, 260));
  ck('D: la lista NO desaparece: es la misma tabla, con todas sus filas',
    pan.mismaTabla && pan.sinTabla === 0 && pan.leyendo === 0 && pan.filas === N_ALARMAS, j(pan));
  ck('D: la fila rechazada vuelve a lo que hay guardado (sin reset)',
    !!cas && cas.valor === '' && cas.accion === null && (await resetDe(E)) === null,
    `${j(cas)} · en la base: ${j(await resetDe(E))}`);
  ck('D: y la otra fila conserva lo que se le escribió, con el cursor en ella',
    await p.ev(`(() => { const e = document.querySelector(${j(SEL_NOMBRE(F))});
      return e.value === 'Alarma_6_cambiada' && document.activeElement === e; })()`));
  ck('D: las alarmas que se cambiaron antes siguen como se dejaron',
    (await resetDe(A)) === `${PLC}|MOTORL34.RESET_FALLAS`
      && (await resetDe(C)) === `${PLC}|DB_Alarmas.Reset_L3`
      && (await p.ev(CASILLA(A))).valor === `${PLC}|MOTORL34.RESET_FALLAS`
      && (await p.ev(CASILLA(C))).valor === `${PLC}|DB_Alarmas.Reset_L3`);

  // ── E. En bloque ───────────────────────────────────────────────────
  titulo('E · «En bloque»: un tag a medias no se puede aplicar a todas');
  n0 = p.peticiones.length;
  await p.clicEn(`[...document.querySelectorAll('thead button')]
    .find((b) => b.textContent.trim() === 'En bloque')`);
  const SEL_BLOQUE = 'input[aria-label="Tag de reset para aplicar en bloque"]';
  const PONER = `[...document.querySelectorAll('[aria-label="Tag de reset en bloque"] button')]
    .find((b) => b.textContent.trim().startsWith('Poner en las'))`;
  if (ck('E: se abre la barra «en bloque»',
    !!await esperar(() => p.mira(`!!document.querySelector(${j(SEL_BLOQUE)})`), 10))) {
    await entrarEnCasilla(p, SEL_BLOQUE);
    await p.teclear('RESET');
    await dormir(300);
    ck('E: con «RESET» (sin el PLC) el botón de aplicar está apagado, y dice por qué',
      await p.ev(`(() => { const b = ${PONER}; return !!b && b.disabled && /falta el PLC/.test(b.title); })()`),
      j(await p.mira(`(() => { const b = ${PONER}; return b ? [b.disabled, b.title] : null; })()`)));
    await entrarEnCasilla(p, SEL_BLOQUE);
    await p.teclear(`${PLC}|DB_Alarmas.Reset_L1`);
    await dormir(300);
    ck('E: con el tag completo, se enciende',
      await p.ev(`(() => { const b = ${PONER}; return !!b && !b.disabled; })()`));
    await dormir(1000);
    ck('E: y escribir ahí no manda nada', parches(n0).length === 0, j(parches(n0)));
  }

  // ── F. Lo que nace «por defecto» ───────────────────────────────────
  titulo('F · Las dos elecciones «por defecto» de la barra de Alarmas');
  await p.clic('button[aria-label="Cerrar el reset en bloque"]');
  await dormir(300);
  /** Las altas de alarma pedidas desde la petición número `desde`. */
  const altas = (desde = 0) => p.peticiones.slice(desde)
    .filter((q) => q.metodo === 'POST' && new URL(q.url).pathname === '/crud/alarmas_def')
    .map((q) => {
      let cuerpo = null;
      try { cuerpo = JSON.parse(q.cuerpo); } catch { cuerpo = q.cuerpo; }
      return { cuerpo, estado: q.estado };
    });
  const AGREGAR = `[...document.querySelectorAll('button')]
    .find((b) => b.textContent.trim() === 'Agregar alarma')`;
  /** Pulsa «Agregar alarma» y devuelve el id de la que aparece (o null). */
  const agregar = async (desde) => {
    const antes = await p.ev(IDS_EN_TABLA);
    await p.clicEn(AGREGAR);
    await esperar(() => {
      const l = altas(desde);
      return l.length >= 1 && l.every((x) => x.estado !== null);
    }, 8);
    const nuevas = await esperar(async () => {
      const ahora = await p.ev(IDS_EN_TABLA);
      const n = ahora.filter((x) => !antes.includes(x));
      return n.length ? n : null;
    }, 8);
    await dormir(900);                   // que termine de bajar hasta la fila
    return nuevas && nuevas.length === 1 ? nuevas[0] : null;
  };

  let defC = await p.mira(DESPLEGABLE(SEL_DEF_CONDICION));
  let defR = await p.mira(DESPLEGABLE(SEL_DEF_RESET));
  if (ck('F: la barra tiene «Condición por defecto» y «Reset por defecto», con todas sus opciones',
    !!defC && !!defR
      && j(defC.opciones) === j(['bit', '!bit', '>', '>=', '<', '<=', '==', '!='])
      && j(defR.opciones) === j(['pulso', 'poner_1', 'poner_0', 'invertir']),
    `${j(defC)} · ${j(defR)}`)) {
    ck('F: de fábrica están en «Bit activo» y «Pulso»',
      defC.valor === 'bit' && defR.valor === 'pulso', `${defC.valor} · ${defR.valor}`);

    // De fábrica, una alarma nueva nace como siempre.
    n0 = p.peticiones.length;
    const N1 = await agregar(n0);
    ck('F: de fábrica, «Agregar alarma» crea una alarma en «Bit activo»',
      N1 !== null && altas(n0).length === 1 && altas(n0)[0].estado === 200
        && altas(n0)[0].cuerpo.comparador === 'bit'
        && ((await fila(N1)) || {}).comparador === 'bit',
      `${N1} · ${j(altas(n0))}`);

    // Se eligen las dos.
    n0 = p.peticiones.length;
    const antesA = await fila(A);
    const antesN1 = await fila(N1);
    await p.ev(ELEGIR(SEL_DEF_CONDICION, '!bit'));
    await p.ev(ELEGIR(SEL_DEF_RESET, 'poner_0'));
    await dormir(1300);
    defC = await p.ev(DESPLEGABLE(SEL_DEF_CONDICION));
    defR = await p.ev(DESPLEGABLE(SEL_DEF_RESET));
    ck('F: se eligen «Bit inactivo» y «Poner a 0», y la barra los enseña',
      defC.valor === '!bit' && defR.valor === 'poner_0', `${defC.valor} · ${defR.valor}`);
    ck('F: elegirlas no manda nada al servidor',
      parches(n0).length === 0 && altas(n0).length === 0,
      `${j(parches(n0))} · ${j(altas(n0))}`);
    ck('F: las alarmas que ya existían siguen con su condición y su reset',
      j(await fila(A)) === j(antesA) && j(await fila(N1)) === j(antesN1)
        && antesA.comparador === 'bit'
        && antesA.tag_reconocimiento === `${PLC}|MOTORL34.RESET_FALLAS`
        && (await p.ev(DESPLEGABLE(SEL_CONDICION(A)))).valor === 'bit'
        && (await p.ev(CASILLA(A))).accion === 'pulso',
      `${j((await fila(A)) || {}).slice(0, 200)}`);

    // Una alarma nueva nace con la condición elegida.
    n0 = p.peticiones.length;
    const N2 = await agregar(n0);
    const condN2 = N2 === null ? null : await p.mira(DESPLEGABLE(SEL_CONDICION(N2)));
    ck('F: ahora «Agregar alarma» crea la alarma en «Bit inactivo»',
      N2 !== null && altas(n0).length === 1 && altas(n0)[0].estado === 200
        && altas(n0)[0].cuerpo.comparador === '!bit'
        && ((await fila(N2)) || {}).comparador === '!bit'
        && !!condN2 && condN2.valor === '!bit',
      `${N2} · ${j(altas(n0))} · ${j(condN2)}`);

    // Y el reset que se le pone nace con la acción elegida: eligiéndolo de
    // la lista…
    n0 = p.peticiones.length;
    ck('F: clic en la casilla del reset de la alarma nueva',
      N2 !== null && await entrarEnCasilla(p, SEL_RESET(N2)));
    await p.teclear(`${PLC}|DB_Alarmas.Reset_L1`);
    await p.enter();
    hechos = await esperarParches(n0, 1);
    await dormir(900);
    cas = N2 === null ? null : await p.ev(CASILLA(N2));
    ck('F: al ponerle tag de reset (de la lista), nace con «Poner a 0»',
      !!hechos && parches(n0).length === 1 && hechos[0].estado === 200
        && hechos[0].cuerpo.tag_reconocimiento === `${PLC}|DB_Alarmas.Reset_L1|accion=poner_0`
        && (await resetDe(N2)) === `${PLC}|DB_Alarmas.Reset_L1|accion=poner_0`
        && !!cas && cas.accion === 'poner_0' && cas.valor === `${PLC}|DB_Alarmas.Reset_L1`,
      `${j(parches(n0))} · ${j(cas)}`);
    // … y escribiéndolo a mano, en una alarma de las de antes que no tenía.
    const G = ids[6];
    n0 = p.peticiones.length;
    ck('F: clic en la casilla de una alarma de antes que no tenía reset',
      await entrarEnCasilla(p, SEL_RESET(G)));
    await p.teclear(`${PLC}|MOTORL35.RESET_FALLAS`);
    await p.enter();
    hechos = await esperarParches(n0, 1);
    await dormir(900);
    ck('F: escrito a mano donde no había reset, también nace con «Poner a 0»',
      !!hechos && parches(n0).length === 1 && hechos[0].estado === 200
        && hechos[0].cuerpo.tag_reconocimiento === `${PLC}|MOTORL35.RESET_FALLAS|accion=poner_0`
        && (await p.ev(CASILLA(G))).accion === 'poner_0',
      j(parches(n0)));

    // Un reset que YA estaba no cambia de acción por cambiarle el tag.
    n0 = p.peticiones.length;
    ck(`F: clic en la casilla de la alarma ${C}, que ya tenía reset con «Pulso»`,
      await entrarEnCasilla(p, SEL_RESET(C)));
    await p.teclear(`${PLC}|DB_Alarmas.Reset_L1`);
    await p.enter();
    hechos = await esperarParches(n0, 1);
    await dormir(900);
    ck('F: al cambiarle el tag, el reset que ya estaba conserva su «Pulso»',
      !!hechos && parches(n0).length === 1 && hechos[0].estado === 200
        && hechos[0].cuerpo.tag_reconocimiento === `${PLC}|DB_Alarmas.Reset_L1`
        && (await resetDe(C)) === `${PLC}|DB_Alarmas.Reset_L1`
        && (await p.ev(CASILLA(C))).accion === 'pulso',
      j(parches(n0)));

    // «En bloque» arranca con la acción elegida.
    await p.clicEn(`[...document.querySelectorAll('thead button')]
      .find((b) => b.textContent.trim() === 'En bloque')`);
    const accionBloque = await esperar(() => p.mira(DESPLEGABLE(SEL_ACCION_BLOQUE)), 10);
    ck('F: la barra «En bloque» se abre con «Poner a 0» ya elegido',
      !!accionBloque && accionBloque.valor === 'poner_0', j(accionBloque));
    await p.clic('button[aria-label="Cerrar el reset en bloque"]');
    await dormir(300);

    // Una condición analógica por defecto: nace sin límite, a la espera.
    n0 = p.peticiones.length;
    await p.ev(ELEGIR(SEL_DEF_CONDICION, '>'));
    await dormir(300);
    const N3 = await agregar(n0);
    const filaN3 = N3 === null ? null : await fila(N3);
    ck('F: con «Mayor que» por defecto, la alarma nueva nace en «Mayor que» y sin límite',
      N3 !== null && altas(n0).length === 1 && altas(n0)[0].estado === 200
        && altas(n0)[0].cuerpo.comparador === '>'
        && !!filaN3 && filaN3.comparador === '>' && filaN3.valor_limite == null
        && (await p.ev(DESPLEGABLE(SEL_CONDICION(N3)))).valor === '>',
      `${N3} · ${j(altas(n0))} · ${j(filaN3).slice(0, 200)}`);

    // Se recuerdan: al volver a abrir la pantalla siguen elegidas.
    const guardadoEnElEquipo = await p.ev(`localStorage.getItem('hmi.alarmas.defecto')`);
    // Se sale al menú y se vuelve a entrar: la pantalla se carga de cero.
    await p.ir('/menu');
    await esperar(async () => (await p.ruta()) === '/menu'
      && !(await p.mira(`!!(${PESTANA})`)), 30);
    await p.ir('/designer');
    await esperar(() => p.mira(`!!(${PESTANA})`), 40);
    await p.clicEn(PESTANA);
    const otraVez = await esperar(async () => {
      const l = await p.mira(IDS_EN_TABLA);
      return l && l.length >= N_ALARMAS + 3 ? l : null;
    }, 40);
    defC = await p.mira(DESPLEGABLE(SEL_DEF_CONDICION));
    defR = await p.mira(DESPLEGABLE(SEL_DEF_RESET));
    ck('F: al volver a abrir la pantalla, las dos siguen elegidas',
      !!otraVez && otraVez.length === N_ALARMAS + 3
        && !!defC && defC.valor === '>' && !!defR && defR.valor === 'poner_0'
        && guardadoEnElEquipo === j({ comparador: '>', accionReset: 'poner_0' }),
      `${j(otraVez && otraVez.length)} · ${j(defC && defC.valor)} · ${j(defR && defR.valor)} · ${guardadoEnElEquipo}`);
    ck('F: y las alarmas de antes siguen como estaban, también al releerlas',
      j(await fila(A)) === j(antesA)
        && ((await p.mira(DESPLEGABLE(SEL_CONDICION(A)))) || {}).valor === 'bit'
        && ((await p.mira(DESPLEGABLE(SEL_CONDICION(N1)))) || {}).valor === 'bit'
        && ((await p.mira(DESPLEGABLE(SEL_CONDICION(N2)))) || {}).valor === '!bit'
        && ((await p.mira(CASILLA(N2))) || {}).accion === 'poner_0'
        && ((await p.mira(CASILLA(C))) || {}).accion === 'pulso');

    // Caben en la barra: en una ventana de 1600 de ancho (la de la planta)
    // los dos desplegables van en la misma línea que «Agregar alarma».
    const MEDIDA = `(() => {
      const g = document.querySelector('[aria-label="Por defecto en lo nuevo"]');
      const b = ${AGREGAR};
      if (!g || !b) return null;
      const r = (e) => { const x = e.getBoundingClientRect();
        return { x: Math.round(x.left), y: Math.round(x.top), w: Math.round(x.width), h: Math.round(x.height) }; };
      return { ancho: innerWidth, barra: r(g.parentElement), grupo: r(g), agregar: r(b) };
    })()`;
    const enLinea = (m) => !!m && m.agregar.y < m.grupo.y + m.grupo.h
      && m.grupo.y < m.agregar.y + m.agregar.h && m.grupo.w > 200;
    await p.enviar('Emulation.setDeviceMetricsOverride',
      { width: 1600, height: 900, deviceScaleFactor: 1, mobile: false });
    await dormir(400);
    let medida = await p.mira(MEDIDA);
    ck('F: con 1600 de ancho, los dos desplegables caben en la línea de «Agregar alarma»',
      enLinea(medida), j(medida));
    await p.enviar('Emulation.setDeviceMetricsOverride',
      { width: 1366, height: 768, deviceScaleFactor: 1, mobile: false });
    await dormir(400);
    medida = await p.mira(MEDIDA);
    info(`con 1366 de ancho: ${enLinea(medida) ? 'en la misma línea' : 'la barra pasa a dos líneas'} ${j(medida)}`);
    await p.enviar('Emulation.clearDeviceMetricsOverride');
  }

  ck('sin errores de JavaScript en la página', canal.excepciones.length === 0,
    canal.excepciones.slice(0, 3).join(' | '));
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
