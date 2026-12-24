// probar_vista_grande.mjs
// =======================
// Comprueba, con un programa del tamaño del de planta y mayor (8.319, 20.000
// y 50.000 variables), las piezas de la vista que fallaban en la 1.6.5:
//
//   1. Los desplegables de variables (components/ui/opciones.ts): pintan como
//      mucho un tope de opciones, la variable puesta y «Ninguna» no se pierden
//      nunca, el buscador llega a TODAS y buscar es rápido.
//   2. El catálogo estable: la lista de variables llega nueva con cada lectura
//      del PLC y no por eso se rehacen las opciones.
//   3. Las tendencias con bools (custom/trend/graficables.ts): un bool se
//      grafica como 0 o 1.
//   4. Los tags del histórico (utils/claves.ts): un tag escrito con otros
//      espacios, mayúsculas o las comillas de TIA Portal se reconoce como el
//      del PLC; uno que no existe, no, y se le sugiere el parecido.
//
//     node tools/probar_vista_grande.mjs
//
// No necesita servidor, PLC ni navegador. Con `frontend/node_modules`
// instalado empaqueta los archivos con esbuild (vale cualquier Node); sin él
// los importa tal cual, y para eso hace falta Node 22.18 o posterior.
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { performance } from 'node:perf_hooks';

const RAIZ = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(RAIZ, 'frontend', 'src');
const ESBUILD = join(RAIZ, 'frontend', 'node_modules', '.bin', 'esbuild');
const TMP = existsSync(ESBUILD) ? mkdtempSync(join(tmpdir(), 'psi_vista_')) : '';

async function cargar(...partes) {
  const fuente = join(SRC, ...partes);
  let ruta = fuente;
  if (TMP) {
    ruta = join(TMP, partes.join('_').replace(/\.ts$/, '.mjs'));
    execFileSync(ESBUILD,
      [fuente, '--bundle', '--format=esm', '--platform=neutral', `--outfile=${ruta}`,
       '--log-level=error']);
  }
  return import(pathToFileURL(ruta).href);
}

const opc = await cargar('components', 'ui', 'opciones.ts');
const graf = await cargar('components', 'hmi', 'custom', 'trend', 'graficables.ts');
const claves = await cargar('utils', 'claves.ts');

let fallos = 0;
let hechas = 0;
const comprobar = (que, bien, detalle = '') => {
  hechas += 1;
  if (!bien) fallos += 1;
  console.log(`${bien ? 'OK   ' : 'FALLA'} ${que}${!bien && detalle ? `\n        ${detalle}` : ''}`);
};
const igual = (que, salio, esperado) =>
  comprobar(que, JSON.stringify(salio) === JSON.stringify(esperado),
    `salió:    ${JSON.stringify(salio)}\n        esperado: ${JSON.stringify(esperado)}`);

/** El mejor de varios intentos, en ms: quita el ruido de la máquina. */
function medir(fn, veces = 7) {
  let mejor = Infinity;
  for (let i = 0; i < veces; i += 1) {
    const t0 = performance.now();
    fn();
    mejor = Math.min(mejor, performance.now() - t0);
  }
  return mejor;
}

// ── Un catálogo como el de planta ───────────────────────────────────
const PLC = '192.168.0.2';
function catalogo(n) {
  const lista = [];
  const tipos = ['double', 'int', 'bool', 'string'];
  for (let i = 0; i < n; i += 1) {
    const db = `DB_MOTOR_${String(i % 97).padStart(2, '0')}`;
    lista.push({
      id: `${PLC}|${db}.señal ${i} válvula`,
      name: `${db}.señal ${i} válvula`,
      type: tipos[i % 4],
      value: i,
      selected: true,
    });
  }
  return lista;
}
const aOpciones = (lista) => lista.map((v) => ({
  label: `${v.name} (${v.type})  ·  Siemens`, value: v.id }));
const gruposDe = (lista) => [
  { label: '', options: [{ label: 'Ninguna', value: '' }] },
  { label: 'Compatibles', options: aOpciones(lista.filter((v) => v.type !== 'string')) },
  { label: 'Otras', options: aOpciones(lista.filter((v) => v.type === 'string')) },
];
const pintadas = (r) => r.grupos.reduce(
  (n, g) => n + g.options.filter((o) => o.value !== '').length, 0);
const valores = (r) => r.grupos.flatMap((g) => g.options.map((o) => o.value));

console.log('── Desplegables de variables ──');
{
  // Proyecto pequeño: todo igual que siempre, sin copiar nada.
  const chico = gruposDe(catalogo(30));
  const r = opc.filtrarGrupos(chico, '', '');
  comprobar('con 30 variables se pintan las 30 y no se copia la lista',
    r.grupos === chico && r.total === 30 && r.ocultas === 0);
}
for (const n of [8319, 20000, 50000]) {
  const lista = catalogo(n);
  const grupos = gruposDe(lista);
  const ultima = lista[n - 1].id; // la más alejada: nunca cabría en el tope
  const ms = (x) => `${x.toFixed(1)} ms`;

  const sin = opc.filtrarGrupos(grupos, '', ultima);
  comprobar(`${n}: sin buscar se pintan ${opc.TOPE_OPCIONES} como mucho, más la puesta`,
    pintadas(sin) <= opc.TOPE_OPCIONES + 1 && sin.total === n,
    `pintadas ${pintadas(sin)} de ${sin.total}`);
  comprobar(`${n}: «Ninguna» y la variable puesta siguen en la lista`,
    valores(sin).includes('') && valores(sin).includes(ultima));
  comprobar(`${n}: se avisa de cuántas quedan sin pintar`,
    sin.ocultas === n - pintadas(sin) && /más/.test(opc.avisoOcultas(sin.ocultas)),
    `ocultas ${sin.ocultas}`);

  // El buscador llega a una que el tope dejaba fuera, sin tildes ni mayúsculas.
  const aguja = `SENAL ${n - 2} valvula`;
  const con = opc.filtrarGrupos(grupos, aguja, '');
  comprobar(`${n}: el buscador encuentra una variable del final («${aguja}»)`,
    con.coinciden === 1 && valores(con).includes(lista[n - 2].id),
    `coinciden ${con.coinciden}`);
  const dos = opc.filtrarGrupos(grupos, 'motor_05 double', '');
  comprobar(`${n}: dos palabras piden las dos`,
    dos.coinciden > 0 && dos.grupos.every((g) => g.options.every(
      (o) => o.value === '' || (/MOTOR_05/.test(o.label) && /double/.test(o.label)))),
    `coinciden ${dos.coinciden}`);
  const nada = opc.filtrarGrupos(grupos, 'esto no existe en ningun tag', ultima);
  comprobar(`${n}: una búsqueda sin resultados no borra la puesta ni «Ninguna»`,
    nada.coinciden === 0 && valores(nada).includes('') && valores(nada).includes(ultima));

  // Rapidez: es lo que corre con cada tecla y con cada lectura del PLC.
  opc.filtrarGrupos(grupos, 'calentar', ''); // primera pasada: llena la caché
  const tBuscar = medir(() => opc.filtrarGrupos(grupos, `señal ${n - 5}`, ultima));
  const tSin = medir(() => opc.filtrarGrupos(grupos, '', ultima));
  const tope = n <= 10000 ? 25 : n <= 20000 ? 50 : 120;
  comprobar(`${n}: buscar tarda ${ms(tBuscar)} y repintar sin buscar ${ms(tSin)} (tope ${tope} ms)`,
    tBuscar < tope && tSin < tope);

  // Catálogo estable: una lectura nueva del PLC trae objetos nuevos con otros
  // valores, y eso NO es un catálogo distinto.
  const lectura = lista.map((v) => ({ ...v, value: v.value + 1 }));
  comprobar(`${n}: una lectura nueva del PLC no cuenta como catálogo nuevo`,
    opc.mismoCatalogo(lista, lectura) === true);
  const tCat = medir(() => opc.mismoCatalogo(lista, lectura));
  comprobar(`${n}: comprobarlo tarda ${ms(tCat)} (tope ${tope} ms)`, tCat < tope);
  const otra = lectura.slice();
  otra[n >> 1] = { ...otra[n >> 1], name: 'renombrada' };
  comprobar(`${n}: un tag renombrado, uno de más o uno de menos sí cuentan`,
    !opc.mismoCatalogo(lista, otra) &&
    !opc.mismoCatalogo(lista, lectura.slice(1)) &&
    !opc.mismoCatalogo(lista, [...lectura, lectura[0]]));
}
igual('buscar ignora tildes y mayúsculas', opc.normalizarBusqueda('  VÁLVULA Ñandú '), 'valvula nandu');

console.log('── Tendencias con bools ──');
comprobar('int, double y bool se pueden graficar',
  graf.esGraficable('int') && graf.esGraficable('double') && graf.esGraficable('bool'));
comprobar('un texto no', !graf.esGraficable('string') && !graf.esGraficable(undefined));
igual('true es 1', graf.aNumeroGraficable(true), 1);
igual('false es 0', graf.aNumeroGraficable(false), 0);
igual('«true» y «false» como texto también', [
  graf.aNumeroGraficable('true'), graf.aNumeroGraficable('False')], [1, 0]);
igual('un número sigue igual', [graf.aNumeroGraficable(12.5), graf.aNumeroGraficable('7')], [12.5, 7]);
igual('sin dato no se inventa un 0', [
  graf.aNumeroGraficable(null), graf.aNumeroGraficable(undefined),
  graf.aNumeroGraficable(''), graf.aNumeroGraficable('abc'), graf.aNumeroGraficable(NaN)],
  [null, null, null, null, null]);

console.log('── Tags del histórico ──');
{
  // Los tres de planta: nombres con espacios dentro de un DB.
  const REALES = [
    `${PLC}|VARIABLES_LIBRES_MOTOR.velocidad de motor in`,
    `${PLC}|VARIABLES_LIBRES_MOTOR.corriente armadura in`,
    `${PLC}|VARIABLES_LIBRES_MOTOR.corriente campo  in`, // dos espacios en el PLC
  ];
  const lista = catalogo(8319).map((v) => v.id).concat(REALES);
  const indice = claves.crearIndiceClaves(lista);
  const t = medir(() => claves.crearIndiceClaves(lista), 3);
  comprobar(`preparar un catálogo de ${lista.length} tags tarda ${t.toFixed(1)} ms (tope 150 ms)`, t < 150);

  const escritas = [
    REALES[0],                                                       // tal cual
    `${PLC}|VARIABLES_LIBRES_MOTOR.velocidad de motor in `,          // espacio al final
    `${PLC}|VARIABLES_LIBRES_MOTOR.corriente\u00a0armadura in`,      // espacio duro pegado
    `${PLC}|"VARIABLES_LIBRES_MOTOR"."corriente campo in"`,          // comillas de TIA, un espacio
    `${PLC}|variables_libres_motor.Corriente Campo In`,              // mayúsculas
    `${PLC} | VARIABLES_LIBRES_MOTOR . velocidad   de motor in`,     // espacios de más
  ];
  const r = claves.revisarClaves(escritas, indice);
  igual('un tag bien escrito no se toca y los mal escritos se reconocen',
    r.corregibles.map((c) => c.real),
    [REALES[0], REALES[1], REALES[2], REALES[2], REALES[0]]);
  igual('ninguno de esos se da por inexistente', r.huerfanas, []);

  const mal = claves.revisarClaves(
    [`${PLC}|VARIABLES_LIBRES.velocidad de motor in`, `${PLC}|NO_EXISTE.nada`], indice);
  comprobar('un tag de otro bloque no se da por bueno, y se sugiere el parecido',
    mal.corregibles.length === 0 && mal.huerfanas.length === 2 &&
    mal.huerfanas[0].parecidas.includes(REALES[0]) && mal.huerfanas[1].parecidas.length === 0,
    JSON.stringify(mal));

  // Dos tags reales que solo se distinguen por mayúsculas: no se adivina.
  const doble = claves.crearIndiceClaves([`${PLC}|DB.Marcha`, `${PLC}|DB.MARCHA`]);
  const amb = claves.revisarClaves([`${PLC}|db.marcha`, `${PLC}|DB.Marcha`], doble);
  comprobar('si dos tags del PLC solo cambian en mayúsculas, no se elige uno a ciegas',
    amb.corregibles.length === 0 && amb.huerfanas.length === 1 &&
    amb.huerfanas[0].parecidas.length === 2, JSON.stringify(amb));

  igual('la caja manual: se respetan los espacios de dentro y se quitan las líneas vacías',
    claves.clavesDeTexto(`${REALES[0]}\r\n\r\n   \n${REALES[2]}\n`), [REALES[0], REALES[2]]);
}

console.log(`\n${hechas - fallos} de ${hechas} comprobaciones bien.`);
if (fallos) {
  console.log(`${fallos} FALLAN.`);
  process.exit(1);
}
