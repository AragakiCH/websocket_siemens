# -*- coding: utf-8 -*-
"""
probar_plc_grande.py
====================
Comprueba que Psi Core aguanta un PLC con MILES de variables por OPC UA: que
las descubre en segundos, que no ahoga al PLC y que un cambio llega rápido
a las variables que el proyecto usa.

    python tools/probar_plc_grande.py
    python tools/probar_plc_grande.py descubrimiento     # solo una parte:
                                                         # descubrimiento | handler | vista | otros | descarga

No toca tu .env, tu base ni tus PLCs: levanta un S7-1500 simulado
(`tools/plc_simulado.py`) en 127.0.0.1 y habla con él usando el driver y el
SubscriptionHandler de verdad. Entera tarda unos cinco minutos.

Lo que verifica:

  1. Descubrimiento EN BLOQUE  · mismo catálogo, variable a variable y en el
                                 mismo orden, que el recorrido nodo a nodo
                                 de siempre — con una fracción de las
                                 peticiones.
  2. Servidores difíciles      · continuation points, límites por petición,
                                 uno que no respeta la máscara del Browse y
                                 uno que corta la conexión ante los lotes.
  3. Arranque                  · las variables salen a las vistas en cuanto
                                 se descubren, antes de suscribir.
  4. Reparto                   · los MonitoredItems (la CPU tiene un tope)
                                 van a las variables que el proyecto USA,
                                 aunque estén al final del programa.
  5. Sin recrear               · con la planta en marcha, la subscription NO
                                 se borra y se vuelve a crear cada 5 s.
  6. Lectura por turnos        · lo que no cabe en la subscription se lee
                                 por turnos y con lectura registrada; lo que
                                 se usa, cada segundo.
  7. Subscription muda         · si de verdad deja de entregar, los cambios
                                 siguen llegando y se recrea.
  8. Escritura                 · un valor escrito no «rebota» al anterior.
  9. NaN                       · un REAL sin valor no deja la vista vacía.
 10. Otros drivers             · un driver sin tope de items se comporta
                                 como siempre (y tampoco recrea sin motivo).
 11. Lo que está en pantalla   · las variables de la pantalla ABIERTA se leen
                                 en cada ciclo aunque el proyecto use muchas
                                 más de las que la CPU deja monitorizar, y
                                 nada más abrirla; las de alarmas e
                                 histórico se quedan los MonitoredItems.
 12. Órdenes del operador      · una escritura no hace cola detrás de la
                                 lectura por turnos, ni con una CPU lenta.
 13. Descarga del programa     · al cargar un programa en el PLC su servidor
                                 OPC UA se para y vuelve: la caída se ve en
                                 el acto, la reconexión no espera medio
                                 minuto y los valores vuelven antes de
                                 recorrer otra vez todas las variables; si
                                 el programa cambió, el catálogo se pone al
                                 día sin soltar la conexión.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

RAIZ = Path(__file__).resolve().parent.parent
# Por debajo de 32768 a propósito: de 32768 a 60999 Linux reparte puertos él
# solo a las conexiones salientes, y si uno coincide con el del PLC simulado
# este no arranca («address already in use», visto el 28 dic 2026 en GitHub).
PUERTO_BASE = 28480

VERDE, ROJO, AMARILLO, GRIS, FIN = (
    "\033[92m", "\033[91m", "\033[93m", "\033[90m", "\033[0m")
_fallos = 0


def ck(desc: str, cond: bool, extra: str = "") -> None:
    global _fallos
    if cond:
        print(f"  {VERDE}✓{FIN} {desc}" + (f" {GRIS}{extra}{FIN}" if extra else ""))
    else:
        _fallos += 1
        print(f"  {ROJO}✗ {desc}{FIN}" + (f" {ROJO}{extra}{FIN}" if extra else ""))


def titulo(t: str) -> None:
    print(f"\n{AMARILLO}{t}{FIN}")


# ====================================================================== #
# Entorno aislado: ni el .env del proyecto ni variables PLC_* del equipo
# ====================================================================== #
_TMP = tempfile.mkdtemp(prefix="psi_plc_grande_")
for _clave in [k for k in os.environ if k.upper().startswith("PLC_")]:
    os.environ.pop(_clave)
os.environ["PLC_DATOS_DIR"] = str(Path(_TMP) / "datos")
os.chdir(_TMP)
sys.path.insert(0, str(RAIZ))

from asyncua import Client, ua  # noqa: E402

from app.config.settings import Settings  # noqa: E402
from app.core import subscription_handler as sh  # noqa: E402
from app.core.connection_manager import a_json  # noqa: E402
from app.core.subscription_handler import SubscriptionHandler  # noqa: E402
from app.core.tags_en_uso import TagsEnUso, claves_en  # noqa: E402
from app.drivers.opcua_driver import OpcUaDriver  # noqa: E402
from app.drivers.plc_driver import PlcDriver, TagInfo, TagValue  # noqa: E402


# ====================================================================== #
# El PLC simulado
# ====================================================================== #
_simuladores: List[subprocess.Popen] = []


def lanzar_sim(puerto: int, *args: str) -> subprocess.Popen:
    salida = open(Path(_TMP) / f"sim_{puerto}.log", "w", encoding="utf-8")
    p = subprocess.Popen(
        [sys.executable, str(RAIZ / "tools" / "plc_simulado.py"),
         "--puerto", str(puerto), *args],
        stdout=salida, stderr=subprocess.STDOUT, cwd=_TMP)
    _simuladores.append(p)
    ruta = Path(_TMP) / f"sim_{puerto}.log"
    for _ in range(240):
        if p.poll() is not None:
            print(f"{ROJO}El PLC simulado no arrancó:{FIN}")
            print(ruta.read_text("utf-8", errors="replace")[-2000:])
            sys.exit(1)
        if "LISTO" in ruta.read_text("utf-8", errors="replace"):
            return p
        time.sleep(0.25)
    print(f"{ROJO}El PLC simulado no respondió a tiempo.{FIN}")
    sys.exit(1)


def parar_sim(p: subprocess.Popen) -> None:
    try:
        p.terminate()
        p.wait(timeout=10)
    except Exception:  # noqa: BLE001
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass


async def ctl(puerto: int, orden: str = "stats") -> dict:
    r, w = await asyncio.open_connection("127.0.0.1", puerto + 1)
    w.write((orden + "\n").encode())
    await w.drain()
    datos = json.loads(await r.readline())
    w.close()
    return datos


def resta(a: dict, b: dict) -> dict:
    return {k: a.get(k, 0) - b.get(k, 0) for k in a}


# ====================================================================== #
# Un ConnectionManager de mentira: apunta lo que se difunde
# ====================================================================== #
class Manager:
    def __init__(self) -> None:
        self.eventos: List[tuple] = []          # (cuando, tipo, a, b)
        self.ultimo_snapshot: Optional[dict] = None
        self.por_tag: Dict[str, list] = {}      # tag -> [(cuando, valor)]
        self._esperas: Dict[tuple, asyncio.Future] = {}

    async def broadcast(self, m: dict) -> None:
        t = time.monotonic()
        tipo = m.get("type")
        if tipo == "snapshot":
            self.ultimo_snapshot = m
            self.eventos.append((t, "snapshot", len(m.get("tags") or {}), None))
        elif tipo == "status":
            self.eventos.append((t, "status", m.get("status"), None))
        elif m.get("tag") is not None:
            v = m.get("value")
            self.por_tag.setdefault(m["tag"], []).append((t, v))
            if isinstance(v, (bool, int, float, str)) or v is None:
                f = self._esperas.pop((m["tag"], v), None)
                if f is not None and not f.done():
                    f.set_result(t)

    def esperar(self, tag: str, valor) -> asyncio.Future:
        f = asyncio.get_running_loop().create_future()
        self._esperas[(tag, valor)] = f
        return f


def ajustes(puerto: int, **extra) -> Settings:
    base = {"opcua_endpoint": f"opc.tcp://127.0.0.1:{puerto}",
            "healthcheck_interval": 2.0, "reconnect_initial_delay": 1.0}
    base.update(extra)
    return Settings().model_copy(update=base)


def crear_handler(puerto: int, usados: Optional[set] = None,
                  permanentes=None, a_la_vista=None, **extra):
    s = ajustes(puerto, **extra)
    drv = OpcUaDriver(s)
    man = Manager()
    caja: dict = {}

    def snapshot():
        return {"type": "snapshot", "tags": caja["h"].snapshot_entries()}

    h = SubscriptionHandler(
        drv, man, s, plc_id="sim", endpoint=s.opcua_endpoint,
        snapshot_global=snapshot,
        prioridad=(lambda _plc: usados) if usados is not None else None,
        permanentes=permanentes, a_la_vista=a_la_vista)
    caja["h"] = h
    return h, drv, man


async def esperar_conectado(h, man: Manager, limite: float = 90.0) -> float:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limite:
        if any(e[1] == "status" and e[2] == "conectado" for e in man.eventos):
            return time.monotonic() - t0
        await asyncio.sleep(0.05)
    return -1.0


async def escribir_y_medir(inyector: Client, man: Manager, tag: TagInfo,
                           valor: int, limite: float) -> float:
    """Cambia el tag «desde el PLC» y mide cuánto tarda en difundirse."""
    f = man.esperar(tag.full_name, valor)
    await inyector.get_node(tag.node_id).write_value(
        ua.DataValue(ua.Variant(valor, ua.VariantType.Int16)))
    t = time.monotonic()
    try:
        return (await asyncio.wait_for(f, limite)) - t
    except asyncio.TimeoutError:
        return float("inf")


def como_tuplas(tags: List[TagInfo]) -> list:
    return [(t.name, t.full_name, t.node_id, t.data_type, t.db_name) for t in tags]


# ====================================================================== #
# 1 y 2 · Descubrimiento
# ====================================================================== #
async def descubrir(puerto: int, en_bloque: bool):
    s = ajustes(puerto, browse_en_bloque=en_bloque)
    d = OpcUaDriver(s)
    await d.connect()
    await ctl(puerto, "reset")
    t = time.monotonic()
    tags = await d.browse_tags()
    dt = time.monotonic() - t
    st = await ctl(puerto)
    valores = d.tomar_valores_iniciales()
    leidos = await d.read_tags([x.node_id for x in tags])
    modo = d.modo_browse
    await d.disconnect()
    return tags, dt, st, valores, leidos, modo


async def prueba_descubrimiento() -> list:
    titulo("1 · Descubrimiento en bloque = recorrido nodo a nodo")
    puerto = PUERTO_BASE
    sim = lanzar_sim(puerto, "--tags", "400", "--latencia-ms", "0",
                     "--tope-items", "0", "--actividad", "0")
    try:
        nuevo = await descubrir(puerto, True)
        viejo = await descubrir(puerto, False)
    finally:
        parar_sim(sim)
    a, b = como_tuplas(nuevo[0]), como_tuplas(viejo[0])
    ck("se usó el descubrimiento en bloque", nuevo[5] == "en bloque", nuevo[5])
    ck("mismo catálogo, en el mismo orden", a == b,
       f"{len(a)} variables" if a == b else f"{len(a)} frente a {len(b)}")
    pn, pv = nuevo[2].get("peticiones", 0), viejo[2].get("peticiones", 1)
    ck("con una fracción de las peticiones", pn * 10 < pv,
       f"{pn} frente a {pv} ({pv / max(pn, 1):.0f} veces menos)")
    tipos = {t.full_name: t.data_type for t in nuevo[0]}
    nombres = set(tipos)
    ck("array → una variable con su tamaño",
       any(k.endswith(".Hist") and v == "Int16[10]" for k, v in tipos.items()))
    ck("array de UDT decodificable → una variable",
       any(k.endswith(".Recetas") and v == "UDT_Tipo00[3]" for k, v in tipos.items()))
    ck("tipo propio del S7 por su nombre (TIME)",
       any(k.endswith(".T_Marcha") and v == "TIME" for k, v in tipos.items()))
    ck("miembros de struct, también anidados",
       any(".N43.:12/0" in k for k in nombres)
       and any(k.endswith(".Estado.Sub.Paso") for k in nombres))
    ck("struct sin miembros e Icon, fuera",
       not any(k.endswith(".Opaco") or k.endswith(".Icon") for k in nombres))
    ck("trae de paso el valor inicial de cada variable",
       len(nuevo[3]) >= len(a) - 1, f"{len(nuevo[3])} de {len(a)}")
    distintos = sum(1 for t, lv in zip(nuevo[0], nuevo[4])
                    if lv is not None and t.full_name in nuevo[3]
                    and nuevo[3][t.full_name].value != lv.value)
    ck("y coincide con una lectura directa", distintos == 0, f"{distintos} distintos")
    nan = [k for k in nombres if k.endswith(".NoNumero")]
    ck("un REAL que vale NaN queda sin valor (no como NaN)",
       bool(nan) and nuevo[3][nan[0]].value is None)
    return b


async def prueba_variantes(referencia: list) -> None:
    titulo("2 · Servidores difíciles (mismo catálogo en todos)")
    casos = [
        ("continuation points (7 referencias por respuesta)",
         ["--max-refs", "7"]),
        ("y solo 2 continuation points a la vez",
         ["--max-refs", "7", "--max-cp", "2"]),
        ("límite de 10 nodos por Browse y 60 por Read",
         ["--max-nodos-browse", "10", "--max-nodos-read", "60"]),
        ("servidor que no respeta la máscara del Browse",
         ["--sin-mascara"]),
    ]
    for i, (nombre, args) in enumerate(casos, start=1):
        puerto = PUERTO_BASE + 10 * i
        sim = lanzar_sim(puerto, "--tags", "400", "--latencia-ms", "0",
                         "--tope-items", "0", "--actividad", "0", *args)
        try:
            r = await descubrir(puerto, True)
        finally:
            parar_sim(sim)
        ck(nombre, r[5] == "en bloque" and como_tuplas(r[0]) == referencia,
           f"{r[2].get('peticiones', 0)} peticiones")


async def prueba_corte(referencia: list) -> None:
    titulo("2b · Un servidor que corta la conexión ante peticiones por lotes")
    puerto = PUERTO_BASE + 60
    sim = lanzar_sim(puerto, "--tags", "400", "--latencia-ms", "0",
                     "--tope-items", "0", "--actividad", "0", "--corta-en-bloque")
    h, drv, man = crear_handler(puerto)
    try:
        await h.start()
        seg = await esperar_conectado(h, man, 90)
        st = await ctl(puerto)
        ck("no se queda reintentando lo mismo: a la tercera va nodo a nodo",
           seg >= 0 and drv.modo_browse == "nodo a nodo"
           and st.get("cortes", 0) == 2,
           f"{seg:.1f} s, {st.get('cortes', 0)} cortes")
        ck("y el catálogo es el de siempre", como_tuplas(h.catalogo()) == referencia)
    finally:
        await h.stop()
        parar_sim(sim)


# ====================================================================== #
# 3 a 9 · El handler entero contra un programa grande
# ====================================================================== #
async def prueba_handler() -> None:
    puerto = PUERTO_BASE + 100
    tope = 300
    sim = lanzar_sim(puerto, "--tags", "1500", "--latencia-ms", "2",
                     "--latencia-item-us", "40", "--latencia-item-reg-us", "10",
                     "--tope-items", str(tope), "--actividad", "80",
                     "--periodo-actividad", "0.5")
    inyector = Client(url=f"opc.tcp://127.0.0.1:{puerto}")
    await inyector.connect()
    h = None
    try:
        # -------------------------------------------------------------- #
        titulo("3 · Arranque con 1.500 variables y tope de 300 items")
        usados: set = set()
        h, drv, man = crear_handler(puerto, usados)

        # «El proyecto usa» 200 variables del FINAL del programa: con el
        # reparto de antes (orden del browse) ninguna tendría item.
        original = h._consultar_prioridad

        def consultar():
            if not usados and h.num_tags():
                usados.update(t.full_name for t in h.catalogo()[-200:])
            return original()
        h._consultar_prioridad = consultar

        await ctl(puerto, "reset")
        await h.start()
        seg = await esperar_conectado(h, man)
        st0 = await ctl(puerto)
        n = h.num_tags()
        ck("conecta", seg >= 0, f"{seg:.1f} s, {n} variables")
        ck("menos de una petición por variable",
           0 < st0.get("peticiones", 0) < n,
           f"{st0.get('peticiones', 0)} peticiones (nodo a nodo serían unas {8 * n})")
        primero = next((i for i, e in enumerate(man.eventos)
                        if e[1] == "snapshot" and e[2] >= n), None)
        estado = next((i for i, e in enumerate(man.eventos)
                       if e[1] == "status" and e[2] == "conectado"), None)
        ck("las variables salen a las vistas antes de terminar de conectar",
           primero is not None and estado is not None and primero < estado)
        snap = man.ultimo_snapshot or {}
        con_valor = sum(1 for e in (snap.get("tags") or {}).values()
                        if e.get("value") is not None)
        ck("y salen con su valor", con_valor >= n - 5, f"{con_valor} de {n}")
        ck("un solo snapshot para todo el arranque",
           sum(1 for e in man.eventos if e[1] == "snapshot") == 1)
        texto = a_json(snap)

        def estricto(c):
            raise ValueError(c)
        try:
            json.loads(texto, parse_constant=estricto)
            valido = True
        except ValueError:
            valido = False
        ck("9 · el snapshot es JSON válido aunque haya un REAL con NaN", valido)

        # -------------------------------------------------------------- #
        titulo("4 · Reparto: los items, para lo que el proyecto usa")
        salud = h.health()
        fuera = drv.sin_monitorizar
        ck("la CPU dejó fuera lo que no cabe", len(fuera) == n - tope,
           f"{len(fuera)} fuera, tope {drv.tope_items}")
        ck("dejó de pedir items en cuanto dijo «no caben más»",
           st0.get("CreateMonitoredItems", 0) == 1
           and st0.get("items_rechazados", 0) < 500,
           f"{st0.get('CreateMonitoredItems', 0)} petición(es)")
        ck("las 200 que se usan (al final del programa) están en la subscription",
           len(usados) == 200 and not (usados & set(fuera)))
        ck("el estado lo cuenta",
           salud["fase"] == "en_linea" and salud["en_uso"] == 200
           and salud["sondeo"]["rapidas"] == 0
           and salud["sondeo"]["lentas"] == len(fuera), str(salud["sondeo"]))

        # -------------------------------------------------------------- #
        titulo("5 · Con la planta en marcha, la subscription no se recrea")
        antes = await ctl(puerto)
        await asyncio.sleep(11)
        d = resta(await ctl(puerto), antes)
        ck("ni un MonitoredItem creado de más en 11 s (5 vueltas de contraste)",
           d.get("items_creados", 0) == 0 and d.get("CreateMonitoredItems", 0) == 0,
           f"{d.get('cambios_planta', 0)} cambios de planta entre tanto")

        titulo("6 · Lectura por turnos")
        ck("lo que no cabe se lee con lectura REGISTRADA",
           d.get("Read_items_registrados", 0) > 0.9 * max(d.get("Read_items", 1), 1),
           f"{d.get('Read_items_registrados', 0)} de {d.get('Read_items', 0)} nodos")
        ck("a ritmo constante, no a ráfagas",
           0 < d.get("Read", 0) <= 11 * 12, f"{d.get('Read', 0) / 11:.1f} peticiones/s")
        salud = h.health()
        ck("la vuelta a las que nadie usa dura lo configurado (5 s)",
           3500 <= salud["sondeo"]["vuelta_lentas_ms"] <= 7000,
           f"{salud['sondeo']['vuelta_lentas_ms']} ms")

        cat = h.catalogo()
        cods = [t for t in cat if t.name == "Codigo"]
        usada = [t for t in cods if t.full_name in usados][-1]
        sin_uso = [t for t in cods if t.full_name in fuera][len(cods) // 4]
        lat = await escribir_y_medir(inyector, man, usada, 30001, 10)
        ck("cambio en una variable EN USO del final del programa", lat < 2.0,
           f"{lat:.2f} s (tiempo real)")
        lat = await escribir_y_medir(inyector, man, sin_uso, 30002, 15)
        ck("cambio en una variable que nadie usa", lat < 8.0,
           f"{lat:.2f} s (por turnos)")

        # -------------------------------------------------------------- #
        titulo("8 · Escritura desde Psi Core")
        f = man.esperar(sin_uso.full_name, 12345)
        await h.escribir(sin_uso.node_id, 12345)
        try:
            await asyncio.wait_for(f, 3)
            llego = True
        except asyncio.TimeoutError:
            llego = False
        await asyncio.sleep(3)
        valores = [v for _t, v in man.por_tag.get(sin_uso.full_name, [])]
        ck("el valor escrito se difunde al momento", llego)
        ck("y no «rebota» al anterior", bool(valores) and valores[-1] == 12345,
           str(valores[-4:]))

        # -------------------------------------------------------------- #
        titulo("7 · Subscription muda de verdad")
        sh.RECREO_ESPERA_INICIAL_S = 3.0
        h._espera_recreo = 3.0
        antes = await ctl(puerto)
        await ctl(puerto, "mudo")
        otra = [t for t in cods if t.full_name in usados][-3]
        lat_a = await escribir_y_medir(inyector, man, usada, 30011, 12)
        lat_b = await escribir_y_medir(inyector, man, otra, 30012, 12)
        ck("los cambios siguen llegando (por la lectura de contraste)",
           lat_a < 6 and lat_b < 6, f"{lat_a:.1f} s y {lat_b:.1f} s")
        recreada = False
        for _ in range(60):
            await asyncio.sleep(0.5)
            if resta(await ctl(puerto), antes).get("items_creados", 0) >= tope:
                recreada = True
                break
        ck("y la subscription se recrea sola", recreada)
        await asyncio.sleep(1.0)
        lat = await escribir_y_medir(inyector, man, usada, 30013, 10)
        ck("después vuelve a entregar en tiempo real", lat < 2.0, f"{lat:.2f} s")

        # Dos señales que la subscription no trae nunca, cambiando sin parar
        # (lo que pasa con un bit que parpadea más rápido que el muestreo).
        # Antes eso era recrear la subscription cada 5 s para siempre.
        sordas = [t for t in cods if t.full_name in usados][-5:-3]
        for t in sordas:
            await ctl(puerto, "sordo " + t.node_id)
        antes = await ctl(puerto)

        async def parpadear():
            v = 20000
            while True:
                v += 1
                for t in sordas:
                    await inyector.get_node(t.node_id).write_value(
                        ua.DataValue(ua.Variant(v, ua.VariantType.Int16)))
                await asyncio.sleep(0.7)
        tarea = asyncio.create_task(parpadear())
        await asyncio.sleep(40)
        tarea.cancel()
        try:
            await tarea
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        await asyncio.sleep(2.5)
        d = resta(await ctl(puerto), antes)
        veces = d.get("items_creados", 0) / tope
        ck("señales que parpadean más rápido que el muestreo: se recrea UNA "
           "vez, no sin parar", len(sordas) == 2 and veces == 1,
           f"{veces:g} recreación(es) en 40 s")
        ultimos = [v for _t, v in man.por_tag.get(sordas[0].full_name, [])][-1:]
        ck("y sus valores siguen llegando por la lectura de contraste",
           bool(ultimos) and ultimos[0] > 20040, str(ultimos))
        sh.RECREO_ESPERA_INICIAL_S = 60.0
        await h.stop()
        h = None

        # -------------------------------------------------------------- #
        titulo("4b · El proyecto usa MÁS variables de las que caben")
        sh.REVISION_PRIORIDAD_S = 2.0
        usados2: set = set()
        h, drv, man = crear_handler(puerto, usados2)
        original2 = h._consultar_prioridad

        def consultar2():
            if not usados2 and h.num_tags():
                usados2.update(t.full_name for t in h.catalogo()[-500:])
            return original2()
        h._consultar_prioridad = consultar2
        await h.start()
        seg = await esperar_conectado(h, man)
        salud = h.health()
        ck("las que no caben pasan al turno rápido",
           seg >= 0 and salud["en_uso"] == 500
           and salud["sondeo"]["rapidas"] == 500 - tope, str(salud["sondeo"]))
        fuera = drv.sin_monitorizar
        cods = [t for t in h.catalogo() if t.name == "Codigo"]
        rapida = [t for t in cods if t.full_name in usados2 and t.full_name in fuera][0]
        await asyncio.sleep(2.5)
        lats = [await escribir_y_medir(inyector, man, rapida, 30020 + i, 10)
                for i in range(3)]
        ck("un cambio en una de ellas llega en un ciclo (1 s)", max(lats) < 2.5,
           " ".join(f"{x:.2f}" for x in lats) + " s")
        # Alguien enlaza un widget a una variable que nadie usaba.
        nueva = [t for t in cods if t.full_name not in usados2
                 and t.full_name in fuera][0]
        usados2.add(nueva.full_name)
        paso = False
        for _ in range(30):
            await asyncio.sleep(0.5)
            if h.health()["sondeo"]["rapidas"] == 500 - tope + 1:
                paso = True
                break
        ck("una variable que empieza a usarse pasa sola al turno rápido", paso)
        await h.stop()
        h = None
    finally:
        sh.RECREO_ESPERA_INICIAL_S = 60.0
        sh.REVISION_PRIORIDAD_S = 30.0
        if h is not None:
            await h.stop()
        try:
            await inyector.disconnect()
        except Exception:  # noqa: BLE001
            pass
        parar_sim(sim)


async def prueba_sin_registro() -> None:
    titulo("6b · Un servidor que no sabe registrar nodos (S7-1200)")
    puerto = PUERTO_BASE + 200
    sim = lanzar_sim(puerto, "--tags", "400", "--latencia-ms", "1",
                     "--tope-items", "100", "--actividad", "20", "--sin-registro")
    inyector = Client(url=f"opc.tcp://127.0.0.1:{puerto}")
    await inyector.connect()
    h, drv, man = crear_handler(puerto, set())
    try:
        await h.start()
        seg = await esperar_conectado(h, man)
        ck("conecta igual", seg >= 0, f"{seg:.1f} s")
        fuera = drv.sin_monitorizar
        tag = [t for t in h.catalogo() if t.name == "Codigo"
               and t.full_name in fuera][-1]
        lat = await escribir_y_medir(inyector, man, tag, 30031, 15)
        st = await ctl(puerto)
        ck("y lee por turnos con el NodeId normal",
           lat < 8.0 and st.get("Read_items_registrados", 0) == 0, f"{lat:.2f} s")
    finally:
        await h.stop()
        try:
            await inyector.disconnect()
        except Exception:  # noqa: BLE001
            pass
        parar_sim(sim)


# ====================================================================== #
# 10 · Un driver sin tope de items (S7comm, EtherNet/IP, ctrlX…)
# ====================================================================== #
class DriverSencillo(PlcDriver):
    """Sondea por su cuenta, como los drivers que no son OPC UA."""

    def __init__(self) -> None:
        self.conectado = False
        self.suscripciones = 0
        self.lecturas_sueltas = 0
        self.lecturas_bloque = 0
        self._valores = {f"n{i}": i for i in range(40)}
        self._tarea: Optional[asyncio.Task] = None

    async def connect(self) -> None:
        self.conectado = True

    async def disconnect(self) -> None:
        if self._tarea is not None:
            self._tarea.cancel()
            self._tarea = None
        self.conectado = False

    def is_connected(self) -> bool:
        return self.conectado

    async def browse_tags(self) -> List[TagInfo]:
        return [TagInfo(name=k, full_name=f"DB.{k}", node_id=k, data_type="Int16",
                        db_name="DB") for k in self._valores]

    async def subscribe(self, tags, callback) -> None:
        self.suscripciones += 1
        if self._tarea is not None:
            self._tarea.cancel()

        async def bucle():
            while True:
                await asyncio.sleep(0.3)
                # Todo cambia todo el rato: el peor caso para el contraste.
                for k in list(self._valores)[:10]:
                    self._valores[k] += 1
                    await callback(self._tv(k))
        self._tarea = asyncio.create_task(bucle())

    def _tv(self, k: str) -> TagValue:
        return TagValue(tag=f"DB.{k}", value=self._valores[k], data_type="Int16",
                        timestamp="", node_id=k)

    async def read_tag(self, node_id: str) -> TagValue:
        self.lecturas_sueltas += 1
        return self._tv(node_id)

    async def read_tags(self, node_ids):
        self.lecturas_bloque += 1
        return [self._tv(k) for k in node_ids]

    def soporta_escritura(self) -> bool:
        return False


async def prueba_otros_drivers() -> None:
    titulo("10 · Un driver sin tope de items se comporta como siempre")
    s = ajustes(1, healthcheck_interval=1.0)
    drv = DriverSencillo()
    man = Manager()
    caja: dict = {}
    h = SubscriptionHandler(
        drv, man, s, plc_id="otro", endpoint="x",
        snapshot_global=lambda: {"type": "snapshot",
                                 "tags": caja["h"].snapshot_entries()})
    caja["h"] = h
    try:
        await h.start()
        seg = await esperar_conectado(h, man, 10)
        ck("conecta y carga el snapshot", seg >= 0
           and len((man.ultimo_snapshot or {}).get("tags") or {}) == 40)
        ck("el valor inicial se lee en bloque, no tag a tag",
           drv.lecturas_bloque >= 1 and drv.lecturas_sueltas == 0)
        await asyncio.sleep(6.5)
        salud = h.health()
        ck("sin lectura por turnos (no hay nada fuera de la subscription)",
           salud["sondeo"]["rapidas"] == 0 and salud["sondeo"]["lentas"] == 0
           and h._tarea_sondeo is None)
        ck("y el contraste sigue leyendo todo en bloque", drv.lecturas_bloque >= 5,
           f"{drv.lecturas_bloque} lecturas")
        ck("con valores cambiando sin parar, se suscribe UNA vez",
           drv.suscripciones == 1, f"{drv.suscripciones} suscripciones en 6 s")
    finally:
        await h.stop()


# ====================================================================== #
# 11 · Lo que está en pantalla va primero
# ====================================================================== #
async def prueba_vista() -> None:
    """
    Una CPU LENTA (1,5 ms por variable leída, registrada o no) y un proyecto
    que usa 1.200 de sus 1.500 variables con un tope de 300 items: las 900
    que no caben tardan más de un segundo en leerse, así que no dan la
    vuelta en un ciclo. Es el caso en el que importa qué hay en pantalla.
    """
    puerto = PUERTO_BASE + 140
    tope = 300
    sim = lanzar_sim(puerto, "--tags", "1500", "--latencia-ms", "2",
                     "--latencia-item-us", "1500", "--latencia-item-reg-us", "1500",
                     "--tope-items", str(tope), "--actividad", "0")
    inyector = Client(url=f"opc.tcp://127.0.0.1:{puerto}")
    await inyector.connect()
    h = None
    try:
        titulo("11 · Lo que está en pantalla va primero")
        usados: set = set()
        fijos: set = set()
        pantalla = {"tags": frozenset()}

        h, drv, man = crear_handler(
            puerto, usados,
            permanentes=lambda _plc: fijos,
            a_la_vista=lambda _plc: pantalla["tags"])
        original = h._consultar_prioridad

        def consultar():
            if not usados and h.num_tags():
                cat = h.catalogo()
                usados.update(t.full_name for t in cat[-1200:])
                # «Alarmas e histórico»: 320 variables del FINAL — más de
                # las que caben en la subscription (300).
                fijos.update(t.full_name for t in cat[-320:])
            return original()
        h._consultar_prioridad = consultar
        await h.start()
        seg = await esperar_conectado(h, man, limite=180.0)
        ck("conecta", seg >= 0, f"{seg:.1f} s")
        fuera = set(drv.sin_monitorizar)
        cat = h.catalogo()
        con_item = [t.full_name for t in cat if t.full_name not in fuera]
        ck("los MonitoredItems son para alarmas e histórico antes que para "
           "las pantallas", len(con_item) == tope and set(con_item) <= fijos,
           f"{len(set(con_item) & fijos)} de {len(con_item)} items")
        salud = h.health()["sondeo"]
        ck("las de alarmas/histórico que no cupieron se leen en cada ciclo",
           salud["fijas"] == 20 and salud["rapidas"] == 1200 - 320,
           str(salud))

        # ── Sin nadie mirando: las 880 rápidas no caben en un ciclo ──
        await asyncio.sleep(9)
        salud = h.health()["sondeo"]
        ck("con tantas en uso, la vuelta a las rápidas ya no cabe en un ciclo",
           salud["vuelta_rapidas_ms"] > 1.5 * max(salud["ciclo_ms"], 1),
           f"ciclo {salud['ciclo_ms']} ms, vuelta {salud['vuelta_rapidas_ms']} ms")
        cods = [t for t in cat if t.name == "Codigo"]
        rapidas = [t for t in cods if t.full_name in usados
                   and t.full_name in fuera and t.full_name not in fijos]
        fija = [t for t in cods if t.full_name in fijos and t.full_name in fuera]
        lejos = rapidas[len(rapidas) // 2]
        sin_vista = [await escribir_y_medir(inyector, man, lejos, 31000 + i, 20)
                     for i in range(4)]

        # ── Se abre una pantalla con 60 de esas variables ────────────
        grupo = [t for t in cat if t.full_name in usados and t.full_name in fuera
                 and t.full_name not in fijos]
        i0 = next(i for i, t in enumerate(grupo) if t.full_name == lejos.full_name)
        de_la_pantalla = grupo[max(0, i0 - 30):max(0, i0 - 30) + 60]
        pantalla["tags"] = frozenset(t.full_name for t in de_la_pantalla)
        h.avisar_vista()
        await asyncio.sleep(2.5)
        salud = h.health()
        ck("el estado dice cuántas hay en pantalla",
           salud["a_la_vista"] == 60 and salud["sondeo"]["a_la_vista"] == 60,
           f"a_la_vista={salud['a_la_vista']} sondeo={salud['sondeo']}")
        con_vista = [await escribir_y_medir(inyector, man, lejos, 31100 + i, 20)
                     for i in range(5)]
        ciclo = h.health()["sondeo"]["ciclo_ms"] / 1000.0
        ck("una variable EN PANTALLA se pone al día en cada ciclo",
           max(con_vista) <= ciclo + 0.9,
           f"en pantalla: {' '.join(f'{x:.2f}' for x in con_vista)} s "
           f"(ciclo {ciclo:.2f} s) · antes de abrirla: "
           f"{' '.join(f'{x:.2f}' for x in sin_vista)} s")
        ck("y más deprisa que cuando nadie la miraba",
           sum(con_vista) / len(con_vista) < sum(sin_vista) / len(sin_vista),
           f"media {sum(con_vista) / len(con_vista):.2f} s frente a "
           f"{sum(sin_vista) / len(sin_vista):.2f} s")
        if fija:
            lat = await escribir_y_medir(inyector, man, fija[0], 31200, 20)
            ck("una de alarmas sin item también llega en un ciclo",
               lat <= ciclo + 0.9, f"{lat:.2f} s")

        # ── Abrir OTRA pantalla: sus valores se leen en el acto ──────
        # Se cambia en el PLC una variable que nadie mira, y justo después
        # se abre la pantalla que la tiene. No hay que esperar a su turno.
        otra = rapidas[5] if rapidas[5].full_name not in pantalla["tags"] else rapidas[-5]
        f = man.esperar(otra.full_name, 31300)
        await inyector.get_node(otra.node_id).write_value(
            ua.DataValue(ua.Variant(31300, ua.VariantType.Int16)))
        await asyncio.sleep(0.15)
        llego_sola = f.done()
        i1 = next(i for i, t in enumerate(grupo) if t.full_name == otra.full_name)
        pantalla["tags"] = frozenset(
            t.full_name for t in grupo[max(0, i1 - 20):max(0, i1 - 20) + 40])
        t0 = time.monotonic()
        h.avisar_vista()
        try:
            lat = (await asyncio.wait_for(f, 10)) - t0
        except asyncio.TimeoutError:
            lat = float("inf")
        ck("al abrir una pantalla, sus variables se leen en el acto "
           "(sin esperar al ciclo)", lat < 0.7 or llego_sola,
           "ya había llegado por su turno" if llego_sola else f"{lat:.2f} s")

        # ── Y da igual en qué momento del ciclo se abra ──────────────
        # Antes, una pantalla que se abría con el ciclo a medias esperaba
        # a que terminasen las rápidas y las lentas (hasta 0,72 s aquí).
        # Se abren ocho pantallas más, cada una en un momento distinto.
        varias = []
        for k in range(8):
            await asyncio.sleep(0.31 + 0.13 * (k % 5))
            cand = rapidas[(11 + 97 * k) % len(rapidas)]
            if cand.full_name in pantalla["tags"]:
                continue
            f = man.esperar(cand.full_name, 31310 + k)
            await inyector.get_node(cand.node_id).write_value(
                ua.DataValue(ua.Variant(31310 + k, ua.VariantType.Int16)))
            await asyncio.sleep(0.05)
            if f.done():
                continue        # llegó por su turno: no mide nada
            ik = next(i for i, t in enumerate(grupo)
                      if t.full_name == cand.full_name)
            pantalla["tags"] = frozenset(
                t.full_name for t in grupo[max(0, ik - 20):max(0, ik - 20) + 40])
            t0 = time.monotonic()
            h.avisar_vista()
            try:
                varias.append((await asyncio.wait_for(f, 10)) - t0)
            except asyncio.TimeoutError:
                varias.append(float("inf"))
        ck("y da igual en qué momento del ciclo se abra: ninguna espera "
           "al resto de la lectura", bool(varias) and max(varias) < 0.7,
           " ".join(f"{x:.2f}" for x in varias) + " s")

        # ── Nadie mira nada: se vuelve a lo de antes ─────────────────
        pantalla["tags"] = frozenset()
        h.avisar_vista()
        await asyncio.sleep(2.5)
        salud = h.health()
        ck("al cerrarse las vistas no queda nada «en pantalla»",
           salud["a_la_vista"] == 0 and salud["sondeo"]["a_la_vista"] == 0)
        lat = await escribir_y_medir(inyector, man, lejos, 31400, 20)
        ck("y las variables se siguen leyendo, por turnos", lat < 20, f"{lat:.2f} s")
        st = await ctl(puerto)
        ck("sin crear un solo MonitoredItem de más por navegar",
           st.get("CreateMonitoredItems", 0) <= 2,
           f"{st.get('CreateMonitoredItems', 0)} petición(es) en toda la prueba")

        # ── Una orden del operador no hace cola ──────────────────────
        # Esta CPU tarda 1,5 ms por variable y pasa la mitad del tiempo
        # leyendo por turnos. Una orden son tres peticiones (leer lo que
        # había, escribir, releer); si cada una espera detrás de una tanda
        # de 250 variables, es más de un segundo entre pulsar y que la
        # máquina se entere.
        titulo("12 · Una orden de escritura va antes que la lectura por turnos")
        destino = rapidas[len(rapidas) // 3]
        ordenes = []
        for i in range(10):
            # Que caigan en momentos distintos del ciclo de lectura.
            await asyncio.sleep(0.37 + 0.11 * (i % 4))
            f = man.esperar(destino.full_name, 31500 + i)
            t0 = time.monotonic()
            await h.leer(destino.node_id)
            await h.escribir(destino.node_id, 31500 + i)
            ordenes.append(time.monotonic() - t0)
            try:
                await asyncio.wait_for(f, 5)
            except asyncio.TimeoutError:
                ordenes[-1] = float("inf")
        media = sum(ordenes) / len(ordenes)
        ck("una orden completa (leer, escribir, releer) no espera a la "
           "lectura por turnos", max(ordenes) < 0.45 and media < 0.22,
           f"media {media * 1000:.0f} ms, máx {max(ordenes) * 1000:.0f} ms "
           f"(con el PLC leyendo {salud['sondeo']['rapidas']} variables por turnos)")
        ck("con una CPU lenta las tandas de lectura se achican",
           25 <= h._lote() < 250, f"{h._lote()} variables por petición")
        lat = await escribir_y_medir(inyector, man, lejos, 31600, 20)
        ck("y la lectura por turnos sigue su marcha", lat < 20, f"{lat:.2f} s")
        await h.stop()
        h = None
    finally:
        if h is not None:
            await h.stop()
        try:
            await inyector.disconnect()
        except Exception:  # noqa: BLE001
            pass
        parar_sim(sim)


def prueba_vistas_del_gestor() -> None:
    titulo("11b · Lo que cada vista dice tener en pantalla")
    from app.core.connection_manager import ConnectionManager

    man = ConnectionManager()
    a, b = object(), object()
    man._active.update({a, b})
    avisos: list = []
    man.al_cambiar_vista(lambda: avisos.append(1))

    n = man.declarar_vista(a, ["p1|DB.x", "p1|DB.y", "p2|DB.z", 7, "sin_barra",
                               "p1|" + "x" * 500])
    ck("se queda con las claves que tienen forma de variable", n == 3, str(n))
    ck("las reparte por PLC",
       man.tags_a_la_vista("p1") == frozenset({"DB.x", "DB.y"})
       and man.tags_a_la_vista("p2") == frozenset({"DB.z"})
       and man.tags_a_la_vista("nadie") == frozenset())
    mismo = man.tags_a_la_vista("p1")
    man.declarar_vista(a, ["p1|DB.y", "p1|DB.x", "p2|DB.z"])
    ck("repetir lo mismo no avisa a nadie ni cambia el objeto",
       len(avisos) == 1 and man.tags_a_la_vista("p1") is mismo, f"{len(avisos)} aviso(s)")
    man.declarar_vista(b, ["p1|DB.x", "p1|DB.w"])
    ck("es la unión de todas las vistas",
       man.tags_a_la_vista("p1") == frozenset({"DB.x", "DB.y", "DB.w"})
       and len(avisos) == 2)
    man.declarar_vista(a, [])
    ck("una vista que navega sustituye lo suyo, no lo de las demás",
       man.tags_a_la_vista("p1") == frozenset({"DB.x", "DB.w"})
       and man.tags_a_la_vista("p2") == frozenset())
    man._olvidar_vista(b)
    ck("al desconectarse una vista, lo suyo deja de estar en pantalla",
       man.tags_a_la_vista("p1") == frozenset() and man.resumen_vistas()["vistas"] == 0)
    ck("lo de una conexión que no existe se ignora",
       man.declarar_vista(object(), ["p1|DB.x"]) == 0
       and man.tags_a_la_vista("p1") == frozenset())

    uso = TagsEnUso(vigencia_s=0.0)
    uso.agregar_fuente("pantallas", lambda: ["p1|DB.a", "p1|DB.b"])
    uso.agregar_fuente("alarmas", lambda: ["p1|DB.b", "p1|DB.c"], permanente=True)
    ck("las de alarmas e histórico se distinguen de las de pantalla",
       uso.de_plc("p1") == frozenset({"DB.a", "DB.b", "DB.c"})
       and uso.permanentes_de("p1") == frozenset({"DB.b", "DB.c"})
       and uso.permanentes_de("nadie") == frozenset())


def prueba_tags_en_uso() -> None:
    titulo("4c · Qué variables usa el proyecto")
    salida: set = set()
    claves_en({"widgets": [
        {"variableId": "10.0.0.1|DB.a", "name": "VÁLVULA | TIRC 06"},
        {"config": {"series": [{"variableId": "10.0.0.1|DB.b"}],
                    "accion": {"params": {"p1": "10.0.0.2|DB.c"}}}},
        {"enlaces": {"var1": "interno|x"}, "html": "<b>|</b>" * 200},
    ]}, salida)
    ck("se encuentran en cualquier campo y a cualquier profundidad",
       {"10.0.0.1|DB.a", "10.0.0.1|DB.b", "10.0.0.2|DB.c", "interno|x"} <= salida)
    ck("un texto largo con una barra no cuenta", not any(len(x) > 400 for x in salida))
    uso = TagsEnUso(vigencia_s=0.0)
    uso.agregar_fuente("pantallas", lambda: salida)
    uso.agregar_fuente("alarmas", lambda: ["10.0.0.1|DB.z"])

    def rota():
        raise RuntimeError("fuente rota")
    uso.agregar_fuente("rota", rota)
    ck("se reparten por PLC, y una fuente rota no tumba a las demás",
       uso.de_plc("10.0.0.1") == frozenset({"DB.a", "DB.b", "DB.z"})
       and uso.de_plc("10.0.0.2") == frozenset({"DB.c"})
       and uso.de_plc("nadie") == frozenset())


# ====================================================================== #
# 13 · Descarga del programa al PLC
# ====================================================================== #
async def _hasta(cond, limite: float, paso: float = 0.05) -> float:
    """Espera a que `cond()` sea cierto. Devuelve lo que tardó, o -1."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < limite:
        if cond():
            return time.monotonic() - t0
        await asyncio.sleep(paso)
    return -1.0


def _estados(man: Manager) -> list:
    return [e[2] for e in man.eventos if e[1] == "status"]


async def prueba_descarga() -> None:
    """
    Lo que pasa en planta al DESCARGAR el programa al PLC: su servidor
    OPC UA se para y, un rato después, vuelve. Aquí el «PLC» es el
    simulado: se mata y se vuelve a lanzar en el mismo puerto.
    """
    puerto = PUERTO_BASE + 300
    comunes = ("--latencia-ms", "2", "--latencia-item-us", "40",
               "--latencia-item-reg-us", "10", "--tope-items", "300",
               "--actividad", "80", "--periodo-actividad", "0.5")
    sim = lanzar_sim(puerto, "--tags", "1500", *comunes)
    h = None
    try:
        titulo("13 · Descarga del programa: el servidor OPC UA se para y vuelve")
        # La vigilancia periódica, a 5 s como en una instalación real: así
        # se ve que la caída NO se detecta por ella.
        h, drv, man = crear_handler(puerto, set(), healthcheck_interval=5.0)
        await h.start()
        seg = await esperar_conectado(h, man)
        ck("el PLC conecta", seg >= 0, f"{seg:.1f} s")
        n0 = h.num_tags()
        nombres0 = {t.full_name for t in h.catalogo()}
        ck("la primera conexión descubre las variables antes de nada",
           not h.health()["reconexion"], str(h.health()["reconexion"]))

        # ── a) el mismo programa ────────────────────────────────────
        man.eventos.clear()
        t_caida = time.monotonic()
        await asyncio.to_thread(parar_sim, sim)
        seg = await _hasta(lambda: "reconectando" in _estados(man), 15)
        visto = time.monotonic() - t_caida
        ck("la caída se ve en el acto (sin esperar a la vigilancia de 5 s)",
           seg >= 0 and visto < 3.0, f"{visto:.2f} s")
        ck("sin conexión, las variables siguen en el catálogo pero sin valor",
           h.num_tags() == n0
           and all(e["value"] is None for e in h.snapshot_entries().values()))
        # Veinte segundos parado: con la espera creciente de antes (1, 2, 4,
        # 8, 16 s…) el siguiente intento caía 11 s después de volver el PLC.
        await asyncio.sleep(max(0.0, 20.0 - (time.monotonic() - t_caida)))
        man.eventos.clear()
        sim = await asyncio.to_thread(lanzar_sim, puerto, "--tags", "1500",
                                      *comunes)
        seg = await esperar_conectado(h, man, 60)
        ck("vuelve a estar en línea a los pocos segundos de volver el PLC",
           0 <= seg < 8.0, f"{seg:.2f} s")
        salud = h.health()
        ck("reconecta con las variables que ya conocía (sin recorrerlas antes)",
           salud["reconexion"].get("con_catalogo_anterior") is True,
           str(salud["reconexion"]))
        con_valor = sum(1 for e in h.snapshot_entries().values()
                        if e["value"] is not None)
        ck("y con sus valores", con_valor >= n0 - 5, f"{con_valor} de {n0}")
        seg = await _hasta(
            lambda: "catalogo_cambio" in h.health()["reconexion"], 90)
        salud = h.health()
        ck("después las descubre de nuevo en segundo plano: son las mismas",
           seg >= 0 and salud["reconexion"].get("catalogo_cambio") is False
           and h.num_tags() == n0, str(salud["reconexion"]))
        # Los cambios siguen llegando (el simulado mueve 80 cada 0,5 s).
        antes = sum(len(v) for v in man.por_tag.values())
        await asyncio.sleep(3.0)
        ahora = sum(len(v) for v in man.por_tag.values())
        ck("los cambios del PLC siguen llegando", ahora > antes,
           f"{ahora - antes} en 3 s")
        await asyncio.sleep(6.0)   # una vuelta entera de la vigilancia
        ck("y la conexión no se vuelve a soltar",
           "reconectando" not in _estados(man)
           and h.estado_conexion == "conectado", str(_estados(man)))

        # ── b) un programa con MÁS variables ────────────────────────
        titulo("13b · El programa descargado trae variables nuevas")
        man.eventos.clear()
        await asyncio.to_thread(parar_sim, sim)
        await _hasta(lambda: "reconectando" in _estados(man), 15)
        await asyncio.sleep(2.0)
        man.eventos.clear()
        sim = await asyncio.to_thread(lanzar_sim, puerto, "--tags", "1700",
                                      *comunes)
        seg = await esperar_conectado(h, man, 60)
        ck("en línea enseguida, con las variables de antes", 0 <= seg < 8.0,
           f"{seg:.2f} s")
        seg = await _hasta(lambda: h.num_tags() > n0, 90)
        n1 = h.num_tags()
        ck("las variables nuevas aparecen solas", seg >= 0 and n1 > n0,
           f"{n0} → {n1} en {seg:.1f} s")
        nuevas = [t for t in h.catalogo() if t.full_name not in nombres0]

        def _con_valor() -> bool:
            ent = h.snapshot_entries()
            return sum(1 for t in nuevas
                       if (ent.get(f"sim|{t.full_name}") or {}).get("value")
                       is not None) >= len(nuevas) - 5
        seg = await _hasta(_con_valor, 30)
        ck("con su valor", seg >= 0 and bool(nuevas), f"{len(nuevas)} nuevas")
        ck("y las vistas reciben el catálogo nuevo",
           (man.ultimo_snapshot is not None
            and len(man.ultimo_snapshot.get("tags") or {}) == n1),
           str(len((man.ultimo_snapshot or {}).get("tags") or {})))
        await asyncio.sleep(6.0)
        ck("sin soltar la conexión para ello",
           "reconectando" not in _estados(man)
           and h.estado_conexion == "conectado", str(_estados(man)))
        salud = h.health()
        ck("el reparto cuenta con ellas",
           salud["num_tags"] == n1
           and n1 - 305 <= salud["sin_monitorizar"] <= n1,
           f"{salud['sin_monitorizar']} fuera de la subscription de {n1}")

        # ── c) un programa con MENOS variables ──────────────────────
        titulo("13c · El programa descargado ya no tiene algunas variables")
        man.eventos.clear()
        await asyncio.to_thread(parar_sim, sim)
        await _hasta(lambda: "reconectando" in _estados(man), 15)
        await asyncio.sleep(2.0)
        man.eventos.clear()
        sim = await asyncio.to_thread(lanzar_sim, puerto, "--tags", "1200",
                                      *comunes)
        seg = await esperar_conectado(h, man, 60)
        ck("en línea enseguida aunque falten variables", 0 <= seg < 8.0,
           f"{seg:.2f} s")
        seg = await _hasta(lambda: h.num_tags() < n0, 90)
        n2 = h.num_tags()
        ck("las que ya no existen desaparecen del catálogo",
           seg >= 0 and n2 < n0, f"{n1} → {n2} en {seg:.1f} s")
        ck("y de lo que ven las pantallas",
           len(h.snapshot_entries()) == n2, str(len(h.snapshot_entries())))
        con_valor = sum(1 for e in h.snapshot_entries().values()
                        if e["value"] is not None)
        ck("las que quedan conservan su valor", con_valor >= n2 - 5,
           f"{con_valor} de {n2}")
        await asyncio.sleep(6.0)
        ck("sin soltar la conexión", "reconectando" not in _estados(man)
           and h.estado_conexion == "conectado", str(_estados(man)))

        # ── d) «Buscar variables nuevas» sigue descubriendo primero ──
        man.eventos.clear()
        h.pedir_relectura()
        seg = await _hasta(lambda: "reconectando" in _estados(man), 10)
        seg2 = await esperar_conectado(h, man, 60)
        ck("«Buscar variables nuevas» descubre antes de conectar, como siempre",
           seg >= 0 and seg2 >= 0 and not h.health()["reconexion"]
           and h.num_tags() == n2, str(h.health()["reconexion"]))

        # ── e) un PLC que tarda en volver ───────────────────────────
        titulo("13d · Reintentos mientras el PLC no vuelve")
        await h.stop()
        h = None
        h, drv, man = crear_handler(puerto, set(), reconnect_rapido_s=6.0,
                                    reconnect_max_delay=30.0)
        intentos: list = []
        conectar = drv.connect

        async def contar():
            intentos.append(time.monotonic())
            await conectar()
        drv.connect = contar
        await h.start()
        await esperar_conectado(h, man)
        intentos.clear()
        await asyncio.to_thread(parar_sim, sim)
        await _hasta(lambda: "reconectando" in _estados(man), 15)
        t0 = time.monotonic()
        await asyncio.sleep(16.0)
        pronto = [t for t in intentos if t - t0 < 6.0]
        tarde = [t for t in intentos if t - t0 >= 6.0]
        primero = (intentos[0] - t0) if intentos else -1.0
        # La espera entre intentos (1 s aquí) y poco más. Despidiéndose de
        # un servidor que ya no está eran unos 4 s.
        ck("el primer reintento sale enseguida (sin despedirse de un "
           "servidor que ya no está)", 0 <= primero < 2.5, f"{primero:.2f} s")
        ck("recién caído, lo intenta cada segundo", len(pronto) >= 4,
           f"{len(pronto)} intentos en 6 s")
        # Espaciando (1, 2, 4, 8 s) caben como mucho 4 en esos 10 s; sin
        # espaciar serían unos 10.
        ck("pasado ese margen vuelve a espaciar los intentos",
           len(tarde) <= 5, f"{len(tarde)} intentos en los 10 s siguientes")
        await h.stop()
        h = None
    finally:
        if h is not None:
            await h.stop()
        parar_sim(sim)


PARTES = ("descubrimiento", "handler", "vista", "otros", "descarga")


async def principal(partes) -> None:
    logging.basicConfig(level=logging.CRITICAL)
    if "descubrimiento" in partes:
        referencia = await prueba_descubrimiento()
        await prueba_variantes(referencia)
        await prueba_corte(referencia)
    if "handler" in partes:
        await prueba_handler()
    if "vista" in partes:
        await prueba_vista()
    if "otros" in partes:
        await prueba_sin_registro()
        await prueba_otros_drivers()
        prueba_tags_en_uso()
        prueba_vistas_del_gestor()
    if "descarga" in partes:
        await prueba_descarga()


if __name__ == "__main__":
    elegidas = [a for a in sys.argv[1:] if a in PARTES] or list(PARTES)
    try:
        asyncio.run(principal(elegidas))
    finally:
        for _p in _simuladores:
            if _p.poll() is None:
                parar_sim(_p)
    print()
    if _fallos:
        print(f"{ROJO}{_fallos} comprobación(es) fallida(s).{FIN}")
        sys.exit(1)
    print(f"{VERDE}Todo correcto.{FIN}")
