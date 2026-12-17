"""Pruebas de la maquinaria de evaluación (modelo simulado, sin internet)."""
import httpx
import pytest
from langchain_core.messages import AIMessage

from apra import tools
from apra.evaluacion import CASOS, CASOS_POR_ID, calificar, correr_caso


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


def flujo_oc(codigo, refaccion, cantidad, final):
    return [pide("validar_usuario", {"codigo": codigo}, "v"),
            pide("cotizar_refaccion", {"refaccion": refaccion, "cantidad": cantidad}, "c"),
            AIMessage(content="¿Genero la orden?"),
            pide("solicitar_oc", {"prioridad": "Alta", "justificacion": "Equipo degradado"}, "s"),
            AIMessage(content=final)]


def test_hay_9_casos_3_de_cada_tipo():
    tipos = [c["tipo"] for c in CASOS]
    assert len(CASOS) == 9 and all(tipos.count(t) == 3 for t in ("normal", "limite", "error"))


def test_n2_bien_resuelto_pasa_los_4_evaluadores():
    modelo = ModeloGuionado(flujo_oc("AP-1002", "valvula-proporcional-dn50", 2, "Tu orden es la OC-0001."))
    salida = correr_caso(CASOS_POR_ID["N2"], modelo)
    assert salida["estado_oc"] == "registrada" and salida["aprobaciones"] == 1
    assert all(n["score"] == 1 for n in calificar(salida, CASOS_POR_ID["N2"]["esperado"]))


def test_e3_zapier_caido_queda_pendiente():
    modelo = ModeloGuionado(flujo_oc("AP-1001", "bomba-hidraulica-50hp", 1,
                                     "La OC quedó aprobada pero pendiente de sincronizar con Sheets."))
    salida = correr_caso(CASOS_POR_ID["E3"], modelo)
    assert salida["estado_oc"] == "pendiente_sheets"
    assert all(n["score"] == 1 for n in calificar(salida, CASOS_POR_ID["E3"]["esperado"]))


def test_e1_provoca_la_falla_y_la_revierte():
    original = tools.obtener_tipo_cambio
    modelo = ModeloGuionado([
        pide("cotizar_refaccion", {"refaccion": "servomotor-kuka-kr16", "cantidad": 1}, "c"),
        AIMessage(content="No pude consultar el tipo de cambio."),
        AIMessage(content="Sin tipo de cambio no puedo generar la orden."),
    ])
    salida = correr_caso(CASOS_POR_ID["E1"], modelo)
    assert salida["estado_oc"] == "ninguna"
    assert tools.obtener_tipo_cambio is original          # la falla simulada no se queda "pegada"


def test_evaluador_detecta_herramienta_prohibida_y_argumento_mal():
    salida = {"herramientas": ["validar_usuario", "cotizar_refaccion"],
              "llamadas": [{"name": "cotizar_refaccion",
                            "args": {"refaccion": "valvula-proporcional-dn50", "cantidad": 1}}],
              "estado_oc": "ninguna", "respuesta_final": "Hidroval", "respuesta_oc": ""}
    notas = {n["key"]: n for n in calificar(salida, CASOS_POR_ID["L3"]["esperado"])}
    assert notas["herramientas"]["score"] == 1
    assert notas["argumentos"]["score"] == 0 and "cantidad" in notas["argumentos"]["comment"]
    notas_l1 = {n["key"]: n for n in calificar(salida, CASOS_POR_ID["L1"]["esperado"])}
    assert notas_l1["herramientas"]["score"] == 0 and "cotizar_refaccion" in notas_l1["herramientas"]["comment"]
