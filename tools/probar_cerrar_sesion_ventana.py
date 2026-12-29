# -*- coding: utf-8 -*-
"""
probar_cerrar_sesion_ventana.py
===============================
EL BOTÓN «SALIR» DEL RUNTIME, EN LA VENTANA DE VERDAD (Windows, WebView2).

`tools/probar_cerrar_sesion.mjs` prueba el botón en un Chrome sin ventana,
IMITANDO lo que el programa le da a la página. Esta prueba usa el programa
empaquetado tal cual (PsiCore.exe en modo servidor, con su backend, su
vista y su ventana) y mira DENTRO de la ventana por el puerto de depuración
de WebView2, que se abre solo para la prueba con la variable de entorno
`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS` (el programa no se toca).

Lo que recorre:

  1. Arranca el servidor con una carpeta de datos vacía y crea dos cuentas:
     un supervisor y un operador (sin permiso de diseño).
  2. En la ventana, el operador entra con su usuario y contraseña y cae
     directo en el runtime. Ahí tiene que estar el botón «Salir», pegado al
     de pantalla completa.
  3. Con el runtime en pantalla, la X de la ventana pregunta antes (como
     desde la 1.6.8). Se cancela.
  4. Pantalla completa desde su botón: la ventana pierde el marco.
  5. «Salir» → «Cerrar sesión»: la ventana vuelve a la pantalla de usuario
     y contraseña, recupera su marco y la sesión queda cerrada.
  6. Con la sesión cerrada, la X ya no pregunta: esconde la ventana y Psi
     Core sigue en marcha (el backend contesta).
  7. Se vuelve a abrir la ventana: sigue en el inicio de sesión, y entra
     OTRA cuenta (el supervisor) sin haber apagado el programa.

Uso (solo Windows, con el programa ya empaquetado):

    python tools\\probar_cerrar_sesion_ventana.py --exe dist\\PsiCore\\PsiCore.exe

Necesita el paquete `websockets` (está en requirements.txt). Los datos van
a una carpeta temporal; el arranque con Windows se deja como estaba.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import probar_segundo_plano as sp  # noqa: E402  (ayudas de ventanas de Windows)

from websockets.sync.client import connect  # noqa: E402

user32 = sp.user32
user32.GetWindowLongW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
GWL_STYLE = -16
WS_CAPTION = 0x00C00000

SUPERVISOR = ("hugo", "Planta2026!")
OPERADOR = ("oper", "Operador2026!")
CLAVE_TOKEN = "hmi.auth.token"


# ---------------------------------------------------------------------- #
# La API del servidor
# ---------------------------------------------------------------------- #
def llamar(base: str, metodo: str, ruta: str, cuerpo=None, token: str = ""):
    datos = None if cuerpo is None else json.dumps(cuerpo).encode("utf-8")
    cabeceras = {"Content-Type": "application/json"}
    if token:
        cabeceras["Authorization"] = f"Bearer {token}"
    pedido = urllib.request.Request(base + ruta, data=datos, method=metodo,
                                    headers=cabeceras)
    try:
        with urllib.request.urlopen(pedido, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "null")
        except Exception:  # noqa: BLE001
            return e.code, None
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


# ---------------------------------------------------------------------- #
# Dentro de la ventana, por el puerto de depuración de WebView2
# ---------------------------------------------------------------------- #
class Dentro:
    def __init__(self, url_ws: str) -> None:
        self.ws = connect(url_ws, max_size=None, open_timeout=20)
        self.n = 0

    def enviar(self, metodo: str, **params):
        self.n += 1
        mio = self.n
        self.ws.send(json.dumps({"id": mio, "method": metodo, "params": params}))
        fin = time.monotonic() + 30
        while True:
            m = json.loads(self.ws.recv(timeout=max(0.1, fin - time.monotonic())))
            if m.get("id") == mio:
                if "error" in m:
                    raise RuntimeError(m["error"].get("message", "error"))
                return m.get("result", {})

    def ev(self, expresion: str):
        r = self.enviar("Runtime.evaluate", expression=expresion,
                        returnByValue=True, awaitPromise=True)
        if r.get("exceptionDetails"):
            d = r["exceptionDetails"]
            raise RuntimeError((d.get("exception") or {}).get("description")
                               or d.get("text") or "excepción")
        return r.get("result", {}).get("value")

    def mira(self, expresion: str):
        """Como `ev`, pero una página a medio recargar cuenta como «todavía no»."""
        try:
            return self.ev(expresion)
        except Exception:  # noqa: BLE001
            return None

    def cerrar(self) -> None:
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass


def paginas_de(puerto: int):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/json/list",
                                    timeout=5) as r:
            lista = json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    for p in lista:
        if p.get("type") == "page" and str(p.get("url", "")).startswith("http://127.0.0.1:"):
            return p
    return None


FORMULARIO = """(() => {
  const u = document.querySelector('#usuario');
  const c = document.querySelector('#password');
  const visible = (e) => !!e && e.getBoundingClientRect().width > 0;
  return location.pathname === '/' && visible(u) && visible(c)
    && !document.querySelector('#confirmar');
})()"""

PUENTE = """(!!window.pywebview && !!window.pywebview.api
  && typeof window.pywebview.api.pantalla_completa === 'function')"""

ESTADO = """(window.pywebview && window.pywebview.api
  ? window.pywebview.api.estado() : Promise.resolve(null))"""

TOKEN = (f"(localStorage.getItem({json.dumps(CLAVE_TOKEN)}) "
         f"|| sessionStorage.getItem({json.dumps(CLAVE_TOKEN)}) || '')")

BARRA = """(() => {
  if (location.pathname !== '/preview') return null;
  const completa = document.querySelector(
    'header button[aria-label="Pantalla completa"], header button[aria-label="Salir de pantalla completa"]');
  if (!completa) return null;
  const nuevo = document.querySelector('header [data-cerrar-sesion]');
  return {
    nuevo: !!nuevo,
    texto: nuevo ? nuevo.innerText.trim() : '',
    para: nuevo ? nuevo.getAttribute('title') : '',
    pegado: !!nuevo && nuevo.previousElementSibling === completa,
    controles: document.querySelectorAll('header button[aria-label="Cerrar sesión"]').length,
  };
})()"""


def entrar(dentro: Dentro, cuenta) -> bool:
    usuario, clave = cuenta
    if not sp.esperar(lambda: dentro.mira(FORMULARIO), 40):
        return False
    return bool(dentro.mira("""(() => {
      const pon = (sel, v) => {
        const e = document.querySelector(sel);
        if (!e) return false;
        const d = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
        e.focus();
        d.set.call(e, v);
        e.dispatchEvent(new Event('input', { bubbles: true }));
        return true;
      };
      if (!pon('#usuario', %s) || !pon('#password', %s)) return false;
      const b = document.querySelector('button[type="submit"]');
      if (!b) return false;
      b.click();
      return true;
    })()""" % (json.dumps(usuario), json.dumps(clave))))


def pulsar(dentro: Dentro, selector: str) -> bool:
    return bool(dentro.mira("""(() => {
      const e = document.querySelector(%s);
      if (!e) return false;
      e.click();
      return true;
    })()""" % json.dumps(selector)))


def con_marco(pid: int) -> bool:
    v = sp.ventana_principal(pid)
    return bool(v and user32.GetWindowLongW(v["hwnd"], GWL_STYLE) & WS_CAPTION)


# ---------------------------------------------------------------------- #
# La prueba
# ---------------------------------------------------------------------- #
def probar() -> None:
    print("\nCERRAR SESIÓN DESDE EL RUNTIME, EN LA VENTANA DEL PROGRAMA (servidor)",
          flush=True)
    if sp.salud():
        sp.falla("ya hay algo contestando en el puerto 8000 antes de empezar")
        return
    datos = tempfile.mkdtemp(prefix="psicore_sesion_")
    puerto = sp.puerto_libre()
    os.environ.update({
        "PLC_DATOS_DIR": datos, "PLC_MIGRAR_DATOS": "false",
        "PLC_AUTH_REQUERIDA": "true", "PLC_AUTOSTART_PLCS": "false",
        "PLC_DISCOVERY_ENABLED": "false", "PLC_AI_ENABLED": "false",
        # Solo para esta prueba: deja mirar dentro de la ventana.
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS":
            f"--remote-debugging-port={puerto} --remote-allow-origins=*",
    })
    # El registro del programa va con sus datos: de ahí se saca lo que dijo.
    sp.REGISTRO = os.path.join(datos, "registro", "psi_core.log")
    sp.REGISTRO_DESDE = 0
    sp.poner_run("")
    p = sp.lanzar(["--servidor"])
    dentro = None
    try:
        if not sp.comprobar(sp.esperar(sp.salud, 240, 2),
                            "arranca y el backend contesta"):
            sp.volcar(p, "servidor")
            return
        if not sp.comprobar(sp.esperar(lambda: sp.a_la_vista(p.pid), 120),
                            "abre su ventana"):
            sp.volcar(p, "ventana")
            return
        pagina = sp.esperar(lambda: paginas_de(puerto), 60, 1)
        if not sp.comprobar(pagina, "se puede mirar dentro de la ventana "
                            "(puerto de depuración de WebView2)",
                            f"nada en el puerto {puerto}"):
            sp.volcar(p, "depuración")
            return
        base = "/".join(str(pagina["url"]).split("/")[:3])
        print(f"         la ventana enseña {pagina['url']}", flush=True)
        dentro = Dentro(pagina["webSocketDebuggerUrl"])

        # ── Cuentas ────────────────────────────────────────────────────
        bd = os.path.join(datos, "prueba.db")
        llamar(base, "POST", "/db/provision",
               {"motor": "sqlite", "base_datos": bd, "crear_esquema": True})
        llamar(base, "POST", "/db", {"db_id": "local", "motor": "sqlite",
                                     "base_datos": bd})
        s1, r1 = llamar(base, "POST", "/auth/registro",
                        {"usuario": SUPERVISOR[0], "password": SUPERVISOR[1]})
        s2, r2 = llamar(base, "POST", "/auth/login",
                        {"usuario": SUPERVISOR[0], "password": SUPERVISOR[1]})
        token_sup = (r2 or {}).get("token", "") if isinstance(r2, dict) else ""
        s3, r3 = llamar(base, "POST", "/auth/usuarios",
                        {"usuario": OPERADOR[0], "password": OPERADOR[1],
                         "categoria": "Usuarios"}, token_sup)
        if not sp.comprobar(s2 == 200 and token_sup and s3 == 200,
                            "hay dos cuentas: un supervisor y un operador",
                            f"registro {s1} {str(r1)[:150]} · login {s2} · alta {s3} {str(r3)[:150]}"):
            return
        llamar(base, "POST", "/auth/logout", None, token_sup)

        # ── El operador entra, en la ventana ───────────────────────────
        dentro.mira("location.replace('/')")
        time.sleep(1)
        if not sp.comprobar(sp.esperar(lambda: dentro.mira(FORMULARIO), 60),
                            "la ventana enseña la pantalla de usuario y contraseña",
                            str(dentro.mira("location.pathname + ' · ' + document.body.innerText.slice(0, 200)"))):
            return
        sp.comprobar(sp.esperar(lambda: dentro.mira(PUENTE), 30),
                     "la página sabe que está en la ventana del programa")
        sp.comprobar(entrar(dentro, OPERADOR),
                     "el operador escribe su usuario y contraseña y entra")
        barra = sp.esperar(lambda: (dentro.mira(BARRA) or {}).get("nuevo")
                           and dentro.mira(BARRA), 60)
        if not sp.comprobar(barra, "cae directo en el runtime, y ahí está el "
                            "botón «Salir»",
                            str(dentro.mira("location.pathname + ' · ' + JSON.stringify(" + BARRA + ")"))):
            sp.volcar(p, "runtime")
            return
        print(f"         {barra}", flush=True)
        sp.comprobar(barra["pegado"] and barra["texto"] == "Salir"
                     and OPERADOR[0] in str(barra["para"]) and barra["controles"] == 1,
                     "pegado al de pantalla completa, dice «Salir» y de quién "
                     "es la sesión", str(barra))
        token = dentro.ev(TOKEN)
        sp.comprobar(len(token) > 10, "hay una sesión abierta en la ventana")

        # ── Con el runtime en pantalla, la X pregunta ──────────────────
        sp.comprobar(sp.esperar(lambda: (dentro.mira(ESTADO) or {}).get("confirmar_cierre"), 20),
                     "con el runtime en pantalla, la ventana tiene activada la "
                     "pregunta de cierre")
        time.sleep(sp.PAUSA_HUMANA)
        sp.pulsar_x(p.pid)
        cuadro = sp.esperar(lambda: sp.pregunta(p.pid), 20)
        if sp.comprobar(cuadro, "y la X pregunta antes de cerrar",
                        str(sp.ULTIMA_X)):
            user32.PostMessageW(cuadro["hwnd"], sp.WM_COMMAND, 2, 0)   # Cancelar
            sp.esperar(lambda: not sp.pregunta(p.pid), 10)
            time.sleep(1.5)
            sp.comprobar(sp.a_la_vista(p.pid) and p.poll() is None,
                         "Cancelar deja la ventana abierta")

        # ── Pantalla completa, desde su botón ──────────────────────────
        sp.comprobar(con_marco(p.pid), "la ventana tiene su marco")
        pulsar(dentro, 'header button[aria-label="Pantalla completa"]')
        completa = sp.esperar(lambda: (dentro.mira(ESTADO) or {}).get("pantalla_completa")
                              and not con_marco(p.pid), 20)
        sp.comprobar(completa, "el botón de pantalla completa quita el marco "
                     "a la ventana", f"estado {dentro.mira(ESTADO)}, marco {con_marco(p.pid)}")

        # ── Salir ──────────────────────────────────────────────────────
        pulsar(dentro, "header [data-cerrar-sesion]")
        texto = sp.esperar(lambda: dentro.mira(
            "(document.querySelector('[data-pregunta-cerrar-sesion]') || {}).innerText"), 10)
        sp.comprobar(texto and OPERADOR[0] in texto,
                     "«Salir» pregunta antes, y nombra la cuenta",
                     " ".join(str(texto).split())[:200])
        t0 = time.monotonic()
        pulsar(dentro, "[data-cerrar-sesion-si]")
        if not sp.comprobar(sp.esperar(lambda: dentro.mira(FORMULARIO), 40),
                            "al aceptar, la ventana vuelve a la pantalla de "
                            "usuario y contraseña",
                            str(dentro.mira("location.pathname + ' · ' + document.body.innerText.slice(0, 200)"))):
            sp.volcar(p, "salir")
            return
        print(f"         tarda {time.monotonic() - t0:.1f} s", flush=True)
        sp.comprobar(dentro.ev(TOKEN) == "",
                     "en la ventana ya no queda la sesión guardada")
        s, me = llamar(base, "GET", "/auth/me", None, token)
        sp.comprobar(s == 401 or (isinstance(me, dict) and me.get("autenticado") is False),
                     "y en el servidor esa sesión ya no vale", f"{s} {str(me)[:120]}")
        sp.esperar(lambda: dentro.mira(PUENTE), 30)
        estado = sp.esperar(lambda: dentro.mira(ESTADO), 10) or {}
        sp.comprobar(con_marco(p.pid) and estado.get("pantalla_completa") is False
                     and estado.get("confirmar_cierre") is False,
                     "la ventana recupera su marco y deja de preguntar al cerrar",
                     f"marco {con_marco(p.pid)}, estado {estado}")

        # ── Con la sesión cerrada, la X esconde y Psi Core sigue ───────
        time.sleep(sp.PAUSA_HUMANA)
        sp.pulsar_x(p.pid)
        se_escondio = sp.esperar(lambda: sp.escondida(p.pid), 20)
        if not se_escondio and sp.pregunta(p.pid):
            sp.falla("la X sigue preguntando con la sesión ya cerrada")
        time.sleep(3)
        sp.comprobar(se_escondio and p.poll() is None and sp.salud(),
                     "con la sesión cerrada, la X esconde la ventana sin "
                     "preguntar y Psi Core sigue en marcha",
                     f"escondida={bool(se_escondio)} código={p.poll()} {sp.ULTIMA_X}")

        # ── Se vuelve a abrir y entra OTRA cuenta ──────────────────────
        codigo = sp.ejecutar(["--servidor"], 90)
        sp.comprobar(codigo == 0 and sp.esperar(lambda: sp.a_la_vista(p.pid), 30),
                     "al abrirlo otra vez, enseña la misma ventana",
                     f"código {codigo}")
        sp.comprobar(sp.esperar(lambda: dentro.mira(FORMULARIO), 20),
                     "que sigue en la pantalla de usuario y contraseña")
        sp.comprobar(entrar(dentro, SUPERVISOR),
                     "entra otra cuenta (el supervisor) sin haber apagado el programa")
        en_menu = sp.esperar(lambda: dentro.mira("location.pathname") == "/menu", 40)
        s, me = llamar(base, "GET", "/auth/me", None, dentro.mira(TOKEN) or "")
        sp.comprobar(en_menu and isinstance(me, dict)
                     and (me.get("sesion") or {}).get("usuario") == SUPERVISOR[0],
                     "y está en su menú, con su sesión",
                     f"{dentro.mira('location.pathname')} · {str(me)[:160]}")
    finally:
        if dentro is not None:
            dentro.cerrar()
        if p.poll() is None:
            sp.ejecutar(["--servidor", "--salir"], 60)
            try:
                p.wait(timeout=25)
            except subprocess.TimeoutExpired:
                pass
        sp.rematar(p)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", required=True, help="PsiCore.exe ya empaquetado")
    opciones = parser.parse_args()
    exe = os.path.abspath(opciones.exe)
    if not os.path.isfile(exe):
        print(f"No existe {exe}")
        return 2
    sp.BASE, sp.EMPAQUETADO = [exe], True
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    print("Prueba de cerrar sesión en la ventana de Psi Core")
    print("  programa:", exe)

    anterior = sp.valor_run()
    try:
        probar()
    finally:
        sp.poner_run(anterior)

    print()
    if sp.fallos:
        print(f"FALLARON {len(sp.fallos)} comprobaciones:")
        for f in sp.fallos:
            print(f"  - {f}")
        print("\n--- lo que dijo el programa (final) ---")
        for linea in sp.todo_lo_dicho().splitlines()[-60:]:
            print(linea)
        return 1
    print("Todo bien: se puede cerrar sesión desde el runtime en la ventana.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
