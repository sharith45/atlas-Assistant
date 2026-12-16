"""Comandos de búsqueda web, registrados en el action_registry."""
import logging
from typing import Any, Awaitable, Callable
from core.registry import action_registry

logger = logging.getLogger("AtlasSearch")


async def _run_search_action(controller: Any, action_label: str, call: Callable[[], Awaitable[str]]) -> str:
    """Ejecuta `call()` con la guardia compartida: `controller.search` inicializado y errores
    capturados. Los handlers validan sus argumentos antes de llamar aquí.
    """
    if not hasattr(controller, "search") or controller.search is None:
        return "❌ Error: El módulo de búsqueda (controller.search) no está inicializado."
    try:
        return await call()
    except Exception as e:
        logger.error(f"Error en {action_label}: {e}")
        return f"❌ Error realizando {action_label}: {e}"


@action_registry.register("WEB_SEARCH")
async def web_search(controller: Any, action: dict, task_context: str = "") -> str:
    """Búsqueda web rápida por API, sin navegador visible. Solo en el modo de búsqueda rápida
    (`activate_web_search_mode`), no en la navegación gráfica.
    """
    target = str(action.get("target", "")).strip()
    value = str(action.get("value", "")).strip()

    # Priorizar 'value'. Si target no es un número, puede ser el query.
    if value:
        query = value
    elif target and not target.isdigit():
        query = target
    else:
        query = task_context

    if not query:
        return "❌ Error: Debes proporcionar una consulta (query) para buscar."

    has_plan = getattr(controller, "has_active_plan", False)
    gui = getattr(controller, "gui", None)
    return await _run_search_action(
        controller, "búsqueda web",
        lambda: controller.search.web_search_api(query, has_plan=has_plan, gui=gui)
    )


@action_registry.register("SCRAPE")
async def web_scrape(controller: Any, action: dict, task_context: str = "") -> str:
    """
    Extrae y limpia el contenido de cualquier URL (Web, YouTube, PDF, Word, Excel) a Markdown.
    """
    url = action.get("url") or action.get("value") or action.get("target")
    if not url:
        return "❌ Error: Debes proporcionar una URL para hacer Scrape."

    only_main_content = action.get("only_main_content", True)
    if isinstance(only_main_content, str):
        only_main_content = only_main_content.lower() != "false"

    return await _run_search_action(
        controller, "Scrape",
        lambda: controller.search.scrape_api(url, only_main_content=only_main_content)
    )


@action_registry.register("CRAWL")
async def web_crawl(controller: Any, action: dict, task_context: str = "") -> str:
    """
    Rastrea todas las URLs de un sitio de forma asíncrona.
    """
    url = action.get("url") or action.get("value") or action.get("target")
    if not url:
        return "❌ Error: Debes proporcionar una URL base para iniciar el Crawl."

    limit = action.get("limit", 5)
    try:
        limit = int(limit)
    except (ValueError, TypeError):
        limit = 5

    only_main_content = action.get("only_main_content", True)
    if isinstance(only_main_content, str):
        only_main_content = only_main_content.lower() != "false"

    return await _run_search_action(
        controller, "Crawl",
        lambda: controller.search.crawl_api(url, limit=limit, only_main_content=only_main_content)
    )


@action_registry.register("MAP")
async def web_map(controller: Any, action: dict, task_context: str = "") -> str:
    """Descubre los enlaces del dominio principal."""
    url = action.get("url") or action.get("value") or action.get("target")
    if not url:
        return "❌ Error: Debes proporcionar una URL para el Mapa."

    search = action.get("search") or action.get("query") or None

    return await _run_search_action(
        controller, "Map",
        lambda: controller.search.map_api(url, search=search)
    )


@action_registry.register("BATCH_SCRAPE")
async def web_batch_scrape(controller: Any, action: dict, task_context: str = "") -> str:
    """
    Raspa múltiples URLs separadas por comas en lote simultáneamente.
    """
    urls = action.get("urls") or action.get("value") or action.get("target")
    if not urls:
        return "❌ Error: Debes proporcionar URLs separadas por comas para Batch Scrape."

    only_main_content = action.get("only_main_content", True)
    if isinstance(only_main_content, str):
        only_main_content = only_main_content.lower() != "false"

    return await _run_search_action(
        controller, "Batch Scrape",
        lambda: controller.search.batch_scrape_api(urls, only_main_content=only_main_content)
    )
