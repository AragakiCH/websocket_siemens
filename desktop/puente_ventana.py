# -*- coding: utf-8 -*-
"""
puente_ventana.py
=================
Lo que la PÁGINA puede pedirle a la VENTANA de escritorio que la contiene.

POR QUÉ HACE FALTA
------------------
En la ventana propia del programa (WebView2 dentro de pywebview) hay dos
cosas que la página no puede hacer por sí sola y que en un navegador sí:

  1. PANTALLA COMPLETA. El botón de la vista previa llama a
     `document.documentElement.requestFullscreen()`. En un navegador, eso
     pone la ventana a pantalla completa. Dentro de WebView2 la página solo
     AVISA de que quiere pantalla completa (`ContainsFullScreenElement`) y
     es el programa anfitrión quien tiene que agrandar su ventana; pywebview
     no atiende ese aviso, así que el botón no hacía nada que se viera: la
     ventana seguía con su marco, su título y su tamaño.

  2. CONFIRMAR EL CIERRE. Con el runtime (la vista previa) en la ventana
     del programa, cerrar la ventana por descuido deja la planta sin
     pantalla. La página no puede preguntar «¿seguro?» al pulsar la X de
     una ventana nativa; la ventana sí.

CÓMO SE USA
-----------
Se pasa una instancia como `js_api` al crear la ventana. pywebview publica
sus métodos PÚBLICOS en la página como `window.pywebview.api.<método>()`
(devuelven una promesa) y avisa con el evento `pywebviewready` cuando ya
se pueden llamar. La vista los usa desde `frontend/src/utils/escritorio.ts`;
en un navegador normal ese objeto no existe y la vista sigue como siempre.

Todo lo que no es un método público lleva guion bajo A PROPÓSITO: pywebview
recorre los atributos públicos del objeto para publicarlos, y la ventana no
debe quedar a la vista de la página.

El texto de la pregunta de cierre se da en `webview.start(localization=…)`
con `TEXTOS`; los botones (Aceptar / Cancelar) los pone Windows en su idioma.
"""
from __future__ import annotations

import threading

# Para `webview.start(localization=TEXTOS)`.
TEXTOS = {"global.quitConfirmation": "¿Seguro que quieres cerrar PSI CORE?"}


class PuenteVentana:
    """El `js_api` de la ventana. Ver el encabezado del módulo."""

    def __init__(self) -> None:
        self._ventana = None
        self._completa = False
        self._candado = threading.Lock()

    def _enlazar(self, ventana) -> None:
        """La ventana que gobierna (lo que devuelve `webview.create_window`)."""
        self._ventana = ventana

    # ------------------------------------------------------------------ #
    # Lo que ve la página
    # ------------------------------------------------------------------ #
    def pantalla_completa(self, activar=None) -> bool:
        """
        Pone o quita la pantalla completa de la VENTANA. Sin argumento (o
        con `None`), alterna. Devuelve cómo queda.
        """
        with self._candado:
            ventana = self._ventana
            if ventana is None:
                return False
            quiere = (not self._completa) if activar is None else bool(activar)
            if quiere != self._completa:
                try:
                    ventana.toggle_fullscreen()
                    self._completa = quiere
                except Exception as exc:  # noqa: BLE001
                    print(f"[ventana] No se pudo cambiar la pantalla completa: {exc}")
            return self._completa

    def confirmar_cierre(self, activo=True) -> bool:
        """
        Con `activo`, cerrar la ventana pregunta antes («¿Seguro que quieres
        cerrar PSI CORE?»). La vista lo activa mientras enseña el runtime y
        lo quita al salir de él. Devuelve cómo queda.
        """
        ventana = self._ventana
        if ventana is None:
            return False
        try:
            ventana.confirm_close = bool(activo)
        except Exception as exc:  # noqa: BLE001
            print(f"[ventana] No se pudo cambiar la confirmación de cierre: {exc}")
        return bool(getattr(ventana, "confirm_close", False))

    def estado(self) -> dict:
        """Cómo está la ventana ahora (para una página recién cargada)."""
        ventana = self._ventana
        return {
            "pantalla_completa": bool(self._completa),
            "confirmar_cierre": bool(getattr(ventana, "confirm_close", False)),
        }
