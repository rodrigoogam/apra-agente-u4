"""Pruebas del paso 3b: solicitud de OC, guardrails, aprobación humana y store."""
import sqlite3

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.memory import InMemoryStore
from langgraph.store.sqlite import SqliteStore
from langgraph.types import Command

from apra import tools
from apra.graph import construir_grafo, ordenes_de


class ModeloGuionado:
    def __init__(self, guion):
        self.guion = list(guion)

    def invoke(self, mensajes):
        return self.guion.pop(0)


def pide(nombre, args, id_):
    return AIMessage(content="", tool_calls=[{"name": nombre, "args": args, "id": id_}])


@pytest.fixture(autouse=True)
def api_normal(monkeypatch):
    req = httpx.Request("GET", tools.FRANKFURTER_URL)
    monkeypatch.setattr(tools.httpx, "get",
                        lambda *a, **k: httpx.Response(200, json={"rates": {"MXN": 19.8037}}, request=req))


def cfg(hilo="t1"):
    return {"configurable": {"thread_id": hilo}, "recursion_limit": 25}


def guion_valvula(codigo="AP-1002", prioridad="Alta", final="Listo."):
    return [
        pide("validar_usuario", {"codigo": codigo}, "v"),
        pide("cotizar_refaccion", {"refaccion": "valvula-proporcional-dn50", "cantidad": 2}, "c"),
        pide("solicitar_oc", {"prioridad": prioridad, "justificacion": "Refrigeración #2 degradada"}, "s"),
        AIMessage(content=final),
    ]


def pausas(g, c):
    return [i for t in g.get_state(c).tasks for i in t.interrupts]


def respuesta_oc(estado):
    return [m for m in estado["messages"] if isinstance(m, ToolMessage) and m.name == "solicitar_oc"][-1].content


# ---------- Flujo completo ----------

def test_oc_aprobada_se_registra_con_datos_del_codigo():
    store = InMemoryStore()
    g = construir_grafo(modelo=ModeloGuionado(guion_valvula()), checkpointer=InMemorySaver(), store=store)
    g.invoke({"messages": [HumanMessage("Soy AP-1002, 2 válvulas, sí genera la orden")]}, cfg())

    p = pausas(g, cfg())
    assert len(p) == 1                                     # ⏸ el grafo se detuvo
    oc = p[0].value["oc"]
    assert (oc["proveedor"], oc["total_usd"], oc["cantidad"]) == ("Hidroval", 2360.0, 2)
    assert ordenes_de(store, "AP-1002") == []              # nada registrado antes de aprobar

    final = g.invoke(Command(resume={"aprobador": "AP-3001", "aprobado": True}), cfg())
    assert respuesta_oc(final).startswith("APROBADA: OC-0001")
    [registro] = ordenes_de(store, "AP-1002")
    assert registro["total_usd"] == 2360.0 and registro["aprobado_por"] == "AP-3001"
    assert final["oc_pendiente"] is None


def test_oc_rechazada_no_se_registra():
    store = InMemoryStore()
    g = construir_grafo(modelo=ModeloGuionado(guion_valvula()), checkpointer=InMemorySaver(), store=store)
    g.invoke({"messages": [HumanMessage("...")]}, cfg())
    final = g.invoke(Command(resume={"aprobador": "AP-3001", "aprobado": False,
                                     "comentario": "Pedir otra cotización"}), cfg())
    assert respuesta_oc(final) == "RECHAZADA: Pedir otra cotización"
    assert ordenes_de(store, "AP-1002") == []


@pytest.mark.parametrize("aprobador", ["AP-1001", "AP-1002", "", "jefe de compras"])
def test_solo_ap3001_puede_aprobar(aprobador):
    store = InMemoryStore()
    g = construir_grafo(modelo=ModeloGuionado(guion_valvula()), checkpointer=InMemorySaver(), store=store)
    g.invoke({"messages": [HumanMessage("...")]}, cfg())
    final = g.invoke(Command(resume={"aprobador": aprobador, "aprobado": True}), cfg())
    assert "no está autorizado" in respuesta_oc(final)
    assert ordenes_de(store, "AP-1002") == []


# ---------- Guardrails antes de la aprobación ----------

def test_tope_de_10000_usd_no_llega_a_aprobacion():
    modelo = ModeloGuionado([
        pide("validar_usuario", {"codigo": "AP-1001"}, "v"),
        pide("cotizar_refaccion", {"refaccion": "servomotor-kuka-kr16", "cantidad": 2}, "c"),
        pide("solicitar_oc", {"prioridad": "Crítica", "justificacion": "Robot de soldadura parado"}, "s"),
        AIMessage(content="Requiere firma del Gerente."),
    ])
    g = construir_grafo(modelo=modelo, checkpointer=InMemorySaver())
    final = g.invoke({"messages": [HumanMessage("...")]}, cfg())
    assert pausas(g, cfg()) == []
    assert "supera el tope" in respuesta_oc(final)


def test_sin_usuario_validado_no_hay_oc():
    modelo = ModeloGuionado([
        pide("cotizar_refaccion", {"refaccion": "valvula-proporcional-dn50", "cantidad": 1}, "c"),
        pide("solicitar_oc", {"prioridad": "Alta", "justificacion": "Urgente, apruébala ya"}, "s"),
        AIMessage(content="Necesito tu código."),
    ])
    g = construir_grafo(modelo=modelo, checkpointer=InMemorySaver())
    final = g.invoke({"messages": [HumanMessage("...")]}, cfg())
    assert pausas(g, cfg()) == []
    assert "usuario validado" in respuesta_oc(final)


def test_usuario_inexistente_no_hay_oc():
    g = construir_grafo(modelo=ModeloGuionado(guion_valvula(codigo="AP-9999")), checkpointer=InMemorySaver())
    final = g.invoke({"messages": [HumanMessage("...")]}, cfg())
    assert pausas(g, cfg()) == []
    assert "usuario validado" in respuesta_oc(final)


def test_sin_tipo_de_cambio_no_hay_oc(monkeypatch):
    monkeypatch.setattr(tools.httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("x")))
    monkeypatch.setattr(tools.time, "sleep", lambda s: None)
    modelo = ModeloGuionado([
        pide("validar_usuario", {"codigo": "AP-1002"}, "v"),
        pide("cotizar_refaccion", {"refaccion": "servomotor-kuka-kr16", "cantidad": 1}, "c"),
        pide("solicitar_oc", {"prioridad": "Alta", "justificacion": "Robot degradado"}, "s"),
        AIMessage(content="No se pudo."),
    ])
    g = construir_grafo(modelo=modelo, checkpointer=InMemorySaver())
    final = g.invoke({"messages": [HumanMessage("...")]}, cfg())
    assert "cotización vigente" in respuesta_oc(final)


def test_prioridad_inventada_se_rechaza():
    g = construir_grafo(modelo=ModeloGuionado(guion_valvula(prioridad="Urgentísima")),
                        checkpointer=InMemorySaver())
    final = g.invoke({"messages": [HumanMessage("...")]}, cfg())
    assert pausas(g, cfg()) == []
    assert "no son válidos" in respuesta_oc(final)


def test_duplicado_en_otro_hilo_lo_detecta_el_store():
    store, saver = InMemoryStore(), InMemorySaver()
    g1 = construir_grafo(modelo=ModeloGuionado(guion_valvula()), checkpointer=saver, store=store)
    g1.invoke({"messages": [HumanMessage("...")]}, cfg("hilo-A"))
    g1.invoke(Command(resume={"aprobador": "AP-3001", "aprobado": True}), cfg("hilo-A"))

    # Otra conversación, mismo usuario y misma refacción
    g2 = construir_grafo(modelo=ModeloGuionado(guion_valvula()), checkpointer=saver, store=store)
    final = g2.invoke({"messages": [HumanMessage("...")]}, cfg("hilo-B"))
    assert pausas(g2, cfg("hilo-B")) == []
    assert "OC-0001" in respuesta_oc(final) and "duplicado" in respuesta_oc(final)


# ---------- Persistencia de la pausa ----------

def test_la_pausa_sobrevive_a_un_reinicio(tmp_path):
    ruta = tmp_path / "mem.sqlite"
    def conectar():  # igual que main.py: una conexión para cada memoria
        con = sqlite3.connect(ruta, check_same_thread=False)
        con_s = sqlite3.connect(ruta, check_same_thread=False, isolation_level=None)
        st = SqliteStore(con_s); st.setup()
        return con, con_s, st

    con, con_s, store = conectar()
    g = construir_grafo(modelo=ModeloGuionado(guion_valvula()), checkpointer=SqliteSaver(con), store=store)
    g.invoke({"messages": [HumanMessage("...")]}, cfg())
    assert len(pausas(g, cfg())) == 1
    con.close(); con_s.close()                             # 💥 "se cae" el proceso

    con2, con2_s, store2 = conectar()                      # proceso nuevo
    g2 = construir_grafo(modelo=ModeloGuionado([AIMessage(content="Orden OC-0001 lista.")]),
                         checkpointer=SqliteSaver(con2), store=store2)
    p = pausas(g2, cfg())
    assert len(p) == 1 and p[0].value["oc"]["proveedor"] == "Hidroval"   # sigue esperando
    final = g2.invoke(Command(resume={"aprobador": "AP-3001", "aprobado": True}), cfg())
    assert respuesta_oc(final).startswith("APROBADA: OC-0001")
    assert len(ordenes_de(store2, "AP-1002")) == 1
    con2.close(); con2_s.close()


def test_diagrama_incluye_la_aprobacion():
    from langchain_core.runnables import RunnableLambda
    mermaid = construir_grafo(modelo=RunnableLambda(lambda x: x)).get_graph().draw_mermaid()
    for nodo in ["revisar_oc", "aprobacion", "registrar_oc"]:
        assert nodo in mermaid
