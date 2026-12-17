"""Pruebas del paso 4: registro en Google Sheets vía MCP (Zapier SIMULADO, sin internet)."""
import asyncio

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from apra import mcp_zapier, tools
from apra.graph import construir_grafo, ordenes_de, sincronizar_pendientes

COLS = {f"COL${l}": {"type": "string", "description": c}
        for l, c in zip("ABCDEFGHIJ", mcp_zapier.COLUMNAS)}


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


def guion():
    return [
        pide("validar_usuario", {"codigo": "AP-1002"}, "v"),
        pide("cotizar_refaccion", {"refaccion": "valvula-proporcional-dn50", "cantidad": 2}, "c"),
        pide("solicitar_oc", {"prioridad": "Alta", "justificacion": "Refrigeración #2 degradada"}, "s"),
        AIMessage(content="Listo."),
    ]


def aprobar(registrar_externo, store=None):
    store = store or InMemoryStore()
    g = construir_grafo(modelo=ModeloGuionado(guion()), checkpointer=InMemorySaver(),
                        store=store, registrar_externo=registrar_externo)
    cfg = {"configurable": {"thread_id": "t"}, "recursion_limit": 25}
    g.invoke({"messages": [HumanMessage("...")]}, cfg)
    final = g.invoke(Command(resume={"aprobador": "AP-3001", "aprobado": True}), cfg)
    texto = [m for m in final["messages"] if isinstance(m, ToolMessage) and m.name == "solicitar_oc"][-1].content
    return texto, store


# ---------- Integración con el grafo ----------

def test_sheets_ok_marca_sincronizada():
    recibidas = []
    texto, store = aprobar(lambda oc: recibidas.append(oc) or {"ok": True, "detalle": "fila 2"})
    assert "Registrada en Google Sheets" in texto
    [oc] = ordenes_de(store, "AP-1002")
    assert oc["sheets"] == "sincronizada"
    assert recibidas[0]["total_usd"] == 2360.0 and recibidas[0]["numero_oc"] == "OC-0001"


def test_sheets_falla_la_oc_no_se_pierde():
    texto, store = aprobar(lambda oc: {"ok": False, "motivo": "ConnectError: sin red"})
    assert texto.startswith("APROBADA: OC-0001") and "pendiente de sincronizar" in texto
    [oc] = ordenes_de(store, "AP-1002")
    assert oc["estatus"] == "aprobada" and oc["sheets"].startswith("pendiente")


def test_sheets_lanza_excepcion_no_tumba_el_grafo():
    def truena(oc):
        raise TimeoutError("Zapier no respondió")
    texto, store = aprobar(truena)
    assert "AVISO" in texto and "TimeoutError" in texto
    assert len(ordenes_de(store, "AP-1002")) == 1


def test_sincronizar_reintenta_solo_las_pendientes():
    _, store = aprobar(lambda oc: {"ok": False, "motivo": "caído"})
    llamadas = []
    res = sincronizar_pendientes(store, lambda oc: llamadas.append(oc["numero_oc"]) or {"ok": True})
    assert res[0][0] == "OC-0001" and llamadas == ["OC-0001"]
    assert ordenes_de(store, "AP-1002")[0]["sheets"] == "sincronizada"
    assert sincronizar_pendientes(store, lambda oc: {"ok": True}) == []   # ya no hay pendientes


# ---------- Mapeo de columnas ----------

def test_mapa_de_columnas_por_nombre_de_encabezado():
    mapa = mcp_zapier.mapa_desde_esquema(COLS)
    assert mapa["fecha"] == "COL$A" and mapa["aprobado_por"] == "COL$J"


def test_mapa_funciona_aunque_se_reordenen_las_columnas():
    revuelto = {f"COL${l}": {"description": c} for l, c in zip("JIHGFEDCBA", mcp_zapier.COLUMNAS)}
    assert mcp_zapier.mapa_desde_esquema(revuelto)["fecha"] == "COL$J"


def test_falta_un_encabezado_avisa_claro():
    incompleto = {k: v for k, v in COLS.items() if v["description"] != "total_usd"}
    with pytest.raises(RuntimeError, match="total_usd"):
        mcp_zapier.mapa_desde_esquema(incompleto)


def test_fila_lleva_los_valores_del_registro():
    registro = {"fecha": "2026-12-17T05:00:00+00:00", "numero_oc": "OC-0001", "codigo_solicitante": "AP-1002",
                "refaccion": "valvula-proporcional-dn50", "cantidad": 2, "proveedor": "Hidroval",
                "precio_unit_usd": 1180.0, "total_usd": 2360.0, "prioridad": "Alta", "aprobado_por": "AP-3001"}
    fila = mcp_zapier.construir_fila(registro, mcp_zapier.mapa_desde_esquema(COLS))
    assert fila["COL$A"] == "2026-12-17 05:00 UTC" and fila["COL$H"] == "2360.00" and fila["COL$E"] == "2"


# ---------- Lista blanca y errores del cliente MCP ----------

@pytest.mark.parametrize("herramienta", ["delete_workflow", "publish_workflow_draft", "read_vfs_file"])
def test_lista_blanca_bloquea_herramientas_no_permitidas(herramienta):
    with pytest.raises(PermissionError):
        asyncio.run(mcp_zapier.llamar_herramienta(herramienta, {}))


def test_sin_token_regresa_error_controlado(monkeypatch):
    monkeypatch.delenv("ZAPIER_MCP_TOKEN", raising=False)
    monkeypatch.setattr(mcp_zapier, "_mapa_cache", None)
    res = mcp_zapier.registrar_oc_en_sheets({"numero_oc": "OC-9"})
    assert res["ok"] is False and "ZAPIER_MCP_TOKEN" in res["motivo"]
