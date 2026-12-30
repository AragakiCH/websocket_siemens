# -*- coding: utf-8 -*-
"""
plc_simulado.py
===============
Un servidor OPC UA que se parece a un S7-1500 con un programa GRANDE, para
probar Psi Core con miles de variables sin tener el PLC delante.

    python tools/plc_simulado.py                      # 5.500 variables
    python tools/plc_simulado.py --tags 1500 --actividad 100

y en Psi Core: Configuración → Conexión PLC → Agregar → Siemens →
`opc.tcp://127.0.0.1:48400`.

No sustituye a un PLC real: reproduce lo que hace LENTA la conversación con
uno, que es justo lo que no se ve con un DB de veinte variables.

  * La misma forma que un S7-1500:  Objects → DeviceSet → PLC_1 →
    DataBlocksGlobal → DB → variables, con node ids `ns=3;s="DB"."var"`,
    structs que son una Variable con sus miembros como hijos, arrays, un
    tipo propio (TIME), UDTs, un struct sin miembros y propiedades `Icon`.
  * Cada petición TARDA (`--latencia-ms`, más `--latencia-item-us` por cada
    nodo que lleva dentro) y se atienden de una en una, como en la CPU.
    Leer un nodo REGISTRADO cuesta `--latencia-item-reg-us`.
  * Tope de MonitoredItems (`--tope-items`): pasado el tope el servidor
    contesta BadTooManyMonitoredItems, igual que la CPU (1.000 en una
    1511/1513, 2.000 en una 1515/1516).
  * «Actividad de planta» (`--actividad N`): N señales repartidas por todos
    los DBs que cambian solas cada `--periodo-actividad` segundos.
  * Con las variables de TU proyecto (`--proyecto exportado.json`): además
    de las generadas, crea las que el proyecto referencia en sus pantallas,
    en sus alarmas y en los elementos de sus recetas, con el mismo nombre
    (`MOTORL34.N49.:10/0`). Así las
    pantallas de verdad enseñan valores sin tener el PLC. Las palabras se
    mueven solas; los bits no (son los que disparan alarmas): se cambian a
    mano o con `pon`.
  * Límites opcionales para probar los caminos de reserva del cliente:
    `--max-refs` (referencias por nodo, con continuation points),
    `--max-cp`, `--max-nodos-browse`, `--max-nodos-read`,
    `--max-registrados`, `--sin-registro`, `--sin-mascara`,
    `--corta-en-bloque` (cierra la conexión ante un Browse de varios nodos).

Puerto de control (el de OPC UA + 1; una orden por línea, responde JSON):
    stats     contadores de peticiones desde el último `reset`
    reset     pone los contadores a cero
    mudo      las subscriptions que existen dejan de entregar cambios (la
              sesión sigue viva): es el fallo que cubre la reconciliación
    sordo <node id>   los cambios de ESE nodo no se notifican nunca, como
              una señal que parpadea más rápido de lo que se muestrea
    pon <node id> <valor>   escribe ese valor, como haría el programa del
              PLC (un bit de falla que se enciende, por ejemplo)
    lee <node id>           devuelve lo que vale ahora ese nodo en el PLC.
    nuevo <DB.struct.variable>   crea esa variable con el servidor en marcha
              (y el DB y los structs que falten), como al cargar en el PLC un
              programa con un bloque nuevo sin que se caiga la sesión

Lo usa `tools/probar_plc_grande.py`. Depende de las tripas del servidor de
asyncua 1.1.x (la versión fijada en requirements.txt).
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import random
import sys
import time
import weakref
from collections import Counter

from asyncua import Server, ua
from asyncua.common.structures104 import new_struct, new_struct_field
from asyncua.server.internal_session import InternalSession
from asyncua.server.monitored_item_service import MonitoredItemService
from asyncua.server.uaprocessor import UaProcessor
from asyncua.ua.ua_binary import struct_from_binary

NS_DI = "http://opcfoundation.org/UA/DI/"
NS_S7 = "http://www.siemens.com/simatic-s7-opcua"

STATS: Counter = Counter()
CFG = argparse.Namespace()
# Continuation points vivos: id -> referencias que faltan por entregar.
_CP: dict = {}
_cp_seq = 0
# Lectura registrada: identificador que da el servidor -> NodeId real.
_REG: dict = {}
_reg_seq = 1_000_000
# Subscriptions (sus servicios de items) que existen, y las que están mudas.
_SERVICIOS: "weakref.WeakSet" = weakref.WeakSet()
_MUDOS: "weakref.WeakSet" = weakref.WeakSet()
# Node ids cuyos cambios no se notifican NUNCA (ni en subscriptions nuevas):
# imita una señal que parpadea más rápido de lo que el servidor muestrea.
_SORDOS: set = set()


async def _tardar(servicio: str, n: int, registrados: int = 0) -> None:
    """Cuenta la petición y la hace esperar lo que tardaría la CPU."""
    STATS[servicio] += 1
    STATS[servicio + "_items"] += n
    STATS["peticiones"] += 1
    espera = (CFG.latencia_ms / 1000.0
              + (n - registrados) * CFG.latencia_item_us / 1e6
              + registrados * CFG.latencia_item_reg_us / 1e6)
    if espera > 0:
        await asyncio.sleep(espera)


def _instalar() -> None:
    """Enseña al servidor de asyncua a comportarse como la CPU."""
    o_read, o_browse = InternalSession.read, InternalSession.browse
    o_write = InternalSession.write
    o_cmi = InternalSession.create_monitored_items
    o_tr = InternalSession.translate_browsepaths_to_nodeids

    async def read(self, params):
        if self.external:
            n = len(params.NodesToRead)
            if CFG.max_nodos_read and n > CFG.max_nodos_read:
                STATS["rechazo_read"] += 1
                raise ua.uaerrors.BadTooManyOperations()
            reg = 0
            for rv in params.NodesToRead:
                real = _REG.get(rv.NodeId)
                if real is not None:
                    rv.NodeId = real
                    reg += 1
            STATS["Read_items_registrados"] += reg
            await _tardar("Read", n, reg)
        return await o_read(self, params)

    async def browse(self, params):
        global _cp_seq
        if not self.external:
            return await o_browse(self, params)
        n = len(params.NodesToBrowse)
        if CFG.max_nodos_browse and n > CFG.max_nodos_browse:
            STATS["rechazo_browse"] += 1
            raise ua.uaerrors.BadTooManyOperations()
        await _tardar("Browse", n)
        res = await o_browse(self, params)
        if CFG.sin_mascara:
            # Servidor torpe: si no se le pide TODO, no manda nombre ni clase.
            for desc, r in zip(params.NodesToBrowse, res):
                if int(desc.ResultMask) != 63 and r.References:
                    r.References = [dataclasses.replace(
                        x, BrowseName=ua.QualifiedName(),
                        NodeClass_=ua.NodeClass.Unspecified)
                        for x in r.References]
        if CFG.max_refs:
            for r in res:
                refs = r.References or []
                if len(refs) <= CFG.max_refs:
                    continue
                if CFG.max_cp and len(_CP) >= CFG.max_cp:
                    r.References = []
                    r.StatusCode = ua.StatusCode(
                        ua.StatusCodes.BadNoContinuationPoints)
                    STATS["sin_cp"] += 1
                    continue
                _cp_seq += 1
                clave = b"cp%d" % _cp_seq
                _CP[clave] = refs[CFG.max_refs:]
                r.References = refs[:CFG.max_refs]
                r.ContinuationPoint = clave
        return res

    async def browse_next(parameters):
        await _tardar("BrowseNext", len(parameters.ContinuationPoints))
        salida = []
        for clave in parameters.ContinuationPoints:
            r = ua.BrowseResult()
            resto = _CP.pop(clave, None)
            if resto is None:
                r.StatusCode = ua.StatusCode(
                    ua.StatusCodes.BadContinuationPointInvalid)
            elif parameters.ReleaseContinuationPoints:
                pass
            elif len(resto) > CFG.max_refs:
                r.References = resto[:CFG.max_refs]
                _CP[clave] = resto[CFG.max_refs:]
                r.ContinuationPoint = clave
            else:
                r.References = resto
            salida.append(r)
        return salida

    async def register_nodes(nodes):
        global _reg_seq
        if CFG.sin_registro:
            raise ua.uaerrors.BadServiceUnsupported()
        if CFG.max_registrados and len(_REG) + len(nodes) > CFG.max_registrados:
            STATS["rechazo_registro"] += 1
            raise ua.uaerrors.BadTooManyOperations()
        await _tardar("RegisterNodes", len(nodes))
        # Una CPU de verdad resuelve aquí cada nombre simbólico: registrar
        # miles de nodos le cuesta bastante más que leerlos ya registrados.
        if CFG.latencia_registro_us > 0:
            await asyncio.sleep(len(nodes) * CFG.latencia_registro_us / 1e6)
        salida = []
        for n in nodes:
            _reg_seq += 1
            alias = ua.NodeId(_reg_seq, 3)
            _REG[alias] = n
            salida.append(alias)
        return salida

    async def write(self, params):
        if self.external:
            await _tardar("Write", len(params.NodesToWrite))
        return await o_write(self, params)

    async def create_monitored_items(self, params):
        if self.external:
            await _tardar("CreateMonitoredItems", len(params.ItemsToCreate))
        return await o_cmi(self, params)

    async def translate(self, params):
        if self.external:
            await _tardar("TranslateBrowsePaths", len(params))
        return await o_tr(self, params)

    InternalSession.read = read
    InternalSession.browse = browse
    InternalSession.write = write
    InternalSession.create_monitored_items = create_monitored_items
    InternalSession.translate_browsepaths_to_nodeids = translate

    # El servidor de asyncua no atiende BrowseNext y contesta a RegisterNodes
    # con los mismos NodeIds («no implementado»). Un S7-1500 hace las dos
    # cosas de verdad, así que aquí se le enseñan.
    o_pm = UaProcessor._process_message

    async def procesar(self, typeid, requesthdr, seqhdr, body):
        if (CFG.corta_en_bloque and typeid == ua.NodeId(
                ua.ObjectIds.BrowseRequest_Encoding_DefaultBinary)):
            # Servidor que no aguanta un Browse de varios nodos: cierra.
            params = struct_from_binary(ua.BrowseParameters, body.copy())
            if len(params.NodesToBrowse) > 1:
                STATS["cortes"] += 1
                return False
        if typeid == ua.NodeId(ua.ObjectIds.BrowseNextRequest_Encoding_DefaultBinary):
            params = struct_from_binary(ua.BrowseNextParameters, body)
            response = ua.BrowseNextResponse()
            response.Parameters.Results = await browse_next(params)
            self.send_response(requesthdr.RequestHandle, seqhdr, response)
            return True
        if typeid == ua.NodeId(ua.ObjectIds.RegisterNodesRequest_Encoding_DefaultBinary):
            params = struct_from_binary(ua.RegisterNodesParameters, body)
            response = ua.RegisterNodesResponse()
            response.Parameters.RegisteredNodeIds = await register_nodes(
                params.NodesToRegister)
            self.send_response(requesthdr.RequestHandle, seqhdr, response)
            return True
        return await o_pm(self, typeid, requesthdr, seqhdr, body)

    UaProcessor._process_message = procesar

    # Tope de MonitoredItems, como el de la CPU.
    o_crear = MonitoredItemService._create_data_change_monitored_item

    async def crear(self, params):
        _SERVICIOS.add(self)
        if CFG.tope_items and len(self._monitored_items) >= CFG.tope_items:
            STATS["items_rechazados"] += 1
            r = ua.MonitoredItemCreateResult()
            r.StatusCode = ua.StatusCode(ua.StatusCodes.BadTooManyMonitoredItems)
            return r
        STATS["items_creados"] += 1
        return await o_crear(self, params)

    MonitoredItemService._create_data_change_monitored_item = crear

    # Subscription MUDA: la sesión vive, pero no entrega ni un cambio.
    o_cambio = MonitoredItemService.datachange_callback

    async def cambio(self, handle, value, error=None):
        if error is None and self in _MUDOS:
            STATS["cambios_no_entregados"] += 1
            return
        if error is None and _SORDOS:
            destino = self.aspace._handle_to_attribute_map.get(handle)
            if destino is not None and destino[0].to_string() in _SORDOS:
                STATS["cambios_no_entregados"] += 1
                return
        return await o_cambio(self, handle, value, error)

    MonitoredItemService.datachange_callback = cambio


def _nid(texto: str, idx: int) -> ua.NodeId:
    return ua.NodeId(texto, idx)


def variables_de_proyecto(ruta: str, plc: str = ""):
    """
    Las variables de un PLC que referencia un proyecto exportado
    (Diseñador → Exportar): las de sus pantallas, las de sus alarmas y las
    de los elementos de sus recetas.

    Devuelve `(plc, [(nombre, es_bit, de_alarma)])`. `plc` vacío = el PLC
    con más referencias. Qué es un bit se deduce del nombre, que es lo
    único que hay en el fichero: `N49.:10/0`, `B3:0.11`, un miembro de una
    palabra (`N7.:7.10`) o la variable de una alarma de bit.
    """
    with open(ruta, encoding="utf-8") as f:
        doc = json.load(f)
    claves: set = set()
    pila = [doc.get("pantallas")]
    while pila:
        x = pila.pop()
        if isinstance(x, str):
            if "|" in x and len(x) <= 400:
                claves.add(x)
        elif isinstance(x, dict):
            pila.extend(x.values())
        elif isinstance(x, (list, tuple)):
            pila.extend(x)
    de_alarma: set = set()
    # Lo que vive en la base: las reglas de alarma y los ELEMENTOS DE
    # RECETA. Un «Campo de receta» no guarda el tag sino el elemento, y el
    # tag está en la fila del elemento: sin leerlo de aquí, las pantallas de
    # recetas saldrían con todos sus campos en «—». Se miran todas las bases
    # que traiga el fichero (los anteriores solo traen `tablas`).
    datos_bd = doc.get("datos_bd") or {}
    juegos = [datos_bd.get("tablas") or {}]
    juegos += [t for t in (datos_bd.get("bases") or {}).values()
               if isinstance(t, dict)]
    for tablas in juegos:
        for fila in tablas.get("alarmas_def") or []:
            if isinstance(fila, dict) and fila.get("tag"):
                claves.add(fila["tag"])
                if str(fila.get("comparador") or "bit") in ("bit", "!bit"):
                    de_alarma.add(fila["tag"])
        for fila in tablas.get("receta_elementos") or []:
            if isinstance(fila, dict) and str(fila.get("tag") or "").strip():
                claves.add(str(fila["tag"]).strip())
    por_plc: Counter = Counter()
    for c in claves:
        pre, _, resto = c.partition("|")
        if resto and pre not in ("interno", "constante") and not pre.startswith("receta"):
            por_plc[pre] += 1
    if not plc:
        plc = por_plc.most_common(1)[0][0] if por_plc else ""
    salida = []
    for c in sorted(claves):
        pre, _, nombre = c.partition("|")
        partes = nombre.split(".")
        if pre != plc or len(partes) < 2 or not all(partes) or '"' in nombre:
            continue
        es_bit = ("/" in partes[-1] or len(partes) >= 4
                  or partes[-2].startswith("B") or c in de_alarma
                  or len(partes) == 2)
        salida.append((nombre, es_bit, c in de_alarma))
    return plc, salida


async def _como_array(nodo, n: int) -> None:
    """ValueRank y ArrayDimensions, como los publica el S7 para un Array."""
    await nodo.write_attribute(
        ua.AttributeIds.ValueRank,
        ua.DataValue(ua.Variant(1, ua.VariantType.Int32)))
    await nodo.write_attribute(
        ua.AttributeIds.ArrayDimensions,
        ua.DataValue(ua.Variant([n], ua.VariantType.UInt32)))


async def construir(server: Server, total: int):
    """Crea el árbol. Devuelve las variables escalares y cuántos DBs hay."""
    idx_di = await server.register_namespace(NS_DI)
    idx = await server.register_namespace(NS_S7)
    assert (idx_di, idx) == (2, 3), (idx_di, idx)

    # Tipo propio del S7: TIME (subtipo de Int32).
    int32 = await server.nodes.base_data_type.get_child(
        ["0:Number", "0:Integer", "0:Int32"])
    dt_time = await int32.add_data_type(ua.NodeId(3003, idx),
                                        ua.QualifiedName("TIME", idx))

    # UDTs: unos cuantos, para que la carga de definiciones de tipo del
    # cliente tenga trabajo real, como en un programa con tipos de usuario.
    udts = []
    for k in range(CFG.udts):
        nodo, _ = await new_struct(server, idx, f"UDT_Tipo{k:02d}", [
            new_struct_field("Valor", ua.VariantType.Float),
            new_struct_field("Min", ua.VariantType.Float),
            new_struct_field("Max", ua.VariantType.Float),
            new_struct_field("Activo", ua.VariantType.Boolean),
        ])
        udts.append(nodo)
    await server.load_data_type_definitions()
    udt_cls = getattr(ua, "UDT_Tipo00") if CFG.udts else None
    # Tipo de struct SIN definición: al cliente le llega como ExtensionObject.
    dt_opaco = await server.nodes.base_structure_type.add_data_type(
        ua.NodeId(3999, idx), ua.QualifiedName("UDT_Opaco", idx))

    deviceset = await server.nodes.objects.add_object(
        ua.NodeId(5001, idx_di), ua.QualifiedName("DeviceSet", idx_di))
    plc = await deviceset.add_object(_nid("PLC", idx),
                                     ua.QualifiedName(CFG.nombre_plc, idx))
    await plc.add_property(_nid("PLC.Icon", idx), ua.QualifiedName("Icon", idx_di),
                           b"\x89PNG", ua.VariantType.ByteString)
    for nombre, valor in (("Manufacturer", "Siemens AG"),
                          ("Model", "CPU 1513-1 PN (simulada)"),
                          ("OrderNumber", "6ES7 513-1AL02-0AB0"),
                          ("SerialNumber", "S C-SIM00001"),
                          ("HardwareRevision", "3"),
                          ("SoftwareRevision", "V2.9.4")):
        await plc.add_property(_nid(f"PLC.{nombre}", idx),
                               ua.QualifiedName(nombre, idx_di), valor)
    for carpeta in ("Counters", "DataBlocksInstance", "Inputs", "Memory",
                    "Outputs", "Timers"):
        await plc.add_object(_nid(carpeta, idx), ua.QualifiedName(carpeta, idx))
    dbs = await plc.add_object(_nid("DataBlocksGlobal", idx),
                               ua.QualifiedName("DataBlocksGlobal", idx))

    hojas = []           # (nodeid, tipo, nombre) de los escalares
    n_hojas = 0
    opaco = ua.ExtensionObject(TypeId=ua.NodeId(3998, idx),
                               Body=b"\x00\x01\x02\x03")
    familias = ("MOTORL", "VALVL", "DB_Linea", "TRANSP", "DOSIF")
    k = 0

    async def var(padre, nid, nombre, valor, vt, dt=None):
        v = await padre.add_variable(_nid(nid, idx), ua.QualifiedName(nombre, idx),
                                     valor, vt, dt)
        await v.set_writable()
        return v

    # ── Las variables del proyecto, con su nombre ──────────────────
    # DB → structs → variable, igual que las publica el S7: cada tramo del
    # nombre (separado por puntos) es un nivel del árbol.
    hechos: dict = {}        # ruta -> nodo (DBs y structs ya creados)
    dbs_proyecto: set = set()
    # Para la orden `nuevo` del puerto de control (ver `_nueva_variable`).
    CFG.nuevo = {"dbs": dbs, "idx": idx, "hechos": hechos, "opaco": opaco,
                 "dt_opaco": dt_opaco}
    for nombre, es_bit, de_alarma in CFG.variables_proyecto:
        partes = nombre.split(".")
        dbs_proyecto.add(partes[0])
        ruta = f'"{partes[0]}"'
        padre = hechos.get(ruta)
        if padre is None:
            padre = hechos[ruta] = await dbs.add_object(
                _nid(ruta, idx), ua.QualifiedName(partes[0], idx))
        for tramo in partes[1:-1]:
            ruta += f'."{tramo}"'
            nodo = hechos.get(ruta)
            if nodo is None:
                nodo = hechos[ruta] = await padre.add_variable(
                    _nid(ruta, idx), ua.QualifiedName(tramo, idx),
                    ua.Variant(opaco, ua.VariantType.ExtensionObject),
                    datatype=dt_opaco.nodeid)
            padre = nodo
        ruta += f'."{partes[-1]}"'
        if es_bit:
            v = await var(padre, ruta, partes[-1], False, ua.VariantType.Boolean)
            hojas.append((v.nodeid, ua.VariantType.Boolean, "proyecto:bit"))
        else:
            v = await var(padre, ruta, partes[-1], 0, ua.VariantType.Int16)
            hojas.append((v.nodeid, ua.VariantType.Int16,
                          "proyecto:alarma" if de_alarma else "proyecto:palabra"))
        n_hojas += 1

    while n_hojas < total:
        k += 1
        db = f"{familias[k % len(familias)]}{k:02d}"
        if db in dbs_proyecto:
            continue
        base = f'"{db}"'
        nodo_db = await dbs.add_object(_nid(base, idx), ua.QualifiedName(db, idx))
        if k % 5 == 0:
            await nodo_db.add_property(_nid(base + ".Icon", idx),
                                       ua.QualifiedName("Icon", idx),
                                       b"\x89PNG", ua.VariantType.ByteString)
        # Escalares directos del DB.
        for nombre, valor, vt, dt in (
                ("Run", False, ua.VariantType.Boolean, None),
                ("Velocidad", 0, ua.VariantType.Int16, None),
                ("Corriente", 0.0, ua.VariantType.Float, None),
                ("T_Marcha", 0, ua.VariantType.Int32, dt_time.nodeid),
                ("Falla", False, ua.VariantType.Boolean, None),
                ("Codigo", 0, ua.VariantType.Int16, None)):
            v = await var(nodo_db, f'{base}."{nombre}"', nombre, valor, vt, dt)
            hojas.append((v.nodeid, vt, nombre))
            n_hojas += 1
        # Structs con miembros (nombres como los de un programa migrado:
        # N43.:9/0).
        for s in range(5):
            sn = f"N{40 + s}"
            st = await nodo_db.add_variable(
                _nid(f'{base}."{sn}"', idx), ua.QualifiedName(sn, idx),
                ua.Variant(opaco, ua.VariantType.ExtensionObject),
                datatype=dt_opaco.nodeid)
            for m in range(5):
                mn = f":{9 + s}/{m}"
                v = await var(st, f'{base}."{sn}"."{mn}"', mn, False,
                              ua.VariantType.Boolean)
                hojas.append((v.nodeid, ua.VariantType.Boolean, mn))
                n_hojas += 1
        # Struct anidado: DB.Estado.Sub.x
        est = await nodo_db.add_variable(
            _nid(f'{base}."Estado"', idx), ua.QualifiedName("Estado", idx),
            ua.Variant(opaco, ua.VariantType.ExtensionObject),
            datatype=dt_opaco.nodeid)
        sub = await est.add_variable(
            _nid(f'{base}."Estado"."Sub"', idx), ua.QualifiedName("Sub", idx),
            ua.Variant(opaco, ua.VariantType.ExtensionObject),
            datatype=dt_opaco.nodeid)
        for nombre, valor, vt in (("Paso", 0, ua.VariantType.Int16),
                                  ("Consigna", 0.0, ua.VariantType.Float),
                                  ("Listo", False, ua.VariantType.Boolean)):
            v = await var(sub, f'{base}."Estado"."Sub"."{nombre}"', nombre,
                          valor, vt)
            hojas.append((v.nodeid, vt, nombre))
            n_hojas += 1
        # Array de enteros: UNA variable, de tipo "Int16[10]".
        hist = await var(nodo_db, f'{base}."Hist"', "Hist",
                         ua.Variant([0] * 10, ua.VariantType.Int16), None)
        await _como_array(hist, 10)
        n_hojas += 1
        # Struct SIN miembros: el cliente tiene que omitirlo.
        await nodo_db.add_variable(
            _nid(f'{base}."Opaco"', idx), ua.QualifiedName("Opaco", idx),
            ua.Variant(opaco, ua.VariantType.ExtensionObject),
            datatype=dt_opaco.nodeid)
        # Array de UDT que el cliente SÍ sabe decodificar: una variable.
        if udt_cls is not None and k % 10 == 3:
            rec = await nodo_db.add_variable(
                _nid(f'{base}."Recetas"', idx), ua.QualifiedName("Recetas", idx),
                ua.Variant([udt_cls(), udt_cls(), udt_cls()],
                           ua.VariantType.ExtensionObject),
                datatype=udts[0].nodeid)
            await _como_array(rec, 3)
            n_hojas += 1
        # Un REAL que vale NaN (una división por cero en el programa): no
        # puede dejar a la vista sin variables.
        if k == 1:
            await var(nodo_db, f'{base}."NoNumero"', "NoNumero",
                      float("nan"), ua.VariantType.Float)
            n_hojas += 1
    return hojas, k


async def _actividad(server: Server, hojas) -> None:
    """Mueve `--actividad` señales repartidas por todo el programa."""
    if not CFG.actividad or not hojas:
        return
    # Solo lo que en una planta se mueve de verdad (marcha, velocidad,
    # corriente, tiempos), en TODOS los DBs. `Codigo` no se toca nunca: es
    # la variable que usan las pruebas para medir.
    candidatas = [h for h in hojas
                  if h[2] in ("Run", "Velocidad", "Corriente", "T_Marcha")]
    paso = max(1, len(candidatas) // CFG.actividad)
    vivas = candidatas[::paso][:CFG.actividad]
    # Y, con `--proyecto`, sus palabras: es lo que hace que las pantallas
    # de verdad se muevan. Los bits y lo que vigila una alarma, no.
    palabras = [h for h in hojas if h[2] == "proyecto:palabra"]
    if palabras and CFG.actividad_proyecto:
        paso = max(1, len(palabras) // CFG.actividad_proyecto)
        vivas = vivas + palabras[::paso][:CFG.actividad_proyecto]
    i = 0
    while True:
        i += 1
        for j, (nid, vt, _nombre) in enumerate(vivas):
            if vt == ua.VariantType.Boolean:
                valor = (i + j) % 2 == 0
            elif vt == ua.VariantType.Float:
                valor = round(random.uniform(0, 100), 2)
            elif _nombre == "proyecto:palabra":
                # Una medida que se mueve poco a poco alrededor de su valor.
                valor = 400 + (j * 37) % 500 + ((i + j) % 9) - 4
            else:
                valor = (i * 7 + j) % 30000
            await server.write_attribute_value(
                nid, ua.DataValue(ua.Variant(valor, vt)))
        STATS["cambios_planta"] += len(vivas)
        await asyncio.sleep(CFG.periodo_actividad)


def _a_valor(texto: str, vt):
    t = texto.strip()
    if vt == ua.VariantType.Boolean:
        return t.lower() in ("1", "true", "si", "sí", "on")
    if vt in (ua.VariantType.Float, ua.VariantType.Double):
        return float(t)
    return int(float(t))


async def _nueva_variable(nombre: str) -> dict:
    """
    `nuevo DB.struct.variable`: crea esa variable CON EL SERVIDOR EN MARCHA,
    y el DB y los structs que falten. Es lo que pasa al cargar en el PLC un
    programa con un bloque nuevo sin que se caiga la sesión: el cliente
    sigue conectado y no se entera de que hay variables que no conoce.

    Mismo criterio que las variables del proyecto: un nombre con `/` es un
    bit; el resto, una palabra (Int16). Todas escribibles.
    """
    n = CFG.nuevo
    partes = nombre.split(".")
    if len(partes) < 2 or not all(partes) or '"' in nombre:
        return {"ok": False, "error": "hace falta DB.variable"}
    ruta = f'"{partes[0]}"'
    padre = n["hechos"].get(ruta)
    if padre is None:
        padre = n["hechos"][ruta] = await n["dbs"].add_object(
            _nid(ruta, n["idx"]), ua.QualifiedName(partes[0], n["idx"]))
    for tramo in partes[1:-1]:
        ruta += f'."{tramo}"'
        nodo = n["hechos"].get(ruta)
        if nodo is None:
            nodo = n["hechos"][ruta] = await padre.add_variable(
                _nid(ruta, n["idx"]), ua.QualifiedName(tramo, n["idx"]),
                ua.Variant(n["opaco"], ua.VariantType.ExtensionObject),
                datatype=n["dt_opaco"].nodeid)
        padre = nodo
    ruta += f'."{partes[-1]}"'
    if "/" in partes[-1]:
        valor, vt = False, ua.VariantType.Boolean
    else:
        valor, vt = 0, ua.VariantType.Int16
    v = await padre.add_variable(
        _nid(ruta, n["idx"]), ua.QualifiedName(partes[-1], n["idx"]), valor, vt)
    await v.set_writable()
    return {"ok": True, "node_id": v.nodeid.to_string()}


async def _control(reader, writer) -> None:
    try:
        while True:
            linea = await reader.readline()
            if not linea:
                break
            orden = linea.decode().strip()
            if orden == "reset":
                STATS.clear()
                respuesta = {}
            elif orden == "mudo":
                for servicio in list(_SERVICIOS):
                    _MUDOS.add(servicio)
                respuesta = {"mudas": len(_MUDOS)}
            elif orden.startswith("sordo "):
                _SORDOS.add(orden[6:].strip())
                respuesta = {"sordos": len(_SORDOS)}
            elif orden.startswith("nuevo "):
                try:
                    respuesta = await _nueva_variable(orden[6:].strip())
                except Exception as exc:  # noqa: BLE001
                    respuesta = {"ok": False, "error": str(exc)}
            elif orden.startswith("pon "):
                # `pon <node id> <valor>`: el valor es lo último de la línea
                # (un node id puede llevar espacios).
                nid_txt, _, valor_txt = orden[4:].rpartition(" ")
                try:
                    nid = ua.NodeId.from_string(nid_txt.strip())
                    vt = (await CFG.server.get_node(nid).read_data_value()
                          ).Value.VariantType
                    await CFG.server.write_attribute_value(
                        nid, ua.DataValue(ua.Variant(_a_valor(valor_txt, vt), vt)))
                    respuesta = {"ok": True}
                except Exception as exc:  # noqa: BLE001
                    respuesta = {"ok": False, "error": str(exc)}
            elif orden.startswith("lee "):
                # `lee <node id>`: lo que vale AHORA en el PLC, visto desde
                # el propio PLC y no desde quien escribió.
                try:
                    nid = ua.NodeId.from_string(orden[4:].strip())
                    dv = await CFG.server.get_node(nid).read_data_value()
                    respuesta = {"ok": True, "valor": dv.Value.Value,
                                 "tipo": dv.Value.VariantType.name}
                except Exception as exc:  # noqa: BLE001
                    respuesta = {"ok": False, "error": str(exc)}
            else:
                respuesta = dict(STATS)
            writer.write((json.dumps(respuesta) + "\n").encode())
            await writer.drain()
    except Exception:  # noqa: BLE001
        pass
    finally:
        writer.close()


async def main() -> None:
    _instalar()
    server = Server()
    await server.init()
    server.set_endpoint(f"opc.tcp://{CFG.host}:{CFG.puerto}")
    server.set_server_name("S7-1500 simulado (Psi Core)")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    CFG.server = server
    t0 = time.monotonic()
    hojas, n_dbs = await construir(server, CFG.tags)
    async with server:
        ctl = await asyncio.start_server(_control, "127.0.0.1", CFG.puerto + 1)
        print(f"LISTO opc.tcp://{CFG.host}:{CFG.puerto}  dbs={n_dbs}  "
              f"variables={len(hojas)}  "
              f"del_proyecto={len(CFG.variables_proyecto)}  "
              f"construido_en={time.monotonic() - t0:.1f}s", flush=True)
        try:
            await _actividad(server, hojas)
            await asyncio.Event().wait()
        finally:
            ctl.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(
        description="S7-1500 simulado con un programa grande (OPC UA).")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--puerto", type=int, default=48400)
    p.add_argument("--tags", type=int, default=5500,
                   help="variables aproximadas (defecto 5500)")
    p.add_argument("--udts", type=int, default=30)
    p.add_argument("--nombre-plc", default="PLC_1")
    p.add_argument("--latencia-ms", type=float, default=6.0,
                   help="lo que tarda CADA petición (defecto 6 ms)")
    p.add_argument("--latencia-item-us", type=float, default=40.0,
                   help="extra por nodo dentro de la petición (µs)")
    p.add_argument("--latencia-item-reg-us", type=float, default=-1.0,
                   help="extra por nodo REGISTRADO (defecto: igual que sin registrar)")
    p.add_argument("--latencia-registro-us", type=float, default=0.0,
                   help="Lo que tarda de MÁS RegisterNodes por cada nodo, en "
                        "microsegundos (la CPU resuelve cada nombre).")
    p.add_argument("--tope-items", type=int, default=1000,
                   help="MonitoredItems que admite (0 = sin tope)")
    p.add_argument("--actividad", type=int, default=200,
                   help="señales que cambian solas (0 = ninguna)")
    p.add_argument("--periodo-actividad", type=float, default=0.5)
    p.add_argument("--proyecto", default="",
                   help="proyecto exportado (.json): crea además las "
                        "variables que referencia, con su nombre")
    p.add_argument("--plc", default="",
                   help="con --proyecto: de qué PLC del fichero (su id, p. "
                        "ej. 192.168.0.2). Vacío = el más referenciado")
    p.add_argument("--actividad-proyecto", type=int, default=150,
                   help="con --proyecto: cuántas de sus palabras se mueven "
                        "solas (0 = ninguna)")
    p.add_argument("--max-refs", type=int, default=0)
    p.add_argument("--max-cp", type=int, default=0)
    p.add_argument("--max-nodos-browse", type=int, default=0)
    p.add_argument("--max-nodos-read", type=int, default=0)
    p.add_argument("--max-registrados", type=int, default=0)
    p.add_argument("--sin-registro", action="store_true")
    p.add_argument("--sin-mascara", action="store_true")
    p.add_argument("--corta-en-bloque", action="store_true")
    p.parse_args(namespace=CFG)
    if CFG.latencia_item_reg_us < 0:
        CFG.latencia_item_reg_us = CFG.latencia_item_us
    CFG.variables_proyecto = []
    if CFG.proyecto:
        plc, CFG.variables_proyecto = variables_de_proyecto(CFG.proyecto, CFG.plc)
        print(f"Proyecto: {len(CFG.variables_proyecto)} variables del PLC "
              f"«{plc}».", flush=True)
    logging.basicConfig(level=logging.ERROR)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
