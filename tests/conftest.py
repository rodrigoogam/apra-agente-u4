"""Configuración común de las pruebas."""
import os

# Las pruebas usan un modelo simulado: no deben mandar trazas a LangSmith.
os.environ["LANGSMITH_TRACING"] = "false"
