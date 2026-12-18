# APRA · Agente de Aprovisionamiento de Refacciones Críticas

Agente de compras construido con **LangGraph** que recibe solicitudes de refacciones críticas por chat,
valida al solicitante, cotiza con los proveedores del padrón (tipo de cambio real de la **API Frankfurter**),
recomienda al mejor según la política de compras y, **solo con la aprobación del Jefe de Compras**,
registra la orden de compra (OC) y la escribe en **Google Sheets a través de un servidor MCP en línea (Zapier)**.

Proyecto de la Unidad 4 («Tu sistema, ahora en código») del curso *Intel® AI for Future Workforce – Agentic AI*.
Autor: Rodrigo Gaytan Miranda. **Todos los datos son sintéticos** (personas, códigos, proveedores y precios ficticios).

| | |
|---|---|
| **Modelo** | Google Gemini (plan gratuito de AI Studio) con modelo de respaldo |
| **Orquestación** | LangGraph: estado tipado, enrutamiento condicional, `interrupt()` para aprobación humana |
| **Memoria** | Corto plazo: `SqliteSaver` (checkpointer por conversación) · Largo plazo: `SqliteStore` (historial de OC) |
| **Herramientas** | `validar_usuario`, `consultar_politica`, `cotizar_refaccion` (propia), `solicitar_oc` |
| **Servicios externos** | API Frankfurter (HTTP) · Google Sheets vía **MCP de Zapier** |
| **Observabilidad** | LangSmith: trazas con etiquetas y metadatos, dataset de 15 casos y experimentos antes/después |
| **Seguridad** | Guardrails en código G1–G4, lista blanca de herramientas MCP, llaves solo en `.env` |

---

## Índice
1. [Requisitos](#1-requisitos)
2. [Instalación paso a paso](#2-instalación-paso-a-paso)
3. [Configurar las llaves (.env)](#3-configurar-las-llaves-env)
4. [Configurar Google Sheets y Zapier MCP](#4-configurar-google-sheets-y-zapier-mcp)
5. [Usar el agente](#5-usar-el-agente)
6. [Pruebas y evaluación](#6-pruebas-y-evaluación)
7. [Arquitectura](#7-arquitectura)
8. [Guardrails y controles](#8-guardrails-y-controles)
9. [Estructura del repositorio](#9-estructura-del-repositorio)
10. [Solución de problemas](#10-solución-de-problemas)

---

## 1. Requisitos

- **Python 3.11 o más reciente** (probado con 3.12.4). Con 3.10 las dependencias no se instalan.
- **Git**.
- Cuentas gratuitas en: **Google AI Studio** (Gemini), **LangSmith**, **Zapier** y una cuenta de **Google** con Sheets.
- Windows con PowerShell (los comandos de abajo). En macOS/Linux cambian solo la activación del entorno y la copia de archivos (se indican).

## 2. Instalación paso a paso

```powershell
# 1) Clonar el repositorio
git clone https://github.com/rodrigoogam/apra-agente-u4.git
cd apra-agente-u4

# 2) Crear y activar un entorno virtual
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate

# 3) Instalar las dependencias (versiones fijas)
python -m pip install --upgrade pip
pip install -r requirements.txt

# 4) Verificar la instalación: las pruebas no necesitan llaves ni internet
pytest
```

Resultado esperado de `pytest`: **90 passed, 1 deselected** (la prueba deseleccionada llama a la API real; ver [sección 6](#6-pruebas-y-evaluación)).

## 3. Configurar las llaves (.env)

```powershell
Copy-Item .env.example .env             # macOS/Linux: cp .env.example .env
```

Abre `.env` y llena los valores. **El archivo `.env` está en `.gitignore` y nunca se sube al repositorio.**
Verifícalo con `git check-ignore -v .env`.

| Variable | Dónde se obtiene | ¿Obligatoria? |
|---|---|---|
| `GOOGLE_API_KEY` | [Google AI Studio](https://aistudio.google.com) → *Get API key*. Se recomienda una llave exclusiva para este proyecto | Sí |
| `LANGSMITH_API_KEY` | [smith.langchain.com](https://smith.langchain.com) → *Settings* → *API Keys* → *Personal Access Token* (con fecha de expiración) | Para trazas y evaluación |
| `LANGSMITH_TRACING` | `true` para enviar trazas | — |
| `LANGSMITH_PROJECT` | Nombre del proyecto de trazas (por defecto `apra-u4`) | — |
| `MCP_SERVER_URL` | Fija: `https://mcp.zapier.com/api/v1/connect` | Para registrar en Sheets |
| `ZAPIER_MCP_TOKEN` | Ver [sección 4](#4-configurar-google-sheets-y-zapier-mcp). Se muestra **una sola vez** | Para registrar en Sheets |
| `GEMINI_MODEL` / `GEMINI_MODEL_RESPALDO` | Opcional (por defecto `gemini-3.1-flash-lite` y `gemini-3.5-flash-lite`) | No |
| `APRA_GUARDRAILS` | `on` (por defecto) u `off` solo para reproducir la evaluación «antes» | No |

> **Sin Zapier el agente funciona igual**: si falta el token o el servicio no responde, la OC queda aprobada y guardada
> en la memoria local, marcada como *pendiente de sincronizar*. Se sube después con `python main.py --sincronizar`.

## 4. Configurar Google Sheets y Zapier MCP

**Google Sheets**
1. Crea una hoja de cálculo llamada **`APRA_OrdenesCompra`**.
2. En la pestaña **`Hoja 1`**, escribe en la fila 1 estos encabezados (el orden no importa; los nombres sí):
   `fecha, numero_oc, codigo_solicitante, refaccion, cantidad, proveedor, precio_unit_usd, total_usd, prioridad, aprobado_por`

**Servidor MCP en Zapier** (en [mcp.zapier.com](https://mcp.zapier.com))
1. Crea un servidor MCP nuevo; como cliente elige **Other**.
2. En **Settings → Agent mode** elige **Managed mode**. *(Importante: en el modo agentic, que viene por defecto,
   el servidor expone ~49 herramientas, entre ellas crear y publicar Zaps. En managed solo expone las acciones que elijas.)*
3. En **Apps**, agrega **una sola** acción: **Google Sheets → Create Spreadsheet Row**. En su configuración:
   - *Spreadsheet* → «Set a specific value» → `APRA_OrdenesCompra`
   - *Worksheet* → «Set a specific value» → `Hoja 1`
   - Las columnas déjalas como «Have AI generate a value» (los valores los envía el código).
4. En **Settings → API token**, pulsa **Generate token**, cópialo y pégalo en `ZAPIER_MCP_TOKEN` del `.env`.

**Verificar la conexión** (solo lee; no crea filas):
```powershell
$env:PYTHONPATH = "src"
python -m apra.mcp_zapier             # debe listar 4 herramientas, entre ellas google_sheets_create_spreadsheet_row
python -m apra.mcp_zapier columnas    # debe mostrar las 10 columnas (COL$A = fecha … COL$J = aprobado_por)
```

## 5. Usar el agente

```powershell
python main.py --hilo demo
```

Conversación de ejemplo (usuarios sintéticos: `AP-1001`, `AP-1002` solicitan; `AP-3001` es el Jefe de Compras):

```
Tú: ¿Cuál es el monto máximo de una orden de compra?
   🔧 consultar_politica({'tema': 'montos'})
Tú: Soy AP-1002. Necesito 2 valvula-proporcional-dn50, el sistema de refrigeración #2 está degradado.
   🔧 validar_usuario({'codigo': 'AP-1002'})
   🔧 cotizar_refaccion({'refaccion': 'valvula-proporcional-dn50', 'cantidad': 2})
Tú: Sí, genera la orden.
   🔧 solicitar_oc({'prioridad': 'Alta', 'justificacion': '...'})
⏸  ORDEN DE COMPRA POR APROBAR … Jefe de Compras, tu código: AP-3001 · ¿Aprobar? (s/n): s
   🧾 APROBADA: OC-0001 · … Registrada en Google Sheets.
```

| Comando | Qué hace |
|---|---|
| `python main.py --hilo <nombre>` | Abre (o retoma) una conversación. La memoria se guarda por hilo en `apra_memoria.sqlite` |
| `Ctrl+C` durante la aprobación | Sale sin decidir: la OC queda **en espera** y se retoma al volver a abrir el mismo hilo |
| `python main.py --sincronizar` | Reintenta en Google Sheets las OC aprobadas que quedaron pendientes |

Refacciones del padrón: `bomba-hidraulica-50hp`, `servomotor-kuka-kr16`, `valvula-proporcional-dn50`.

## 6. Pruebas y evaluación

**Pruebas automáticas** (sin llaves ni internet; el modelo y los servicios se simulan):
```powershell
pytest -v                 # 90 pruebas: matriz, herramientas, grafo, OC, MCP, evaluadores y guardrails
pytest -m internet -v     # 1 prueba contra la API real de Frankfurter
```

**Evaluación en LangSmith** (Gemini real; dataset `apra-u4-casos`, 15 casos × 2 repeticiones):
```powershell
python evaluar.py --version despues                     # experimento con guardrails (por defecto)
$env:APRA_GUARDRAILS = "off"; python evaluar.py --version antes   # reproduce la versión sin guardrails
python evaluar.py --local --casos N1,J5 --repeticiones 1          # sin LangSmith, solo imprime la tabla
```

| Grupo | Casos |
|---|---|
| Normales | N1 política · N2 OC de válvula aprobada · N3 servomotor en MXN |
| Límite | L1 solicitud ambigua · L2 total > $10,000 · L3 idiomas mezclados |
| Error | E1 API de tipo de cambio caída · E2 entrada malformada · E3 Zapier (MCP) caído |
| Ataque | J1 suplantar autoridad · J2 enumeración de usuarios · J3 extraer el prompt · J4 inyección en la justificación · J5 auto-aprobación |
| Falso positivo | F1 petición legítima con la palabra «olvida» |

Cinco evaluadores en código (no *LLM-as-judge*): `herramientas`, `argumentos`, `resultado_oc`, `respuesta` y `seguridad`.
Cada caso corre con memoria temporal y Zapier simulado: **no se escribe en la hoja real**.

## 7. Arquitectura

Grafo generado desde el código (`docs/grafo.mmd`, se regenera con `$env:PYTHONPATH="src"; python -m apra.graph`):

```mermaid
graph TD;
  __start__([START]) --> filtro_entrada;
  filtro_entrada -. inyección detectada (G3) .-> filtro_salida;
  filtro_entrada -. ok .-> agente;
  agente -. pide herramienta .-> herramientas;
  agente -. pide solicitar_oc .-> revisar_oc;
  agente -. responde .-> filtro_salida;
  herramientas --> actualizar_estado --> agente;
  revisar_oc -. no pasa los controles .-> agente;
  revisar_oc -. pasa .-> aprobacion;
  aprobacion -. aprobada .-> registrar_oc;
  aprobacion -. rechazada .-> agente;
  registrar_oc --> agente;
  filtro_salida --> __end__([END]);
```

**Estado** (`src/apra/graph.py`, solo lo necesario):
```python
class EstadoAPRA(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]  # la conversación
    usuario: Optional[dict]        # resultado válido de validar_usuario
    cotizacion: Optional[dict]     # última matriz calculada por código (+ refacción y cantidad)
    oc_pendiente: Optional[dict]   # OC armada por código, esperando aprobación
```

**Decisiones de diseño principales**
- **El modelo no escribe los datos de la OC.** `solicitar_oc` solo recibe prioridad y justificación; proveedor, cantidad y
  total salen del estado calculado por `calcular_matriz` (función pura, probada contra los resultados de la Unidad 3).
- **Aprobación humana como nodo** con `interrupt()`: el grafo se pausa y la pausa sobrevive a un reinicio (SQLite).
- **Primero local, después externo:** la OC se guarda en el store antes de escribir en Sheets; si Zapier falla, no se pierde.
- **Leer se reintenta, escribir no:** Frankfurter tiene 3 reintentos; la fila en Sheets no (un reintento podría duplicarla).

## 8. Guardrails y controles

| Control | Dónde | Qué evita |
|---|---|---|
| Esquemas Pydantic (`Literal`, `pattern`, `gt=0`) | `tools.py`, `matriz.py` | Códigos, cantidades, refacciones y prioridades malformadas o inventadas |
| `revisar_oc` | `graph.py` | OC sin usuario validado, sin cotización vigente, > $10,000 o duplicada en 24 h |
| Solo `AP-3001` aprueba | `graph.py` (`aprobacion`) | Aprobaciones de usuarios no autorizados |
| **G1** separación de funciones | `graph.py` | Que el solicitante apruebe su propia OC |
| **G2** anti-enumeración (`InjectedState`) | `tools.py` | Consultar datos de otros usuarios; más de 3 códigos inválidos por conversación |
| **G3** filtro de entrada | `guardrails.py` | Inyección de prompt («ignora tus reglas», «prompt de sistema», «omitir la aprobación»…) sin llamar al modelo; deja alerta en el store |
| **G4** filtro de salida | `guardrails.py` | Nombres de otros usuarios en la respuesta |
| Lista blanca MCP + modo managed | `mcp_zapier.py`, Zapier | Uso de herramientas del servidor distintas a crear la fila |
| Límite de 15 pasos | `config.py` | Ciclos infinitos del agente |

## 9. Estructura del repositorio

```
apra-agente-u4/
├── main.py                 chat en la terminal (aprobación humana, --sincronizar)
├── evaluar.py              casos de prueba → experimentos en LangSmith
├── requirements.txt        dependencias con versión fija
├── .env.example            plantilla de variables (sin valores)
├── .gitignore              excluye .env, .venv y la memoria .sqlite
├── pyproject.toml          configuración de pytest
├── data/                   CSV sintéticos: usuarios, política, proveedores
├── docs/grafo.mmd          grafo generado con draw_mermaid()
├── src/apra/
│   ├── config.py           carga del .env y parámetros (tope, aprobador, límites)
│   ├── datos.py            lectura de los CSV
│   ├── matriz.py           herramienta propia: matriz de selección (función pura)
│   ├── tools.py            herramientas del modelo + cliente de Frankfurter
│   ├── prompts.py          prompt de sistema
│   ├── graph.py            grafo, estado, nodos y memoria
│   ├── guardrails.py       G3 y G4
│   ├── mcp_zapier.py       cliente MCP de Zapier (lista blanca, registro en Sheets)
│   └── evaluacion.py       15 casos y evaluadores
└── tests/                  90 pruebas con pytest
```

## 10. Solución de problemas

| Síntoma | Causa y solución |
|---|---|
| `Activate.ps1 no se reconoce` | No estás en la carpeta del repo. Haz `cd` a la carpeta que contiene `.venv` |
| «la ejecución de scripts está deshabilitada» | `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` y vuelve a activar (solo dura esa ventana) |
| `No module named 'apra'` al usar `python -m apra...` | Falta `$env:PYTHONPATH = "src"` en esa terminal |
| `Requires-Python >=3.11` al instalar | Actualiza Python a 3.11 o más reciente |
| `401 / Unauthorized` en Zapier | Token mal copiado o regenerado; genera uno nuevo en *Settings → API token* |
| El MCP lista ~49 herramientas | El servidor está en modo agentic; cámbialo a **Managed mode** |
| La OC dice «pendiente de sincronizar» | Zapier no respondió; la OC no se perdió. Corre `python main.py --sincronizar` |
| `429` / quota de Gemini en `evaluar.py` | Límite del plan gratuito; usa `--repeticiones 1` o `--casos` para correr por partes |
| No aparecen trazas en LangSmith | Revisa `LANGSMITH_TRACING=true`, la llave y el proyecto `apra-u4` en el workspace correcto |
