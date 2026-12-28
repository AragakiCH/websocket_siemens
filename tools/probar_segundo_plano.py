# -*- coding: utf-8 -*-
"""
probar_segundo_plano.py
=======================
Prueba, en un Windows de verdad, que Psi Core sigue en segundo plano al
cerrar su ventana y que arranca escondido (desktop/segundo_plano.py).

    python tools/probar_segundo_plano.py                 el código fuente
    python tools/probar_segundo_plano.py --exe RUTA      un PsiCore.exe ya
                                                         empaquetado

QUÉ HACE
--------
Arranca el programa de verdad —con su ventana de WebView2— y lo maneja
desde fuera como lo haría una persona o el propio Windows:

  VISOR, contra un servidor de mentira que monta la propia prueba:
    · abre su ventana, carga la página y pone el icono junto al reloj
    · la X esconde la ventana y el programa sigue vivo
    · abrirlo otra vez no arranca otra copia: enseña la ventana de la que hay
    · con el runtime en pantalla pregunta antes de esconderse (y Cancelar
      la deja abierta)
    · `--salir` lo apaga
    · `--segundo-plano` arranca escondido y aun así carga la página
    · un cierre de Windows («Finalizar tarea») cierra de verdad, sin preguntar
    · el Restart Manager (lo que usa el instalador al actualizar) lo cierra
      aunque esté escondido
    · un visor que arranca sin servidor entra solo cuando el servidor aparece
    · queda apuntado en el arranque de Windows con `--segundo-plano`

  SERVIDOR (solo con --exe, que es donde está el backend empaquetado):
    · arranca escondido y el backend contesta en /health
    · al cerrar la ventana el backend SIGUE contestando
    · `--salir` lo apaga y el backend deja de contestar

QUÉ NO PRUEBA
-------------
Que el icono se VEA en la barra (no hay forma de mirarla desde fuera: se
comprueba que el programa lo puso sin error), el menú del icono con el
ratón, un reinicio real del equipo, ni nada con un PLC.

OJO: toca el arranque de Windows del usuario (clave Run, valor PsiCore) y
al terminar lo deja como estaba. Pensada para la máquina de GitHub.
"""
from __future__ import annotations

import argparse
import ctypes
import http.server
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

if os.name != "nt":
    print("Esta prueba solo corre en Windows.")
    sys.exit(0)

import winreg
from ctypes import wintypes

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLAVE_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NOMBRE_RUN = "PsiCore"

WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_SYSCOMMAND = 0x0112
SC_CLOSE = 0xF060
IDOK, IDCANCEL = 1, 2

fallos = []
BASE = []            # la orden que arranca el programa
EMPAQUETADO = False
SALIDAS = []         # ficheros con lo que imprime cada copia
REGISTRO = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                        "PsiCore", "datos", "registro", "psi_core.log")
REGISTRO_DESDE = 0


def ok(texto: str) -> None:
    print(f"  OK     {texto}", flush=True)


def falla(texto: str) -> None:
    print(f"  FALLA  {texto}", flush=True)
    fallos.append(texto)


def comprobar(condicion, texto: str, detalle: str = "") -> bool:
    if condicion:
        ok(texto)
    else:
        falla(texto + (f" — {detalle}" if detalle else ""))
    return bool(condicion)


def esperar(condicion, segundos: float, paso: float = 0.25):
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        valor = condicion()
        if valor:
            return valor
        time.sleep(paso)
    return condicion()


# ---------------------------------------------------------------------- #
# Ventanas de Windows, desde fuera
# ---------------------------------------------------------------------- #
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ENUMERAR = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [ENUMERAR, wintypes.LPARAM]
user32.EnumChildWindows.argtypes = [wintypes.HWND, ENUMERAR, wintypes.LPARAM]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                            ctypes.POINTER(wintypes.DWORD)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                wintypes.LPARAM]
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND


def _texto(hwnd) -> str:
    b = ctypes.create_unicode_buffer(1024)
    user32.GetWindowTextW(hwnd, b, 1024)
    return b.value


def _clase(hwnd) -> str:
    b = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, b, 256)
    return b.value


def ventanas(pid: int):
    """Las ventanas de primer nivel de un proceso."""
    lista = []

    def cada(hwnd, _):
        dueno = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(dueno))
        if dueno.value == pid:
            lista.append({"hwnd": hwnd, "visible": bool(user32.IsWindowVisible(hwnd)),
                          "titulo": _texto(hwnd), "clase": _clase(hwnd)})
        return True

    user32.EnumWindows(ENUMERAR(cada), 0)
    return lista


# Lo que tarda una persona, como poco, entre ver la ventana y pulsar algo.
PAUSA_HUMANA = 1.5


def ventana_principal(pid: int):
    for v in ventanas(pid):
        if v["titulo"].startswith("Psi Core") and v["clase"] != "#32770":
            return v
    return None


def a_la_vista(pid: int) -> bool:
    v = ventana_principal(pid)
    return bool(v and v["visible"])


def escondida(pid: int) -> bool:
    v = ventana_principal(pid)
    return bool(v and not v["visible"])


def pregunta(pid: int):
    """El cuadro de «¿Seguro…?» de ese proceso, con su texto, o None."""
    for v in ventanas(pid):
        if v["clase"] == "#32770" and v["visible"]:
            trozos = []

            def cada(hwnd, _):
                t = _texto(hwnd)
                if t:
                    trozos.append(t)
                return True

            user32.EnumChildWindows(v["hwnd"], ENUMERAR(cada), 0)
            v["texto"] = " | ".join(trozos)
            return v
    return None


class _HiloGui(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT)]


user32.IsWindowEnabled.argtypes = [wintypes.HWND]
user32.IsHungAppWindow.argtypes = [wintypes.HWND]
user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_HiloGui)]
user32.GetForegroundWindow.restype = wintypes.HWND


def estado_ventana(hwnd) -> dict:
    """Cómo está una ventana ahora mismo, para entender una X que no hace nada."""
    hilo = user32.GetWindowThreadProcessId(hwnd, None)
    gui = _HiloGui()
    gui.cbSize = ctypes.sizeof(_HiloGui)
    hay = bool(hilo and user32.GetGUIThreadInfo(hilo, ctypes.byref(gui)))
    return {
        "hwnd": hwnd,
        "existe": bool(hilo),
        "visible": bool(user32.IsWindowVisible(hwnd)),
        "habilitada": bool(user32.IsWindowEnabled(hwnd)),
        "colgada": bool(user32.IsHungAppWindow(hwnd)),
        "delante": user32.GetForegroundWindow() == hwnd,
        "hilo_flags": hex(gui.flags) if hay else "?",
        "captura": gui.hwndCapture if hay else None,
        "menu": gui.hwndMenuOwner if hay else None,
    }


ULTIMA_X: dict = {}


def pulsar_x(pid: int) -> bool:
    """Lo mismo que hace la X de la ventana (o Alt+F4)."""
    v = ventana_principal(pid)
    ULTIMA_X.clear()
    if not v:
        ULTIMA_X["sin_ventana"] = True
        return False
    ULTIMA_X["antes"] = estado_ventana(v["hwnd"])
    ctypes.set_last_error(0)
    hecho = bool(user32.PostMessageW(v["hwnd"], WM_SYSCOMMAND, SC_CLOSE, 0))
    ULTIMA_X["enviado"] = hecho
    ULTIMA_X["error"] = ctypes.get_last_error()
    return hecho


def contar_x_perdida(pid: int, donde: str) -> dict:
    """
    Una X que ni escondió la ventana ni preguntó: lo apunta todo y prueba
    una segunda vez, para saber si la ventana atiende o no.
    """
    v = ventana_principal(pid)
    dato = {"donde": donde, "primera": dict(ULTIMA_X),
            "ahora": estado_ventana(v["hwnd"]) if v else None,
            "pregunta": bool(pregunta(pid))}
    time.sleep(1.0)
    pulsar_x(pid)
    dato["la_segunda_la_escondio"] = bool(esperar(lambda: escondida(pid), 8))
    dato["segunda"] = dict(ULTIMA_X)
    print(f"    X PERDIDA: {dato}", flush=True)
    return dato


# ---------------------------------------------------------------------- #
# El programa
# ---------------------------------------------------------------------- #
def lanzar(args):
    """Arranca una copia y la deja en marcha."""
    salida = tempfile.NamedTemporaryFile(prefix="psicore_", suffix=".txt",
                                         delete=False)
    SALIDAS.append(salida.name)
    entorno = dict(os.environ)
    entorno["PYTHONIOENCODING"] = "utf-8"
    entorno["PYTHONUNBUFFERED"] = "1"
    entorno["PSI_DEPURAR_CIERRE"] = "1"     # que diga cada cierre que le llega
    if not EMPAQUETADO:
        # El código fuente no se apunta solo en el arranque de Windows; aquí
        # se le obliga, para probar esa parte también.
        entorno["PSI_INICIO_CON_WINDOWS"] = "1"
    p = subprocess.Popen(BASE + list(args), stdout=salida, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, cwd=RAIZ, env=entorno)
    p._salida = salida
    return p


def ejecutar(args, segundos: float = 60.0):
    """Arranca una copia y espera a que termine. Devuelve su código o None."""
    p = lanzar(args)
    try:
        return p.wait(timeout=segundos)
    except subprocess.TimeoutExpired:
        p.kill()
        return None


def todo_lo_dicho() -> str:
    """Lo que han impreso las copias (y el registro, en el empaquetado)."""
    partes = []
    for ruta in SALIDAS:
        try:
            with open(ruta, "r", encoding="utf-8", errors="replace") as f:
                partes.append(f.read())
        except OSError:
            pass
    try:
        with open(REGISTRO, "r", encoding="utf-8", errors="replace") as f:
            f.seek(REGISTRO_DESDE)
            partes.append(f.read())
    except OSError:
        pass
    return "\n".join(partes)


def veces_dicho(frase: str) -> int:
    return todo_lo_dicho().count(frase)


def rematar(p) -> None:
    if p is not None and p.poll() is None:
        p.kill()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


def valor_run() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLAVE_RUN) as k:
            return str(winreg.QueryValueEx(k, NOMBRE_RUN)[0])
    except OSError:
        return ""


def poner_run(valor: str) -> None:
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, CLAVE_RUN, 0,
                            winreg.KEY_SET_VALUE) as k:
        if valor:
            winreg.SetValueEx(k, NOMBRE_RUN, 0, winreg.REG_SZ, valor)
        else:
            try:
                winreg.DeleteValue(k, NOMBRE_RUN)
            except FileNotFoundError:
                pass


def puerto_libre() -> int:
    # Por debajo de 32768: fuera del rango que el sistema reparte solo.
    for puerto in range(28700, 28790):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", puerto))
                return puerto
            except OSError:
                continue
    raise RuntimeError("sin puerto libre")


# ---------------------------------------------------------------------- #
# Un servidor de mentira para el visor
# ---------------------------------------------------------------------- #
PAGINA = """<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">
<title>Servidor de prueba</title></head><body style="font-family:sans-serif">
<h1>Servidor de prueba del segundo plano</h1><p id="e">esperando</p>
<script>
// La prueba deja una orden en /orden y la página la cumple: es la forma de
// pedirle a la VENTANA lo mismo que le pide el runtime de Psi Core.
let hecha = "";
async function mirar() {
  try {
    const r = await fetch("/orden", {cache: "no-store"});
    const orden = (await r.text()).trim();
    if (orden && orden !== hecha && window.pywebview && window.pywebview.api) {
      const que = orden.split(":")[0];
      const queda = await window.pywebview.api.confirmar_cierre(que === "confirmar");
      hecha = orden;
      document.getElementById("e").textContent = orden + " -> " + queda;
      await fetch("/hecho?orden=" + encodeURIComponent(orden) + "&queda=" + queda,
                  {cache: "no-store"});
    }
  } catch (e) {}
  setTimeout(mirar, 300);
}
mirar();
</script></body></html>"""


class Falso:
    """Servidor HTTP mínimo: sirve la página y lleva la cuenta."""

    def __init__(self, puerto: int) -> None:
        self.puerto = puerto
        self.cargas = 0
        self.orden = ""
        self.hechas = []
        yo = self

        class Manejador(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: ANN002
                pass

            def do_GET(self):  # noqa: N802
                ruta = self.path.split("?")[0]
                if ruta == "/orden":
                    cuerpo = yo.orden.encode("utf-8")
                    tipo = "text/plain; charset=utf-8"
                elif ruta == "/hecho":
                    yo.hechas.append(self.path)
                    cuerpo, tipo = b"ok", "text/plain"
                elif ruta == "/":
                    yo.cargas += 1
                    cuerpo = PAGINA.encode("utf-8")
                    tipo = "text/html; charset=utf-8"
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", tipo)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(cuerpo)))
                self.end_headers()
                self.wfile.write(cuerpo)

        self._http = http.server.ThreadingHTTPServer(("127.0.0.1", puerto), Manejador)
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def ordenar(self, que: str, segundos: float = 40.0) -> bool:
        """Deja una orden y espera a que la página diga que la cumplió."""
        self.orden = f"{que}:{time.monotonic():.3f}"
        marca = urllib.request.quote(self.orden, safe="")
        return bool(esperar(lambda: any(marca in h or self.orden in h
                                        for h in self.hechas), segundos))

    def cerrar(self) -> None:
        self._http.shutdown()
        self._http.server_close()


# ---------------------------------------------------------------------- #
# Restart Manager: lo que usa el instalador para cerrar el programa
# ---------------------------------------------------------------------- #
def cerrar_con_restart_manager(pid: int):
    """Devuelve (código de RmShutdown, tipo de aplicación que vio RM)."""
    class UNICO(ctypes.Structure):
        _fields_ = [("dwProcessId", wintypes.DWORD),
                    ("ProcessStartTime", wintypes.FILETIME)]

    class INFO(ctypes.Structure):
        _fields_ = [("Process", UNICO),
                    ("strAppName", wintypes.WCHAR * 256),
                    ("strServiceShortName", wintypes.WCHAR * 64),
                    ("ApplicationType", ctypes.c_int),
                    ("AppStatus", wintypes.ULONG),
                    ("TSSessionId", wintypes.DWORD),
                    ("bRestartable", wintypes.BOOL)]

    rm = ctypes.WinDLL("rstrtmgr")
    rm.RmStartSession.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                                  wintypes.LPWSTR]
    rm.RmRegisterResources.argtypes = [wintypes.DWORD, wintypes.UINT, ctypes.c_void_p,
                                       wintypes.UINT, ctypes.POINTER(UNICO),
                                       wintypes.UINT, ctypes.c_void_p]
    rm.RmGetList.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.UINT),
                             ctypes.POINTER(wintypes.UINT), ctypes.POINTER(INFO),
                             ctypes.POINTER(wintypes.DWORD)]
    rm.RmShutdown.argtypes = [wintypes.DWORD, wintypes.ULONG, ctypes.c_void_p]
    rm.RmEndSession.argtypes = [wintypes.DWORD]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [
        ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    proceso = kernel32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
    if not proceso:
        return -1, "no se pudo abrir el proceso"
    tiempos = [wintypes.FILETIME() for _ in range(4)]
    kernel32.GetProcessTimes(proceso, *[ctypes.byref(t) for t in tiempos])
    kernel32.CloseHandle(proceso)

    sesion = wintypes.DWORD()
    clave = ctypes.create_unicode_buffer(64)
    r = rm.RmStartSession(ctypes.byref(sesion), 0, clave)
    if r != 0:
        return r, "RmStartSession"
    try:
        unico = UNICO(pid, tiempos[0])
        r = rm.RmRegisterResources(sesion, 0, None, 1, ctypes.byref(unico), 0, None)
        if r != 0:
            return r, "RmRegisterResources"
        hacen_falta, hay = wintypes.UINT(0), wintypes.UINT(8)
        lista = (INFO * 8)()
        motivos = wintypes.DWORD()
        rm.RmGetList(sesion, ctypes.byref(hacen_falta), ctypes.byref(hay), lista,
                     ctypes.byref(motivos))
        tipos = {0: "desconocido", 1: "con ventana principal", 2: "con otra ventana",
                 3: "servicio", 4: "explorador", 5: "consola", 1000: "crítico"}
        visto = ", ".join(tipos.get(lista[i].ApplicationType, "?")
                          for i in range(hay.value)) or "ninguna aplicación"
        return rm.RmShutdown(sesion, 0, None), visto
    finally:
        rm.RmEndSession(sesion)


# ---------------------------------------------------------------------- #
# Las pruebas
# ---------------------------------------------------------------------- #
def volcar(p, motivo: str) -> None:
    print(f"    ({motivo}) ventanas del proceso:", flush=True)
    if p is not None:
        for v in ventanas(p.pid):
            print(f"      {v}", flush=True)
    print("    lo último que dijo el programa:", flush=True)
    for linea in todo_lo_dicho().splitlines()[-25:]:
        print(f"      {linea}", flush=True)


def probar_visor() -> None:
    puerto = puerto_libre()
    falso = Falso(puerto)
    destino = f"127.0.0.1:{puerto}"
    args = ["--visor", destino]
    p = p2 = p3 = p4 = None
    try:
        print(f"\n1. VISOR: abrir, cerrar la ventana y volver ({destino})", flush=True)
        poner_run("")
        p = lanzar(args)
        if not comprobar(esperar(lambda: a_la_vista(p.pid), 120),
                         "abre su ventana"):
            volcar(p, "no abrió")
            return
        comprobar(esperar(lambda: falso.cargas >= 1, 60),
                  "la ventana carga la página del servidor")
        comprobar(esperar(lambda: veces_dicho("Icono puesto junto al reloj") >= 1, 40),
                  "pone el icono junto al reloj (sin error)")
        apuntado = esperar(valor_run, 10)
        comprobar("--segundo-plano" in apuntado and "--visor" in apuntado
                  and destino in apuntado,
                  "queda apuntado en el arranque de Windows, escondido y como visor",
                  apuntado or "no hay nada apuntado")
        print(f"         {apuntado}", flush=True)

        time.sleep(PAUSA_HUMANA)
        pulsar_x(p.pid)
        se_escondio = esperar(lambda: escondida(p.pid), 20)
        time.sleep(3)
        if not se_escondio and p.poll() is None:
            contar_x_perdida(p.pid, "sección 1")
        if not comprobar(se_escondio and p.poll() is None,
                         "la X esconde la ventana y el programa sigue en marcha",
                         f"escondida={bool(se_escondio)} código={p.poll()}"):
            volcar(p, "la X")
            return

        codigo = ejecutar(args, 60)
        comprobar(codigo == 0, "abrirlo otra vez no arranca otra copia (sale sola)",
                  f"código {codigo}")
        comprobar(esperar(lambda: a_la_vista(p.pid), 20),
                  "y enseña la ventana de la que ya estaba en marcha")

        print("\n2. VISOR: con el runtime en pantalla, pregunta antes", flush=True)
        if comprobar(falso.ordenar("confirmar"),
                     "la página activa la confirmación de cierre"):
            pulsar_x(p.pid)
            cuadro = esperar(lambda: pregunta(p.pid), 20)
            comprobar(cuadro and "segundo plano" in cuadro.get("texto", ""),
                      "la X pregunta, y avisa de que seguirá en segundo plano",
                      str(cuadro))
            if cuadro:
                user32.PostMessageW(cuadro["hwnd"], WM_COMMAND, IDCANCEL, 0)
                esperar(lambda: not pregunta(p.pid), 10)
                time.sleep(1.5)
                comprobar(a_la_vista(p.pid) and p.poll() is None,
                          "Cancelar deja la ventana abierta")
                pulsar_x(p.pid)
                cuadro = esperar(lambda: pregunta(p.pid), 20)
                if comprobar(cuadro, "la X vuelve a preguntar"):
                    user32.PostMessageW(cuadro["hwnd"], WM_COMMAND, IDOK, 0)
                    comprobar(esperar(lambda: escondida(p.pid), 20)
                              and p.poll() is None,
                              "Aceptar la esconde y el programa sigue en marcha")
        if a_la_vista(p.pid):
            falso.ordenar("libre")
            pulsar_x(p.pid)
            esperar(lambda: escondida(p.pid), 20)

        codigo = ejecutar(args + ["--segundo-plano"], 60)
        time.sleep(3)
        comprobar(codigo == 0 and escondida(p.pid),
                  "el arranque de Windows con una copia ya en marcha no abre nada",
                  f"código {codigo}")

        print("\n3. VISOR: --salir", flush=True)
        codigo = ejecutar(args + ["--salir"], 60)
        try:
            final = p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            final = None
        comprobar(codigo == 0 and final == 0, "--salir apaga la copia en marcha",
                  f"código de --salir {codigo}, de la copia {final}")
        comprobar(ejecutar(args + ["--salir"], 30) == 0,
                  "--salir sin nada en marcha no arranca nada y termina")

        print("\n4. VISOR: arranque escondido (como al iniciar Windows)", flush=True)
        antes = falso.cargas
        falso.orden = ""
        p2 = lanzar(args + ["--segundo-plano"])
        cargo = esperar(lambda: escondida(p2.pid) and falso.cargas > antes, 120)
        # Y se queda escondida: se mira varias veces durante unos segundos.
        asomo = False
        for _ in range(16):
            time.sleep(0.25)
            asomo = asomo or a_la_vista(p2.pid)
        if not comprobar(cargo and not asomo and p2.poll() is None,
                         "arranca sin enseñar la ventana y aun así carga la página",
                         f"cargó={bool(cargo)} asomó={asomo} código={p2.poll()}"):
            volcar(p2, "arranque escondido")
        comprobar(esperar(lambda: veces_dicho("Icono puesto junto al reloj") >= 2, 40),
                  "también escondido pone el icono")
        codigo = ejecutar(args, 60)
        comprobar(codigo == 0 and esperar(lambda: a_la_vista(p2.pid), 20),
                  "abrirlo desde el acceso directo enseña la ventana")

        print("\n5. VISOR: cuando es Windows quien cierra, cierra de verdad", flush=True)
        # Antes, una X: Windows Forms se queda con «lo cerró el usuario»
        # apuntado tras un cierre cancelado, y el siguiente cierre de Windows
        # se tomaría por otra X (la ventana se escondería en vez de cerrarse).
        # Nadie pulsa la X en la misma milésima en que aparece la ventana:
        # hecho así, una vez la pulsación se perdió (la ventana ni se
        # escondió ni preguntó), y no se supo por qué.
        time.sleep(PAUSA_HUMANA)
        antes_x = ventana_principal(p2.pid)
        pulsar_x(p2.pid)
        se_fue = esperar(lambda: escondida(p2.pid), 20)
        if not se_fue:
            print(f"    antes de la X: {antes_x}", flush=True)
            contar_x_perdida(p2.pid, "sección 5")
            volcar(p2, "la X no escondió la ventana")
            se_fue = False
        codigo = ejecutar(args, 60)
        comprobar(se_fue and codigo == 0 and esperar(lambda: a_la_vista(p2.pid), 20),
                  "se cierra con la X y se vuelve a abrir, antes del cierre de Windows",
                  f"escondida={bool(se_fue)} código={codigo}")
        time.sleep(PAUSA_HUMANA)
        confirmada = falso.ordenar("confirmar")
        v = ventana_principal(p2.pid)
        user32.PostMessageW(v["hwnd"], WM_CLOSE, 0, 0)     # «Finalizar tarea»
        try:
            final = p2.wait(timeout=25)
        except subprocess.TimeoutExpired:
            final = None
        if not comprobar(final == 0,
                         "«Finalizar tarea» lo cierra sin preguntar ni esconderse"
                         + ("" if confirmada else " (sin confirmación activa)"),
                         f"código {final}, pregunta {pregunta(p2.pid)}"):
            volcar(p2, "cierre de Windows")
            rematar(p2)

        falso.orden = ""
        p3 = lanzar(args + ["--segundo-plano"])
        if comprobar(esperar(lambda: escondida(p3.pid), 120)
                     and esperar(lambda: veces_dicho("Icono puesto junto al reloj") >= 3, 40),
                     "otra copia escondida, lista para el instalador"):
            r, visto_rm = cerrar_con_restart_manager(p3.pid)
            try:
                final = p3.wait(timeout=30)
            except subprocess.TimeoutExpired:
                final = None
            if not comprobar(r == 0 and final is not None,
                             "el Restart Manager (el instalador) la cierra aunque "
                             "esté escondida",
                             f"RmShutdown={r} ({visto_rm}), código {final}"):
                volcar(p3, "Restart Manager")
            else:
                print(f"         Restart Manager la vio como: {visto_rm}", flush=True)
        rematar(p3)

        print("\n6. VISOR: arranca antes que el servidor", flush=True)
        puerto2 = puerto_libre()
        destino2 = f"127.0.0.1:{puerto2}"
        p4 = lanzar(["--visor", destino2])
        if comprobar(esperar(lambda: a_la_vista(p4.pid), 120),
                     "sin servidor, abre la ventana con el aviso"):
            time.sleep(2)
            tardio = Falso(puerto2)
            try:
                comprobar(esperar(lambda: tardio.cargas >= 1, 40),
                          "cuando el servidor aparece, entra solo (sin tocar nada)",
                          f"cargas {tardio.cargas}")
            finally:
                ejecutar(["--visor", destino2, "--salir"], 60)
                try:
                    p4.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    pass
                comprobar(p4.poll() is not None, "y --salir lo apaga")
                tardio.cerrar()
    finally:
        for proceso in (p, p2, p3, p4):
            rematar(proceso)
        falso.cerrar()


def salud(puerto: int = 8000) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/health",
                                    timeout=5) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def probar_x_repetida(ciclos: int) -> None:
    """
    Cerrar con la X y volver a abrir, muchas veces seguidas. La mitad de las
    veces la X llega en cuanto la ventana aparece; la otra mitad, tras una
    pausa de persona. Ninguna X puede perderse.
    """
    print(f"\n8. VISOR: cerrar con la X y volver a abrir, {ciclos} veces", flush=True)
    puerto = puerto_libre()
    falso = Falso(puerto)
    args = ["--visor", f"127.0.0.1:{puerto}"]
    p = None
    perdidas = []
    hechas = 0
    try:
        antes = falso.cargas
        p = lanzar(args)
        if not esperar(lambda: a_la_vista(p.pid) and falso.cargas > antes, 120):
            falla("no abrió la ventana para la prueba de la X repetida")
            volcar(p, "X repetida")
            return
        for n in range(1, ciclos + 1):
            con_pausa = n % 2 == 0
            if con_pausa:
                time.sleep(PAUSA_HUMANA)
            pulsar_x(p.pid)
            hechas += 1
            if not esperar(lambda: escondida(p.pid), 6, 0.1):
                dato = contar_x_perdida(p.pid, f"ciclo {n}")
                dato["con_pausa"] = con_pausa
                perdidas.append(dato)
                if not dato["la_segunda_la_escondio"]:
                    volcar(p, f"ciclo {n}: tampoco a la segunda")
                    break
            if p.poll() is not None:
                falla(f"el programa terminó en el ciclo {n}", f"código {p.poll()}")
                break
            codigo = ejecutar(args, 60)
            if codigo != 0 or not esperar(lambda: a_la_vista(p.pid), 20, 0.05):
                falla(f"no volvió a enseñar la ventana en el ciclo {n}",
                      f"código {codigo}")
                volcar(p, f"ciclo {n}")
                break
        sin_pausa = sum(1 for d in perdidas if not d["con_pausa"])
        comprobar(not perdidas,
                  f"{hechas} cierres con la X seguidos, ninguno perdido",
                  f"perdidas {len(perdidas)} de {hechas} "
                  f"({sin_pausa} sin pausa, {len(perdidas) - sin_pausa} con pausa)")
        ejecutar(args + ["--salir"], 60)
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pass
    finally:
        rematar(p)
        falso.cerrar()


def probar_x_recien_abierto(veces: int) -> None:
    """
    La PRIMERA X de un programa recién abierto: visible desde el arranque o
    arrancado escondido y recién enseñado.

    Con una pausa de persona antes de pulsar, la X no se puede perder nunca.
    Pulsada por la máquina en el mismo instante en que aparece la ventana
    (unos 20 ms después), Windows la descarta alguna vez mientras la ventana
    termina de mostrarse por primera vez: ahí solo se exige que la segunda X
    cierre, y se apunta cuántas se descartaron.
    """
    print(f"\n9. VISOR: la primera X de un programa recién abierto, {veces} veces",
          flush=True)
    puerto = puerto_libre()
    falso = Falso(puerto)
    args = ["--visor", f"127.0.0.1:{puerto}"]
    con_pausa = {"hechas": 0, "perdidas": []}
    al_instante = {"hechas": 0, "perdidas": [], "sin_segunda": []}
    p = None
    try:
        for n in range(1, veces + 1):
            escondido = n % 2 == 0
            pausa = (n - 1) // 2 % 2 == 0
            como = (("escondido" if escondido else "visible")
                    + (", con pausa" if pausa else ", al instante"))
            antes = falso.cargas
            p = lanzar(args + (["--segundo-plano"] if escondido else []))
            if escondido:
                listo = esperar(lambda: escondida(p.pid) and falso.cargas > antes,
                                120, 0.05)
                if listo:
                    time.sleep(1.0)
                    ejecutar(args, 60)
                    listo = esperar(lambda: a_la_vista(p.pid), 20, 0.02)
            else:
                listo = esperar(lambda: a_la_vista(p.pid) and falso.cargas > antes,
                                120, 0.02)
            if not listo:
                falla(f"no abrió la ventana en la vuelta {n}")
                volcar(p, f"vuelta {n}")
                rematar(p)
                break
            if pausa:
                time.sleep(PAUSA_HUMANA)
            pulsar_x(p.pid)
            cuenta = con_pausa if pausa else al_instante
            cuenta["hechas"] += 1
            if not esperar(lambda: escondida(p.pid), 6, 0.1):
                dato = contar_x_perdida(p.pid, f"vuelta {n} ({como})")
                cuenta["perdidas"].append(dato["donde"])
                if not pausa and not dato.get("la_segunda_la_escondio"):
                    cuenta["sin_segunda"].append(dato["donde"])
                if pausa:
                    volcar(p, f"vuelta {n}")
            ejecutar(args + ["--salir"], 60)
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                rematar(p)
            p = None
        comprobar(not con_pausa["perdidas"],
                  f"{con_pausa['hechas']} primeras X con pausa de persona, "
                  "ninguna perdida",
                  f"perdidas {len(con_pausa['perdidas'])}: "
                  + ", ".join(con_pausa["perdidas"]))
        comprobar(not al_instante["sin_segunda"],
                  f"{al_instante['hechas']} primeras X en el mismo instante en que "
                  f"aparece la ventana: {len(al_instante['perdidas'])} no hicieron "
                  "efecto y la segunda X siempre cerró",
                  "ni la segunda X cerró en: " + ", ".join(al_instante["sin_segunda"]))
        if al_instante["perdidas"]:
            print("    AVISO: X descartadas al instante en: "
                  + ", ".join(al_instante["perdidas"]), flush=True)
    finally:
        rematar(p)
        falso.cerrar()


def probar_servidor() -> None:
    print("\n7. SERVIDOR: arranque escondido, cerrar la ventana y --salir", flush=True)
    if salud():
        falla("ya hay algo contestando en el puerto 8000 antes de empezar")
        return
    poner_run("")
    p = lanzar(["--servidor", "--segundo-plano"])
    try:
        if not comprobar(esperar(salud, 240, 2),
                         "arranca escondido y el backend contesta en /health"):
            volcar(p, "servidor")
            return
        comprobar(esperar(lambda: escondida(p.pid), 120) and not a_la_vista(p.pid),
                  "la ventana existe pero no se enseña")
        apuntado = esperar(valor_run, 10)
        comprobar(BASE[0].lower() in apuntado.lower() and "--servidor" in apuntado
                  and "--segundo-plano" in apuntado,
                  "queda apuntado en el arranque de Windows, escondido y como servidor",
                  apuntado or "no hay nada apuntado")
        print(f"         {apuntado}", flush=True)

        codigo = ejecutar(["--servidor"], 90)
        v = esperar(lambda: a_la_vista(p.pid) and ventana_principal(p.pid), 30)
        comprobar(codigo == 0 and v,
                  "abrirlo desde el acceso directo enseña la ventana del servidor",
                  f"código {codigo}, ventana {v}")
        if v:
            print(f"         ventana: {v['titulo']!r}", flush=True)

        time.sleep(PAUSA_HUMANA)
        pulsar_x(p.pid)
        se_escondio = esperar(lambda: escondida(p.pid), 20)
        time.sleep(6)
        comprobar(se_escondio and p.poll() is None and salud(),
                  "al cerrar la ventana el backend SIGUE contestando",
                  f"escondida={bool(se_escondio)} código={p.poll()}")

        # Salir de verdad SIN la orden --salir (que lleva su propia red de
        # seguridad): es el camino de «Salir» en el icono y de Windows al
        # cerrar. El proceso tiene que irse entero y pronto, sin quedarse
        # leyendo los PLC a escondidas.
        ejecutar(["--servidor"], 90)
        esperar(lambda: a_la_vista(p.pid), 30)
        time.sleep(PAUSA_HUMANA)
        v = ventana_principal(p.pid)
        t0 = time.monotonic()
        if v:
            user32.PostMessageW(v["hwnd"], WM_CLOSE, 0, 0)
        try:
            final = p.wait(timeout=25)
        except subprocess.TimeoutExpired:
            final = None
        tardo = time.monotonic() - t0
        time.sleep(1)
        if not comprobar(final == 0 and not salud(),
                         "al cerrarlo Windows, el servidor se apaga entero "
                         f"({tardo:.1f} s) y el backend deja de contestar",
                         f"código {final}"):
            volcar(p, "cierre del servidor")
        comprobar(veces_dicho("Backend detenido.") >= 1,
                  "el backend se despide con orden antes de salir")
        rematar(p)

        iconos = veces_dicho("Icono puesto junto al reloj")
        p = lanzar(["--servidor", "--segundo-plano"])
        if comprobar(esperar(salud, 240, 2) and esperar(
                lambda: veces_dicho("Icono puesto junto al reloj") > iconos, 60),
                "vuelve a arrancar escondido"):
            codigo = ejecutar(["--servidor", "--salir"], 60)
            try:
                final = p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                final = None
            time.sleep(1)
            comprobar(codigo == 0 and final == 0 and not salud(),
                      "--salir apaga el servidor y el backend deja de contestar",
                      f"código de --salir {codigo}, del servidor {final}")
    finally:
        rematar(p)


def main() -> int:
    global BASE, EMPAQUETADO, REGISTRO_DESDE
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", default="", help="PsiCore.exe ya empaquetado")
    parser.add_argument("--sin-servidor", action="store_true",
                        help="no probar el modo servidor (solo con --exe)")
    parser.add_argument("--ciclos", type=int, default=10,
                        help="veces que se cierra con la X y se vuelve a abrir")
    parser.add_argument("--recien", type=int, default=8,
                        help="programas recién abiertos a los que se pulsa la X")
    opciones = parser.parse_args()

    if opciones.exe:
        exe = os.path.abspath(opciones.exe)
        if not os.path.isfile(exe):
            print(f"No existe {exe}")
            return 2
        BASE, EMPAQUETADO = [exe], True
    else:
        BASE = [sys.executable, "-u", os.path.join(RAIZ, "desktop", "psi_core.py")]
    try:
        REGISTRO_DESDE = os.path.getsize(REGISTRO)
    except OSError:
        REGISTRO_DESDE = 0

    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    print("Prueba del segundo plano de Psi Core")
    print("  programa:", " ".join(BASE))
    print("  barra de tareas de Windows:",
          "sí" if user32.FindWindowW("Shell_TrayWnd", None) else "no hay (sin escritorio)")

    anterior = valor_run()
    try:
        probar_visor()
        if EMPAQUETADO and not opciones.sin_servidor:
            probar_servidor()
        if opciones.ciclos > 0:
            probar_x_repetida(opciones.ciclos)
        if opciones.recien > 0:
            probar_x_recien_abierto(opciones.recien)
    finally:
        poner_run(anterior)

    print()
    if fallos:
        print(f"FALLARON {len(fallos)} comprobaciones:")
        for f in fallos:
            print(f"  - {f}")
        print("\n--- lo que dijo el programa (final) ---")
        for linea in todo_lo_dicho().splitlines()[-60:]:
            print(linea)
        return 1
    print("Todo bien: el segundo plano funciona.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
