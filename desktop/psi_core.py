# -*- coding: utf-8 -*-
"""
psi_core.py
===========
Psi Core como APLICACIÓN DE ESCRITORIO.

Un solo ejecutable que hace las dos cosas a la vez:

    1. arranca el backend (FastAPI + uvicorn) en un hilo, sirviendo el
       frontend React ya compilado;
    2. abre una VENTANA NATIVA de Windows apuntando a ese backend.

Es la diferencia entre "un programa" y "un servidor que además hay que abrir
en el navegador". Para quien lo usa, no hay puertos, ni URL, ni una pestaña
que se pueda cerrar por error dejando el servicio colgado.

POR QUÉ UNA VENTANA Y NO UN NAVEGADOR

    pywebview usa Edge WebView2, que ya viene con Windows 10 y 11. La ventana
    no tiene barra de direcciones ni pestañas: nadie puede navegar a otro
    sitio, ni recargar en la URL equivocada, ni dejar el HMI en segundo plano
    detrás de veinte pestañas.

CERRAR LA VENTANA YA NO APAGA EL PROGRAMA (desde la 1.6.9)

    En Windows, la X esconde la ventana y Psi Core sigue en marcha con su
    icono junto al reloj: el servidor sigue leyendo los PLC y guardando el
    histórico, y el visor sigue conectado. Se apaga de verdad con «Salir»
    en el menú de ese icono. Además arranca solo al iniciar sesión en
    Windows, con la ventana escondida (`--segundo-plano`). Todo ello está
    en desktop/segundo_plano.py, con el porqué.

    Si WebView2 no estuviera disponible (Windows sin actualizar, o un equipo
    donde alguien lo desinstaló), no se muere: cae al navegador en modo
    aplicación y deja dicho por qué.

EL PUERTO

    8000 si está libre; si no, el primero libre a partir de ahí. Dos motivos:
    en un PC de planta puede haber otra cosa en el 8000, y así se pueden abrir
    dos instalaciones distintas sin que se peleen. El puerto elegido se
    imprime y se usa para la ventana.

DÓNDE QUEDAN LOS DATOS

    En `C:\\ProgramData\\PsiCore\\datos` — lo resuelve `app/config/rutas.py`.
    NO junto al .exe: esa carpeta se reemplaza al actualizar y se borra al
    desinstalar, y con ella se irían los PLCs, las pantallas y las cuentas.

LOS DOS MODOS

    Un mismo .exe se comporta de tres formas según `psi_core.ini` (que
    escribe el instalador) o según un argumento de la línea de órdenes:

        servidor   Backend + ventana. Edita, guarda y sirve. Es el equipo
                   donde vive TODO: pantallas, widgets, conexiones, cuentas e
                   histórico. Es el valor por defecto.
        visor      Solo la ventana, apuntando a un servidor. No arranca
                   backend ni habla con los PLCs. No guarda nada.

    ANTES ERAN TRES, Y SOBRABA UNO. Existía además un modo `autonomo`, para un
    puesto aislado. Pero la única diferencia real con `servidor` era a qué
    interfaz se ataba uvicorn: `127.0.0.1` en vez de `0.0.0.0`. Todo lo demás
    —editar, guardar, hablar con los PLCs— era idéntico. Dos nombres para el
    mismo modo, y una pregunta más en el instalador que no aportaba nada.

    Quien quiera un puesto que NO se publique en la red no necesita otro modo:
    le basta con poner `host = 127.0.0.1` en la sección [servidor] del .ini.
    La capacidad sigue estando; lo que desaparece es la decisión duplicada.

    Las instalaciones que tengan `modo = autonomo` guardado siguen
    funcionando: se leen como `servidor` (ver `resolver_modo`).

Ejecutar en desarrollo:  python desktop/psi_core.py [--servidor|--visor HOST]
                         [--segundo-plano]  arranca con la ventana escondida
                         [--salir]          apaga la copia que esté en marcha
Empaquetado:             dist/PsiCore.exe  (ver build_exe.bat)
"""
from __future__ import annotations

import configparser
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

TITULO = "Psi Core — HMI"
PUERTO_PREFERIDO = 8000
ANCHO, ALTO = 1400, 900

CONFIG_NOMBRE = "psi_core.ini"
MODOS = ("servidor", "visor")

# `autonomo` era un tercer modo que solo se diferenciaba de `servidor` en la
# interfaz de escucha. Ya no se ofrece, pero se sigue LEYENDO: hay equipos
# instalados con ese valor en su .ini, y una actualización que los dejara sin
# arrancar por un nombre que cambió sería un fallo nuestro, no suyo.
MODOS_ANTIGUOS = {"autonomo": "servidor", "unico": "servidor",
                  "standalone": "servidor"}

CONFIG_DEFECTO = """; ====================================================================
;  Psi Core · papel de ESTE equipo
; ====================================================================
;  servidor  Este equipo edita, GUARDA TODO y se lo sirve a los demás.
;            Pantallas, widgets, conexiones, cuentas e histórico viven
;            aquí. Si trabajas solo, este es tu modo igualmente.
;
;  visor     Este equipo solo muestra lo que hay en el servidor. No guarda
;            nada. Rellena 'host' con la IP que el servidor enseña al
;            arrancar.
; ====================================================================

[psi]
modo = servidor

[servidor]
; En modo SERVIDOR: a qué interfaz se escucha.
;    0.0.0.0    aceptar visores de toda la red local (lo normal)
;    127.0.0.1  solo este equipo; nadie más podrá conectarse
;
; En modo VISOR: dónde está el servidor al que conectarse.
host = 0.0.0.0
puerto = 8000
"""


# ====================================================================== #
# Entorno
# ====================================================================== #
def _preparar_entorno() -> None:
    """
    Deja el proceso mirando a la carpeta correcta.

    OJO con la distinción, que costó entenderla:

        junto al .exe   ->  CONFIGURACIÓN de la instalación (.env, YAML).
                            Es de solo lectura y se reemplaza al actualizar.
        ProgramData     ->  DATOS del usuario (PLCs, pantallas, conexiones).
                            Sobrevive a desinstalar y a actualizar.
    """
    if getattr(sys, "frozen", False):
        os.chdir(os.path.dirname(sys.executable))
    else:
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        os.chdir(raiz)
        sys.path.insert(0, raiz)


def _avisar_si_el_frontend_esta_viejo() -> None:
    """
    Avisa cuando `frontend/dist` es más viejo que `frontend/src`.

    ESTE AVISO NACIÓ DE UN RATO PERDIDO. La ventana abría una vista de hacía
    seis semanas —otro logo, otro formulario— mientras `npm run dev` en el
    5173 enseñaba la actual, y no había ni un error en ninguna parte: los dos
    servían exactamente lo que les habían dado.

    Y es que son dos cosas distintas, aunque se vean en el mismo navegador:

        npm run dev   compila EN MEMORIA a cada cambio. Siempre al día.
        el backend    sirve `frontend/dist`, una carpeta de archivos que solo
                      cambia cuando alguien ejecuta `npm run build`.

    Sin ese `build`, la ventana de escritorio enseña la última compilación,
    tenga la edad que tenga. Comparar las fechas cuesta unos milisegundos y
    convierte un misterio en una línea.

    Empaquetado no se comprueba: ahí el build viaja dentro del programa y no
    hay `src` con qué compararlo.
    """
    if getattr(sys, "frozen", False):
        return
    from pathlib import Path

    raiz = Path.cwd()
    index = raiz / "frontend" / "dist" / "index.html"
    src = raiz / "frontend" / "src"

    if not index.is_file():
        print("*" * 62)
        print("  NO HAY BUILD DEL FRONTEND (frontend/dist/index.html).")
        print("  La ventana va a enseñar la página de prueba, no Psi Core.")
        print("  Compílalo con:   cd frontend && npm run build")
        print("*" * 62)
        return

    if not src.is_dir():
        return

    try:
        mas_nuevo = max(
            (f.stat().st_mtime for f in src.rglob("*") if f.is_file()),
            default=0.0,
        )
    except Exception:  # noqa: BLE001
        return

    if mas_nuevo > index.stat().st_mtime:
        dias = (mas_nuevo - index.stat().st_mtime) / 86400
        print("*" * 62)
        print("  AVISO: el frontend compilado está DESACTUALIZADO.")
        print(f"  frontend/dist es {dias:.1f} día(s) más viejo que el código.")
        print("  La ventana va a enseñar una versión antigua de la vista,")
        print("  sin ningún error: sirve lo último que se compiló.")
        print("  Compílalo con:   cd frontend && npm run build")
        print("*" * 62)


def _redirigir_salida() -> None:
    """
    Manda `print` y los logs a un archivo cuando no hay consola.

    Esto NO es una comodidad, es evitar un cierre inmediato. Un .exe
    compilado en modo ventana (`console=False`) arranca con
    `sys.stdout is None`: el primer `print` —el de uvicorn, sin ir más
    lejos— revienta con `AttributeError: 'NoneType' object has no attribute
    'write'` y el programa se cierra sin enseñar nada. Con un archivo
    detrás, además, cuando algo falla en el PC de un cliente hay dónde
    mirar en vez de "no abre".

    El registro va a la carpeta de DATOS, no junto al .exe: en Archivos de
    programa un usuario normal no puede escribir.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        from app.config.rutas import resolver_carpeta_datos

        carpeta = resolver_carpeta_datos() / "registro"
        carpeta.mkdir(parents=True, exist_ok=True)
        destino = open(carpeta / "psi_core.log", "a", encoding="utf-8",
                       buffering=1)
    except Exception:  # noqa: BLE001
        # Sin sitio donde escribir, se tira a la basura antes que dejar que
        # un `print` tumbe la aplicación.
        destino = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = destino
    sys.stderr = destino
    print(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} · arranque ===")


def puerto_libre(preferido: int = PUERTO_PREFERIDO, intentos: int = 20) -> int:
    """
    El primer puerto libre a partir del preferido.

    Se comprueba enlazando de verdad: preguntar "¿está ocupado?" y luego
    ocuparlo son dos operaciones distintas y entre medias cabe otra cosa,
    pero para un arranque local esto es de sobra.
    """
    for i in range(intentos):
        candidato = preferido + i
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", candidato))
                return candidato
            except OSError:
                continue
    return preferido


def esperar_backend(puerto: int, segundos: float = 40.0) -> bool:
    """
    Espera a que `/health` conteste antes de abrir la ventana.

    Sin esto, la ventana abre sobre un servidor que todavía está importando
    media biblioteca de Python y enseña un «no se puede acceder a este sitio».
    El primer arranque de un .exe de PyInstaller es lento: descomprime todo a
    una carpeta temporal.
    """
    url = f"http://127.0.0.1:{puerto}/health"
    limite = time.time() + segundos
    while time.time() < limite:
        try:
            with urllib.request.urlopen(url, timeout=1.5):
                return True
        except urllib.error.HTTPError:
            return True          # contesta, aunque sea un 4xx: ya está vivo
        except Exception:        # noqa: BLE001
            time.sleep(0.35)
    return False


# ====================================================================== #
# Modo de funcionamiento
# ====================================================================== #
def _ruta_config() -> str:
    """El .ini vive junto al .exe: es configuración de la INSTALACIÓN."""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, CONFIG_NOMBRE)


def _ips_locales():
    """
    IPs de este equipo en la red local, para dictárselas a quien monta un
    visor. Sin esto, el mensaje "usa la IP de esta máquina" obliga a abrir una
    consola, ejecutar ipconfig y acertar entre varias interfaces.

    El truco del socket UDP no envía ni un byte: solo pregunta al sistema qué
    interfaz usaría para salir, que es la que ven los demás equipos.

    (Está duplicado en `servidor.py` a propósito: ese script es un punto de
    entrada independiente que no importa nada de aquí, y compartir veinte
    líneas no compensa acoplarlos.)
    """
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ips.append(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None,
                                       socket.AF_INET):
            if info[4][0] not in ips:
                ips.append(info[4][0])
    except OSError:
        pass
    # 127.x no lo alcanza nadie más; 169.254.x es la que se autoasigna Windows
    # cuando la tarjeta se queda sin DHCP: parece válida y no encamina.
    return [ip for ip in ips
            if not ip.startswith("127.") and not ip.startswith("169.254.")]


def resolver_modo(argv=None):
    """
    Decide el modo y, si es 'visor', a dónde apuntar.

    Prioridad: línea de órdenes -> variables de entorno -> psi_core.ini ->
    'servidor'. La línea de órdenes va primero para poder probar los dos
    modos en un mismo equipo sin editar ficheros, que es justo lo que hace
    falta al montar esto por primera vez.

    Devuelve (modo, host_remoto, puerto_remoto).
    """
    argv = list(sys.argv[1:] if argv is None else argv)

    ruta = _ruta_config()
    if not os.path.isfile(ruta):
        try:
            with open(ruta, "w", encoding="utf-8") as f:
                f.write(CONFIG_DEFECTO)
        except OSError:
            # Instalado en Archivos de programa sin permisos: se sigue con
            # los valores por defecto en vez de no arrancar.
            pass

    cfg = configparser.ConfigParser()
    try:
        cfg.read(ruta, encoding="utf-8")
    except configparser.Error:
        pass

    modo = (cfg.get("psi", "modo", fallback="servidor") or "").strip().lower()
    # Un equipo instalado con la versión anterior trae `modo = autonomo`. Se
    # traduce en silencio en vez de caer al valor por defecto: son lo mismo, y
    # avisar de algo que el usuario no eligió ni puede arreglar solo estorba.
    modo = MODOS_ANTIGUOS.get(modo, modo)

    # El host por defecto depende del modo, y esto importa:
    #   servidor -> 0.0.0.0, o los visores no llegarían y el fallo sería mudo
    #   visor    -> 127.0.0.1, un destino inofensivo hasta que se configure
    host_defecto = "127.0.0.1" if modo == "visor" else "0.0.0.0"
    host = cfg.get("servidor", "host", fallback=host_defecto).strip()
    try:
        puerto = cfg.getint("servidor", "puerto", fallback=PUERTO_PREFERIDO)
    except (ValueError, configparser.Error):
        puerto = PUERTO_PREFERIDO

    entorno = (os.getenv("PSI_MODO") or "").strip().lower()
    entorno = MODOS_ANTIGUOS.get(entorno, entorno)
    if entorno in MODOS:
        modo = entorno
    destino = (os.getenv("PSI_SERVIDOR") or "").strip()

    for i, arg in enumerate(argv):
        a = arg.strip().lower()
        if a in ("--servidor", "-s", "--autonomo", "-a"):
            # `--autonomo` se sigue aceptando por los accesos directos y
            # scripts que ya lo usen. Hace lo mismo que `--servidor`.
            modo = "servidor"
        elif a in ("--visor", "-v"):
            modo = "visor"
            # Acepta  --visor 192.168.1.50:8000  y  --visor=192.168.1.50
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                destino = argv[i + 1].strip()
        elif a.startswith("--visor="):
            modo, destino = "visor", arg.split("=", 1)[1].strip()

    if destino:
        if ":" in destino:
            h, _, p = destino.rpartition(":")
            host = h.strip() or host
            try:
                puerto = int(p)
            except ValueError:
                pass
        else:
            host = destino

    # Red de seguridad final. Un modo irreconocible cae a `servidor` y no a
    # `visor`: un servidor de más es un equipo que funciona solo, mientras que
    # un visor de más es una ventana que no encuentra a nadie y no sirve para
    # nada. Ante la duda, el que arranca.
    if modo not in MODOS:
        modo = "servidor"

    if modo == "servidor":
        host = _host_de_escucha(host)
    return modo, host, puerto


def _host_de_escucha(host: str) -> str:
    """
    Valida la interfaz en la que va a escuchar un servidor.

    HACE FALTA POR UNA ACTUALIZACIÓN QUE HABRÍA ROTO EQUIPOS. El instalador
    anterior escribía en `[servidor] host` el valor del campo "dirección del
    servidor" SIEMPRE, también cuando el equipo se instalaba como `autonomo`,
    donde ese campo ni se usaba. Así que hay equipos por ahí con
    `modo = autonomo` y `host = 192.168.1.100` —la IP de OTRA máquina, o
    simplemente el valor de ejemplo que nadie cambió.

    Al fusionar `autonomo` con `servidor`, esos equipos pasarían a intentar
    atarse a esa IP. `bind()` fallaría con "cannot assign requested address",
    uvicorn no arrancaría, y el usuario solo vería que el programa dejó de
    funcionar después de actualizar.

    Solo se aceptan tres cosas: escuchar en todas las interfaces, escuchar
    solo en local, o una IP que de verdad sea de este equipo. Cualquier otra
    se sustituye por 0.0.0.0 avisando.
    """
    h = (host or "").strip()
    if not h or h == "0.0.0.0":
        return "0.0.0.0"
    if h in ("127.0.0.1", "localhost", "::1"):
        return "127.0.0.1"
    if h in _ips_locales():
        # Es una IP real de esta máquina. Funciona, pero es frágil: con DHCP
        # cambia y el programa dejaría de arrancar sin haber tocado nada.
        print(f"[config] Escuchando solo en {h}. Si esa IP cambia (DHCP), "
              f"habrá que actualizar psi_core.ini. Con 0.0.0.0 no haría falta.")
        return h

    print(f"[config] '{h}' no es una dirección de este equipo, así que no se "
          f"puede escuchar en ella. Se usa 0.0.0.0 (toda la red local).")
    print(f"[config] Suele venir de una instalación antigua. Para quitar este "
          f"aviso, pon  host = 0.0.0.0  en psi_core.ini.")
    return "0.0.0.0"


# ====================================================================== #
# Backend
# ====================================================================== #
def arrancar_backend(puerto: int, host: str = "127.0.0.1"):
    """
    uvicorn en un hilo daemon.

    Daemon a propósito: cuando el programa SALE (en Windows, «Salir» en el
    menú del icono; cerrar la ventana solo la esconde, ver segundo_plano.py)
    el proceso termina y el hilo se va con él. Un hilo normal dejaría el
    .exe en memoria sin ventana ni icono con el que apagarlo.

    Por defecto escucha SOLO en 127.0.0.1, y es deliberado: un HMI de planta
    no debe quedar publicado en la red del taller porque alguien hizo doble
    clic en un icono. Publicarlo (`host="0.0.0.0"`, modo servidor) tiene que
    ser una decisión explícita y no un accidente.
    """
    import uvicorn

    from app.config.rutas import describir, resolver_carpeta_datos

    datos = resolver_carpeta_datos()
    info = describir(datos)
    print("=" * 62)
    if host == "0.0.0.0":
        print("  Psi Core   ·   MODO SERVIDOR")
        print(f"  Aquí:      http://127.0.0.1:{puerto}")
        for ip in _ips_locales():
            print(f"  Visores:   host = {ip}   puerto = {puerto}")
        print("  Si los visores no conectan, abre el puerto en el firewall:")
        print(f'    netsh advfirewall firewall add rule name="Psi Core" '
              f"dir=in action=allow protocol=TCP localport={puerto}")
    else:
        print(f"  Psi Core   ·   http://127.0.0.1:{puerto}")
    print(f"  Datos:     {datos}")
    if not info["escribible"]:
        print("  *** AVISO: no se puede ESCRIBIR en esa carpeta.")
        print("      Todo lo que configures se perderá al cerrar.")
    print("=" * 62)

    from app.main import app

    config = uvicorn.Config(app, host=host, port=puerto,
                            log_level="info")
    servidor = uvicorn.Server(config)
    hilo = threading.Thread(target=servidor.run, daemon=True,
                            name="psi-core-backend")
    hilo.start()
    return servidor


def terminar(servidor=None) -> None:
    """
    El programa SALE: el backend se despide con orden y el proceso se va.

    Hasta la 1.6.8 aquí solo había un `print`, y se confiaba en que al
    terminar `main` el proceso muriera porque el hilo del backend es daemon.
    No siempre moría: cualquier hilo que NO sea daemon lo mantiene vivo (los
    de las conexiones a la base de datos pueden serlo) y el resultado es un
    PsiCore.exe sin ventana que sigue leyendo los PLC a escondidas. Se vio
    al probar la 1.6.9 en el modo servidor: siete segundos después de
    «Psi Core cerrado.» el registro seguía apuntando reintentos de conexión
    con el PLC. No se llegó a averiguar qué hilo era.

    Con el segundo plano eso ya no puede pasar: «Salir» tiene que apagar de
    verdad, porque después no queda ni ventana ni icono con que hacerlo. Así
    que primero se le pide al backend que pare (cierra los PLC y la base de
    datos con orden), se le dan unos segundos, y se termina el proceso.

    Solo en Windows, que es donde hay ventana propia. En Linux el programa
    se cierra con Ctrl+C o con su servicio, como siempre.
    """
    print("Psi Core cerrado.")
    if os.name != "nt":
        return
    try:
        if servidor is not None:
            servidor.should_exit = True
            hilo = next((h for h in threading.enumerate()
                         if h.name == "psi-core-backend"), None)
            if hilo is not None:
                hilo.join(6.0)
                print("Backend detenido." if not hilo.is_alive() else
                      "El backend no terminó a tiempo; se cierra igualmente.")
    except Exception as exc:  # noqa: BLE001
        print(f"Fallo al detener el backend: {exc}")
    try:
        import logging
        logging.shutdown()
    except Exception:  # noqa: BLE001
        pass
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.flush()
        except Exception:  # noqa: BLE001
            pass
    os._exit(0)


# ====================================================================== #
# Ventana
# ====================================================================== #
def _modulo_segundo_plano():
    """desktop/segundo_plano.py, o None si no se puede cargar."""
    try:
        try:
            from desktop import segundo_plano
        except ImportError:
            import segundo_plano  # empaquetado
        return segundo_plano
    except Exception as exc:  # noqa: BLE001
        print(f"[segundo plano] No disponible: {exc}")
        return None


def abrir_ventana(puerto: int, url: str = "", titulo: str = "",
                  html: str = "", modo: str = "servidor", instancia=None,
                  oculto: bool = False, al_abrir=None) -> bool:
    """
    Ventana nativa WebView2. `False` si no se pudo (falta el motor).

    `url`  apunta a OTRO equipo (modo visor); si falta, al backend local.
    `html` muestra contenido propio sin servidor ninguno — es como se enseña
           el diagnóstico cuando el visor no encuentra al servidor.
    `modo`, `instancia` y `oculto` son para el segundo plano (ver
           desktop/segundo_plano.py): con `oculto` la ventana se crea
           escondida, que es como arranca con Windows.
    `al_abrir(ventana)` se llama, en un hilo aparte, cuando la ventana ya
           existe.

    Vuelve cuando el programa SALE, no cuando se cierra la ventana: en
    Windows la X solo la esconde.

    El HTML va por el parámetro `html` de pywebview y NO como una URL
    `data:text/html,...`, que sería lo natural: Chromium —y por tanto
    WebView2— BLOQUEA la navegación de nivel superior a URLs `data:` desde
    2017, como defensa contra el phishing. Por esa vía la ventana saldría en
    blanco, que es exactamente el fallo que este diagnóstico viene a evitar.
    """
    try:
        import webview  # pywebview
    except ImportError:
        if getattr(sys, "frozen", False) and os.name != "nt":
            # El paquete para Linux se construye SIN pywebview a propósito:
            # allí la ventana nativa necesita GTK o Qt del sistema, que no se
            # pueden meter dentro del programa. Se usa el navegador.
            print("[ventana] Esta versión para Linux no lleva ventana propia: "
                  "se usa el navegador.")
        else:
            print("[ventana] pywebview no está instalado "
                  "(pip install pywebview).")
        return False

    # ── ALLOW_DOWNLOADS: sin esto NINGUNA descarga funciona ─────────────
    #
    # pywebview trae `ALLOW_DOWNLOADS = False` de fábrica, y su manejador de
    # WebView2 hace literalmente esto (webview/platforms/edgechromium.py):
    #
    #     def on_download_starting(self, sender, args):
    #         if not webview_settings['ALLOW_DOWNLOADS']:
    #             args.Cancel = True
    #             return
    #
    # Es decir: cancela la descarga y no dice nada. Ni un error, ni un aviso,
    # ni una línea en el log. Para quien usa el programa, pulsar "Exportar
    # proyecto" o "Descargar copia" simplemente no hacía NADA — y en el
    # navegador, con el mismo código, funcionaba. Eso convertía un ajuste de
    # una línea en un fallo que parecía del frontend.
    #
    # Con el valor en True, pywebview abre un `SaveFileDialog` nativo de
    # Windows: el explorador donde elegir carpeta y nombre, que es justo lo
    # que se espera de una aplicación de escritorio. Afecta a todo lo que se
    # descarga: exportar un proyecto, exportar una pantalla, la copia de
    # seguridad de la configuración y los .xlsx de la pantalla de exportar.
    #
    # Se pone ANTES de create_window: la configuración se lee al construir la
    # ventana, y cambiarla después no tiene efecto.
    webview.settings['ALLOW_DOWNLOADS'] = True

    # ── Autorrelleno de Edge APAGADO ─────────────────────────────────────
    #
    # Con él activo, escribir el usuario en el login iba a saltos: el
    # desplegable de sugerencias de Edge se comía letras y pintaba el campo
    # de blanco. Detalle completo en desktop/autofill_webview.py. Se aplica
    # antes de create_window porque envuelve el arranque del motor.
    try:
        from desktop.autofill_webview import desactivar_autofill_webview
    except ImportError:
        from autofill_webview import desactivar_autofill_webview  # empaquetado
    desactivar_autofill_webview()

    # ── Lo que la página puede pedirle a la ventana ──────────────────────
    #
    # Pantalla completa y confirmación de cierre del runtime: ninguna de las
    # dos las puede hacer la página sola dentro de WebView2. Detalle completo
    # en desktop/puente_ventana.py.
    try:
        from desktop.puente_ventana import PuenteVentana, TEXTOS
    except ImportError:
        from puente_ventana import PuenteVentana, TEXTOS  # empaquetado
    puente = PuenteVentana()

    # ── Segundo plano: la X esconde, y hay icono junto al reloj ──────────
    #
    # Va ANTES de create_window porque envuelve el cierre de la ventana de
    # pywebview. Si no se puede montar (no es Windows, o cambió pywebview),
    # `plano` queda en None y todo sigue como antes: la ventana se ve y la X
    # cierra el programa. Nunca se crea una ventana escondida sin tener cómo
    # volver a enseñarla.
    plano = None
    sp = _modulo_segundo_plano()
    if sp is not None:
        try:
            candidato = sp.SegundoPlano(modo, instancia)
            if candidato.preparar():
                plano = candidato
        except Exception as exc:  # noqa: BLE001
            print(f"[segundo plano] No se pudo preparar: {exc}")

    try:
        destino = ({"html": html} if html
                   else {"url": url or f"http://127.0.0.1:{puerto}"})
        ventana = webview.create_window(
            titulo or TITULO,
            **destino,
            width=ANCHO,
            height=ALTO,
            min_size=(1024, 700),
            # La confirmación de cierre la activa la propia vista mientras
            # enseña el runtime (ver puente_ventana.py); en el resto del
            # programa la ventana se cierra sin preguntar, como siempre.
            confirm_close=False,
            js_api=puente,
            hidden=bool(oculto and plano is not None),
        )
        puente._enlazar(ventana)
        if plano is not None:
            plano.enlazar(ventana)
        if oculto:
            print("[segundo plano] Arranque con la ventana escondida."
                  if plano is not None else
                  "[segundo plano] Se pidió arrancar escondido, pero aquí no "
                  "se puede: la ventana se abre a la vista.")

        def tras_abrir():
            # Hilo aparte que pywebview lanza con el bucle de la interfaz ya
            # en marcha. No es daemon: tiene que terminar.
            if plano is not None:
                plano.al_arrancar()
            if al_abrir is not None:
                try:
                    al_abrir(ventana)
                except Exception as exc:  # noqa: BLE001
                    print(f"[ventana] Fallo tras abrir: {exc}")
        # ── private_mode=False: ESTO NO ES OPCIONAL ──────────────────────
        # pywebview arranca en modo privado POR DEFECTO, y eso significa que
        # WebView2 tira todo el almacenamiento del navegador al cerrar la
        # ventana: localStorage, sessionStorage, cookies. Con el valor por
        # defecto, cada arranque de la aplicación empieza en blanco.
        #
        # Se notaba en cosas como un widget importado de un ZIP que aparecía
        # vacío al reabrir: el diseño venía del servidor (y por eso seguía la
        # caja en su sitio), pero la definición del widget vivía solo en
        # localStorage y se había borrado.
        #
        # `storage_path` fija DÓNDE se guarda: en la carpeta de datos de la
        # aplicación, junto al resto de la configuración del usuario. Así se
        # respalda y se borra con todo lo demás, en vez de quedar suelto en un
        # temporal del sistema.
        try:
            from app.config.rutas import resolver_carpeta_datos
            perfil = resolver_carpeta_datos() / "navegador"
            perfil.mkdir(parents=True, exist_ok=True)
            almacen = str(perfil)
        except Exception:  # noqa: BLE001
            almacen = None    # pywebview usará su ruta por defecto

        # Caché HTTP fuera ANTES de abrir. Es lo que evita que, tras
        # actualizar, la ventana pinte el index.html de la versión anterior
        # con sus assets viejos (ver desktop/cache_webview.py). La sesión y
        # el localStorage no se tocan.
        try:
            from desktop.cache_webview import limpiar_cache_webview
        except ImportError:
            from cache_webview import limpiar_cache_webview  # empaquetado
        limpiar_cache_webview(almacen)

        # `gui=None` deja que pywebview elija el motor del sistema. En Windows
        # es WebView2 (Edge); si no estuviera, lanza y se cae al navegador.
        webview.start(func=tras_abrir, private_mode=False,
                      storage_path=almacen, localization=TEXTOS)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[ventana] No se pudo abrir la ventana nativa: {exc}")
        return False


def abrir_en_navegador(puerto: int) -> None:
    """
    Respaldo: el navegador en modo aplicación (sin barra ni pestañas).

    Se prueba Edge y Chrome con `--app=`, que es lo más parecido a una ventana
    propia. Si tampoco están, se abre el navegador por defecto: feo, pero
    funcionando — que es mejor que un programa que no arranca.
    """
    import subprocess
    import webbrowser

    url = f"http://127.0.0.1:{puerto}"

    if os.name == "nt":
        candidatos = [
            os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
            os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
            os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        ]
    else:
        # LINUX SIN ESCRITORIO. Un servidor de planta al que se entra por SSH
        # no tiene pantalla donde abrir nada: lanzar un navegador ahí solo
        # deja un error de "cannot open display" que parece un fallo del
        # programa. El backend ya está arrancado y sirviendo, que es lo que
        # importa; se dice desde dónde se abre y se sigue.
        if sys.platform.startswith("linux") and not (
                os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
            print("[ventana] Este equipo no tiene escritorio gráfico: no se "
                  "abre ningún navegador.")
            for ip in _ips_locales():
                print(f"[ventana] Ábrelo desde otro equipo de la red en "
                      f"http://{ip}:{puerto}")
            return
        import shutil

        # Los navegadores de la familia Chromium aceptan `--app=`, igual que
        # en Windows. Firefox no tiene un modo equivalente: si es el único
        # que hay, se abre como una pestaña normal más abajo.
        nombres = ("google-chrome", "google-chrome-stable", "chromium",
                   "chromium-browser", "microsoft-edge",
                   "microsoft-edge-stable", "brave-browser")
        candidatos = [r for r in (shutil.which(n) for n in nombres) if r]

    for exe in candidatos:
        if os.path.isfile(exe):
            try:
                subprocess.Popen([exe, f"--app={url}",
                                  f"--window-size={ANCHO},{ALTO}"],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return
            except OSError:
                continue
    webbrowser.open(url)


def _pagina_sin_servidor(host: str, puerto: int) -> str:
    """
    Diagnóstico para el modo visor cuando el servidor no responde.

    Sin esto, WebView2 enseña su propia página de error —en inglés, hablando
    de DNS y de proxies— y quien está delante concluye que "el programa no
    carga". El problema real casi siempre es uno de estos tres.
    """
    return f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">
<style>
 body{{font-family:"Segoe UI",system-ui,sans-serif;background:#0f172a;
      color:#e2e8f0;margin:0;padding:48px;line-height:1.6}}
 h1{{font-size:22px;margin:0 0 4px;color:#f8fafc}}
 .sub{{color:#94a3b8;margin-bottom:28px}}
 .caja{{background:#1e293b;border-left:3px solid #38bdf8;padding:16px 20px;
       border-radius:6px;margin-bottom:20px}}
 code{{background:#334155;padding:2px 7px;border-radius:4px;font-size:13px;
      color:#7dd3fc}}
 li{{margin-bottom:14px}}
</style></head><body>
<h1>No se puede contactar con el servidor</h1>
<div class="sub">Se intentó conectar con <code>{host}:{puerto}</code></div>
<div class="caja">Este equipo está en modo <strong>visor</strong>: no guarda
nada por sí mismo. Las pantallas, los widgets y los datos están en el equipo
servidor.</div>
<p><strong>Las tres causas, por orden de frecuencia:</strong></p>
<ol>
<li><strong>El servidor no está arrancado.</strong> Ábrelo en el equipo que
    hace de servidor y déjalo abierto.</li>
<li><strong>La dirección es incorrecta.</strong> El servidor muestra su IP al
    arrancar. Corrígela en <code>{_ruta_config()}</code></li>
<li><strong>El firewall bloquea el puerto.</strong> En el servidor, como
    administrador:<br><code>netsh advfirewall firewall add rule
    name="Psi Core" dir=in action=allow protocol=TCP localport={puerto}</code></li>
</ol>
<p class="sub">No hace falta cerrar esta ventana: se vuelve a intentar sola
cada pocos segundos y, en cuanto el servidor responda, se abre.</p>
</body></html>"""


def _hay_alguien(host: str, puerto: int, espera: float = 4.0) -> bool:
    """¿Responde el servidor? Se comprueba antes de abrir la ventana."""
    try:
        with socket.create_connection((host, puerto), timeout=espera):
            return True
    except OSError:
        return False


def _esperar_al_servidor(ventana, host: str, puerto: int, url: str) -> None:
    """
    Visor que arrancó sin servidor: sigue llamando y, cuando contesta, abre.

    Con el arranque junto a Windows esto pasa a ser lo NORMAL y no la
    excepción: tras un corte de luz el visor suele estar listo antes que el
    servidor, o antes de que la red del propio equipo haya levantado. Sin
    esto se quedaría para siempre en la página de «no se puede contactar».
    """
    def vigilar():
        while True:
            time.sleep(5)
            if _hay_alguien(host, puerto, espera=3.0):
                try:
                    ventana.load_url(url)
                    print(f"Psi Core · el servidor {host}:{puerto} ya "
                          "responde: se abre.")
                    return
                except Exception as exc:  # noqa: BLE001
                    print(f"[ventana] No se pudo abrir el servidor: {exc}")

    threading.Thread(target=vigilar, daemon=True,
                     name="psi-core-espera-servidor").start()


def main() -> None:
    _preparar_entorno()
    _redirigir_salida()

    modo, host_cfg, puerto_remoto = resolver_modo()

    # ---------------------------------------------------------------- #
    # Segundo plano (solo Windows): una sola copia, `--salir`, y el
    # arranque con Windows. Detalle en desktop/segundo_plano.py.
    # ---------------------------------------------------------------- #
    argv = sys.argv[1:]
    sp = _modulo_segundo_plano()
    oculto = bool(sp and sp.pide_segundo_plano(argv))
    instancia = None
    if sp is not None and sp.EN_WINDOWS:
        carpeta = os.path.dirname(_ruta_config())
        try:
            if sp.pide_salir(argv):
                # Lo usan el instalador y el desinstalador: apaga la copia
                # en marcha y espera. No arranca nada.
                limpio = sp.apagar_las_que_haya(carpeta)
                print("Psi Core · --salir: "
                      + ("no queda ninguna copia en marcha." if limpio
                         else "sigue habiendo una copia en marcha."))
                return
            instancia = sp.Instancia(modo, carpeta)
            if not instancia.tomar():
                if oculto:
                    print("Psi Core ya está en marcha; no se abre otra copia.")
                else:
                    ok = instancia.avisar("mostrar")
                    print("Psi Core ya está en marcha: "
                          + ("se enseña su ventana." if ok
                             else "no se le pudo avisar."))
                return
            sp.asegurar_inicio_con_windows(argv)
        except Exception as exc:  # noqa: BLE001
            # Un fallo aquí no puede impedir que el programa arranque.
            print(f"[segundo plano] Fallo al preparar; se sigue sin él: {exc}")
            instancia = None
    # `host_cfg` significa dos cosas distintas según el modo, y por eso se
    # renombra al usarlo: en VISOR es a dónde conectarse, en SERVIDOR es en qué
    # interfaz escuchar. Es el mismo campo del .ini porque para el usuario es
    # la misma pregunta —"¿dónde está el servidor?"— vista desde cada lado.
    host_remoto = host_cfg

    # ---------------------------------------------------------------- #
    # VISOR: no se arranca backend. Solo la ventana, apuntando a otro
    # equipo. Ni siquiera se toca la carpeta de datos local.
    # ---------------------------------------------------------------- #
    if modo == "visor":
        print(f"Psi Core · MODO VISOR -> {host_remoto}:{puerto_remoto}")
        vivo = _hay_alguien(host_remoto, puerto_remoto)
        url = f"http://{host_remoto}:{puerto_remoto}/" if vivo else ""
        diagnostico = "" if vivo else _pagina_sin_servidor(
            host_remoto, puerto_remoto)
        if not vivo:
            print("*** El servidor no responde. Se abre el diagnóstico.")

        destino = f"http://{host_remoto}:{puerto_remoto}/"
        reintento = None if vivo else (
            lambda ventana: _esperar_al_servidor(
                ventana, host_remoto, puerto_remoto, destino))
        if not abrir_ventana(0, url=url, html=diagnostico,
                             titulo=f"{TITULO} (visor)", modo="visor",
                             instancia=instancia, oculto=oculto,
                             al_abrir=reintento):
            # Sin WebView2: si el servidor está vivo se abre en el navegador;
            # si no, no hay nada que abrir y el motivo ya está impreso arriba.
            if vivo and not oculto:
                import webbrowser
                webbrowser.open(url)
                try:
                    while True:
                        time.sleep(3600)
                except KeyboardInterrupt:
                    pass
        terminar()
        return

    # ---------------------------------------------------------------- #
    # SERVIDOR: backend local + ventana. Edita, guarda y sirve.
    # ---------------------------------------------------------------- #
    _avisar_si_el_frontend_esta_viejo()

    # La interfaz sale del .ini, no de una constante. Por defecto es 0.0.0.0
    # (los visores llegan), pero quien quiera un puesto que no se publique en
    # la red pone 127.0.0.1 ahí y se acabó — que es lo que antes obligaba a
    # tener un modo `autonomo` aparte.
    host_escucha = host_cfg or "0.0.0.0"
    puerto = puerto_libre()
    servidor = arrancar_backend(puerto, host=host_escucha)

    if not esperar_backend(puerto):
        print("*** El backend no respondió a tiempo. Se abre igualmente: "
              "puede que solo esté tardando más de lo normal.")

    titulo = TITULO + ("" if host_escucha == "127.0.0.1" else " (servidor)")
    if not abrir_ventana(puerto, titulo=titulo, modo="servidor",
                         instancia=instancia, oculto=oculto):
        if oculto:
            # Arranque con Windows sin ventana propia: el servidor sigue en
            # marcha y no se le abre un navegador a nadie en la cara.
            print("[ventana] Sin ventana propia y en segundo plano: el "
                  f"servidor sigue en http://127.0.0.1:{puerto}")
        else:
            print("[ventana] Se abre en el navegador. Cierra ESTA consola "
                  "para detener Psi Core.")
            abrir_en_navegador(puerto)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass

    # Aquí se llega cuando el programa SALE («Salir» en el icono, o Windows
    # cerrándolo).
    terminar(servidor)


if __name__ == "__main__":
    main()
