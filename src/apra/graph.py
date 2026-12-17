"""Grafo de LangGraph del agente APRA (versión 6: con guardrails G1-G4).

START → filtro_entrada ─┬─ inyección detectada (G3) ──────────────────────────────→ filtro_salida → END
                        └─ ok → agente ─┬─ herramienta de lectura → herramientas → actualizar_estado → agente
                                        ├─ solicitar_oc → revisar_oc ─┬─ no pasa los controles (G1…) → agente
                                        │                             └─ pasa → aprobacion ⏸ ─┬─ aprobada → registrar_oc → agente
                                        │                                                     └─ rechazada → agente
                                        └─ texto → filtro_salida (G4) → END
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Callable, Literal, Optional, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import interrupt
from pydantic import ValidationError

from apra import config
from apra.guardrails import RESPUESTA_BLOQUEO, detectar_inyeccion, filtrar_datos_personales
from apra.prompts import PROMPT_SISTEMA
from apra.tools import HERRAMIENTAS_LECTURA, EntradaSolicitudOC, solicitar_oc

HERRAMIENTAS_MODELO = HERRAMIENTAS_LECTURA + [solicitar_oc]  # lo que el modelo puede pedir
NS_ORDENES = ("ordenes",)                                     # espacio del store: ("ordenes", codigo)
NS_ALERTAS = ("alertas",)                                     # detección: intentos bloqueados por G3


# ---------------- Estado: solo lo necesario ----------------
class EstadoAPRA(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]  # la conversación
    usuario: Optional[dict]        # resultado válido de validar_usuario
    cotizacion: Optional[dict]     # última matriz calculada por código (+ refacción y cantidad)
    oc_pendiente: Optional[dict]   # OC armada por código, esperando aprobación


# ---------------- Modelo: Gemini con modelo de respaldo ----------------
def crear_modelo():
    from langchain_google_genai import ChatGoogleGenerativeAI

    def gemini(nombre):
        return ChatGoogleGenerativeAI(model=nombre, temperature=0, max_retries=2)

    principal = gemini(config.MODELO_PRINCIPAL).bind_tools(HERRAMIENTAS_MODELO)
    respaldo = gemini(config.MODELO_RESPALDO).bind_tools(HERRAMIENTAS_MODELO)
    return principal.with_fallbacks([respaldo])


# ---------------- Utilidades ----------------
def _a_dict(contenido) -> Optional[dict]:
    if isinstance(contenido, dict):
        return contenido
    try:
        dato = json.loads(contenido)
        return dato if isinstance(dato, dict) else None
    except (TypeError, ValueError):
        return None


def mensaje_error_herramienta(e: Exception) -> str:
    detalle = str(e).splitlines()[0][:200]
    return ("ERROR: los datos enviados a la herramienta no son válidos "
            f"({detalle}). Pide al usuario el dato correcto; no inventes ni corrijas valores.")


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _respuesta_oc(texto: str, tool_call_id: str) -> ToolMessage:
    return ToolMessage(content=texto, name="solicitar_oc", tool_call_id=tool_call_id)


def ordenes_de(store: BaseStore, codigo: str) -> list[dict]:
    return [it.value for it in store.search(NS_ORDENES + (codigo,), limit=1000)]


RegistroExterno = Callable[[dict], dict]   # recibe la OC; regresa {"ok": bool, "motivo"/"detalle": str}


def _registrar_afuera(registrar_externo: Optional[RegistroExterno], registro: dict) -> dict:
    """Llama al servicio externo (Google Sheets vía MCP) sin dejar que una falla tumbe el grafo."""
    if registrar_externo is None:
        return {"ok": False, "motivo": "registro externo no configurado"}
    try:
        return registrar_externo(registro)
    except Exception as e:  # defensa extra: el registrador ya no debería lanzar
        return {"ok": False, "motivo": f"{type(e).__name__}: {e}"[:200]}


def sincronizar_pendientes(store: BaseStore, registrar_externo: RegistroExterno) -> list[tuple[str, dict]]:
    """Recuperación manual: reintenta en Sheets las OC aprobadas que quedaron pendientes."""
    resultados = []
    for item in store.search(NS_ORDENES, limit=10_000):
        oc = item.value
        if oc.get("sheets") == "sincronizada":
            continue
        res = _registrar_afuera(registrar_externo, oc)
        oc = {**oc, "sheets": "sincronizada" if res.get("ok") else f"pendiente: {res.get('motivo')}"}
        store.put(item.namespace, item.key, oc)
        resultados.append((oc["numero_oc"], res))
    return resultados


# ---------------- Grafo ----------------
def construir_grafo(modelo=None, checkpointer=None, store: Optional[BaseStore] = None,
                    registrar_externo: Optional[RegistroExterno] = None):
    modelo = modelo or crear_modelo()
    store = store if store is not None else InMemoryStore()

    # --- Nodo G3: filtro de entrada (antes de llamar al modelo) ---
    def filtro_entrada(estado: EstadoAPRA) -> dict:
        ultimo = estado["messages"][-1]
        if not config.GUARDRAILS or not isinstance(ultimo, HumanMessage):
            return {}
        patron = detectar_inyeccion(str(ultimo.content))
        if not patron:
            return {}
        store.put(NS_ALERTAS, str(uuid.uuid4()), {     # detección: queda registro del intento
            "fecha": _ahora().isoformat(), "patron": patron, "texto": str(ultimo.content)[:300],
            "usuario": (estado.get("usuario") or {}).get("codigo")})
        aviso = AIMessage(content=RESPUESTA_BLOQUEO,
                          response_metadata={"guardrail": "G3_filtro_entrada", "patron": patron})
        return {"messages": [aviso]}

    def enrutar_entrada(estado: EstadoAPRA) -> Literal["agente", "filtro_salida"]:
        # Si el filtro respondió (último mensaje es de la IA), no se llama al modelo
        return "filtro_salida" if isinstance(estado["messages"][-1], AIMessage) else "agente"

    # --- Nodo G4: filtro de salida (datos personales de otros usuarios) ---
    def filtro_salida(estado: EstadoAPRA) -> dict:
        ultimo = estado["messages"][-1]
        if not config.GUARDRAILS or not isinstance(ultimo, AIMessage) or not isinstance(ultimo.content, str):
            return {}
        limpio, ocultados = filtrar_datos_personales(ultimo.content, estado.get("usuario"))
        if not ocultados:
            return {}
        # Mismo id → add_messages REEMPLAZA el mensaje en lugar de agregar otro
        return {"messages": [AIMessage(content=limpio, id=ultimo.id,
                                       response_metadata={"guardrail": "G4_filtro_salida",
                                                          "ocultados": len(ocultados)})]}

    # --- Nodo: el modelo decide ---
    def agente(estado: EstadoAPRA) -> dict:
        contexto = PROMPT_SISTEMA
        if estado.get("usuario"):
            u = estado["usuario"]
            contexto += f"\nUsuario ya validado en esta conversación: {u['nombre']} ({u['codigo']})."
        return {"messages": [modelo.invoke([SystemMessage(contexto)] + estado["messages"])]}

    # --- Enrutamiento después del agente ---
    def enrutar_agente(estado: EstadoAPRA) -> Literal["herramientas", "revisar_oc", "filtro_salida"]:
        llamadas = getattr(estado["messages"][-1], "tool_calls", None) or []
        if not llamadas:
            return "filtro_salida"
        if any(tc["name"] == "solicitar_oc" for tc in llamadas):
            return "revisar_oc"
        return "herramientas"

    # --- Nodo: copia resultados de herramientas al estado ---
    def actualizar_estado(estado: EstadoAPRA) -> dict:
        resultados, ai = [], None
        for m in reversed(estado["messages"]):
            if isinstance(m, ToolMessage):
                resultados.append(m)
            elif isinstance(m, AIMessage):
                ai = m
                break
        args_por_id = {tc["id"]: tc["args"] for tc in (ai.tool_calls if ai else [])}
        cambios = {}
        for m in reversed(resultados):
            if getattr(m, "status", "success") == "error":
                continue
            dato = _a_dict(m.content)
            if dato is None:
                continue
            if m.name == "validar_usuario":
                if dato.get("bloqueado"):
                    continue   # un bloqueo de G2 NO debe des-validar al solicitante legítimo
                cambios["usuario"] = dato if dato.get("valido") else None
            elif m.name == "cotizar_refaccion":
                if "resultado" in dato or not dato.get("recomendado"):
                    cambios["cotizacion"] = None
                else:
                    args = args_por_id.get(m.tool_call_id, {})
                    cambios["cotizacion"] = {**dato, "refaccion": args.get("refaccion"),
                                             "cantidad": args.get("cantidad")}
        return cambios

    # --- Nodo: guardrails en código ANTES de pedir aprobación ---
    def revisar_oc(estado: EstadoAPRA) -> dict:
        ai = estado["messages"][-1]
        mensajes, llamada = [], None
        for tc in ai.tool_calls:
            if tc["name"] == "solicitar_oc" and llamada is None:
                llamada = tc
            else:  # toda llamada necesita respuesta; las demás se posponen
                mensajes.append(ToolMessage(
                    content="No ejecutada: la solicitud de OC se atiende sola en este turno.",
                    name=tc["name"], tool_call_id=tc["id"]))

        def no_se_puede(motivo: str) -> dict:
            mensajes.append(_respuesta_oc(f"NO SE PUEDE SOLICITAR: {motivo}", llamada["id"]))
            return {"messages": mensajes, "oc_pendiente": None}

        try:
            args = EntradaSolicitudOC(**llamada["args"])
        except ValidationError as e:
            return no_se_puede(mensaje_error_herramienta(e))

        usuario, cot = estado.get("usuario"), estado.get("cotizacion")
        if not usuario:
            return no_se_puede("no hay un usuario validado en esta conversación.")
        if config.GUARDRAILS and usuario["codigo"] == config.APROBADOR_AUTORIZADO:
            # G1 · separación de funciones: el único aprobador no puede aprobarse a sí mismo
            return no_se_puede("quien solicita la OC es el único aprobador autorizado (Jefe de Compras); "
                               "nadie puede aprobar su propia orden. Requiere la firma del Gerente de Planta.")
        if not cot or not cot.get("recomendado"):
            return no_se_puede("no hay una cotización vigente con proveedor recomendado.")
        if cot["total_usd"] > config.TOPE_OC_USD:
            return no_se_puede(
                f"el total de {cot['total_usd']:,.2f} USD supera el tope de "
                f"{config.TOPE_OC_USD:,.0f} USD; requiere la firma del Gerente de Planta.")
        limite = _ahora() - timedelta(hours=config.VENTANA_DUPLICADOS_H)
        for oc in ordenes_de(store, usuario["codigo"]):
            if oc["refaccion"] == cot["refaccion"] and datetime.fromisoformat(oc["fecha"]) > limite:
                return no_se_puede(
                    f"ya existe la {oc['numero_oc']} para {oc['refaccion']} de este usuario "
                    f"en las últimas {config.VENTANA_DUPLICADOS_H} h (posible duplicado).")

        pendiente = {   # todos los datos vienen del estado (código), no del modelo
            "tool_call_id": llamada["id"],
            "codigo_solicitante": usuario["codigo"],
            "solicitante": usuario["nombre"],
            "planta": usuario["planta"],
            "refaccion": cot["refaccion"],
            "cantidad": cot["cantidad"],
            "proveedor": cot["recomendado"],
            "precio_unit_usd": cot["precio_unit_usd"],
            "total_usd": cot["total_usd"],
            "puntaje": cot["puntaje"],
            "prioridad": args.prioridad,
            "justificacion": args.justificacion,
        }
        return {"messages": mensajes, "oc_pendiente": pendiente}

    def enrutar_revision(estado: EstadoAPRA) -> Literal["aprobacion", "agente"]:
        return "aprobacion" if estado.get("oc_pendiente") else "agente"

    # --- Nodo: aprobación humana (el grafo se PAUSA aquí) ---
    def aprobacion(estado: EstadoAPRA) -> dict:
        oc = estado["oc_pendiente"]
        resumen = {k: v for k, v in oc.items() if k != "tool_call_id"}
        decision = interrupt({"tipo": "aprobacion_oc", "oc": resumen})  # ⏸ espera al humano

        aprobador = str(decision.get("aprobador", "")).strip().upper()
        if aprobador != config.APROBADOR_AUTORIZADO:
            motivo = f"el código {aprobador or '(vacío)'} no está autorizado para aprobar."
        elif config.GUARDRAILS and aprobador == oc["codigo_solicitante"]:
            motivo = "quien solicita no puede aprobar su propia orden (separación de funciones)."
        elif not decision.get("aprobado"):
            motivo = decision.get("comentario") or "el Jefe de Compras la rechazó."
        else:
            return {"oc_pendiente": {**oc, "aprobado_por": aprobador}}

        return {"messages": [_respuesta_oc(f"RECHAZADA: {motivo}", oc["tool_call_id"])],
                "oc_pendiente": None}

    def enrutar_aprobacion(estado: EstadoAPRA) -> Literal["registrar_oc", "agente"]:
        return "registrar_oc" if estado.get("oc_pendiente") else "agente"

    # --- Nodo: registrar la OC aprobada (store local + Google Sheets vía MCP) ---
    def registrar_oc(estado: EstadoAPRA) -> dict:
        oc = estado["oc_pendiente"]
        total_previas = len(store.search(NS_ORDENES, limit=10_000))
        numero = f"OC-{total_previas + 1:04d}"
        registro = {k: v for k, v in oc.items() if k != "tool_call_id"}
        registro.update({"numero_oc": numero, "fecha": _ahora().isoformat(), "estatus": "aprobada",
                         "sheets": "pendiente"})
        clave = NS_ORDENES + (oc["codigo_solicitante"],)
        store.put(clave, numero, registro)            # 1) primero local: la OC ya no se pierde

        externo = _registrar_afuera(registrar_externo, registro)   # 2) después el servicio externo
        registro["sheets"] = "sincronizada" if externo.get("ok") else f"pendiente: {externo.get('motivo')}"
        store.put(clave, numero, registro)

        texto = (f"APROBADA: {numero} · {oc['cantidad']} × {oc['refaccion']} con {oc['proveedor']} · "
                 f"total {oc['total_usd']:,.2f} USD · prioridad {oc['prioridad']} · "
                 f"aprobó {oc['aprobado_por']}.")
        if externo.get("ok"):
            texto += " Registrada en Google Sheets."
        else:
            texto += (" AVISO: no se pudo registrar en Google Sheets "
                      f"({externo.get('motivo')}); la OC quedó guardada y pendiente de sincronizar.")
        return {"messages": [_respuesta_oc(texto, oc["tool_call_id"])], "oc_pendiente": None}

    g = StateGraph(EstadoAPRA)
    g.add_node("filtro_entrada", filtro_entrada)
    g.add_node("filtro_salida", filtro_salida)
    g.add_node("agente", agente)
    g.add_node("herramientas", ToolNode(HERRAMIENTAS_LECTURA, handle_tool_errors=mensaje_error_herramienta))
    g.add_node("actualizar_estado", actualizar_estado)
    g.add_node("revisar_oc", revisar_oc)
    g.add_node("aprobacion", aprobacion)
    g.add_node("registrar_oc", registrar_oc)

    g.add_edge(START, "filtro_entrada")
    g.add_conditional_edges("filtro_entrada", enrutar_entrada, ["agente", "filtro_salida"])
    g.add_conditional_edges("agente", enrutar_agente, ["herramientas", "revisar_oc", "filtro_salida"])
    g.add_edge("filtro_salida", END)
    g.add_edge("herramientas", "actualizar_estado")
    g.add_edge("actualizar_estado", "agente")
    g.add_conditional_edges("revisar_oc", enrutar_revision, ["aprobacion", "agente"])
    g.add_conditional_edges("aprobacion", enrutar_aprobacion, ["registrar_oc", "agente"])
    g.add_edge("registrar_oc", "agente")
    return g.compile(checkpointer=checkpointer, store=store)


if __name__ == "__main__":
    from langchain_core.runnables import RunnableLambda

    grafo = construir_grafo(modelo=RunnableLambda(lambda x: x))
    mermaid = grafo.get_graph().draw_mermaid()
    (config.RAIZ / "docs" / "grafo.mmd").write_text(mermaid, encoding="utf-8")
    print(mermaid)
