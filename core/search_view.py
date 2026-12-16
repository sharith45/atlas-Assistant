"""Tarjeta de progreso en vivo de una búsqueda web en el chat.

Se retira al terminar; el registro permanente lo deja tool_call_view.
"""

from __future__ import annotations

import html
import itertools
from typing import Optional

_id_counter = itertools.count(1)


def emit_search_start(gui, query: str) -> Optional[str]:
    """Abre la tarjeta de progreso de una búsqueda. Devuelve su block_id, o None si no
    hay gui.

    El llamador debe seguir funcionando con None: la búsqueda no depende de la tarjeta.
    """
    if not gui:
        return None
    try:
        import json as _json
        block_id = f"srch{next(_id_counter)}"
        etiqueta = html.escape((query or "").strip()) or "búsqueda"
        gui.run_js_signal.emit(f"startSearchCard({_json.dumps(block_id)}, {_json.dumps(etiqueta)});")
        return block_id
    except Exception:
        return None


def emit_search_stage(gui, block_id: Optional[str], stage_text: str) -> None:
    """Actualiza la línea de estado de la tarjeta (ej. '5 resultados · generando resumen con IA')."""
    if not gui or not block_id:
        return
    try:
        import json as _json
        gui.run_js_signal.emit(f"updateSearchCard({_json.dumps(block_id)}, {_json.dumps(stage_text or '')});")
    except Exception:
        pass


def emit_search_finish(gui, block_id: Optional[str]) -> None:
    """Retira la tarjeta de progreso. El resultado final queda como bloque permanente
    vía `tool_call_view.emit_web_action`.
    """
    if not gui or not block_id:
        return
    try:
        import json as _json
        gui.run_js_signal.emit(f"finishSearchCard({_json.dumps(block_id)});")
    except Exception:
        pass
