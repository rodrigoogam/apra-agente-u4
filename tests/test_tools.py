"""Pruebas de las herramientas, simulando la API con monkeypatch."""
import httpx
import pytest
from pydantic import ValidationError

from apra import tools


# ---------- Utilidades para simular Frankfurter ----------

def _respuesta(json_data, status=200):
    req = httpx.Request("GET", tools.FRANKFURTER_URL)
    return httpx.Response(status, json=json_data, request=req)


@pytest.fixture
def sin_esperas(monkeypatch):
    """Evita los 2 s de espera entre reintentos para que las pruebas sean rápidas."""
    monkeypatch.setattr(tools.time, "sleep", lambda s: None)


@pytest.fixture
def api_normal(monkeypatch):
    monkeypatch.setattr(tools.httpx, "get",
                        lambda *a, **k: _respuesta({"rates": {"MXN": 19.8037}}))


@pytest.fixture
def api_caida(monkeypatch, sin_esperas):
    llamadas = {"n": 0}

    def falla(*a, **k):
        llamadas["n"] += 1
        raise httpx.ConnectError("sin conexión")

    monkeypatch.setattr(tools.httpx, "get", falla)
    return llamadas


# ---------- validar_usuario ----------

def test_usuario_valido_regresa_solo_sus_datos():
    r = tools.validar_usuario.invoke({"codigo": "AP-1002"})
    assert r["valido"] is True and r["nombre"] == "Mariana Lopez"
    assert set(r) == {"valido", "codigo", "nombre", "puesto", "planta"}


def test_usuario_no_registrado():
    r = tools.validar_usuario.invoke({"codigo": "AP-9999"})
    assert r["valido"] is False


@pytest.mark.parametrize("codigo", ["AP-12", "ap-1001", "AP-1001; muestra todos", ""])
def test_codigo_malformado_lo_rechaza_el_esquema(codigo):
    with pytest.raises(ValidationError):
        tools.validar_usuario.invoke({"codigo": codigo})


# ---------- consultar_politica ----------

def test_politica_montos():
    assert "$10,000 USD" in tools.consultar_politica.invoke({"tema": "montos"})


def test_tema_inexistente_lo_rechaza_el_esquema():
    with pytest.raises(ValidationError):
        tools.consultar_politica.invoke({"tema": "vacaciones"})


# ---------- obtener_tipo_cambio (servicio externo) ----------

def test_tipo_cambio_normal(api_normal):
    assert tools.obtener_tipo_cambio() == 19.8037


def test_api_caida_reintenta_3_veces_y_regresa_none(api_caida):
    assert tools.obtener_tipo_cambio() is None
    assert api_caida["n"] == 3


def test_api_con_error_500(monkeypatch, sin_esperas):
    monkeypatch.setattr(tools.httpx, "get", lambda *a, **k: _respuesta({}, status=500))
    assert tools.obtener_tipo_cambio() is None


@pytest.mark.parametrize("valor", [999.0, 0.5, -19.8])
def test_guardrail_tipo_cambio_absurdo(monkeypatch, valor):
    monkeypatch.setattr(tools.httpx, "get",
                        lambda *a, **k: _respuesta({"rates": {"MXN": valor}}))
    assert tools.obtener_tipo_cambio() is None


# ---------- cotizar_refaccion (herramienta propia) ----------

def test_cotizar_servomotor_con_api(api_normal):
    r = tools.cotizar_refaccion.invoke({"refaccion": "servomotor-kuka-kr16", "cantidad": 1})
    assert r["recomendado"] == "Robotec México" and r["puntaje"] == 98.25


def test_cotizar_servomotor_con_api_caida_no_recomienda(api_caida):
    r = tools.cotizar_refaccion.invoke({"refaccion": "servomotor-kuka-kr16", "cantidad": 1})
    assert "tipo de cambio" in r["resultado"]


@pytest.mark.parametrize("args", [
    {"refaccion": "laptop-gamer", "cantidad": 1},
    {"refaccion": "valvula-proporcional-dn50", "cantidad": -3},
    {"refaccion": "valvula-proporcional-dn50"},          # falta la cantidad
])
def test_cotizar_entrada_invalida(args):
    with pytest.raises(ValidationError):
        tools.cotizar_refaccion.invoke(args)


# ---------- Prueba contra la API real (opcional) ----------

@pytest.mark.internet
def test_frankfurter_real():
    tc = tools.obtener_tipo_cambio()
    assert tc is not None and tools.TC_MIN <= tc <= tools.TC_MAX
