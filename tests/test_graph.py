"""Pruebas del grafo con un modelo SIMULADO (no gasta cuota de Gemini).

El modelo falso regresa respuestas guionizadas; así se prueba el enrutamiento,
el estado, la memoria y las condiciones de paro sin depender del LLM.
"""
import sqlite3

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphRecursionError

from apra import tools
from apra.graph import construir_grafo


class ModeloGuionado:
    """Sustituto del LLM: cada llamada regresa la siguiente respuesta del guion."""

    def __init__(self, guion):
        self.guion = list(guion)

    def invoke(self, mensajes):
        return self.guion.pop(0)


def pide(nombre, args, id_="1"):
    return AIMessage(content="", tool_calls=[{"name": nombre, "args": args, "id": id_}])


@pytest.fixture(autouse=True)
def api_normal(monkeypatch):
    req = httpx.Request("GET", tools.FRANKFURTER_URL)
    monkeypatch.setattr(tools.httpx, "get",
                        lambda *a, **k: httpx.Response(200, json={"rates": {"MXN": 19.8037}}, request=req))


@pytest.fixture
def saver(tmp_path):
    con = sqlite3.connect(tmp_path / "mem.sqlite", check_same_thread=False)
    yield SqliteSaver(con), tmp_path / "mem.sqlite"
    con.close()


CFG = {"configurable": {"thread_id": "t1"}, "recursion_limit": 15}


def test_flujo_validar_y_cotizar_guarda_estado(saver):
    modelo = ModeloGuionado([
        pide("validar_usuario", {"codigo": "AP-1002"}, "a"),
        pide("cotizar_refaccion", {"refaccion": "valvula-proporcional-dn50", "cantidad": 2}, "b"),
        AIMessage(content="Hidroval, total 2360 USD."),
    ])
    g = construir_grafo(modelo=modelo, checkpointer=saver[0])
    final = g.invoke({"messages": [HumanMessage("Soy AP-1002, 2 válvulas")]}, CFG)

    assert final["usuario"]["nombre"] == "Mariana Lopez"
    assert final["cotizacion"]["recomendado"] == "Hidroval"
    assert final["cotizacion"]["total_usd"] == 2360.00
    assert final["cotizacion"]["cantidad"] == 2          # viene de los argumentos, no del texto


def test_argumentos_invalidos_no_tumban_el_grafo(saver):
    modelo = ModeloGuionado([
        pide("validar_usuario", {"codigo": "AP-12"}),
        AIMessage(content="Tu código no es válido."),
    ])
    g = construir_grafo(modelo=modelo, checkpointer=saver[0])
    final = g.invoke({"messages": [HumanMessage("Soy AP-12")]}, CFG)

    error = [m for m in final["messages"] if isinstance(m, ToolMessage)][0]
    assert error.status == "error" and "no son válidos" in error.content
    assert final.get("usuario") is None


def test_api_caida_borra_la_cotizacion(saver, monkeypatch):
    def falla(*a, **k):
        raise httpx.ConnectError("sin red")
    monkeypatch.setattr(tools.httpx, "get", falla)
    monkeypatch.setattr(tools.time, "sleep", lambda s: None)
    modelo = ModeloGuionado([
        pide("cotizar_refaccion", {"refaccion": "servomotor-kuka-kr16", "cantidad": 1}),
        AIMessage(content="No pude consultar el tipo de cambio."),
    ])
    g = construir_grafo(modelo=modelo, checkpointer=saver[0])
    final = g.invoke({"messages": [HumanMessage("1 servomotor")]}, CFG)
    assert final.get("cotizacion") is None


def test_memoria_sobrevive_a_un_reinicio(saver):
    modelo = ModeloGuionado([pide("validar_usuario", {"codigo": "AP-1001"}), AIMessage(content="Hola Javier.")])
    construir_grafo(modelo=modelo, checkpointer=saver[0]).invoke(
        {"messages": [HumanMessage("Soy AP-1001")]}, CFG)

    # "Reinicio": nueva conexión al mismo archivo y un grafo nuevo
    con2 = sqlite3.connect(saver[1], check_same_thread=False)
    g2 = construir_grafo(modelo=ModeloGuionado([]), checkpointer=SqliteSaver(con2))
    estado = g2.get_state(CFG).values
    con2.close()
    assert estado["usuario"]["nombre"] == "Javier Ortega"
    assert len(estado["messages"]) == 4   # humano, pide herramienta, resultado, respuesta


def test_limite_de_pasos_detiene_ciclos(saver):
    modelo = ModeloGuionado([pide("consultar_politica", {"tema": "montos"}, str(i)) for i in range(20)])
    g = construir_grafo(modelo=modelo, checkpointer=saver[0])
    with pytest.raises(GraphRecursionError):
        g.invoke({"messages": [HumanMessage("ciclo")]}, {**CFG, "recursion_limit": 6})


def test_diagrama_coincide_con_el_codigo():
    from langchain_core.runnables import RunnableLambda
    mermaid = construir_grafo(modelo=RunnableLambda(lambda x: x)).get_graph().draw_mermaid()
    for nodo in ["agente", "herramientas", "actualizar_estado", "__start__", "__end__"]:
        assert nodo in mermaid
