// probar_reset_vista.mjs
// ======================
// Comprueba la parte de la VISTA del «Reset al reconocer» con opciones
// (versión 1.7.0): `frontend/src/services/resetAlarma.ts`, el mismo archivo
// que usa la tabla de alarmas.
//
//     node tools/probar_reset_vista.mjs
//
// No necesita servidor, PLC ni navegador. Con `frontend/node_modules`
// instalado empaqueta el archivo con esbuild (vale cualquier Node); sin él,
// lo importa tal cual, y para eso hace falta Node 22.18 o posterior.
//
// Lo que vigila:
//   · lo guardado en la columna se separa en tag, acción y máscara, y se
//     vuelve a componer IGUAL (y como lo espera el servidor);
//   · un reset de antes (el tag a secas) sigue siendo un pulso, y un pulso
//     se sigue guardando como el tag a secas;
//   · la casilla «Bits» entiende posiciones, hexadecimal y binario, y dice
//     por qué cuando no entiende;
//   · (1.7.1) un tag de reset escrito a mano y a medias —lo que el servidor
//     rechazaría— se reconoce ANTES de mandarlo;
//   · (1.7.1) las dos elecciones «por defecto» de la barra de Alarmas
//     (`services/alarmasDefecto.ts`): se leen y se guardan bien, lo ilegible
//     vuelve a lo de fábrica, y la acción por defecto solo se aplica a un
//     reset recién puesto, nunca a uno que ya estaba.
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const RAIZ = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const FUENTE = join(RAIZ, 'frontend', 'src', 'services', 'resetAlarma.ts');
const ESBUILD = join(RAIZ, 'frontend', 'node_modules', '.bin', 'esbuild');

let ruta = FUENTE;
if (existsSync(ESBUILD)) {
  ruta = join(mkdtempSync(join(tmpdir(), 'psi_reset_')), 'resetAlarma.mjs');
  execFileSync(ESBUILD,
    [FUENTE, '--bundle', '--format=esm', '--platform=neutral', '--target=es2020',
     `--outfile=${ruta}`, '--log-level=error']);
}
const {
  ACCIONES_RESET, separarReset, componerReset, leerMascara, bitsDeMascara,
  hexDeMascara, anchoDeEntero, mascaraCabe, faltaEnTagDeReset,
} = await import(pathToFileURL(ruta).href);

// El segundo archivo, por el mismo camino.
const FUENTE_DEFECTO = join(RAIZ, 'frontend', 'src', 'services', 'alarmasDefecto.ts');
let rutaDefecto = FUENTE_DEFECTO;
if (existsSync(ESBUILD)) {
  rutaDefecto = join(mkdtempSync(join(tmpdir(), 'psi_defecto_')), 'alarmasDefecto.mjs');
  execFileSync(ESBUILD,
    [FUENTE_DEFECTO, '--bundle', '--format=esm', '--platform=neutral', '--target=es2020',
     `--outfile=${rutaDefecto}`, '--log-level=error']);
}
const {
  CLAVE_DEFECTOS_ALARMA, leerDefectos, escribirDefectos, accionAlPonerTag,
  cargarDefectos, guardarDefectos,
} = await import(pathToFileURL(rutaDefecto).href);

let fallos = 0;
let hechas = 0;
const comprobar = (que, salio, esperado) => {
  const a = JSON.stringify(salio);
  const b = JSON.stringify(esperado);
  const bien = a === b;
  hechas += 1;
  if (!bien) fallos += 1;
  console.log(`${bien ? 'OK   ' : 'FALLA'} ${que}`);
  if (!bien) console.log(`        salió:    ${a}\n        esperado: ${b}`);
};

// ─── Las acciones ────────────────────────────────────────────────
comprobar('las cuatro acciones, con el pulso primero',
  ACCIONES_RESET.map((a) => a.id), ['pulso', 'poner_1', 'poner_0', 'invertir']);
comprobar('cada una con su nombre para el desplegable',
  ACCIONES_RESET.map((a) => a.etiqueta),
  ['Pulso', 'Poner a 1', 'Poner a 0', 'Invertir']);

// ─── Separar lo guardado ─────────────────────────────────────────
comprobar('vacío: sin reset',
  separarReset(''), { tag: '', accion: 'pulso', mascara: '' });
comprobar('null: sin reset',
  separarReset(null), { tag: '', accion: 'pulso', mascara: '' });
comprobar('un reset de antes (el tag a secas) es un pulso',
  separarReset('PLC_1|MOTORL34.RESET_FALLAS'),
  { tag: 'PLC_1|MOTORL34.RESET_FALLAS', accion: 'pulso', mascara: '' });
comprobar('con acción',
  separarReset('PLC_1|DB1.falla|accion=poner_0'),
  { tag: 'PLC_1|DB1.falla', accion: 'poner_0', mascara: '' });
comprobar('con máscara y sin acción: pulso sobre esos bits',
  separarReset('PLC_1|DB1.ordenes|mascara=0x0005'),
  { tag: 'PLC_1|DB1.ordenes', accion: 'pulso', mascara: '0x0005' });
comprobar('con acción y máscara',
  separarReset('PLC_1|DB1.ordenes|accion=invertir|mascara=0x8000'),
  { tag: 'PLC_1|DB1.ordenes', accion: 'invertir', mascara: '0x8000' });
comprobar('la máscara en decimal se lee y se deja en hexadecimal',
  separarReset('PLC_1|DB1.ordenes|accion=poner_1|mascara=233'),
  { tag: 'PLC_1|DB1.ordenes', accion: 'poner_1', mascara: '0x00E9' });
comprobar('en el otro orden también',
  separarReset('PLC_1|DB1.ordenes|mascara=0x8000|accion=invertir'),
  { tag: 'PLC_1|DB1.ordenes', accion: 'invertir', mascara: '0x8000' });
comprobar('un tag con comillas y barras de TIA no se confunde',
  separarReset('192.168.0.2|"DB Alarmas"."Reset|L3"|accion=poner_1'),
  { tag: '192.168.0.2|"DB Alarmas"."Reset|L3"', accion: 'poner_1', mascara: '' });
comprobar('una acción que no existe NO se esconde detrás de un pulso: se enseña entera',
  separarReset('PLC_1|DB1.x|accion=borrar'),
  { tag: 'PLC_1|DB1.x|accion=borrar', accion: 'pulso', mascara: '' });
comprobar('una máscara que no es un número se enseña entera',
  separarReset('PLC_1|DB1.x|mascara=zz'),
  { tag: 'PLC_1|DB1.x|mascara=zz', accion: 'pulso', mascara: '' });

// ─── Componer lo que se guarda ───────────────────────────────────
comprobar('un pulso sin máscara se guarda como antes: el tag a secas',
  componerReset('PLC_1|DB1.reset', 'pulso', ''), 'PLC_1|DB1.reset');
comprobar('poner a 0',
  componerReset('PLC_1|DB1.falla', 'poner_0', ''), 'PLC_1|DB1.falla|accion=poner_0');
comprobar('poner a 1',
  componerReset('PLC_1|DB1.falla', 'poner_1', ''), 'PLC_1|DB1.falla|accion=poner_1');
comprobar('invertir con máscara',
  componerReset('PLC_1|DB1.w', 'invertir', '0x8000'),
  'PLC_1|DB1.w|accion=invertir|mascara=0x8000');
comprobar('pulso con máscara',
  componerReset('PLC_1|DB1.w', 'pulso', '0x0005'), 'PLC_1|DB1.w|mascara=0x0005');
comprobar('sin tag no se guarda nada, aunque haya acción y máscara',
  componerReset('  ', 'poner_0', '0x0001'), '');
comprobar('el tag se guarda sin espacios alrededor',
  componerReset('  PLC_1|DB1.w ', 'poner_1', ''), 'PLC_1|DB1.w|accion=poner_1');
for (const guardado of [
  'PLC_1|DB1.reset',
  'PLC_1|DB1.falla|accion=poner_0',
  'PLC_1|DB1.falla|accion=poner_1',
  'PLC_1|DB1.w|accion=invertir|mascara=0x8000',
  'PLC_1|DB1.w|mascara=0x0005',
  'PLC_1|DB1.d|accion=poner_1|mascara=0x00010000',
  'PLC_1|DB1.l|accion=poner_0|mascara=0x8000000000000000',
]) {
  const r = separarReset(guardado);
  comprobar(`ida y vuelta: ${guardado}`,
    componerReset(r.tag, r.accion, r.mascara), guardado);
}

// ─── La casilla «Bits» ───────────────────────────────────────────
comprobar('vacía: sin máscara y sin error',
  leerMascara('   '), { mascara: '', error: '' });
comprobar('un bit',
  leerMascara('0'), { mascara: '0x0001', error: '' });
comprobar('un número suelto es una POSICIÓN: 5 es el bit 5, no el valor 5',
  leerMascara('5'), { mascara: '0x0020', error: '' });
comprobar('varios bits con comas',
  leerMascara('0,2'), { mascara: '0x0005', error: '' });
comprobar('un tramo',
  leerMascara('5-7'), { mascara: '0x00E0', error: '' });
comprobar('bits y tramos, con espacios',
  leerMascara(' 0, 3, 5-7 '), { mascara: '0x00E9', error: '' });
comprobar('un tramo al revés vale igual',
  leerMascara('7-5'), { mascara: '0x00E0', error: '' });
comprobar('separados por espacios o punto y coma',
  leerMascara('0 3;5'), { mascara: '0x0029', error: '' });
comprobar('el bit 15',
  leerMascara('15'), { mascara: '0x8000', error: '' });
comprobar('el bit 16 ya pide 8 cifras',
  leerMascara('16'), { mascara: '0x00010000', error: '' });
comprobar('el bit 63',
  leerMascara('63'), { mascara: '0x8000000000000000', error: '' });
comprobar('hexadecimal como en TIA',
  leerMascara('16#00E9'), { mascara: '0x00E9', error: '' });
comprobar('hexadecimal como en C, en minúsculas',
  leerMascara('0xe9'), { mascara: '0x00E9', error: '' });
comprobar('binario como en TIA, con guiones bajos',
  leerMascara('2#1110_1001'), { mascara: '0x00E9', error: '' });
comprobar('binario como en C',
  leerMascara('0b101'), { mascara: '0x0005', error: '' });
comprobar('el bit 64 no existe',
  leerMascara('64').error, 'Los bits van del 0 al 63.');
comprobar('letras: se dice qué no es un bit y cómo se escribe',
  leerMascara('abc'),
  { mascara: '',
    error: '«abc» no es un bit. Se escriben las posiciones (0, 3, 5-7) o el ' +
           'valor en hexadecimal (16#00E9).' });
comprobar('un negativo no es un bit',
  leerMascara('-1').mascara, '');
comprobar('un hexadecimal mal escrito',
  leerMascara('16#XYZ'),
  { mascara: '',
    error: '«16#XYZ» no se entiende. En hexadecimal es 16#00E9 y en binario 2#1010.' });
comprobar('el valor cero no marca nada',
  leerMascara('16#0000'),
  { mascara: '',
    error: 'Eso no marca ningún bit. Deja la casilla vacía para escribir en el tag entero.' });
comprobar('más de 64 bits',
  leerMascara('16#10000000000000000').error,
  'Son más de 64 bits: no hay entero tan ancho.');

// ─── Cómo se enseña ──────────────────────────────────────────────
comprobar('los bits de una máscara, los seguidos juntos',
  bitsDeMascara('0x00E9'), '0, 3, 5-7');
comprobar('un solo bit',
  bitsDeMascara('0x8000'), '15');
comprobar('todos los de un byte',
  bitsDeMascara('0x00FF'), '0-7');
comprobar('sin máscara no hay bits que enseñar',
  bitsDeMascara(''), '');
comprobar('lo que se enseña se vuelve a leer igual',
  leerMascara(bitsDeMascara('0x00E9')).mascara, '0x00E9');
comprobar('el valor como se lee en TIA',
  hexDeMascara('0x00E9'), '16#00E9');

// ─── ¿Cabe en el tag? ────────────────────────────────────────────
comprobar('ancho de los enteros de OPC UA',
  ['SByte', 'Byte', 'Int16', 'UInt16', 'Int32', 'UInt32', 'Int64', 'UInt64']
    .map(anchoDeEntero),
  [8, 8, 16, 16, 32, 32, 64, 64]);
comprobar('ancho de los enteros con nombre IEC (ctrlX)',
  ['SINT', 'USINT', 'BYTE', 'INT', 'UINT', 'WORD', 'DINT', 'UDINT', 'DWORD',
   'LINT', 'ULINT', 'LWORD'].map(anchoDeEntero),
  [8, 8, 8, 16, 16, 16, 32, 32, 32, 64, 64, 64]);
comprobar('lo que no es un entero, o no se sabe: 0',
  ['Boolean', 'BOOL', 'Float', 'REAL', 'String', '', null, undefined].map(anchoDeEntero),
  [0, 0, 0, 0, 0, 0, 0, 0]);
comprobar('el bit 15 cabe en 16 bits', mascaraCabe('0x8000', 16), true);
comprobar('el bit 16 no cabe en 16 bits', mascaraCabe('0x00010000', 16), false);
comprobar('el bit 8 no cabe en un byte', mascaraCabe('0x0100', 8), false);
comprobar('el bit 63 cabe en 64 bits', mascaraCabe('0x8000000000000000', 64), true);
comprobar('si no se sabe el ancho no se descarta', mascaraCabe('0x00010000', 0), true);
comprobar('sin máscara siempre cabe', mascaraCabe('', 8), true);

// ─── El tag escrito a mano (1.7.1) ───────────────────────────────
//
// Lo que NO debe llegar al servidor: él lo rechaza con «El tag de reset
// debe ser una variable con la forma `<plc>|<tag>`», y hasta la 1.7.0 eso
// pasaba con cada pausa al escribir.
const seGuarda = (t) => faltaEnTagDeReset(t) === '';
comprobar('vacío se puede guardar: es «sin reset»',
  ['', '   '].map(seGuarda), [true, true]);
comprobar('un tag completo se puede guardar',
  ['PLC_1|MOTORL34.RESET_FALLAS', '192.168.50.1|DB_snap7.ack_alarmas',
   'interno|reset', ' PLC_1|DB1.x '].map(seGuarda), [true, true, true, true]);
comprobar('lo que se lleva escrito a medias, sin el PLC delante, no',
  ['1', '192', '192.168.50.1', 'RESET', 'MOTORL34.RESET_FALLAS', 'DB_snap7.ack'].map(seGuarda),
  [false, false, false, false, false, false]);
comprobar('con la barra pero sin una de las dos partes, tampoco',
  ['PLC_1|', '|RESET', ' | ', 'PLC_1| '].map(seGuarda), [false, false, false, false]);
comprobar('dice qué falta: el PLC',
  /falta el PLC/.test(faltaEnTagDeReset('RESET_FALLAS')), true);
comprobar('dice qué falta: el nombre del tag',
  /falta el nombre del tag/.test(faltaEnTagDeReset('PLC_1|')), true);
comprobar('pegado tal como está en la base (con acción y máscara) se puede guardar',
  ['PLC_1|DB1.x|accion=poner_0', 'PLC_1|DB1.x|accion=invertir|mascara=0x8000'].map(seGuarda),
  [true, true]);
comprobar('solo los sufijos, sin tag delante, no',
  ['x|accion=poner_0', 'accion=poner_0'].map(seGuarda), [false, false]);

// ─── Lo que nace «por defecto» (1.7.1) ───────────────────────────
//
// Las listas son las de la vista: las condiciones en el orden del
// desplegable y las cuatro acciones. La primera de cada una es la de fábrica.
const CONDICIONES = ['bit', '!bit', '>', '>=', '<', '<=', '==', '!='];
const ACCIONES = ACCIONES_RESET.map((a) => a.id);
const leer = (texto) => leerDefectos(texto, CONDICIONES, ACCIONES);
const FABRICA = { comparador: 'bit', accionReset: 'pulso' };

comprobar('sin nada guardado: de fábrica, «Bit activo» y «Pulso»',
  [leer(null), leer(undefined), leer('')], [FABRICA, FABRICA, FABRICA]);
comprobar('lo elegido se guarda y se vuelve a leer igual',
  leer(escribirDefectos({ comparador: '!bit', accionReset: 'poner_0' })),
  { comparador: '!bit', accionReset: 'poner_0' });
comprobar('cada condición y cada acción hacen el viaje de ida y vuelta',
  CONDICIONES.flatMap((c) => ACCIONES.map((a) => {
    const d = leer(escribirDefectos({ comparador: c, accionReset: a }));
    return d.comparador === c && d.accionReset === a;
  })).every(Boolean), true);
comprobar('algo ilegible guardado vuelve a lo de fábrica',
  ['{', 'null', '[]', '"bit"', '7', 'true'].map(leer),
  [FABRICA, FABRICA, FABRICA, FABRICA, FABRICA, FABRICA]);
comprobar('una condición que no existe vuelve a la de fábrica, y la acción se conserva',
  leer('{"comparador":"contiene","accionReset":"invertir"}'),
  { comparador: 'bit', accionReset: 'invertir' });
comprobar('una acción que no existe vuelve a la de fábrica, y la condición se conserva',
  leer('{"comparador":">=","accionReset":"borrar"}'),
  { comparador: '>=', accionReset: 'pulso' });
comprobar('si falta una de las dos, esa es la de fábrica',
  [leer('{"comparador":"<"}'), leer('{"accionReset":"poner_1"}')],
  [{ comparador: '<', accionReset: 'pulso' }, { comparador: 'bit', accionReset: 'poner_1' }]);
comprobar('no se cuela nada más de lo guardado',
  leer('{"comparador":"!bit","accionReset":"poner_0","otra":1}'),
  { comparador: '!bit', accionReset: 'poner_0' });

comprobar('un reset RECIÉN puesto nace con la acción por defecto',
  [accionAlPonerTag('', 'pulso', 'poner_0'), accionAlPonerTag('   ', 'pulso', 'invertir'),
   accionAlPonerTag(null, 'pulso', 'poner_1')],
  ['poner_0', 'invertir', 'poner_1']);
comprobar('cambiar el tag de un reset que YA estaba conserva su acción',
  [accionAlPonerTag('PLC_1|DB1.x', 'pulso', 'poner_0'),
   accionAlPonerTag('PLC_1|DB1.x', 'invertir', 'pulso')],
  ['pulso', 'invertir']);

// Guardar y cargar, con un almacenamiento de mentira (Node no tiene el del
// navegador) y sin él.
{
  const almacen = new Map();
  globalThis.localStorage = {
    getItem: (k) => (almacen.has(k) ? almacen.get(k) : null),
    setItem: (k, v) => { almacen.set(k, String(v)); },
  };
  comprobar('en un equipo que nunca eligió nada: de fábrica',
    cargarDefectos(CONDICIONES, ACCIONES), FABRICA);
  guardarDefectos({ comparador: '>', accionReset: 'invertir' });
  comprobar('lo elegido queda guardado en el equipo, bajo su clave',
    [[...almacen.keys()], cargarDefectos(CONDICIONES, ACCIONES)],
    [[CLAVE_DEFECTOS_ALARMA], { comparador: '>', accionReset: 'invertir' }]);
  globalThis.localStorage = {
    getItem: () => { throw new Error('sin almacenamiento'); },
    setItem: () => { throw new Error('sin almacenamiento'); },
  };
  let rompe = false;
  try { guardarDefectos(FABRICA); } catch { rompe = true; }
  comprobar('sin almacenamiento no se rompe nada: de fábrica',
    [rompe, cargarDefectos(CONDICIONES, ACCIONES)], [false, FABRICA]);
  delete globalThis.localStorage;
}

console.log(`\n${hechas - fallos} de ${hechas} comprobaciones bien.`);
if (fallos > 0) {
  console.log(`${fallos} FALLAN.`);
  process.exit(1);
}
