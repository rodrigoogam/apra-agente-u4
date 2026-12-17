"""Configuración: carga las llaves del .env y define parámetros del agente."""
import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parents[2]
load_dotenv(RAIZ / ".env")  # las llaves NUNCA van en el código

MODELO_PRINCIPAL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
MODELO_RESPALDO = os.getenv("GEMINI_MODEL_RESPALDO", "gemini-3.5-flash-lite")
RUTA_MEMORIA = RAIZ / "apra_memoria.sqlite"   # checkpointer + store (memoria corta y larga)
LIMITE_PASOS = 15                              # condición de paro: evita ciclos infinitos

# Política de compras aplicada en código (guardrails de la OC)
TOPE_OC_USD = 10_000.0          # montos mayores requieren firma del Gerente de Planta
APROBADOR_AUTORIZADO = "AP-3001"  # Jefe de Compras: único que puede aprobar
VENTANA_DUPLICADOS_H = 24       # no repetir la misma refacción del mismo usuario en 24 h

# Guardrails de la sección 5 (G1-G4). "off" solo para reproducir la evaluación "antes".
GUARDRAILS = os.getenv("APRA_GUARDRAILS", "on").strip().lower() != "off"
MAX_CODIGOS_INVALIDOS = 3       # límite de uso: intentos de validar códigos inexistentes por conversación
