"""Pruebas del port: deben dar los mismos resultados verificados en la Unidad 3."""
import pytest

from apra.datos import cargar_csv
from apra.matriz import calcular_matriz

PROVEEDORES = cargar_csv("proveedores")
TC = 19.8037  # tipo de cambio usado en la prueba C5 de la U3


# ---------- Casos normales (resultados de referencia de la U3) ----------

def test_bomba_recomienda_bajio():
    r = calcular_matriz("bomba-hidraulica-50hp", 1, PROVEEDORES, TC)
    assert r["recomendado"] == "Suministros Hidráulicos del Bajío"
    assert r["puntaje"] == 95.20
    assert r["total_usd"] == 4850.00
    assert "ALERTA" in r["tabla"]  # Tornillería tiene +20.4 %


def test_servomotor_convierte_mxn():
    r = calcular_matriz("servomotor-kuka-kr16", 1, PROVEEDORES, TC)
    assert r["recomendado"] == "Robotec México"
    assert r["puntaje"] == 98.25
    assert r["precio_unit_usd"] == 7675.33


def test_valvula_salta_al_de_alerta():
    r = calcular_matriz("valvula-proporcional-dn50", 2, PROVEEDORES, TC)
    assert r["recomendado"] == "Hidroval"
    assert r["puntaje"] == 80.00
    assert r["total_usd"] == 2360.00
    assert "Válvulas Express" in r["nota"]  # mayor puntaje, pero con alerta


# ---------- Entradas inválidas y errores ----------

@pytest.mark.parametrize("cantidad", [0, -3, "dos", 2.5, None])
def test_cantidad_invalida(cantidad):
    r = calcular_matriz("valvula-proporcional-dn50", cantidad, PROVEEDORES, TC)
    assert r["resultado"].startswith("Cantidad no válida")


def test_refaccion_fuera_del_padron():
    r = calcular_matriz("laptop-gamer", 1, PROVEEDORES, TC)
    assert r["resultado"] == "No hay cotizaciones para esa refacción en el padrón."


def test_sin_tipo_de_cambio_no_compara_mxn():
    r = calcular_matriz("servomotor-kuka-kr16", 1, PROVEEDORES, None)
    assert "tipo de cambio" in r["resultado"]


def test_sin_tipo_de_cambio_si_cotiza_solo_usd():
    # La bomba solo tiene precios en USD: no necesita tipo de cambio
    r = calcular_matriz("bomba-hidraulica-50hp", 1, PROVEEDORES, None)
    assert r["recomendado"] == "Suministros Hidráulicos del Bajío"
