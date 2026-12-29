#!/usr/bin/env node
// =========================================================================
// probar_cerrar_sesion.mjs
//
// EL BOTÓN «SALIR» DEL RUNTIME (Vista previa), DESDE LA 1.6.10.
//
// Una cuenta que solo opera entra directo al runtime dentro de la ventana
// de Psi Core. No tiene menú al que volver, así que hasta la 1.6.9 la única
// forma de entrar con otra cuenta era apagar el programa desde el icono de
// junto al reloj. Ahora el runtime lleva un botón «Salir» al lado del de
// pantalla completa, SOLO en la ventana del programa (servidor o visor), y
// no en un navegador.
//
// Aquí se prueba con el servidor de verdad (con cuentas y SQLite) y la
// vista construida (frontend/dist) en un Chrome sin ventana. La ventana del
// programa se IMITA: a la página se le da el mismo `window.pywebview.api`
// que le da el programa (pantalla_completa, confirmar_cierre, estado), y se
// apunta lo que la página le pide. Lo que NO se ve aquí es la ventana real
// de Windows (WebView2): eso lo mira tools/probar_segundo_plano.py con el
// programa empaquetado.
//
//   A. Navegador, en el equipo servidor: el operador entra directo al
//      runtime y NO hay botón de cerrar sesión.
//   B. Ventana del programa, modo servidor: el botón está junto al de
//      pantalla completa; pregunta antes; Cancelar no cierra nada; al
//      aceptar se vuelve a la pantalla de usuario y contraseña, la sesión
//      queda cerrada también en el servidor y la ventana deja la pantalla
//      completa y deja de preguntar al cerrar. Después entra OTRA cuenta
//      (el supervisor), que también tiene el botón, y vuelve el operador.
//   C. Ventana del programa, modo visor (la página se pide por la dirección
//      de red del equipo, que es como el servidor reconoce a un visor): lo
//      mismo, y tras salir se queda en el inicio de sesión.
//   D. Visor en un navegador: sigue con su icono pequeño de siempre, y no
//      aparece el botón nuevo.
//
// Uso (hace falta haber construido la vista y tener Chrome):
//     cd frontend && npm ci && npm run build && cd ..
//     node tools/probar_cerrar_sesion.mjs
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
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'cerrar_sesion_'));
const P_API = 8097;
const LOCAL = `http://127.0.0.1:${P_API}`;

const SUPERVISOR = { usuario: 'hugo', clave: 'Planta2026!' };
const OPERADOR = { usuario: 'oper', clave: 'Operador2026!' };
const CLAVE_TOKEN = 'hmi.auth.token';

let fallos = 0;
function ck(desc, cond, extra = '') {
  console.log(`${cond ? '  OK    ' : '  FALLA '}${desc}${extra !== '' ? `   [${extra}]` : ''}`);
  if (!cond) fallos += 1;
  return !!cond;
}
const info = (t) => console.log(`        ${t}`);
const titulo = (t) => console.log(`\n${t}`);
const dormir = (ms) => new Promise((r) => setTimeout(r, ms));

async function esperar(fn, segundos, paso = 150) {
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

async function api(metodo, ruta, cuerpo, token) {
  const r = await fetch(LOCAL + ruta, {
    method: metodo,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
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

/** La dirección de red de este equipo: por ella, el servidor ve un visor. */
function direccionDeRed() {
  for (const lista of Object.values(os.networkInterfaces())) {
    for (const d of lista || []) {
      if (d.family === 'IPv4' && !d.internal && !d.address.startsWith('169.254.')) {
        return d.address;
      }
    }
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
    this.excepciones = new Map();          // sessionId -> textos
    ws.addEventListener('message', (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && this.pendientes.has(m.id)) {
        const { ok, mal } = this.pendientes.get(m.id);
        this.pendientes.delete(m.id);
        if (m.error) mal(new Error(m.error.message)); else ok(m.result);
      } else if (m.method === 'Runtime.exceptionThrown') {
        const d = m.params.exceptionDetails || {};
        const lista = this.excepciones.get(m.sessionId) || [];
        lista.push(String((d.exception && d.exception.description) || d.text || '').slice(0, 400));
        this.excepciones.set(m.sessionId, lista);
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
 * Lo que el programa le da a la página en su ventana (`js_api` de
 * pywebview): se define un momento DESPUÉS de cargar y se anuncia con
 * `pywebviewready`, como hace el programa. El estado y lo que la página pide
 * se guardan en `sessionStorage` para que sobrevivan a una recarga (la
 * ventana de verdad tampoco pierde su estado cuando la página recarga).
 */
const VENTANA_FALSA = `(() => {
  const K = '__prueba_ventana';
  const leer = () => {
    try { return JSON.parse(sessionStorage.getItem(K)) || { pc: false, cc: false, pedidos: [] }; }
    catch { return { pc: false, cc: false, pedidos: [] }; }
  };
  const guardar = (e) => sessionStorage.setItem(K, JSON.stringify(e));
  const poner = () => {
    window.pywebview = { api: {
      pantalla_completa: async (activar) => {
        const e = leer();
        e.pc = activar === undefined || activar === null ? !e.pc : !!activar;
        e.pedidos.push(['pantalla_completa', activar === undefined ? null : activar, location.pathname]);
        guardar(e);
        return e.pc;
      },
      confirmar_cierre: async (activo) => {
        const e = leer();
        e.cc = !!activo;
        e.pedidos.push(['confirmar_cierre', !!activo, location.pathname]);
        guardar(e);
        return e.cc;
      },
      estado: async () => {
        const e = leer();
        return { pantalla_completa: e.pc, confirmar_cierre: e.cc };
      },
    } };
    window.dispatchEvent(new Event('pywebviewready'));
  };
  window.__prueba_estado = leer;
  setTimeout(poner, 350);
})();`;

class Pagina {
  constructor(canal, sessionId, base) {
    this.canal = canal;
    this.sessionId = sessionId;
    this.base = base;
  }

  enviar(metodo, params = {}) {
    return this.canal.enviar(metodo, params, this.sessionId);
  }

  get excepciones() {
    return this.canal.excepciones.get(this.sessionId) || [];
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

  /** Como `ev`, pero una página a medio recargar cuenta como «todavía no». */
  async mira(expresion) {
    try { return await this.ev(expresion); } catch { return null; }
  }

  async ir(ruta) {
    await this.enviar('Page.navigate', { url: this.base + ruta });
  }

  ruta() {
    return this.mira('location.pathname');
  }

  /** Un clic de verdad (con el ratón) en el centro del elemento. */
  async clic(selector) {
    const c = await this.ev(`(() => {
      const e = document.querySelector(${JSON.stringify(selector)});
      if (!e) return null;
      const r = e.getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    })()`);
    if (!c) return false;
    for (const type of ['mousePressed', 'mouseReleased']) {
      await this.enviar('Input.dispatchMouseEvent', {
        type, x: c.x, y: c.y, button: 'left', clickCount: 1 });
    }
    return true;
  }

  /** Escribe en un campo como una persona: foco, y las letras. */
  async escribir(selector, texto) {
    const ok = await this.ev(`(() => {
      const e = document.querySelector(${JSON.stringify(selector)});
      if (!e) return false;
      e.focus();
      e.select && e.select();
      return document.activeElement === e;
    })()`);
    if (!ok) return false;
    await this.enviar('Input.insertText', { text: texto });
    return true;
  }
}

async function nuevaPagina(canal, base, conVentana) {
  // Un contexto aparte por caso: cada uno es un navegador «limpio», sin la
  // sesión del anterior.
  const { browserContextId } = await canal.enviar('Target.createBrowserContext');
  const { targetId } = await canal.enviar('Target.createTarget', {
    url: 'about:blank', browserContextId });
  const { sessionId } = await canal.enviar('Target.attachToTarget', { targetId, flatten: true });
  const pagina = new Pagina(canal, sessionId, base);
  await pagina.enviar('Runtime.enable');
  await pagina.enviar('Page.enable');
  if (conVentana) {
    await pagina.enviar('Page.addScriptToEvaluateOnNewDocument', { source: VENTANA_FALSA });
  }
  return pagina;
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

const TOKEN = `(localStorage.getItem(${JSON.stringify(CLAVE_TOKEN)})
  || sessionStorage.getItem(${JSON.stringify(CLAVE_TOKEN)}) || '')`;

/** Qué hay en la barra del runtime. `null` si la barra todavía no está. */
const BARRA = `(() => {
  const completa = document.querySelector(
    'header button[aria-label="Pantalla completa"], header button[aria-label="Salir de pantalla completa"]');
  if (!completa) return null;
  const nuevo = document.querySelector('header [data-cerrar-sesion]');
  const todos = [...document.querySelectorAll('header button[aria-label="Cerrar sesión"]')];
  const caja = (e) => { const r = e.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; };
  return {
    nuevo: !!nuevo,
    texto: nuevo ? nuevo.innerText.trim() : '',
    para: nuevo ? nuevo.getAttribute('title') : '',
    pegado: !!nuevo && nuevo.previousElementSibling === completa,
    cajaNuevo: nuevo ? caja(nuevo) : null,
    cajaCompleta: caja(completa),
    controles: todos.length,
    iconoViejo: todos.filter((b) => !b.hasAttribute('data-cerrar-sesion')).length,
    ancho: innerWidth,
  };
})()`;

async function entrar(pagina, cuenta) {
  if (!await esperar(() => pagina.mira(FORMULARIO), 40)) return false;
  if (!await pagina.escribir('#usuario', cuenta.usuario)) return false;
  if (!await pagina.escribir('#password', cuenta.clave)) return false;
  return pagina.clic('button[type="submit"]');
}

async function barraLista(pagina, segundos = 40) {
  return esperar(async () => (await pagina.ruta()) === '/preview' && pagina.mira(BARRA), segundos);
}

/** Pulsa «Salir» y espera la pregunta. */
async function pedirSalir(pagina) {
  if (!await pagina.clic('header [data-cerrar-sesion]')) return null;
  return esperar(() => pagina.mira(`(() => {
    const d = document.querySelector('[data-pregunta-cerrar-sesion]');
    return d ? d.innerText : null;
  })()`), 10);
}

const SIN_PREGUNTA = `!document.querySelector('[data-pregunta-cerrar-sesion]')`;

/**
 * El recorrido completo en la ventana del programa: entrar, ver el botón,
 * cancelar, salir, y quedar en el inicio de sesión con todo cerrado.
 */
async function salirEnVentana(pagina, cuenta, modo) {
  const barra = await barraLista(pagina);
  if (!ck(`${modo}: ${cuenta.usuario} está en el runtime`, !!barra,
    `${await pagina.ruta()} · ${String(await pagina.mira('document.body.innerText')).slice(0, 200)}`)) {
    return false;
  }
  const b = await esperar(async () => {
    const x = await pagina.mira(BARRA);
    return x && x.nuevo ? x : null;
  }, 15);
  if (!ck(`${modo}: aparece el botón «Salir»`, !!b, JSON.stringify(await pagina.mira(BARRA)))) {
    return false;
  }
  ck(`${modo}: está pegado al de pantalla completa, con su mismo alto`,
    b.pegado && Math.abs(b.cajaNuevo.h - b.cajaCompleta.h) < 1
      && b.cajaNuevo.x > b.cajaCompleta.x && b.cajaNuevo.x - (b.cajaCompleta.x + b.cajaCompleta.w) < 24
      && Math.abs(b.cajaNuevo.y - b.cajaCompleta.y) < 1,
    JSON.stringify({ nuevo: b.cajaNuevo, completa: b.cajaCompleta }));
  ck(`${modo}: dice «Salir», de quién es la sesión, y cabe entero en la pantalla`,
    b.texto === 'Salir' && String(b.para).includes(cuenta.usuario)
      && b.cajaNuevo.x + b.cajaNuevo.w <= b.ancho,
    `«${b.texto}» · ${b.para}`);
  ck(`${modo}: es el único control de cerrar sesión de la barra`,
    b.controles === 1 && b.iconoViejo === 0, `${b.controles} controles, ${b.iconoViejo} del icono viejo`);

  // Con el runtime en pantalla, la ventana pregunta antes de cerrar; y se
  // pone a pantalla completa, para ver que al salir se quita.
  const conRuntime = await esperar(async () => {
    const e = await pagina.mira('window.__prueba_estado()');
    return e && e.cc ? e : null;
  }, 10);
  ck(`${modo}: con el runtime en pantalla, la ventana pregunta antes de cerrarse`, !!conRuntime);
  await pagina.clic('header button[aria-label="Pantalla completa"]');
  ck(`${modo}: el botón de pantalla completa sigue haciendo lo suyo`,
    !!await esperar(async () => (await pagina.mira('window.__prueba_estado()') || {}).pc, 10));

  const token = await pagina.ev(TOKEN);
  ck(`${modo}: hay una sesión abierta`, token.length > 10);

  // Cancelar: no pasa nada.
  let pregunta = await pedirSalir(pagina);
  ck(`${modo}: «Salir» pregunta antes, y nombra la cuenta`,
    !!pregunta && pregunta.includes(cuenta.usuario) && pregunta.includes('Cancelar')
      && pregunta.includes('Cerrar sesión'), String(pregunta).replace(/\s+/g, ' ').slice(0, 200));
  await pagina.clic('[data-cerrar-sesion-no]');
  await esperar(() => pagina.mira(SIN_PREGUNTA), 10);
  await dormir(600);
  const [sMe, me] = await api('GET', '/auth/me', undefined, token);
  ck(`${modo}: «Cancelar» deja todo como estaba (runtime, sesión y ventana)`,
    await pagina.mira(SIN_PREGUNTA) && (await pagina.ruta()) === '/preview'
      && (await pagina.ev(TOKEN)) === token && sMe === 200 && me && me.autenticado === true
      && (await pagina.ev('window.__prueba_estado()')).pc === true,
    `${await pagina.ruta()} · /auth/me ${sMe} ${JSON.stringify(me).slice(0, 120)}`);

  // Esc también la cierra, sin sacar de la pantalla completa.
  pregunta = await pedirSalir(pagina);
  await pagina.enviar('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  await pagina.enviar('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  const cerrada = await esperar(() => pagina.mira(SIN_PREGUNTA), 10);
  await dormir(400);
  ck(`${modo}: Esc cierra la pregunta y no quita la pantalla completa`,
    !!pregunta && !!cerrada && (await pagina.ev('window.__prueba_estado()')).pc === true
      && (await pagina.ev(TOKEN)) === token);

  // Aceptar: al inicio de sesión.
  const antes = (await pagina.ev('window.__prueba_estado()')).pedidos.length;
  pregunta = await pedirSalir(pagina);
  const t0 = Date.now();
  await pagina.clic('[data-cerrar-sesion-si]');
  const enLogin = await esperar(async () => (await pagina.ruta()) === '/'
    && await pagina.mira(FORMULARIO), 30);
  if (!ck(`${modo}: al aceptar vuelve a la pantalla que pide usuario y contraseña`, !!enLogin,
    `${await pagina.ruta()} · ${String(await pagina.mira('document.body.innerText')).slice(0, 200)}`)) {
    return false;
  }
  info(`tarda ${Date.now() - t0} ms en estar otra vez en el inicio de sesión`);
  ck(`${modo}: en este equipo ya no queda la sesión guardada`, (await pagina.ev(TOKEN)) === '');
  const [sDespues, despues] = await api('GET', '/auth/me', undefined, token);
  ck(`${modo}: y en el servidor esa sesión ya no vale`,
    sDespues === 401 || (despues && despues.autenticado === false),
    `${sDespues} ${JSON.stringify(despues).slice(0, 120)}`);
  const e = await pagina.ev('window.__prueba_estado()');
  const pedidos = e.pedidos.slice(antes).map((p) => `${p[0]}(${p[1]})`);
  ck(`${modo}: la ventana sale de la pantalla completa y deja de preguntar al cerrarse`,
    e.pc === false && e.cc === false && pedidos.includes('pantalla_completa(false)')
      && pedidos.includes('confirmar_cierre(false)'),
    `pc=${e.pc} cc=${e.cc} · ${pedidos.join(', ')}`);
  await dormir(1500);
  ck(`${modo}: y se queda en el inicio de sesión (no vuelve sola al runtime)`,
    (await pagina.ruta()) === '/' && await pagina.mira(FORMULARIO)
      && (await pagina.ev('window.__prueba_estado()')).cc === false, await pagina.ruta());
  return true;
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

  titulo('0 · Servidor con cuentas: un supervisor y un operador');
  // En todas las direcciones: por 127.0.0.1 es «el propio servidor» y por
  // la dirección de red del equipo, «un visor».
  const srv = lanzar('api', PYTHON, ['-m', 'uvicorn', 'app.main:app', '--port', String(P_API),
    '--host', '0.0.0.0', '--log-level', 'warning']);
  if (!await esperar(async () => (await fetch(`${LOCAL}/auth/estado`)).ok, 90)) {
    throw new Error(`El servidor no arranca:\n${cola(srv.registro)}`);
  }
  const base = path.join(TMP, 'd.db');
  await api('POST', '/db/provision', { motor: 'sqlite', base_datos: base, crear_esquema: true });
  await api('POST', '/db', { db_id: 'local', motor: 'sqlite', base_datos: base });
  const [sReg, rReg] = await api('POST', '/auth/registro',
    { usuario: SUPERVISOR.usuario, password: SUPERVISOR.clave });
  const [sLog, rLog] = await api('POST', '/auth/login',
    { usuario: SUPERVISOR.usuario, password: SUPERVISOR.clave });
  if (!ck('la primera cuenta (supervisor) se crea y entra', sLog === 200 && rLog && !!rLog.token,
    `registro ${sReg} ${JSON.stringify(rReg).slice(0, 160)} · login ${sLog} ${JSON.stringify(rLog).slice(0, 160)}`)) {
    return;
  }
  const [sAlta, rAlta] = await api('POST', '/auth/usuarios',
    { usuario: OPERADOR.usuario, password: OPERADOR.clave, categoria: 'Usuarios' }, rLog.token);
  if (!ck('el supervisor da de alta al operador', sAlta === 200,
    `${sAlta} ${JSON.stringify(rAlta).slice(0, 160)}`)) return;
  const [, rOper] = await api('POST', '/auth/login',
    { usuario: OPERADOR.usuario, password: OPERADOR.clave });
  const [, meOper] = await api('GET', '/auth/me', undefined, rOper && rOper.token);
  ck('el operador no tiene permiso de diseño (es la cuenta que entra directo al runtime)',
    !!meOper && meOper.autenticado === true && meOper.permisos
      && meOper.permisos['editar_diseño'] === false && meOper.es_visor === false,
    JSON.stringify(meOper).slice(0, 240));

  const perfil = path.join(TMP, 'chrome');
  lanzar('chrome', chrome, ['--headless=new', '--no-sandbox', '--disable-gpu',
    '--disable-dev-shm-usage', '--remote-debugging-port=0', '--remote-allow-origins=*',
    `--user-data-dir=${perfil}`, '--window-size=1600,1000', '--no-first-run',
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
  const paginas = [];

  // ── A. Navegador, equipo servidor ──────────────────────────────────
  titulo('A · En un NAVEGADOR (equipo servidor): sin botón de cerrar sesión');
  const a = await nuevaPagina(canal, LOCAL, false);
  paginas.push(['A', a]);
  await a.ir('/');
  ck('A: el operador entra con su usuario y contraseña', await entrar(a, OPERADOR));
  const barraA = await barraLista(a);
  if (ck('A: entra directo al runtime, con su barra', !!barraA,
    `${await a.ruta()} · ${String(await a.mira('document.body.innerText')).slice(0, 200)}`)) {
    await dormir(2500);       // más de lo que tarda en anunciarse la ventana
    const b = await a.ev(BARRA);
    ck('A: en el navegador NO hay botón de cerrar sesión en el runtime',
      b.nuevo === false && b.controles === 0, JSON.stringify(b));
    ck('A: y la página no cree estar en la ventana del programa',
      await a.ev(`typeof window.pywebview === 'undefined'`));
  }

  // ── B. Ventana del programa, modo servidor ─────────────────────────
  titulo('B · En la VENTANA DEL PROGRAMA, modo servidor');
  const b = await nuevaPagina(canal, LOCAL, true);
  paginas.push(['B', b]);
  await b.ir('/');
  ck('B: el operador entra con su usuario y contraseña', await entrar(b, OPERADOR));
  if (await salirEnVentana(b, OPERADOR, 'B')) {
    // Otra cuenta, en la misma ventana y sin apagar nada.
    ck('B: ahora entra OTRA cuenta (el supervisor) en la misma ventana',
      await entrar(b, SUPERVISOR));
    const enMenu = await esperar(async () => (await b.ruta()) === '/menu', 30);
    ck('B: el supervisor va a su menú, no al runtime', !!enMenu, await b.ruta());
    const [, meSup] = await api('GET', '/auth/me', undefined, await b.ev(TOKEN));
    ck('B: y la sesión de esta ventana es la suya',
      !!meSup && meSup.sesion && meSup.sesion.usuario === SUPERVISOR.usuario,
      JSON.stringify(meSup && meSup.sesion));
    // Si el supervisor abre el runtime dentro de la ventana, también lo tiene.
    await b.ir('/preview');
    const bSup = await esperar(async () => {
      const x = await b.mira(BARRA);
      return x && x.nuevo ? x : null;
    }, 40);
    ck('B: con el runtime en la ventana, el supervisor también tiene «Salir»',
      !!bSup && String(bSup.para).includes(SUPERVISOR.usuario), JSON.stringify(bSup));
    if (bSup) {
      await pedirSalir(b);
      await b.clic('[data-cerrar-sesion-si]');
      ck('B: el supervisor sale y queda el inicio de sesión',
        !!await esperar(async () => (await b.ruta()) === '/' && await b.mira(FORMULARIO), 30),
        await b.ruta());
      ck('B: vuelve a entrar el operador', await entrar(b, OPERADOR));
      const otra = await esperar(async () => {
        const x = (await b.ruta()) === '/preview' ? await b.mira(BARRA) : null;
        return x && x.nuevo ? x : null;
      }, 40);
      ck('B: y está otra vez en el runtime, con su botón',
        !!otra && String(otra.para).includes(OPERADOR.usuario), JSON.stringify(otra));
    }
  }

  // ── C y D. Visor ───────────────────────────────────────────────────
  const ip = direccionDeRed();
  if (!ip) {
    titulo('C y D · VISOR');
    ck('este equipo tiene una dirección de red por la que hacer de visor', false,
      'sin interfaz de red: no se pudo probar el visor');
  } else {
    const RED = `http://${ip}:${P_API}`;
    const estado = await (await fetch(`${RED}/auth/estado`)).json();
    titulo(`C · En la VENTANA DEL PROGRAMA, modo visor (${RED})`);
    ck('C: el servidor trata esta dirección como un visor', estado.es_visor === true,
      JSON.stringify(estado).slice(0, 200));
    const c = await nuevaPagina(canal, RED, true);
    paginas.push(['C', c]);
    await c.ir('/');
    ck('C: el operador entra con su usuario y contraseña', await entrar(c, OPERADOR));
    if (await salirEnVentana(c, OPERADOR, 'C')) {
      ck('C: entra otra cuenta en el mismo visor', await entrar(c, SUPERVISOR));
      const otra = await esperar(async () => {
        const x = (await c.ruta()) === '/preview' ? await c.mira(BARRA) : null;
        return x && x.nuevo ? x : null;
      }, 40);
      ck('C: y el runtime ya es el de esa cuenta, con su botón',
        !!otra && String(otra.para).includes(SUPERVISOR.usuario), JSON.stringify(otra));
    }

    titulo('D · VISOR en un navegador: sigue como estaba');
    const d = await nuevaPagina(canal, RED, false);
    paginas.push(['D', d]);
    await d.ir('/');
    ck('D: el operador entra con su usuario y contraseña', await entrar(d, OPERADOR));
    const barraD = await barraLista(d);
    if (ck('D: entra directo al runtime', !!barraD, await d.ruta())) {
      await dormir(2500);
      const x = await d.ev(BARRA);
      ck('D: no aparece el botón nuevo; conserva su icono de salir de siempre',
        x.nuevo === false && x.controles === 1 && x.iconoViejo === 1, JSON.stringify(x));
      const token = await d.ev(TOKEN);
      await d.clic('header button[aria-label="Cerrar sesión"]');
      const fuera = await esperar(async () => (await d.ruta()) === '/' && await d.mira(FORMULARIO), 30);
      const [sMe, me] = await api('GET', '/auth/me', undefined, token);
      ck('D: y ese icono sigue cerrando la sesión',
        !!fuera && (sMe === 401 || (me && me.autenticado === false)),
        `${await d.ruta()} · ${sMe}`);
    }
  }

  for (const [nombre, p] of paginas) {
    ck(`${nombre}: sin errores de JavaScript en la página`, p.excepciones.length === 0,
      p.excepciones.slice(0, 3).join(' | '));
  }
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
