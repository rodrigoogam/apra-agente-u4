"""Chat de APRA en la terminal.

Uso:  python main.py               (conversación "demo")
      python main.py --hilo C1     (otra conversación; la memoria se guarda por hilo)
Escribe 'salir' para terminar.
"""
import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage  # noqa: E402
from langgraph.checkpoint.sqlite import SqliteSaver                        # noqa: E402
from langgraph.errors import GraphRecursionError                           # noqa: E402

from apra import config                                                    # noqa: E402
from apra.graph import construir_grafo                                     # noqa: E402


def texto(msg) -> str:
    """Gemini a veces regresa el contenido como lista de partes; lo une en un texto."""
    c = msg.content
    if isinstance(c, str):
        return c
    return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)


def main():
    ap = argparse.ArgumentParser(description="Chat de APRA")
    ap.add_argument("--hilo", default="demo", help="identificador de la conversación (thread_id)")
    args = ap.parse_args()

    conexion = sqlite3.connect(config.RUTA_MEMORIA, check_same_thread=False)
    grafo = construir_grafo(checkpointer=SqliteSaver(conexion))
    cfg = {
        "configurable": {"thread_id": args.hilo},
        "recursion_limit": config.LIMITE_PASOS,
        "tags": ["apra", "u4"],                                  # aparecen en LangSmith
        "metadata": {"hilo": args.hilo, "version": "3a", "modelo": config.MODELO_PRINCIPAL},
    }

    previos = grafo.get_state(cfg).values.get("messages", [])
    print(f"APRA · hilo '{args.hilo}'" + (f" · conversación retomada ({len(previos)} mensajes)" if previos else ""))
    print("Escribe 'salir' para terminar.\n")

    while True:
        try:
            entrada = input("Tú: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if entrada.lower() in {"salir", "exit", "quit"}:
            break
        if not entrada:
            continue
        try:
            for paso in grafo.stream({"messages": [HumanMessage(entrada)]}, cfg, stream_mode="updates"):
                for nodo, cambios in paso.items():
                    for m in (cambios or {}).get("messages", []):
                        if isinstance(m, AIMessage) and m.tool_calls:
                            for tc in m.tool_calls:
                                print(f"   🔧 {tc['name']}({tc['args']})")
                        elif isinstance(m, ToolMessage) and m.status == "error":
                            print(f"   ⚠️  {m.name}: entrada rechazada por el esquema")
                        elif isinstance(m, AIMessage):
                            print(f"\nAPRA: {texto(m)}\n")
        except GraphRecursionError:
            print(f"\nAPRA: Me detuve después de {config.LIMITE_PASOS} pasos sin terminar. "
                  "Contacta a Compras: ext. 2040.\n")
    conexion.close()


if __name__ == "__main__":
    main()
