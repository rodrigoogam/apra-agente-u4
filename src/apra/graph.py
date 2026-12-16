"""Grafo de LangGraph del agente APRA (versión 3a: herramientas de solo lectura).

    START → agente ─┬─ ¿pidió herramienta? ─ sí → herramientas → actualizar_estado → agente
                    └─ no → END
"""
from __future__ import annotations

import json
from typing import Annotated, Literal, Optional, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from apra import config
from apra.prompts import PROMPT_SISTEMA
from apra.tools import HERRAMIENTAS_LECTURA

HERRAMIENTAS = HERRAMIENTAS_LECTURA


# ---------------- Estado: solo lo necesario ----------------
class EstadoAPRA(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]  # la conversación (se agrega, no se reemplaza)
    usuario: Optional[dict]      # resultado válido de validar_usuario
    cotizacion: Optional[dict]   # última matriz calculada por código (+ refacción y cantidad)


# ---------------- Modelo: Gemini con modelo de respaldo ----------------
def crear_modelo():
    from langchain_google_genai import ChatGoogleGenerativeAI

    def gemini(nombre):
        return ChatGoogleGenerativeAI(model=nombre, temperature=0, max_retries=2)

    principal = gemini(config.MODELO_PRINCIPAL).bind_tools(HERRAMIENTAS)
    respaldo = gemini(config.MODELO_RESPALDO).bind_tools(HERRAMIENTAS)
    return principal.with_fallbacks([respaldo])  # si el principal falla, responde el respaldo


# ---------------- Utilidades ----------------
def _a_dict(contenido) -> Optional[dict]:
    """El contenido de un ToolMessage llega como texto JSON; lo convierte en dict."""
    if isinstance(contenido, dict):
        return contenido
    try:
        dato = json.loads(contenido)
        return dato if isinstance(dato, dict) else None
    except (TypeError, ValueError):
        return None


def mensaje_error_herramienta(e: Exception) -> str:
    """Convierte un error de herramienta (p. ej. validación de Pydantic) en un aviso para el modelo."""
    detalle = str(e).splitlines()[0][:200]
    return ("ERROR: los datos enviados a la herramienta no son válidos "
            f"({detalle}). Pide al usuario el dato correcto; no inventes ni corrijas valores.")


# ---------------- Grafo ----------------
def construir_grafo(modelo=None, checkpointer=None):
    modelo = modelo or crear_modelo()

    def agente(estado: EstadoAPRA) -> dict:
        contexto = PROMPT_SISTEMA
        if estado.get("usuario"):
            u = estado["usuario"]
            contexto += f"\nUsuario ya validado en esta conversación: {u['nombre']} ({u['codigo']})."
        respuesta = modelo.invoke([SystemMessage(contexto)] + estado["messages"])
        return {"messages": [respuesta]}

    def debe_usar_herramienta(estado: EstadoAPRA) -> Literal["herramientas", "__end__"]:
        """Enrutamiento condicional: si el modelo pidió herramientas, ejecútalas; si no, termina."""
        ultimo = estado["messages"][-1]
        return "herramientas" if getattr(ultimo, "tool_calls", None) else END

    def actualizar_estado(estado: EstadoAPRA) -> dict:
        """Copia al estado los resultados que se usarán después (usuario y cotización)."""
        mensajes = estado["messages"]
        # Buscar hacia atrás los ToolMessage de este turno y el AIMessage que los pidió
        resultados, ai = [], None
        for m in reversed(mensajes):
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
                cambios["usuario"] = dato if dato.get("valido") else None
            elif m.name == "cotizar_refaccion":
                if "resultado" in dato or not dato.get("recomendado"):
                    cambios["cotizacion"] = None
                else:
                    args = args_por_id.get(m.tool_call_id, {})
                    cambios["cotizacion"] = {**dato, "refaccion": args.get("refaccion"),
                                             "cantidad": args.get("cantidad")}
        return cambios

    g = StateGraph(EstadoAPRA)
    g.add_node("agente", agente)
    g.add_node("herramientas", ToolNode(HERRAMIENTAS, handle_tool_errors=mensaje_error_herramienta))
    g.add_node("actualizar_estado", actualizar_estado)

    g.add_edge(START, "agente")
    g.add_conditional_edges("agente", debe_usar_herramienta, ["herramientas", END])
    g.add_edge("herramientas", "actualizar_estado")
    g.add_edge("actualizar_estado", "agente")
    return g.compile(checkpointer=checkpointer)


if __name__ == "__main__":
    # python -m apra.graph  → guarda el diagrama Mermaid generado desde el código
    from langchain_core.runnables import RunnableLambda

    grafo = construir_grafo(modelo=RunnableLambda(lambda x: x))  # el modelo no importa para dibujar
    mermaid = grafo.get_graph().draw_mermaid()
    (config.RAIZ / "docs" / "grafo.mmd").write_text(mermaid, encoding="utf-8")
    print(mermaid)
