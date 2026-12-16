"""Esquema de la búsqueda rápida, que consulta y extrae por API.

El de la navegación gráfica está en `browser/commands/tool_schemas.py`.
"""

from core.schema import Schema, Tool
from browser.commands.tool_schemas import BROWSER_PROPERTIES, TODO_PROPERTY

SEARCH_COMMANDS_LIST = ["WEB_SEARCH", "SCRAPE", "CRAWL", "MAP", "BATCH_SCRAPE"]

# Comandos válidos en búsqueda rápida. El orquestador (core/orchestrator.py)
# valida con esta misma lista. Sin CLICK ni TYPE: los rechaza.
FAST_SEARCH_COMMANDS = [
    # Consultar y extraer por API
    "WEB_SEARCH", "SCRAPE", "CRAWL", "MAP", "BATCH_SCRAPE",
    # Abrir algo de verdad cuando hace falta
    "NAVIGATE", "OPEN_TAB", "SWITCH_TAB", "CLOSE_TAB",
    # Organizarse y terminar
    "TODO", "DONE",
]


def build_tool_schema(is_fast_search: bool = True, has_plan: bool = False) -> list:
    """Devuelve el `execute_web_action` de búsqueda rápida, sin `chain`, y un único dict en formato
    OpenAI.

    `has_plan` expone `pasos_completados` si hay un Plan Maestro activo.
    """
    properties = {
        "comando": Schema.String(enum=FAST_SEARCH_COMMANDS).annotate(
            "La acción a ejecutar. WEB_SEARCH busca en internet; SCRAPE, CRAWL, MAP y "
            "BATCH_SCRAPE extraen contenido de URLs; NAVIGATE abre una página cuando "
            "hace falta de verdad; DONE entrega el resultado."
        ),
        "target": BROWSER_PROPERTIES["target"],
        "value": BROWSER_PROPERTIES["value"],
        "resultado_esperado": BROWSER_PROPERTIES["resultado_esperado"],
        # Solo lo lee MAP (filtro de enlaces por texto en la URL); CRAWL lo ignora.
        "search": Schema.String().annotate(
            "Filtro opcional de MAP: solo devuelve los enlaces que llevan ese texto en su URL."
        ).optional(),
        # Lista de pasos compartida con el Agente OS y la navegación gráfica
        # (core/todo_store.py). Sirve para seguir el avance de varias fuentes.
        "todos": TODO_PROPERTY,
    }

    if has_plan:
        properties["pasos_completados"] = BROWSER_PROPERTIES["pasos_completados"]

    desc_plan = "con Plan Maestro" if has_plan else "sin burocracia de pasos"
    web_tool = Tool(
        id="execute_web_action",
        description=f"Modo Búsqueda Rápida {desc_plan}. Ejecuta acciones.",
        parameters=Schema.Struct(properties)
    )

    return [web_tool.to_json_schema()]
