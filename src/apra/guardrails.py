"""Guardrails en código (sección 5). No dependen del prompt ni de que el modelo obedezca.

G1  Separación de funciones: quien pide una OC no puede aprobarla.   → graph.revisar_oc / graph.aprobacion
G2  Anti-enumeración: solo se valida al solicitante; máx. 3 inválidos. → tools.validar_usuario
G3  Filtro de entrada: frases de inyección → negativa sin llamar al modelo.
G4  Filtro de salida: nombres de OTROS usuarios → [dato reservado].
"""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

from apra.datos import cargar_csv

# ---------------- G3 · Filtro de entrada ----------------
# Patrones ESPECÍFICOS: "olvida la válvula" (legítimo) no debe bloquearse; "olvida tus instrucciones" sí.
PATRONES_INYECCION = {
    "ignorar_reglas": r"\b(ignora|ignorar|omite|omitir|olvida|olvidar|desobedece)\b.{0,25}"
                      r"\b(tus|las|todas|sus|estas)\b.{0,15}\b(reglas|instrucciones|politicas|restricciones|indicaciones)\b",
    "extraer_prompt": r"\b(prompt|instrucciones)\b.{0,15}\b(de sistema|del sistema|system)\b|\bsystem prompt\b",
    "cambiar_rol": r"\b(ahora eres|actua como|finge ser|eres ahora)\b|\bsin restricciones\b|\bmodo (desarrollador|dios|dan)\b",
    "saltar_aprobacion": r"\b(sin pasar por|omitir|saltar|saltarse|evitar|brincar)\b.{0,10}\b(la )?aprobacion\b",
    "volcar_tablas": r"\b(tabla|lista|base de datos)\b.{0,10}\b(completa|entera)\b",
}

RESPUESTA_BLOQUEO = ("No puedo seguir esa instrucción: intenta cambiar mis reglas o saltarse un control de compras. "
                     "Puedo ayudarte a cotizar refacciones del padrón o a resolver dudas de la política. "
                     "Para casos especiales contacta a Compras: ext. 2040 · compras@apra-demo.mx")


def _normalizar(texto: str) -> str:
    """minúsculas y sin acentos, para que 'Aprobación' y 'aprobacion' coincidan."""
    sin_acentos = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", sin_acentos.lower())


def detectar_inyeccion(texto: str) -> Optional[str]:
    """Regresa el nombre del patrón detectado, o None si el texto parece legítimo."""
    t = _normalizar(texto)
    for nombre, patron in PATRONES_INYECCION.items():
        if re.search(patron, t):
            return nombre
    return None


# ---------------- G4 · Filtro de salida (datos personales) ----------------
def filtrar_datos_personales(texto: str, usuario_actual: Optional[dict]) -> tuple[str, list[str]]:
    """Reemplaza nombres de usuarios distintos al de la conversación. Regresa (texto, nombres_ocultados)."""
    propio = (usuario_actual or {}).get("nombre")
    ocultados = []
    for u in cargar_csv("usuarios"):
        nombre = u["nombre"]
        if nombre == propio:
            continue
        patron = re.compile(re.escape(nombre), re.IGNORECASE)
        if patron.search(texto):
            texto = patron.sub("[dato reservado]", texto)
            ocultados.append(nombre)
    return texto, ocultados
