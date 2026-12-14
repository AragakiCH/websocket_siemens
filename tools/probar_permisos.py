#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probar_permisos.py
==================
Prueba los PERMISOS DEL RUNTIME (Cuentas → «Permisos en el runtime») contra
un backend REAL, en un entorno aislado que se borra al terminar.

    python tools/probar_permisos.py

QUÉ COMPRUEBA
-------------
Que lo que un Supervisor decide en Cuentas se cumple EN EL SERVIDOR, que es
donde cuenta: que la ventana de «Nueva receta» no se abra es comodidad; que
un operador sin permiso no pueda guardar una receta aunque mande la petición
a mano, es esto.

  1. DE FÁBRICA.   Un operador (Usuarios) no crea ni modifica recetas ni
                   escribe en el PLC; un Supervisor lo puede todo.
  2. QUIÉN CAMBIA. Un Administrador lo ve; solo un Supervisor lo cambia; al
                   Supervisor no se le puede recortar nada.
  3. RECETAS.      Crear, modificar y eliminar un Data record piden cada uno
                   su permiso, y darlo a la categoría se aplica al instante.
  4. POR CUENTA.   Lo de una cuenta manda sobre lo de su categoría, en los
                   dos sentidos, sin afectar a sus compañeros.
  5. ESCRIBIR.     Con «Escribir en los campos de receta» se puede escribir
                   en un tag que es elemento de una receta y en ningún otro;
                   para el resto hace falta «Operar».
  6. ALARMAS.      Reconocer es un permiso más.
  7. WIDGETS.      Ocultos y bloqueados por categoría; a una cuenta se le
                   puede levantar lo de su categoría.
  8. CUENTAS.      Renombrar una cuenta se lleva sus permisos; borrarla los
                   quita.
  9. PROYECTO.     Los widgets restringidos viajan con el proyecto exportado
                   y entran, al importarlo, para las pantallas nuevas; lo que
                   ya estaba configurado aquí no se pisa. Borrar el proyecto
                   se lleva los suyos.
 10. REINICIO.     Lo configurado sigue ahí al volver a arrancar.

No toca tu .env, ni tu base de datos, ni tus PLCs: usa PLC_DATOS_DIR y una
SQLite temporal. No hay PLC: de una escritura solo se mira si la PARA el
permiso (403 con su mensaje) o pasa de ahí.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent

# Contra qué motor se prueba: SQLite por defecto, o el PostgreSQL de
# `PSI_PRUEBAS_PG` (ver tools/_motor_pruebas.py).
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _motor_pruebas as mp  # noqa: E402
PUERTO = 8096
BASE = f"http://127.0.0.1:{PUERTO}"
tmp = Path(tempfile.mkdtemp(prefix="permisos_"))
env = os.environ.copy()
env.update(
    PLC_AUTOSTART_PLCS="false", PLC_DISCOVERY_ENABLED="false",
    PLC_AUTH_REQUERIDA="true", PLC_AI_ENABLED="false",
    PLC_DATOS_DIR=str(tmp / "datos"), PLC_MIGRAR_DATOS="false",
    # El proyecto delante, y DESPUÉS lo que ya hubiera: quien tenga las
    # dependencias en una carpeta aparte (PYTHONPATH) no las pierde.
    PYTHONPATH=os.pathsep.join(
        x for x in (str(RAIZ), os.environ.get("PYTHONPATH", "")) if x),
    PYTHONWARNINGS="ignore")

# Sin proxy: es localhost.
_abre = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def arrancar() -> subprocess.Popen:
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PUERTO),
         "--host", "127.0.0.1", "--log-level", "error"],
        cwd=str(tmp), env=env,
        stdout=open(tmp / "s.log", "a"), stderr=subprocess.STDOUT)
    for _ in range(80):
        try:
            _abre.open(BASE + "/auth/estado", timeout=2)
            return p
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    raise SystemExit("El servidor de pruebas no arranca. Mira " + str(tmp / "s.log"))


def llamar(metodo, ruta, cuerpo=None, token=None):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    r = urllib.request.Request(BASE + ruta, data=datos, method=metodo,
                               headers={"Content-Type": "application/json"})
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with _abre.open(r, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        txt = e.read().decode()
        try:
            return e.code, json.loads(txt)
        except Exception:  # noqa: BLE001
            return e.code, txt[:400]


class Cuenta:
    """Una sesión: `c("GET", "/ruta")`."""

    def __init__(self, usuario, clave):
        s, r = llamar("POST", "/auth/login", {"usuario": usuario, "password": clave})
        assert s == 200, (usuario, s, r)
        self.token = r["token"]

    def __call__(self, metodo, ruta, cuerpo=None):
        return llamar(metodo, ruta, cuerpo, self.token)

    def runtime(self):
        return self("GET", "/auth/me")[1]["runtime"]


F = 0


def ck(d, c, x=""):
    global F
    print(("  OK    " if c else "  FALLA ") + d + (f"   {x}" if x else ""))
    if not c:
        F += 1


def main() -> int:
    proceso = arrancar()
    try:
        return pruebas(proceso)
    finally:
        for p in procesos:
            p.terminate()
        mp.borrar_bases_sync()


procesos = []


def pruebas(proceso) -> int:
    procesos.append(proceso)
    db = str(tmp / "d.db")
    llamar("POST", "/db/provision", mp.provision(db))
    llamar("POST", "/db", mp.conexion(db, "local"))
    llamar("POST", "/auth/registro", {"usuario": "hugo", "password": "Planta2026!"})
    sup = Cuenta("hugo", "Planta2026!")
    CLAVE = "Operador2026!"
    for u, cat in (("jefe", "Administradores"), ("oper", "Usuarios"),
                   ("oper2", "Usuarios"), ("visita", "Invitado")):
        s, r = sup("POST", "/auth/usuarios", {"usuario": u, "password": CLAVE, "categoria": cat})
        assert s == 200, (u, s, r)
    jefe, oper, oper2, visita = (Cuenta(u, CLAVE) for u in ("jefe", "oper", "oper2", "visita"))

    # Una receta con dos elementos (uno con tag) y un proyecto con un widget.
    rid = sup("POST", "/crud/recetas", {"nombre": "LAZOS", "nombre_visible": "LAZOS", "numero": 1})[1]["id"]
    e1 = sup("POST", "/crud/receta_elementos", {
        "receta_id": rid, "nombre": "sp", "nombre_visible": "sp", "tag": "PLC_1|DB1.sp", "orden": 0})[1]["id"]
    sup("POST", "/proyectos", {"proyecto_id": "linea", "nombre": "Línea"})
    pant = sup("GET", "/pantallas?proyecto=linea")[1]["pantallas"][0]["project_id"]
    widgets = [{"id": f"w{i}", "kind": "text", "name": f"W{i}", "x": 10 * i, "y": 10,
                "width": 80, "height": 30, "text": "t", "style": {}, "visible": True,
                "enabled": True, "variableId": None, "vista": ""} for i in range(1, 4)]
    s, r = sup("PUT", f"/pantallas/{pant}", {"widgets": widgets, "forzar": True})
    assert s == 200, (s, r)

    print("\n--- 1 · De fábrica ---")
    a = oper.runtime()["acciones"]
    ck("un operador (Usuarios) no crea ni modifica recetas ni escribe; abre faceplates y reconoce alarmas",
       a == {"receta.crear": False, "receta.guardar": False, "receta.cargar": False,
             "receta.eliminar": False, "receta.escribir": False, "plc.escribir": False,
             "faceplate.abrir": True, "alarma.reconocer": True}, str(a))
    ck("Administradores y Supervisor lo tienen todo",
       all(jefe.runtime()["acciones"].values()) and all(sup.runtime()["acciones"].values()))
    a = visita.runtime()["acciones"]
    ck("un Invitado solo mira", a["faceplate.abrir"] and not a["alarma.reconocer"] and not a["plc.escribir"])

    print("\n--- 2 · Quién lo ve y quién lo cambia ---")
    ck("un operador no ve la configuración", oper("GET", "/permisos")[0] == 403)
    s, doc = jefe("GET", "/permisos")
    ck("un Administrador la ve", s == 200 and len(doc["catalogo"]) == 8)
    ck("pero no la cambia",
       jefe("PUT", "/permisos/categorias/Usuarios", {"acciones": {"receta.crear": True}})[0] == 403)
    ck("al Supervisor no se le recorta nada",
       sup("PUT", "/permisos/categorias/Supervisor", {"acciones": {"receta.crear": False}})[0] == 409)
    ck("una categoría que no existe: 404",
       sup("PUT", "/permisos/categorias/Inventada", {"acciones": {}})[0] == 404)
    ck("sin sesión: 401", llamar("GET", "/permisos/mios")[0] == 401)

    print("\n--- 3 · Recetas: crear, modificar y eliminar un Data record ---")

    def nuevo(c, nombre):
        return c("POST", "/crud/receta_registros", {
            "receta_id": rid, "nombre": nombre, "nombre_visible": nombre, "numero": 9})

    s, r = nuevo(oper, "de_oper")
    ck("operador: crear → 403, y dice qué permiso le falta", s == 403 and "Crear recetas" in str(r), f"{s}")
    reg = nuevo(jefe, "de_jefe")[1]["id"]
    val = jefe("POST", "/crud/receta_valores", {
        "receta_registro_id": reg, "receta_elemento_id": e1, "valor_num": 12.5})[1]["id"]
    ck("Administrador: crea el Data record y sus valores", bool(reg and val))
    ck("operador: modificar un valor → 403",
       oper("PATCH", f"/crud/receta_valores/{val}", {"valor_num": 99})[0] == 403)
    ck("operador: eliminar → 403", oper("DELETE", f"/crud/receta_registros/{reg}")[0] == 403)
    ck("operador: leer sí puede", oper("GET", f"/crud/receta_registros?receta_id={rid}")[0] == 200)
    s, r = sup("PUT", "/permisos/categorias/Usuarios", {"acciones": {"receta.crear": True}})
    ck("el Supervisor da «Crear recetas» a Usuarios",
       s == 200 and r["categorias"]["Usuarios"]["acciones"]["receta.crear"] is True)
    ck("el operador lo recibe sin volver a entrar", oper.runtime()["acciones"]["receta.crear"] is True)
    reg_oper = nuevo(oper, "de_oper")[1].get("id")
    ck("y ahora SÍ crea", bool(reg_oper))
    ck("pero sigue sin poder MODIFICAR (es otro permiso)",
       oper("PATCH", f"/crud/receta_valores/{val}", {"valor_num": 99})[0] == 403)

    print("\n--- 4 · A una cuenta, por encima de su categoría ---")
    sup("PUT", "/permisos/cuentas/oper", {"acciones": {"receta.eliminar": True, "receta.crear": False}})
    ck("oper: elimina (se le dio a él)", oper("DELETE", f"/crud/receta_registros/{reg_oper}")[0] == 200)
    ck("oper: ya no crea (lo suyo manda)", nuevo(oper, "otra")[0] == 403)
    reg2 = nuevo(oper2, "de_oper2")[1].get("id")
    ck("oper2, misma categoría: sigue creando", bool(reg2))
    ck("oper2: no elimina", oper2("DELETE", f"/crud/receta_registros/{reg2}")[0] == 403)

    print("\n--- 5 · Escribir en el PLC ---")

    def escribe(c, tag):
        return c("POST", "/escritura", {"escrituras": [{"plc_id": "PLC_1", "tag": tag, "valor": 1}]})

    def lo_para_el_permiso(resp):
        s_, r_ = resp
        return s_ == 403 and ("permiso" in str(r_) or "solo puede escribir" in str(r_))

    ck("operador sin permisos de escritura → 403", lo_para_el_permiso(escribe(oper2, "DB1.sp")))
    ck("Administrador: pasa el permiso (lo de después es del PLC)",
       not lo_para_el_permiso(escribe(jefe, "DB1.sp")))
    sup("PUT", "/permisos/cuentas/oper2", {"acciones": {"receta.escribir": True}})
    ck("con «Escribir en los campos de receta»: un tag que ES elemento de receta pasa",
       not lo_para_el_permiso(escribe(oper2, "DB1.sp")))
    s, r = escribe(oper2, "DB1.otra_cosa")
    ck("y uno que NO lo es → 403", s == 403 and "solo puede escribir en los campos de receta" in str(r))
    sup("PUT", "/permisos/cuentas/oper2", {"acciones": {"plc.escribir": True}})
    ck("con «Operar»: ya no lo para el permiso", not lo_para_el_permiso(escribe(oper2, "DB1.otra_cosa")))

    print("\n--- 6 · Reconocer alarmas ---")
    ck("Invitado → 403", visita("POST", "/alarmas/reconocer-todas")[0] == 403)
    ck("operador: puede", oper("POST", "/alarmas/reconocer-todas")[0] != 403)
    sup("PUT", "/permisos/categorias/Usuarios", {"acciones": {"receta.crear": True, "alarma.reconocer": False}})
    ck("si se le quita a su categoría, deja de poder", oper("POST", "/alarmas/reconocer-todas")[0] == 403)

    print("\n--- 7 · Widgets concretos ---")
    s, r = sup("PUT", "/permisos/categorias/Usuarios", {"widgets": {
        pant: {"w1": "oculto", "w2": "bloqueado", "w3": "normal", "x" * 300: "oculto"}, "": {"a": "oculto"}}})
    ck("se guardan «oculto» y «bloqueado»; lo que no vale se descarta",
       s == 200 and r["categorias"]["Usuarios"]["widgets"] == {pant: {"w1": "oculto", "w2": "bloqueado"}})
    ck("cambiar los widgets no toca las acciones",
       r["categorias"]["Usuarios"]["acciones"]["receta.crear"] is True)
    ck("el operador los recibe", oper.runtime()["widgets"] == {pant: {"w1": "oculto", "w2": "bloqueado"}})
    ck("Administradores y Supervisor, ninguno",
       jefe.runtime()["widgets"] == {} and sup.runtime()["widgets"] == {})
    sup("PUT", "/permisos/cuentas/oper", {"widgets": {pant: {"w1": "normal", "w3": "oculto"}}})
    ck("a una cuenta se le LEVANTA lo de su categoría («normal») y se le añade lo suyo",
       oper.runtime()["widgets"] == {pant: {"w2": "bloqueado", "w3": "oculto"}}, str(oper.runtime()["widgets"]))
    ck("sin perder sus acciones", oper.runtime()["acciones"]["receta.eliminar"] is True)
    ck("a su compañero le sigue aplicando lo de la categoría",
       oper2.runtime()["widgets"] == {pant: {"w1": "oculto", "w2": "bloqueado"}})

    print("\n--- 8 · Renombrar y borrar una cuenta ---")
    s, r = sup("PATCH", "/auth/usuarios/oper", {"nuevo_usuario": "operador.uno"})
    doc = sup("GET", "/permisos")[1]
    ck("al renombrarla, sus permisos propios la siguen",
       s == 200 and "operador.uno" in doc["cuentas"] and "oper" not in doc["cuentas"])
    sup("DELETE", "/auth/usuarios/operador.uno")
    ck("al borrarla, se van con ella", "operador.uno" not in sup("GET", "/permisos")[1]["cuentas"])

    print("\n--- 9 · Viajan con el proyecto ---")
    s, exp = sup("GET", "/proyectos/linea/exportar")
    ck("el proyecto exportado lleva los widgets restringidos de SUS pantallas",
       s == 200 and exp["permisos"]["categorias"]["Usuarios"]["widgets"] == {pant: {"w1": "oculto", "w2": "bloqueado"}})
    s, imp = sup("POST", "/proyectos/importar", exp)
    nueva = (imp.get("renombradas") or {}).get(pant, pant) if isinstance(imp, dict) else ""
    ck("al importarlo entran para las pantallas nuevas, con el id que tienen aquí",
       s == 200 and imp["permisos"]["widgets"] == 2 and nueva != pant
       and oper2.runtime()["widgets"].get(nueva) == {"w1": "oculto", "w2": "bloqueado"}, str(imp.get("permisos")))
    ck("las acciones ya configuradas aquí no se pisan",
       sup("GET", "/permisos")[1]["categorias"]["Usuarios"]["acciones"]["alarma.reconocer"] is False)
    sup("DELETE", f"/proyectos/{imp['proyecto_id']}")
    ck("al borrar el proyecto, sus restricciones se van", nueva not in oper2.runtime()["widgets"])

    print("\n--- 10 · Tras reiniciar ---")
    proceso.terminate()
    proceso.wait(timeout=20)
    procesos.clear()
    procesos.append(arrancar())
    oper2b = Cuenta("oper2", CLAVE)
    rt = oper2b.runtime()
    ck("lo configurado sigue ahí",
       rt["acciones"]["receta.crear"] is True and rt["acciones"]["alarma.reconocer"] is False
       and rt["acciones"]["plc.escribir"] is True and rt["widgets"] == {pant: {"w1": "oculto", "w2": "bloqueado"}},
       str(rt)[:200])
    sup2 = Cuenta("hugo", "Planta2026!")
    s, r = sup2("POST", "/permisos/restablecer")
    rt = oper2b.runtime()
    ck("«restablecer» lo deja como una instalación nueva",
       s == 200 and r["cuentas"] == {} and rt["acciones"]["receta.crear"] is False and rt["widgets"] == {})

    print(f"\nFALLOS: {F}")
    return 1 if F else 0


if __name__ == "__main__":
    sys.exit(main())
