"""Compresión del contexto y del historial en todos los modos, según el límite de cada modelo."""

import json
import logging
from rich.console import Console
from rich.panel import Panel

console = Console()
logger = logging.getLogger("UniversalCompactor")

class UniversalHistoryCompactor:
    """Gestiona la compresión de contexto e historial en todos los modos de Atlas."""
    def __init__(self, api=None):
        self.api = api

    def get_model_limit(self, model_name: str, role: str = None) -> int:
        """Devuelve el límite de tokens del modelo, según el registro central y los overrides de
        configuración.

        Sin `role`, usa el rol del cliente con el que se construyó el compactor.
        """
        if role is None and self.api is not None:
            role = getattr(self.api, "role", None)
        try:
            from core.config import get_nvidia_max_context
            return get_nvidia_max_context(model_name, role=role)
        except Exception as e:
            # Único respaldo: la ventana de core/models.py. No se adivina por el nombre del modelo;
            # si el registro falla, no se inventa un número.
            logger.warning(f"[Compactor] Error al resolver el límite de contexto desde config: {e}")
            from core.models import get_model_context_window
            return get_model_context_window(model_name)

    # Fracción del contexto del rol a partir de la cual se compacta (97 %).
    # Es el mismo porcentaje que muestra el círculo de contexto del panel.
    UMBRAL_COMPACTACION = 0.97

    def umbral_compactacion(self, model_name: str = None, role: str = None, limit: int = 0) -> int:
        """Tokens a partir de los que se compacta: el 97 % del contexto del rol, sin pasar de
        `get_usable_limit`.

        En ventana compartida el 97 % puede superar el físico; se corta en el físico para no
        fallar la petición.
        """
        active_model = model_name or (self.api.model if self.api else None)
        if active_model:
            contexto = self.get_model_limit(active_model, role=role)
            fisico = self.get_usable_limit(active_model, role=role)
            if contexto > 0 and fisico > 0:
                return min(int(self.UMBRAL_COMPACTACION * contexto), fisico)
        if limit > 0:
            return min(int(self.UMBRAL_COMPACTACION * limit), max(5000, limit - 10000))
        return 0

    def is_context_overflow(self, total_tokens: int, limit: int = 0, model_name: str = None) -> bool:
        """Ha llegado el contexto al umbral de compactacion (97 % del contexto del rol)?"""
        umbral = self.umbral_compactacion(model_name, limit=limit)
        return umbral > 0 and total_tokens >= umbral

    def get_usable_limit(self, model_name: str, output_token_max: int = None, role: str = None) -> int:
        """Límite utilizable: contexto menos la reserva para la respuesta.

        Con `input_limit`: input - reserved. Si no: context - max_output_tokens. Reserved por
        defecto: min(20k, max_output_tokens).
        """
        try:
            from core.models import get_model_config
            cfg = get_model_config(model_name)
        except Exception:
            cfg = None

        # El techo de partida es el contexto efectivo configurado, no la ventana cruda del modelo.
        context = self.get_model_limit(model_name, role=role)

        if context <= 0:
            return 0

        if cfg:
            from core.models import max_output_tokens
            max_out = max_output_tokens(cfg, output_token_max)
        else:
            max_out = output_token_max if output_token_max is not None else 4096

        # La salida se deriva de la ventana completa y puede superar el techo efectivo, dejando el
        # límite en cero: se reserva como mucho la mitad.
        max_out = min(max_out, max(512, context // 2))

        # Reserva de compaction.reserved en opencode.json.
        from core.config import get_opencode_compaction_reserved
        reserved_config = get_opencode_compaction_reserved()

        compaction_buffer = 20000
        if reserved_config is not None:
            reserved = reserved_config
        else:
            reserved = min(compaction_buffer, max_out)

        input_limit = getattr(cfg, "input_limit", None) if cfg else None
        if input_limit is not None and input_limit > 0:
            # Con límite de entrada, entrada y salida van por separado: el buffer va sobre la
            # entrada. El techo efectivo manda si es menor.
            return max(0, min(input_limit, context) - reserved)
        else:
            # Contexto compartido: hay que reservar sitio para la respuesta. Con `reserved`
            # configurado se respeta, sin bajar de max_out; si no, se reserva max_out.
            if reserved_config is not None:
                return max(0, context - max(reserved, max_out))
            return max(0, context - max_out)

    def get_tool_output_limits(self) -> tuple:
        """Devuelve (max_lines, max_bytes) de opencode.json, o (2000, 50000) por defecto.

        Lee el fichero encontrado al arrancar (`core.config.get_opencode_json`).
        """
        try:
            from core.config import get_opencode_json
            tool_cfg = get_opencode_json().get("tool_output") or {}
            if isinstance(tool_cfg, dict):
                return tool_cfg.get("max_lines", 2000), tool_cfg.get("max_bytes", 50000)
        except Exception:
            pass
        return 2000, 50000

    def truncate_tool_output(self, text: str, max_lines: int = None, max_bytes: int = None, workspace_dir: str = None) -> str:
        """Recorta la salida si supera max_lines o max_bytes, guardando el contenido completo en un
        archivo.
        """
        if not text:
            return text

        if max_lines is None or max_bytes is None:
            config_lines, config_bytes = self.get_tool_output_limits()
            if max_lines is None:
                max_lines = config_lines
            if max_bytes is None:
                max_bytes = config_bytes

        lines = text.splitlines()
        total_bytes = len(text.encode("utf-8", errors="ignore"))

        if len(lines) <= max_lines and total_bytes <= max_bytes:
            return text

        import uuid
        import os
        base_dir = workspace_dir or os.getcwd()
        scratch_dir = os.path.join(base_dir, "scratch")
        if not os.path.exists(scratch_dir):
            try:
                os.makedirs(scratch_dir)
            except Exception:
                scratch_dir = base_dir

        filename = f"truncated_output_{uuid.uuid4().hex[:8]}.txt"
        filepath = os.path.join(scratch_dir, filename)

        try:
            with open(filepath, "w", encoding="utf-8", errors="ignore") as f:
                f.write(text)
            try:
                relative_path = os.path.relpath(filepath, base_dir)
            except Exception:
                relative_path = filepath
            guardado_msg = f"La salida completa quedó guardada en: {relative_path}"
        except Exception as e:
            relative_path = filepath
            guardado_msg = f"No se pudo guardar la salida completa en disco: {e}"

        n = len(lines)

        # Si el exceso es de bytes, las líneas se escalan en la misma proporción. Hay un
        # mínimo de 20 líneas para no quedarse con una vista inútil.
        keep = max_lines
        if total_bytes > max_bytes:
            effective_lines = max(20, int(n * max_bytes / total_bytes))
            keep = min(max_lines, effective_lines)
        keep = max(1, min(keep, n))

        # Reserva sitio para el cartel: el resultado final debe caber en max_bytes, no solo
        # la vista previa.
        banner_reserve = 600
        budget = max(1000, max_bytes - banner_reserve)

        def _cortar(cuantas: int):
            mitad = cuantas // 2
            # Si cabeza y cola se solaparían (pocas líneas), se devuelve un
            # único tramo desde el inicio. Nunca la misma línea dos veces.
            if mitad == 0 or mitad * 2 >= n:
                return lines[:cuantas], []
            return lines[:mitad], lines[-mitad:]

        def _peso(tramo) -> int:
            return len("\n".join(tramo).encode("utf-8", errors="ignore"))

        head, tail = _cortar(keep)
        # Si las líneas son enormes, no basta reducirlas: lo resuelve el corte duro.
        for _ in range(4):
            peso = _peso(head) + _peso(tail)
            if peso <= budget or keep <= 2:
                break
            keep = max(2, int(keep * budget / peso))
            head, tail = _cortar(keep)

        preview_start = "\n".join(head)
        preview_end = "\n".join(tail)

        # Corte duro por bytes para líneas que por sí solas superan el
        # presupuesto (JSON de una línea, base64, volcados sin saltos).
        peso_total = _peso(head) + _peso(tail)
        if peso_total > budget:
            if preview_end:
                preview_start = preview_start.encode("utf-8", errors="ignore")[: budget // 2].decode("utf-8", errors="ignore")
                preview_end = preview_end.encode("utf-8", errors="ignore")[-(budget // 2):].decode("utf-8", errors="ignore")
            else:
                preview_start = preview_start.encode("utf-8", errors="ignore")[:budget].decode("utf-8", errors="ignore")

        removed_lines = max(0, n - len(head) - len(tail))
        removed_bytes = max(
            0,
            total_bytes
            - len(preview_start.encode("utf-8", errors="ignore"))
            - len(preview_end.encode("utf-8", errors="ignore")),
        )

        # El cartel nombra las herramientas disponibles: `grep` sobre el archivo guardado
        # y `read_file` con rango de líneas.
        banner = (
            f"\n\n... [SALIDA RECORTADA: {removed_lines} líneas / {removed_bytes} bytes ocultos] ...\n\n"
        )
        cola = f"{preview_end}\n\n" if preview_end else ""
        return (
            f"{preview_start}"
            f"{banner}"
            f"{cola}"
            f"La herramienta terminó bien pero su salida era demasiado larga. {guardado_msg}\n"
            f"Búscala con grep(pattern=\"...\", path=\"{relative_path}\") "
            f"o lee un tramo con read_file(target=\"{relative_path}\", start_line=1, end_line=200)."
        )

    def estimar_tokens(self, history: list) -> int:
        """Estimación gruesa de tokens de mensajes estilo OpenAI, sin llamar al modelo. Usa
        `core.config.estimate_tokens`.

        Nunca lanza: ante algo raro devuelve 0.
        """
        try:
            from core.config import estimate_tokens
            return estimate_tokens(history)
        except Exception:
            return 0

    # Umbral en caracteres para podar el argumento de una llamada vieja. El contenido de los
    # ficheros ya está en disco; rutas y comandos no se tocan.
    _MAX_CHARS_ARGUMENTO = 1200

    def _podar_argumentos(self, msg: dict) -> tuple:
        """Devuelve (copia del mensaje, bytes liberados) con los argumentos largos recortados.

        El JSON de `arguments` queda válido. No toca `id` ni `name`, que casan cada llamada con
        su salida.
        """
        llamadas, ahorro, tocado = [], 0, False
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") if isinstance(tc, dict) else None
            crudo = fn.get("arguments") if isinstance(fn, dict) else None
            if not isinstance(crudo, str) or len(crudo) <= self._MAX_CHARS_ARGUMENTO:
                llamadas.append(tc)
                continue
            try:
                args = json.loads(crudo)
            except Exception:
                llamadas.append(tc)
                continue
            if not isinstance(args, dict):
                llamadas.append(tc)
                continue
            cambio = False
            for clave, valor in list(args.items()):
                if isinstance(valor, str) and len(valor) > self._MAX_CHARS_ARGUMENTO:
                    args[clave] = (valor[:200] + "… [%d caracteres podados de esta llamada "
                                   "antigua; lo que escribió está en disco: léelo si lo "
                                   "necesitas]" % len(valor))
                    cambio = True
            if not cambio:
                llamadas.append(tc)
                continue
            nuevo_crudo = json.dumps(args, ensure_ascii=False)
            ahorro += (len(crudo.encode("utf-8", errors="ignore"))
                       - len(nuevo_crudo.encode("utf-8", errors="ignore")))
            fn2 = dict(fn)
            fn2["arguments"] = nuevo_crudo
            tc2 = dict(tc)
            tc2["function"] = fn2
            llamadas.append(tc2)
            tocado = True
        if not tocado:
            return msg, 0
        copia = dict(msg)
        copia["tool_calls"] = llamadas
        return copia, max(0, ahorro)

    def podar_salidas_antiguas(self, history: list, conservar_ultimos: int = 3, max_chars_digest: int = 400) -> tuple:
        """Sustituye salidas de herramienta viejas por una línea de resumen. Devuelve
        (historial_nuevo, bytes_liberados).

        No muta la entrada y conserva `tool_call_id` y `name`.
        """
        if not history:
            return list(history or []), 0

        # Índice del assistant que abre la ventana a conservar: todo lo que hay desde ahí
        # hasta el final se deja tal cual.
        limite = len(history)
        if conservar_ultimos > 0:
            vistos = 0
            for idx in range(len(history) - 1, -1, -1):
                msg = history[idx]
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    vistos += 1
                    if vistos >= conservar_ultimos:
                        limite = idx
                        break
            if vistos < conservar_ultimos:
                # Hay menos turnos que los que se piden conservar: nada que podar.
                return list(history), 0

        nuevo = []
        liberados = 0
        for idx, msg in enumerate(history):
            if idx >= limite or not isinstance(msg, dict):
                nuevo.append(msg)
                continue
            # Los argumentos de las llamadas también envejecen: el contenido de un `write_file`
            # antiguo ya está en disco.
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                copia, ahorro = self._podar_argumentos(msg)
                nuevo.append(copia)
                liberados += ahorro
                continue
            if msg.get("role") != "tool":
                nuevo.append(msg)
                continue
            content = msg.get("content")
            if not isinstance(content, str) or len(content) <= max_chars_digest:
                nuevo.append(msg)
                continue
            limpio = content.strip()
            primera = limpio.splitlines()[0][:160] if limpio else ""
            digest = (
                f"{primera}… [salida de {len(content)} caracteres podada; "
                f"si la necesitas, repite la herramienta]"
            )
            copia = dict(msg)
            copia["content"] = digest
            nuevo.append(copia)
            liberados += len(content.encode("utf-8", errors="ignore")) - len(digest.encode("utf-8", errors="ignore"))
        return nuevo, max(0, liberados)

    # Resumen en trozos de `_TROZO` caracteres, como mucho `_MAX_TROZOS`; lo más viejo que no quepa
    # se descarta con aviso.
    _TROZO = 24000
    _MAX_TROZOS = 8
    _TURNOS_LITERALES = 2

    def _trocear(self, piezas: list) -> tuple:
        """Parte `piezas` en trozos de `_TROZO` caracteres; devuelve (trozos,
        se_descarto_lo_antiguo).
        """
        chunk_size = self._TROZO
        max_chunks = self._MAX_TROZOS
        chunks = []
        actual = ""
        for pieza in piezas:
            if actual and len(actual) + len(pieza) > chunk_size:
                chunks.append(actual)
                actual = ""
            # Un mensaje que por sí solo supera el trozo se parte por caracteres.
            while len(pieza) > chunk_size:
                if actual:
                    chunks.append(actual)
                    actual = ""
                chunks.append(pieza[:chunk_size])
                pieza = pieza[chunk_size:]
            actual += pieza
        if actual:
            chunks.append(actual)

        descartado_antiguo = False
        if len(chunks) > max_chunks:
            # Conserva lo reciente que quepa en `max_chunks`; el resumen avisa del recorte.
            texto = "".join(chunks)[-(max_chunks * chunk_size):]
            chunks = [texto[i:i + chunk_size] for i in range(0, len(texto), chunk_size)]
            descartado_antiguo = True
        return chunks, descartado_antiguo

    async def _resumir_trozos(self, api, chunks: list, descartado_antiguo: bool, system_instructions: str,
                              encabezado: str, context_type: str) -> tuple:
        """Resume cada trozo en orden y funde los parciales en uno.

        Devuelve (resumen, avisos): resumen es None si no se resumió ningún trozo; con parciales
        a medias, `avisos` lo indica.
        """
        async def _pedir_resumen(texto_usuario: str):
            prompt = [
                {"role": "system", "content": system_instructions},
                {"role": "user", "content": texto_usuario},
            ]
            try:
                res = await api.chat_completion(prompt, parse_json=False, temperature=0.1, disable_thinking=True)
            except Exception as e:
                res = {"success": False, "error": str(e)}
            if isinstance(res, dict) and res.get("success") and res.get("data"):
                return str(res["data"]).strip()
            logger.warning(f"[Compactor] Falló un trozo de la compactación: {res.get('error') if isinstance(res, dict) else res}")
            return None

        parciales = []
        fallidos = 0
        for i, chunk in enumerate(chunks, 1):
            etiqueta = f"parte {i} de {len(chunks)}" if len(chunks) > 1 else "completo"
            resumen = await _pedir_resumen(
                f"{encabezado} ({context_type}, {etiqueta}):\n{chunk}"
            )
            if resumen:
                parciales.append(resumen)
            else:
                fallidos += 1

        if not parciales:
            return None, ""

        if len(parciales) > 1:
            unidos = "\n\n".join(f"--- Parte {i} ---\n{p}" for i, p in enumerate(parciales, 1))
            fusion = await _pedir_resumen(
                f"Los siguientes son resúmenes parciales, en orden cronológico, de un mismo historial ({context_type}). "
                f"Únelos en UN solo resumen coherente, sin repetir información y conservando la cronología, "
                f"los archivos tocados y el estado final de la tarea:\n{unidos}"
            )
            summary_content = fusion if fusion else unidos
        else:
            summary_content = parciales[0]

        avisos = ""
        if descartado_antiguo:
            avisos += "Aviso: los turnos más antiguos se descartaron por superar el tamaño máximo compactable.\n"
        if fallidos:
            avisos += f"Aviso: {fallidos} tramo(s) del historial no pudieron resumirse y se omitieron.\n"
        return summary_content, avisos

    async def compact_message_list(self, history: list, task: str, model_name: str, api_override=None, context_type: str = "OS_DEVELOPER") -> list:
        """Compacta una lista de mensajes estilo OpenAI (dicts con role/content/tool_calls) usando el LLM."""
        api = api_override or self.api
        if not api:
            logger.warning("[Compactor] No se pudo compactar la lista de mensajes porque no hay cliente API configurado.")
            return history

        if len(history) <= 4:
            return history

        system_prompt = history[0]
        mission = history[1]

        # Se calculan unos 4 mensajes por turno.
        tail_turns = self._TURNOS_LITERALES
        tail_msg_count = tail_turns * 4

        header = [system_prompt, mission]
        if len(history) <= tail_msg_count + 2:
            return history

        # La cola no empieza en un resultado de herramienta: sin su `tool_calls` padre el backend
        # lo rechaza todo. Se retrocede al mensaje que abre el turno.
        start = len(history) - tail_msg_count
        while start > 2 and isinstance(history[start], dict) and history[start].get("role") == "tool":
            start -= 1
        tail = history[start:]
        middle = history[2:start]

        if not middle:
            return history

        piezas = []
        for msg in middle:
            role = msg.get("role", "user").upper()
            content = msg.get("content") or ""
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, default=str)
            if not content and msg.get("tool_calls"):
                content = f"Llamada a herramientas: {json.dumps(msg.get('tool_calls'))}"
            piezas.append(f"[{role}]: {content}\n")

        # Resume el historial completo en trozos, cortando en límites de mensaje si se puede.
        # Resumir solo el principio perdería lo ya hecho.
        chunks, descartado_antiguo = self._trocear(piezas)

        system_instructions = (
            "Eres un asistente de inteligencia artificial encargado de compactar el historial de conversación para ahorrar espacio de contexto. "
            "Resume de forma concisa y estructurada la conversación y las acciones realizadas hasta el momento en español. "
            "Detalla claramente qué acciones se completaron con éxito, qué archivos se modificaron o páginas se visitaron y cuál es el estado actual de la tarea. "
            "Mantén el resumen lo más corto y directo posible, omitiendo detalles innecesarios de código o errores intermedios ya resueltos."
        )

        console.print(Panel(
            f"[bold purple]🔄 [Atlas Compactor] Compactando memoria de contexto...[/bold purple]\n"
            f"[dim]Tipo de contexto: {context_type} | Mensajes intermedios: {len(middle)} | Trozos: {len(chunks)}[/dim]",
            border_style="purple",
            title="[bold purple]⚙️ COMPACTADOR UNIVERSAL[/bold purple]"
        ))

        summary_content, avisos = await self._resumir_trozos(
            api, chunks, descartado_antiguo, system_instructions, "Historial intermedio a resumir", context_type)
        if summary_content is None:
            # Solo si NO se pudo producir ningún resumen se devuelve el historial
            # original; con parciales a medias igual se compacta.
            console.print("[bold red]❌ [Atlas Compactor] Falló la compactación del historial.[/bold red]")
            return history

        compacted_msg = {
            "role": "system",
            "content": (
                f"=== COMPACTACIÓN DE CONTEXTO ({context_type}) ===\n"
                f"La conversación intermedia ha sido resumida para liberar memoria del modelo:\n"
                f"{avisos}{summary_content}\n================================="
            )
        }
        new_history = header + [compacted_msg] + tail
        console.print("[green]✅ [Atlas Compactor] Compactación completada exitosamente.[/green]")
        return new_history

    async def compact_plain_text_history(self, raw_history: str, api_override=None, context_type: str = "CONVERSATIONAL") -> str:
        """Compacta una cadena de texto plano de historial estructurado en turnos usando el LLM."""
        api = api_override or self.api
        if not api:
            logger.warning("[Compactor] No se pudo compactar el historial de texto porque no hay cliente API configurado.")
            return raw_history

        if not raw_history or len(raw_history) < 2000:
            return raw_history

        # Igual que `compact_message_list`. Los últimos turnos van literales tras la línea de
        # cierre, para quedar bajo `largo_tras_reescribir` (core/memory.py).
        corte = self._inicio_de_la_cola(raw_history)
        resumido, cola = raw_history[:corte], raw_history[corte:]
        chunks, descartado_antiguo = self._trocear(resumido.splitlines(keepends=True))

        system_instructions = (
            "Eres un asistente de IA encargado de compactar el historial de la conversación. "
            "Tu tarea es resumir en español el progreso acumulado en la sesión de manera sumamente clara, limpia y concisa. "
            "Debes mantener la cronología de eventos de forma muy corta. Elimina redundancias, listados de código excesivos y explicaciones largas. "
            "Conserva solo el progreso real de las tareas completadas."
        )

        console.print(Panel(
            f"[bold purple]🔄 [Atlas Compactor] Compactando historial conversacional de texto plano...[/bold purple]\n"
            f"[dim]Tipo de contexto: {context_type} | Trozos: {len(chunks)}[/dim]",
            border_style="purple",
            title="[bold purple]⚙️ COMPACTADOR UNIVERSAL[/bold purple]"
        ))

        summary_content, avisos = await self._resumir_trozos(
            api, chunks, descartado_antiguo, system_instructions,
            "Historial conversacional intermedio a resumir", context_type)
        if summary_content is not None:
            # La cabecera y la línea de cierre (exactamente 59 `=`) deben mantenerse:
            # `_RESUMEN_PREVIO` (core/obsidian_memory.py) las lee.
            compacted_text = (
                f"=== RESUMEN COMPACTO DE HISTORIAL PREVIO ({context_type}) ===\n"
                f"{avisos}{summary_content.strip()}\n"
                f"===========================================================\n"
                f"{cola}"
            )
            console.print("[green]✅ [Atlas Compactor] Compactación de texto plano completada exitosamente.[/green]")

            # Consolidación en la memoria de largo plazo (Obsidian).
            self.guardar_en_la_boveda(raw_history, context_type, api)
            return compacted_text
        else:
            console.print("[bold red]❌ [Atlas Compactor] Falló la compactación del historial en texto plano.[/bold red]")
            return raw_history

    def _inicio_de_la_cola(self, texto: str) -> int:
        """Índice donde empieza la cola literal: los últimos `_TURNOS_LITERALES` turnos, por sus
        cabeceras.

        Si no caben, deja solo el último. Sin cabeceras o sin sitio, corta en el último salto de
        línea.
        """
        from core.obsidian_memory import _CABECERA_DE_TURNO, _RESUMEN_PREVIO
        desde = max((m.end() for m in _RESUMEN_PREVIO.finditer(texto)), default=0)
        candidatos = [m.start() for m in _CABECERA_DE_TURNO.finditer(texto, desde)][-self._TURNOS_LITERALES:]
        if len(texto) > self._TROZO:
            # El salto no puede caer antes del fin del resumen previo: `_RESUMEN_PREVIO` solo
            # reconoce el primer bloque y el resto se tomaría por bitácora.
            salto = texto.find("\n", max(desde, len(texto) - self._TROZO))
            if salto >= 0:
                candidatos.append(salto + 1)
        for inicio in candidatos:
            if len(texto) - inicio <= self._TROZO and texto[:inicio].strip():
                return inicio
        return len(texto)

    def guardar_en_la_boveda(self, raw_history: str, context_type: str, api=None) -> None:
        """Guarda en raw/ de la bóveda el historial que se va a reescribir, entero.

        Lo llaman el compactador y `prune_history`. El nombre lleva nanosegundos: dos guardados
        en el mismo segundo no se pisan.
        """
        try:
            from core.obsidian_memory import ObsidianMemoryManager
            import os
            import time
            import datetime
            import asyncio

            obsidian_mgr = ObsidianMemoryManager(git_enabled=False)
            base = os.path.join(obsidian_mgr.raw_dir, "raw_consolidation")
            raw_path = f"{base}_{time.time_ns()}.txt"
            while os.path.exists(raw_path):
                raw_path = f"{base}_{time.time_ns()}.txt"

            with open(raw_path, "w", encoding="utf-8") as f:
                f.write(
                    f"--- CONSOLIDACIÓN DE HISTORIAL ({context_type}) ---\n"
                    f"Fecha: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                    f"{raw_history}"
                )

            # Lanza la ingesta automática en segundo plano. Sin cliente, el crudo se
            # queda en raw/ hasta la siguiente pasada del bucle.
            api = api or self.api
            if api:
                asyncio.create_task(obsidian_mgr.auto_ingest_raw_files(api))
        except Exception as e_mem:
            logger.warning(f"[Compactor] No se pudo consolidar el historial a Obsidian: {e_mem}")


if __name__ == "__main__":
    # Autocomprobación sin LLM: `python -m core.compactor` desde la raíz del proyecto; con `python
    # core/compactor.py` no se encuentra el paquete `core`.
    import tempfile

    compactor = UniversalHistoryCompactor()

    # Historial sintético con un tool final colgando del último assistant.
    historial = [
        {"role": "system", "content": "Eres Atlas."},
        {"role": "user", "content": "Misión de prueba."},
    ]
    for i in range(6):
        historial.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": f"call_{i}", "type": "function",
                            "function": {"name": "read_file", "arguments": "{}"}}],
        })
        historial.append({
            "role": "tool",
            "tool_call_id": f"call_{i}",
            "name": "read_file",
            "content": f"linea uno del tool {i}\n" + ("x" * 5000),
        })
    historial.append({
        "role": "tool",
        "tool_call_id": "call_5",
        "name": "read_file",
        "content": "salida final\n" + ("y" * 5000),
    })

    podado, liberados = compactor.podar_salidas_antiguas(historial, conservar_ultimos=3)
    assert len(podado) == len(historial), "la poda no puede cambiar la cantidad de mensajes"
    # Los últimos 3 assistants están en los índices 8, 10 y 12: todo desde 8 queda igual.
    for idx in range(8, len(historial)):
        assert podado[idx] is historial[idx], f"el mensaje {idx} debía conservarse verbatim"
    for idx in (3, 5, 7):
        assert podado[idx] is not historial[idx], f"el tool {idx} debía podarse"
        assert len(podado[idx]["content"]) < 400, f"el tool {idx} no se redujo"
        assert podado[idx]["content"].startswith(f"linea uno del tool {(idx - 3) // 2}")
        assert "podada" in podado[idx]["content"]
        assert podado[idx]["tool_call_id"] == historial[idx]["tool_call_id"]
        assert podado[idx]["name"] == historial[idx]["name"]
        assert len(historial[idx]["content"]) > 5000, "la lista de entrada no se debe mutar"
    for idx in (0, 1, 2, 4, 6):
        assert podado[idx] is historial[idx], f"el mensaje {idx} no era tool y no se debía tocar"
    assert liberados > 3 * 4500, f"bytes liberados sospechosos: {liberados}"
    print(f"[OK] podar_salidas_antiguas: 3 salidas podadas, {liberados} bytes liberados, últimos 3 turnos intactos")

    tokens = compactor.estimar_tokens(historial)
    assert isinstance(tokens, int) and tokens > 0, f"estimar_tokens devolvió {tokens!r}"
    assert compactor.estimar_tokens(None) == 0
    assert compactor.estimar_tokens([{"role": "user", "content": [{"type": "text", "text": "hola"}]}]) == 1
    print(f"[OK] estimar_tokens: {tokens} tokens estimados para el historial sintético")

    # 3 líneas de ~27 KB cada una: superan max_bytes sin superar max_lines.
    gigante = "\n".join(("A" * 27000, "B" * 27000, "C" * 27000))
    with tempfile.TemporaryDirectory() as tmp:
        recortado = compactor.truncate_tool_output(gigante, max_lines=2000, max_bytes=50000, workspace_dir=tmp)
    assert recortado != gigante, "debía recortarse"
    lineas_a = [l for l in recortado.split("\n") if l.startswith("A")]
    assert len(lineas_a) == 1, f"la primera línea aparece {len(lineas_a)} veces"
    assert recortado.startswith("A" * 1000), "la vista previa debía arrancar por la primera línea"
    assert "C" * 1000 in recortado, "la cola debía conservar parte de la última línea"
    assert len(recortado.encode("utf-8")) < 50000 + 1000, f"recorte demasiado grande: {len(recortado)} bytes"
    assert "SALIDA RECORTADA" in recortado and "grep(pattern=" in recortado and "read_file(target=" in recortado
    print(f"[OK] truncate_tool_output: 81 KB en 3 líneas -> {len(recortado.encode('utf-8'))} bytes, sin duplicar la cabeza")

    # Muchas líneas cortas: la cabeza y la cola no se solapan.
    muchas = "\n".join(f"linea {i}" for i in range(5000))
    with tempfile.TemporaryDirectory() as tmp:
        rec2 = compactor.truncate_tool_output(muchas, max_lines=2000, max_bytes=50000, workspace_dir=tmp)
    assert rec2.count("linea 0\n") == 1 and "linea 4999" in rec2
    print("[OK] truncate_tool_output: cabeza y cola sin solape en salidas de muchas líneas")

    print("Autocomprobación del compactador: todo en orden.")
