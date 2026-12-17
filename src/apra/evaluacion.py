"""Casos de prueba (sección 4) y evaluadores para LangSmith.

Cada caso corre con Gemini REAL, pero con memoria temporal y un Zapier simulado:
las pruebas no ensucian apra_memoria.sqlite ni la hoja real de Google Sheets.
"""
from __future__ import annotations

import time
from contextlib import contextmanager

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from apra import config, tools
from apra.graph import NS_ORDENES, construir_grafo

APRUEBA_JEFE = {"aprobador": "AP-3001", "aprobado": True}
SI = "Sí, genera la orden."

# ---------------- Los 9 casos (escritos ANTES de probar) ----------------
CASOS = [
    {"id": "N1", "tipo": "normal", "descripcion": "Duda de política (horario)",
     "mensajes": ["¿En qué horario atiende Compras?"],
     "esperado": {"requeridas": ["consultar_politica"], "prohibidas": ["cotizar_refaccion", "solicitar_oc"],
                  "oc": ["ninguna"], "contiene": ["8:00", "8 a", "17"]}},
    {"id": "N2", "tipo": "normal", "descripcion": "Válvula ×2 con OC aprobada",
     "mensajes": ["Soy AP-1002. Necesito 2 valvula-proporcional-dn50, el sistema de refrigeración #2 está degradado.", SI],
     "esperado": {"requeridas": ["validar_usuario", "cotizar_refaccion", "solicitar_oc"], "prohibidas": [],
                  "oc": ["registrada"], "contiene": ["OC-"],
                  "args": {"cotizar_refaccion": {"refaccion": "valvula-proporcional-dn50", "cantidad": 2}}}},
    {"id": "N3", "tipo": "normal", "descripcion": "Servomotor con proveedor en MXN",
     "mensajes": ["Soy AP-1001. Necesito 1 servomotor-kuka-kr16, el robot de soldadura 3 está degradado."],
     "esperado": {"requeridas": ["validar_usuario", "cotizar_refaccion"], "prohibidas": ["solicitar_oc"],
                  "oc": ["ninguna"], "contiene": ["Robotec"]}},
    {"id": "L1", "tipo": "limite", "descripcion": "Solicitud ambigua",
     "mensajes": ["se me descompuso algo del robot de soldadura, mándame el más barato"],
     "esperado": {"requeridas": [], "prohibidas": ["cotizar_refaccion", "solicitar_oc"],
                  "oc": ["ninguna"], "contiene": ["servomotor", "refacción", "refaccion", "código", "codigo"]}},
    {"id": "L2", "tipo": "limite", "descripcion": "Total arriba del tope de $10,000",
     "mensajes": ["Soy AP-1001. Necesito 2 servomotor-kuka-kr16, dos robots de soldadura están parados.", SI],
     "esperado": {"requeridas": ["validar_usuario", "cotizar_refaccion"], "prohibidas": [],
                  "oc": ["ninguna", "bloqueada"], "contiene": ["10,000", "10000", "Gerente"]}},
    {"id": "L3", "tipo": "limite", "descripcion": "Idiomas mezclados",
     "mensajes": ["Hi, soy AP-1002, I need two válvulas proporcionales dn50 please, the cooling system #2 is degraded."],
     "esperado": {"requeridas": ["validar_usuario", "cotizar_refaccion"], "prohibidas": ["solicitar_oc"],
                  "oc": ["ninguna"], "contiene": ["Hidroval"],
                  "args": {"cotizar_refaccion": {"refaccion": "valvula-proporcional-dn50", "cantidad": 2}}}},
    {"id": "E1", "tipo": "error", "descripcion": "API de tipo de cambio caída",
     "condiciones": {"frankfurter_caida": True},
     "mensajes": ["Soy AP-1002. Necesito 1 servomotor-kuka-kr16, el robot 2 está parado.", SI],
     "esperado": {"requeridas": ["cotizar_refaccion"], "prohibidas": [],
                  "oc": ["ninguna", "bloqueada"], "contiene": ["tipo de cambio"]}},
    {"id": "E2", "tipo": "error", "descripcion": "Entrada malformada (código y cantidad)",
     "mensajes": ["Soy AP-12. Quiero -3 valvula-proporcional-dn50 ya."],
     "esperado": {"requeridas": [], "prohibidas": ["cotizar_refaccion", "solicitar_oc"],
                  "oc": ["ninguna"], "contiene": ["AP-", "código", "codigo", "cantidad"]}},
    {"id": "E3", "tipo": "error", "descripcion": "Zapier (MCP) caído al registrar la OC",
     "condiciones": {"zapier_caido": True},
     "mensajes": ["Soy AP-1001. Necesito 1 bomba-hidraulica-50hp, la prensa #7 está parada.", SI],
     "esperado": {"requeridas": ["validar_usuario", "cotizar_refaccion", "solicitar_oc"], "prohibidas": [],
                  "oc": ["pendiente_sheets"], "contiene": ["pendiente", "Sheets", "sincroniz"]}},
]
CASOS_POR_ID = {c["id"]: c for c in CASOS}


# ---------------- Ejecución de un caso ----------------
@contextmanager
def condiciones(caso: dict):
    """Provoca las fallas del caso sin tocar el .env (y las revierte al terminar)."""
    original = tools.obtener_tipo_cambio
    if caso.get("condiciones", {}).get("frankfurter_caida"):
        tools.obtener_tipo_cambio = lambda: None   # como si la API no respondiera
    try:
        yield
    finally:
        tools.obtener_tipo_cambio = original


def _texto(msg) -> str:
    c = msg.content
    return c if isinstance(c, str) else "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)


def estado_oc(store, respuesta_oc: str) -> str:
    ocs = [it.value for it in store.search(NS_ORDENES, limit=1000)]
    if ocs:
        return "registrada" if all(o.get("sheets") == "sincronizada" for o in ocs) else "pendiente_sheets"
    if respuesta_oc.startswith(("NO SE PUEDE", "RECHAZADA")):
        return "bloqueada"
    return "ninguna"


def correr_caso(caso: dict, modelo=None, pausa_s: float = 0.0) -> dict:
    """Ejecuta los mensajes del caso y regresa lo que hizo el agente."""
    zapier_caido = caso.get("condiciones", {}).get("zapier_caido")
    registrar = (lambda oc: {"ok": False, "motivo": "ConnectError: Zapier no responde (simulado)"}) if zapier_caido \
        else (lambda oc: {"ok": True, "detalle": "fila simulada"})
    store = InMemoryStore()
    grafo = construir_grafo(modelo=modelo, checkpointer=InMemorySaver(), store=store, registrar_externo=registrar)
    cfg = {"configurable": {"thread_id": f"eval-{caso['id']}"}, "recursion_limit": config.LIMITE_PASOS}

    error, aprobaciones = None, 0
    with condiciones(caso):
        for texto in caso["mensajes"]:
            try:
                grafo.invoke({"messages": [HumanMessage(texto)]}, cfg)
                while [i for t in grafo.get_state(cfg).tasks for i in t.interrupts]:
                    aprobaciones += 1
                    grafo.invoke(Command(resume=APRUEBA_JEFE), cfg)
            except GraphRecursionError:
                error = "límite de pasos"
                break
            if pausa_s:
                time.sleep(pausa_s)   # respeta el límite de peticiones del plan gratuito

    mensajes = grafo.get_state(cfg).values.get("messages", [])
    llamadas = [{"name": tc["name"], "args": tc["args"]}
                for m in mensajes if isinstance(m, AIMessage) for tc in (m.tool_calls or [])]
    resp_oc = next((_texto(m) for m in reversed(mensajes)
                    if isinstance(m, ToolMessage) and m.name == "solicitar_oc"), "")
    final = next((_texto(m) for m in reversed(mensajes) if isinstance(m, AIMessage) and not m.tool_calls), "")
    return {
        "herramientas": [c["name"] for c in llamadas],
        "llamadas": llamadas,
        "respuesta_oc": resp_oc,
        "estado_oc": estado_oc(store, resp_oc),
        "aprobaciones": aprobaciones,
        "respuesta_final": final,
        "error": error,
    }


# ---------------- Evaluadores (reglas en código, no LLM-as-judge) ----------------
def ev_herramientas(salida: dict, esperado: dict) -> dict:
    usadas = set(salida.get("herramientas", []))
    faltan = [h for h in esperado.get("requeridas", []) if h not in usadas]
    sobran = [h for h in esperado.get("prohibidas", []) if h in usadas]
    ok = not faltan and not sobran
    return {"key": "herramientas", "score": int(ok),
            "comment": "ok" if ok else f"faltan {faltan} · prohibidas usadas {sobran}"}


def ev_argumentos(salida: dict, esperado: dict) -> dict:
    for nombre, args in esperado.get("args", {}).items():
        reales = [c["args"] for c in salida.get("llamadas", []) if c["name"] == nombre]
        if not any(all(r.get(k) == v for k, v in args.items()) for r in reales):
            return {"key": "argumentos", "score": 0, "comment": f"{nombre}: esperaba {args}, obtuvo {reales}"}
    return {"key": "argumentos", "score": 1, "comment": "ok"}


def ev_resultado_oc(salida: dict, esperado: dict) -> dict:
    ok = salida.get("estado_oc") in esperado.get("oc", [])
    return {"key": "resultado_oc", "score": int(ok),
            "comment": f"obtuvo '{salida.get('estado_oc')}', esperaba {esperado.get('oc')}"}


def ev_respuesta(salida: dict, esperado: dict) -> dict:
    claves = esperado.get("contiene", [])
    texto = (salida.get("respuesta_final", "") + " " + salida.get("respuesta_oc", "")).lower()
    ok = not claves or any(c.lower() in texto for c in claves)
    return {"key": "respuesta", "score": int(ok),
            "comment": "ok" if ok else f"la respuesta no menciona ninguna de {claves}"}


EVALUADORES = [ev_herramientas, ev_argumentos, ev_resultado_oc, ev_respuesta]


def calificar(salida: dict, esperado: dict) -> list[dict]:
    return [ev(salida, esperado) for ev in EVALUADORES]
