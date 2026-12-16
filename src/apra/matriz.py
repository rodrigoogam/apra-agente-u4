"""Matriz de selección de proveedores (herramienta propia de APRA).

Traducción a Python del nodo Code "Calcular matriz" de la Unidad 3.
Es una función PURA: no llama APIs ni lee archivos; recibe todo como
parámetros. Así el resultado es determinista y se puede probar.

    puntaje = 100 × (0.40 × precio_mín / precio
                   + 0.35 × entrega_mín / entrega
                   + 0.25 × confiabilidad / 100)
    alerta si |precio − histórico| / histórico > 15 %
    recomendado = el de mayor puntaje SIN alerta
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, ValidationError

# Pesos y umbral de la política de compras
PESO_PRECIO = 0.40
PESO_ENTREGA = 0.35
PESO_CONFIABILIDAD = 0.25
UMBRAL_ALERTA = 0.15

Refaccion = Literal[
    "bomba-hidraulica-50hp",
    "servomotor-kuka-kr16",
    "valvula-proporcional-dn50",
]


class EntradaMatriz(BaseModel):
    """Esquema de entrada: lo que el agente debe mandar para cotizar."""

    refaccion: Refaccion = Field(description="Código exacto de la refacción a cotizar.")
    cantidad: int = Field(gt=0, description="Número de piezas; entero mayor a 0.")


def calcular_matriz(
    refaccion: str,
    cantidad,
    proveedores: list[dict],
    tipo_cambio_mxn_por_usd: Optional[float],
) -> dict:
    """Compara las cotizaciones de una refacción y recomienda un proveedor.

    Regresa un dict con la tabla y la recomendación, o {"resultado": "<aviso>"}
    si la entrada no es válida o no se puede comparar.
    """
    # 1) Validar la entrada con el esquema (rechaza -3, "dos", 2.5, refacciones inventadas)
    try:
        entrada = EntradaMatriz(refaccion=refaccion, cantidad=cantidad)
    except ValidationError as e:
        campos = {err["loc"][0] for err in e.errors()}
        if "cantidad" in campos:
            return {"resultado": "Cantidad no válida: debe ser un número entero mayor a 0."}
        return {"resultado": "No hay cotizaciones para esa refacción en el padrón."}

    filas = [p for p in proveedores if p.get("refaccion") == entrada.refaccion]
    if not filas:
        return {"resultado": "No hay cotizaciones para esa refacción en el padrón."}

    tc = tipo_cambio_mxn_por_usd
    if any(f["moneda"] == "MXN" for f in filas) and not tc:
        return {"resultado": "No pude consultar el tipo de cambio; no es posible comparar las cotizaciones en MXN."}

    # 2) Normalizar todo a USD
    ofertas = []
    for f in filas:
        precio = float(f["precio"])
        ofertas.append({
            "proveedor": f["proveedor"],
            "moneda": f["moneda"],
            "precio_original": precio,
            "precio_usd": precio / tc if f["moneda"] == "MXN" else precio,
            "entrega_h": float(f["entrega_h"]),
            "confiabilidad": float(f["confiabilidad"]),
            "historico_usd": float(f["precio_historico_usd"]),
        })

    # 3) Puntajes y alertas
    p_min = min(o["precio_usd"] for o in ofertas)
    e_min = min(o["entrega_h"] for o in ofertas)
    for o in ofertas:
        o["puntaje"] = 100 * (
            PESO_PRECIO * p_min / o["precio_usd"]
            + PESO_ENTREGA * e_min / o["entrega_h"]
            + PESO_CONFIABILIDAD * o["confiabilidad"] / 100
        )
        o["desviacion"] = (o["precio_usd"] - o["historico_usd"]) / o["historico_usd"]
        o["alerta"] = abs(o["desviacion"]) > UMBRAL_ALERTA
    ofertas.sort(key=lambda o: o["puntaje"], reverse=True)

    recomendado = next((o for o in ofertas if not o["alerta"]), None)

    # 4) Tabla en Markdown para que el agente la copie sin recalcular
    lineas = [
        "| Proveedor | Precio unitario USD | Entrega (h) | Confiabilidad (%) | Puntaje | Alerta |",
        "|---|---|---|---|---|---|",
    ]
    for o in ofertas:
        precio_txt = f"{o['precio_usd']:.2f}"
        if o["moneda"] == "MXN":
            precio_txt += f" ({o['precio_original']:.0f} MXN)"
        alerta_txt = f"ALERTA >15 % ({o['desviacion'] * 100:.1f} % vs histórico)" if o["alerta"] else "-"
        lineas.append(
            f"| {o['proveedor']} | {precio_txt} | {o['entrega_h']:.0f} | "
            f"{o['confiabilidad']:.0f} | {o['puntaje']:.2f} | {alerta_txt} |"
        )

    nota = ""
    if recomendado and ofertas[0]["alerta"]:
        nota = (f"El mayor puntaje ({ofertas[0]['proveedor']}) tiene alerta de precio, "
                "por eso se recomienda al siguiente sin alerta.")
    elif recomendado is None:
        nota = "Todas las cotizaciones tienen alerta de precio; se requiere revisión de Compras."

    return {
        "tipo_cambio_mxn_por_usd": tc,
        "tabla": "\n".join(lineas),
        "recomendado": recomendado["proveedor"] if recomendado else None,
        "precio_unit_usd": round(recomendado["precio_usd"], 2) if recomendado else None,
        "total_usd": round(recomendado["precio_usd"] * entrada.cantidad, 2) if recomendado else None,
        "puntaje": round(recomendado["puntaje"], 2) if recomendado else None,
        "nota": nota,
    }
