# -*- coding: utf-8 -*-
"""
probar_planta_grande.py
=======================
Lo que falló en planta con un S7-1500 de 8.319 variables (versión 1.6.5), y
el programa llevado al límite: miles de variables, un flujo grande de datos,
vistas que abren y cierran sin parar y el servidor cerrado y abierto varias
veces (una de ellas, de golpe).

Arranca el servidor de verdad y un PLC simulado por OPC UA
(tools/plc_simulado.py) con 8.319 variables, tope de 1.000 MonitoredItems
(como una CPU 1511/1513) y un RegisterNodes LENTO, que es lo que una CPU de
verdad tarda en resolver miles de nombres simbólicos.

QUÉ COMPRUEBA

  1. «LISTO» AL CONECTAR. La tarjeta del PLC se quedaba en «preparando…»
     con las variables ya a la vista, mientras el servidor registraba la
     lectura de las 8.319. Ahora pasa a «en línea» sin esperar al registro,
     que sigue por detrás; y cuando la vista recibe «conectado», `/health`
     ya dice «en línea». `/health` cuenta además cuánto tardó cada paso.

  2. TAGS DEL HISTÓRICO ESCRITOS DISTINTO. Tres tags con espacios en el
     nombre (`VARIABLES_LIBRES_MOTOR.velocidad de motor in`…) configurados
     con un espacio de menos, un espacio duro pegado, otras mayúsculas o las
     comillas de TIA Portal. Antes no coincidían, el aviso decía «ningún PLC
     publica» y no se guardaba NADA de ese tag. Ahora se guardan, con el
     nombre que publica el PLC, en modo muestreo y en modo cambios; y
     `GET /historian` dice cuáles se corrigieron y cuáles no existen.

  3. BOOLS PARA LAS GRÁFICAS. Un bool se guarda como 0 o 1 y la tendencia
     del histórico lo devuelve así.

  4. FLUJO GRANDE Y VISTAS QUE ABREN Y CIERRAN. Con el PLC cambiando cientos
     de valores por segundo, decenas de vistas conectan, reciben las 8.319
     variables y cierran, seguidas y a la vez. El servidor sigue contestando
     rápido y las vistas abiertas siguen recibiendo datos.

  5. CERRAR Y ABRIR EL PROGRAMA. El servidor se para y se vuelve a arrancar
     varias veces (la última, matándolo de golpe). Cada vez el PLC vuelve
     solo a «en línea», con sus variables, y el histórico sigue guardando.

Uso:
    python tools/probar_planta_grande.py
    python tools/probar_planta_grande.py --tags 20000 --ciclos 6 --vistas 60

Necesita las dependencias de requirements.txt. No toca nada fuera de una
carpeta temporal. Tarda unos tres minutos con los valores por defecto.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "tools"))
import _motor_pruebas as motor  # noqa: E402

# Por debajo de 32768 a propósito: de 32768 a 60999 Linux reparte puertos él
# solo a las conexiones salientes, y si uno coincide con el del PLC simulado
# este no arranca («address already in use», visto el 28 dic 2026 en GitHub).
P_SIM = 28940            # OPC UA del PLC simulado (el de control es +1)
P_API = 8098
BASE = f"http://127.0.0.1:{P_API}"
TMP = Path(tempfile.mkdtemp(prefix="planta_grande_"))

for _k in [k for k in os.environ if k.lower() in (
        "http_proxy", "https_proxy", "all_proxy", "ws_proxy", "wss_proxy")]:
    os.environ.pop(_k)

ENV = {k: v for k, v in os.environ.items() if not k.upper().startswith("PLC_")}
ENV.update(
    PLC_AUTOSTART_PLCS="false", PLC_DISCOVERY_ENABLED="false",
    PLC_AUTH_REQUERIDA="false", PLC_AI_ENABLED="false",
    PLC_DATOS_DIR=str(TMP / "datos"), PLC_MIGRAR_DATOS="false",
    PYTHONPATH=os.pathsep.join(
        x for x in (str(RAIZ), os.environ.get("PYTHONPATH", "")) if x),
    PYTHONWARNINGS="ignore", PYTHONIOENCODING="utf-8")

_abre = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_sim: Optional[subprocess.Popen] = None
_api: Optional[subprocess.Popen] = None
_fallos = 0
_arranques = 0

# Lo que la CPU simulada tarda de más en registrar CADA nodo. Con 8.319
# variables son más de doce segundos: lo que antes se esperaba en
# «preparando…».
REGISTRO_US = 1500


def ck(desc: str, cond: bool, extra: Any = "") -> bool:
    global _fallos
    print(("  OK    " if cond else "  FALLA ") + desc
          + (f"   [{extra}]" if extra not in ("", None) else ""), flush=True)
    if not cond:
        _fallos += 1
    return bool(cond)


def titulo(t: str) -> None:
    print(f"\n{t}", flush=True)


def cola(ruta: Path, n: int = 3000) -> str:
    try:
        return ruta.read_text("utf-8", errors="replace")[-n:]
    except OSError:
        return "(sin registro)"


# ---------------------------------------------------------------------- #
# PLC simulado
# ---------------------------------------------------------------------- #
def lanzar_sim(tags: int, actividad: int) -> None:
    global _sim
    reg = TMP / "sim.log"
    _sim = subprocess.Popen(
        [sys.executable, str(RAIZ / "tools" / "plc_simulado.py"),
         "--puerto", str(P_SIM), "--tags", str(tags), "--udts", "3",
         "--latencia-ms", "4", "--latencia-item-us", "40",
         "--latencia-registro-us", str(REGISTRO_US),
         "--tope-items", "1000",
         "--actividad", str(actividad), "--periodo-actividad", "0.5"],
        stdout=open(reg, "w", encoding="utf-8"), stderr=subprocess.STDOUT,
        cwd=str(TMP), env=ENV)
    for _ in range(1200):
        if _sim.poll() is not None:
            raise SystemExit("El PLC simulado no arrancó:\n" + cola(reg))
        if "LISTO" in cola(reg):
            return
        time.sleep(0.25)
    raise SystemExit("El PLC simulado no respondió a tiempo:\n" + cola(reg))


def ctl(orden: str) -> dict:
    """Una orden al puerto de control del simulador."""
    with socket.create_connection(("127.0.0.1", P_SIM + 1), timeout=30) as s:
        s.sendall((orden + "\n").encode())
        datos = b""
        while not datos.endswith(b"\n"):
            trozo = s.recv(65536)
            if not trozo:
                break
            datos += trozo
    return json.loads(datos.decode() or "{}")


# ---------------------------------------------------------------------- #
# Servidor
# ---------------------------------------------------------------------- #
def lanzar_api() -> float:
    """Arranca el servidor. Devuelve cuánto tardó en contestar."""
    global _api, _arranques
    _arranques += 1
    t0 = time.monotonic()
    _api = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(P_API),
         "--host", "127.0.0.1", "--log-level", "warning"],
        cwd=str(TMP), env=ENV,
        stdout=open(TMP / "api.log", "a", encoding="utf-8"),
        stderr=subprocess.STDOUT)
    for _ in range(240):
        if _api.poll() is not None:
            break
        try:
            _abre.open(BASE + "/auth/estado", timeout=2)
            return time.monotonic() - t0
        except Exception:  # noqa: BLE001
            time.sleep(0.25)
    raise SystemExit("El servidor de pruebas no arranca:\n" + cola(TMP / "api.log"))


def parar_api(de_golpe: bool = False) -> float:
    """Para el servidor (como cerrar el programa) y dice cuánto tardó."""
    global _api
    p, _api = _api, None
    if p is None:
        return 0.0
    t0 = time.monotonic()
    if de_golpe:
        p.kill()
    else:
        p.send_signal(signal.SIGTERM)
    try:
        p.wait(timeout=40)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait(timeout=10)
        return 999.0
    return time.monotonic() - t0


def llamar(metodo: str, ruta: str, cuerpo: Any = None, espera: float = 60):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    r = urllib.request.Request(BASE + ruta, data=datos, method=metodo,
                               headers={"Content-Type": "application/json"})
    try:
        with _abre.open(r, timeout=espera) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(txt)
        except ValueError:
            return e.code, txt[:400]
    except Exception as exc:  # noqa: BLE001
        return 0, f"{type(exc).__name__}: {exc}"


def esperar(cond: Callable[[], Any], segundos: float, paso: float = 0.3) -> Any:
    fin = time.monotonic() + segundos
    while True:
        v = cond()
        if v or time.monotonic() >= fin:
            return v
        time.sleep(paso)


def salud(plc: str = "") -> dict:
    """La ficha del PLC en `/health` (la primera si no se dice cuál)."""
    s, r = llamar("GET", "/health", espera=15)
    if s != 200 or not isinstance(r, dict):
        return {}
    for p in r.get("plcs") or []:
        if not plc or p.get("plc") == plc:
            return p
    return {}


# ---------------------------------------------------------------------- #
# Una «vista abierta»: lo que llega por el WebSocket
# ---------------------------------------------------------------------- #
class Vista:
    """Escucha el WebSocket como una pestaña del HMI."""

    def __init__(self, al_llegar: Optional[Callable[[dict], None]] = None) -> None:
        self.mensajes: List[dict] = []
        self.recibidos = 0
        self._cerrojo = threading.Lock()
        self._lista = threading.Event()
        self._al_llegar = al_llegar
        self.error = ""
        self.cerrada = False
        threading.Thread(target=self._escuchar, daemon=True).start()
        if not self._lista.wait(30):
            raise SystemExit("El WebSocket no conectó: " + self.error)

    def _escuchar(self) -> None:
        try:
            from websockets.sync.client import connect
            with connect(f"ws://127.0.0.1:{P_API}/ws", max_size=None,
                         open_timeout=20) as ws:
                self._lista.set()
                for crudo in ws:
                    try:
                        m = json.loads(crudo)
                    except ValueError:
                        continue
                    if not isinstance(m, dict):
                        continue
                    self.recibidos += 1
                    # Los snapshots son megas: se guarda solo lo que se mira.
                    if m.get("type") == "snapshot":
                        m = {"type": "snapshot", "num": len(m.get("tags") or {})}
                    with self._cerrojo:
                        self.mensajes.append(m)
                    if self._al_llegar is not None:
                        try:
                            self._al_llegar(m)
                        except Exception:  # noqa: BLE001
                            pass
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self.cerrada = True
            self._lista.set()

    def espera(self, pred: Callable[[dict], bool], segundos: float) -> Optional[dict]:
        def buscar():
            with self._cerrojo:
                for m in self.mensajes:
                    if pred(m):
                        return m
            return None
        return esperar(buscar, segundos, 0.1)


def abrir_y_cerrar(minimo_tags: int, salida: List[float]) -> None:
    """Una vista que entra, recibe todas las variables y se va."""
    try:
        from websockets.sync.client import connect
        t0 = time.monotonic()
        with connect(f"ws://127.0.0.1:{P_API}/ws", max_size=None,
                     open_timeout=30) as ws:
            fin = t0 + 30
            while time.monotonic() < fin:
                m = json.loads(ws.recv(timeout=30))
                if (isinstance(m, dict) and m.get("type") == "snapshot"
                        and len(m.get("tags") or {}) >= minimo_tags):
                    salida.append(time.monotonic() - t0)
                    return
        salida.append(-1.0)
    except Exception:  # noqa: BLE001
        salida.append(-1.0)


# ---------------------------------------------------------------------- #
def filas(grupo: str, tag: Optional[str] = None, limite: int = 10000) -> List[dict]:
    q = f"?limite={limite}" + (f"&tag={urllib.parse.quote(tag)}" if tag else "")
    s, r = llamar("GET", f"/historian/{grupo}/datos{q}")
    return (r.get("filas") or []) if s == 200 and isinstance(r, dict) else []


def grupo_remoto(grupo: str) -> dict:
    s, r = llamar("GET", "/historian")
    if s != 200 or not isinstance(r, dict):
        return {}
    return next((g for g in r.get("grupos") or [] if g.get("grupo_id") == grupo), {})


def pruebas(a: argparse.Namespace) -> None:
    n = a.tags
    titulo(f"0 · PLC simulado de {n} variables, tope de 1000 items, registro lento")
    t0 = time.monotonic()
    lanzar_sim(n, a.actividad)
    print(f"        simulador listo en {time.monotonic() - t0:.0f} s")

    # Los tags de planta: nombres con espacios dentro de un DB. El primero,
    # con DOS espacios seguidos en el PLC (no se distingue a la vista).
    DB = "VARIABLES_LIBRES_MOTOR"
    VEL, ARM, CAM, BIT = (f"{DB}.velocidad  de motor in", f"{DB}.corriente armadura in",
                          f"{DB}.corriente campo in", f"{DB}.marcha/paro")
    TEN = f"{DB}.tension de linea in"       # este va solo en el grupo por cambios
    nodo: Dict[str, str] = {}
    for nombre in (VEL, ARM, CAM, BIT, TEN):
        r = ctl("nuevo " + nombre)
        nodo[nombre] = r.get("node_id", "")
    ck("los tags con espacios en el nombre existen en el PLC",
       all(nodo.values()), nodo)

    lanzar_api()
    s, r = llamar("POST", "/db/provision", motor.provision(TMP / "planta.db"))
    s2, r2 = llamar("POST", "/db", motor.conexion(TMP / "planta.db", "local"))
    if not ck("base de datos de pruebas", s == 200 and s2 == 200, (s, r, s2, r2)):
        return

    # ── 1. «Listo» al conectar ─────────────────────────────────────────
    titulo("1 · El PLC pasa a «listo» sin esperar al registro de lecturas")
    al_conectar: Dict[str, Any] = {}

    def mirar(m: dict) -> None:
        # Lo mismo que hace la vista de Conexión PLC: al recibir «conectado»
        # vuelve a pedir `/health`.
        if m.get("type") == "status" and m.get("status") == "conectado" \
                and "fase" not in al_conectar:
            al_conectar["fase"] = salud(m.get("plc", "")).get("fase")

    vista = Vista(mirar)
    ctl("reset")
    t_alta = time.monotonic()
    s, r = llamar("POST", "/plcs", {"host": f"opc.tcp://127.0.0.1:{P_SIM}",
                                    "vendor": "siemens"})
    if not ck("alta del PLC", s == 200 and isinstance(r, dict) and r.get("ok"), (s, r)):
        return
    plc = r["plc_id"]

    t_tags = t_listo = None
    registrados_al_listo = -1
    peor_health = 0.0
    while time.monotonic() - t_alta < 240:
        t = time.monotonic()
        h = salud(plc)
        peor_health = max(peor_health, time.monotonic() - t)
        if t_tags is None and h.get("num_tags", 0) > 0:
            t_tags = time.monotonic() - t_alta
        if h.get("fase") == "en_linea":
            t_listo = time.monotonic() - t_alta
            registrados_al_listo = int(ctl("").get("RegisterNodes_items", 0))
            break
        time.sleep(0.1)
    if not ck("llega a «en línea»", t_listo is not None, cola(TMP / "api.log")):
        return
    h = salud(plc)
    arr = h.get("arranque") or {}
    num = int(h.get("num_tags", 0))
    print(f"        {num} variables · a la vista a los {t_tags:.1f} s · "
          f"«en línea» a los {t_listo:.1f} s · pasos: {arr}")
    ck("descubrió todas las variables (y las de nombre con espacios)",
       num >= n, num)
    ck("el paso de «variables a la vista» a «en línea» dura menos de 6 s",
       0 <= float(arr.get("preparando_s", 99)) < 6.0,
       f"{arr.get('preparando_s')} s")
    ck("estaba «en línea» ANTES de terminar de registrar las lecturas",
       0 <= registrados_al_listo < 0.5 * num,
       f"{registrados_al_listo} de {num} registradas en ese momento")
    ck("cuando la vista recibe «conectado», /health ya dice «en línea»",
       vista.espera(lambda m: m.get("type") == "status"
                    and m.get("status") == "conectado", 15) is not None
       and esperar(lambda: al_conectar.get("fase"), 10) == "en_linea",
       al_conectar)

    # El registro sigue por detrás y termina. Mientras, el servidor contesta.
    def registro_hecho():
        nonlocal peor_health
        t = time.monotonic()
        x = salud(plc).get("arranque") or {}
        peor_health = max(peor_health, time.monotonic() - t)
        return x if "registrar_s" in x else None
    arr2 = esperar(registro_hecho, 120, 0.5) or {}
    st = ctl("")
    ck("el registro de lecturas termina por detrás, con el PLC ya en línea",
       "registrar_s" in arr2 and st.get("RegisterNodes_items", 0) >= 0.9 * num,
       f"{st.get('RegisterNodes_items', 0)} registradas en {arr2.get('registrar_s')} s")
    ck("y era justo lo que antes se esperaba en «preparando…» "
       f"(más de {num * REGISTRO_US / 1e6 * 0.6:.0f} s en esta CPU simulada)",
       float(arr2.get("registrar_s", 0)) > num * REGISTRO_US / 1e6 * 0.6,
       f"{arr2.get('registrar_s')} s")
    ck("mientras tanto /health contesta en menos de 2 s",
       peor_health < 2.0, f"peor {peor_health * 1000:.0f} ms")

    # ── 2. Histórico con tags escritos distinto ────────────────────────
    titulo("2 · Histórico: tags escritos distinto a como los publica el PLC")
    s, r = llamar("GET", "/tags?plc=" + urllib.parse.quote(plc), espera=120)
    cat = {t["tag"]: t for t in (r.get("tags") or [])} if s == 200 else {}
    ck("el catálogo trae los cinco tags tal como están en el PLC",
       all(x in cat for x in (VEL, ARM, CAM, BIT, TEN)),
       [x for x in (VEL, ARM, CAM, BIT, TEN) if x not in cat])
    exacto = next((t for t in cat if t.endswith(".Velocidad")), "")

    mal_vel = f"{plc}|{DB}.velocidad de motor in"            # un espacio de menos
    mal_arm = f"{plc}|{DB}.corriente\u00a0armadura in "      # espacio duro y uno al final
    mal_cam = f'{plc}|"{DB}"."Corriente Campo IN"'           # comillas de TIA y mayúsculas
    no_hay = f"{plc}|NO_EXISTE.nada"
    for nombre, valor in ((VEL, 1234), (ARM, 77), (CAM, 55)):
        ctl(f"pon {nodo[nombre]} {valor}")

    s, r = llamar("POST", "/historian", {
        "grupo_id": "motor", "db_id": "local", "tabla": "plc_prg",
        "tags": [mal_vel, mal_arm, mal_cam, f"{plc}|{exacto}", no_hay],
        "modo": "muestreo", "periodo_ms": 500, "activo": True})
    ck("alta del grupo en modo muestreo", s == 200, (s, str(r)[:200]))

    def guardados():
        vistos = {f.get("tag") for f in filas("motor")}
        return vistos if {VEL, ARM, CAM, exacto} <= vistos else None
    vistos = esperar(guardados, 40, 1.0) or {f.get("tag") for f in filas("motor")}
    ck("los tres tags mal escritos SE GUARDAN, con el nombre del PLC",
       {VEL, ARM, CAM} <= vistos, sorted(vistos))
    ck("el que estaba bien escrito se guarda igual que siempre", exacto in vistos)
    ck("no queda ninguna fila con un nombre mal escrito ni inventado",
       vistos <= set(cat), sorted(vistos - set(cat)))
    pedida = filas("motor", mal_vel.split("|", 1)[1], 50)
    ck("quien pide el tag como lo tenía escrito recibe sus filas, con ese nombre",
       bool(pedida) and {f.get("tag") for f in pedida} == {mal_vel.split("|", 1)[1]},
       sorted({str(f.get("tag")) for f in pedida}))
    ck("el valor guardado es el del PLC (velocidad = 1234)",
       bool(esperar(lambda: any(f.get("valor_num") == 1234
                                for f in filas("motor", VEL, 500)), 30, 1.0)))
    g = grupo_remoto("motor")
    corregidos = {c.get("configurado"): c.get("real")
                  for c in g.get("tags_corregidos") or []}
    ck("GET /historian dice cuáles estaban escritos distinto y cuál es el real",
       corregidos == {mal_vel: f"{plc}|{VEL}", mal_arm: f"{plc}|{ARM}",
                      mal_cam: f"{plc}|{CAM}"}, corregidos)
    ck("y cuál no existe de verdad en ningún PLC (de ese no se guarda nada)",
       g.get("tags_sin_publicar") == [no_hay] and g.get("num_sin_publicar") == 1,
       (g.get("tags_sin_publicar"), g.get("num_sin_publicar")))

    # Mismo destino que el otro grupo (comparten tabla, como en planta), con
    # un tag que solo está en este: lo que aparezca de él lo guardó este.
    mal_ten = f'{plc}|{DB}.Tension  de Linea IN'
    s, r = llamar("POST", "/historian", {
        "grupo_id": "motor_cambios", "db_id": "local", "tabla": "plc_prg",
        "tags": [mal_ten, f"{plc}|{BIT}"], "modo": "cambios", "activo": True})
    ck("alta de un grupo en modo cambios con el tag mal escrito", s == 200, (s, str(r)[:200]))
    # Al dar de alta el grupo el servidor pasa a leer sus tags en cada
    # ciclo (antes tardaba hasta 30 s en enterarse y, mientras, un cambio
    # corto se perdía).
    time.sleep(6.0)
    ctl(f"pon {nodo[TEN]} 56")
    ck("en modo cambios también se guarda, con el nombre del PLC",
       bool(esperar(lambda: any(f.get("valor_num") == 56
                                for f in filas("motor_cambios", TEN, 500)), 40, 1.0)),
       (sorted({str(f.get("tag")) for f in filas("motor_cambios")}),
        grupo_remoto("motor_cambios").get("ultimo_error")))
    gc = grupo_remoto("motor_cambios")
    ck("y el grupo por cambios lo cuenta: filas escritas, sin errores, un tag corregido",
       int(gc.get("filas_escritas", 0)) > 0 and not gc.get("ultimo_error")
       and [c.get("real") for c in gc.get("tags_corregidos") or []] == [f"{plc}|{TEN}"],
       (gc.get("filas_escritas"), gc.get("ultimo_error"), gc.get("tags_corregidos")))

    # ── 3. Bools ───────────────────────────────────────────────────────
    titulo("3 · Un bool se guarda como 0 o 1 y la tendencia lo devuelve así")
    desde = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    for valor in ("true", "false", "true"):
        ctl(f"pon {nodo[BIT]} {valor}")
        time.sleep(3.0)

    def del_bit():
        return [f.get("valor_num") for f in filas("motor_cambios", BIT, 500)]

    def sin_repetir(v):
        return [x for i, x in enumerate(v) if i == 0 or x != v[i - 1]]
    vals = esperar(lambda: (lambda v: v if sin_repetir(v) == [1.0, 0.0, 1.0] else None)(del_bit()),
                   40, 1.0) or del_bit()
    ck("el bool llega al histórico como 0 y como 1, nada más",
       {0.0, 1.0} <= set(vals) and set(vals) <= {0.0, 1.0}, vals[:12])
    ck("y no se pierde ningún cambio aunque el grupo sea recién creado "
       "(tres cambios de 3 s: 1, 0, 1)", sin_repetir(vals) == [1.0, 0.0, 1.0], vals[:12])
    hasta = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    s, r = llamar("POST", "/historian/motor_cambios/tendencia",
                  {"tags": [BIT], "desde": desde, "hasta": hasta, "puntos": 500})
    texto = json.dumps(r)
    serie = ((r.get("series") or [{}])[0] if s == 200 and isinstance(r, dict) else {})
    v = [x for x in (serie.get("v") or []) if x is not None]
    ck("la tendencia del histórico devuelve el bool como 0 y 1, listo para dibujar",
       {0.0, 1.0} <= {float(x) for x in v} <= {0.0, 1.0}, (s, texto[:300]))

    # ── 4. Flujo grande y vistas que abren y cierran ───────────────────
    titulo(f"4 · {a.vistas} vistas abren y cierran con el PLC moviendo {a.actividad} "
           "valores cada medio segundo")
    antes = vista.recibidos
    seguidas: List[float] = []
    for _ in range(a.vistas):
        abrir_y_cerrar(num, seguidas)
    ck(f"{a.vistas} seguidas: todas reciben las {num} variables",
       len(seguidas) == a.vistas and min(seguidas) > 0,
       f"peor {max(seguidas):.2f} s, media {sum(seguidas) / len(seguidas):.2f} s")
    ck("la más lenta tarda menos de 8 s", 0 < max(seguidas) < 8.0, f"{max(seguidas):.2f} s")
    juntas: List[float] = []
    hilos = [threading.Thread(target=abrir_y_cerrar, args=(num, juntas))
             for _ in range(a.vistas)]
    t0 = time.monotonic()
    for h_ in hilos:
        h_.start()
    lat: List[float] = []
    while any(h_.is_alive() for h_ in hilos) and time.monotonic() - t0 < 120:
        t = time.monotonic()
        salud(plc)
        lat.append(time.monotonic() - t)
        time.sleep(0.2)
    for h_ in hilos:
        h_.join(timeout=60)
    ck(f"{a.vistas} a la vez: todas reciben las {num} variables",
       len(juntas) == a.vistas and min(juntas) > 0,
       f"{sum(1 for x in juntas if x > 0)} de {a.vistas}, peor {max(juntas or [0]):.2f} s")
    ck("con todas entrando a la vez, /health contesta en menos de 3 s",
       bool(lat) and max(lat) < 3.0, f"peor {max(lat or [0]) * 1000:.0f} ms")
    time.sleep(3)
    ck("la vista que seguía abierta no se cayó y sigue recibiendo datos",
       not vista.cerrada and vista.recibidos > antes,
       f"{vista.recibidos - antes} mensajes entre tanto")
    ck("el servidor sigue en pie y el PLC en línea",
       _api is not None and _api.poll() is None and salud(plc).get("fase") == "en_linea")
    g = grupo_remoto("motor")
    ck("el histórico no perdió el paso (sin errores ni cola creciendo)",
       not g.get("ultimo_error") and int(g.get("en_buffer", 0)) < 5000,
       (g.get("ultimo_error"), g.get("en_buffer")))

    # ── 5. Cerrar y abrir el programa ──────────────────────────────────
    titulo(f"5 · Cerrar y abrir el programa {a.ciclos} veces (la última, de golpe)")
    for i in range(a.ciclos):
        de_golpe = i == a.ciclos - 1
        antes_filas = len(filas("motor", VEL, 10000))
        t_cierre = parar_api(de_golpe)
        if not de_golpe:
            ck(f"cierre {i + 1}: el servidor se para solo en menos de 20 s",
               t_cierre < 20, f"{t_cierre:.1f} s")
        t_arr = lanzar_api()
        t0 = time.monotonic()
        h = esperar(lambda: (lambda x: x if x.get("fase") == "en_linea"
                             and x.get("num_tags", 0) >= n else None)(salud(plc)),
                    180, 0.3) or {}
        t_linea = time.monotonic() - t0
        arr = h.get("arranque") or {}
        ck(f"arranque {i + 1}{' (tras matarlo)' if de_golpe else ''}: el PLC vuelve solo "
           "a «en línea» con todas sus variables",
           h.get("fase") == "en_linea",
           f"servidor {t_arr:.1f} s + PLC {t_linea:.1f} s · preparando "
           f"{arr.get('preparando_s')} s")
        ck(f"arranque {i + 1}: sin quedarse en «preparando…»",
           0 <= float(arr.get("preparando_s", 99)) < 6.0, f"{arr.get('preparando_s')} s")
        ck(f"arranque {i + 1}: el histórico sigue guardando el tag mal escrito",
           bool(esperar(lambda: len(filas("motor", VEL, 10000)) > antes_filas, 40, 1.0)),
           f"{antes_filas} filas antes")
    v2 = Vista()
    ck("tras el último arranque una vista nueva recibe todas las variables",
       v2.espera(lambda m: m.get("type") == "snapshot" and m.get("num", 0) >= n, 30)
       is not None)
    g = grupo_remoto("motor")
    ck("y el grupo sigue sabiendo cuáles estaban escritos distinto",
       len(g.get("tags_corregidos") or []) == 3 and g.get("num_sin_publicar") == 1,
       (g.get("tags_corregidos"), g.get("num_sin_publicar")))
    errores = [x for x in cola(TMP / "api.log", 200000).splitlines()
               if "Traceback" in x or "Task exception was never retrieved" in x]
    ck("el registro del servidor no tiene ni una excepción sin atender",
       not errores, errores[:3])


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--tags", type=int, default=8319)
    p.add_argument("--actividad", type=int, default=400,
                   help="valores que el PLC cambia cada medio segundo")
    p.add_argument("--vistas", type=int, default=25)
    p.add_argument("--ciclos", type=int, default=3)
    a = p.parse_args()
    try:
        pruebas(a)
    finally:
        for proc in (_api, _sim):
            if proc is None:
                continue
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        motor.borrar_bases_sync()
    if _fallos:
        print(f"\n{_fallos} comprobación(es) fallaron.")
        print("\n── registro del servidor ──\n" + cola(TMP / "api.log", 8000))
        print("\n── registro del PLC simulado ──\n" + cola(TMP / "sim.log", 2000))
        return 1
    print("\nTodo bien.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
