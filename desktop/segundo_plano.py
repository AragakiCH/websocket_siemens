# -*- coding: utf-8 -*-
"""
segundo_plano.py
================
Psi Core SIGUE FUNCIONANDO aunque se cierre su ventana, y arranca con
Windows sin abrirla.

QUÉ SE PIDIÓ (28 dic 2026)
--------------------------
En el equipo SERVIDOR, cerrar la ventana apagaba el programa entero: el
backend dejaba de leer los PLC, de guardar el histórico y de atender a los
visores. Y tras un apagón o un reinicio había que acordarse de abrirlo a
mano. Lo mismo, en pequeño, con los VISORES. Se pidió:

  1. Al cerrar la ventana, que el programa siga vivo en segundo plano, con
     su icono a la vista (junto al reloj de Windows).
  2. Que arranque solo al iniciar Windows, en segundo plano y SIN abrir la
     ventana, y siga donde estaba (reconexiones incluidas).
  3. En servidor y en visor.

CÓMO QUEDA
----------
  · La X de la ventana ya no cierra: ESCONDE. El icono de Psi Core queda en
    la zona de notificación; un clic lo vuelve a abrir. Para apagarlo de
    verdad: clic derecho en el icono → «Salir» (pregunta antes).
  · `PsiCore.exe --segundo-plano` arranca con la ventana escondida. Es la
    orden que se apunta en el arranque de Windows (clave Run del usuario).
    Se apunta sola la primera vez que se abre el programa, y se puede
    quitar desde el menú del icono («Iniciar con Windows»).
  · Una sola copia por equipo y modo. Abrir el acceso directo cuando ya
    está en segundo plano NO arranca otro servidor: enseña la ventana del
    que ya está.
  · `PsiCore.exe --salir` apaga la copia que esté en marcha (lo usan el
    instalador al actualizar y el desinstalador).
  · Cuando es WINDOWS quien cierra (apagar, cerrar sesión, el instalador
    por el Restart Manager, «Finalizar tarea»), el programa se cierra de
    verdad y sin preguntar: esconderse ahí sería bloquear el apagado.

LO QUE NO HACE
--------------
«Al iniciar Windows» es al INICIAR SESIÓN de un usuario. Con el equipo
encendido pero en la pantalla de bienvenida, Psi Core no está en marcha.
Arrancar antes de que nadie entre exige un servicio de Windows (sin icono
ni ventana), que es otro programa distinto. Un servidor desatendido tiene
que tener el inicio de sesión automático de Windows activado.

POR QUÉ ESTÁ HECHO ASÍ
----------------------
El icono es un `NotifyIcon` de Windows Forms y no una librería aparte: la
ventana ya es un `Form` de Windows Forms (pywebview), así que todo vive en
el mismo hilo de interfaz y no hay ni una dependencia nueva que empaquetar.

La X se intercepta envolviendo `BrowserForm.on_closing` de pywebview (como
ya se hace con el autorrelleno, ver autofill_webview.py). Hace falta ir
POR DELANTE de pywebview porque ahí es donde se sabe el MOTIVO del cierre
(`CloseReason`): «el usuario pulsó la X» esconde; cualquier otro cierra.

Fuera de Windows este módulo no hace nada: en Linux el programa no tiene
ventana propia (abre el navegador) y ya sigue vivo al cerrarla.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time

EN_WINDOWS = os.name == "nt"

# La orden que se apunta en el arranque de Windows.
BANDERA = "--segundo-plano"
BANDERAS_OCULTO = (BANDERA, "--oculto", "--background")
BANDERAS_SALIR = ("--salir", "--cerrar")

# Arranque con Windows: clave Run del USUARIO (no pide ser administrador).
CLAVE_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NOMBRE_RUN = "PsiCore"
# Para probar sin ensuciar: "1" obliga a apuntarlo aunque no sea el .exe
# empaquetado; "0" hace que el programa no toque el arranque de Windows.
ENTORNO_INICIO = "PSI_INICIO_CON_WINDOWS"

MODOS = ("servidor", "visor")

TEXTO_CERRAR_VENTANA = (
    "¿Seguro que quieres cerrar la ventana de PSI CORE?\n\n"
    "El programa seguirá funcionando en segundo plano. Para volver a "
    "abrirlo, pulsa su icono junto al reloj de Windows."
)
TEXTO_SALIR = "¿Seguro que quieres cerrar PSI CORE?"
TEXTO_SALIR_SERVIDOR = (
    "¿Seguro que quieres cerrar PSI CORE?\n\n"
    "Este equipo es el SERVIDOR: dejará de leer los PLC, de guardar el "
    "histórico y de atender a los visores hasta que se vuelva a abrir."
)
TEXTO_GLOBO = (
    "Sigue funcionando en segundo plano. Pulsa este icono para abrirlo; "
    "para cerrarlo del todo, clic derecho y «Salir»."
)


def _decir(texto: str) -> None:
    try:
        print(f"[segundo plano] {texto}", flush=True)
    except Exception:  # noqa: BLE001
        pass


def pide_segundo_plano(argv=None) -> bool:
    """¿Se pidió arrancar con la ventana escondida?"""
    argv = sys.argv[1:] if argv is None else argv
    return any(a.strip().lower() in BANDERAS_OCULTO for a in argv)


def pide_salir(argv=None) -> bool:
    """¿Se pidió apagar la copia que esté en marcha?"""
    argv = sys.argv[1:] if argv is None else argv
    return any(a.strip().lower() in BANDERAS_SALIR for a in argv)


# ====================================================================== #
# Una sola copia, y cómo hablarle
# ====================================================================== #
_ERROR_ACCESS_DENIED = 5
_ERROR_ALREADY_EXISTS = 183
_SYNCHRONIZE = 0x00100000
_EVENT_MODIFY_STATE = 0x0002
_WAIT_OBJECT_0 = 0
_WAIT_FAILED = 0xFFFFFFFF
_INFINITE = 0xFFFFFFFF

_k32 = None


def _kernel32():
    """kernel32 con los tipos declarados (en 64 bits, sin ellos se truncan)."""
    global _k32
    if _k32 is not None:
        return _k32
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = wintypes.HANDLE
    k.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenMutexW.restype = wintypes.HANDLE
    k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL,
                               wintypes.LPCWSTR]
    k.CreateEventW.restype = wintypes.HANDLE
    k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenEventW.restype = wintypes.HANDLE
    k.SetEvent.argtypes = [wintypes.HANDLE]
    k.SetEvent.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    k.WaitForMultipleObjects.argtypes = [wintypes.DWORD,
                                         ctypes.POINTER(wintypes.HANDLE),
                                         wintypes.BOOL, wintypes.DWORD]
    k.WaitForMultipleObjects.restype = wintypes.DWORD
    k.LocalFree.argtypes = [ctypes.c_void_p]
    k.LocalFree.restype = ctypes.c_void_p
    _k32 = k
    return k


def _seguridad_de_la_sesion():
    """
    Permisos para los objetos con nombre: cualquiera de ESTA sesión.

    Sin esto, una copia abierta «como administrador» crearía objetos que la
    copia normal del mismo usuario no puede abrir, y el doble clic en el
    acceso directo no encontraría a la que ya está en marcha. Devuelve
    (puntero a SECURITY_ATTRIBUTES, objetos a mantener vivos) o (None, None).
    """
    try:
        import ctypes
        from ctypes import wintypes

        class SECURITY_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("nLength", wintypes.DWORD),
                        ("lpSecurityDescriptor", ctypes.c_void_p),
                        ("bInheritHandle", wintypes.BOOL)]

        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        convertir = adv.ConvertStringSecurityDescriptorToSecurityDescriptorW
        convertir.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                              ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
        convertir.restype = wintypes.BOOL
        descriptor = ctypes.c_void_p()
        # Usuarios interactivos, administradores y el sistema.
        if not convertir("D:(A;;GA;;;IU)(A;;GA;;;BA)(A;;GA;;;SY)", 1,
                         ctypes.byref(descriptor), None):
            return None, None
        sa = SECURITY_ATTRIBUTES()
        sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
        sa.lpSecurityDescriptor = descriptor
        sa.bInheritHandle = False
        return ctypes.byref(sa), (sa, descriptor)
    except Exception:  # noqa: BLE001
        return None, None


def _nombre_base(modo: str, carpeta: str) -> str:
    """
    El nombre de los objetos de una instalación en un modo.

    Va por CARPETA: dos instalaciones distintas en el mismo equipo son dos
    programas y no deben taparse. Y por MODO: en un mismo equipo se puede
    tener el servidor y, para probar, un visor. `Local\\` lo ata a la sesión
    del usuario.
    """
    ruta = os.path.normcase(os.path.abspath(carpeta or "."))
    huella = hashlib.sha1(ruta.encode("utf-8", "replace")).hexdigest()[:16]
    return f"Local\\PsiCore.{modo}.{huella}"


class Instancia:
    """
    «¿Ya hay un Psi Core en marcha?» y cómo pedirle cosas.

    Un MUTEX con nombre dice si existe (Windows lo suelta solo cuando el
    proceso muere, aunque lo maten). Dos EVENTOS con nombre son los recados:
    «enseña la ventana» y «apágate».
    """

    def __init__(self, modo: str, carpeta: str) -> None:
        self.modo = modo
        self._base = _nombre_base(modo, carpeta)
        self._mutex = None
        self._ev_mostrar = None
        self._ev_salir = None
        self._vivos = None            # la seguridad, mientras se usa
        self._candado = threading.Lock()
        self._al_mostrar = None
        self._al_salir = None
        self._mostrar_pendiente = False
        self._salir_pendiente = False

    # ------------------------------------------------------------------ #
    def tomar(self) -> bool:
        """
        True si esta copia es la primera (y se queda con el sitio). False si
        ya hay otra en marcha.
        """
        import ctypes

        k = _kernel32()
        sa, self._vivos = _seguridad_de_la_sesion()
        ctypes.set_last_error(0)
        mutex = k.CreateMutexW(sa, False, self._base + ".vivo")
        error = ctypes.get_last_error()
        if not mutex:
            if error == _ERROR_ACCESS_DENIED:
                return False          # existe y es de otra cuenta
            # Sin poder crear el mutex no se sabe: se arranca, que es lo
            # que haría la versión anterior.
            _decir(f"No se pudo comprobar si ya hay otra copia (error {error}).")
            return True
        if error == _ERROR_ALREADY_EXISTS:
            k.CloseHandle(mutex)
            return False
        self._mutex = mutex
        # Los recados, creados YA: uno que llegue antes de que exista la
        # ventana se queda apuntado en vez de perderse.
        self._ev_mostrar = k.CreateEventW(sa, False, False, self._base + ".mostrar")
        self._ev_salir = k.CreateEventW(sa, False, False, self._base + ".salir")
        if self._ev_mostrar and self._ev_salir:
            threading.Thread(target=self._escuchar, daemon=True,
                             name="psi-core-recados").start()
        return True

    def atender(self, al_mostrar, al_salir) -> None:
        """Quién atiende los recados a partir de ahora (la ventana)."""
        with self._candado:
            self._al_mostrar, self._al_salir = al_mostrar, al_salir
            mostrar, self._mostrar_pendiente = self._mostrar_pendiente, False
            salir, self._salir_pendiente = self._salir_pendiente, False
        if salir:
            al_salir()
        elif mostrar:
            al_mostrar()

    def _escuchar(self) -> None:
        import ctypes
        from ctypes import wintypes

        k = _kernel32()
        manijas = (wintypes.HANDLE * 2)(self._ev_mostrar, self._ev_salir)
        while True:
            r = k.WaitForMultipleObjects(2, manijas, False, _INFINITE)
            if r == _WAIT_FAILED:
                _decir(f"Se dejó de escuchar (error {ctypes.get_last_error()}).")
                return
            salir = (r - _WAIT_OBJECT_0) == 1
            with self._candado:
                hacer = self._al_salir if salir else self._al_mostrar
                if hacer is None:
                    if salir:
                        self._salir_pendiente = True
                    else:
                        self._mostrar_pendiente = True
            if hacer is None:
                if salir:
                    # Todavía no hay ventana que cerrar con orden (el
                    # servidor aún está arrancando): se sale sin más.
                    _decir("Orden de salir antes de abrir la ventana.")
                    os._exit(0)
                continue
            try:
                hacer()
            except Exception as exc:  # noqa: BLE001
                _decir(f"No se pudo atender el recado: {exc}")

    # ------------------------------------------------------------------ #
    def avisar(self, que: str) -> bool:
        """Manda un recado («mostrar» o «salir») a la copia en marcha."""
        k = _kernel32()
        if que == "mostrar":
            try:
                import ctypes
                # Permiso para que la otra copia se ponga DELANTE: Windows
                # solo deja traer una ventana al frente a quien el usuario
                # acaba de lanzar, y ese es este proceso, no aquel.
                ctypes.windll.user32.AllowSetForegroundWindow(-1)
            except Exception:  # noqa: BLE001
                pass
        ev = k.OpenEventW(_EVENT_MODIFY_STATE, False, f"{self._base}.{que}")
        if not ev:
            return False
        try:
            return bool(k.SetEvent(ev))
        finally:
            k.CloseHandle(ev)

    def sigue_viva(self) -> bool:
        """¿Sigue en marcha la OTRA copia? (para quien no tiene el sitio)"""
        import ctypes

        k = _kernel32()
        ctypes.set_last_error(0)
        m = k.OpenMutexW(_SYNCHRONIZE, False, self._base + ".vivo")
        if m:
            k.CloseHandle(m)
            return True
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED

    def esperar_a_que_termine(self, segundos: float = 25.0) -> bool:
        limite = time.monotonic() + segundos
        while time.monotonic() < limite:
            if not self.sigue_viva():
                return True
            time.sleep(0.2)
        return not self.sigue_viva()


def apagar_las_que_haya(carpeta: str, segundos: float = 25.0) -> bool:
    """
    `--salir`: pide a las copias en marcha de ESTA instalación que se apaguen
    y espera a que lo hagan. Devuelve True si al terminar no queda ninguna.

    Mira los dos modos: el .ini puede decir «visor» y la copia en marcha
    haberse abierto con `--servidor`.
    """
    if not EN_WINDOWS:
        return True
    limpio = True
    for modo in MODOS:
        otra = Instancia(modo, carpeta)
        if not otra.sigue_viva():
            continue
        _decir(f"Se pide salir a la copia en marcha ({modo}).")
        otra.avisar("salir")
        if not otra.esperar_a_que_termine(segundos):
            _decir(f"La copia en marcha ({modo}) no terminó en {segundos:.0f} s.")
            limpio = False
    return limpio


# ====================================================================== #
# Arrancar con Windows
# ====================================================================== #
def _ruta_preferencias() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "PsiCore", "escritorio.json")


def preferencia_inicio():
    """Lo que el usuario eligió en el menú del icono: True, False o None."""
    try:
        with open(_ruta_preferencias(), "r", encoding="utf-8") as f:
            valor = json.load(f).get("iniciar_con_windows")
        return valor if isinstance(valor, bool) else None
    except (OSError, ValueError, AttributeError):
        return None


def guardar_preferencia_inicio(activo: bool) -> None:
    ruta = _ruta_preferencias()
    try:
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        datos = {}
        try:
            with open(ruta, "r", encoding="utf-8") as f:
                leido = json.load(f)
            if isinstance(leido, dict):
                datos = leido
        except (OSError, ValueError):
            pass
        datos["iniciar_con_windows"] = bool(activo)
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=2)
    except OSError as exc:
        _decir(f"No se pudo guardar la preferencia de inicio: {exc}")


def orden_de_inicio(argv=None) -> str:
    """
    La orden que Windows ejecutará al iniciar sesión: el mismo programa, con
    los mismos argumentos con que se abrió (un portable lanzado con
    `--visor 10.0.0.5` tiene que volver como visor de ese servidor) y con
    `--segundo-plano`.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    fuera = set(BANDERAS_OCULTO) | set(BANDERAS_SALIR)
    resto = [a for a in argv if a.strip().lower() not in fuera]
    if getattr(sys, "frozen", False):
        base = [sys.executable]
    else:
        guion = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "psi_core.py")
        base = [sys.executable, guion]
    # list2cmdline solo pone comillas donde hay espacios; el programa va
    # SIEMPRE entre comillas, que es lo que espera la clave Run.
    return f'"{base[0]}"' + "".join(
        " " + subprocess.list2cmdline([a]) for a in base[1:] + resto + [BANDERA])


def se_puede_gestionar_el_inicio() -> bool:
    """Solo el .exe empaquetado se apunta en el arranque (o si se fuerza)."""
    if not EN_WINDOWS:
        return False
    forzado = (os.environ.get(ENTORNO_INICIO) or "").strip().lower()
    if forzado in ("0", "no", "false"):
        return False
    if forzado in ("1", "si", "sí", "true", "yes"):
        return True
    return bool(getattr(sys, "frozen", False))


def inicio_con_windows() -> str:
    """La orden apuntada en el arranque de Windows, o "" si no hay."""
    if not EN_WINDOWS:
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLAVE_RUN) as clave:
            valor, _ = winreg.QueryValueEx(clave, NOMBRE_RUN)
            return str(valor or "")
    except OSError:
        return ""


def poner_inicio_con_windows(activo: bool, argv=None) -> bool:
    """Apunta o borra la orden. Devuelve si quedó como se pidió."""
    if not EN_WINDOWS:
        return False
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, CLAVE_RUN, 0,
                                winreg.KEY_SET_VALUE) as clave:
            if activo:
                winreg.SetValueEx(clave, NOMBRE_RUN, 0, winreg.REG_SZ,
                                  orden_de_inicio(argv))
            else:
                try:
                    winreg.DeleteValue(clave, NOMBRE_RUN)
                except FileNotFoundError:
                    pass
    except OSError as exc:
        _decir(f"No se pudo cambiar el arranque con Windows: {exc}")
        return False
    if activo:
        _quitar_acceso_antiguo()
    return bool(inicio_con_windows()) == bool(activo)


def _quitar_acceso_antiguo() -> None:
    """
    Hasta la 1.6.8 el instalador ofrecía «Arrancar Psi Core al iniciar
    sesión» con un acceso directo en la carpeta Inicio, que abre la VENTANA.
    Con la clave Run puesta, dejarlo sería arrancar dos veces y que la
    segunda enseñara la ventana que se quería escondida.
    """
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return
    ruta = os.path.join(appdata, "Microsoft", "Windows", "Start Menu",
                        "Programs", "Startup", "Psi Core.lnk")
    try:
        if os.path.isfile(ruta):
            os.remove(ruta)
            _decir("Quitado el acceso directo antiguo de la carpeta Inicio.")
    except OSError:
        pass


def asegurar_inicio_con_windows(argv=None) -> None:
    """
    Al arrancar: deja apuntado el arranque con Windows, salvo que el usuario
    lo haya quitado desde el menú del icono. Se reescribe en cada arranque
    para que siga valiendo si la carpeta del programa cambió de sitio.
    """
    if not se_puede_gestionar_el_inicio():
        return
    if preferencia_inicio() is False:
        return
    quiere = orden_de_inicio(argv)
    if inicio_con_windows() == quiere:
        _quitar_acceso_antiguo()
        return
    if poner_inicio_con_windows(True, argv):
        _decir(f"Arranque con Windows apuntado: {quiere}")


# ====================================================================== #
# La ventana que se esconde y el icono
# ====================================================================== #
_GESTOR = None          # el SegundoPlano activo (lo consulta on_closing)
_ENVUELTO = False


def _es_cierre_del_usuario(args) -> bool:
    """
    ¿Pulsó alguien la X (o Alt+F4)? Cualquier otro motivo —apagado de
    Windows, el instalador, «Finalizar tarea»— es un cierre de verdad. Ante
    la duda, de verdad: equivocarse hacia «esconder» bloquearía un apagado.
    """
    try:
        import System.Windows.Forms as WinForms
        return args.CloseReason == WinForms.CloseReason.UserClosing
    except Exception:  # noqa: BLE001
        try:
            return str(args.CloseReason) == "UserClosing"
        except Exception:  # noqa: BLE001
            return False


_MOTIVO_AVISADO = False


def _olvidar_motivo(forma) -> None:
    """
    Tras CANCELAR un cierre, borra el «lo cerró el usuario» que Windows Forms
    deja apuntado en la ventana.

    Windows Forms apunta el motivo al pulsar la X y solo lo vuelve a apuntar
    en un apagado de Windows; en un cierre que llega de fuera (`taskkill`,
    «Finalizar tarea») respeta lo que hubiera. Sin esto, después de una X
    cancelada (la ventana escondida), ese cierre de fuera se tomaba por otra
    X: la ventana se escondía y el programa seguía. Visto al probar la 1.6.9.
    """
    global _MOTIVO_AVISADO
    try:
        import clr
        import System.Windows.Forms as WinForms
        from System.Reflection import BindingFlags

        tipo = clr.GetClrType(WinForms.Form)
        marcas = BindingFlags(36)                 # Instance | NonPublic
        ninguno = getattr(WinForms.CloseReason, "None")
        for nombre in ("closeReason", "_closeReason"):
            campo = tipo.GetField(nombre, marcas)
            if campo is not None:
                campo.SetValue(forma, ninguno)
                return
        propiedad = tipo.GetProperty("CloseReason", marcas)
        if propiedad is not None and propiedad.CanWrite:
            propiedad.SetValue(forma, ninguno, None)
            return
        raise LookupError("Windows Forms no tiene el campo esperado")
    except Exception as exc:  # noqa: BLE001
        if not _MOTIVO_AVISADO:
            _MOTIVO_AVISADO = True
            _decir(f"No se pudo borrar el motivo del cierre: {exc}")


def _envolver_cierre() -> bool:
    """Pone nuestro `on_closing` por delante del de pywebview. Una vez."""
    global _ENVUELTO
    if _ENVUELTO:
        return True
    try:
        from webview.platforms import winforms
        forma = winforms.BrowserView.BrowserForm
        original = forma.on_closing
    except Exception as exc:  # noqa: BLE001
        _decir(f"Sin la ventana de Windows Forms de pywebview: {exc}")
        return False

    def on_closing(self, sender, args):  # noqa: ANN001
        gestor = _GESTOR
        if gestor is None:
            return original(self, sender, args)
        try:
            ventana = self.pywebview_window
            del_usuario = _es_cierre_del_usuario(args)
            if os.environ.get("PSI_DEPURAR_CIERRE") == "1":
                _decir(f"Cierre pedido: motivo {args.CloseReason}, "
                       f"saliendo={gestor.saliendo}, "
                       f"pregunta={ventana.confirm_close}")
            if gestor.saliendo or not del_usuario or not gestor.puede_volver():
                if gestor.saliendo or not del_usuario:
                    # Cierre de verdad, y sin la pregunta del runtime: ya se
                    # preguntó en «Salir», y a Windows no se le hace esperar.
                    previo = ventana.confirm_close
                    ventana.confirm_close = False
                    try:
                        return original(self, sender, args)
                    finally:
                        if not gestor.saliendo:
                            ventana.confirm_close = previo
                return original(self, sender, args)
            # La X: esconder. Con el runtime en pantalla se pregunta antes,
            # como desde la 1.6.8, pero diciendo lo que pasa ahora.
            if ventana.confirm_close and not gestor.preguntar(
                    TEXTO_CERRAR_VENTANA, self):
                args.Cancel = True
                _olvidar_motivo(self)
                return None
            args.Cancel = True
            _olvidar_motivo(self)
            gestor.esconder_desde_ui(self)
            return None
        except Exception as exc:  # noqa: BLE001
            _decir(f"Fallo al atender el cierre; se cierra como antes: {exc}")
            return original(self, sender, args)

    try:
        forma.on_closing = on_closing
    except Exception as exc:  # noqa: BLE001
        _decir(f"No se pudo interceptar el cierre de la ventana: {exc}")
        return False
    _ENVUELTO = True
    return True


class SegundoPlano:
    """
    Lo que hace que UNA ventana de pywebview se esconda en vez de cerrarse.

        plano = SegundoPlano("servidor", instancia, argv)
        if plano.preparar():                  # ANTES de create_window
            ventana = webview.create_window(..., hidden=oculto)
            plano.enlazar(ventana)
            webview.start(func=plano.al_arrancar, ...)
    """

    def __init__(self, modo: str, instancia: Instancia | None = None,
                 argv=None) -> None:
        self.modo = modo
        self.saliendo = False
        self._instancia = instancia
        self._argv = list(sys.argv[1:] if argv is None else argv)
        self._ventana = None
        self._icono = None
        self._menu = None
        self._item_inicio = None
        self._globo_dado = False
        self._manejadores = []        # que no se los lleve el recolector

    # ------------------------------------------------------------------ #
    def preparar(self) -> bool:
        """Antes de crear la ventana. False = no hay segundo plano aquí."""
        global _GESTOR
        if not EN_WINDOWS:
            return False
        if not _envolver_cierre():
            return False
        _GESTOR = self
        return True

    def enlazar(self, ventana) -> None:
        self._ventana = ventana

    def puede_volver(self) -> bool:
        """
        ¿Hay forma de volver a abrir una ventana escondida? Sin icono y sin
        recados, esconderla sería perderla: entonces la X cierra, como antes.
        """
        return self._icono is not None or self._instancia is not None

    # ------------------------------------------------------------------ #
    def al_arrancar(self) -> None:
        """
        `func` de `webview.start`: corre en un hilo aparte cuando el bucle
        de la interfaz ya está en marcha. Tiene que TERMINAR (no es daemon).
        """
        ventana = self._ventana
        if ventana is None:
            return
        try:
            if not ventana.events.shown.wait(60):
                _decir("La ventana no llegó a crearse; no se pone el icono.")
                return
            self._en_ui(self._montar)
        except Exception as exc:  # noqa: BLE001
            _decir(f"No se pudo poner el icono: {exc}")
        if self._instancia is not None:
            self._instancia.atender(self.mostrar, self._salir_por_recado)

    def _forma(self):
        return getattr(self._ventana, "native", None)

    def _en_ui(self, funcion) -> None:
        """Ejecuta `funcion` en el hilo de la interfaz (como hace pywebview)."""
        forma = self._forma()
        if forma is None:
            return
        from System import Func, Type

        def segura():
            try:
                funcion()
            except Exception as exc:  # noqa: BLE001
                _decir(f"Fallo en el hilo de la ventana: {exc}")

        if forma.InvokeRequired:
            forma.Invoke(Func[Type](segura))
        else:
            segura()

    # ------------------------------------------------------------------ #
    # Todo lo de aquí abajo corre en el hilo de la interfaz
    # ------------------------------------------------------------------ #
    def _icono_del_programa(self, forma):
        """El .ico de Psi Core; si no, el de la ventana (el del .exe)."""
        from System.Drawing import Icon, SystemIcons

        aqui = os.path.dirname(os.path.abspath(__file__))
        for ruta in (os.path.join(aqui, "psi_core.ico"),
                     os.path.join(os.path.dirname(sys.executable), "psi_core.ico")):
            if not os.path.isfile(ruta):
                continue
            try:
                # El tamaño pequeño del .ico (16 px, o el que toque según la
                # escala de pantalla): reducido desde el grande sale borroso.
                import System.Windows.Forms as WinForms
                return Icon(ruta, WinForms.SystemInformation.SmallIconSize)
            except Exception:  # noqa: BLE001
                try:
                    return Icon(ruta)
                except Exception:  # noqa: BLE001
                    pass
        try:
            if forma.Icon is not None:
                return forma.Icon
        except Exception:  # noqa: BLE001
            pass
        return SystemIcons.Application

    def _montar(self) -> None:
        import System.Windows.Forms as WinForms

        forma = self._forma()
        if forma is None:
            return

        def al_cerrarse(sender, args):  # noqa: ANN001
            self._quitar_icono()

        self._manejadores.append(al_cerrarse)
        forma.FormClosed += al_cerrarse

        menu = WinForms.ContextMenuStrip()
        abrir = WinForms.ToolStripMenuItem("Abrir Psi Core")
        try:
            from System.Drawing import Font, FontStyle
            abrir.Font = Font(abrir.Font, FontStyle.Bold)
        except Exception:  # noqa: BLE001
            pass

        def al_abrir(sender, args):  # noqa: ANN001
            self._mostrar_en_ui()

        def al_salir(sender, args):  # noqa: ANN001
            self._salir_en_ui(preguntar=True)

        def al_cambiar_inicio(sender, args):  # noqa: ANN001
            self._cambiar_inicio()

        def al_pulsar(sender, args):  # noqa: ANN001
            try:
                if args.Button == WinForms.MouseButtons.Left:
                    self._mostrar_en_ui()
            except Exception as exc:  # noqa: BLE001
                _decir(f"Fallo al pulsar el icono: {exc}")

        self._manejadores += [al_abrir, al_salir, al_cambiar_inicio, al_pulsar]
        abrir.Click += al_abrir
        menu.Items.Add(abrir)
        if se_puede_gestionar_el_inicio():
            inicio = WinForms.ToolStripMenuItem("Iniciar con Windows")
            inicio.Checked = bool(inicio_con_windows())
            inicio.Click += al_cambiar_inicio
            menu.Items.Add(WinForms.ToolStripSeparator())
            menu.Items.Add(inicio)
            self._item_inicio = inicio
        salir = WinForms.ToolStripMenuItem("Salir")
        salir.Click += al_salir
        menu.Items.Add(WinForms.ToolStripSeparator())
        menu.Items.Add(salir)

        icono = WinForms.NotifyIcon()
        icono.Icon = self._icono_del_programa(forma)
        # Windows corta el texto del icono a 63 caracteres.
        icono.Text = ("Psi Core (servidor): en marcha" if self.modo == "servidor"
                      else "Psi Core (visor): en marcha")[:63]
        icono.ContextMenuStrip = menu
        icono.MouseClick += al_pulsar
        icono.Visible = True
        self._menu, self._icono = menu, icono
        _decir("Icono puesto junto al reloj de Windows.")

    def _quitar_icono(self) -> None:
        icono, self._icono = self._icono, None
        if icono is None:
            return
        try:
            icono.Visible = False
            icono.Dispose()
        except Exception:  # noqa: BLE001
            pass

    def preguntar(self, texto: str, forma=None) -> bool:
        """Aceptar / Cancelar. Con la ventana escondida, por delante de todo."""
        import System.Windows.Forms as WinForms

        botones = WinForms.MessageBoxButtons.OKCancel
        signo = WinForms.MessageBoxIcon.Asterisk
        duena = None
        try:
            if forma is not None and forma.Visible:
                r = WinForms.MessageBox.Show(forma, texto, "Psi Core",
                                             botones, signo)
            else:
                # Sin ventana a la vista, la pregunta saldría detrás de lo
                # que haya abierto. Una dueña invisible y «siempre encima»
                # la trae delante.
                duena = WinForms.Form()
                duena.TopMost = True
                r = WinForms.MessageBox.Show(duena, texto, "Psi Core",
                                             botones, signo)
            return r == WinForms.DialogResult.OK
        except Exception as exc:  # noqa: BLE001
            _decir(f"No se pudo preguntar; se da por aceptado: {exc}")
            return True
        finally:
            if duena is not None:
                try:
                    duena.Dispose()
                except Exception:  # noqa: BLE001
                    pass

    def esconder_desde_ui(self, forma) -> None:
        forma.Hide()
        _decir("Ventana cerrada: Psi Core sigue en segundo plano.")
        if self._icono is not None and not self._globo_dado:
            self._globo_dado = True
            try:
                import System.Windows.Forms as WinForms
                self._icono.ShowBalloonTip(8000, "Psi Core sigue funcionando",
                                           TEXTO_GLOBO, WinForms.ToolTipIcon.Info)
            except Exception:  # noqa: BLE001
                pass

    def _mostrar_en_ui(self) -> None:
        import System.Windows.Forms as WinForms

        forma = self._forma()
        if forma is None or self.saliendo:
            return
        try:
            forma.Show()
            if forma.WindowState == WinForms.FormWindowState.Minimized:
                forma.WindowState = WinForms.FormWindowState.Normal
            forma.Activate()
            try:
                import ctypes
                from ctypes import wintypes
                traer = ctypes.windll.user32.SetForegroundWindow
                traer.argtypes = [wintypes.HWND]
                traer(wintypes.HWND(forma.Handle.ToInt64()))
            except Exception:  # noqa: BLE001
                pass
            _decir("Ventana abierta.")
        except Exception as exc:  # noqa: BLE001
            _decir(f"No se pudo abrir la ventana: {exc}")

    def _salir_en_ui(self, preguntar: bool) -> None:
        forma = self._forma()
        if forma is None or self.saliendo:
            return
        if preguntar:
            texto = TEXTO_SALIR_SERVIDOR if self.modo == "servidor" else TEXTO_SALIR
            if not self.preguntar(texto, forma):
                return
        self.saliendo = True
        _decir("Salir: se cierra Psi Core.")
        self._quitar_icono()
        forma.Close()

    def _cambiar_inicio(self) -> None:
        item = self._item_inicio
        if item is None:
            return
        quiere = not bool(inicio_con_windows())
        poner_inicio_con_windows(quiere, self._argv)
        guardar_preferencia_inicio(quiere)
        item.Checked = bool(inicio_con_windows())
        _decir("Iniciar con Windows: " + ("sí" if item.Checked else "no"))

    # ------------------------------------------------------------------ #
    # Desde cualquier hilo
    # ------------------------------------------------------------------ #
    def mostrar(self) -> None:
        self._en_ui(self._mostrar_en_ui)

    def _salir_por_recado(self) -> None:
        """`--salir` desde otra copia (instalador, desinstalador): sin preguntar."""
        # Red de seguridad: si la ventana no puede cerrarse con orden (una
        # pregunta abierta, por ejemplo), no se deja colgado a quien espera.
        temporizador = threading.Timer(15.0, os._exit, args=(0,))
        temporizador.daemon = True
        temporizador.start()
        try:
            self._en_ui(lambda: self._salir_en_ui(preguntar=False))
        except Exception as exc:  # noqa: BLE001
            _decir(f"No se pudo cerrar con orden: {exc}")
            os._exit(0)
