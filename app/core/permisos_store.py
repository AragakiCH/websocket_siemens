# -*- coding: utf-8 -*-
"""
permisos_store.py
=================
Qué puede hacer cada cuenta EN EL RUNTIME: abrir la ventana de «Nueva
receta», escribir en un campo de receta, abrir un faceplate, ver un widget
concreto.

POR QUÉ ESTÁ AQUÍ Y NO EN LOS WIDGETS
-------------------------------------
La forma obvia de hacerlo es poner en las propiedades de cada widget quién
puede usarlo. No se hizo así a propósito: el día que a un operador se le dan
más permisos habría que ir pantalla por pantalla, widget por widget, y este
programa se queda en planta con quien no lo diseñó. Aquí los permisos son de
la CUENTA, se cambian en un solo sitio (Cuentas → Permisos en el runtime) y
valen para todas las pantallas a la vez.

DOS CLASES DE PERMISO
---------------------
1. ACCIONES. Un permiso por TIPO de cosa, no por widget: «crear recetas»
   vale para todos los botones «Nueva receta» de todos los proyectos. Es el
   catálogo `ACCIONES` de abajo. No hay que tocar ningún widget.

2. WIDGETS CONCRETOS. Para lo que no es un tipo sino ESE widget («la
   entrada de la lavadora no la ve un operador»): se elige el widget en su
   pantalla, desde Cuentas, y se marca como

       oculto      no se dibuja;
       bloqueado   se ve, pero no se puede pulsar ni escribir en él.

   Se guarda por `pantalla` + `id del widget`, aquí, no dentro del widget.

A QUIÉN SE LE DA
----------------
A una CATEGORÍA (Administradores, Usuarios, Invitado) y, encima, a una
CUENTA concreta. Lo de la cuenta manda sobre lo de su categoría: así «a
Juan, que es Usuarios, déjale además cargar recetas» es un interruptor en
su ficha, sin cambiarle la categoría ni inventar una nueva.

El Supervisor lo puede todo, siempre. No se puede recortar, igual que no se
puede borrar al último Supervisor: es la cuenta con la que se arregla
cualquier error de configuración de este mismo fichero.

QUÉ SE GUARDA
-------------
Solo lo que se APARTA de lo de fábrica (`por_defecto` en el catálogo). Un
fichero vacío —o que no existe— es el comportamiento de siempre. Por eso
añadir mañana una acción al catálogo no obliga a migrar nada: nace con su
valor de fábrica para todo el mundo.

    datos/permisos.json
    {
      "version": 1,
      "revision": 7,
      "categorias": {
        "Usuarios": {
          "acciones": {"receta.cargar": true},
          "widgets":  {"linea_3": {"w_17": "oculto", "w_22": "bloqueado"}}
        }
      },
      "cuentas": {
        "jmendoza": {"acciones": {"receta.crear": true}, "widgets": {}}
      }
    }

Las cuentas van por NOMBRE de usuario, en minúsculas. No llevan la base de
datos: quien entra como `jmendoza` es `jmendoza` para esto, entre por la
base que entre.

DÓNDE SE APLICA
---------------
* En el servidor, lo que mueve algo: escribir en el PLC, crear / modificar
  / eliminar un Data record de receta, reconocer una alarma. Esconder un
  botón no es seguridad; quien mande la petición a mano se lleva un 403.
* En la pantalla, lo que es de la pantalla: que la ventana no se abra, que
  el campo no admita teclado, que el widget no se dibuje.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.auth_manager import ROLES

logger = logging.getLogger("permisos_store")

NOMBRE_FICHERO = "permisos.json"
VERSION = 1

#: La categoría que no se puede recortar.
ROL_TOTAL = "Supervisor"

#: Categorías que SÍ se configuran, de más a menos permisos.
ROLES_CONFIGURABLES: List[str] = [r for r in ROLES if r != ROL_TOTAL]

#: Estados de un widget concreto. `normal` solo tiene sentido en una CUENTA:
#: es «a esta persona NO le apliques lo que diga su categoría».
ESTADOS_WIDGET = ("oculto", "bloqueado", "normal")

_ARRIBA = ["Supervisor", "Administradores"]
_OPERA = ["Supervisor", "Administradores", "Usuarios"]

#: El catálogo de acciones, en el orden en que se enseñan.
#:
#: `por_defecto` es quién la tiene de fábrica. Son los que ya podían antes de
#: que existiera este fichero, con una excepción pedida desde planta: crear y
#: guardar recetas bastaba con ser `Usuarios`; ahora un operador no puede
#: hasta que alguien se lo dé.
ACCIONES: List[Dict[str, Any]] = [
    {"clave": "receta.crear", "grupo": "Recetas",
     "nombre": "Crear recetas",
     "detalle": "Abrir «Nueva receta» y guardar un Data record nuevo.",
     "por_defecto": _ARRIBA},
    {"clave": "receta.guardar", "grupo": "Recetas",
     "nombre": "Guardar y modificar recetas",
     "detalle": "Abrir «Guardar receta» y escribir encima de un Data "
                "record que ya existe.",
     "por_defecto": _ARRIBA},
    {"clave": "receta.cargar", "grupo": "Recetas",
     "nombre": "Cargar recetas",
     "detalle": "Abrir «Cargar receta» y enviar sus valores al PLC.",
     "por_defecto": _ARRIBA},
    {"clave": "receta.eliminar", "grupo": "Recetas",
     "nombre": "Eliminar recetas",
     "detalle": "Abrir «Eliminar receta» y borrar un Data record.",
     "por_defecto": _ARRIBA},
    {"clave": "receta.escribir", "grupo": "Recetas",
     "nombre": "Escribir en los campos de receta",
     "detalle": "Teclear en un «Campo de receta» y usar «Aplicar todos».",
     "por_defecto": _ARRIBA},
    {"clave": "plc.escribir", "grupo": "Operación",
     "nombre": "Operar: escribir en el PLC",
     "detalle": "Botones, entradas y demás widgets que mandan un valor al "
                "PLC (los de receta van aparte, arriba).",
     "por_defecto": _ARRIBA},
    {"clave": "faceplate.abrir", "grupo": "Operación",
     "nombre": "Abrir faceplates",
     "detalle": "Abrir la ventana de detalle de un equipo.",
     "por_defecto": list(ROLES)},
    {"clave": "alarma.reconocer", "grupo": "Operación",
     "nombre": "Reconocer alarmas",
     "detalle": "Reconocer una alarma o todas las pendientes.",
     "por_defecto": _OPERA},
]

CLAVES = [a["clave"] for a in ACCIONES]
_POR_CLAVE = {a["clave"]: a for a in ACCIONES}

#: Topes, para que un fichero o una petición de fuera no puedan traer
#: cualquier cosa.
MAX_PANTALLAS = 2000
MAX_WIDGETS_POR_PANTALLA = 5000
LARGO_MAX_ID = 120


class ErrorPermisos(Exception):
    """Fallo de validación, con el mensaje ya listo para enseñar."""

    def __init__(self, mensaje: str, codigo: int = 400) -> None:
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.codigo = codigo


def de_fabrica(categoria: str, clave: str) -> bool:
    """Lo que vale una acción para una categoría si nadie ha tocado nada."""
    if categoria == ROL_TOTAL:
        return True
    accion = _POR_CLAVE.get(clave)
    return bool(accion and categoria in accion["por_defecto"])


def _limpiar_acciones(bruto: Any) -> Dict[str, bool]:
    """`{clave: bool}` con solo las claves del catálogo y valores sí/no."""
    salida: Dict[str, bool] = {}
    if not isinstance(bruto, dict):
        return salida
    for clave, valor in bruto.items():
        if clave in _POR_CLAVE and isinstance(valor, bool):
            salida[clave] = valor
    return salida


def _id_valido(texto: Any) -> bool:
    return (isinstance(texto, str) and 0 < len(texto) <= LARGO_MAX_ID
            and "\n" not in texto and "\r" not in texto)


def _limpiar_widgets(bruto: Any, con_normal: bool) -> Dict[str, Dict[str, str]]:
    """
    `{pantalla: {widget: estado}}`, sin entradas vacías.

    `con_normal` = se admite el estado `normal` (solo en una cuenta: es lo
    que levanta para esa persona una restricción de su categoría). En una
    categoría, «normal» es lo mismo que no estar, así que se descarta.
    """
    salida: Dict[str, Dict[str, str]] = {}
    if not isinstance(bruto, dict):
        return salida
    for pantalla, widgets in list(bruto.items())[:MAX_PANTALLAS]:
        if not _id_valido(pantalla) or not isinstance(widgets, dict):
            continue
        dentro: Dict[str, str] = {}
        for wid, estado in list(widgets.items())[:MAX_WIDGETS_POR_PANTALLA]:
            if not _id_valido(wid) or estado not in ESTADOS_WIDGET:
                continue
            if estado == "normal" and not con_normal:
                continue
            dentro[wid] = estado
        if dentro:
            salida[pantalla] = dentro
    return salida


def _nombre_cuenta(usuario: Any) -> str:
    return str(usuario or "").strip().lower()


class PermisosStore:
    """Los permisos del runtime, en memoria y en `datos/permisos.json`."""

    def __init__(self, carpeta: Optional[str] = None) -> None:
        if carpeta:
            self.carpeta = Path(carpeta)
        else:
            try:
                from app.config.rutas import resolver_carpeta_datos
                self.carpeta = resolver_carpeta_datos()
            except Exception:  # noqa: BLE001
                self.carpeta = Path("datos")
        self.carpeta.mkdir(parents=True, exist_ok=True)
        self.ruta = self.carpeta / NOMBRE_FICHERO
        self._lock = threading.Lock()
        self._revision = 0
        self._categorias: Dict[str, Dict[str, Any]] = {}
        self._cuentas: Dict[str, Dict[str, Any]] = {}
        self._cargar()

    # ------------------------------------------------------------------ #
    # Disco
    # ------------------------------------------------------------------ #
    def _cargar(self) -> None:
        if not self.ruta.is_file():
            return
        try:
            doc = json.loads(self.ruta.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            # Un fichero corrupto no puede impedir que arranque el HMI. Se
            # sigue con lo de fábrica, que es lo más restrictivo para un
            # operador: no se abre nada que antes estuviera cerrado.
            logger.error("No se pudo leer %s (%s). Se usan los permisos de "
                         "fábrica.", self.ruta, exc)
            return
        if not isinstance(doc, dict):
            return
        try:
            self._revision = int(doc.get("revision") or 0)
        except (TypeError, ValueError):
            self._revision = 0
        for cat, d in (doc.get("categorias") or {}).items():
            if cat in ROLES_CONFIGURABLES and isinstance(d, dict):
                self._categorias[cat] = {
                    "acciones": _limpiar_acciones(d.get("acciones")),
                    "widgets": _limpiar_widgets(d.get("widgets"), False),
                }
        for usuario, d in (doc.get("cuentas") or {}).items():
            nombre = _nombre_cuenta(usuario)
            if nombre and isinstance(d, dict):
                entrada = {
                    "acciones": _limpiar_acciones(d.get("acciones")),
                    "widgets": _limpiar_widgets(d.get("widgets"), True),
                }
                if entrada["acciones"] or entrada["widgets"]:
                    self._cuentas[nombre] = entrada

    def _guardar(self) -> None:
        """Entero, a un temporal y renombrado: un corte no lo deja a medias."""
        self._revision += 1
        doc = {
            "version": VERSION,
            "revision": self._revision,
            "categorias": {c: d for c, d in self._categorias.items()
                           if d["acciones"] or d["widgets"]},
            "cuentas": self._cuentas,
        }
        tmp = self.ruta.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.ruta)

    # ------------------------------------------------------------------ #
    # Lectura
    # ------------------------------------------------------------------ #
    @property
    def revision(self) -> int:
        return self._revision

    def personalizado(self) -> bool:
        """¿Alguien ha cambiado algo, o está todo de fábrica?"""
        with self._lock:
            return bool(self._cuentas) or any(
                d["acciones"] or d["widgets"]
                for d in self._categorias.values())

    def _acciones_de_categoria(self, categoria: str) -> Dict[str, bool]:
        propias = (self._categorias.get(categoria) or {}).get("acciones") or {}
        return {c: (True if categoria == ROL_TOTAL
                    else propias.get(c, de_fabrica(categoria, c)))
                for c in CLAVES}

    def puede(self, categoria: str, usuario: str, clave: str) -> bool:
        """¿Esta cuenta puede hacer esto? Lo que no está en el catálogo, no."""
        if clave not in _POR_CLAVE:
            return False
        if categoria == ROL_TOTAL:
            return True
        with self._lock:
            de_cuenta = (self._cuentas.get(_nombre_cuenta(usuario)) or {}) \
                .get("acciones") or {}
            if clave in de_cuenta:
                return de_cuenta[clave]
            propias = (self._categorias.get(categoria) or {}) \
                .get("acciones") or {}
            return propias.get(clave, de_fabrica(categoria, clave))

    def efectivo(self, categoria: str, usuario: str) -> Dict[str, Any]:
        """
        Lo que le toca a UNA cuenta, ya resuelto: categoría + lo suyo.

        Es lo que recibe la pantalla al entrar (`GET /auth/me`). `widgets`
        trae solo lo que está oculto o bloqueado: lo normal no viaja.
        """
        if categoria == ROL_TOTAL:
            return {"acciones": {c: True for c in CLAVES}, "widgets": {},
                    "revision": self._revision}
        with self._lock:
            acciones = self._acciones_de_categoria(categoria)
            cuenta = self._cuentas.get(_nombre_cuenta(usuario)) or {}
            acciones.update(cuenta.get("acciones") or {})

            widgets: Dict[str, Dict[str, str]] = {}
            de_cat = (self._categorias.get(categoria) or {}).get("widgets") or {}
            for pantalla, dentro in de_cat.items():
                widgets[pantalla] = dict(dentro)
            for pantalla, dentro in (cuenta.get("widgets") or {}).items():
                destino = widgets.setdefault(pantalla, {})
                for wid, estado in dentro.items():
                    if estado == "normal":
                        destino.pop(wid, None)
                    else:
                        destino[wid] = estado
            widgets = {p: d for p, d in widgets.items() if d}
            return {"acciones": acciones, "widgets": widgets,
                    "revision": self._revision}

    def documento(self) -> Dict[str, Any]:
        """Todo, para la vista de Cuentas."""
        with self._lock:
            categorias = {}
            for cat in ROLES:
                propio = self._categorias.get(cat) or {}
                categorias[cat] = {
                    "fija": cat == ROL_TOTAL,
                    # Lo que vale HOY cada acción para esta categoría...
                    "acciones": self._acciones_de_categoria(cat),
                    # ...y lo que valdría si se quitara lo cambiado.
                    "de_fabrica": {c: de_fabrica(cat, c) for c in CLAVES},
                    "widgets": {p: dict(d) for p, d in
                                (propio.get("widgets") or {}).items()},
                }
            cuentas = {u: {"acciones": dict(d.get("acciones") or {}),
                           "widgets": {p: dict(w) for p, w in
                                       (d.get("widgets") or {}).items()}}
                       for u, d in self._cuentas.items()}
            return {"version": VERSION, "revision": self._revision,
                    "roles": list(ROLES), "catalogo": ACCIONES,
                    "estados_widget": list(ESTADOS_WIDGET),
                    "categorias": categorias, "cuentas": cuentas}

    def de_cuenta(self, usuario: str) -> Dict[str, Any]:
        """Lo propio de una cuenta (vacío si no tiene nada suyo)."""
        with self._lock:
            d = self._cuentas.get(_nombre_cuenta(usuario)) or {}
            return {"acciones": dict(d.get("acciones") or {}),
                    "widgets": {p: dict(w) for p, w in
                                (d.get("widgets") or {}).items()}}

    # ------------------------------------------------------------------ #
    # Escritura
    # ------------------------------------------------------------------ #
    def fijar_categoria(self, categoria: str, acciones: Any = None,
                        widgets: Any = None) -> Dict[str, Any]:
        """
        Sustituye lo de una categoría. `None` = esa mitad no se toca.

        De las acciones solo se guarda lo que se aparta de lo de fábrica: si
        mañana cambia el valor de fábrica de algo que aquí nadie tocó, esta
        instalación lo recibe en vez de quedarse con una copia vieja.
        """
        if categoria == ROL_TOTAL:
            raise ErrorPermisos(
                "Los permisos del Supervisor no se pueden recortar: es la "
                "cuenta con la que se arregla cualquier otra.", 409)
        if categoria not in ROLES_CONFIGURABLES:
            raise ErrorPermisos(f"No existe la categoría '{categoria}'.", 404)
        with self._lock:
            actual = self._categorias.setdefault(
                categoria, {"acciones": {}, "widgets": {}})
            if acciones is not None:
                limpias = _limpiar_acciones(acciones)
                actual["acciones"] = {
                    c: v for c, v in limpias.items()
                    if v != de_fabrica(categoria, c)}
            if widgets is not None:
                actual["widgets"] = _limpiar_widgets(widgets, False)
            self._guardar()
        return self.documento()

    def fijar_cuenta(self, usuario: str, acciones: Any = None,
                     widgets: Any = None) -> Dict[str, Any]:
        """
        Sustituye lo propio de una cuenta. `None` = esa mitad no se toca.

        En una cuenta se guarda TODO lo que se mande, coincida o no con su
        categoría: «a Juan, sí» tiene que seguir siendo sí aunque mañana a
        los Usuarios se les quite.
        """
        nombre = _nombre_cuenta(usuario)
        if not nombre or len(nombre) > LARGO_MAX_ID:
            raise ErrorPermisos("Falta el nombre de la cuenta.")
        with self._lock:
            actual = self._cuentas.get(nombre) or {"acciones": {},
                                                   "widgets": {}}
            if acciones is not None:
                actual["acciones"] = _limpiar_acciones(acciones)
            if widgets is not None:
                actual["widgets"] = _limpiar_widgets(widgets, True)
            if actual["acciones"] or actual["widgets"]:
                self._cuentas[nombre] = actual
            else:
                self._cuentas.pop(nombre, None)
            self._guardar()
        return self.documento()

    def quitar_cuenta(self, usuario: str) -> bool:
        """Olvida lo propio de una cuenta (al borrarla). `True` si tenía."""
        nombre = _nombre_cuenta(usuario)
        with self._lock:
            if nombre not in self._cuentas:
                return False
            del self._cuentas[nombre]
            self._guardar()
            return True

    def renombrar_cuenta(self, viejo: str, nuevo: str) -> bool:
        """Lo propio de una cuenta sigue a la cuenta cuando cambia de nombre."""
        a, b = _nombre_cuenta(viejo), _nombre_cuenta(nuevo)
        with self._lock:
            if not a or not b or a == b or a not in self._cuentas:
                return False
            self._cuentas[b] = self._cuentas.pop(a)
            self._guardar()
            return True

    def restablecer(self) -> Dict[str, Any]:
        """Todo de fábrica otra vez."""
        with self._lock:
            self._categorias = {}
            self._cuentas = {}
            self._guardar()
        return self.documento()

    # ------------------------------------------------------------------ #
    # Viajar con un proyecto
    # ------------------------------------------------------------------ #
    def para_exportar(self, pantallas: List[str]) -> Dict[str, Any]:
        """
        Lo que se lleva un proyecto exportado.

        Las ACCIONES, enteras (son de la instalación, pero quien se lleva un
        proyecto a la planta espera que el operador pueda allí lo mismo que
        en su mesa). De los WIDGETS, solo los de las pantallas de ESE
        proyecto: los de otros no son suyos.
        """
        suyas = set(pantallas)

        def recorte(w: Dict[str, Dict[str, str]]) -> Dict[str, Dict[str, str]]:
            return {p: dict(d) for p, d in w.items() if p in suyas}

        with self._lock:
            categorias = {}
            for cat, d in self._categorias.items():
                entrada = {"acciones": dict(d["acciones"]),
                           "widgets": recorte(d["widgets"])}
                if entrada["acciones"] or entrada["widgets"]:
                    categorias[cat] = entrada
            cuentas = {}
            for usuario, d in self._cuentas.items():
                entrada = {"acciones": dict(d["acciones"]),
                           "widgets": recorte(d["widgets"])}
                if entrada["acciones"] or entrada["widgets"]:
                    cuentas[usuario] = entrada
        if not categorias and not cuentas:
            return {}
        return {"version": VERSION, "categorias": categorias,
                "cuentas": cuentas}

    def importar(self, doc: Any, mapa_pantallas: Dict[str, str],
                 pantallas_nuevas: List[str]) -> Dict[str, Any]:
        """
        Mete lo que trae un proyecto importado. NUNCA pisa lo de aquí.

          * Widgets: los de las pantallas que acaban de nacer (con el id que
            les haya tocado aquí). Son pantallas nuevas, así que no hay nada
            con lo que chocar.
          * Acciones de una categoría: solo si AQUÍ nadie ha tocado todavía
            las de esa categoría. Si ya se configuraron, mandan las de aquí.
          * Acciones de una cuenta: solo si esa cuenta no tiene aquí las
            suyas.

        Devuelve qué entró y qué se respetó, para poder decirlo.
        """
        r = {"widgets": 0, "categorias": [], "categorias_respetadas": [],
             "cuentas": [], "cuentas_respetadas": []}
        if not isinstance(doc, dict):
            return r
        nuevas = set(pantallas_nuevas)

        def traducir(w: Dict[str, Dict[str, str]]) -> Dict[str, Dict[str, str]]:
            salida: Dict[str, Dict[str, str]] = {}
            for pantalla, dentro in w.items():
                aqui = mapa_pantallas.get(pantalla, pantalla)
                if aqui in nuevas:
                    salida[aqui] = dict(dentro)
            return salida

        cambio = False
        with self._lock:
            for cat, d in (doc.get("categorias") or {}).items():
                if cat not in ROLES_CONFIGURABLES or not isinstance(d, dict):
                    continue
                actual = self._categorias.setdefault(
                    cat, {"acciones": {}, "widgets": {}})
                acciones = {c: v for c, v in
                            _limpiar_acciones(d.get("acciones")).items()
                            if v != de_fabrica(cat, c)}
                if acciones:
                    if actual["acciones"]:
                        if actual["acciones"] != acciones:
                            r["categorias_respetadas"].append(cat)
                    else:
                        actual["acciones"] = acciones
                        r["categorias"].append(cat)
                        cambio = True
                widgets = traducir(_limpiar_widgets(d.get("widgets"), False))
                for pantalla, dentro in widgets.items():
                    actual["widgets"].setdefault(pantalla, {}).update(dentro)
                    r["widgets"] += len(dentro)
                    cambio = True
            for usuario, d in (doc.get("cuentas") or {}).items():
                nombre = _nombre_cuenta(usuario)
                if not nombre or not isinstance(d, dict):
                    continue
                actual = self._cuentas.get(nombre) or {"acciones": {},
                                                       "widgets": {}}
                acciones = _limpiar_acciones(d.get("acciones"))
                if acciones:
                    if actual["acciones"]:
                        if actual["acciones"] != acciones:
                            r["cuentas_respetadas"].append(nombre)
                    else:
                        actual["acciones"] = acciones
                        r["cuentas"].append(nombre)
                        cambio = True
                widgets = traducir(_limpiar_widgets(d.get("widgets"), True))
                for pantalla, dentro in widgets.items():
                    actual["widgets"].setdefault(pantalla, {}).update(dentro)
                    r["widgets"] += len(dentro)
                    cambio = True
                if actual["acciones"] or actual["widgets"]:
                    self._cuentas[nombre] = actual
            if cambio:
                self._guardar()
        return r

    def olvidar_pantallas(self, pantallas: List[str]) -> int:
        """
        Quita lo guardado de unas pantallas que ya no existen.

        Sin esto, borrar un proyecto dejaría aquí sus widgets para siempre;
        y si mañana nace una pantalla con el mismo id, heredaría las
        restricciones de otra.
        """
        fuera = set(pantallas)
        if not fuera:
            return 0
        quitadas = 0
        with self._lock:
            for d in list(self._categorias.values()) + list(self._cuentas.values()):
                for pantalla in [p for p in d["widgets"] if p in fuera]:
                    quitadas += len(d["widgets"].pop(pantalla))
            for nombre in [u for u, d in self._cuentas.items()
                           if not d["acciones"] and not d["widgets"]]:
                del self._cuentas[nombre]
            if quitadas:
                self._guardar()
        return quitadas
