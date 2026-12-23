// probar_aviso_campo.mjs
// ======================
// Comprueba, caso por caso, el aviso que saca un «Campo de receta» cuando se
// pulsa Enter y el valor no llega al PLC (`avisoCampo.ts`, el mismo archivo
// que usa la vista).
//
//     node tools/probar_aviso_campo.mjs
//
// No necesita servidor, PLC ni navegador. Con `frontend/node_modules`
// instalado empaqueta el archivo con esbuild (vale cualquier Node); sin él,
// lo importa tal cual, y para eso hace falta Node 22.18 o posterior.
//
// Lo que vigila (pedido de planta, versión 1.6.5): un campo sin tag, sin
// enlazar a ningún elemento y con «Habilitar receta» APAGADO solo dice que
// no está enlazado a ningún tag; no habla de guardar en la receta.
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const RAIZ = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const FUENTE = join(
  RAIZ, 'frontend', 'src', 'components', 'hmi', 'custom', 'recetas', 'avisoCampo.ts');
const ESBUILD = join(RAIZ, 'frontend', 'node_modules', '.bin', 'esbuild');

let ruta = FUENTE;
if (existsSync(ESBUILD)) {
  ruta = join(mkdtempSync(join(tmpdir(), 'psi_aviso_')), 'avisoCampo.mjs');
  execFileSync(ESBUILD,
    [FUENTE, '--bundle', '--format=esm', '--platform=neutral', `--outfile=${ruta}`,
     '--log-level=error']);
}
const { avisoNoEnviado, MOTIVO_SIN_TAG_LIBRE, MOTIVO_SIN_TAG_ELEMENTO } =
  await import(pathToFileURL(ruta).href);

const GUARDAR = 'El valor queda escrito y sí se puede guardar en la receta.';
const SOLO_SIN_TAG = 'Este campo: el campo no está enlazado a ningún tag del PLC.';

let fallos = 0;
const comprobar = (que, salio, esperado) => {
  const bien = salio === esperado;
  if (!bien) fallos += 1;
  console.log(`${bien ? 'OK   ' : 'FALLA'} ${que}`);
  if (!bien) console.log(`        salió:    ${salio}\n        esperado: ${esperado}`);
};

comprobar(
  'sin tag, sin enlazar, «Habilitar receta» apagado: solo la primera frase',
  avisoNoEnviado({
    motivo: MOTIVO_SIN_TAG_LIBRE, sinTag: true, deReceta: false, recetaHabilitada: false }),
  SOLO_SIN_TAG);

comprobar(
  'sin tag, sin enlazar, «Habilitar receta» encendido: como antes',
  avisoNoEnviado({
    motivo: MOTIVO_SIN_TAG_LIBRE, sinTag: true, deReceta: false, recetaHabilitada: true }),
  `${SOLO_SIN_TAG} ${GUARDAR}`);

const DE_ELEMENTO =
  '«Kd»: no tiene TAG, así que no hay a dónde enviarlo. ' +
  `Asígnale uno en la vista de Recetas. ${GUARDAR}`;
comprobar(
  'elemento de receta sin TAG, «Habilitar receta» encendido: como antes',
  avisoNoEnviado({
    motivo: MOTIVO_SIN_TAG_ELEMENTO, sinTag: true, deReceta: true, nombreElemento: 'Kd',
    recetaHabilitada: true }),
  DE_ELEMENTO);

// El enlace a un elemento se conserva aunque luego se apague el check: el
// campo sigue siendo de esa receta y su valor se sigue pudiendo guardar.
comprobar(
  'elemento de receta sin TAG, «Habilitar receta» apagado: como antes',
  avisoNoEnviado({
    motivo: MOTIVO_SIN_TAG_ELEMENTO, sinTag: true, deReceta: true, nombreElemento: 'Kd',
    recetaHabilitada: false }),
  DE_ELEMENTO);

comprobar(
  'elemento de receta sin TAG y sin nombre conocido',
  avisoNoEnviado({
    motivo: MOTIVO_SIN_TAG_ELEMENTO, sinTag: true, deReceta: true, nombreElemento: '',
    recetaHabilitada: true }),
  DE_ELEMENTO.replace('«Kd»', '«Este elemento»'));

for (const recetaHabilitada of [false, true]) {
  comprobar(
    `con tag y no se envió (receta ${recetaHabilitada ? 'encendida' : 'apagada'}): como antes`,
    avisoNoEnviado({
      motivo: 'el PLC espera un número', sinTag: false, deReceta: false, recetaHabilitada }),
    'No se envió: el PLC espera un número.');
}

console.log(fallos ? `\n${fallos} comprobación(es) fallaron.` : '\nTodo bien: 7 comprobaciones.');
process.exit(fallos ? 1 : 0);
