# -*- coding: utf-8 -*-
"""
prueba_carga.py
===============
Prueba de CARGA y de LARGA DURACIÓN de Psi Core, como en una planta: varios
PLC simulados grandes, un proyecto con muchas pantallas y widgets, histórico
y alarmas en PostgreSQL (o SQLite) y varios puestos de operador conectados a
la vez por WebSocket, cambiando de pantalla.

No toca ningún PLC ni ninguna base de verdad: todo va contra
`tools/plc_simulado.py` y contra la base de pruebas que se le indique.

    # 1) PLC(s) simulados y el backend, cada uno en su terminal
    python tools/plc_simulado.py --puerto 48400 --tags 5500 --actividad 600
    PLC_DATOS_DIR=/tmp/psi_carga/datos PLC_MIGRAR_DATOS=false \
        python -m uvicorn app.main:app --port 8000

    # 2) Montar el escenario (PLC, base, pantallas, histórico, alarmas)
    python tools/prueba_carga.py preparar --url http://127.0.0.1:8000 \
        --plcs opc.tcp://127.0.0.1:48400 \
        --pg postgresql://postgres:CLAVE@127.0.0.1:5432 --base psi_carga

    # 3) Cargar y medir (--lote = como conecta el frontend; sin él, como
    #    un cliente antiguo, un mensaje por cambio)
    python tools/prueba_carga.py correr --url http://127.0.0.1:8000 \
        --clientes 12 --lote --duracion 600 --pid <pid de uvicorn> \
        --salida salida/

Necesita `httpx` y `websockets` (este último ya viene con uvicorn[standard]).
La tabla del histórico (`--hist-tabla`, por defecto `plc_prg`) tiene que
existir: la crea el aprovisionamiento de la base.

Qué mide (`resumen.json` y `linea_tiempo.csv` en --salida):

  * cambios de valor por segundo que recibe cada puesto y en total, y en
    cuántos mensajes WebSocket llegan
  * retraso backend → puesto (del `timestamp` del mensaje a su llegada),
    media / p50 / p95 / p99 / máximo
  * CPU y memoria del proceso del backend (con --pid)
  * lo que tarda `GET /health` (si el bucle de eventos está ocupado, sube)
  * lo que tardan el snapshot inicial, `GET /tags`, la tendencia y las
    alarmas pendientes
  * filas pendientes del histórico, desconexiones y errores
  * la CPU que gasta la propia prueba (los puestos van en `--procesos`
    procesos aparte para que no sea ella el cuello de botella)
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import random
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

import httpx
import websockets

VIVAS = ("Run", "Velocidad", "Corriente", "T_Marcha")


def _ahora() -> float:
    return time.time()


def _iso_a_epoca(texto: Any) -> Optional[float]:
    if not texto or not isinstance(texto, str):
        return None
    try:
        return datetime.fromisoformat(texto.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _pct(valores: List[float], p: float) -> float:
    if not valores:
        return 0.0
    orden = sorted(valores)
    k = min(len(orden) - 1, max(0, int(round(p / 100.0 * (len(orden) - 1)))))
    return orden[k]


def _resumen_ms(valores: List[float]) -> dict:
    if not valores:
        return {"n": 0}
    return {"n": len(valores),
            "p50": round(_pct(valores, 50) * 1000, 1),
            "p95": round(_pct(valores, 95) * 1000, 1),
            "p99": round(_pct(valores, 99) * 1000, 1),
            "max": round(max(valores) * 1000, 1),
            "media": round(statistics.fmean(valores) * 1000, 1)}


# ====================================================================== #
# preparar
# ====================================================================== #
async def preparar(a: argparse.Namespace) -> int:
    rng = random.Random(7)
    esc: Dict[str, Any] = {"url": a.url, "plcs": [], "pantallas": {},
                           "grupos": [], "alarmas": 0}
    async with httpx.AsyncClient(base_url=a.url, timeout=120) as c:
        # ---- Base de datos ------------------------------------------
        if a.pg:
            u = urlparse(a.pg)
            prov = {"motor": "postgresql", "host": u.hostname,
                    "puerto": u.port or 5432, "base_datos": a.base,
                    "admin_usuario": unquote(u.username or "postgres"),
                    "admin_password": unquote(u.password or ""),
                    "crear_esquema": True}
            con = {"db_id": "local", "motor": "postgresql",
                   "host": u.hostname, "puerto": u.port or 5432,
                   "base_datos": a.base,
                   "usuario": unquote(u.username or "postgres"),
                   "password": unquote(u.password or "")}
        else:
            ruta = str(Path(a.sqlite).resolve())
            prov = {"motor": "sqlite", "base_datos": ruta,
                    "crear_esquema": True}
            con = {"db_id": "local", "motor": "sqlite", "base_datos": ruta}
        r = await c.post("/db/provision", json=prov)
        print("provision:", r.status_code, r.text[:200])
        r = await c.post("/db", json=con)
        print("conexión:", r.status_code, r.text[:200])
        esc["motor"] = con["motor"]

        # ---- PLCs ----------------------------------------------------
        for ep in [e for e in a.plcs.split(",") if e.strip()]:
            r = await c.post("/plcs", json={"host": ep.strip()})
            d = r.json()
            print("plc:", r.status_code, str(d)[:160])
            esc["plcs"].append(d.get("plc_id"))
        t0 = time.monotonic()
        while True:
            h = (await c.get("/health")).json()
            listos = [p for p in h["plcs"] if p.get("fase") == "en_linea"
                      and p.get("num_tags", 0) > 0]
            if len(listos) == len(esc["plcs"]):
                break
            if time.monotonic() - t0 > 300:
                print("Los PLC no llegaron a 'en_linea' en 5 min", h)
                return 1
            await asyncio.sleep(1)
        esc["descubrimiento_s"] = round(time.monotonic() - t0, 1)
        print(f"PLCs en línea en {esc['descubrimiento_s']} s:",
              [(p["plc"], p["num_tags"]) for p in h["plcs"]])

        # ---- Catálogo --------------------------------------------------
        por_plc: Dict[str, List[dict]] = {}
        for plc in esc["plcs"]:
            tags = (await c.get("/tags", params={"plc": plc})).json()["tags"]
            por_plc[plc] = tags
        escalares = {plc: [t for t in tags
                           if t["type"] in ("Boolean", "Int16", "Float", "TIME")]
                     for plc, tags in por_plc.items()}
        vivas = {plc: [t for t in tags if t["name"] in VIVAS]
                 for plc, tags in escalares.items()}
        numericas = {plc: [t for t in tags if t["type"] in ("Int16", "Float")
                           and t["name"] in VIVAS]
                     for plc, tags in escalares.items()}

        # ---- Pantallas con widgets --------------------------------------
        # La mitad de los widgets de cada pantalla van a señales que se
        # mueven; la otra mitad, a variables cualesquiera del programa.
        tipos = ["text", "indicator", "gauge", "bar", "led", "valor"]
        for n in range(a.pantallas):
            plc = esc["plcs"][n % len(esc["plcs"])]
            pid = f"carga_{n:03d}"
            elegidas = (rng.sample(vivas[plc], min(a.widgets // 2, len(vivas[plc])))
                        + rng.sample(escalares[plc], a.widgets - a.widgets // 2))
            widgets = []
            claves = []
            for i, t in enumerate(elegidas):
                clave = f"{plc}|{t['tag']}"
                claves.append(clave)
                widgets.append({
                    "id": f"w{n:03d}_{i:03d}", "kind": tipos[i % len(tipos)],
                    "name": t["name"], "x": (i % 12) * 150, "y": (i // 12) * 90,
                    "w": 140, "h": 80, "enabled": True, "variableId": clave,
                    "vista": "", "config": {"unidad": "", "decimales": 1}})
            # Un trend por pantalla, con ocho series.
            series = rng.sample(numericas[plc], min(8, len(numericas[plc])))
            widgets.append({
                "id": f"w{n:03d}_trend", "kind": "trend", "name": "Tendencia",
                "x": 0, "y": 900, "w": 900, "h": 300, "enabled": True,
                "variableId": None, "vista": "",
                "config": {"series": [{"variableId": f"{plc}|{s['tag']}"}
                                      for s in series]}})
            claves += [f"{plc}|{s['tag']}" for s in series]
            r = await c.post("/pantallas", json={"project_id": pid,
                                                 "nombre": f"Carga {n}"})
            r = await c.put(f"/pantallas/{pid}",
                            json={"widgets": widgets, "forzar": True})
            if r.status_code >= 300:
                print("pantalla", pid, r.status_code, r.text[:200])
                return 1
            esc["pantallas"][pid] = sorted(set(claves))
        print(f"{a.pantallas} pantallas, {a.widgets + 1} widgets cada una "
              f"({a.pantallas * (a.widgets + 1)} widgets en total)")

        # ---- Histórico -----------------------------------------------
        for plc in esc["plcs"]:
            gid = f"proceso_{esc['plcs'].index(plc)}"
            # Primero las analógicas que se mueven; si se piden más, se
            # completa con el resto de variables simples del programa.
            elegidas_h = rng.sample(numericas[plc],
                                    min(a.hist_tags, len(numericas[plc])))
            if len(elegidas_h) < a.hist_tags:
                ya = {t["tag"] for t in elegidas_h}
                resto = [t for t in escalares[plc] if t["tag"] not in ya]
                elegidas_h += rng.sample(
                    resto, min(a.hist_tags - len(elegidas_h), len(resto)))
            tags_h = [f"{plc}|{t['tag']}" for t in elegidas_h]
            r = await c.post("/historian", json={
                "grupo_id": gid, "db_id": "local", "tags": tags_h,
                "tabla": a.hist_tabla, "modo": "muestreo",
                "periodo_ms": a.hist_periodo_ms, "activo": True})
            print("histórico:", gid, r.status_code, r.text[:160])
            esc["grupos"].append({"grupo_id": gid, "plc": plc,
                                  "tags": [k.split("|", 1)[1] for k in tags_h]})

        # ---- Alarmas -------------------------------------------------
        creadas = 0
        for plc in esc["plcs"]:
            cand = rng.sample(numericas[plc],
                              min(a.alarmas // len(esc["plcs"]),
                                  len(numericas[plc])))
            for i, t in enumerate(cand):
                limite = 99.0 if t["type"] == "Float" else 29000
                r = await c.post("/crud/alarmas_def", params={"db_id": "local"},
                                 json={"nombre": f"Carga {plc} {i}",
                                       "texto": f"Límite alto en {t['tag']}",
                                       "clase": "Warning",
                                       "tag": f"{plc}|{t['tag']}",
                                       "comparador": ">", "valor_limite": limite,
                                       "banda_muerta": 0, "activo": 1})
                if r.status_code < 300:
                    creadas += 1
                elif creadas == 0:
                    print("alarma:", r.status_code, r.text[:200])
        r = await c.post("/alarmas/recargar")
        esc["alarmas"] = creadas
        print("alarmas creadas:", creadas, "| recargar:", r.status_code)

    Path(a.escenario).write_text(json.dumps(esc), encoding="utf-8")
    print("Escenario guardado en", a.escenario)
    return 0


# ====================================================================== #
# correr
# ====================================================================== #
class Histo:
    """Histograma de retrasos con resolución de 1 ms (barato de sumar entre
    procesos y no crece con la duración de la prueba)."""

    def __init__(self) -> None:
        self.c: Dict[int, int] = {}
        self.n = 0
        self.suma = 0.0

    def add(self, segundos: float) -> None:
        ms = int(segundos * 1000)
        if ms < 0:
            ms = 0
        self.c[ms] = self.c.get(ms, 0) + 1
        self.n += 1
        self.suma += ms

    def unir(self, cuentas: Dict[Any, int]) -> None:
        for k, v in cuentas.items():
            k = int(k)
            self.c[k] = self.c.get(k, 0) + v
            self.n += v
            self.suma += k * v

    def pct(self, p: float) -> float:
        if not self.n:
            return 0.0
        objetivo = self.n * p / 100.0
        acum = 0
        for ms in sorted(self.c):
            acum += self.c[ms]
            if acum >= objetivo:
                return float(ms)
        return float(max(self.c))

    def resumen(self) -> dict:
        if not self.n:
            return {"n": 0}
        return {"n": self.n, "media": round(self.suma / self.n, 1),
                "p50": self.pct(50), "p95": self.pct(95), "p99": self.pct(99),
                "max": float(max(self.c))}


class Medidas:
    def __init__(self) -> None:
        self.marcos = 0                         # mensajes WebSocket recibidos
        self.cambios = 0                        # cambios de valor que traían
        self.bytes = 0
        self.por_tipo: Dict[str, int] = {}
        self.lat = Histo()                      # timestamp del backend -> llegada
        self.lat_tramo = Histo()
        self.snapshots: List[float] = []
        self.snapshot_bytes: List[int] = []
        self.desconexiones = 0
        self.errores: Dict[str, int] = {}
        self.rest: Dict[str, List[float]] = {}
        self.health: List[float] = []
        self.health_tramo: List[float] = []
        self.cpu: List[float] = []
        self.rss: List[float] = []
        self.tramo_marcos = 0
        self.tramo_cambios = 0
        self.viendo_enviados = 0
        self.primer_valor: List[float] = []     # tras cambiar de pantalla
        self.cpu_prueba_s = 0.0                 # CPU gastada por los puestos

    def error(self, donde: str, n: int = 1) -> None:
        self.errores[donde] = self.errores.get(donde, 0) + n


class _Parcial:
    """Lo que acumula un proceso de puestos entre dos envíos al principal."""

    def __init__(self) -> None:
        self.vaciar()

    def vaciar(self) -> None:
        self.marcos = 0
        self.cambios = 0
        self.bytes = 0
        self.por_tipo: Dict[str, int] = {}
        self.lat: Dict[int, int] = {}
        self.snapshots: List[float] = []
        self.snapshot_bytes: List[int] = []
        self.desconexiones = 0
        self.errores: Dict[str, int] = {}
        self.viendo = 0
        self.primer_valor: List[float] = []

    def error(self, donde: str) -> None:
        self.errores[donde] = self.errores.get(donde, 0) + 1

    def retraso(self, segundos: float) -> None:
        ms = int(segundos * 1000)
        if ms < 0:
            ms = 0
        self.lat[ms] = self.lat.get(ms, 0) + 1


async def puesto(n: int, a: argparse.Namespace, esc: dict, m: _Parcial,
                 fin: float) -> None:
    """Un puesto de operador: un WebSocket que va cambiando de pantalla."""
    rng = random.Random(1000 + n)
    url = a.url.replace("http", "ws", 1) + "/ws" + ("?lote=1" if a.lote else "")
    pantallas = list(esc["pantallas"])
    await asyncio.sleep(rng.uniform(0, 2.0))
    while _ahora() < fin:
        try:
            t0 = time.monotonic()
            async with websockets.connect(url, max_size=None,
                                          ping_interval=20,
                                          ping_timeout=60) as ws:
                primero = await ws.recv()
                m.snapshots.append(time.monotonic() - t0)
                m.snapshot_bytes.append(len(primero))
                proximo_cambio = 0.0
                esperando: Optional[set] = None
                t_cambio = 0.0
                visto = 0
                # Un operador que recarga la página o cambia de equipo.
                t_recarga = (time.monotonic() + rng.uniform(
                    a.reconexion * 0.5, a.reconexion * 1.5)
                    if a.reconexion > 0 else float("inf"))
                while _ahora() < fin:
                    ahora = time.monotonic()
                    if ahora >= t_recarga:
                        break
                    if ahora >= proximo_cambio:
                        pid = rng.choice(pantallas)
                        claves = esc["pantallas"][pid]
                        await ws.send(json.dumps({"tipo": "viendo",
                                                  "claves": claves}))
                        m.viendo += 1
                        proximo_cambio = ahora + rng.uniform(
                            a.cambio_pantalla * 0.5, a.cambio_pantalla * 1.5)
                        esperando = set(claves)
                        t_cambio = ahora
                    try:
                        crudo = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    llegada = _ahora()
                    m.marcos += 1
                    m.bytes += len(crudo)
                    es_lote = crudo.startswith('{"type":"lote"')
                    if not es_lote:
                        if len(crudo) < 4000 and '"tag"' in crudo:
                            m.cambios += 1
                        visto += 1
                        # Para no gastar la CPU de la prueba en `json.loads`,
                        # se abre uno de cada `--muestra` mensajes sueltos (y
                        # siempre mientras se espera el primer valor de una
                        # pantalla). Los lotes se abren todos: son pocos.
                        if esperando is None and visto % a.muestra:
                            continue
                    try:
                        msg = json.loads(crudo)
                    except ValueError:
                        m.error("json_invalido")
                        continue
                    if es_lote and isinstance(msg, dict):
                        lote = msg.get("cambios") or []
                        m.cambios += len(lote)
                    else:
                        lote = [msg]
                    for x in lote:
                        if not isinstance(x, dict):
                            continue
                        if "tag" not in x:
                            tipo = str(x.get("type") or x.get("tipo") or "?")
                            m.por_tipo[tipo] = m.por_tipo.get(tipo, 0) + 1
                            continue
                        if "value" not in x:
                            continue
                        if es_lote:
                            visto += 1
                            if esperando is None and visto % a.muestra:
                                continue
                        m.por_tipo["tag"] = m.por_tipo.get("tag", 0) + 1
                        tb = _iso_a_epoca(x.get("timestamp"))
                        if tb is not None:
                            m.retraso(llegada - tb)
                        if esperando is not None and (
                                f"{x.get('plc')}|{x.get('tag')}" in esperando):
                            m.primer_valor.append(time.monotonic() - t_cambio)
                            esperando = None
                    if esperando is not None and time.monotonic() - t_cambio > 10:
                        esperando = None
                await _cerrar_leyendo(ws)
        except Exception as exc:  # noqa: BLE001
            if _ahora() < fin:
                m.desconexiones += 1
                m.error(f"ws:{type(exc).__name__}")
                await asyncio.sleep(1.0)


async def _cerrar_leyendo(ws) -> None:
    """
    Cierra como lo hace un navegador: sigue recogiendo lo que llega hasta que
    el cierre termina. Si el puesto dejara de leer antes de cerrar, su cola de
    entrada se llenaría, el cierre se quedaría a medias y el backend acabaría
    cortándolo por lento a los 5 s: un descarte que en planta no existe.
    """
    cierre = asyncio.ensure_future(ws.close())
    try:
        while not cierre.done():
            try:
                await asyncio.wait_for(ws.recv(), timeout=0.2)
            except asyncio.TimeoutError:
                pass
            except Exception:  # noqa: BLE001  (conexión ya cerrada)
                break
    finally:
        await cierre


def _trabajador(numeros: List[int], a: argparse.Namespace, esc: dict,
                fin: float, cola) -> None:
    """Un proceso con varios puestos; manda sus cuentas al principal cada 2 s."""
    async def _todo() -> None:
        m = _Parcial()
        tareas = [asyncio.create_task(puesto(n, a, esc, m, fin)) for n in numeros]

        def _enviar() -> None:
            t = os.times()
            cola.put({"marcos": m.marcos, "cambios": m.cambios, "bytes": m.bytes,
                      "por_tipo": m.por_tipo, "lat": m.lat,
                      "snapshots": m.snapshots, "snapshot_bytes": m.snapshot_bytes,
                      "desconexiones": m.desconexiones, "errores": m.errores,
                      "viendo": m.viendo, "primer_valor": m.primer_valor,
                      "cpu_s": t.user + t.system, "pid": os.getpid()})
            m.vaciar()

        while _ahora() < fin:
            await asyncio.sleep(2.0)
            _enviar()
        # Los puestos ven que se acabó el tiempo y cierran solos, leyendo
        # hasta el final; solo se cancela al que no termine en unos segundos.
        _, colgados = await asyncio.wait(tareas, timeout=5.0)
        for t in colgados:
            t.cancel()
        await asyncio.gather(*tareas, return_exceptions=True)
        _enviar()

    try:
        asyncio.run(_todo())
    except KeyboardInterrupt:
        pass


def _recoger(cola, m: Medidas, cpu_por_pid: Dict[int, float]) -> None:
    while True:
        try:
            d = cola.get_nowait()
        except Exception:  # noqa: BLE001  (cola vacía)
            return
        m.marcos += d["marcos"]
        m.cambios += d["cambios"]
        m.tramo_marcos += d["marcos"]
        m.tramo_cambios += d["cambios"]
        m.bytes += d["bytes"]
        for k, v in d["por_tipo"].items():
            m.por_tipo[k] = m.por_tipo.get(k, 0) + v
        m.lat.unir(d["lat"])
        m.lat_tramo.unir(d["lat"])
        m.snapshots.extend(d["snapshots"])
        m.snapshot_bytes.extend(d["snapshot_bytes"])
        m.desconexiones += d["desconexiones"]
        for k, v in d["errores"].items():
            m.error(k, v)
        m.viendo_enviados += d["viendo"]
        m.primer_valor.extend(d["primer_valor"])
        cpu_por_pid[d["pid"]] = d["cpu_s"]


async def _cronometrar(m: Medidas, nombre: str, coro) -> None:
    t0 = time.monotonic()
    try:
        r = await coro
        if r.status_code >= 400:
            m.error(f"{nombre}:{r.status_code}")
        m.rest.setdefault(nombre, []).append(time.monotonic() - t0)
    except Exception as exc:  # noqa: BLE001
        m.error(f"{nombre}:{type(exc).__name__}")


async def trafico_rest(a: argparse.Namespace, esc: dict, m: Medidas,
                       fin: float) -> None:
    """Lo que piden las vistas además del WebSocket."""
    rng = random.Random(99)
    async with httpx.AsyncClient(base_url=a.url, timeout=30) as c:
        i = 0
        while _ahora() < fin:
            i += 1
            await asyncio.sleep(5)
            if i % 2 == 0:
                await _cronometrar(m, "alarmas_pendientes",
                                   c.get("/alarmas/pendientes"))
            if i % 3 == 0:
                plc = rng.choice(esc["plcs"])
                await _cronometrar(m, "tags", c.get("/tags", params={"plc": plc}))
            if i % 6 == 0 and esc["grupos"]:
                g = rng.choice(esc["grupos"])
                hasta = datetime.now(timezone.utc)
                desde = hasta - timedelta(minutes=a.rango_tendencia_min)
                await _cronometrar(m, "tendencia", c.post(
                    f"/historian/{g['grupo_id']}/tendencia",
                    json={"tags": rng.sample(g["tags"], min(8, len(g["tags"]))),
                          "desde": desde.isoformat(), "hasta": hasta.isoformat(),
                          "puntos": 1000}))
            if i % 12 == 0:
                pid = rng.choice(list(esc["pantallas"]))
                await _cronometrar(m, "pantalla", c.get(f"/pantallas/{pid}"))
                await _cronometrar(m, "historian_estado", c.get("/historian"))


def _cpu_rss(pid: int) -> Optional[tuple]:
    try:
        campos = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        ticks = int(campos[11]) + int(campos[12])
        rss = int(Path(f"/proc/{pid}/statm").read_text().split()[1])
        return ticks / os.sysconf("SC_CLK_TCK"), rss * os.sysconf("SC_PAGE_SIZE") / 1e6
    except (OSError, ValueError, IndexError):
        return None


async def muestreador(a: argparse.Namespace, m: Medidas, fin: float,
                      salida: Path, cola, cpu_por_pid: Dict[int, float]) -> None:
    """Cada `--tramo` s: CPU, memoria, /health y una línea en el CSV."""
    inicio = _ahora()
    previo = _cpu_rss(a.pid) if a.pid else None
    t_prev = time.monotonic()
    cpu_prueba_prev = 0.0
    with (salida / "linea_tiempo.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_s", "cambios_s", "mensajes_ws_s", "cpu_pct", "rss_mb",
                    "health_ms_p95", "retraso_ms_p50", "retraso_ms_p95",
                    "retraso_ms_max", "clientes_ws", "desconexiones",
                    "errores", "cola_historian", "cpu_prueba_pct"])
        async with httpx.AsyncClient(base_url=a.url, timeout=30) as c:
            proximo = time.monotonic() + a.tramo
            clientes = 0
            while _ahora() < fin:
                t0 = time.monotonic()
                try:
                    r = await c.get("/health")
                    dt = time.monotonic() - t0
                    m.health.append(dt)
                    m.health_tramo.append(dt)
                    clientes = r.json().get("clientes_ws", 0)
                except Exception as exc:  # noqa: BLE001
                    m.error(f"health:{type(exc).__name__}")
                await asyncio.sleep(1.0)
                _recoger(cola, m, cpu_por_pid)
                if time.monotonic() < proximo:
                    continue
                ahora = time.monotonic()
                lapso = ahora - t_prev
                cpu = rss = 0.0
                actual = _cpu_rss(a.pid) if a.pid else None
                if actual and previo:
                    cpu = (actual[0] - previo[0]) / lapso * 100.0
                    rss = actual[1]
                    m.cpu.append(cpu)
                    m.rss.append(rss)
                previo, t_prev = actual, ahora
                cola_hist = ""
                try:
                    h = (await c.get("/historian")).json()
                    grupos = h.get("grupos") if isinstance(h, dict) else h
                    if isinstance(grupos, dict):
                        grupos = list(grupos.values())
                    cola_hist = sum(int((g or {}).get("en_cola") or 0)
                                    for g in (grupos or []) if isinstance(g, dict))
                except Exception:  # noqa: BLE001
                    pass
                cpu_prueba = sum(cpu_por_pid.values())
                lb = m.lat_tramo
                fila = [round(_ahora() - inicio),
                        round(m.tramo_cambios / lapso, 1),
                        round(m.tramo_marcos / lapso, 1),
                        round(cpu, 1), round(rss, 1),
                        round(_pct(m.health_tramo, 95) * 1000, 1),
                        lb.pct(50), lb.pct(95),
                        float(max(lb.c)) if lb.c else 0, clientes,
                        m.desconexiones, sum(m.errores.values()), cola_hist,
                        round((cpu_prueba - cpu_prueba_prev) / lapso * 100.0, 1)]
                cpu_prueba_prev = cpu_prueba
                w.writerow(fila)
                f.flush()
                if a.verboso:
                    print("t=%ss cambios/s=%s ws/s=%s cpu=%s%% rss=%sMB "
                          "health_p95=%sms retraso p50/p95/max=%s/%s/%s ms "
                          "ws=%s descon=%s err=%s cola_hist=%s cpu_prueba=%s%%"
                          % tuple(fila), flush=True)
                m.tramo_marcos = 0
                m.tramo_cambios = 0
                m.lat_tramo = Histo()
                m.health_tramo = []
                proximo = ahora + a.tramo


async def correr(a: argparse.Namespace) -> int:
    import multiprocessing as mp

    esc = json.loads(Path(a.escenario).read_text(encoding="utf-8"))
    salida = Path(a.salida)
    salida.mkdir(parents=True, exist_ok=True)
    m = Medidas()
    inicio = _ahora()
    fin = inicio + a.duracion

    ctx = mp.get_context("spawn")
    cola = ctx.Queue()
    n_proc = max(1, min(a.procesos, a.clientes))
    reparto: List[List[int]] = [[] for _ in range(n_proc)]
    for n in range(a.clientes):
        reparto[n % n_proc].append(n)
    procesos = [ctx.Process(target=_trabajador, args=(nums, a, esc, fin, cola),
                            daemon=True) for nums in reparto]
    for pr in procesos:
        pr.start()

    cpu_por_pid: Dict[int, float] = {}
    tareas = [asyncio.create_task(muestreador(a, m, fin, salida, cola, cpu_por_pid))]
    if not a.sin_rest:
        tareas.append(asyncio.create_task(trafico_rest(a, esc, m, fin)))
    _, pendientes = await asyncio.wait(tareas, timeout=a.duracion + 20)
    for t in pendientes:
        t.cancel()
    await asyncio.gather(*tareas, return_exceptions=True)
    limite = time.monotonic() + 15
    while any(pr.is_alive() for pr in procesos) and time.monotonic() < limite:
        _recoger(cola, m, cpu_por_pid)
        await asyncio.sleep(0.2)
    _recoger(cola, m, cpu_por_pid)
    for pr in procesos:
        if pr.is_alive():
            pr.terminate()
    duracion = _ahora() - inicio
    m.cpu_prueba_s = sum(cpu_por_pid.values())

    final = {}
    try:
        async with httpx.AsyncClient(base_url=a.url, timeout=30) as c:
            final["health"] = (await c.get("/health")).json()
            final["historian"] = (await c.get("/historian")).json()
            final["alarmas"] = (await c.get("/alarmas/estado")).json()
    except Exception as exc:  # noqa: BLE001
        final["error"] = str(exc)

    resumen = {
        "etiqueta": a.etiqueta,
        "modo_ws": "lotes (/ws?lote=1)" if a.lote else "un mensaje por cambio (/ws)",
        "duracion_s": round(duracion, 1),
        "clientes": a.clientes,
        "cambios_total": m.cambios,
        "cambios_por_s": round(m.cambios / duracion, 1),
        "cambios_por_s_y_puesto": round(m.cambios / duracion / max(1, a.clientes), 1),
        "mensajes_ws_por_s": round(m.marcos / duracion, 1),
        "megabytes": round(m.bytes / 1e6, 1),
        "por_tipo_muestreado": m.por_tipo,
        "retraso_backend_a_puesto_ms": m.lat.resumen(),
        "primer_valor_tras_cambiar_pantalla_ms": _resumen_ms(m.primer_valor),
        "snapshot_inicial_ms": _resumen_ms(m.snapshots),
        "snapshot_inicial_kb": round(statistics.fmean(m.snapshot_bytes) / 1e3, 1)
        if m.snapshot_bytes else 0,
        "health_ms": _resumen_ms(m.health),
        "rest_ms": {k: _resumen_ms(v) for k, v in m.rest.items()},
        "cpu_pct": {"media": round(statistics.fmean(m.cpu), 1),
                    "max": round(max(m.cpu), 1)} if m.cpu else {},
        "rss_mb": {"inicio": round(m.rss[0], 1), "fin": round(m.rss[-1], 1),
                   "max": round(max(m.rss), 1)} if m.rss else {},
        "cpu_de_la_prueba_pct": round(m.cpu_prueba_s / duracion * 100.0, 1),
        "procesos_de_la_prueba": n_proc,
        "desconexiones": m.desconexiones,
        "errores": m.errores,
        "cambios_de_pantalla": m.viendo_enviados,
        "conexiones_abiertas": len(m.snapshots),
        "final": final,
    }
    (salida / "resumen.json").write_text(
        json.dumps(resumen, ensure_ascii=False, indent=2), encoding="utf-8")
    corto = {k: v for k, v in resumen.items() if k != "final"}
    print(json.dumps(corto, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="orden", required=True)

    pr = sub.add_parser("preparar")
    pr.add_argument("--url", default="http://127.0.0.1:8000")
    pr.add_argument("--plcs", default="opc.tcp://127.0.0.1:48400")
    pr.add_argument("--pg", default="", help="postgresql://usuario:clave@host:puerto")
    pr.add_argument("--base", default="psi_carga")
    pr.add_argument("--sqlite", default="psi_carga.db")
    pr.add_argument("--pantallas", type=int, default=40)
    pr.add_argument("--widgets", type=int, default=80)
    pr.add_argument("--hist-tags", type=int, default=300)
    pr.add_argument("--hist-periodo-ms", type=int, default=1000)
    pr.add_argument("--hist-tabla", default="plc_prg",
                    help="tabla destino del histórico (debe existir)")
    pr.add_argument("--alarmas", type=int, default=150)
    pr.add_argument("--escenario", default="escenario.json")

    co = sub.add_parser("correr")
    co.add_argument("--url", default="http://127.0.0.1:8000")
    co.add_argument("--escenario", default="escenario.json")
    co.add_argument("--clientes", type=int, default=12)
    co.add_argument("--procesos", type=int, default=2,
                    help="procesos entre los que se reparten los puestos")
    co.add_argument("--lote", action="store_true",
                    help="conectar a /ws?lote=1 (cambios agrupados)")
    co.add_argument("--reconexion", type=float, default=0.0,
                    help="cada cuántos segundos (de media) un puesto recarga "
                         "la página; 0 = nunca")
    co.add_argument("--duracion", type=float, default=300)
    co.add_argument("--cambio-pantalla", type=float, default=30.0)
    co.add_argument("--rango-tendencia-min", type=int, default=30)
    co.add_argument("--muestra", type=int, default=10)
    co.add_argument("--tramo", type=float, default=10.0)
    co.add_argument("--pid", type=int, default=0)
    co.add_argument("--salida", default="salida")
    co.add_argument("--etiqueta", default="")
    co.add_argument("--sin-rest", action="store_true")
    co.add_argument("--verboso", action="store_true")

    a = p.parse_args()
    return asyncio.run(preparar(a) if a.orden == "preparar" else correr(a))


if __name__ == "__main__":
    sys.exit(main())
