#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probar_traspaso.py
==================
Prueba la COPIA DE UNA BASE ENTERA A OTRA contra un backend REAL, en un
entorno aislado que se borra al terminar.

    python tools/probar_traspaso.py

QUÉ COMPRUEBA
-------------
  1. SIN PREPARAR NADA. El destino es una base VACÍA, sin una sola tabla:
                 las crea la copia.
  2. TODO.       Cuentas, reglas y eventos de alarma, recetas con sus
                 elementos, registros y valores, el histórico, la tabla de
                 otro grupo del historizador y las tablas que NO son del
                 programa: llegan todas, y las vistas no se copian.
  3. MISMOS ID.  Cada fila entra con su mismo `id` (también cuando no son
                 seguidos), así que lo que apunta a ella sigue apuntando.
  4. NO BORRA.   El origen queda como estaba.
  5. SEGUIR.     Parado a medias y vuelto a lanzar, sigue donde se quedó.
  6. REPETIR.    Lanzarlo otra vez no copia nada ni duplica.
  7. AL DÍA.     Lo que se guardó o se cambió en el origen después de copiar
                 entra en la pasada siguiente.
  8. CAMBIAR.    Con «usar la base nueva», el programa pasa a trabajar en
                 ella sin tocar pantallas ni grupos; la anterior se queda
                 guardada aparte; y ya no se deja copiar encima.
  9. LÍMITES.    Misma conexión, conexión que no existe, un destino que ya
                 tiene datos propios: se rechaza diciendo por qué.

Usa bases SQLite temporales (el camino es el mismo con cualquier motor;
entre SQLite y PostgreSQL con 7,8 millones de filas está probado aparte, ver
docs/PASAR_HISTORICO_A_POSTGRESQL.md). No toca tu .env, tu base ni tus PLCs.
"""
import json
import math
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PUERTO = 8098
BASE = f"http://127.0.0.1:{PUERTO}"
tmp = Path(tempfile.mkdtemp(prefix="traspaso_"))
env = os.environ.copy()
env.update(
    PLC_AUTOSTART_PLCS="false", PLC_DISCOVERY_ENABLED="false",
    PLC_AUTH_REQUERIDA="true", PLC_AI_ENABLED="false",
    PLC_DATOS_DIR=str(tmp / "datos"), PLC_MIGRAR_DATOS="false",
    PLC_TIMEZONE="America/Lima", PLC_HISTORICO_HORA="local",
    PYTHONPATH=os.pathsep.join(
        x for x in (str(RAIZ), os.environ.get("PYTHONPATH", "")) if x),
    PYTHONWARNINGS="ignore")

_abre = urllib.request.build_opener(urllib.request.ProxyHandler({}))
LIMA = timezone(timedelta(hours=-5))
FIN = datetime(2026, 12, 4, 12, 0, 0, tzinfo=LIMA)
TAGS = ["DB1.temp", "DB1.pres", "DB1.nivel"]
N_INSTANTES = 40000          # × 3 tags = 120.000 filas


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
        with _abre.open(r, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        txt = e.read().decode()
        try:
            return e.code, json.loads(txt)
        except Exception:  # noqa: BLE001
            return e.code, txt[:400]


F = 0


def ck(d, c, x=""):
    global F
    print(("  OK    " if c else "  FALLA ") + d + (f"   {x}" if x and not c else ""))
    if not c:
        F += 1


def texto_ts(d: datetime) -> str:
    return d.astimezone(LIMA).isoformat(sep=" ", timespec="milliseconds")


def sembrar(db: str, desde_i: int, hasta_i: int) -> None:
    """Filas de los instantes [desde_i, hasta_i), una por tag, en orden de tiempo."""
    con = sqlite3.connect(db)
    con.execute("PRAGMA synchronous=OFF")
    filas = []
    for i in range(desde_i, hasta_i):
        t = FIN - timedelta(seconds=N_INSTANTES + 5000 - i)
        for k, tag in enumerate(TAGS):
            filas.append((texto_ts(t), "PLC_1", "DB1", tag,
                          round(50 + 10 * k + 5 * math.sin(i / 300 + k), 2), None, "Float"))
    filas.append((texto_ts(FIN - timedelta(seconds=N_INSTANTES + 5000 - hasta_i + 1)),
                  "PLC_1", "DB1", "DB1.lote", None, f"lote {hasta_i}", "String"))
    con.executemany(
        "INSERT INTO plc_prg (ts, plc_id, programa, tag, valor_num, valor_texto, tipo) "
        "VALUES (?,?,?,?,?,?,?)", filas)
    con.commit()
    con.close()


TABLAS_HMI = ["usuarios", "plc_prg", "alarmas_def", "alarmas", "recetas",
              "receta_elementos", "receta_registros", "receta_valores"]


def contenido(db: str, tabla: str = "plc_prg"):
    """Lo que hay en una tabla, CON su id, como lista de diccionarios."""
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        filas = [dict(f) for f in con.execute(f'SELECT * FROM "{tabla}"').fetchall()]
    except sqlite3.OperationalError:
        return None
    finally:
        con.close()
    for f in filas:
        f.pop("ts_local", None)      # se recalcula de `ts` al copiar
    return sorted(filas, key=lambda f: json.dumps(f, sort_keys=True, default=str))


def tablas_de(db: str, tipo: str = "table"):
    con = sqlite3.connect(db)
    n = [f[0] for f in con.execute(
        "SELECT name FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'", (tipo,))]
    con.close()
    return sorted(n)


def sembrar_resto(db: str) -> None:
    """Recetas, alarmas, otra cuenta y dos tablas que no son del programa.
    Con ids SALTEADOS a propósito: tienen que llegar los mismos."""
    t = texto_ts(FIN - timedelta(days=3))
    con = sqlite3.connect(db)
    con.executescript(f"""
    INSERT INTO usuarios (id, usuario, password_hash, categoria, estado, creado_en)
      VALUES (5, 'ana', 'x', 'Usuarios', 'Inactivo', '{t}');
    INSERT INTO recetas (id, usuario_id, nombre, numero, creado_en) VALUES
      (3, 1, 'Mezcla', 1, '{t}'), (7, 5, 'Horneado', 2, '{t}');
    INSERT INTO receta_elementos (id, receta_id, usuario_id, nombre, tag, valor_default, orden) VALUES
      (11, 3, 1, 'Agua', 'PLC_1|DB1.agua', 12.5, 1), (12, 3, 1, 'Harina', 'PLC_1|DB1.harina', 30, 2),
      (20, 7, 5, 'Temperatura', 'PLC_1|DB1.temp', 180, 1);
    INSERT INTO receta_registros (id, receta_id, usuario_id, nombre, numero, ts_ultima_carga) VALUES
      (4, 3, 1, 'Pan blanco', 1, '{t}'), (9, 7, 5, 'Suave', 1, NULL);
    INSERT INTO receta_valores (id, receta_registro_id, receta_elemento_id, valor_num, valor_texto, usuario_id) VALUES
      (100, 4, 11, 14.25, NULL, 1), (101, 4, 12, 31, NULL, 1), (205, 9, 20, 175.5, 'ñandú ✓', 5);
    INSERT INTO alarmas_def (id, usuario_id, nombre, texto, clase, tag, comparador, valor_limite, activo, creado_en, eliminado_en) VALUES
      (2, 1, 'Temp alta', 'Temperatura alta', 'Error', 'PLC_1|DB1.temp', '>', 80, 1, '{t}', NULL),
      (6, 1, 'Vieja', 'Regla eliminada', 'Aviso', 'PLC_1|DB1.pres', '<', 1, 0, '{t}', '{t}');
    INSERT INTO alarmas (id, alarma_def_id, usuario_id, mensaje, tag, valor_disparo, estado, ts_activacion, ts_reconocimiento) VALUES
      (15, 2, NULL, 'Temperatura alta', 'PLC_1|DB1.temp', 91.5, 'reconocida', '{t}', '{t}'),
      (16, 6, 1, 'Regla eliminada', 'PLC_1|DB1.pres', 0.4, 'activa', '{t}', NULL);
    CREATE TABLE hist_linea2 (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, ts_local TEXT,
      plc_id VARCHAR(120) NOT NULL, programa VARCHAR(200), tag VARCHAR(400) NOT NULL,
      valor_num DOUBLE PRECISION, valor_texto TEXT, tipo VARCHAR(40));
    INSERT INTO hist_linea2 (ts, plc_id, programa, tag, valor_num, tipo) VALUES
      ('{t}', 'PLC_2', 'DB9', 'DB9.caudal', 3.5, 'Float'), ('{t}', 'PLC_2', 'DB9', 'DB9.rpm', 1450, 'Int');
    CREATE TABLE hist_vacia (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, ts_local TEXT,
      plc_id VARCHAR(120) NOT NULL, programa VARCHAR(200), tag VARCHAR(400) NOT NULL,
      valor_num DOUBLE PRECISION, valor_texto TEXT, tipo VARCHAR(40));
    CREATE TABLE turnos (codigo INTEGER PRIMARY KEY, nombre VARCHAR(60) NOT NULL, jefe TEXT, horas REAL);
    INSERT INTO turnos VALUES (10, 'Mañana', 'Rosa', 8), (20, 'Tarde', 'Iñaki', 7.5), (35, 'Noche', NULL, 9);
    CREATE TABLE "Notas Sueltas" (texto TEXT, valor REAL);
    INSERT INTO "Notas Sueltas" VALUES ('sin clave primaria', 1.5), ('otra', NULL);
    CREATE VIEW v_turnos AS SELECT nombre FROM turnos;
    """)
    con.commit()
    con.close()


def main() -> int:
    proceso = arrancar()
    try:
        return pruebas()
    finally:
        proceso.terminate()


def pruebas() -> int:
    origen, destino = str(tmp / "origen.db"), str(tmp / "destino.db")
    propia, tercera = str(tmp / "propia.db"), str(tmp / "tercera.db")
    llamar("POST", "/db/provision", {"motor": "sqlite", "base_datos": origen, "crear_esquema": True})
    llamar("POST", "/db", {"db_id": "local", "motor": "sqlite", "base_datos": origen})
    llamar("POST", "/auth/registro", {"usuario": "hugo", "password": "Planta2026!"})
    s, r = llamar("POST", "/auth/login", {"usuario": "hugo", "password": "Planta2026!"})
    assert s == 200, (s, r)
    tk = r["token"]

    def api(metodo, ruta, cuerpo=None):
        return llamar(metodo, ruta, cuerpo, tk)

    # El destino: un fichero VACÍO. Ni una tabla.
    sqlite3.connect(destino).close()
    api("POST", "/db", {"db_id": "nueva", "motor": "sqlite", "base_datos": destino})
    sqlite3.connect(tercera).close()
    api("POST", "/db", {"db_id": "tercera", "motor": "sqlite", "base_datos": tercera})
    # Otro destino, este con una cuenta PROPIA (otra persona con el id 1).
    api("POST", "/db/provision", {"motor": "sqlite", "base_datos": propia, "crear_esquema": True})
    con = sqlite3.connect(propia)
    con.execute("INSERT INTO usuarios (id, usuario, password_hash) VALUES (1, 'otra_persona', 'x')")
    con.commit()
    con.close()
    api("POST", "/db", {"db_id": "propia", "motor": "sqlite", "base_datos": propia})

    for gid, tabla, tags in (("proceso", "plc_prg", ["PLC_1|" + t for t in TAGS]),
                             ("linea2", "hist_linea2", ["PLC_2|DB9.caudal"]),
                             ("sin_datos", "hist_vacia", ["PLC_2|DB9.rpm"])):
        s, r = api("POST", "/historian", {"grupo_id": gid, "db_id": "local", "tabla": tabla,
                                          "activo": False, "tags": tags})
        assert s == 200 and r.get("ok"), (s, r)

    mitad = N_INSTANTES // 2
    sembrar(origen, 0, mitad)
    sembrar_resto(origen)
    AJENAS = ["turnos", "Notas Sueltas"]
    TODAS = TABLAS_HMI + ["hist_linea2", "hist_vacia"] + AJENAS

    def foto(db):
        return {t: contenido(db, t) for t in TODAS}

    antes = foto(origen)
    n_hist = len(antes["plc_prg"])

    def traspasar(o="local", d="nueva", parar_tras=None, **mas):
        s, r = api("POST", "/db/traspaso-historico", {"origen": o, "destino": d, **mas})
        if not (s == 200 and r.get("ok")):
            return r
        t0 = time.time()
        parado = False
        while time.time() - t0 < 120:
            s, r = api("GET", "/db/traspaso-historico")
            if r["estado"] != "en_curso":
                return r
            if parar_tras is not None and not parado and r.get("copiadas", 0) >= parar_tras:
                api("POST", "/db/traspaso-historico/parar")
                parado = True
            time.sleep(0.05)
        return r

    def tabla(r, nombre):
        return next((t for t in r.get("tablas", []) if t["tabla"] == nombre), {})

    def tendencia():
        s, r = api("POST", "/historian/proceso/tendencia", {
            "tags": TAGS, "puntos": 500,
            "desde": (FIN - timedelta(hours=14)).astimezone(timezone.utc).isoformat(),
            "hasta": FIN.astimezone(timezone.utc).isoformat()})
        return [(x["tag"], x["modo"], x["t"], x["v"], x["previo"]) for x in r.get("series", [])]

    print("\n--- 1 · Lo que se rechaza ---")
    r = traspasar("local", "local")
    ck("origen y destino iguales: no", r.get("ok") is False and "misma" in r.get("mensaje", ""), str(r)[:120])
    r = traspasar("local", "no_existe")
    ck("una conexión que no existe: no", r.get("ok") is False, str(r)[:120])
    s, r = llamar("POST", "/db/traspaso-historico", {"origen": "local", "destino": "nueva"})
    ck("sin sesión no se puede lanzar", s in (401, 403), str(s))
    r = traspasar("local", "propia")
    ck("un destino que ya tiene sus propias cuentas: no se mezcla, y dice por qué",
       r.get("estado") == "error" and r.get("codigo") == "destino_con_datos"
       and "datos propios" in r.get("error", ""), str(r)[:300])
    ck("…y no se le ha copiado nada", contenido(propia, "recetas") == []
       and [u["usuario"] for u in contenido(propia, "usuarios")] == ["otra_persona"])
    ck("la fase no se queda en «Preparando…» cuando hay un error",
       "Preparando" not in r.get("fase", "") and "Copiando" not in r.get("fase", ""), r.get("fase", ""))

    print("\n--- 2 · Destino vacío, sin tablas: parar a medias y seguir ---")
    ck("el destino empieza sin ninguna tabla", tablas_de(destino) == [], str(tablas_de(destino)))
    r = traspasar(parar_tras=10000)
    copiadas_1 = tabla(r, "plc_prg").get("copiadas", 0)
    ck("se para al pedirlo, con parte del histórico copiada",
       r.get("estado") == "cancelado" and 5000 <= copiadas_1 < n_hist, f"{r.get('estado')} {copiadas_1}")
    ck("las tablas las ha creado la copia, todas",
       set(TABLAS_HMI + ["hist_linea2", "hist_vacia"]) <= set(tablas_de(destino)), str(tablas_de(destino)))
    a_medias = contenido(destino)
    ck("lo copiado es exactamente el principio del origen, con sus mismos id",
       len(a_medias) == copiadas_1
       and {f["id"] for f in a_medias} == set(range(1, copiadas_1 + 1))
       and all(f in antes["plc_prg"] for f in a_medias[:50]))
    r = traspasar()
    ck("al volver a lanzarlo, termina", r.get("estado") == "terminado", str(r)[:300])
    ck("sigue donde se quedó: no vuelve a copiar lo que ya estaba",
       tabla(r, "plc_prg").get("ya_estaban") == copiadas_1
       and tabla(r, "plc_prg").get("copiadas") == n_hist - copiadas_1,
       f"ya_estaban {tabla(r, 'plc_prg').get('ya_estaban')} copiadas {tabla(r, 'plc_prg').get('copiadas')}")

    print("\n--- 3 · Lo que llegó ---")
    ahora = foto(destino)
    for t in TABLAS_HMI:
        ck(f"{t}: las mismas filas ({len(antes[t])}), con los mismos id y los mismos valores",
           ahora[t] == antes[t],
           f"{len(ahora[t] or [])} vs {len(antes[t])}: {str(ahora[t])[:200]} ≠ {str(antes[t])[:200]}"
           if t != "plc_prg" else f"{len(ahora[t] or [])} vs {len(antes[t])}")
    ck("los id salteados llegan tal cual (recetas 3 y 7, valores 100, 101 y 205)",
       [f["id"] for f in sorted(ahora["recetas"], key=lambda f: f["id"])] == [3, 7]
       and sorted(f["id"] for f in ahora["receta_valores"]) == [100, 101, 205])
    ck("la tabla del otro grupo del historizador también",
       ahora["hist_linea2"] == antes["hist_linea2"] and len(ahora["hist_linea2"]) == 2)
    ck("una tabla de histórico VACÍA: se crea, y se da por hecha sin fallar",
       ahora["hist_vacia"] == [] and tabla(r, "hist_vacia").get("estado") == "hecha"
       and "vacía" in tabla(r, "hist_vacia").get("aviso", ""), str(tabla(r, "hist_vacia")))
    ck("una tabla que no es del programa (con clave): creada y copiada",
       ahora["turnos"] == antes["turnos"] and tabla(r, "turnos").get("clase") == "otra",
       str(ahora["turnos"])[:200])
    ck("otra sin clave primaria y con espacios en el nombre: también",
       ahora["Notas Sueltas"] == antes["Notas Sueltas"], str(ahora["Notas Sueltas"])[:200])
    ck("las vistas no se copian como si fueran tablas",
       "v_turnos" not in tablas_de(destino) and not tabla(r, "v_turnos"))
    con = sqlite3.connect(destino)
    lleno = con.execute("SELECT COUNT(*), COUNT(ts_local) FROM plc_prg").fetchone()
    con.close()
    ck("`ts_local` se rellena en el destino", lleno[0] == lleno[1] == n_hist, str(lleno))
    ck("el origen no se ha tocado", foto(origen) == antes)

    print("\n--- 4 · Repetir no duplica ---")
    r = traspasar()
    ck("lanzarlo otra vez: termina sin copiar nada",
       r.get("estado") == "terminado" and r.get("copiadas") == 0, str(r.get("copiadas")))
    ck("y el destino sigue igual", foto(destino) == antes)

    print("\n--- 5 · Ponerse al día y pasar a usar la base nueva ---")
    sembrar(origen, mitad, N_INSTANTES)          # el origen siguió guardando
    con = sqlite3.connect(origen)                # …y alguien tocó las recetas
    con.execute("UPDATE receta_valores SET valor_num = 99.5 WHERE id = 100")
    con.execute("INSERT INTO recetas (id, usuario_id, nombre, numero) VALUES (8, 1, 'Nueva', 3)")
    con.execute("INSERT INTO turnos VALUES (40, 'Refuerzo', 'Ana', 4)")
    con.commit()
    con.close()
    todo = foto(origen)
    del_origen = tendencia()
    r = traspasar(cambiar=True)
    ck("termina, y solo copia lo nuevo",
       r.get("estado") == "terminado"
       and tabla(r, "plc_prg").get("copiadas") == len(todo["plc_prg"]) - n_hist
       and tabla(r, "recetas").get("copiadas") == 1,
       f"{r.get('estado')} {r.get('error')} plc_prg {tabla(r, 'plc_prg').get('copiadas')} recetas {tabla(r, 'recetas').get('copiadas')}")
    ck("la tabla de histórico vacía no estorba al cambiar de base",
       tabla(r, "hist_vacia").get("estado") == "hecha" and not r.get("error"),
       f"{tabla(r, 'hist_vacia')} {r.get('error')}")
    ck("la base nueva tiene ahora todo: lo añadido y lo que se cambió",
       foto(destino) == todo,
       str([t for t in TODAS if contenido(destino, t) != todo[t]]))
    s, conexiones = api("GET", "/db")
    lista = conexiones if isinstance(conexiones, list) else conexiones.get("conexiones", [])
    por_id = {c["db_id"]: c for c in lista}
    ck("la conexión de siempre («local») apunta ahora a la base nueva",
       por_id.get("local", {}).get("base_datos") == destino, str(por_id.get("local"))[:200])
    ck("la anterior queda guardada aparte, como «local_anterior»",
       por_id.get("local_anterior", {}).get("base_datos") == origen and "nueva" not in por_id,
       str(sorted(por_id)))
    ck("«local» sigue siendo la primera (la de por defecto)", lista and lista[0]["db_id"] == "local")
    s, g = api("GET", "/historian")
    ck("los grupos del historizador no han cambiado de conexión",
       {x["grupo_id"]: x["db_id"] for x in g["grupos"]}
       == {"proceso": "local", "linea2": "local", "sin_datos": "local"},
       str([(x["grupo_id"], x["db_id"]) for x in g["grupos"]]))
    ck("el gráfico de tendencia lee de la nueva lo mismo que leía de la anterior",
       bool(del_origen) and tendencia() == del_origen)
    s, r2 = llamar("POST", "/auth/login", {"usuario": "hugo", "password": "Planta2026!"})
    ck("se entra con la misma cuenta y la misma contraseña", s == 200 and bool(r2.get("token")), str(s))
    s, r2 = api("GET", "/crud/recetas")
    filas = r2.get("filas", r2 if isinstance(r2, list) else [])
    ck("la sesión que estaba abierta sigue valiendo, y ve las recetas con sus id",
       s == 200 and sorted(f["id"] for f in filas) == [3, 7, 8], f"{s} {str(r2)[:200]}")
    s, r2 = api("POST", "/crud/recetas", {"nombre": "Creada después", "numero": 9})
    nueva_id = (r2.get("fila") or r2).get("id") if isinstance(r2, dict) else None
    ck("una receta creada ahora se guarda en la base nueva, con un id que no choca",
       s in (200, 201) and isinstance(nueva_id, int) and nueva_id > 8
       and any(f["nombre"] == "Creada después" for f in contenido(destino, "recetas"))
       and not any(f["nombre"] == "Creada después" for f in contenido(origen, "recetas")),
       f"{s} {str(r2)[:200]}")
    s, e = api("GET", "/db/traspaso-historico")
    ck("el estado dice quién lo lanzó, cuándo acabó y qué cambió",
       e.get("quien") == "hugo" and bool(e.get("fin")) and e.get("en_curso") is False
       and (e.get("cambio") or {}).get("anterior_id") == "local_anterior", str(e.get("cambio")))
    ck("la cuenta de administrador no sale en el estado",
       "admin" not in json.dumps(e).lower())

    print("\n--- 6 · Después del cambio ---")
    r = traspasar("local_anterior", "local")
    ck("copiar la base anterior encima de la que ya se usa: no",
       r.get("ok") is False and r.get("codigo") == "destino_activo", str(r)[:200])
    r = traspasar("local", "tercera", mover_grupos=True)
    ck("de la nueva a una tercera, moviendo solo el histórico: termina",
       r.get("estado") == "terminado"
       and sorted(r.get("grupos_movidos") or []) == ["linea2", "proceso", "sin_datos"],
       f"{r.get('estado')} {r.get('error')} {r.get('grupos_movidos')}")
    ck("…con las tablas creadas y el histórico entero",
       len(contenido(tercera) or []) == len(todo["plc_prg"])
       and len(contenido(tercera, "recetas") or []) == 4)

    print(f"\nFALLOS: {F}")
    return 1 if F else 0


if __name__ == "__main__":
    sys.exit(main())
