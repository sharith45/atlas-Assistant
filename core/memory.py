"""Memoria e historial de la sesión de Atlas, con la última navegación guardada."""

import logging

logger = logging.getLogger("SessionMemory")

class SessionMemory:
    """Gestiona la memoria y el historial de la sesión de Atlas."""
    def __init__(self):
        # Historial en `_compact_history`; la propiedad `compact_history` cuenta reescrituras.
        self._compact_history = ""
        self.reescrituras = 0
        self.largo_tras_reescribir = 0
        self.chat_turn = 1
        self.history_str = ""
        self.turns_log = []
        self.session_summary_log = []
        self.step_results = {}
        self.fast_search_results = []
        # Memoria de la última navegación (objetivo, resultado, URL, pasos).
        # `reset_nav` no la borra: la misión siguiente la recibe como historial del turno 1.
        self.ultima_navegacion = None

    # Añadir es `+=`; solo `prune_history` reescribe el historial.
    # `consolidar_pendiente` mira el largo en que quedó para no perder lo añadido.
    @property
    def compact_history(self):
        return self._compact_history

    @compact_history.setter
    def compact_history(self, nuevo):
        viejo = self._compact_history
        self._compact_history = nuevo
        # Si `nuevo` empieza por `viejo`, es una adición y no una reescritura. Por eso
        # añadir debe dejar lo anterior intacto delante.
        if isinstance(nuevo, str) and isinstance(viejo, str) and nuevo.startswith(viejo):
            return
        self.reescrituras += 1
        self.largo_tras_reescribir = len(nuevo) if isinstance(nuevo, str) else 0

    def reset_nav(self):
        """Limpia el historial de la navegación actual."""
        self.history_str = ""
        self.turns_log = []
        self.session_summary_log = []
        self.step_results.clear()
        self.fast_search_results.clear()

    async def prune_history(self, api, current_prompt_tokens: int = 0, max_turns: int = 5, **kwargs):
        """Compacta el historial al 97 % del contexto del modelo, sin pasar del tope físico.

        Si `current_prompt_tokens` es 0, lo estima desde el historial. `max_turns` no se usa,
        pero la navegación lo pasa.
        """
        if not self.compact_history:
            return

        # Resolver modelo activo
        from core.config import get_nvidia_model, estimate_tokens
        # Un solo compactador para toda la poda del historial.
        from core.compactor import UniversalHistoryCompactor
        compactor = UniversalHistoryCompactor(api)
        model_name = getattr(api, "model", None) if api else None
        if not model_name:
            model_name = get_nvidia_model()

        # Obtener límite utilizable del modelo (contexto real menos espacio para output)
        try:
            usable_limit = compactor.get_usable_limit(model_name, role=getattr(api, "role", None))
        except Exception:
            from core.config import get_nvidia_max_context
            usable_limit = get_nvidia_max_context(model_name, role=getattr(api, "role", None))

        if usable_limit <= 0:
            return

        if not current_prompt_tokens:
            current_prompt_tokens = estimate_tokens(self.compact_history)

        # El umbral de compactación es el 97 % del contexto del modelo del rol,
        # sin superar el tope físico.
        try:
            umbral = compactor.umbral_compactacion(
                model_name, role=getattr(api, "role", None))
        except Exception:
            umbral = int(0.97 * usable_limit)
        if not umbral or current_prompt_tokens < umbral:
            return

        # Compactación por LLM. UniversalHistoryCompactor gestiona el log y el panel.
        if api:
            try:
                resumido = self.compact_history
                compacted_text = await compactor.compact_plain_text_history(
                    resumido, context_type="SESSION"
                )
                if compacted_text and compacted_text != resumido:
                    # Mientras el modelo resume, otro carril puede añadir al historial.
                    # Ese añadido se reaplica tras la reescritura y la consolidación.
                    ahora = self.compact_history
                    if not ahora.startswith(resumido):
                        # Alguien lo reescribió a la vez: esa reescritura manda.
                        return
                    self.compact_history = compacted_text
                    if len(ahora) > len(resumido):
                        self.compact_history += ahora[len(resumido):]
                    if api and hasattr(api, "reset_conversational_context_peak"):
                        api.reset_conversational_context_peak(estimate_tokens(self.compact_history))
                    return
            except Exception as e:
                logger.warning(f"[SessionMemory] La compactación falló; se recorta la primera mitad: {e}")

        # Si el LLM falla, corta la primera mitad del historial. Antes la guarda en
        # la bóveda: sin eso, un turno aún no enviado se perdería.
        try:
            compactor.guardar_en_la_boveda(self.compact_history, "SESSION")
        except Exception as e:
            logger.warning(f"[SessionMemory] No se pudo guardar en la bóveda lo que corta la poda: {e}")
        lines = self.compact_history.splitlines()
        mid = len(lines) // 2
        self.compact_history = (
            "...\n[Historial antiguo omitido para liberar contexto]\n"
            + "\n".join(lines[mid:])
        )
        if api and hasattr(api, "reset_conversational_context_peak"):
            api.reset_conversational_context_peak(estimate_tokens(self.compact_history))
