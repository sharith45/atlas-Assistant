"""Entrada del chat por cada llamada a herramienta del Agente OS.

Nunca propaga excepciones; el color sale de la herramienta y de si la salida es un error.
"""

from __future__ import annotations

import html
import itertools
import json
import re
import time
from typing import Any, Dict, Optional

# Arranca en los milisegundos del arranque: el chat se repinta desde disco y los
# ids no deben repetirse entre arranques.
_id_counter = itertools.count(int(time.time() * 1000))

# Verbo en pasado y color del punto por herramienta, igual que `_print_tool_call`:
# verde escritura, azul lectura, celeste edición, rosa shell.
_ACCIONES = {
    "write_file": ("Escribió", "#22c55e"),
    "append_file": ("Añadió a", "#22c55e"),
    "edit_file_patch": ("Editó", "#38bdf8"),
    "apply_patch": ("Parcheó", "#38bdf8"),
    "read_file": ("Leyó", "#818cf8"),
    "list_directory": ("Exploró", "#eab308"),
    "execute_command": ("Ejecutó", "#f472b6"),
    "grep": ("Buscó", "#38bdf8"),
    "glob": ("Buscó archivos", "#38bdf8"),
    "create_workspace": ("Creó la carpeta", "#22d3ee"),
    "skill": ("Cargó la habilidad", "#22c55e"),
    "webfetch": ("Descargó", "#818cf8"),
    "websearch": ("Buscó en la web", "#38bdf8"),
    "compile_html_to_pdf": ("Compiló a PDF", "#22c55e"),
    "compile_json_to_docx": ("Compiló a Word", "#22c55e"),
    "compile_docx_to_pdf": ("Convirtió a PDF", "#22c55e"),
    "compile_json_to_xlsx": ("Compiló a Excel", "#22c55e"),
    "compile_yaml_to_pptx": ("Compiló a PowerPoint", "#22c55e"),
    "compile_json_to_project": ("Escribió el proyecto", "#22c55e"),
    "abrir_documento": ("Abrió el documento", "#38bdf8"),
    "editar_documento": ("Editó sin perder el diseño", "#22c55e"),
    "take_web_screenshot": ("Tomó captura web", "#38bdf8"),
    "inspect_web": ("Auditó web", "#38bdf8"),
    "generate_image": ("Generó imagen", "#c084fc"),
    "move_file": ("Movió", "#38bdf8"),
    "delete_file": ("Borró", "#fb923c"),
    "mcp_call": ("Llamó por MCP a", "#22d3ee"),
    "mcp_registrar_servidor": ("Registró el servidor MCP", "#22c55e"),
    "todo_write": ("Actualizó la lista de tareas", "#a78bfa"),
    "question": ("Preguntó", "#eab308"),
    "reportar": ("Reportó a Atlas", "#a78bfa"),
    "comando": ("Pidió el esquema de", "#38bdf8"),
}

# Gerundios de la línea de estado: no se derivan del participio de `_ACCIONES`.
_EN_CURSO = {
    "write_file": "Escribiendo",
    "append_file": "Añadiendo a",
    "edit_file_patch": "Editando",
    "apply_patch": "Parcheando",
    "read_file": "Leyendo",
    "list_directory": "Explorando",
    "execute_command": "Ejecutando",
    "grep": "Buscando",
    "glob": "Buscando archivos",
    "webfetch": "Descargando",
    "websearch": "Buscando en la web",
    "create_workspace": "Creando la carpeta",
    "skill": "Cargando la habilidad",
    "compile_html_to_pdf": "Compilando a PDF",
    "compile_json_to_docx": "Compilando a Word",
    "compile_docx_to_pdf": "Convirtiendo a PDF",
    "compile_json_to_xlsx": "Compilando a Excel",
    "compile_yaml_to_pptx": "Compilando a PowerPoint",
    "compile_json_to_project": "Escribiendo el proyecto",
    "abrir_documento": "Abriendo el documento",
    "editar_documento": "Editando el documento",
    "take_web_screenshot": "Tomando captura web",
    "inspect_web": "Auditando web",
    "generate_image": "Generando imagen",
    "move_file": "Moviendo",
    "delete_file": "Borrando",
    "mcp_call": "Llamando por MCP a",
    "mcp_registrar_servidor": "Registrando el servidor MCP",
    "todo_write": "Actualizando la lista de tareas",
    "question": "Preguntando",
    "reportar": "Reportando a Atlas",
    "comando": "Pidiendo el esquema de",
}


# Verbos que dependen de los argumentos, no solo del nombre.
# `skill` carga o descarga según `action`. Las tablas dan el caso por defecto.
def _variante(tc_name: str, tc_args, en_curso: bool = False):
    """Verbo alternativo según los argumentos, o None si vale el de la tabla."""
    if tc_name != "skill":
        return None
    try:
        from os_agent.tool_registry import ACCIONES_DE_DESCARGA
    except Exception:
        ACCIONES_DE_DESCARGA = frozenset({"unload", "descargar", "quitar", "soltar"})
    accion = str((tc_args or {}).get("action") or "load").strip().lower()
    if accion not in ACCIONES_DE_DESCARGA:
        return None
    return "Soltando la habilidad" if en_curso else ("Soltó la habilidad", "#fb923c")



def fichas_faltantes(nombres_registrados) -> list:
    """Herramientas del registro que este renderizador no sabe dibujar.

    Sin ficha en `_ACCIONES` la llamada no aparece en el chat. Complementa
    `verify_registry_sync` (os_agent/tool_schemas.py).
    """
    sin_ficha = []
    for nombre in sorted(nombres_registrados or []):
        if nombre in ("done",):          # control de flujo: no es una acción que pintar
            continue
        if nombre not in _ACCIONES:
            sin_ficha.append(f"'{nombre}' se ejecuta pero no tiene tarjeta en el chat (_ACCIONES)")
        elif nombre not in _EN_CURSO:
            sin_ficha.append(f"'{nombre}' no tiene verbo en presente para la línea de estado (_EN_CURSO)")
    return sin_ficha


def estado_en_curso(tc_name: str, tc_args: Dict[str, Any]) -> str:
    """Frase corta de lo que se hace ahora, con el mismo verbo y objetivo que la tarjeta.

    Cadena vacía si la herramienta no tiene forma legible; quien llama deja el estado como
    estaba.
    """
    verbo = _variante(tc_name, tc_args, en_curso=True) or _EN_CURSO.get(tc_name)
    if not verbo:
        return ""
    objetivo = _target_de(tc_name, tc_args or {})
    return f"{verbo} {objetivo}".strip() if objetivo else verbo


# Herramientas que no se pintan: tienen representación propia (la lista de
# tareas, vía `todo_store.py`) o son control de flujo.
_OMITIR = frozenset({"todo_write", "done", "question"})

_MAX_CUERPO = 4000

# `_FORMA_DE_RUTA` distingue un mapa ruta→contenido, o un `config.json` en `files`
# pasaría por lote. Si falla el import de tool_registry, hay reserva.
def _reglas_de_destino():
    try:
        from os_agent.tool_registry import CLAVES_DE_DESTINO, _FORMA_DE_RUTA
        return CLAVES_DE_DESTINO, _FORMA_DE_RUTA
    except Exception:
        return (("target", "target_file", "filepath", "file_path", "file", "path", "filename", "file_name",
                 "destination", "dest", "output", "output_path", "target_path"),
                re.compile(r'^[^\n\r<>|*?"{}]{1,255}\.[A-Za-z0-9]{1,8}$'))


def _entradas_de_lote(files: Any) -> list:
    """Lote de `write_file`/`append_file` como lista de `(destino, contenido)`; vacía
    si no es un lote.

    Acepta las mismas formas que os_agent/tool_registry.py. Nunca lanza.
    """
    _CLAVES_DESTINO, _FORMA_DE_RUTA = _reglas_de_destino()
    if isinstance(files, str):
        # El lote puede llegar serializado como texto JSON, que `_normalizar_lote` también acepta.
        try:
            import json as _json
            files = _json.loads(files.strip())
        except Exception:
            return []
    if isinstance(files, dict):
        if "content" in files or any(k in files for k in _CLAVES_DESTINO):
            files = [files]                       # un archivo suelto, sin envolver
        elif (files and all(isinstance(v, str) for v in files.values())
              and all(_FORMA_DE_RUTA.match(str(k)) for k in files)):
            return [(str(k), v) for k, v in files.items()]   # `{"a.py": "A"}`
        else:
            files = [files]
    if not isinstance(files, list):
        return []
    entradas = []
    for e in files:
        if not isinstance(e, dict):
            continue
        destino = next(
            (e[k].strip() for k in _CLAVES_DESTINO
             if isinstance(e.get(k), str) and e[k].strip()),
            "",
        )
        contenido = e.get("content")
        if not destino and contenido is None:
            # Sin destino ni contenido no es una entrada de lote, sino otra cosa que llegó por
            # `files`. Se descarta, igual que lo rechaza el lado que escribe.
            continue
        entradas.append((destino, contenido or ""))
    return entradas


def _target_de(tc_name: str, tc_args: Dict[str, Any]) -> str:
    if tc_name == "execute_command":
        cmd = str(tc_args.get("command", "")).strip()
        return cmd if len(cmd) <= 60 else cmd[:57] + "..."
    if tc_name == "grep":
        return f"'{tc_args.get('pattern', '')}'"
    if tc_name == "glob":
        return str(tc_args.get("pattern", ""))
    if tc_name == "webfetch":
        return str(tc_args.get("url", ""))
    if tc_name == "websearch":
        return f"'{tc_args.get('query', '')}'"
    # Un lote no trae `target`: nombra la primera ruta y cuenta el resto,
    # para caber en una línea.
    lote = _entradas_de_lote(tc_args.get("files"))
    if lote:
        primera = next((destino for destino, _ in lote if destino), "")
        return f"{primera} +{len(lote) - 1}" if len(lote) > 1 else primera
    if tc_name == "take_web_screenshot":
        out = tc_args.get("output_path") or tc_args.get("target")
        return str(out) if out else str(tc_args.get("url", ""))
    if tc_name == "inspect_web":
        return str(tc_args.get("url", ""))
    if tc_name == "move_file":
        origen = tc_args.get("source") or tc_args.get("target") or ""
        destino = tc_args.get("destination") or ""
        return f"{origen} a {destino}" if destino else str(origen)
    if tc_name == "mcp_call":
        return str(tc_args.get("herramienta", ""))
    if tc_name == "mcp_registrar_servidor":
        return str(tc_args.get("nombre", ""))
    if tc_name == "question":
        texto = str(tc_args.get("text", "")).strip()
        return texto if len(texto) <= 60 else texto[:57] + "..."
    if tc_name == "todo_write":
        tareas = tc_args.get("todos")
        return f"({len(tareas)})" if isinstance(tareas, list) else ""
    if tc_name == "generate_image":
        return str(tc_args.get("target") or tc_args.get("prompt", "")[:40])
    # Claves del objetivo, en orden; las de ruta van delante. `name` es la carpeta
    # de `create_workspace`.
    for clave in ("target", "filepath", "file_path", "file", "path", "name",
                  "docx_path", "xlsx_path", "pdf_path", "pptx_path", "html_path"):
        if tc_args.get(clave):
            return str(tc_args[clave])
    return ""


def _cuerpo_de(tc_name: str, tc_args: Dict[str, Any], tool_output: str) -> str:
    """Contenido a revelar al expandir: la entrada de la acción y su resultado."""
    partes = []
    if tc_name in ("write_file", "append_file"):
        # Un lote no trae `content`, sino varios archivos: cada uno va precedido de su
        # ruta para saber dónde empieza y dónde acaba.
        lote = _entradas_de_lote(tc_args.get("files"))
        if lote:
            partes.extend(
                f"── {destino or '?'} ──\n{contenido}"
                for destino, contenido in lote
            )
        else:
            partes.append(str(tc_args.get("content", "")))
    elif tc_name == "edit_file_patch":
        pares = pares_de_edicion(tc_args)
        for i, (buscar, poner) in enumerate(pares, 1):
            cual = f" ({i} de {len(pares)})" if len(pares) > 1 else ""
            partes.append(f"BUSCAR{cual}:\n{buscar}\n\nREEMPLAZAR POR:\n{poner}")
        if not pares:
            partes.append("(sin texto que buscar)")
    elif tc_name == "apply_patch":
        partes.append(str(tc_args.get("patch", "")))
    elif tc_name == "execute_command":
        partes.append(f"$ {tc_args.get('command', '')}")
    elif tc_name in ("compile_json_to_docx", "compile_json_to_xlsx"):
        partes.append(f"Origen: {tc_args.get('json_path', '')}\nDestino: {tc_args.get('docx_path') or tc_args.get('xlsx_path', '')}")
    elif tc_name == "compile_html_to_pdf":
        partes.append(f"Origen: {tc_args.get('html_path', '')}\nDestino: {tc_args.get('pdf_path', '')}")
    elif tc_name == "compile_docx_to_pdf":
        partes.append(f"Origen: {tc_args.get('docx_path', '')}\nDestino: {tc_args.get('pdf_path', '')}")
    elif tc_name == "compile_yaml_to_pptx":
        partes.append(f"Origen: {tc_args.get('yaml_path', '')}\nDestino: {tc_args.get('pptx_path', '')}")
    elif tc_name == "compile_json_to_project":
        partes.append(f"Origen: {tc_args.get('json_path', '')}\nCarpeta: {tc_args.get('destino', '')}")
    elif tc_name == "abrir_documento":
        partes.append(f"Documento: {tc_args.get('ruta', '')}"
                      + (f"\nPáginas: {tc_args.get('paginas')}" if tc_args.get("paginas") else ""))
    elif tc_name == "editar_documento":
        cambios = tc_args.get("cambios")
        if not isinstance(cambios, str):
            try:
                cambios = json.dumps(cambios, ensure_ascii=False, indent=1)
            except Exception:
                cambios = str(cambios)
        partes.append(f"Original: {tc_args.get('ruta', '')}\nVersión nueva: "
                      f"{tc_args.get('salida') or '(siguiente _vN)'}\nCambios:\n{cambios}")
    elif tc_name == "take_web_screenshot":
        url = tc_args.get("url", "")
        dest = tc_args.get("output_path") or tc_args.get("target", "")
        sel = tc_args.get("selector")
        clic = tc_args.get("click_target")
        partes.append(f"URL: {url}\nDestino: {dest}" + (f"\nSelector: {sel}" if sel else "") + (f"\nClic: {clic}" if clic else ""))
    elif tc_name == "inspect_web":
        url = tc_args.get("url", "")
        goal = tc_args.get("goal", "")
        partes.append(f"URL: {url}\nObjetivo: {goal}")
    elif tc_name == "generate_image":
        prompt = tc_args.get("prompt", "")
        dest = tc_args.get("target") or tc_args.get("output_path", "")
        partes.append(f"Prompt: {prompt}\nDestino: {dest}")

    salida = (tool_output or "").strip()
    if salida:
        partes.append(f"--- resultado ---\n{salida}")

    cuerpo = "\n\n".join(p for p in partes if p and p.strip())
    # El tope se aplica por archivo: con un tope fijo, un lote recortado
    # esconda parte del código escrito.
    lote = _entradas_de_lote(tc_args.get("files"))
    tope = _MAX_CUERPO * max(1, len(lote)) if lote else _MAX_CUERPO
    if len(cuerpo) > tope:
        cuerpo = cuerpo[:tope] + "\n... (recortado)"
    return cuerpo


# Sin fondo ni borde, igual que el bloque de pensamiento (`thinking_view.py`).
# El cuerpo usa fuente monoespaciada porque contiene código.
_ESTILO_CONTENEDOR = "margin:3px 0;font-family:sans-serif;font-size:12px;"

_ESTILO_SUMMARY = (
    "cursor:pointer;outline:none;user-select:none;display:inline-flex;"
    "align-items:center;gap:7px;list-style:none;font-weight:500;"
    "color:var(--text-sub);opacity:.72;"
)

_ESTILO_CUERPO = (
    "margin:6px 0 4px 2px;padding-left:11px;border-left:2px solid var(--pane-border);"
    "color:var(--text-sub);opacity:.85;line-height:1.5;font-size:11.5px;white-space:pre-wrap;"
    "max-height:320px;overflow-y:auto;font-family:'Cascadia Code',Consolas,monospace;"
)


def _render_block(block_id: str, etiqueta: str, cuerpo: str, color: str, extra_html: str = "") -> str:
    """HTML del bloque desplegable, común a todos los agentes; solo cambian el verbo,
    el color y el contenido.
    """
    extra = f'<div style="margin-top:8px;">{extra_html}</div>' if extra_html else ""
    return f"""<details id="{block_id}" style="{_ESTILO_CONTENEDOR}">
    <summary style="{_ESTILO_SUMMARY}">
        <span style="width:6px;height:6px;border-radius:50%;background:{color};flex-shrink:0;"></span>
        <span>{html.escape(etiqueta)}</span>
    </summary>
    <div style="{_ESTILO_CUERPO}">{html.escape(cuerpo)}{extra}</div>
</details>""".strip()


def render_tool_call_html(
    tc_name: str,
    tc_args: Dict[str, Any],
    tool_output: str = "",
    failed: bool = False,
) -> str:
    """Bloque desplegable de una llamada a herramienta de os_agent. Cadena vacía si no aplica."""
    accion = _variante(tc_name, tc_args) or _ACCIONES.get(tc_name)
    if accion is None:
        return ""

    verbo, color_base = accion
    color = "#ef4444" if failed else color_base
    target = _target_de(tc_name, tc_args)
    etiqueta = f"{verbo} {target}" if target else verbo

    cuerpo = _cuerpo_de(tc_name, tc_args, tool_output)
    if not cuerpo:
        return ""

    extra_html = ""
    if tc_name == "take_web_screenshot" and not failed:
        dest = tc_args.get("output_path") or tc_args.get("target") or "captura.png"
        img_url = f"/api/media/preview?path={html.escape(str(dest))}"
        # La ruta va como literal JS (json.dumps) y luego escapada. Solo `html.escape` no
        # basta: dentro de `onclick` una comilla cerraría la cadena JS.
        extra_html = f'<img src="{img_url}" alt="{html.escape(str(dest))}" style="display:block; width:100%; max-height:360px; object-fit:contain; border-radius:8px; border:1px solid rgba(255,255,255,0.12); background:rgba(0,0,0,0.5); cursor:pointer;" onclick="window.atlasAbrirVisorModal && window.atlasAbrirVisorModal(this.src, {html.escape(json.dumps(str(dest)))})" onerror="this.style.display=\'none\';" loading="lazy" />'

    return _render_block(f"tc{next(_id_counter)}", etiqueta, cuerpo, color, extra_html)


def emit_tool_call(
    gui,
    tc_name: str,
    tc_args: Dict[str, Any],
    tool_output: str = "",
    failed: bool = False,
) -> bool:
    """Envía el bloque a la GUI; devuelve True si se emitió algo.

    Nunca propaga excepciones: un fallo al pintar no debe tumbar el turno.
    """
    if not gui or tc_name in _OMITIR:
        return False
    try:
        bloque = render_tool_call_html(tc_name, tc_args, tool_output, failed)
        if not bloque:
            return False
        gui.append_chat_signal.emit("system_tool_call", bloque)
        return True
    except Exception:
        return False


# Streaming en vivo: el contenido de `write_file`/`append_file` se muestra mientras
# se genera (`appendThinkingChunk`). Ver `core/streaming_content.py`.

# Solo las que escriben código nuevo: `edit_file_patch` y `apply_patch` no entran,
# su contenido es un patrón de búsqueda.
HERRAMIENTAS_STREAMEABLES = frozenset({"write_file", "append_file"})

# Muestran una imagen mientras corren. Su línea se abre antes de ejecutarlas, como
# las de streaming; si no, quedaría debajo de la imagen.
HERRAMIENTAS_CON_IMAGEN = frozenset({"generate_image", "take_web_screenshot", "inspect_web",
                                     "abrir_documento", "editar_documento",
                                     "compile_html_to_pdf", "compile_json_to_docx", "compile_docx_to_pdf",
                                     "compile_json_to_xlsx", "compile_yaml_to_pptx",
                                     "execute_command"})


def pares_de_edicion(tc_args: dict) -> list:
    """Devuelve los pares (buscar, poner) de un `edit_file_patch`, sueltos o en `edits`
    (lista, objeto o texto JSON). Es la fuente única para la consola y la tarjeta del chat.
    """
    import json as _json
    args = tc_args or {}
    pares = []
    edits = args.get("edits")
    if isinstance(edits, str):
        try:
            edits = _json.loads(edits)
        except Exception:
            edits = None
    if isinstance(edits, dict):
        edits = [edits]
    for e in edits if isinstance(edits, list) else []:
        if isinstance(e, dict):
            pares.append((str(e.get("find_content") or ""), str(e.get("replace_content") or "")))
    if str(args.get("find_content") or "").strip():
        pares.append((str(args.get("find_content")), str(args.get("replace_content") or "")))
    return pares


def render_tool_call_placeholder_html(block_id: str, etiqueta: str, color: str) -> str:
    """Bloque vacío y en vivo para los fragmentos de `emit_tool_call_chunk`.

    Sus ids siguen `thinking_view.render_thinking_placeholder_html` para que
    `appendThinkingChunk` los reutilice.
    """
    return f"""<details id="{block_id}" data-live-thinking="1" style="{_ESTILO_CONTENEDOR}">
    <summary style="{_ESTILO_SUMMARY}">
        <span id="{block_id}-dot" style="width:6px;height:6px;border-radius:50%;background:{color};
                    flex-shrink:0;animation:pulseDot 1.2s ease-in-out infinite;"></span>
        <span id="{block_id}-label">{html.escape(etiqueta)}</span>
        <span id="{block_id}-meta" style="opacity:.7;font-weight:400;font-size:11px;"></span>
    </summary>
    <div id="{block_id}-body" style="{_ESTILO_CUERPO}"></div>
</details>""".strip()


def emit_tool_call_start(gui, tc_name: str, tc_args: Dict[str, Any]) -> Optional[str]:
    """Abre un bloque en vivo para una herramienta que transmite contenido o muestra
    una imagen. Devuelve el `block_id`, o `None` si no hay GUI o no lo necesita.

    Nunca propaga excepciones.
    """
    if not gui or (tc_name not in HERRAMIENTAS_STREAMEABLES and tc_name not in HERRAMIENTAS_CON_IMAGEN):
        return None
    accion = _variante(tc_name, tc_args) or _ACCIONES.get(tc_name)
    if accion is None:
        return None
    try:
        verbo_en_curso = _variante(tc_name, tc_args, en_curso=True) or _EN_CURSO.get(tc_name, accion[0])
        target = _target_de(tc_name, tc_args or {})
        etiqueta = f"{verbo_en_curso} {target}" if target else verbo_en_curso
        block_id = f"tc{next(_id_counter)}"
        gui.append_chat_signal.emit(
            "system_tool_call",
            render_tool_call_placeholder_html(block_id, etiqueta, accion[1]),
        )
        return block_id
    except Exception:
        return None


def emit_tool_call_target(gui, block_id: Optional[str], tc_name: str, target: str) -> None:
    """Pone la ruta en la etiqueta del bloque en vivo. Puede llamarse varias veces: en
    un lote, cada archivo se anuncia al llegar su `target`.
    """
    if not gui or not block_id or not target:
        return
    verbo_en_curso = _EN_CURSO.get(tc_name)
    if not verbo_en_curso:
        return
    try:
        import json as _json
        etiqueta = f"{verbo_en_curso} {target}"
        gui.run_js_signal.emit(
            f"updateToolCallLabel({_json.dumps(block_id)}, {_json.dumps(etiqueta)});"
        )
    except Exception:
        pass


def emit_tool_call_chunk(gui, block_id: Optional[str], chunk: str) -> None:
    """Añade un fragmento al bloque abierto por `emit_tool_call_start`; hace
    auto-scroll si el bloque sigue abierto.
    """
    if not gui or not block_id or not chunk:
        return
    try:
        import json as _json
        gui.run_js_signal.emit(
            f"appendThinkingChunk({_json.dumps(block_id)}, {_json.dumps(chunk)});"
        )
    except Exception:
        pass


def emit_tool_call_finish(
    gui,
    block_id: Optional[str],
    tc_name: str,
    tc_args: Dict[str, Any],
    tool_output: str,
    failed: bool = False,
    hubo_streaming: bool = False,
) -> None:
    """Cierra el bloque en vivo: verbo a pasado, color rojo si falló y resultado debajo.

    Si `hubo_streaming` es True, el contenido no se reenvía: ya está en el DOM y no
    debe cruzar el puente Python↔JS.
    """
    if not gui or not block_id:
        return
    accion = _variante(tc_name, tc_args) or _ACCIONES.get(tc_name)
    if accion is None:
        return
    try:
        verbo, color_base = accion
        color = "#ef4444" if failed else color_base
        target = _target_de(tc_name, tc_args or {})
        etiqueta_final = f"{verbo} {target}" if target else verbo

        # Sin streaming, el contenido se calcula aquí como entrada de `_cuerpo_de`
        # (sin resultado).
        contenido_si_no_hubo_streaming = "" if hubo_streaming else _cuerpo_de(tc_name, tc_args or {}, "")

        salida = (tool_output or "").strip()
        resultado = f"--- resultado ---\n{salida}" if salida else ""

        import json as _json
        gui.run_js_signal.emit(
            f"finishToolCallBlock({_json.dumps(block_id)}, {_json.dumps(etiqueta_final)}, "
            f"{_json.dumps(color)}, {_json.dumps(contenido_si_no_hubo_streaming)}, "
            f"{_json.dumps(resultado)});"
        )
    except Exception:
        return
    # Guarda la ficha cerrada en el historial; sin ella, al recargar saldría en blanco.
    # La GUI de escritorio no tiene `actualizar_bloque_herramienta`.
    guardar = getattr(gui, "actualizar_bloque_herramienta", None)
    if guardar:
        try:
            cuerpo = _cuerpo_de(tc_name, tc_args or {}, tool_output)
            guardar(block_id, _render_block(block_id, etiqueta_final, cuerpo, color))
        except Exception:
            pass


# `navigate` y `fast_search` reportan `action_name` (CLICK, TYPE, WEB_SEARCH...) y
# `tool_data` (`target`, `value`, `query`).

_ACCIONES_WEB = {
    "NAVIGATE": ("Navegó a", "#22c55e"),
    "WEB_SEARCH": ("Buscó", "#38bdf8"),
    "CLICK": ("Hizo clic en", "#f472b6"),
    "TYPE": ("Escribió en", "#f472b6"),
    "SCROLL": ("Hizo scroll", "#eab308"),
    "SCRAPE": ("Extrajo contenido de", "#818cf8"),
    "CRAWL": ("Rastreó", "#818cf8"),
    "MAP": ("Mapeó", "#818cf8"),
    "BATCH_SCRAPE": ("Extrajo contenido de varias páginas", "#818cf8"),
    "DOM_EXTRACT": ("Analizó la página", "#eab308"),
    "SCREENSHOT": ("Tomó una captura de pantalla", "#eab308"),
    "EXECUTE_WEB_ACTION": ("Ejecutó una acción en la página", "#f472b6"),
}

# `DONE` es control de flujo, como `done` en os_agent. `HUMAN_INTERVENTION` y
# `HANDOFF_TO_BOSS` son señales internas entre sub-agentes: no se muestran.
_OMITIR_WEB = frozenset({"DONE", "HUMAN_INTERVENTION", "HANDOFF_TO_BOSS"})


def _target_web_de(action_name: str, tool_data: Dict[str, Any]) -> str:
    if action_name == "TYPE":
        valor = str(tool_data.get("value") or "").strip()
        target = str(tool_data.get("target") or "").strip()
        preview = valor if len(valor) <= 40 else valor[:37] + "..."
        cuenta = f'"{preview}"' if preview else ""
        return f"{cuenta} (elemento {target})" if cuenta and target else (cuenta or (f"el elemento {target}" if target else ""))
    if action_name == "CLICK":
        target = str(tool_data.get("target") or "").strip()
        return f"el elemento {target}" if target else ""
    if action_name == "WEB_SEARCH":
        query = str(tool_data.get("value") or tool_data.get("query") or "").strip()
        return f"'{query}'" if query else ""
    if action_name in ("NAVIGATE", "SCRAPE", "CRAWL", "MAP"):
        return str(tool_data.get("value") or tool_data.get("query") or tool_data.get("target") or "").strip()
    return ""


def render_web_action_html(
    action_name: str,
    tool_data: Dict[str, Any],
    result: str = "",
    failed: bool = False,
) -> str:
    """Bloque desplegable de una acción de `navigate`/`fast_search`. Cadena vacía si no aplica."""
    clave = (action_name or "").upper()
    accion = _ACCIONES_WEB.get(clave)
    if accion is None:
        return ""

    verbo, color_base = accion
    color = "#ef4444" if failed else color_base
    target = _target_web_de(clave, tool_data or {})
    etiqueta = f"{verbo} {target}" if target else verbo

    cuerpo = (result or "").strip()
    if len(cuerpo) > _MAX_CUERPO:
        cuerpo = cuerpo[:_MAX_CUERPO] + "\n... (recortado)"
    if not cuerpo:
        return ""

    return _render_block(f"tc{next(_id_counter)}", etiqueta, cuerpo, color)


# Color de cada línea del escritorio según su tipo de acción, asignado por
# `_tipo_de_accion`. Los fallos van en rojo, sea cual sea el tipo.
_COLORES_DEL_ESCRITORIO = {
    "mirar": "#818cf8",         # índigo, como leer: mirar sus ventanas, una captura, esperar
    "ventana": "#22d3ee",  # cian: abrir programas o enlaces, cambiar o cerrar ventanas
    "pulsar": "#38bdf8",        # celeste: pulsar, elegir, una tecla, desplazar
    "escribir": "#22c55e",      # verde, como escribir un fichero
    "office": "#f59e0b",        # ámbar: Word, Excel o PowerPoint por dentro
    "arrastrar": "#c084fc",     # violeta: arrastrar, soltar un fichero
    "fisico": "#fb923c",        # naranja: con su ratón y su teclado de verdad
}

_ESTILO_FRASE = (
    "margin:6px 0 4px 2px;padding-left:11px;border-left:2px solid var(--pane-border);"
    "color:var(--text-main);opacity:.86;line-height:1.5;font-size:12px;white-space:pre-wrap;"
)

_ESTILO_DETALLE = "margin:2px 0 4px 13px;font-size:11px;"

_ESTILO_SUMMARY_DETALLE = (
    "cursor:pointer;outline:none;user-select:none;display:inline-flex;align-items:center;gap:5px;"
    "list-style:none;color:var(--text-sub);opacity:.6;"
)


def _render_bloque_del_escritorio(block_id: str, etiqueta: str, frase: str, detalle: str, color: str) -> str:
    """Línea de una acción del escritorio: en llano, lo que hizo; dentro, lo que iba
    a hacer (`frase`) y el texto devuelto al modelo, plegado como «Detalle técnico».
    """
    frase_html = f'<div style="{_ESTILO_FRASE}">{html.escape(frase)}</div>' if frase else ""
    return f"""<details id="{block_id}" style="{_ESTILO_CONTENEDOR}">
    <summary style="{_ESTILO_SUMMARY}">
        <span style="width:6px;height:6px;border-radius:50%;background:{color};flex-shrink:0;"></span>
        <span>{html.escape(etiqueta)}</span>
    </summary>
    {frase_html}
    <details style="{_ESTILO_DETALLE}">
        <summary style="{_ESTILO_SUMMARY_DETALLE}">Detalle técnico</summary>
        <div style="{_ESTILO_CUERPO}">{html.escape(detalle)}</div>
    </details>
</details>""".strip()


def emit_desktop_action(gui, etiqueta: str, resultado: str = "", failed: bool = False, tipo: str = "",
                        frase: str = "") -> bool:
    """Emite la tarjeta de una acción del escritorio. Devuelve True si se emitió;
    nunca propaga excepciones.

    Con `tipo` toma el color de la acción; el `resultado` va plegado. Los fallos
    van en rojo.
    """
    if not gui or not (etiqueta or "").strip():
        return False
    try:
        cuerpo = (resultado or "").strip() or etiqueta
        if len(cuerpo) > _MAX_CUERPO:
            cuerpo = cuerpo[:_MAX_CUERPO] + "\n... (recortado)"
        color = "#ef4444" if failed else _COLORES_DEL_ESCRITORIO.get(str(tipo or ""), "#818cf8")
        frase = " ".join(str(frase or "").split())
        if tipo or frase:
            bloque = _render_bloque_del_escritorio(f"tc{next(_id_counter)}", etiqueta.strip(), frase, cuerpo, color)
        else:
            bloque = _render_block(f"tc{next(_id_counter)}", etiqueta.strip(), cuerpo, color)
        gui.append_chat_signal.emit("system_tool_call", bloque)
        return True
    except Exception:
        return False


# Veredicto del revisor de diseño en la tarjeta de la misión. `zona` va de 0 a
# 1000 sobre la imagen (en %). Los estilos están en `web/panel.html`.
_COLOR_DE_LA_GRAVEDAD = {"alta": "#ef4444", "media": "#f59e0b", "baja": "#94a3b8"}


def _recuadro(n: int, zona, gravedad: str) -> str:
    """Un recuadro numerado sobre la foto, en % de su ancho y de su alto ("" si la zona no vale)."""
    try:
        x, y, w, h = (max(0.0, min(1000.0, float(v))) for v in list(zona)[:4])
    except (TypeError, ValueError):
        return ""
    w, h = min(w, 1000.0 - x), min(h, 1000.0 - y)
    if w <= 0 or h <= 0:
        return ""
    color = _COLOR_DE_LA_GRAVEDAD.get(gravedad, "#f59e0b")
    return (f'<span class="rd-zona" style="left:{x / 10:.1f}%;top:{y / 10:.1f}%;width:{w / 10:.1f}%;height:{h / 10:.1f}%;'
            f'border-color:{color};"><b style="background:{color};">{n}</b></span>')


def render_revision_de_diseno(que: str, vuelta: int, obliga: bool, resumen: str = "", problemas: Optional[list] = None,
                              imagenes: Optional[list] = None, block_id: str = "", principal: int = 1) -> str:
    """Revisión de diseño en HTML. `problemas`: [{donde, que, arreglo, gravedad,
    imagen (desde 1), zona}]; `imagenes` en el orden del revisor.
    `principal` sale siempre; la 1, solo si un problema la señala.
    """
    problemas = [p for p in (problemas or []) if isinstance(p, dict)]
    imagenes = list(imagenes or [])
    cuantos = sum(1 for p in problemas if p.get("gravedad") in ("alta", "media"))
    if obliga:
        veredicto = f"{cuantos} {'cosa' if cuantos == 1 else 'cosas'} que arreglar"
    else:
        veredicto = "está bien" + (f" ({len(problemas)} {'detalle' if len(problemas) == 1 else 'detalles'} menor"
                                   f"{'' if len(problemas) == 1 else 'es'})" if problemas else "")
    etiqueta = f"Revisión de diseño · {que} · vuelta {vuelta}: {veredicto}"
    color = "#f59e0b" if obliga else "#22c55e"
    fotos = []
    for k, src in enumerate(imagenes, 1):
        cajas = "".join(_recuadro(n, p.get("zona"), str(p.get("gravedad") or ""))
                        for n, p in enumerate(problemas, 1) if p.get("zona") and int(p.get("imagen") or 1) == k)
        if src and (cajas or k == principal):
            alt = "Antes de los arreglos" if k < principal else f"Foto {k} que miró el revisor"
            fotos.append(f'<div class="rd-lienzo"><img src="{html.escape(src, quote=True)}" alt="{alt}" '
                         f'title="{alt}" loading="lazy">{cajas}</div>')
    lista = "".join(
        f'<li class="rd-{html.escape(str(p.get("gravedad") or "media"))}"><b>{html.escape(str(p.get("donde") or ""))}</b>'
        f'{": " if p.get("donde") else ""}{html.escape(str(p.get("que") or ""))}'
        + (f' → {html.escape(str(p.get("arreglo")))}' if p.get("arreglo") else "")
        + f' <span class="rd-gravedad">{html.escape(str(p.get("gravedad") or "media"))}</span></li>'
        for p in problemas)
    return (f'<details id="{block_id or "tc" + str(next(_id_counter))}" class="revision-diseno" '
            f'style="{_ESTILO_CONTENEDOR}"{" open" if obliga else ""}>'
            f'<summary style="{_ESTILO_SUMMARY}"><span style="width:6px;height:6px;border-radius:50%;background:{color};'
            f'flex-shrink:0;"></span><span>{html.escape(etiqueta)}</span></summary>'
            f'<div class="rd-cuerpo">'
            + (f'<div class="rd-resumen">{html.escape(resumen)}</div>' if resumen else "")
            + (f'<div class="rd-fotos">{"".join(fotos)}</div>' if fotos else "")
            + (f'<ol class="rd-lista">{lista}</ol>' if lista else "")
            + '</div></details>')


def emit_revision_de_diseno(gui, que: str, vuelta: int, obliga: bool, resumen: str = "",
                            problemas: Optional[list] = None, imagenes: Optional[list] = None, principal: int = 1) -> bool:
    """Emite la revisión de diseño en el chat, dentro de la tarjeta de la misión si la
    GUI es la suya. Devuelve True si salió. Nunca propaga excepciones.
    """
    if not gui:
        return False
    try:
        gui.append_chat_signal.emit("system_tool_call",
                                    render_revision_de_diseno(que, vuelta, obliga, resumen, problemas, imagenes,
                                                              principal=principal))
        return True
    except Exception:
        return False


_ESTADO_A_STATUS = {
    "PENDIENTE": "pending",
    "ACTUAL": "in_progress",
    "COMPLETADO": "completed",
}


def emit_plan_progress(gui, plan_data: Optional[list]) -> bool:
    """Vuelca el plan de `navigate`/`fast_search` en la tarjeta de `todo_write`.
    Traduce `paso`, `descripcion` y `estado` a `content`, `status` y `active_form`.

    Nunca propaga excepciones.
    """
    if not gui or not plan_data:
        return False
    try:
        pasos_signal = getattr(gui, "update_task_steps_signal", None)
        if pasos_signal is None:
            return False
        normalizados = [
            {
                "content": str(p.get("descripcion", "")).strip(),
                "status": _ESTADO_A_STATUS.get(p.get("estado"), "pending"),
                "active_form": str(p.get("descripcion", "")).strip(),
            }
            for p in plan_data
            if isinstance(p, dict) and str(p.get("descripcion", "")).strip()
        ]
        if not normalizados:
            return False
        # El plan va a la tarjeta de la tarea de fondo en curso (`tarea_actual`), no a
        # una tarea fija: con dos misiones a la vez, cada una tiene su plan.
        from core.tareas import tarea_actual
        pasos_signal.emit(normalizados, tarea_actual.get())
        return True
    except Exception:
        return False


def emit_web_action(
    gui,
    action_name: str,
    tool_data: Dict[str, Any],
    result: str = "",
    failed: bool = False,
) -> bool:
    """Envía a la GUI el bloque de una acción web; devuelve True si emitió algo.

    Nunca propaga excepciones, igual que `emit_tool_call`.
    """
    if not gui or (action_name or "").upper() in _OMITIR_WEB:
        return False
    try:
        bloque = render_web_action_html(action_name, tool_data, result, failed)
        if not bloque:
            return False
        gui.append_chat_signal.emit("system_tool_call", bloque)
        return True
    except Exception:
        return False
