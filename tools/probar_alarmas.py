#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Prueba el motor de alarmas de punta a punta, contra una base SQLite de verdad.

    python tools/probar_alarmas.py

QUÉ COMPRUEBA
-------------
No la lógica de comparar números —eso son cuatro `if` y se ve leyéndolos—
sino las cinco cosas que de verdad rompen un motor de alarmas:

  1. FLANCOS.        Un valor que sigue por encima del límite genera UN evento,
                     no uno cada 100 ms. Es el fallo que llena la tabla con
                     cien mil filas en una tarde.
  2. BANDA MUERTA.   Un valor oscilando en el umbral no puede generar un
                     evento por oscilación.
  3. PENDIENTES.     Una alarma que se normaliza sola NO desaparece de la
                     lista hasta que alguien la reconoce.
  4. REINICIO.       Al arrancar con un evento abierto en la tabla, se adopta
                     en vez de crear un segundo.
  5. RECARGA.        Editar una regla no cierra en falso las alarmas activas.

Y lo que se añadió con las observaciones de planta sobre las alarmas:

  6. CONDICIÓN.      Cambiar la condición es un PATCH con ese único campo, y
                     tiene que aceptarse aunque el límite aún esté vacío. (El
                     editor se quedaba siempre en «Bit activo» por esto.)
  7. BIT INACTIVO.   La alarma que salta cuando el bit está a 0.
  8. PAPELERA.       Eliminar no borra: marca la fila, el motor deja de
                     vigilarla, su alarma activa se cierra y se puede
                     restaurar. Y una base de antes, sin esa columna, la
                     estrena sola al eliminar la primera.
  9. SILENCIAR.      Con la alarma activa, el evento no se queda colgado.
 10. QUIÉN.          El id de quien reconoció se traduce a su nombre.
 11. RESET.          Reconocer una alarma con tag de reset manda un pulso al
                     PLC (1 y luego 0), una vez por tag; y si el reset no se
                     puede mandar, la alarma NO se reconoce.
 11b. QUÉ RESET.     Desde la 1.7.0 cada alarma elige qué se escribe: pulso
                     (lo de siempre, y lo que hacen las que ya estaban),
                     poner a 1, poner a 0 o invertir; y en un tag entero, una
                     máscara con los bits que se tocan.
 12. ORDEN.          En pendientes sale primero la más reciente, como en el
                     histórico. (Hasta la 1.6.2 salía arriba la más antigua
                     de cada gravedad: en planta, la lista entera al revés.)
 13. SIN LÍMITE.     Una alarma sin reconocer sale en pendientes por antigua
                     que sea, haya los eventos que haya después. (Hasta la
                     1.6.3 solo se miraban los últimos 200 eventos: la que
                     quedaba más atrás desaparecía de la lista, del contador
                     y de «reconocer todas» sin que nadie la reconociera.)

POR QUÉ NO LEVANTA UVICORN
--------------------------
Los otros scripts de `tools/` arrancan el servidor y hablan por HTTP, porque
prueban ENDPOINTS. Aquí lo que se prueba es el motor, y el motor se alimenta
del flujo interno de tags: para meterle un valor por HTTP haría falta un PLC
de verdad o un endpoint falso que no debería existir en producción. En
proceso, `on_mensaje()` se llama directamente, que es exactamente lo que hace
el ConnectionManager.

NO TOCA NADA TUYO
-----------------
Base SQLite en una carpeta temporal y `PLC_DATOS_DIR` propio. Ni tu .env, ni
tus conexiones, ni tus PLCs.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

# Contra qué motor se prueba: SQLite por defecto, o el PostgreSQL de
# `PSI_PRUEBAS_PG` (ver tools/_motor_pruebas.py).
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _motor_pruebas as mp  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="alarmas_"))
os.environ["PLC_DATOS_DIR"] = str(TMP / "datos")
# Sin esto, la carpeta temporal (vacia) dispara la migracion automatica
# de rutas.py y se trae aqui la configuracion de produccion entera:
# conexiones, contrasenas cifradas y la clave. "Aislado" tiene que
# significar aislado.
os.environ["PLC_MIGRAR_DATOS"] = "false"
os.environ["PLC_AI_ENABLED"] = "false"
os.environ["PLC_DISCOVERY_ENABLED"] = "false"

from app.config.settings import get_settings          # noqa: E402
from app.core.alarm_engine import (                   # noqa: E402
    ErrorReconocimiento,
    MotorAlarmas,
    _instante,
    contar_por_severidad,
    mas_grave,
    ordenar_pendientes,
)
from app.core.crud_manager import CrudManager, ErrorCrud   # noqa: E402
from app.core.reset_alarma import calcular            # noqa: E402
from app.core.db_manager import DbManager             # noqa: E402
from app.db.provision import provisionar              # noqa: E402

FALLOS = 0


def ck(desc: str, cond: bool, extra: str = "") -> None:
    global FALLOS
    print(("  OK    " if cond else "  FALLA ") + desc + (f"   {extra}" if extra else ""))
    if not cond:
        FALLOS += 1


class ManagerFalso:
    """
    Un ConnectionManager mínimo: registra observadores y guarda lo difundido.

    Replica el contrato REAL, incluido que `broadcast` sea una corrutina y
    que los observadores se llamen de forma síncrona dentro de ella. Si el
    motor dependiera de algo más del manager, esto fallaría — que es
    justamente lo que se quiere saber.
    """

    def __init__(self) -> None:
        self.observadores = []
        self.difundido = []

    def registrar_observador(self, cb) -> None:
        self.observadores.append(cb)

    def quitar_observador(self, cb) -> None:
        if cb in self.observadores:
            self.observadores.remove(cb)

    async def broadcast(self, msg: dict) -> None:
        self.difundido.append(msg)

    def tipos(self):
        return [m.get("type") for m in self.difundido]


def valor(plc: str, tag: str, v):
    """Un mensaje de cambio de valor, con la forma exacta del WebSocket."""
    return {"type": "tag_update", "plc": plc, "tag": tag, "value": v,
            "source_ts": "2026-09-07T12:00:00+00:00"}


async def esperar_volcado(motor: MotorAlarmas) -> None:
    """
    Fuerza el volcado en vez de dormir 0.5 s por paso.

    Con `sleep()` la prueba tardaría medio minuto y, peor, sería intermitente
    en una máquina cargada: el fallo aparecería una de cada veinte veces y
    nadie sabría por qué.
    """
    await motor._volcar()


async def main() -> int:
    print(f"\nBase de pruebas: {TMP}\n")
    ruta_db = str(TMP / "alarmas.db")

    # ── Montaje ───────────────────────────────────────────────────
    r = await provisionar(**mp.provision(ruta_db))
    ck(f"se crea el esquema HMI en {mp.motor()}", bool(r.get("ok")), str(r.get("mensaje", ""))[:60])

    settings = get_settings()
    db = DbManager()
    await db.start()
    alta = await db.alta_conexion(**mp.conexion(ruta_db, "test"))
    ck("la conexión de pruebas queda dada de alta", bool(alta.get("ok")))

    crud = CrudManager(db, settings)
    manager = ManagerFalso()

    async def nueva_regla(**kw):
        base = {"nombre": "R", "texto": "Texto", "clase": "Error",
                "comparador": "bit", "bit_disparo": 0, "activo": 1}
        base.update(kw)
        res = await crud.crear("alarmas_def", base, db_id="test")
        return int(res["id"])

    # ── Reglas de prueba ──────────────────────────────────────────
    id_bit = await nueva_regla(nombre="Puerta abierta", texto="Puerta abierta",
                               clase="Critical", tag="PLC_1|DB1.puerta",
                               comparador="bit", bit_disparo=0)
    id_temp = await nueva_regla(nombre="Temp alta", texto="Temperatura alta",
                                clase="Error", tag="PLC_1|DB1.temp",
                                comparador=">", valor_limite=80, banda_muerta=2)
    id_off = await nueva_regla(nombre="Silenciada", texto="No debe saltar",
                               tag="PLC_1|DB1.otro", activo=0)
    await nueva_regla(nombre="Sin tag", texto="Nunca se evalúa", tag=None)

    motor = MotorAlarmas(crud, settings)
    motor.db_id = "test"
    await motor.start(manager)

    e = motor.estado()
    ck("carga las 4 reglas", e["reglas_total"] == 4, f"{e['reglas_total']}")
    ck("no vigila la silenciada ni la que no tiene tag",
       e["tags_vigilados"] == 2, f"tags={e['tags_vigilados']}")
    ck("cuenta las reglas sin tag para poder avisar",
       e["reglas_sin_tag"] == 1, f"{e['reglas_sin_tag']}")

    # ── 1 · FLANCOS ───────────────────────────────────────────────
    print("\n--- Flancos: un evento por disparo, no uno por lectura ---")
    for _ in range(5):
        motor.on_mensaje(valor("PLC_1", "DB1.puerta", True))
    await esperar_volcado(motor)

    d = await crud.listar("alarmas", db_id="test", limite=50)
    ck("cinco lecturas seguidas en True generan UN evento",
       d["total"] == 1, f"filas={d['total']}")
    ck("el evento se difunde por WebSocket",
       "alarma.activada" in manager.tipos())

    fila = d["filas"][0]
    ck("severidad 1 para una Critical", fila["severidad"] == 1, str(fila["severidad"]))
    ck("guarda el tag que la disparó", fila["tag"] == "PLC_1|DB1.puerta")
    ck("arranca en estado 'activa'", fila["estado"] == "activa")
    ck("el mensaje es el texto de la regla", fila["mensaje"] == "Puerta abierta")

    # Se apaga y se vuelve a encender: ahora SÍ son dos eventos.
    motor.on_mensaje(valor("PLC_1", "DB1.puerta", False))
    await esperar_volcado(motor)
    motor.on_mensaje(valor("PLC_1", "DB1.puerta", True))
    await esperar_volcado(motor)
    d = await crud.listar("alarmas", db_id="test", limite=50)
    ck("apagar y volver a encender sí genera un segundo evento",
       d["total"] == 2, f"filas={d['total']}")

    # ── 2 · BANDA MUERTA ──────────────────────────────────────────
    print("\n--- Banda muerta: oscilar en el umbral no genera ruido ---")
    antes = (await crud.listar("alarmas", db_id="test", limite=200))["total"]

    motor.on_mensaje(valor("PLC_1", "DB1.temp", 81))     # dispara
    await esperar_volcado(motor)
    # Oscilación típica alrededor de 80. Con banda 2 hay que bajar de 78.
    for v in (79.5, 80.5, 79.0, 80.2, 78.5, 79.9):
        motor.on_mensaje(valor("PLC_1", "DB1.temp", v))
    await esperar_volcado(motor)

    d = await crud.listar("alarmas", db_id="test", limite=200)
    ck("seis oscilaciones dentro de la banda no generan nada",
       d["total"] == antes + 1, f"esperado {antes+1}, hay {d['total']}")

    motor.on_mensaje(valor("PLC_1", "DB1.temp", 70))     # ahora sí normaliza
    await esperar_volcado(motor)
    d = await crud.listar("alarmas", db_id="test", filtros={"tag": "PLC_1|DB1.temp"},
                          limite=50)
    temp = d["filas"][0]
    ck("bajar de la banda sí la normaliza",
       bool(temp["ts_normalizacion"]), str(temp["estado"]))
    ck("la normalización se difunde", "alarma.normalizada" in manager.tipos())

    # ── 3 · PENDIENTES ────────────────────────────────────────────
    print("\n--- Pendiente = sin reconocer, no 'sigue activa' ---")
    pend = await motor.pendientes()
    ids = [f["id"] for f in pend]
    ck("la que se normalizó sola SIGUE pendiente",
       temp["id"] in ids,
       "si falla, el turno siguiente no se entera de que hubo un problema")
    # Las tres pendientes llevan la misma hora de PLC (la de `valor()`), así
    # que manda el orden en que saltaron: la de temperatura fue la última.
    ck("la última en saltar va primero, aunque haya otra más grave",
       bool(pend) and pend[0]["id"] == temp["id"],
       str([(f["id"], f["severidad"]) for f in pend]))
    peor = mas_grave(pend)
    ck("la más grave se sigue sabiendo cuál es, aunque no vaya arriba",
       bool(peor) and peor["severidad"] == 1, str(peor["severidad"]) if peor else "-")

    await motor.reconocer(int(temp["id"]), usuario_id=None)
    pend2 = await motor.pendientes()
    ck("tras reconocerla, sale de pendientes",
       temp["id"] not in [f["id"] for f in pend2])
    ck("el reconocimiento se difunde", "alarma.reconocida" in manager.tipos())

    fila_t = (await crud.obtener("alarmas", int(temp["id"]), db_id="test"))["fila"]
    ck("normalizada + reconocida -> estado 'reconocida'",
       fila_t["estado"] == "reconocida", str(fila_t["estado"]))

    # Reconocer algo que SIGUE activo no debe decir que ya pasó.
    activa = [f for f in pend2 if not f["ts_normalizacion"]]
    if activa:
        await motor.reconocer(int(activa[0]["id"]))
        f2 = (await crud.obtener("alarmas", int(activa[0]["id"]), db_id="test"))["fila"]
        ck("reconocer una que sigue activa la deja en 'activa'",
           f2["estado"] == "activa", str(f2["estado"]))
        ck("...pero con marca de reconocimiento", bool(f2["ts_reconocimiento"]))

    # ── 4 · REINICIO ──────────────────────────────────────────────
    print("\n--- Reinicio: no duplicar el evento que quedó abierto ---")
    motor.on_mensaje(valor("PLC_1", "DB1.temp", 95))     # deja una abierta
    await esperar_volcado(motor)
    abiertas_antes = (await crud.listar("alarmas", db_id="test",
                                        filtros={"estado": "activa"},
                                        limite=50))["total"]
    await motor.stop()

    motor2 = MotorAlarmas(crud, settings)
    motor2.db_id = "test"
    manager2 = ManagerFalso()
    await motor2.start(manager2)

    total_antes = (await crud.listar("alarmas", db_id="test", limite=200))["total"]
    motor2.on_mensaje(valor("PLC_1", "DB1.temp", 96))    # sigue alta
    await esperar_volcado(motor2)
    total_despues = (await crud.listar("alarmas", db_id="test", limite=200))["total"]
    ck("al reiniciar NO crea un segundo evento para la misma alarma",
       total_despues == total_antes,
       f"antes {total_antes}, después {total_despues}")
    ck("adopta el evento abierto que había",
       motor2.reglas[id_temp].evento_id is not None)

    motor2.on_mensaje(valor("PLC_1", "DB1.temp", 60))    # y puede cerrarlo
    await esperar_volcado(motor2)
    cerradas = (await crud.listar("alarmas", db_id="test",
                                  filtros={"estado": "activa"}, limite=50))["total"]
    ck("el evento adoptado se puede normalizar",
       cerradas < abiertas_antes, f"activas ahora {cerradas}")

    # ── 5 · RECARGA ───────────────────────────────────────────────
    print("\n--- Recargar reglas no cierra en falso las activas ---")
    motor2.on_mensaje(valor("PLC_1", "DB1.temp", 99))
    await esperar_volcado(motor2)
    evento = motor2.reglas[id_temp].evento_id
    ck("hay una alarma abierta antes de recargar", evento is not None)

    await crud.actualizar("alarmas_def", id_temp,
                          {"texto": "Temperatura MUY alta"}, db_id="test")
    await motor2.recargar()

    ck("tras editar el texto, la alarma sigue abierta",
       motor2.reglas[id_temp].evento_id == evento,
       "si falla, editar una alarma cerraría todas las activas de la planta")
    ck("y sigue marcada como disparada", motor2.reglas[id_temp].disparada)
    ck("el texto nuevo sí se aplicó",
       motor2.reglas[id_temp].texto == "Temperatura MUY alta")

    # ── Silenciada ────────────────────────────────────────────────
    print("\n--- Una regla con activo=0 no se evalúa ---")
    antes = (await crud.listar("alarmas", db_id="test", limite=200))["total"]
    for _ in range(3):
        motor2.on_mensaje(valor("PLC_1", "DB1.otro", True))
    await esperar_volcado(motor2)
    d = await crud.listar("alarmas", db_id="test", limite=200)
    ck("la silenciada no escribe nada", d["total"] == antes,
       f"id={id_off}")

    async def total_eventos() -> int:
        return (await crud.listar("alarmas", db_id="test", limite=1))["total"]

    async def evento(id_evento: int) -> dict:
        return (await crud.obtener("alarmas", id_evento, db_id="test"))["fila"]

    # ── 6 · LA CONDICIÓN SE PUEDE CAMBIAR ─────────────────────────
    #
    # El editor manda cada celda por separado: primero llega el comparador,
    # solo, y el límite se escribe después. Antes ese primer PATCH se
    # rechazaba siempre («hace falta valor_limite»), la celda volvía a «Bit
    # activo» y no había forma de configurar una alarma analógica.
    print("\n--- La condición se puede cambiar, un campo cada vez ---")
    id_cond = await nueva_regla(nombre="Nivel", texto="Nivel alto",
                                tag="PLC_1|DB1.nivel")
    motivo = ""
    try:
        await crud.actualizar("alarmas_def", id_cond, {"comparador": ">"},
                              db_id="test")
    except Exception as exc:  # noqa: BLE001
        motivo = str(exc)
    ck("pasar de «Bit activo» a «Mayor que» sin mandar el límite se acepta",
       not motivo, motivo[:70])
    guardada = (await crud.obtener("alarmas_def", id_cond, db_id="test"))["fila"]
    ck("y queda guardado así", guardada["comparador"] == ">",
       str(guardada["comparador"]))

    await motor2.recargar()
    motor2.on_mensaje(valor("PLC_1", "DB1.nivel", 999))
    await esperar_volcado(motor2)
    ck("sin límite todavía, la analógica ni salta ni rompe nada",
       motor2.reglas[id_cond].evento_id is None)

    await crud.actualizar("alarmas_def", id_cond, {"valor_limite": 50},
                          db_id="test")
    await motor2.recargar()
    motor2.on_mensaje(valor("PLC_1", "DB1.nivel", 51))
    await esperar_volcado(motor2)
    ck("en cuanto tiene límite, salta",
       motor2.reglas[id_cond].evento_id is not None)

    rechazado = False
    try:
        await crud.actualizar("alarmas_def", id_cond, {"comparador": "casi"},
                              db_id="test")
    except Exception:  # noqa: BLE001
        rechazado = True
    ck("un comparador que no existe se sigue rechazando", rechazado)

    # ── 7 · BIT INACTIVO ──────────────────────────────────────────
    print("\n--- «Bit inactivo»: la alarma de la señal que falta ---")
    id_marcha = await nueva_regla(nombre="Sin marcha",
                                  texto="Falta la señal de marcha",
                                  tag="PLC_1|DB1.marcha", comparador="!bit")
    id_palabra = await nueva_regla(nombre="Permisivo 3",
                                   texto="Se cayó el permisivo 3",
                                   tag="PLC_1|DB1.estado", comparador="!bit",
                                   bit_disparo=3)
    id_bool5 = await nueva_regla(nombre="Bool con bit 5",
                                 texto="Un Bool no tiene bit 5",
                                 tag="PLC_1|DB1.bool5", comparador="bit",
                                 bit_disparo=5)
    await motor2.recargar()

    antes = await total_eventos()
    motor2.on_mensaje(valor("PLC_1", "DB1.marcha", True))
    await esperar_volcado(motor2)
    ck("con el bit a 1 no salta", await total_eventos() == antes)

    motor2.on_mensaje(valor("PLC_1", "DB1.marcha", False))
    await esperar_volcado(motor2)
    ck("con el bit a 0, salta", motor2.reglas[id_marcha].evento_id is not None)

    ev_marcha = motor2.reglas[id_marcha].evento_id
    motor2.on_mensaje(valor("PLC_1", "DB1.marcha", True))
    await esperar_volcado(motor2)
    ck("y al volver a 1 se normaliza",
       ev_marcha is not None and bool((await evento(ev_marcha))["ts_normalizacion"]))

    # En una palabra de estado se mira el bit que se configuró, no el 0.
    motor2.on_mensaje(valor("PLC_1", "DB1.estado", 0b1000))
    await esperar_volcado(motor2)
    ck("palabra con el bit 3 a 1: no salta",
       motor2.reglas[id_palabra].evento_id is None)
    motor2.on_mensaje(valor("PLC_1", "DB1.estado", 0b0111))
    await esperar_volcado(motor2)
    ck("palabra con el bit 3 a 0 (y los demás a 1): salta",
       motor2.reglas[id_palabra].evento_id is not None)

    # Un Bool es UN bit. Antes, con `bit_disparo` distinto de 0 no saltaba
    # nunca; y con «Bit inactivo» habría estado encendida para siempre.
    motor2.on_mensaje(valor("PLC_1", "DB1.bool5", True))
    await esperar_volcado(motor2)
    ck("un Bool salta aunque la regla tenga apuntado otro bit",
       motor2.reglas[id_bool5].evento_id is not None)

    # ── 8 · PAPELERA ──────────────────────────────────────────────
    print("\n--- Papelera: eliminar no borra, y se puede restaurar ---")
    id_pap = await nueva_regla(nombre="Va a la papelera",
                               texto="Se elimina estando activa",
                               clase="Warning", tag="PLC_1|DB1.pap")
    await motor2.recargar()
    motor2.on_mensaje(valor("PLC_1", "DB1.pap", True))
    await esperar_volcado(motor2)
    ev_pap = motor2.reglas[id_pap].evento_id
    ck("la regla tiene su alarma activa antes de eliminarla", ev_pap is not None)
    reglas_antes = motor2.estado()["reglas_total"]

    r = await crud.cambiar_papelera("alarmas_def", id_pap, True, db_id="test")
    ck("eliminar marca la fecha y NO borra la fila",
       bool(r["fila"].get("eliminado_en")), str(r["fila"].get("eliminado_en")))
    fecha_1 = r["fila"].get("eliminado_en")

    await motor2.recargar()
    await esperar_volcado(motor2)
    ck("el motor deja de tenerla cargada", id_pap not in motor2.reglas)
    ck("y deja de contarla entre sus reglas",
       motor2.estado()["reglas_total"] == reglas_antes - 1,
       f"antes {reglas_antes}, ahora {motor2.estado()['reglas_total']}")

    f_pap = await evento(int(ev_pap))
    ck("su alarma activa se cierra, no se queda en «Activa» para siempre",
       bool(f_pap["ts_normalizacion"]) and f_pap["estado"] == "normalizada",
       str(f_pap["estado"]))
    ck("el evento conserva el número de su alarma",
       f_pap["alarma_def_id"] == id_pap, str(f_pap["alarma_def_id"]))
    ck("y sigue PENDIENTE: nadie la había reconocido",
       ev_pap in [f["id"] for f in await motor2.pendientes()])

    antes = await total_eventos()
    for v in (False, True):
        motor2.on_mensaje(valor("PLC_1", "DB1.pap", v))
    await esperar_volcado(motor2)
    ck("eliminada, ya no genera eventos", await total_eventos() == antes)

    r2 = await crud.cambiar_papelera("alarmas_def", id_pap, True, db_id="test")
    ck("eliminarla otra vez conserva la fecha de la primera",
       r2["fila"].get("eliminado_en") == fecha_1)

    # La papelera NO se escribe con un PATCH: ese camino pide solo `Usuarios`
    # y sería un atajo para quitar alarmas sin el rol que exige borrarlas.
    try:
        await crud.actualizar(
            "alarmas_def", id_cond,
            {"eliminado_en": "2026-01-01T00:00:00+00:00"}, db_id="test")
    except Exception:  # noqa: BLE001
        pass
    intacta = (await crud.obtener("alarmas_def", id_cond, db_id="test"))["fila"]
    ck("un PATCH genérico no puede mandar una regla a la papelera",
       not intacta.get("eliminado_en"))

    r = await crud.cambiar_papelera("alarmas_def", id_pap, False, db_id="test")
    ck("restaurar le quita la fecha", not r["fila"].get("eliminado_en"))
    await motor2.recargar()
    ck("y el motor vuelve a vigilarla", id_pap in motor2.reglas)

    motor2.on_mensaje(valor("PLC_1", "DB1.pap", True))
    await esperar_volcado(motor2)
    ck("restaurada con la condición cumpliéndose, abre un evento NUEVO",
       motor2.reglas[id_pap].evento_id not in (None, ev_pap),
       f"antes {ev_pap}, ahora {motor2.reglas[id_pap].evento_id}")

    no_existe = False
    try:
        await crud.cambiar_papelera("alarmas_def", 987654, True, db_id="test")
    except Exception as exc:  # noqa: BLE001
        no_existe = getattr(exc, "codigo", 0) == 404
    ck("eliminar una regla que no existe es un 404, no un acierto", no_existe)

    # Una base creada ANTES de que existiera la papelera no tiene la columna.
    # Tiene que seguir leyéndose igual, y estrenarla sola al eliminar.
    ruta_vieja = str(TMP / "antigua.db")
    await provisionar(**mp.provision(ruta_vieja))
    await db.alta_conexion(**mp.conexion(ruta_vieja, "antigua"))
    antigua = await db._driver_de("antigua")
    # Se le quita la columna para dejarla como estaba una base de entonces.
    # (`DROP COLUMN` existe en SQLite desde la 3.35, de 2021.)
    await antigua._ejecutar_interno(
        "ALTER TABLE alarmas_def DROP COLUMN eliminado_en")
    crud_ant = CrudManager(db, settings)
    id_ant = int((await crud_ant.crear(
        "alarmas_def", {"nombre": "De antes", "texto": "Regla de una base antigua",
                        "clase": "Error", "comparador": "bit", "activo": 1},
        db_id="antigua"))["id"])
    lista = await crud_ant.listar("alarmas_def", db_id="antigua")
    ck("una base sin la columna de la papelera se sigue leyendo",
       lista["total"] == 1 and "eliminado_en" not in lista["filas"][0])
    r = await crud_ant.cambiar_papelera("alarmas_def", id_ant, True,
                                        db_id="antigua")
    ck("y al eliminar la primera, la columna se añade sola",
       bool(r["fila"].get("eliminado_en")))

    # Y la que NO puede estrenarla: el HMI conectado con un usuario de solo
    # datos (lo normal en SQL Server) no tiene permiso de ALTER. Tiene que
    # decirlo con la sentencia exacta, no con un error genérico.
    await antigua._ejecutar_interno(
        "ALTER TABLE alarmas_def DROP COLUMN eliminado_en")
    crud_sin = CrudManager(db, settings)
    ejecutar_de_verdad = antigua._ejecutar_interno

    async def sin_permiso(sql, parametros=None):
        if sql.lstrip().upper().startswith("ALTER"):
            raise RuntimeError("ALTER TABLE permission denied")
        return await ejecutar_de_verdad(sql, parametros)

    antigua._ejecutar_interno = sin_permiso
    aviso = None
    try:
        await crud_sin.cambiar_papelera("alarmas_def", id_ant, True,
                                        db_id="antigua")
    except Exception as exc:  # noqa: BLE001
        aviso = exc
    antigua._ejecutar_interno = ejecutar_de_verdad
    ck("sin permiso para añadirla, no se pierde nada: avisa (409)",
       getattr(aviso, "codigo", 0) == 409, type(aviso).__name__)
    ck("y el aviso trae la sentencia exacta que la crea",
       "ALTER TABLE alarmas_def ADD" in getattr(aviso, "sql", "")
       and "eliminado_en" in getattr(aviso, "sql", ""),
       getattr(aviso, "sql", ""))
    sigue = await crud_sin.listar("alarmas_def", db_id="antigua")
    ck("la regla sigue donde estaba, sin tocar", sigue["total"] == 1)

    # ── 9 · SILENCIAR CON LA ALARMA ACTIVA ────────────────────────
    print("\n--- Silenciar una regla con su alarma activa ---")
    id_sil = await nueva_regla(nombre="Se silencia activa",
                               texto="Se silencia estando activa",
                               tag="PLC_1|DB1.sil")
    await motor2.recargar()
    motor2.on_mensaje(valor("PLC_1", "DB1.sil", True))
    await esperar_volcado(motor2)
    ev_sil = motor2.reglas[id_sil].evento_id

    await crud.actualizar("alarmas_def", id_sil, {"activo": 0}, db_id="test")
    await motor2.recargar()
    await esperar_volcado(motor2)
    ck("el evento se cierra en vez de quedarse colgado",
       ev_sil is not None and bool((await evento(int(ev_sil)))["ts_normalizacion"]))

    await crud.actualizar("alarmas_def", id_sil, {"activo": 1}, db_id="test")
    await motor2.recargar()
    motor2.on_mensaje(valor("PLC_1", "DB1.sil", True))
    await esperar_volcado(motor2)
    ck("al reactivarla con la condición cumpliéndose abre uno nuevo",
       motor2.reglas[id_sil].evento_id not in (None, ev_sil))

    # Una recarga justo mientras se escribe el evento (el editor guarda en
    # ese instante) cambia los objetos de las reglas por otros nuevos. El
    # evento recién abierto no puede quedarse apuntado en el objeto viejo.
    id_car = await nueva_regla(nombre="Recarga a destiempo",
                               texto="Se recarga mientras se escribe",
                               tag="PLC_1|DB1.car")
    await motor2.recargar()
    crear_de_verdad = crud.crear

    async def crear_y_recargar(recurso, datos, **kw):
        res = await crear_de_verdad(recurso, datos, **kw)
        if recurso == "alarmas":
            await motor2.recargar()
        return res

    crud.crear = crear_y_recargar
    motor2.on_mensaje(valor("PLC_1", "DB1.car", True))
    await esperar_volcado(motor2)
    crud.crear = crear_de_verdad
    ev_car = motor2.reglas[id_car].evento_id
    ck("recargar mientras se escribe no pierde el evento recién abierto",
       ev_car is not None)
    motor2.on_mensaje(valor("PLC_1", "DB1.car", False))
    await esperar_volcado(motor2)
    ck("...así que después sí se puede normalizar",
       ev_car is not None and bool((await evento(int(ev_car)))["ts_normalizacion"]))

    # ── 10 · QUIÉN LA RECONOCIÓ, CON NOMBRE ───────────────────────
    print("\n--- La columna «Usuario»: un nombre, no un número ---")
    from app.api.alarm_routes import nombres_de_usuarios  # noqa: E402

    principal = await db._driver_de("test")
    id_ana = int(await principal.insertar("usuarios", {
        "usuario": "ana", "password_hash": "no-es-un-hash",
        "categoria": "Usuarios", "estado": "Activo"}))
    await motor2.reconocer(int(ev_pap), usuario_id=id_ana)
    f_pap = await evento(int(ev_pap))
    ck("reconocer deja apuntado quién fue", f_pap["usuario_id"] == id_ana,
       str(f_pap["usuario_id"]))
    nombres = await nombres_de_usuarios(crud, "usuarios", "test",
                                        [id_ana, 987654])
    ck("ese id se traduce a su nombre", nombres == {id_ana: "ana"}, str(nombres))
    sin_tabla = await nombres_de_usuarios(crud, "no_existe", "test", [id_ana])
    ck("si los nombres no se pueden leer, no se rompe la lista", sin_tabla == {})

    # ── 11 · RESET AL RECONOCER ───────────────────────────────────
    print("\n--- Reconocer con tag de reset: un pulso al PLC ---")

    class PlcFalso:
        """Lo que `main.py` le da al motor para escribir: apunta y, si se
        le pide, falla como fallaría un PLC sin conexión.

        Hace lo mismo que el escritor de verdad: el motor le dice QUÉ hacer
        (poner a 1, poner a 0 o invertir, quizá solo unos bits) y aquí se
        calcula el valor con el tipo del tag y lo que vale ahora —con la
        MISMA función, `reset_alarma.calcular`—. Un tag del que no se dice
        el tipo es un Bool a False, que es lo que era todo hasta la 1.6."""

        def __init__(self) -> None:
            self.escrito = []          # [(clave, valor, usuario)]
            self.pedido = []           # [(clave, accion, mascara)]
            self.rotos = set()
            self.tipos = {}            # clave -> tipo OPC UA
            self.memoria = {}          # clave -> lo que vale ahora

        async def __call__(self, clave, operacion, usuario):
            if clave in self.rotos:
                raise RuntimeError("El PLC 'PLC_1' no está conectado ahora mismo.")
            tipo = self.tipos.get(clave, "Boolean")
            actual = self.memoria.get(clave, False if tipo == "Boolean" else 0)
            nuevo = calcular(operacion, tipo, actual)
            self.memoria[clave] = nuevo
            self.pedido.append((clave, operacion.accion, operacion.mascara))
            self.escrito.append((clave, nuevo, usuario))

        def de(self, clave):
            return [v for c, v, _ in self.escrito if c == clave]

        def pedidos(self, clave):
            return [(a, m) for c, a, m in self.pedido if c == clave]

    plc = PlcFalso()
    motor2.usar_escritor(plc)
    motor2.pulso_reset_ms = 80          # corto, para no dormir un segundo

    RESET_L3 = "PLC_1|DB1.reset_l3"
    RESET_L4 = "PLC_1|DB1.reset_l4"

    async def disparar(nombre, tag, reset):
        rid = await nueva_regla(nombre=nombre, texto=nombre, tag=tag,
                                tag_reconocimiento=reset)
        await motor2.recargar()
        motor2.on_mensaje(valor(*tag.split("|"), True))
        await esperar_volcado(motor2)
        return rid, int(motor2.reglas[rid].evento_id)

    try:
        await nueva_regla(nombre="Reset mal escrito", texto="x",
                          tag="PLC_1|DB1.x", tag_reconocimiento="sin_barra")
        ck("un tag de reset que no es `<plc>|<tag>` se rechaza", False)
    except ErrorCrud:
        ck("un tag de reset que no es `<plc>|<tag>` se rechaza", True)

    _, ev_r1 = await disparar("Falla motor 1", "PLC_1|DB1.f1", RESET_L3)
    ck("la regla trae su tag de reset",
       motor2.estado()["reglas_con_reset"] >= 1)

    # Sin permiso de escritura: ni se escribe ni se reconoce.
    try:
        await motor2.reconocer(ev_r1, usuario="pepe", puede_escribir=False)
        ck("sin permiso de escritura no se puede reconocer", False)
    except ErrorReconocimiento as exc:
        ck("sin permiso de escritura no se puede reconocer (403)",
           exc.codigo == 403, exc.mensaje[:70])
    ck("...y no se escribió nada en el PLC", plc.escrito == [])
    ck("...y la alarma sigue pendiente",
       not (await evento(ev_r1))["ts_reconocimiento"])

    # El PLC no contesta: tampoco se reconoce.
    plc.rotos.add(RESET_L3)
    try:
        await motor2.reconocer(ev_r1, usuario="ana")
        ck("si el reset no sale, la alarma no se reconoce", False)
    except ErrorReconocimiento as exc:
        ck("si el reset no sale, la alarma no se reconoce (409)",
           exc.codigo == 409 and "no está conectado" in exc.mensaje,
           exc.mensaje[:80])
    ck("...y sigue pendiente",
       not (await evento(ev_r1))["ts_reconocimiento"])
    plc.rotos.clear()

    # Ahora sí: 1, se reconoce, y al acabar el pulso, 0.
    r = await motor2.reconocer(ev_r1, usuario_id=id_ana, usuario="ana")
    ck("reconocer escribe un 1 en el tag de reset",
       plc.de(RESET_L3) == [True], str(plc.escrito))
    ck("...firmado por quien reconoció", plc.escrito[-1][2] == "ana")
    ck("la respuesta dice qué reset mandó",
       (r.get("reset") or {}).get("tag") == RESET_L3, str(r))
    ck("y la alarma queda reconocida",
       bool((await evento(ev_r1))["ts_reconocimiento"]))
    await asyncio.sleep(0.25)
    ck("al acabar el pulso vuelve a 0",
       plc.de(RESET_L3) == [True, False], str(plc.de(RESET_L3)))

    # Reconocerla otra vez (dos operadores a la vez): ni firma ni pulso.
    r = await motor2.reconocer(ev_r1, usuario="otro")
    ck("reconocerla dos veces no manda un segundo reset",
       r.get("ya_reconocida") is True and plc.de(RESET_L3) == [True, False])
    ck("...y se queda con la firma del primero",
       (await evento(ev_r1))["usuario_id"] == id_ana)

    # Dos alarmas con el mismo reset, una detrás de otra dentro del pulso:
    # el 0 no puede llegar en medio.
    plc.escrito.clear()
    _, ev_r2 = await disparar("Falla motor 2", "PLC_1|DB1.f2", RESET_L3)
    _, ev_r3 = await disparar("Falla motor 3", "PLC_1|DB1.f3", RESET_L3)
    await motor2.reconocer(ev_r2, usuario="ana")
    await asyncio.sleep(0.04)
    await motor2.reconocer(ev_r3, usuario="ana")
    ck("dos reconocimientos seguidos: dos 1 y ningún 0 a destiempo",
       plc.de(RESET_L3) == [True, True], str(plc.de(RESET_L3)))
    await asyncio.sleep(0.3)
    ck("...y un solo 0 al final", plc.de(RESET_L3) == [True, True, False],
       str(plc.de(RESET_L3)))

    # «Reconocer todas»: un pulso por tag; lo que no se pudo, sin reconocer.
    plc.escrito.clear()
    _, ev_a = await disparar("Falla motor 4", "PLC_1|DB1.f4", RESET_L3)
    _, ev_b = await disparar("Falla motor 5", "PLC_1|DB1.f5", RESET_L3)
    _, ev_c = await disparar("Falla motor 6", "PLC_1|DB1.f6", RESET_L3)
    _, ev_d = await disparar("Falla línea 4", "PLC_1|DB1.f7", RESET_L4)
    _, ev_e = await disparar("Aviso sin reset", "PLC_1|DB1.f8", None)
    plc.rotos.add(RESET_L4)
    antes_pend = len(await motor2.pendientes())
    r = await motor2.reconocer_todas(usuario_id=id_ana, usuario="ana")
    # UN pulso = un solo 1. El 0 que lo cierra llega unas décimas después: en
    # un equipo lento ya está escrito cuando se mira, y eso no es otro pulso.
    ck("«reconocer todas»: UN pulso para tres alarmas con el mismo reset",
       plc.de(RESET_L3)[:1] == [True] and plc.de(RESET_L3).count(True) == 1,
       str(plc.escrito))
    ck("...la del reset que falló se queda sin reconocer, y se dice por qué",
       r.get("sin_reconocer") == 1 and len(r.get("motivos") or []) == 1
       and not (await evento(ev_d))["ts_reconocimiento"], str(r))
    ck("...las demás (con reset y sin él) quedan reconocidas",
       r.get("reconocidas") == antes_pend - 1
       and all([bool((await evento(e))["ts_reconocimiento"])
                for e in (ev_a, ev_b, ev_c, ev_e)]), str(r))
    ck("...y la respuesta lista los resets mandados",
       r.get("resets") == [RESET_L3], str(r.get("resets")))

    # Sin permiso, «reconocer todas» solo reconoce las que no escriben.
    # Antes se deja ACABAR el pulso de arriba: su 0 llega 80 ms después del
    # 1, y en un equipo lento caía justo después de vaciar la lista de
    # escrituras — la comprobación veía «un reset» que no era de este paso.
    await asyncio.sleep(0.3)
    plc.rotos.clear()
    plc.escrito.clear()
    _, ev_f = await disparar("Aviso sin reset 2", "PLC_1|DB1.f9", None)
    r = await motor2.reconocer_todas(usuario="pepe", puede_escribir=False)
    ck("sin permiso, «reconocer todas» no manda ningún reset",
       plc.escrito == [] and not (await evento(ev_d))["ts_reconocimiento"]
       and bool((await evento(ev_f))["ts_reconocimiento"]), str(r))

    # Pulso de 0 ms: se escribe el 1 y el 0 lo pone el PLC.
    motor2.pulso_reset_ms = 0
    await motor2.reconocer(ev_d, usuario="ana")
    await asyncio.sleep(0.1)
    ck("con pulso 0 se escribe el 1 y no se devuelve a 0",
       plc.de(RESET_L4) == [True], str(plc.de(RESET_L4)))

    # ── 11b · QUÉ SE ESCRIBE: ACCIÓN Y MÁSCARA (1.7.0) ────────────
    print("\n--- Reset al reconocer: poner a 0, poner a 1, invertir y máscara ---")
    motor2.pulso_reset_ms = 80

    ck("una alarma de antes (el tag a secas) sigue siendo un PULSO",
       all(r.accion_reset == "pulso" and r.mascara_reset is None
           for r in motor2.reglas.values() if r.tag_reconocimiento))

    # Lo que no se entiende no llega a guardarse.
    for malo, que in (
            ("PLC_1|DB1.x|accion=borrar", "una acción que no existe"),
            ("PLC_1|DB1.x|mascara=0", "una máscara sin ningún bit"),
            ("PLC_1|DB1.x|mascara=zz", "una máscara que no es un número"),
            ("PLC_1|DB1.x|mascara=0x10000000000000000",
             "una máscara de más de 64 bits")):
        try:
            await nueva_regla(nombre="Reset mal puesto", texto="x",
                              tag="PLC_1|DB1.x", tag_reconocimiento=malo)
            ck(f"{que} se rechaza al guardar", False)
        except ErrorCrud as exc:
            ck(f"{que} se rechaza al guardar", exc.codigo in (400, 422),
               exc.mensaje[:70])

    # PONER A 0 SOBRE EL PROPIO TAG DE LA ALARMA: lo que pasó en planta. Con
    # el pulso, el 1 volvía a disparar la alarma que se acababa de reconocer.
    PROPIO = "PLC_1|DB1.falla_propia"
    plc.memoria[PROPIO] = True
    plc.escrito.clear()
    plc.pedido.clear()
    rid_p, ev_p = await disparar("Falla que se baja sola", PROPIO,
                                 PROPIO + "|accion=poner_0")
    ck("la regla guarda el tag a secas y la acción aparte",
       motor2.reglas[rid_p].tag_reconocimiento == PROPIO
       and motor2.reglas[rid_p].accion_reset == "poner_0",
       str(motor2.reglas[rid_p]))
    r = await motor2.reconocer(ev_p, usuario="ana")
    ck("«poner a 0» escribe un 0 al reconocer",
       plc.de(PROPIO) == [False], str(plc.de(PROPIO)))
    ck("...y la respuesta dice qué hizo, sin hablar de pulso",
       r.get("reset") == {"tag": PROPIO, "accion": "poner_0"}, str(r.get("reset")))
    await asyncio.sleep(0.25)
    ck("...y no escribe nada más después (no hay 1 que vuelva a dispararla)",
       plc.de(PROPIO) == [False], str(plc.de(PROPIO)))

    # PONER A 1: se queda a 1.
    PON1 = "PLC_1|DB1.enterado"
    plc.escrito.clear()
    _, ev_1 = await disparar("Aviso con marca", "PLC_1|DB1.h1",
                             PON1 + "|accion=poner_1")
    await motor2.reconocer(ev_1, usuario="ana")
    await asyncio.sleep(0.25)
    ck("«poner a 1» escribe un 1 y no lo baja",
       plc.de(PON1) == [True], str(plc.de(PON1)))

    # INVERTIR: lo contrario de lo que había, cada vez.
    INV = "PLC_1|DB1.conmuta"
    plc.memoria[INV] = True
    plc.escrito.clear()
    _, ev_i1 = await disparar("Conmuta 1", "PLC_1|DB1.h2", INV + "|accion=invertir")
    _, ev_i2 = await disparar("Conmuta 2", "PLC_1|DB1.h3", INV + "|accion=invertir")
    await motor2.reconocer(ev_i1, usuario="ana")
    ck("«invertir» sobre un 1 escribe un 0", plc.de(INV) == [False],
       str(plc.de(INV)))
    await motor2.reconocer(ev_i2, usuario="ana")
    ck("...y otra vez, sobre ese 0, escribe un 1", plc.de(INV) == [False, True],
       str(plc.de(INV)))

    # UN ENTERO SIN MÁSCARA: el pulso es 1 y 0 EN SU TIPO. (Hasta la 1.6 se
    # mandaba True, y un tag entero lo rechazaba: el reset no salía.)
    ENT = "PLC_1|DB1.reset_entero"
    plc.tipos[ENT] = "Int16"
    plc.memoria[ENT] = 0
    plc.escrito.clear()
    _, ev_e1 = await disparar("Falla con reset entero", "PLC_1|DB1.h4", ENT)
    await motor2.reconocer(ev_e1, usuario="ana")
    await asyncio.sleep(0.25)
    ck("un pulso en un tag entero es 1 y luego 0, como números",
       plc.de(ENT) == [1, 0]
       and not any(isinstance(v, bool) for v in plc.de(ENT)), str(plc.de(ENT)))

    # LA MÁSCARA: solo se tocan esos bits.
    PAL = "PLC_1|DB1.palabra"
    plc.tipos[PAL] = "Int16"
    plc.memoria[PAL] = 0x0F0F
    plc.escrito.clear()
    plc.pedido.clear()
    rid_m1, ev_m1 = await disparar("Bit 15 a 1", "PLC_1|DB1.h5",
                                   PAL + "|accion=poner_1|mascara=0x8000")
    ck("la regla guarda la máscara como número",
       motor2.reglas[rid_m1].mascara_reset == 0x8000)
    r = await motor2.reconocer(ev_m1, usuario="ana")
    ck("«poner a 1» con máscara enciende ese bit y deja los demás",
       plc.memoria[PAL] & 0xFFFF == 0x8F0F, hex(plc.memoria[PAL] & 0xFFFF))
    ck("...y en un entero con signo el bit 15 sale como negativo, no fuera de rango",
       plc.memoria[PAL] == 0x8F0F - 0x10000, str(plc.memoria[PAL]))
    ck("...y la respuesta trae la máscara",
       r.get("reset") == {"tag": PAL, "accion": "poner_1", "mascara": "0x8000"},
       str(r.get("reset")))
    _, ev_m2 = await disparar("Bits 0-3 a 0", "PLC_1|DB1.h6",
                              PAL + "|accion=poner_0|mascara=0x000F")
    await motor2.reconocer(ev_m2, usuario="ana")
    ck("«poner a 0» con máscara apaga esos bits y deja los demás",
       plc.memoria[PAL] & 0xFFFF == 0x8F00, hex(plc.memoria[PAL] & 0xFFFF))
    _, ev_m3 = await disparar("Bits 4-11 al revés", "PLC_1|DB1.h7",
                              PAL + "|accion=invertir|mascara=0x0FF0")
    await motor2.reconocer(ev_m3, usuario="ana")
    ck("«invertir» con máscara da la vuelta a esos bits y deja los demás",
       plc.memoria[PAL] & 0xFFFF == 0x80F0, hex(plc.memoria[PAL] & 0xFFFF))
    ck("al escritor le llega la operación con su máscara",
       plc.pedidos(PAL) == [("poner_1", 0x8000), ("poner_0", 0x000F),
                            ("invertir", 0x0FF0)], str(plc.pedidos(PAL)))

    # PULSO CON MÁSCARA: sube esos bits y luego los baja, leyendo otra vez:
    # si el PLC cambió otro bit durante el pulso, ese cambio se respeta.
    PUL = "PLC_1|DB1.ordenes"
    plc.tipos[PUL] = "UInt16"
    plc.memoria[PUL] = 0x00F0
    plc.escrito.clear()
    _, ev_m4 = await disparar("Pulso en bits 0 y 2", "PLC_1|DB1.h8",
                              PUL + "|mascara=0x0005")
    r = await motor2.reconocer(ev_m4, usuario="ana")
    ck("un pulso con máscara sube solo esos bits",
       plc.de(PUL) == [0x00F5], str([hex(v) for v in plc.de(PUL)]))
    ck("...y la respuesta dice que es un pulso, con su duración",
       r.get("reset") == {"tag": PUL, "accion": "pulso", "mascara": "0x0005",
                          "pulso_ms": 80}, str(r.get("reset")))
    plc.memoria[PUL] |= 0x0100          # el PLC mueve OTRO bit entretanto
    await asyncio.sleep(0.25)
    ck("...y al acabar baja esos bits sin pisar el que cambió el PLC",
       plc.de(PUL) == [0x00F5, 0x01F0], str([hex(v) for v in plc.de(PUL)]))

    # Dos pulsos sobre bits DISTINTOS del mismo entero: cada uno con su 0.
    plc.memoria[PUL] = 0
    plc.escrito.clear()
    _, ev_m5 = await disparar("Pulso bit 0", "PLC_1|DB1.h9", PUL + "|mascara=0x0001")
    _, ev_m6 = await disparar("Pulso bit 1", "PLC_1|DB1.h10", PUL + "|mascara=0x0002")
    await motor2.reconocer(ev_m5, usuario="ana")
    await motor2.reconocer(ev_m6, usuario="ana")
    await asyncio.sleep(0.3)
    ck("dos pulsos en bits distintos del mismo entero: suben los dos y bajan los dos",
       plc.de(PUL)[:2] == [1, 3] and plc.memoria[PUL] == 0
       and len(plc.de(PUL)) == 4, str(plc.de(PUL)))

    # Una máscara donde no hay bits que elegir: no se reconoce, y se dice.
    BOOL = "PLC_1|DB1.es_un_bool"
    plc.escrito.clear()
    _, ev_m7 = await disparar("Máscara en un Bool", "PLC_1|DB1.h11",
                              BOOL + "|accion=poner_1|mascara=0x0001")
    try:
        await motor2.reconocer(ev_m7, usuario="ana")
        ck("una máscara sobre un tag booleano no se manda", False)
    except ErrorReconocimiento as exc:
        ck("una máscara sobre un tag booleano no se manda, y dice por qué (409)",
           exc.codigo == 409 and "máscara" in exc.mensaje
           and "reset" in exc.mensaje.lower(), exc.mensaje[:110])
    ck("...no se escribe nada y la alarma sigue pendiente",
       plc.de(BOOL) == [] and not (await evento(ev_m7))["ts_reconocimiento"])

    # Una máscara que no cabe en el tag.
    BYTE = "PLC_1|DB1.un_byte"
    plc.tipos[BYTE] = "Byte"
    _, ev_m8 = await disparar("Bit 8 de un byte", "PLC_1|DB1.h12",
                              BYTE + "|accion=poner_1|mascara=0x0100")
    try:
        await motor2.reconocer(ev_m8, usuario="ana")
        ck("una máscara que no cabe en el tag no se manda", False)
    except ErrorReconocimiento as exc:
        ck("una máscara que no cabe en el tag no se manda, y dice por qué",
           "no cabe" in exc.mensaje and "8 bits" in exc.mensaje, exc.mensaje[:110])

    # Algo ilegible en la columna (escrito a mano en la base, saltándose la
    # validación): la alarma NO se reconoce sin mandar el reset que alguien
    # quiso configurar; se dice, y se arregla en la configuración.
    rid_x, ev_x = await disparar("Reset ilegible", "PLC_1|DB1.h13",
                                 "PLC_1|DB1.algo|accion=poner_0")
    await (await db._driver_de("test"))._ejecutar_interno(
        "UPDATE alarmas_def SET tag_reconocimiento = "
        f"'PLC_1|DB1.algo|accion=borrar' WHERE id = {int(rid_x)}")
    await motor2.recargar()
    plc.escrito.clear()
    try:
        await motor2.reconocer(ev_x, usuario="ana")
        ck("un reset ilegible en la base no se da por bueno", False)
    except ErrorReconocimiento as exc:
        ck("un reset ilegible en la base no se da por bueno: no se reconoce (409)",
           exc.codigo == 409 and "mal puesto" in exc.mensaje, exc.mensaje[:110])
    ck("...ni se escribe nada", plc.escrito == [])

    # «RECONOCER TODAS»: el mismo reset (tag + acción + máscara) UNA vez.
    # Con «invertir» importa de verdad: tres veces lo dejaría al revés.
    TOD = "PLC_1|DB1.conmuta_todas"
    plc.memoria[TOD] = False
    plc.tipos[PUL] = "UInt16"
    plc.memoria[PUL] = 0
    plc.escrito.clear()
    plc.pedido.clear()
    await asyncio.sleep(0.2)
    evs = []
    for n in range(3):
        _, e_ = await disparar(f"Invierte {n}", f"PLC_1|DB1.k{n}",
                               TOD + "|accion=invertir")
        evs.append(e_)
    _, ev_t1 = await disparar("Todas bit 3", "PLC_1|DB1.k3",
                              PUL + "|accion=poner_1|mascara=0x0008")
    _, ev_t2 = await disparar("Todas bit 4", "PLC_1|DB1.k4",
                              PUL + "|accion=poner_1|mascara=0x0010")
    _, ev_t3 = await disparar("Todas bit 4 otra vez", "PLC_1|DB1.k5",
                              PUL + "|accion=poner_1|mascara=0x0010")
    r = await motor2.reconocer_todas(usuario_id=id_ana, usuario="ana")
    ck("«reconocer todas»: tres alarmas que invierten el mismo tag lo invierten UNA vez",
       plc.de(TOD) == [True], str(plc.de(TOD)))
    ck("...y el mismo tag con máscaras distintas son resets distintos: uno por máscara",
       sorted(plc.pedidos(PUL)) == [("poner_1", 0x0008), ("poner_1", 0x0010)]
       and plc.memoria[PUL] == 0x0018, str(plc.pedidos(PUL)))
    ck("...las ilegibles y las que no se pueden mandar siguen pendientes, con su motivo",
       r.get("sin_reconocer") == 3 and len(r.get("motivos") or []) == 3
       and not (await evento(ev_x))["ts_reconocimiento"]
       and not (await evento(ev_m7))["ts_reconocimiento"]
       and not (await evento(ev_m8))["ts_reconocimiento"], str(r))
    ck("...y las demás quedan reconocidas",
       all([bool((await evento(e_))["ts_reconocimiento"])
            for e_ in evs + [ev_t1, ev_t2, ev_t3]]), str(r))

    # LA ÚLTIMA ORDEN MANDA: un «poner a 1» sobre un tag en mitad de un pulso
    # anula el 0 de ese pulso.
    ULT = "PLC_1|DB1.ultima_orden"
    plc.escrito.clear()
    _, ev_u1 = await disparar("Pulso primero", "PLC_1|DB1.k6", ULT)
    _, ev_u2 = await disparar("Luego a 1", "PLC_1|DB1.k7", ULT + "|accion=poner_1")
    await motor2.reconocer(ev_u1, usuario="ana")
    await motor2.reconocer(ev_u2, usuario="ana")
    await asyncio.sleep(0.3)
    ck("un «poner a 1» en mitad de un pulso se queda a 1: el 0 del pulso no llega",
       plc.de(ULT) == [True, True], str(plc.de(ULT)))

    # Se dejan arregladas las tres que no se podían reconocer, para que el
    # resto de la prueba empiece sin pendientes ajenas.
    for rid_malo in (rid_x,):
        await crud.actualizar("alarmas_def", rid_malo,
                              {"tag_reconocimiento": None}, db_id="test")
    for tag_malo in ("PLC_1|DB1.h11", "PLC_1|DB1.h12"):
        for regla_ in list(motor2.reglas.values()):
            if regla_.tag == tag_malo:
                await crud.actualizar("alarmas_def", regla_.id,
                                      {"tag_reconocimiento": None}, db_id="test")
    await motor2.recargar()
    r = await motor2.reconocer_todas(usuario_id=id_ana, usuario="ana")
    ck("corregido el reset en la configuración, ya se pueden reconocer",
       r.get("sin_reconocer") == 0 and r.get("reconocidas") == 3, str(r))
    await asyncio.sleep(0.2)

    # ── 12 · ORDEN DE LAS PENDIENTES ──────────────────────────────
    # Lo que se vio en planta con la 1.6.2: la lista de pendientes salía con
    # la alarma más antigua en la primera fila y las recién saltadas al
    # fondo. Tiene que ser al revés, como el histórico.
    print("\n--- Pendientes: la más reciente primero ---")

    async def saltar(nombre, clase, tag):
        rid = await nueva_regla(nombre=nombre, texto=nombre, clase=clase, tag=tag)
        await motor2.recargar()
        motor2.on_mensaje(valor(*tag.split("|"), True))
        await esperar_volcado(motor2)
        # La hora de activación la pone el servidor al guardar el evento:
        # una pausa mínima para que cada una tenga la suya.
        await asyncio.sleep(0.02)
        return int(motor2.reglas[rid].evento_id)

    # Saltan en este orden, con la más grave la PRIMERA (la más antigua) y
    # un aviso entre dos errores: con el orden de antes saldría arriba la
    # crítica vieja y el resto de antigua a reciente.
    ev_1 = await saltar("Orden · primera, crítica", "Critical", "PLC_1|DB1.o1")
    ev_2 = await saltar("Orden · segunda", "Error", "PLC_1|DB1.o2")
    ev_3 = await saltar("Orden · tercera, aviso", "Warning", "PLC_1|DB1.o3")
    ev_4 = await saltar("Orden · cuarta", "Error", "PLC_1|DB1.o4")
    ev_5 = await saltar("Orden · quinta, la última", "Error", "PLC_1|DB1.o5")
    mias = [ev_5, ev_4, ev_3, ev_2, ev_1]

    pend_o = await motor2.pendientes()
    orden_mias = [f["id"] for f in pend_o if f["id"] in mias]
    ck("las cinco salen de la más reciente a la más antigua",
       orden_mias == mias, f"esperado {mias}, salió {orden_mias}")
    ck("la primera fila es la que saltó la última",
       bool(pend_o) and pend_o[0]["id"] == ev_5,
       str(pend_o[0]["id"]) if pend_o else "-")
    instantes = [_instante(f["ts_activacion"]) for f in pend_o]
    ck("ninguna fila de la lista es más reciente que la que tiene encima",
       all(a >= b for a, b in zip(instantes, instantes[1:])),
       str([f["ts_activacion"] for f in pend_o][:8]))
    ck("la crítica antigua NO se cuela delante de las recientes",
       orden_mias[-1:] == [ev_1], str(orden_mias))
    peor_m = mas_grave([f for f in pend_o if f["id"] in mias])
    ck("...pero sigue siendo «la peor» para el resumen",
       bool(peor_m) and peor_m["id"] == ev_1, str(peor_m["id"]) if peor_m else "-")

    hist = (await crud.listar("alarmas", db_id="test", orden="ts_activacion",
                              descendente=True, limite=200))["filas"]
    orden_hist = [f["id"] for f in hist if f["id"] in mias]
    ck("el histórico las da en el mismo orden",
       orden_hist == mias, f"esperado {mias}, salió {orden_hist}")

    # Marcas escritas de las maneras en que las devuelve cada motor de base
    # (con «Z», con espacio, sin fracción, en otra zona): comparadas como
    # texto se desordenan; como instantes, no.
    sueltas = [
        {"id": 1, "severidad": 2, "ts_activacion": "2026-12-20T08:00:00+00:00"},
        {"id": 2, "severidad": 1, "ts_activacion": "2026-12-21T08:00:00.250000+00:00"},
        {"id": 3, "severidad": 2, "ts_activacion": "2026-12-23T10:59:07+00:00"},
        {"id": 4, "severidad": 2, "ts_activacion": "2026-12-23T10:59:07.250000+00:00"},
        {"id": 5, "severidad": 3, "ts_activacion": "2026-12-23 10:59:07.250"},
        {"id": 6, "severidad": 1, "ts_activacion": "2026-12-22T08:00:00Z"},
        {"id": 7, "severidad": None, "ts_activacion": None},
        # Como la guarda SQLite, en la hora del almacén: las 11:00 en Lima
        # son las 16:00 UTC, más tarde que todas las de arriba.
        {"id": 8, "severidad": 2, "ts_activacion": "2026-12-23 11:00:00.489-05:00"},
    ]
    ck("ordena igual venga la fecha como venga",
       [f["id"] for f in ordenar_pendientes(sueltas)] == [8, 5, 4, 3, 6, 2, 1, 7],
       str([f["id"] for f in ordenar_pendientes(sueltas)]))
    ck("a igual gravedad, la peor es la que lleva más tiempo esperando",
       mas_grave(sueltas)["id"] == 2, str(mas_grave(sueltas)["id"]))
    ck("sin pendientes no hay peor", mas_grave([]) is None)

    # Se reconocen para no dejar nada colgando al apagado de más abajo.
    for ev in mias:
        await motor2.reconocer(ev, usuario="ana")
    ck("reconocidas, salen de la lista",
       not [f for f in await motor2.pendientes() if f["id"] in mias])

    # ── 13 · PENDIENTES SIN LÍMITE ────────────────────────────────
    # Lo que pasaba hasta la 1.6.3: «pendientes» leía los últimos 200 eventos
    # (de cualquier estado) y de ESOS se quedaba con los que estaban sin
    # reconocer. Una alarma sin reconocer con más de 200 eventos por delante
    # no salía en la lista ni contaba en el número de la pestaña, en la
    # campana ni en «reconocer todas». Pendiente es sin reconocer, tenga la
    # antigüedad que tenga.
    print("\n--- Pendientes: todas, por antiguas que sean ---")

    async def evento_suelto(i: int, severidad: int, reconocido: bool) -> int:
        """Un evento escrito directamente en la tabla, como los del motor."""
        res = await crud.crear("alarmas", {
            "mensaje": f"Relleno {i}", "severidad": severidad,
            "estado": "normalizada", "tag": f"PLC_1|DB9.r{i}",
            "ts_normalizacion": "2026-12-23T12:00:00+00:00"}, db_id="test")
        if reconocido:
            await crud.actualizar("alarmas", int(res["id"]), {
                "ts_reconocimiento": "2026-12-23T12:00:01+00:00",
                "estado": "reconocida"}, db_id="test")
        return int(res["id"])

    base_13 = await motor2.resumen_pendientes()
    ev_vieja = await saltar("Límite · la antigua, crítica", "Critical",
                            "PLC_1|DB1.v0")

    # 230 eventos MÁS RECIENTES y ya reconocidos: con el límite de antes, los
    # 200 últimos eran todos de estos y la antigua se quedaba fuera.
    for i in range(230):
        await evento_suelto(i, 3, True)
    r13 = await motor2.resumen_pendientes()
    ids13 = [f["id"] for f in r13["alarmas"]]
    ck("con 230 eventos más recientes, la antigua sin reconocer SIGUE saliendo",
       ev_vieja in ids13, f"pendientes: {len(ids13)}")
    ck("...y cuenta en el total",
       r13["total"] == base_13["total"] + 1 == len(ids13),
       f"total {r13['total']}, en la lista {len(ids13)}, antes {base_13['total']}")
    ck("...y es «la peor», que es lo que pinta la campana",
       bool(r13["peor"]) and r13["peor"]["severidad"] == 1,
       str(r13["peor"] and r13["peor"]["id"]))
    ck("los reconocidos no se cuelan en pendientes",
       all(not f.get("ts_reconocimiento") for f in r13["alarmas"]))

    # Ahora MUCHAS pendientes: más de una página de las que lee el motor
    # (500), todas más recientes que la antigua y ninguna crítica.
    sueltos = [await evento_suelto(1000 + i, 2 + i % 4, False)
               for i in range(520)]
    todo = await motor2.resumen_pendientes()
    ids_t = [f["id"] for f in todo["alarmas"]]
    ck("con más de 500 pendientes salen todas",
       len(ids_t) == todo["total"] == r13["total"] + 520 and not todo["truncado"],
       f"en la lista {len(ids_t)}, total {todo['total']}")
    ck("...ninguna repetida", len(set(ids_t)) == len(ids_t))
    ck("...las recién escritas y la antigua, todas",
       set(sueltos) <= set(ids_t) and ev_vieja in ids_t)
    inst_t = [_instante(f["ts_activacion"]) for f in todo["alarmas"]]
    ck("...y siguen de la más reciente a la más antigua",
       all(a >= b for a, b in zip(inst_t, inst_t[1:])))
    ck("el resumen por gravedad suma el total",
       sum(todo["por_severidad"].values()) == todo["total"]
       and todo["por_severidad"] == contar_por_severidad(todo["alarmas"]),
       str(todo["por_severidad"]))
    ck("`pendientes()` a secas devuelve esa misma lista",
       [f["id"] for f in await motor2.pendientes()] == ids_t)

    # Pidiendo solo unas pocas (o si algún día hay más de las que caben en
    # una lista): vienen las más recientes, se dice que faltan, y el total,
    # el resumen y la peor siguen siendo los de TODAS.
    corta = await motor2.resumen_pendientes(limite=100)
    ck("pidiendo 100 vienen las 100 más recientes",
       [f["id"] for f in corta["alarmas"]] == ids_t[:100],
       str(len(corta["alarmas"])))
    ck("...se avisa de que faltan, con el total de verdad",
       corta["truncado"] is True and corta["total"] == todo["total"],
       f"truncado {corta['truncado']}, total {corta['total']}")
    ck("...el resumen por gravedad es el de todas, no el de esas 100",
       corta["por_severidad"] == todo["por_severidad"],
       f"{corta['por_severidad']} / {todo['por_severidad']}")
    peor_t = mas_grave(todo["alarmas"])
    ck("...y la peor es la antigua crítica, aunque no venga entre las 100",
       bool(corta["peor"]) and bool(peor_t)
       and corta["peor"]["id"] == peor_t["id"]
       and corta["peor"]["severidad"] == 1
       and corta["peor"]["id"] not in [f["id"] for f in corta["alarmas"]],
       f"{corta['peor'] and corta['peor']['id']} / {peor_t and peor_t['id']}")
    una = await motor2.resumen_pendientes(limite=1)
    ck("pidiendo una sola, el total sigue siendo el de verdad (menú principal)",
       len(una["alarmas"]) == 1 and una["total"] == todo["total"],
       f"total {una['total']}")

    # Lo mismo por donde lo piden las pantallas: GET /alarmas/pendientes.
    from types import SimpleNamespace  # noqa: E402
    from app.api.alarm_routes import pendientes as ruta_pendientes  # noqa: E402

    pedido = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        motor_alarmas=motor2, crud_manager=crud, auth_manager=None,
        settings=settings)))
    http_t = await ruta_pendientes(pedido, limite=None)
    ck("la API devuelve todas, con su total",
       http_t["ok"] and [f["id"] for f in http_t["alarmas"]] == ids_t
       and http_t["total"] == todo["total"] and http_t["truncado"] is False,
       f"en la lista {len(http_t['alarmas'])}, total {http_t['total']}")
    http_1 = await ruta_pendientes(pedido, limite=1)
    ck("...y con `limite=1` el total no se queda en 1",
       len(http_1["alarmas"]) == 1 and http_1["total"] == todo["total"]
       and http_1["truncado"] is True
       and bool(http_1["peor"]) and http_1["peor"]["id"] == peor_t["id"]
       and "usuario" in http_1["peor"],
       f"total {http_1['total']}")

    # Las dos piezas del CRUD en que se apoya.
    cuentas = await crud.contar_por("alarmas", "severidad", db_id="test",
                                    nulos=["ts_reconocimiento"])
    ck("contar por gravedad en la base da lo mismo que contar la lista",
       {str(k): v for k, v in cuentas.items()} == todo["por_severidad"],
       str(cuentas))
    try:
        await crud.listar("alarmas", db_id="test", nulos=["no_existe"])
        ck("pedir «sin valor» de una columna que no existe es un error", False)
    except ErrorCrud:
        ck("pedir «sin valor» de una columna que no existe es un error", True)

    # «Reconocer todas» llega también a la antigua (antes miraba los últimos
    # 500 eventos), y avisa a las pantallas UNA vez, no una por alarma.
    avisos_antes = manager2.tipos().count("alarma.reconocida")
    r = await motor2.reconocer_todas(usuario="ana")
    ck("«reconocer todas» reconoce las más de 500, la antigua incluida",
       r.get("reconocidas", 0) + r.get("sin_reconocer", 0) == todo["total"]
       and bool((await evento(ev_vieja))["ts_reconocimiento"])
       and bool((await evento(sueltos[0]))["ts_reconocimiento"]), str(r))
    quedan = await motor2.resumen_pendientes()
    ck("...y no deja pendiente nada de lo que dijo reconocer",
       quedan["total"] == r.get("sin_reconocer", 0) == len(quedan["alarmas"]),
       f"quedan {quedan['total']}, sin reconocer {r.get('sin_reconocer')}")
    avisos = [m for m in manager2.difundido
              if m.get("type") == "alarma.reconocida"][avisos_antes:]
    ck("...con UN solo aviso a las pantallas, que dice cuántas fueron",
       len(avisos) == 1 and avisos[0]["alarma"].get("todas") is True
       and avisos[0]["alarma"].get("cuantas") == r.get("reconocidas"),
       f"{len(avisos)} avisos")
    # La regla de la antigua se suelta, para no dejar nada activo al apagar.
    motor2.on_mensaje(valor("PLC_1", "DB1.v0", False))
    await esperar_volcado(motor2)

    # Apagar a mitad de un pulso: no se queda a 1.
    motor2.pulso_reset_ms = 5000
    plc.escrito.clear()
    _, ev_g = await disparar("Falla al apagar", "PLC_1|DB1.f10", RESET_L3)
    await motor2.reconocer(ev_g, usuario="ana")

    # ── Cierre ────────────────────────────────────────────────────
    await motor2.stop()
    ck("apagar el servicio a mitad de un pulso lo devuelve a 0",
       plc.de(RESET_L3) == [True, False], str(plc.de(RESET_L3)))
    await db.stop()

    print(f"\n{'=' * 58}")
    if FALLOS:
        print(f"  {FALLOS} comprobación(es) FALLARON")
    else:
        print("  Todo correcto: el motor de alarmas funciona de punta a punta.")
    print(f"{'=' * 58}\n")
    await mp.borrar_bases()
    return 1 if FALLOS else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
