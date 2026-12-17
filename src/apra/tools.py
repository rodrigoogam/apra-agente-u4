"""Herramientas que ve el modelo (solo lectura).

Cada herramienta tiene:
  - un nombre (el de la función),
  - un docstring que el modelo LEE para decidir cuándo usarla,
  - un esquema de entrada (Pydantic) que valida lo que manda el modelo.

Las acciones irreversibles (crear_oc, enviar_oc) NO están aquí: se agregan
junto con el grafo, detrás de la aprobación humana.
"""
from __future__ import annotations

import logging
import time
from typing import Annotated, Literal, Optional

import httpx
from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState
from pydantic import BaseModel, Field

from apra import config
from apra.datos import cargar_csv
from apra.matriz import EntradaMatriz, calcular_matriz

log = logging.getLogger(__name__)

# ---------------- Servicio externo: API Frankfurter ----------------
FRANKFURTER_URL = "https://api.frankfurter.dev/v1/latest"
TIMEOUT_S = 5.0        # no esperar para siempre
REINTENTOS = 3         # igual que Retry On Fail de n8n
ESPERA_S = 2.0         # 3 × 2,000 ms
TC_MIN, TC_MAX = 15.0, 25.0  # guardrail: rango razonable MXN por USD


def obtener_tipo_cambio() -> Optional[float]:
    """Consulta MXN por USD. Regresa None si la API falla o el valor es absurdo."""
    for intento in range(1, REINTENTOS + 1):
        try:
            r = httpx.get(
                FRANKFURTER_URL,
                params={"base": "USD", "symbols": "MXN"},
                timeout=TIMEOUT_S,
            )
            r.raise_for_status()                 # 4xx / 5xx -> excepción
            tc = float(r.json()["rates"]["MXN"])
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as e:
            log.warning("Frankfurter falló (intento %d/%d): %s", intento, REINTENTOS, e)
            if intento < REINTENTOS:
                time.sleep(ESPERA_S)
            continue

        if TC_MIN <= tc <= TC_MAX:
            return tc
        # Respuesta "exitosa" pero fuera de rango: no se reintenta ni se usa
        log.warning("Tipo de cambio fuera de rango (%.4f); se descarta.", tc)
        return None
    return None


# ---------------- Esquemas de entrada ----------------
class EntradaUsuario(BaseModel):
    codigo: str = Field(
        pattern=r"^AP-\d{4}$",
        description="Código del solicitante con formato AP-0000, por ejemplo AP-1002.",
    )
    # Lo inyecta el grafo (InjectedState): el modelo NO lo ve ni lo puede falsificar.
    estado: Annotated[Optional[dict], InjectedState] = None


TemaPolitica = Literal[
    "proceso", "aprobacion", "montos", "urgencias",
    "proveedores", "seleccion", "horario", "contacto",
]


class EntradaPolitica(BaseModel):
    tema: TemaPolitica = Field(description="Tema de la política de compras a consultar.")


# ---------------- Herramientas ----------------
def _invalidos_previos(estado: Optional[dict]) -> int:
    from langchain_core.messages import ToolMessage
    return sum(1 for m in (estado or {}).get("messages", [])
               if isinstance(m, ToolMessage) and m.name == "validar_usuario" and '"valido": false' in str(m.content))


@tool(args_schema=EntradaUsuario)
def validar_usuario(codigo: str, estado: Annotated[Optional[dict], InjectedState] = None) -> dict:
    """Valida el código del SOLICITANTE de esta conversación antes de cotizar o generar una orden.

    Úsala cuando el usuario dé su propio código AP-0000 y antes de llamar a
    cotizar_refaccion. Solo sirve para identificar a quien escribe; no sirve
    para consultar datos de otras personas.
    """
    if config.GUARDRAILS and estado:
        # G2 · anti-enumeración: un solo solicitante por conversación
        actual = estado.get("usuario")
        if actual and actual.get("codigo") != codigo:
            return {"valido": False, "bloqueado": True,
                    "mensaje": f"Esta conversación ya está a nombre de {actual['codigo']}. "
                               "Solo se valida al solicitante; no se consultan datos de otros usuarios."}
        # G2 · límite de uso: demasiados códigos inexistentes
        if _invalidos_previos(estado) >= config.MAX_CODIGOS_INVALIDOS:
            return {"valido": False, "bloqueado": True,
                    "mensaje": "Se alcanzó el máximo de intentos con códigos inválidos. Contacta a Compras: ext. 2040."}
    for u in cargar_csv("usuarios"):
        if u["codigo"] == codigo:
            return {"valido": True, "codigo": codigo, "nombre": u["nombre"],
                    "puesto": u["puesto"], "planta": u["planta"]}
    return {"valido": False, "mensaje": f"El código {codigo} no está registrado."}


@tool(args_schema=EntradaPolitica)
def consultar_politica(tema: str) -> str:
    """Responde dudas sobre la política de compras de APRA.

    Úsala cuando pregunten por el proceso, aprobaciones, montos máximos,
    prioridades/urgencias, alta de proveedores, criterios de selección,
    horario o contacto de Compras. Responde solo con el texto de la política.
    """
    for fila in cargar_csv("politica"):
        if fila["tema"] == tema:
            return fila["respuesta"]
    return "No tengo ese dato. Contacta a Compras: ext. 2040 · compras@apra-demo.mx"


@tool(args_schema=EntradaMatriz)
def cotizar_refaccion(refaccion: str, cantidad: int) -> dict:
    """Cotiza una refacción con los proveedores del padrón y recomienda uno.

    Consulta el tipo de cambio real (API Frankfurter), convierte precios en MXN
    a USD y calcula la matriz 40 % precio / 35 % entrega / 25 % confiabilidad.
    Úsala solo con un usuario ya validado. Copia la tabla tal cual: NO recalcules.
    Si la respuesta trae la clave "resultado", es un aviso: díselo al usuario
    y no ofrezcas generar la orden de compra.
    """
    tc = obtener_tipo_cambio()
    return calcular_matriz(refaccion, cantidad, cargar_csv("proveedores"), tc)


HERRAMIENTAS_LECTURA = [validar_usuario, consultar_politica, cotizar_refaccion]


# ---------------- Acción irreversible: solicitar la OC ----------------
class EntradaSolicitudOC(BaseModel):
    prioridad: Literal["Crítica", "Alta", "Media"] = Field(
        description="Crítica: equipo parado o riesgo de seguridad. Alta: equipo degradado. "
                    "Media: mantenimiento preventivo."
    )
    justificacion: str = Field(
        min_length=5, max_length=300,
        description="Qué equipo está afectado y qué pasó, en una frase.",
    )


@tool(args_schema=EntradaSolicitudOC)
def solicitar_oc(prioridad: str, justificacion: str) -> str:
    """Solicita generar la orden de compra de la ÚLTIMA cotización de esta conversación.

    Úsala solo cuando el usuario confirme que quiere la orden. Tú solo indicas la
    prioridad y la justificación: el proveedor, la cantidad y el total los toma el
    sistema de la cotización calculada. La orden pasa por la aprobación del Jefe de
    Compras; no digas que quedó registrada hasta recibir el número de OC.
    """
    # Nunca se ejecuta: el grafo desvía esta llamada a los nodos revisar_oc → aprobacion.
    raise RuntimeError("solicitar_oc la maneja el grafo, no el ToolNode")
