"""Acumulador de tokens y contadores de uso de la sesión."""

class TokenTracker:
    """Acumulador de tokens a lo largo de toda la sesión."""
    def __init__(self):
        self.total_prompt = 0
        self.total_completion = 0
        self.total_tokens = 0
        self.total_cached = 0
        self.last_prompt = 0
        self.last_completion = 0
        # Prompt más grande de la sesión. `last_prompt` solo guarda la última llamada, que no es el
        # pico.
        self.pico_prompt = 0
        self.turns = 0
        self.files_written = 0
        self.commands_run = 0
        self.web_searches = 0
        # No suman a `files_written`: `done` pediría entregable en misiones de solo documentos.
        # El panel suma ambos en `NvidiaAPI.resumen_del_dia`.
        self.documents_written = 0

    def record_file_write(self):
        self.files_written += 1

    def record_document_write(self):
        self.documents_written += 1

    def record_command_run(self):
        self.commands_run += 1

    def record_web_search(self):
        self.web_searches += 1

    def add(self, usage):
        if not usage: return
        p_tokens = usage.get("prompt_tokens", 0)
        c_tokens = usage.get("completion_tokens", 0)
        self.last_prompt = p_tokens
        self.last_completion = c_tokens
        if p_tokens > self.pico_prompt:
            self.pico_prompt = p_tokens
        self.total_prompt     += p_tokens
        self.total_completion += c_tokens
        self.total_tokens     += usage.get("total_tokens", 0)
        self.total_cached     += usage.get("prompt_cache_hit_tokens", 0)
        self.turns += 1

    def get_stats(self):
        return {
            "last_prompt": self.last_prompt,
            "last_completion": self.last_completion,
            "pico_prompt": self.pico_prompt,
            "total_prompt": self.total_prompt,
            "total_completion": self.total_completion,
            "total_tokens": self.total_tokens,
            "total_cached": self.total_cached,
            "turns": self.turns,
            "files_written": self.files_written,
            "commands_run": self.commands_run,
            "web_searches": self.web_searches,
            "documents_written": self.documents_written,
        }
