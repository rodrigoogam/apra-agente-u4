"""Lectura de los datos sintéticos (equivalen a las Data tables de n8n)."""
import csv
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def cargar_csv(nombre: str) -> list[dict]:
    """Lee data/<nombre>.csv y regresa una lista de diccionarios (una fila = un dict)."""
    with open(DATA_DIR / f"{nombre}.csv", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))
