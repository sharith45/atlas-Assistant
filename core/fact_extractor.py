"""Extrae los hechos relevantes y los términos de búsqueda de un resultado mediante un LLM."""

import logging
from core.prompt_manager import PromptManager

logger = logging.getLogger("FactExtractor")


class FactExtractor:
    """Extracción de información y de términos de búsqueda mediante un LLM."""

    def __init__(self, api):
        self.api = api

    async def extraer_hechos_rapido(self, query_or_url: str, result_content: str) -> str:
        """Extrae los datos o hechos relevantes del resultado de una búsqueda o scrape."""
        prompt = [
            PromptManager.get_fact_extractor_prompt(),
            {"role": "user", "content": f"Consulta/URL: {query_or_url}\n\nContenido:\n{str(result_content)[:5000]}"}
        ]
        try:
            res = await self.api.chat_completion(prompt, parse_json=False, temperature=0.1, disable_thinking=True, agent_source=getattr(self.api, "role", None))
            if res["success"] and res.get("data"):
                val = str(res["data"]).strip()
                if "no relevante" not in val.lower():
                    return val
        except Exception as e:
            logger.warning(f"Error en extracción rápida de hechos: {e}")
        return "Datos extraídos de la búsqueda."
