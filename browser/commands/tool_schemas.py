"""Esquema de la herramienta del navegador: cada parámetro que lee un comando necesita su propiedad.
`BROWSER_PROPERTIES` y `TODO_PROPERTY` los importa search.
"""

from core.schema import Schema, Tool

# Propiedades de parámetros comunes del navegador.
BROWSER_PROPERTIES = {
    "target": Schema.String().annotate(
        "Número del ID (ej. '42') o índice de pestaña para SWITCH_TAB (ej. '1'). "
        "NO incluyas '#', solo el número."
    ).optional(),
    "value": Schema.String().annotate(
        "Texto, URL (para NAVIGATE/OPEN_TAB) o consulta de búsqueda (Máx 200 chars)."
    ).optional(),
    "resultado_esperado": Schema.String().annotate(
        "Describe qué cambio esperas ver en la página tras esta acción."
    ).optional(),
    "pasos_completados": Schema.Array(
        items=Schema.Integer(),
        description=(
            "Lista de números de pasos del Plan Maestro que se han completado con éxito "
            "en este turno (ej. [1])."
        )
    ).optional(),
    "chain": Schema.Array(
        items=Schema.Struct({
            "command": Schema.String().annotate("Comando a ejecutar: TYPE, CLICK, SELECT, CHECK."),
            "target_id": Schema.String().annotate("ID numérico del campo de destino (ej. '2')."),
            "text": Schema.String().annotate("Texto a escribir o opción de selección (opcional).").optional()
        }),
        description=(
            "Lista de sub-acciones secuenciales a ejecutar en un solo turno "
            "(ej. para TYPE en múltiples campos)."
        )
    ).optional()
}

# Comandos del navegador gráfico. Cada uno se registra en `action_registry`.
NAV_COMMANDS = [
    # Movimiento
    "NAVIGATE", "BACK", "FORWARD", "REFRESH",
    # Interacción con elementos
    "CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "HOVER",
    "TYPE", "CLEAR", "SELECT", "CHECK", "KEY",
    "FILL_FORM",
    "UPLOAD_FILE", "DRAG_AND_DROP",
    # Recorrer y localizar
    "SCROLL", "SCROLL_TO", "SEARCH",
    # Esperar y observar
    "WAIT", "WAIT_FOR", "SCREENSHOT",
    # Leer
    "EXTRACT", "READ_ARTICLE",
    # Pestañas
    "OPEN_TAB", "SWITCH_TAB", "CLOSE_TAB",
    # Terminar
    "TODO", "CONSULTAR", "HUMAN_INTERVENTION", "DONE",
]

# Encadenables con `chain`. Fuera los que cambian de página (NAVIGATE, BACK): los IDs dejarían de
# valer.
CHAIN_COMMANDS = [
    "CLICK", "DOUBLE_CLICK", "RIGHT_CLICK", "HOVER",
    "TYPE", "CLEAR", "SELECT", "CHECK", "KEY", "SCROLL_TO",
]


# Lista de pasos de la misión, compartida por la navegación gráfica y la
# búsqueda por API. Su contenido lo guarda `core/todo_store.py`.
TODO_PROPERTY = Schema.Array(
    items=Schema.Struct({
        "content": Schema.String().annotate(
            "El paso, en imperativo: 'Buscar el contacto de Marcela'."
        ),
        "status": Schema.String(enum=["pending", "in_progress", "completed"]).annotate(
            "Cómo va. Solo UNO puede estar en 'in_progress' a la vez."
        ),
        "active_form": Schema.String().annotate(
            "El mismo paso en gerundio, que es lo que ve el usuario mientras está "
            "en curso: 'Buscando el contacto de Marcela'."
        ).optional(),
    }),
    # No es exclusiva de TODO: el orquestador guarda la lista venga en cualquier acción, DONE
    # incluido.
    description=(
        "La lista de pasos de la misión, entera. Va con TODO, que no gasta turno, "
        "o dentro de cualquier otra acción -- DONE incluido -- para marcar el paso "
        "que acabas de terminar. Se manda completa cada vez -- reemplaza a la "
        "anterior --, así que incluye también los ya terminados con status "
        "'completed'. Úsala en misiones de varios pasos: te ordena a ti y el "
        "usuario ve por dónde vas."
    )
).optional()


def build_nav_tool_schema(has_plan: bool = False) -> list:
    """Construye el esquema de `execute_web_action` para la navegación gráfica.

    Con `has_plan` (Plan Maestro activo) expone `pasos_completados` para marcar el avance.
    """
    properties = {
        "comando": Schema.String(enum=NAV_COMMANDS).annotate(
            "La acción física a ejecutar en el navegador."
        ),
        "target": Schema.String().annotate(
            "ID numérico del elemento del DOM (ej. '42'), sin '#'. "
            "Para SWITCH_TAB es el índice de la pestaña (0, 1, 2...). "
            "Para DRAG_AND_DROP es el ID de origen. "
            "Para SCROLL es opcional: si lo pones, se hace scroll DENTRO de ese "
            "contenedor (listas laterales, modales, chats) en vez de la página entera."
        ).optional(),
        "value": Schema.String().annotate(
            "El dato que acompaña al comando: la URL en NAVIGATE/OPEN_TAB, el texto en "
            "TYPE, el término literal en SEARCH, la opción en SELECT, la ruta del archivo "
            "en UPLOAD_FILE, el ID de destino en DRAG_AND_DROP, el motivo en "
            "HUMAN_INTERVENTION, o el resultado obtenido en DONE."
        ).optional(),
        "direction": Schema.String(enum=["down", "up", "top", "bottom"]).annotate(
            "Solo para SCROLL: hacia dónde recorrer. 'top' y 'bottom' van al extremo. "
            "Por defecto 'down'."
        ).optional(),
        "pixels": Schema.Integer().annotate(
            "Solo para SCROLL con direction 'up' o 'down': cuántos píxeles recorrer "
            "exactamente. Si lo omites se avanza una pantalla (el 80% de lo que se ve, "
            "dejando un solapamiento para no partir el texto). Útil para ajustar poco "
            "(200-300px) o para bajar rápido por una página larga (2000px)."
        ).optional(),
        "seconds": Schema.Number().annotate(
            "Solo para WAIT: segundos a esperar (entre 0.5 y 15)."
        ).optional(),
        "key": Schema.String().annotate(
            "Para KEY: la tecla a pulsar ('Escape', 'Tab', 'Enter', 'PageDown', "
            "'Control+A'...). Para TYPE: 'Enter' escribe y envía el formulario (por "
            "defecto); 'None' escribe sin enviar -- úsalo en formularios de varios campos."
        ).optional(),
        "todos": TODO_PROPERTY,
        "pregunta": Schema.String().annotate(
            "Solo para CONSULTAR y HUMAN_INTERVENTION: qué necesitas. En CONSULTAR, "
            "el dato que te falta ('¿a qué correo lo mando?'). En HUMAN_INTERVENTION, "
            "lo que el usuario tiene que hacer él mismo ('escanea el código QR de la "
            "pantalla'). Escríbelo como se lo dirías a una persona: quien lo lea es "
            "Atlas, y si hace falta se lo pasará al usuario tal cual."
        ).optional(),
        "resultado_esperado": Schema.String().annotate(
            "Qué cambio esperas ver en la página tras esta acción. En el turno siguiente "
            "podrás compararlo con lo que ocurrió de verdad."
        ).optional(),
        "campos": Schema.Array(
            items=Schema.Struct({
                "target_id": Schema.String().annotate(
                    "ID numérico del campo, tal como aparece en el DOM (ej. '25')."
                ),
                "valor": Schema.String().annotate(
                    "Lo que va en ese campo. En un texto, el texto. En un desplegable, "
                    "la opción (no hace falta clavar tildes ni mayúsculas). En una "
                    "casilla o un radio, 'si' para marcarlo. En un archivo, la ruta."
                ),
            }),
            description=(
                "Solo para FILL_FORM, y FILL_FORM es solo para FORMULARIOS de VARIOS "
                "campos: todos de una vez, en un turno. Para UN solo campo -- el cuadro "
                "de un chat, un buscador, una caja de comentario -- usa TYPE, que "
                "además pulsa Enter y te ahorra el turno de buscar el botón de enviar. "
                "No digas qué comando usar en cada campo: la página sabe si el ID es un "
                "texto, un desplegable, una casilla o un archivo, y se elige solo. Si "
                "uno falla, los demás SÍ quedan rellenados y se te dice cuál faltó."
            )
        ).optional(),
        "chain": Schema.Array(
            items=Schema.Struct({
                "command": Schema.String(enum=CHAIN_COMMANDS).annotate(
                    "Comando de la sub-acción."
                ),
                "target_id": Schema.String().annotate(
                    "ID numérico del elemento (ej. '2') o un selector CSS estable."
                ),
                "text": Schema.String().annotate(
                    "Texto a escribir o opción a seleccionar. Vacío si no aplica."
                ).optional(),
                "key": Schema.String().annotate(
                    "Solo para TYPE dentro de la cadena: 'Enter' para enviar tras escribir "
                    "(por ejemplo en el último campo de un buscador). Si se omite, escribe "
                    "sin enviar, que es lo correcto en formularios de varios campos."
                ).optional(),
            }),
            description=(
                "Varias acciones DISTINTAS seguidas en un solo turno, en orden: abrir un "
                "menú y pulsar dentro, borrar un campo y volver a escribirlo, ir hasta un "
                "elemento y hacerle clic, escribir en un buscador y pulsar Enter. "
                "Para meter valores en los campos de un formulario NO uses esto: usa "
                "FILL_FORM, que además acierta solo el tipo de cada campo y no se corta "
                "en el primero que falle. Ojo: si un paso de la cadena falla, los "
                "siguientes NO se ejecutan."
            )
        ).optional(),
    }

    if has_plan:
        properties["pasos_completados"] = BROWSER_PROPERTIES["pasos_completados"]

    desc_plan = "siguiendo un Plan Maestro paso a paso" if has_plan else "en acción directa"
    web_tool = Tool(
        id="execute_web_action",
        description=f"Ejecuta una acción física en el navegador Chromium ({desc_plan}).",
        parameters=Schema.Struct(properties)
    )

    return [web_tool.to_json_schema()]
