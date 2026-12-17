"""Cliente MCP para el servidor en línea de Zapier (Google Sheets → Create Spreadsheet Row).

La URL es pública; el token es secreto y se lee del .env (nunca va en el código).

Diagnóstico:
  python -m apra.mcp_zapier            → solo los NOMBRES de las herramientas del servidor
  python -m apra.mcp_zapier sheets     → esquema completo de las que contengan "sheets"
  python -m apra.mcp_zapier columnas   → pregunta a la hoja qué columnas tiene (claves internas)
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
from datetime import datetime, timedelta

from langchain_mcp_adapters.client import MultiServerMCPClient
from langsmith import traceable

try:
    BaseExceptionGroup
except NameError:  # Python < 3.11
    from exceptiongroup import BaseExceptionGroup  # type: ignore

from apra import config  # noqa: F401  (carga el .env)

# Zapier no implementa el cierre de sesión y el cliente avisa "Session termination failed: 404".
# Es inofensivo; se silencia para no ensuciar la salida del chat.
logging.getLogger("mcp.client.streamable_http").setLevel(logging.ERROR)

TIMEOUT_S = 30
SERVIDOR = "zapier"
HERRAMIENTA_FILA = "google_sheets_create_spreadsheet_row"

HOJA = "APRA_OrdenesCompra"
PESTANA = "Hoja 1"
COLUMNAS = ["fecha", "numero_oc", "codigo_solicitante", "refaccion", "cantidad",
            "proveedor", "precio_unit_usd", "total_usd", "prioridad", "aprobado_por"]

# Lista blanca del lado del cliente: aunque el servidor exponga más, solo se usan estas.
PERMITIDAS = {HERRAMIENTA_FILA, "get_dynamic_properties_schema", "list_dynamic_enum_values"}


def crear_cliente() -> MultiServerMCPClient:
    url = os.getenv("MCP_SERVER_URL")
    token = os.getenv("ZAPIER_MCP_TOKEN")
    if not url or not token:
        raise RuntimeError("Falta MCP_SERVER_URL o ZAPIER_MCP_TOKEN en el archivo .env")
    return MultiServerMCPClient({
        SERVIDOR: {
            "transport": "streamable_http",
            "url": url,
            "headers": {"Authorization": f"Bearer {token}"},  # el token viaja en el encabezado, no en la URL
            "timeout": timedelta(seconds=TIMEOUT_S),
        }
    })


async def listar_herramientas() -> list:
    return await crear_cliente().get_tools()


async def llamar_herramienta(nombre: str, argumentos: dict) -> dict:
    """Llama UNA herramienta MCP de la lista blanca y regresa {"error", "datos", "texto"}.

    Zapier a veces agrega campos que su propio esquema de salida no declara (p. ej. "note"),
    y la librería MCP los rechaza. Por eso se desactiva esa validación SOLO para la
    herramienta llamada; lo que nos importa lo valida nuestro código.
    """
    if nombre not in PERMITIDAS:
        raise PermissionError(f"Herramienta MCP no permitida: {nombre}")
    async with crear_cliente().session(SERVIDOR) as sesion:
        await sesion.list_tools()                       # llena el caché de esquemas de salida
        sesion._tool_output_schemas[nombre] = None      # validación de salida desactivada solo aquí
        r = await sesion.call_tool(nombre, argumentos)
    texto = "\n".join(getattr(c, "text", "") for c in (r.content or []) if getattr(c, "text", None))
    return {"error": bool(r.isError), "datos": r.structuredContent, "texto": texto}


def _opciones(res: dict) -> list[dict]:
    """Extrae la lista de opciones {value, label} de una respuesta de list_dynamic_enum_values."""
    datos = res.get("datos")
    if datos is None:
        try:
            datos = json.loads(res.get("texto") or "null")
        except ValueError:
            return []
    if isinstance(datos, dict):
        for clave in ("values", "choices", "options", "items", "results"):
            if isinstance(datos.get(clave), list):
                return datos[clave]
    return datos if isinstance(datos, list) else []


def _buscar(opciones: list[dict], texto: str):
    for o in opciones:
        if isinstance(o, dict) and texto.lower() in json.dumps(o, ensure_ascii=False).lower():
            return o
    return None


async def consultar_columnas():
    """Cadena de descubrimiento: hoja de cálculo → pestaña → columnas (solo lectura)."""
    def mostrar(titulo, res):
        print(f"--- {titulo} ---")
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str)[:2500], "\n")

    herramientas = {h.name: h for h in await listar_herramientas()}
    h = herramientas["list_dynamic_enum_values"]
    esquema = h.args_schema if isinstance(h.args_schema, dict) else h.args_schema.model_json_schema()
    print("Parámetros de list_dynamic_enum_values:", list(esquema.get("properties", {})), "\n")

    # 1) ¿Qué hojas de cálculo hay?
    r1 = await llamar_herramienta("list_dynamic_enum_values",
                                  {"tool_name": HERRAMIENTA_FILA, "property_name": "spreadsheet"})
    hoja = _buscar(_opciones(r1), "APRA_OrdenesCompra")
    if not hoja:
        mostrar("1) Opciones de 'spreadsheet' (no encontré APRA_OrdenesCompra)", r1)
        return
    id_hoja = hoja.get("value", hoja.get("id"))
    print(f"1) Hoja de cálculo encontrada → {hoja}\n")

    # 2) ¿Qué pestañas tiene?
    r2 = await llamar_herramienta("list_dynamic_enum_values",
                                  {"tool_name": HERRAMIENTA_FILA, "property_name": "worksheet",
                                   "tool_arguments": {"spreadsheet": id_hoja}})
    pestana = _buscar(_opciones(r2), "Hoja 1")
    if not pestana:
        mostrar("2) Opciones de 'worksheet' (no encontré Hoja 1)", r2)
        return
    id_pestana = pestana.get("value", pestana.get("id"))
    print(f"2) Pestaña encontrada → {pestana}\n")

    # 3) ¿Qué columnas tiene?
    r3 = await llamar_herramienta("get_dynamic_properties_schema",
                                  {"tool_name": HERRAMIENTA_FILA,
                                   "tool_arguments": {"spreadsheet": id_hoja, "worksheet": id_pestana}})
    mostrar("3) Columnas de la hoja", r3)


# ---------------- Registro de la OC en Google Sheets ----------------
_mapa_cache: dict[str, str] | None = None   # "fecha" -> "COL$A" (se resuelve una vez por ejecución)


async def resolver_mapa_columnas() -> dict[str, str]:
    """Descubre las claves internas de las columnas: hoja → pestaña → columnas."""
    r1 = await llamar_herramienta("list_dynamic_enum_values",
                                  {"tool_name": HERRAMIENTA_FILA, "property_name": "spreadsheet"})
    hoja = _buscar(_opciones(r1), HOJA)
    if not hoja:
        raise RuntimeError(f"Zapier no encontró la hoja {HOJA}")
    r2 = await llamar_herramienta("list_dynamic_enum_values",
                                  {"tool_name": HERRAMIENTA_FILA, "property_name": "worksheet",
                                   "tool_arguments": {"spreadsheet": hoja["value"]}})
    pestana = _buscar(_opciones(r2), PESTANA)
    if not pestana:
        raise RuntimeError(f"Zapier no encontró la pestaña {PESTANA}")
    r3 = await llamar_herramienta("get_dynamic_properties_schema",
                                  {"tool_name": HERRAMIENTA_FILA,
                                   "tool_arguments": {"spreadsheet": hoja["value"], "worksheet": pestana["value"]}})
    propiedades = ((r3.get("datos") or {}).get("schema") or {}).get("properties") or {}
    return mapa_desde_esquema(propiedades)


def mapa_desde_esquema(propiedades: dict) -> dict[str, str]:
    """{"COL$A": {"description": "fecha"}, ...} → {"fecha": "COL$A", ...}; exige las 10 columnas."""
    mapa = {str(v.get("description", "")).strip().lower(): k for k, v in propiedades.items()}
    faltan = [c for c in COLUMNAS if c not in mapa]
    if faltan:
        raise RuntimeError(f"A la hoja le faltan los encabezados: {', '.join(faltan)}")
    return {c: mapa[c] for c in COLUMNAS}


def construir_fila(registro: dict, mapa: dict[str, str]) -> dict[str, str]:
    """Convierte el registro de la OC en dynamic_properties (todo como texto)."""
    fecha = datetime.fromisoformat(registro["fecha"]).strftime("%Y-%m-%d %H:%M UTC")
    valores = {
        "fecha": fecha,
        "numero_oc": registro["numero_oc"],
        "codigo_solicitante": registro["codigo_solicitante"],
        "refaccion": registro["refaccion"],
        "cantidad": str(registro["cantidad"]),
        "proveedor": registro["proveedor"],
        "precio_unit_usd": f"{registro['precio_unit_usd']:.2f}",
        "total_usd": f"{registro['total_usd']:.2f}",
        "prioridad": registro["prioridad"],
        "aprobado_por": registro["aprobado_por"],
    }
    return {mapa[c]: valores[c] for c in COLUMNAS}


async def _crear_fila(registro: dict) -> dict:
    global _mapa_cache
    if _mapa_cache is None:
        _mapa_cache = await resolver_mapa_columnas()
    r = await llamar_herramienta(HERRAMIENTA_FILA, {
        "output_hint": "solo confirma que la fila se creó y su número de fila",
        "dynamic_properties": construir_fila(registro, _mapa_cache),
    })
    if r["error"]:
        raise RuntimeError(f"Zapier respondió con error: {r['texto'][:200]}")
    return r


def _correr(coro):
    """Ejecuta código asíncrono desde código normal (aunque ya haya un loop corriendo)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(asyncio.run, coro).result()


@traceable(name="mcp_zapier.google_sheets_create_spreadsheet_row", run_type="tool")
def registrar_oc_en_sheets(registro: dict) -> dict:
    """Escribe la OC aprobada en Google Sheets vía el MCP de Zapier.

    NUNCA lanza excepción: regresa {"ok": True, ...} o {"ok": False, "motivo": ...}.
    NO reintenta: escribir dos veces podría duplicar la fila; para eso está --sincronizar.
    """
    try:
        r = _correr(_crear_fila(registro))
        return {"ok": True, "detalle": (r.get("texto") or "")[:200]}
    except Exception as e:  # incluye ExceptionGroup de la red, timeouts, token faltante
        causa = e
        while isinstance(causa, BaseExceptionGroup) and causa.exceptions:
            causa = causa.exceptions[0]          # el error real viene envuelto
        return {"ok": False, "motivo": f"{type(causa).__name__}: {str(causa)[:150]}"}


if __name__ == "__main__":
    import sys

    filtro = sys.argv[1].lower() if len(sys.argv) > 1 else None
    if filtro == "columnas":
        asyncio.run(consultar_columnas())
        sys.exit(0)

    herramientas = asyncio.run(listar_herramientas())
    if not filtro:
        print(f"El servidor MCP expone {len(herramientas)} herramienta(s):\n")
        for h in sorted(herramientas, key=lambda h: h.name):
            print(f"  • {h.name}")
        print("\nPara ver el esquema de una:  python -m apra.mcp_zapier <parte_del_nombre>")
    else:
        elegidas = [h for h in herramientas if filtro in h.name.lower()]
        print(f"{len(elegidas)} herramienta(s) contienen '{filtro}':\n")
        for h in elegidas:
            esquema = h.args_schema if isinstance(h.args_schema, dict) else h.args_schema.model_json_schema()
            print(f"• {h.name}\n")
            print((h.description or "").strip(), "\n")
            print(json.dumps(esquema, ensure_ascii=False, indent=2), "\n")
