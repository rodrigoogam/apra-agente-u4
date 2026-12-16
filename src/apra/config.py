"""Configuración: carga las llaves del .env y define parámetros del agente."""
import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parents[2]
load_dotenv(RAIZ / ".env")  # las llaves NUNCA van en el código

MODELO_PRINCIPAL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
MODELO_RESPALDO = os.getenv("GEMINI_MODEL_RESPALDO", "gemini-3.5-flash-lite")
RUTA_MEMORIA = RAIZ / "apra_memoria.sqlite"   # checkpointer (memoria de corto plazo)
LIMITE_PASOS = 15                              # condición de paro: evita ciclos infinitos
