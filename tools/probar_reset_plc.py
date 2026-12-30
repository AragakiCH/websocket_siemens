# -*- coding: utf-8 -*-
"""
probar_reset_plc.py
===================
El «Reset al reconocer» de las alarmas, de punta a punta: el servidor de
verdad, una base SQLite y un PLC simulado por OPC UA. Lo que se mira al final
es SIEMPRE lo que vale el tag EN EL PLC (orden `lee` del simulador), no lo
que el servidor dice que escribió.

QUÉ CUBRE (1.7.0). Hasta la 1.6 reconocer una alarma con tag de reset mandaba
siempre un pulso: 1 y, al cabo de un segundo, 0. Desde la 1.7.0 cada alarma
elige qué se escribe —pulso, poner a 1, poner a 0 o invertir— y, si el tag es
un entero, qué bits se tocan (máscara).

  1. EL CASO DE PLANTA. El reset es el propio tag de la alarma. Con «pulso»
     el 1 que se escribe vuelve a disparar la alarma que se acaba de
     reconocer; con «poner a 0» se baja y no vuelve.
  2. Poner a 1 se queda a 1; invertir da la vuelta, cada vez.
  3. Un tag ENTERO sin máscara: el pulso es 1 y luego 0. (Hasta la 1.6 se
     mandaba un booleano y el PLC lo rechazaba: la alarma no se podía
     reconocer.)
  4. Con máscara solo cambian esos bits, también en el bit de signo, y el
     pulso con máscara sube esos bits y los baja sin pisar lo que el PLC
     cambió entretanto.
  5. Lo que no puede ser no se escribe y la alarma sigue pendiente: una
     máscara en un tag booleano, un tag que no está habilitado para
     escritura.
  6. «Reconocer todas»: tres alarmas que invierten el mismo tag lo invierten
     UNA vez.
  7. Una alarma de antes (el tag a secas en la columna) sigue siendo un
     pulso, y una acción mal escrita no llega a guardarse.

Uso:  python tools/probar_reset_plc.py
Necesita las dependencias de requirements.txt. No toca nada fuera de una
carpeta temporal.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _motor_pruebas as motor  # noqa: E402

# Por debajo de 32768 a propósito: de 32768 a 60999 Linux reparte puertos él
# solo a las conexiones salientes y uno puede coincidir con el del simulador.
P_SIM = 28860            # OPC UA del PLC simulado (el de control es +1)
P_API = 8092
BASE = f"http://127.0.0.1:{P_API}"
TMP = Path(tempfile.mkdtemp(prefix="reset_plc_"))
PULSO_MS = 1000          # el de fábrica

for _k in [k for k in os.environ if k.lower() in (
        "http_proxy", "https_proxy", "all_proxy", "ws_proxy", "wss_proxy")]:
    os.environ.pop(_k)

ENV = {k: v for k, v in os.environ.items() if not k.upper().startswith("PLC_")}
ENV.update(
    PLC_AUTOSTART_PLCS="false", PLC_DISCOVERY_ENABLED="false",
    PLC_AUTH_REQUERIDA="false", PLC_AI_ENABLED="false",
    PLC_DATOS_DIR=str(TMP / "datos"), PLC_MIGRAR_DATOS="false",
    PLC_ALARMAS_PULSO_RESET_MS=str(PULSO_MS),
    PYTHONPATH=os.pathsep.join(
        x for x in (str(RAIZ), os.environ.get("PYTHONPATH", "")) if x),
    PYTHONWARNINGS="ignore", PYTHONIOENCODING="utf-8")

_abre = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_procesos: List[subprocess.Popen] = []
_fallos = 0
_hechas = 0


def ck(desc: str, cond: bool, extra: Any = "") -> bool:
    global _fallos, _hechas
    _hechas += 1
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


def lanzar_sim() -> None:
    reg = TMP / "sim.log"
    p = subprocess.Popen(
        [sys.executable, str(RAIZ / "tools" / "plc_simulado.py"),
         "--puerto", str(P_SIM), "--tags", "40", "--udts", "1",
         "--latencia-ms", "0", "--latencia-item-us", "0",
         "--actividad", "5"],
        stdout=open(reg, "w", encoding="utf-8"), stderr=subprocess.STDOUT,
        cwd=str(TMP), env=ENV)
    _procesos.append(p)
    for _ in range(240):
        if p.poll() is not None:
            raise SystemExit("El PLC simulado no arrancó:\n" + cola(reg))
        if "LISTO" in cola(reg):
            return
        time.sleep(0.25)
    raise SystemExit("El PLC simulado no respondió a tiempo:\n" + cola(reg))


def ctl(orden: str) -> dict:
    """Una orden al puerto de control del simulador."""
    with socket.create_connection(("127.0.0.1", P_SIM + 1), timeout=15) as s:
        s.sendall((orden + "\n").encode())
        datos = b""
        while not datos.endswith(b"\n"):
            trozo = s.recv(65536)
            if not trozo:
                break
            datos += trozo
    return json.loads(datos.decode() or "{}")


def lanzar_api() -> None:
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(P_API),
         "--host", "127.0.0.1", "--log-level", "warning"],
        cwd=str(TMP), env=ENV,
        stdout=open(TMP / "api.log", "w", encoding="utf-8"),
        stderr=subprocess.STDOUT)
    _procesos.append(p)
    for _ in range(160):
        if p.poll() is not None:
            break
        try:
            _abre.open(BASE + "/auth/estado", timeout=2)
            return
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    raise SystemExit("El servidor de pruebas no arranca:\n" + cola(TMP / "api.log"))


def llamar(metodo: str, ruta: str, cuerpo: Any = None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    r = urllib.request.Request(BASE + ruta, data=datos, method=metodo,
                               headers={"Content-Type": "application/json"})
    try:
        with _abre.open(r, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(txt)
        except ValueError:
            return e.code, txt[:400]


def esperar(cond: Callable[[], Any], segundos: float, paso: float = 0.2) -> Any:
    fin = time.monotonic() + segundos
    while True:
        v = cond()
        if v or time.monotonic() >= fin:
            return v
        time.sleep(paso)


def candidatos(plc: str) -> List[dict]:
    s, r = llamar("GET", "/escritura/candidatos?plc_id=" + urllib.parse.quote(plc))
    return (r.get("candidatos") or []) if s == 200 and isinstance(r, dict) else []


def pendientes() -> List[dict]:
    s, r = llamar("GET", "/alarmas/pendientes")
    return (r.get("alarmas") or []) if s == 200 and isinstance(r, dict) else []


def detalle(r: Any) -> str:
    return str(r.get("detail") if isinstance(r, dict) else r)


def u16(v: Any) -> int:
    """El entero tal como se ve en el PLC, bit a bit (Int16 -> 0..65535)."""
    return int(v) & 0xFFFF


# ---------------------------------------------------------------------- #
def pruebas() -> None:
    lanzar_sim()

    # Las variables de la prueba, creadas en el PLC antes de conectar. Un
    # nombre con `/` es un bit; el resto, una palabra (Int16).
    DB = "RESETS"
    BITS = ["falla/a", "falla/b", "falla/c", "falla/d", "falla/e", "falla/f",
            "falla/g", "falla/h", "falla/i", "falla/j", "falla/k", "falla/l",
            "falla/m", "falla/n", "falla/o", "falla/p", "falla/q",
            "marca/uno", "conmuta/x",
            "conmuta/todas", "es/bool", "sin/permiso"]
    PALABRAS = ["palabra", "ordenes", "entero", "juntos"]
    nodo: Dict[str, str] = {}
    for nombre in BITS + PALABRAS:
        nodo[nombre] = ctl(f"nuevo {DB}.{nombre}").get("node_id", "")
    if not ck("las variables de la prueba existen en el PLC simulado",
              all(nodo.values()), nodo):
        return

    def lee(nombre: str) -> Any:
        r = ctl("lee " + nodo[nombre])
        return r.get("valor") if r.get("ok") else f"(no se pudo leer: {r})"

    def pon(nombre: str, valor: Any) -> None:
        ctl(f"pon {nodo[nombre]} {valor}")

    lanzar_api()
    s, r = llamar("POST", "/db/provision", motor.provision(TMP / "resets.db"))
    s2, r2 = llamar("POST", "/db", motor.conexion(TMP / "resets.db", "local"))
    if not ck("base de datos de pruebas", s == 200 and s2 == 200, (s, r, s2, r2)):
        return

    titulo("0 · El PLC simulado, dado de alta como un S7 por OPC UA")
    s, r = llamar("POST", "/plcs", {"host": f"opc.tcp://127.0.0.1:{P_SIM}",
                                    "vendor": "siemens"})
    if not ck("alta del PLC", s == 200 and isinstance(r, dict) and r.get("ok"),
              (s, r)):
        return
    plc = r["plc_id"]

    def tag_de(nombre: str) -> str:
        """El nombre con el que el servidor publica esa variable."""
        fin = f"{DB}.{nombre}"
        for c in candidatos(plc):
            if str(c.get("tag", "")).replace('"', "").endswith(fin):
                return c["tag"]
        return ""

    esperar(lambda: tag_de("entero") and tag_de("sin/permiso"), 90)
    tags = {n: tag_de(n) for n in BITS + PALABRAS}
    if not ck("el servidor descubrió las variables de la prueba",
              all(tags.values()), {n: t for n, t in tags.items() if not t}):
        print(cola(TMP / "api.log"))
        return
    tipos = {c["tag"]: c.get("data_type") for c in candidatos(plc)}
    ck("las palabras son enteros de 16 bits con signo y los demás, booleanos",
       "int16" in str(tipos.get(tags["palabra"], "")).lower()
       and "bool" in str(tipos.get(tags["es/bool"], "")).lower(),
       (tipos.get(tags["palabra"]), tipos.get(tags["es/bool"])))

    def clave(nombre: str) -> str:
        return f"{plc}|{tags[nombre]}"

    # Se habilitan para escritura los tags donde va a escribir un reset.
    # «sin/permiso» se deja fuera a propósito.
    for n in ["falla/a", "falla/b", "marca/uno", "conmuta/x", "conmuta/todas",
              "es/bool"] + PALABRAS:
        s, r = llamar("PUT", "/escritura/permitidos",
                      {"plc_id": plc, "tag": tags[n]})
        if s != 200:
            ck(f"habilitar {n} para escritura", False, (s, r))
            return

    def regla(nombre: str, disparo: str, reset: Optional[str]) -> int:
        cuerpo = {"nombre": nombre, "texto": nombre, "clase": "Error",
                  "tag": clave(disparo), "comparador": "bit",
                  "bit_disparo": 0, "activo": 1}
        if reset is not None:
            cuerpo["tag_reconocimiento"] = reset
        s, r = llamar("POST", "/crud/alarmas_def", cuerpo)
        if not (s == 200 and isinstance(r, dict) and r.get("id") is not None):
            raise RuntimeError(f"no se pudo crear la regla «{nombre}»: {s} {r}")
        return int(r["id"])

    def recargar() -> None:
        s, r = llamar("POST", "/alarmas/recargar")
        if s != 200:
            raise RuntimeError(f"no se pudieron recargar las reglas: {s} {r}")

    def evento_de(rid: int, salvo: Optional[set] = None) -> Optional[int]:
        """El evento pendiente de esa regla (que no sea uno ya visto)."""
        for a in pendientes():
            if int(a.get("alarma_def_id") or 0) == rid and (
                    not salvo or int(a["id"]) not in salvo):
                return int(a["id"])
        return None

    def disparar(rid: int, disparo: str) -> Optional[int]:
        pon(disparo, 1)
        return esperar(lambda: evento_de(rid), 20)

    def reconocer(ev: Optional[int]):
        return llamar("POST", f"/alarmas/{ev}/reconocer")

    def sigue_pendiente(ev: Optional[int]) -> bool:
        return any(int(a["id"]) == ev for a in pendientes())

    # ── 7 (primero, porque no necesita PLC) ────────────────────────────
    titulo("1 · Lo que se guarda")
    s, r = llamar("POST", "/crud/alarmas_def", {
        "nombre": "Mal", "texto": "Mal", "clase": "Error",
        "tag": clave("falla/o"), "comparador": "bit", "bit_disparo": 0,
        "activo": 1, "tag_reconocimiento": clave("marca/uno") + "|accion=borrar"})
    ck("una acción que no existe no se guarda (400)", s == 400, (s, detalle(r)[:90]))
    s, r = llamar("POST", "/crud/alarmas_def", {
        "nombre": "Mal", "texto": "Mal", "clase": "Error",
        "tag": clave("falla/o"), "comparador": "bit", "bit_disparo": 0,
        "activo": 1, "tag_reconocimiento": clave("palabra") + "|mascara=0"})
    ck("una máscara sin ningún bit no se guarda (400)", s == 400,
       (s, detalle(r)[:90]))

    # ── 1. El caso de planta ───────────────────────────────────────────
    titulo("2 · El reset es el propio tag de la alarma (lo que pasó en planta)")
    # Con PULSO, que es lo que había: se fuerza el tag, salta la alarma, el
    # tag vuelve a 0 y alguien la reconoce. El pulso escribe un 1 en el
    # mismo tag... y la alarma salta otra vez.
    r_pulso = regla("Propio tag, con pulso", "falla/a", clave("falla/a"))
    r_cero = regla("Propio tag, poner a 0", "falla/b",
                   clave("falla/b") + "|accion=poner_0")
    recargar()
    ev = disparar(r_pulso, "falla/a")
    ck("al forzar el tag salta la alarma", ev is not None)
    pon("falla/a", 0)
    time.sleep(1.5)
    s, r = reconocer(ev)
    ck("se reconoce, y la respuesta dice que mandó un pulso",
       s == 200 and (r.get("reset") or {}).get("accion") == "pulso"
       and (r.get("reset") or {}).get("pulso_ms") == PULSO_MS, (s, r))
    otra = esperar(lambda: evento_de(r_pulso, {ev}), 8)
    ck("con «pulso» la MISMA alarma vuelve a aparecer: el 1 del pulso la dispara",
       otra is not None, otra)
    time.sleep(PULSO_MS / 1000 + 1.0)
    ck("...y el pulso acaba dejando el tag a 0", lee("falla/a") is False,
       lee("falla/a"))

    # Con PONER A 0: la alarma sigue forzada, se reconoce, y el tag baja.
    ev = disparar(r_cero, "falla/b")
    ck("la segunda alarma salta igual", ev is not None)
    s, r = reconocer(ev)
    ck("se reconoce, y la respuesta dice «poner a 0» (sin pulso)",
       s == 200 and r.get("reset") == {"tag": clave("falla/b"),
                                       "accion": "poner_0"}, (s, r))
    ck("...el tag queda a 0 en el PLC", lee("falla/b") is False, lee("falla/b"))
    time.sleep(PULSO_MS / 1000 + 1.5)
    ck("...y la alarma NO vuelve a aparecer",
       evento_de(r_cero) is None and lee("falla/b") is False,
       (evento_de(r_cero), lee("falla/b")))

    # ── 2. Poner a 1 e invertir ────────────────────────────────────────
    titulo("3 · Poner a 1 e invertir")
    r_uno = regla("Deja una marca", "falla/c", clave("marca/uno") + "|accion=poner_1")
    r_inv1 = regla("Conmuta 1", "falla/d", clave("conmuta/x") + "|accion=invertir")
    r_inv2 = regla("Conmuta 2", "falla/e", clave("conmuta/x") + "|accion=invertir")
    recargar()
    s, r = reconocer(disparar(r_uno, "falla/c"))
    time.sleep(PULSO_MS / 1000 + 1.0)
    ck("«poner a 1» deja el tag a 1, y ahí se queda",
       s == 200 and lee("marca/uno") is True, (s, r, lee("marca/uno")))
    s, r = reconocer(disparar(r_inv1, "falla/d"))
    ck("«invertir» sobre un 0 lo deja a 1",
       s == 200 and lee("conmuta/x") is True, (s, r, lee("conmuta/x")))
    s, r = reconocer(disparar(r_inv2, "falla/e"))
    ck("...y otra alarma que lo invierte lo deja a 0",
       s == 200 and lee("conmuta/x") is False, (s, r, lee("conmuta/x")))

    # ── 3. Un entero, sin máscara ──────────────────────────────────────
    titulo("4 · Un tag entero sin máscara")
    r_ent = regla("Reset en un entero", "falla/f", clave("entero"))
    recargar()
    s, r = reconocer(disparar(r_ent, "falla/f"))
    ck("una alarma de antes (el tag a secas) manda un pulso, y en un entero SALE",
       s == 200 and (r.get("reset") or {}).get("accion") == "pulso",
       (s, detalle(r)[:120]))
    ck("...el entero vale 1 durante el pulso", lee("entero") == 1, lee("entero"))
    time.sleep(PULSO_MS / 1000 + 1.0)
    ck("...y 0 al acabar", lee("entero") == 0, lee("entero"))

    # ── 4. Máscara ─────────────────────────────────────────────────────
    titulo("5 · Máscara de bits en un entero")
    pon("palabra", 0x0F0F)
    r_m1 = regla("Bit 15 a 1", "falla/g",
                 clave("palabra") + "|accion=poner_1|mascara=0x8000")
    r_m2 = regla("Bits 0 a 3 a 0", "falla/h",
                 clave("palabra") + "|accion=poner_0|mascara=0x000F")
    r_m3 = regla("Bits 4 a 11 al revés", "falla/i",
                 clave("palabra") + "|accion=invertir|mascara=0x0FF0")
    r_m4 = regla("Pulso en bits 0 y 2", "falla/j",
                 clave("ordenes") + "|mascara=0x0005")
    recargar()
    s, r = reconocer(disparar(r_m1, "falla/g"))
    ck("«poner a 1» con máscara enciende solo ese bit (el de signo incluido)",
       s == 200 and u16(lee("palabra")) == 0x8F0F,
       (s, detalle(r)[:100], hex(u16(lee("palabra")))))
    ck("...y la respuesta trae la máscara",
       (r.get("reset") or {}).get("mascara") == "0x8000", r)
    s, r = reconocer(disparar(r_m2, "falla/h"))
    ck("«poner a 0» con máscara apaga solo esos bits",
       s == 200 and u16(lee("palabra")) == 0x8F00,
       (s, detalle(r)[:100], hex(u16(lee("palabra")))))
    s, r = reconocer(disparar(r_m3, "falla/i"))
    ck("«invertir» con máscara da la vuelta solo a esos bits",
       s == 200 and u16(lee("palabra")) == 0x80F0,
       (s, detalle(r)[:100], hex(u16(lee("palabra")))))

    pon("ordenes", 0x00F0)
    s, r = reconocer(disparar(r_m4, "falla/j"))
    ck("un pulso con máscara sube solo esos bits",
       s == 200 and u16(lee("ordenes")) == 0x00F5,
       (s, detalle(r)[:100], hex(u16(lee("ordenes")))))
    pon("ordenes", 0x01F5)         # el programa del PLC mueve OTRO bit
    time.sleep(PULSO_MS / 1000 + 1.0)
    ck("...y al acabar los baja sin pisar el bit que cambió el PLC",
       u16(lee("ordenes")) == 0x01F0, hex(u16(lee("ordenes"))))

    # Dos personas reconocen A LA VEZ dos alarmas que tocan bits distintos
    # de la misma palabra. Cada reset lee la palabra, cambia su bit y la
    # escribe: si los dos leyeran antes de que ninguno escribiera, el
    # segundo borraría el bit del primero. El servidor los manda de uno en
    # uno por tag.
    r_j1 = regla("Bit 0 de la palabra compartida", "falla/p",
                 clave("juntos") + "|accion=poner_1|mascara=0x0001")
    r_j2 = regla("Bit 8 de la palabra compartida", "falla/q",
                 clave("juntos") + "|accion=poner_1|mascara=0x0100")
    recargar()
    pon("juntos", 0)
    ev_j1 = disparar(r_j1, "falla/p")
    ev_j2 = disparar(r_j2, "falla/q")
    vueltas: Dict[int, Any] = {}

    def _reconoce(i: int, ev: Optional[int]) -> None:
        try:
            vueltas[i] = reconocer(ev)
        except Exception as exc:  # noqa: BLE001
            vueltas[i] = (0, repr(exc))

    hilos = [threading.Thread(target=_reconoce, args=(i, ev))
             for i, ev in enumerate((ev_j1, ev_j2))]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(30)
    ck("dos resets a la vez sobre bits distintos de la misma palabra: "
       "quedan los dos",
       all(vueltas.get(i, (0,))[0] == 200 for i in (0, 1))
       and u16(lee("juntos")) == 0x0101,
       ({i: (v[0], detalle(v[1])[:80]) for i, v in vueltas.items()},
        hex(u16(lee("juntos")))))

    # ── 5. Lo que no puede ser ─────────────────────────────────────────
    titulo("6 · Lo que no se puede mandar no se escribe, y la alarma sigue pendiente")
    r_b = regla("Máscara en un booleano", "falla/k",
                clave("es/bool") + "|accion=poner_1|mascara=0x0001")
    r_p = regla("Tag sin habilitar", "falla/l",
                clave("sin/permiso") + "|accion=poner_1")
    recargar()
    ev_b = disparar(r_b, "falla/k")
    s, r = reconocer(ev_b)
    ck("una máscara en un tag booleano se rechaza (409) y dice por qué",
       s == 409 and "máscara" in detalle(r), (s, detalle(r)[:140]))
    ck("...no se escribió nada y la alarma sigue pendiente",
       lee("es/bool") is False and sigue_pendiente(ev_b), lee("es/bool"))
    ev_p = disparar(r_p, "falla/l")
    s, r = reconocer(ev_p)
    ck("un tag que no está habilitado para escritura se rechaza (409)",
       s == 409, (s, detalle(r)[:140]))
    ck("...no se escribió nada y la alarma sigue pendiente",
       lee("sin/permiso") is False and sigue_pendiente(ev_p), lee("sin/permiso"))

    # ── 6. Reconocer todas ─────────────────────────────────────────────
    titulo("7 · «Reconocer todas»")
    ids = [regla(f"Invierte {n}", f"falla/{n}",
                 clave("conmuta/todas") + "|accion=invertir")
           for n in ("m", "n", "o")]
    recargar()
    evs = [disparar(rid, f"falla/{n}") for rid, n in zip(ids, ("m", "n", "o"))]
    ck("saltan las tres", all(e is not None for e in evs), evs)
    s, r = llamar("POST", "/alarmas/reconocer-todas")
    ck("tres alarmas que invierten el mismo tag lo invierten UNA vez",
       s == 200 and lee("conmuta/todas") is True, (s, r, lee("conmuta/todas")))
    ck("...las tres quedan reconocidas, y las dos que no se pueden mandar, "
       "pendientes con su motivo",
       s == 200 and not any(sigue_pendiente(e) for e in evs)
       and sigue_pendiente(ev_b) and sigue_pendiente(ev_p)
       and r.get("sin_reconocer") == 2 and len(r.get("motivos") or []) == 2,
       r)

    print(f"\n{_hechas - _fallos} de {_hechas} comprobaciones bien.")


def main() -> int:
    try:
        pruebas()
    finally:
        for p in _procesos:
            try:
                p.terminate()
                p.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass
        try:
            motor.borrar_bases_sync()
        except Exception:  # noqa: BLE001
            pass
    if _fallos:
        print(f"\n{_fallos} comprobación(es) fallaron.")
        print("\n── registro del servidor ──\n" + cola(TMP / "api.log", 6000))
        print("\n── registro del PLC simulado ──\n" + cola(TMP / "sim.log", 2000))
        return 1
    print("\nTodo bien.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
