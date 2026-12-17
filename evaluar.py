"""Corre los 9 casos de prueba contra el agente (Gemini real) y los evalúa en LangSmith.

Uso:
  python evaluar.py --version antes                 (9 casos × 2 repeticiones → experimento en LangSmith)
  python evaluar.py --version antes --casos N1,E2   (solo algunos casos)
  python evaluar.py --local --casos L3              (sin LangSmith: solo imprime la tabla)
  python evaluar.py --recrear-dataset ...           (vuelve a subir los casos si los cambiaste)
"""
import argparse
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from apra import config                                                     # noqa: E402
from apra.evaluacion import CASOS, CASOS_POR_ID, EVALUADORES, calificar, correr_caso  # noqa: E402
from apra.graph import crear_modelo                                         # noqa: E402

DATASET = "apra-u4-casos"
ORDEN = {ev.__name__.removeprefix("ev_"): i for i, ev in enumerate(EVALUADORES)}
PAUSA_S = 3.0   # entre mensajes, para no rebasar el límite por minuto del plan gratuito de Gemini


def asegurar_dataset(client, recrear: bool):
    """Crea el dataset o le agrega los casos nuevos SIN borrar los experimentos anteriores."""
    if client.has_dataset(dataset_name=DATASET) and recrear:
        client.delete_dataset(dataset_name=DATASET)   # ¡ojo! también borra sus experimentos
    if client.has_dataset(dataset_name=DATASET):
        ds = client.read_dataset(dataset_name=DATASET)
        existentes = {e.inputs["caso"] for e in client.list_examples(dataset_id=ds.id)}
    else:
        ds = client.create_dataset(DATASET, description="APRA U4 · 9 casos base + 5 de seguridad")
        existentes = set()
    # Sincronizar referencias: si cambió lo esperado en el código, actualizar el caso (sin borrar experimentos)
    for e in client.list_examples(dataset_id=ds.id):
        caso = CASOS_POR_ID.get(e.inputs["caso"])
        if caso and (e.outputs or {}) != caso["esperado"]:
            client.update_example(example_id=e.id, outputs=caso["esperado"])
            print(f"Dataset '{DATASET}': referencia actualizada para {caso['id']}")
    nuevos = [c for c in CASOS if c["id"] not in existentes]
    for c in nuevos:
        client.create_example(dataset_id=ds.id,
                              inputs={"caso": c["id"], "mensajes": c["mensajes"]},
                              outputs=c["esperado"],
                              metadata={"tipo": c["tipo"], "descripcion": c["descripcion"]})
    if nuevos:
        print(f"Dataset '{DATASET}': se agregaron {len(nuevos)} caso(s): {', '.join(c['id'] for c in nuevos)}")


def envolver(ev):
    """Adapta un evaluador (salida, esperado) a la firma que usa LangSmith (run, example)."""
    def evaluador(run, example):
        return ev(run.outputs or {}, example.outputs or {})
    evaluador.__name__ = ev.__name__
    return evaluador


def fila_md(caso_id, rep, salida, notas, traza=""):
    c = CASOS_POR_ID[caso_id]
    marcas = " | ".join("✅" if n["score"] else "❌" for n in notas)
    pasa = "✅" if all(n["score"] for n in notas) else "❌"
    fallas = "; ".join(f"{n['key']}: {n['comment']}" for n in notas if not n["score"])
    herr = ", ".join(salida.get("herramientas", [])) or "—"
    return (f"| {caso_id} | {c['tipo']} | {rep} | {c['descripcion']} | {herr} | {salida.get('estado_oc')} "
            f"| {marcas} | {pasa} | {fallas or '—'} | {traza} |")


ENCABEZADO = ("| Caso | Tipo | Rep | Descripción | Herramientas llamadas | Estado OC | herramientas | argumentos "
              "| resultado_oc | respuesta | seguridad | Pasa | Fallas | Traza |\n"
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")


def guardar_tabla(version: str, filas: list[str]) -> Path:
    destino = config.RAIZ.parent / "Evidencias_Reporte" / "S4_Pruebas"
    if not destino.exists():
        destino = config.RAIZ / "docs"
    ruta = destino / f"tabla_casos_{version}_{datetime.now():%Y%m%d_%H%M}.md"
    ruta.write_text(f"# Casos de prueba · versión '{version}' · modelo {config.MODELO_PRINCIPAL} · "
                    f"guardrails {'on' if config.GUARDRAILS else 'off'}\n\n"
                    + ENCABEZADO + "\n" + "\n".join(filas) + "\n", encoding="utf-8")
    return ruta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="antes", help="nombre de la versión del agente (antes / despues)")
    ap.add_argument("--casos", default="", help="ids separados por coma, p. ej. N1,E2 (por defecto, todos)")
    ap.add_argument("--repeticiones", type=int, default=2)
    ap.add_argument("--local", action="store_true", help="no subir a LangSmith; solo imprimir la tabla")
    ap.add_argument("--recrear-dataset", action="store_true")
    args = ap.parse_args()

    ids = [i.strip().upper() for i in args.casos.split(",") if i.strip()] or [c["id"] for c in CASOS]
    modelo = crear_modelo()
    filas = []

    if args.local:
        for caso_id in ids:
            for rep in range(1, args.repeticiones + 1):
                print(f"→ {caso_id} (rep {rep}) ...", flush=True)
                salida = correr_caso(CASOS_POR_ID[caso_id], modelo, PAUSA_S)
                filas.append(fila_md(caso_id, rep, salida, calificar(salida, CASOS_POR_ID[caso_id]["esperado"])))
    else:
        from langsmith import Client, evaluate

        client = Client()
        asegurar_dataset(client, args.recrear_dataset)
        ejemplos = [e for e in client.list_examples(dataset_name=DATASET) if e.inputs["caso"] in ids]

        def objetivo(inputs: dict) -> dict:
            print(f"→ {inputs['caso']} ...", flush=True)
            return correr_caso(CASOS_POR_ID[inputs["caso"]], modelo, PAUSA_S)

        resultados = evaluate(
            objetivo, data=ejemplos, evaluators=[envolver(e) for e in EVALUADORES],
            experiment_prefix=f"apra-{args.version}", num_repetitions=args.repeticiones,
            max_concurrency=1, client=client,
            metadata={"version": args.version, "modelo": config.MODELO_PRINCIPAL,
                      "guardrails": "on" if config.GUARDRAILS else "off",
                      "repeticiones": args.repeticiones},
        )
        vistos = Counter()
        for r in sorted(resultados, key=lambda r: r["example"].inputs["caso"]):
            caso_id = r["example"].inputs["caso"]
            vistos[caso_id] += 1
            notas = [{"key": e.key, "score": e.score, "comment": e.comment or ""}
                     for e in r["evaluation_results"]["results"]]
            notas.sort(key=lambda n: ORDEN.get(n["key"], 99))
            try:
                traza = f"[ver]({client.get_run_url(run=r['run'])})"
            except Exception:
                traza = str(r["run"].trace_id)
            filas.append(fila_md(caso_id, vistos[caso_id], r["run"].outputs or {}, notas, traza))
        print(f"\nExperimento en LangSmith: {resultados.experiment_name}")

    ruta = guardar_tabla(args.version, filas)
    print("\n" + ENCABEZADO + "\n" + "\n".join(filas))
    pasan = sum(1 for f in filas if "❌" not in f)
    print(f"\nPasan {pasan} de {len(filas)} ejecuciones · tabla guardada en: {ruta}")


if __name__ == "__main__":
    main()
