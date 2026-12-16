"""Bloque de razonamiento plegable para el chat de la GUI.

Todo se rotula «Atlas» salvo los agentes con nombre propio, que pasan `label=`.
"""

from __future__ import annotations

import html
import itertools
import time
from typing import Optional

# Etiqueta única «Atlas»: no se distingue por `agent_source`,
# porque los planes lo marcan igual para cualquier tarea.
DEFAULT_LABEL = "Atlas"

# Los id deben ser únicos entre arranques, o una pestaña abierta conserva
# cajas viejas. Por eso el contador parte de los milisegundos del arranque.
_id_counter = itertools.count(int(time.time() * 1000))


def system_label(agent_source: Optional[str], detail: str = "") -> str:
    """Etiqueta a mostrar, con detalle opcional (p. ej. el turno).

    `agent_source` se conserva por compatibilidad y no cambia el texto: la
    etiqueta es siempre «Atlas».
    """
    return f"{DEFAULT_LABEL} · {detail}" if detail else DEFAULT_LABEL


def format_duration(seconds: Optional[float]) -> str:
    """Duración legible: '820ms', '4.2s', '1m 57s'."""
    if seconds is None or seconds < 0:
        return ""
    if seconds < 1:
        return f"{int(seconds * 1000)}ms"
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutos, resto = divmod(int(seconds), 60)
    return f"{minutos}m {resto}s"


def format_tokens(tokens: Optional[int]) -> str:
    """Tokens abreviados: '847 tokens', '3.2k tokens', '1.4M tokens'."""
    if not tokens or tokens <= 0:
        return ""
    if tokens < 1000:
        return f"{tokens} tokens"
    if tokens < 1_000_000:
        return f"{tokens / 1000:.1f}k tokens".replace(".0k", "k")
    return f"{tokens / 1_000_000:.1f}M tokens"


def build_meta_line(seconds: Optional[float] = None, tokens: Optional[int] = None) -> str:
    """Línea de coste: '1m 57s · 3.2k tokens'. Vacía si no hay datos."""
    partes = [p for p in (format_duration(seconds), format_tokens(tokens)) if p]
    return " · ".join(partes)


# `display:inline-flex` en el summary es necesario: sin él, el área clicable
# y el chevron se separan del texto al heredar `margin-left:auto`.
_ESTILO_CONTENEDOR = "margin:3px 0;font-family:sans-serif;font-size:12px;"

_ESTILO_SUMMARY = (
    "cursor:pointer;outline:none;user-select:none;display:inline-flex;"
    "align-items:center;gap:6px;list-style:none;font-weight:500;"
    "color:var(--text-sub);opacity:.72;"
)

_ESTILO_CUERPO = (
    "margin:6px 0 4px 2px;padding-left:11px;border-left:2px solid var(--pane-border);"
    "color:var(--text-sub);opacity:.85;line-height:1.55;font-size:11.5px;"
    "white-space:pre-wrap;max-height:340px;overflow-y:auto;"
)


def render_thinking_html(
    reasoning: str,
    seconds: Optional[float] = None,
    tokens: Optional[int] = None,
    label: str = DEFAULT_LABEL,
    live: bool = False,
) -> str:
    """Desplegable con el razonamiento; cadena vacía si no hay nada que mostrar.

    Con `live=True` el reloj sigue actualizando el tiempo hasta el valor final.
    """
    texto = (reasoning or "").strip()
    if not texto:
        return ""

    block_id = f"th{next(_id_counter)}"
    tiempo = format_duration(seconds)
    tokens_txt = format_tokens(tokens)

    atributos_live = (
        f' data-live-thinking="1" data-started="{seconds or 0}"' if live else ""
    )

    partes_meta = []
    if tiempo or live:
        partes_meta.append(
            f'<span data-thinking-time="{block_id}">{html.escape(tiempo)}</span>'
        )
    if tokens_txt:
        partes_meta.append(
            f'<span data-thinking-tokens="{block_id}">{html.escape(tokens_txt)}</span>'
        )

    meta_html = ""
    if partes_meta:
        separador = '<span style="opacity:.5;"> · </span>'
        meta_html = (
            '<span style="opacity:.7;font-weight:400;font-size:11px;">'
            + separador.join(partes_meta)
            + "</span>"
        )

    # El punto usa `currentColor` para seguir el color del texto
    # y encajar en tema claro y oscuro.
    punto_live = (
        '<span data-thinking-pulse="1" style="width:5px;height:5px;border-radius:50%;'
        'background:currentColor;flex-shrink:0;"></span>' if live else ""
    )

    cuerpo = html.escape(texto)

    return f"""<details id="{block_id}"{atributos_live} style="{_ESTILO_CONTENEDOR}">
    <summary style="{_ESTILO_SUMMARY}">
        {punto_live}<span>{html.escape(label)}</span>{meta_html}
    </summary>
    <div style="{_ESTILO_CUERPO}">{cuerpo}</div>
</details>""".strip()


def emit_thinking(
    gui,
    reasoning: str,
    seconds: Optional[float] = None,
    tokens: Optional[int] = None,
    label: str = DEFAULT_LABEL,
    agent_source: Optional[str] = None,
    detail: str = "",
) -> bool:
    """Envía el bloque a la GUI; devuelve True si se emitió algo.

    Con `agent_source`, la etiqueta se deriva de él y `label` se ignora. Nunca propaga
    excepciones.
    """
    if not gui or not (reasoning or "").strip():
        return False

    etiqueta = system_label(agent_source, detail) if agent_source else label
    bloque = render_thinking_html(reasoning, seconds, tokens, etiqueta)
    if not bloque:
        return False

    try:
        gui.append_chat_signal.emit("system_thinking", bloque)
        return True
    except Exception:
        return False


def render_thinking_placeholder_html(block_id: str, label: str = DEFAULT_LABEL) -> str:
    """Bloque vacío y en vivo que recibe fragmentos por `emit_thinking_chunk`.
    Nace cerrado para no invadir el chat mientras llega el texto.
    """
    return f"""<details id="{block_id}" data-live-thinking="1" style="{_ESTILO_CONTENEDOR}">
    <summary style="{_ESTILO_SUMMARY}">
        <span id="{block_id}-dot" style="width:5px;height:5px;border-radius:50%;background:currentColor;
                    flex-shrink:0;animation:pulseDot 1.2s ease-in-out infinite;"></span>
        <span>{html.escape(label)}</span>
        <span id="{block_id}-meta" style="opacity:.7;font-weight:400;font-size:11px;"></span>
    </summary>
    <div id="{block_id}-body" style="{_ESTILO_CUERPO}"></div>
</details>""".strip()


def emit_thinking_start(
    gui,
    agent_source: Optional[str] = None,
    detail: str = "",
    label: str = DEFAULT_LABEL,
) -> Optional[str]:
    """Abre un bloque vacío en el chat y devuelve su `block_id`; `None` sin GUI
    (headless, `--task`).

    El llamador usa entonces `emit_thinking`. Nunca propaga excepciones.
    """
    if not gui:
        return None
    try:
        etiqueta = system_label(agent_source, detail) if agent_source else label
        block_id = f"th{next(_id_counter)}"
        gui.append_chat_signal.emit("system_thinking", render_thinking_placeholder_html(block_id, etiqueta))
        return block_id
    except Exception:
        return None


class BloqueDePensamiento:
    """Bloque creado con el primer fragmento de razonamiento, para no mostrar una
    caja vacía mientras el modelo arranca.
    """

    def __init__(self, gui, agent_source: Optional[str] = None, detail: str = "",
                 label: str = DEFAULT_LABEL):
        self.gui = gui
        self.etiqueta = system_label(agent_source, detail) if agent_source else label
        self.block_id: Optional[str] = None
        # Texto ya pintado. `finish()` lo necesita para guardar el razonamiento en el
        # historial: los fragmentos viajan por JS y no quedan en Python.
        self.acumulado = ""

    def __bool__(self) -> bool:
        """Verdadero si hay dónde pintar (hay GUI), aunque aún no exista el bloque."""
        return self.gui is not None

    def chunk(self, texto: str) -> None:
        """Añade razonamiento, creando el bloque en el primer fragmento."""
        if not self.gui or not texto:
            return
        if self.block_id is None:
            self.block_id = emit_thinking_start(self.gui, label=self.etiqueta)
        self.acumulado += texto
        emit_thinking_chunk(self.gui, self.block_id, texto)

    def finish(self, seconds: Optional[float] = None, tokens: Optional[int] = None,
               fallback_reasoning: str = "") -> None:
        """Cierra el bloque. Sin fragmentos pero con razonamiento completo, lo publica
        de una vez; sin nada, no deja caja vacía.
        """
        if not self.gui:
            return
        texto = (self.acumulado or fallback_reasoning or "").strip()
        if self.block_id is None:
            if texto:
                emit_thinking(self.gui, texto, seconds, tokens, label=self.etiqueta)
            return
        emit_thinking_finish(self.gui, self.block_id, seconds, tokens, texto, label=self.etiqueta)


def emit_thinking_chunk(gui, block_id: Optional[str], chunk: str) -> None:
    """Añade un fragmento de texto al bloque abierto por `emit_thinking_start`."""
    if not gui or not block_id or not chunk:
        return
    try:
        import json as _json
        gui.run_js_signal.emit(
            f"appendThinkingChunk({_json.dumps(block_id)}, {_json.dumps(chunk)});"
        )
    except Exception:
        pass


def emit_thinking_finish(
    gui,
    block_id: Optional[str],
    seconds: Optional[float] = None,
    tokens: Optional[int] = None,
    fallback_reasoning: str = "",
    label: str = DEFAULT_LABEL,
) -> None:
    """Cierra el estado en vivo: apaga el punto pulsante y fija tiempo y tokens.
    `fallback_reasoning` rellena el cuerpo solo si no llegó ningún fragmento.
    """
    if not gui or not block_id:
        return
    texto = (fallback_reasoning or "").strip()
    try:
        import json as _json
        meta = build_meta_line(seconds, tokens)
        gui.run_js_signal.emit(
            f"finishThinkingBlock({_json.dumps(block_id)}, {_json.dumps(meta)}, "
            f"{_json.dumps(texto)});"
        )
    except Exception:
        pass
    guardar = getattr(gui, "actualizar_bloque_pensamiento", None)
    if texto and guardar:
        try:
            guardar(block_id, texto, seconds, tokens, label=label)
        except Exception:
            pass


def update_session_counters(gui, elapsed_seconds: float, total_tokens: int) -> None:
    """Refresca el contador de la cabecera del chat. El tiempo lo avanza el
    navegador; desde Python solo llega el total de tokens, conocido al cerrar cada turno.
    """
    if not gui:
        return
    try:
        import json as _json
        gui.run_js_signal.emit(
            f"updateThinkingCounters({_json.dumps(format_tokens(total_tokens))});"
        )
    except Exception:
        pass
