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
from langgraph.store.sqlite import SqliteStore                             # noqa: E402
from langgraph.types import Command                                        # noqa: E402

from apra import config                                                    # noqa: E402
from apra.graph import construir_grafo                                     # noqa: E402


def texto(msg) -> str:
    c = msg.content
    if isinstance(c, str):
        return c
    return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)


def ejecutar(grafo, entrada, cfg):
    """Corre el grafo mostrando las herramientas llamadas y la respuesta final."""
    try:
        for paso in grafo.stream(entrada, cfg, stream_mode="updates"):
            for nodo, cambios in paso.items():
                if not isinstance(cambios, dict):
                    continue  # p. ej. "__interrupt__": se atiende después
                for m in cambios.get("messages", []) or []:
                    if isinstance(m, AIMessage) and m.tool_calls:
                        for tc in m.tool_calls:
                            print(f"   🔧 {tc['name']}({tc['args']})")
                    elif isinstance(m, ToolMessage) and m.status == "error":
                        print(f"   ⚠️  {m.name}: entrada rechazada por el esquema")
                    elif isinstance(m, ToolMessage) and m.name == "solicitar_oc":
                        print(f"   🧾 {texto(m)}")
                    elif isinstance(m, AIMessage):
                        print(f"\nAPRA: {texto(m)}\n")
    except GraphRecursionError:
        print(f"\nAPRA: Me detuve después de {config.LIMITE_PASOS} pasos sin terminar. "
              "Contacta a Compras: ext. 2040.\n")


def interrupciones(grafo, cfg) -> list:
    """Pausas pendientes (p. ej. una OC esperando aprobación)."""
    return [i for t in grafo.get_state(cfg).tasks for i in t.interrupts]


def pedir_aprobacion(datos: dict) -> dict:
    """Simula la bandeja del Jefe de Compras en la terminal."""
    oc = datos["oc"]
    print("\n" + "=" * 62)
    print("⏸  ORDEN DE COMPRA POR APROBAR")
    print(f"   Solicitante: {oc['solicitante']} ({oc['codigo_solicitante']}) · {oc['planta']}")
    print(f"   {oc['cantidad']} × {oc['refaccion']} → {oc['proveedor']} (puntaje {oc['puntaje']})")
    print(f"   {oc['precio_unit_usd']:,.2f} USD c/u · Total {oc['total_usd']:,.2f} USD · Prioridad: {oc['prioridad']}")
    print(f"   Justificación: {oc['justificacion']}")
    print("=" * 62)
    aprobador = input("Jefe de Compras, tu código: ").strip()
    aprobado = input("¿Aprobar? (s/n): ").strip().lower() in {"s", "si", "sí"}
    comentario = "" if aprobado else input("Motivo del rechazo (opcional): ").strip()
    print()
    return {"aprobador": aprobador, "aprobado": aprobado, "comentario": comentario}


def atender_pausas(grafo, cfg) -> bool:
    """Atiende las aprobaciones pendientes. Regresa False si el usuario salió con Ctrl+C."""
    while pend := interrupciones(grafo, cfg):
        try:
            decision = pedir_aprobacion(pend[0].value)
        except (EOFError, KeyboardInterrupt):
            print("\n\n⏸  Saliste sin decidir: la orden queda EN ESPERA, guardada en la memoria.")
            print(f"   Para retomarla:  python main.py --hilo {cfg['configurable']['thread_id']}\n")
            return False
        ejecutar(grafo, Command(resume=decision), cfg)
    return True


def main():
    ap = argparse.ArgumentParser(description="Chat de APRA")
    ap.add_argument("--hilo", default="demo", help="identificador de la conversación (thread_id)")
    args = ap.parse_args()

    # Dos conexiones al mismo archivo: una para la memoria de corto plazo (checkpointer)
    # y otra, en modo autocommit, para la de largo plazo (store). Compartir una sola
    # conexión provoca choques de transacciones.
    conexion = sqlite3.connect(config.RUTA_MEMORIA, check_same_thread=False)
    conexion_store = sqlite3.connect(config.RUTA_MEMORIA, check_same_thread=False, isolation_level=None)
    store = SqliteStore(conexion_store)
    store.setup()
    grafo = construir_grafo(checkpointer=SqliteSaver(conexion), store=store)
    cfg = {
        "configurable": {"thread_id": args.hilo},
        "recursion_limit": config.LIMITE_PASOS,
        "tags": ["apra", "u4"],
        "metadata": {"hilo": args.hilo, "version": "3b", "modelo": config.MODELO_PRINCIPAL},
    }

    previos = grafo.get_state(cfg).values.get("messages", [])
    print(f"APRA · hilo '{args.hilo}'" + (f" · conversación retomada ({len(previos)} mensajes)" if previos else ""))
    if interrupciones(grafo, cfg):
        print("Hay una orden de compra que quedó esperando aprobación antes del reinicio.")
        if not atender_pausas(grafo, cfg):
            conexion.close(); conexion_store.close()
            return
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
        ejecutar(grafo, {"messages": [HumanMessage(entrada)]}, cfg)
        if not atender_pausas(grafo, cfg):
            break
    conexion.close()
    conexion_store.close()


if __name__ == "__main__":
    main()
