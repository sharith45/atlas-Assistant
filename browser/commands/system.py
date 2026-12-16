"""Comandos del navegador fuera de DOM, interacción y navegación: SCREENSHOT, READ_ARTICLE y
HUMAN_INTERVENTION.
"""
import logging
import base64
from typing import Any

from core.registry import action_registry

# Importa el módulo de búsqueda para que WEB_SEARCH se registre en
# action_registry al cargar el sistema.
import browser.search.commands  # noqa: F401

logger = logging.getLogger("AtlasCommands")


async def read_article(controller: Any) -> str:
    """Extrae el texto principal de la página en Markdown, sin elementos de la interfaz."""
    if not controller.page:
        return "❌ Error: No hay ninguna página activa."

    try:
        js_code = r"""
        () => {
            // Contenedores comunes para el cuerpo del artículo
            let container = document.querySelector('article, main, #mw-content-text, .mw-parser-output, #main-content, .main-content');
            if (!container) container = document.body;

            // Elementos a ignorar (ruido)
            const excludeSelectors = 'nav, footer, aside, .sidebar, .menu, .ad, .advertisement, script, style, .reflist, .navbox, .infobox';

            // Clonar para no alterar la página real
            const clone = container.cloneNode(true);
            clone.querySelectorAll(excludeSelectors).forEach(el => el.remove());

            const elements = clone.querySelectorAll('h1, h2, h3, h4, p, li');
            let result = [];
            let seenText = new Set();

            for (let el of elements) {
                let text = (el.innerText || el.textContent || '').trim();
                text = text.replace(/\s+/g, ' ');

                if (text.length < 15 && !el.tagName.startsWith('H')) continue;
                if (seenText.has(text)) continue;
                seenText.add(text);

                if (el.tagName.startsWith('H')) {
                    result.push('\n## ' + text);
                } else if (el.tagName === 'LI') {
                    result.push('- ' + text);
                } else {
                    result.push(text);
                }
            }
            return result.join('\n');
        }
        """
        content = await controller.page.evaluate(js_code)

        if not content or not content.strip():
            return "⚠️ No se encontró contenido principal claro para leer en esta página."

        # Truncar a un límite seguro de tokens (~20000 caracteres)
        max_length = 20000
        if len(content) > max_length:
            content = content[:max_length] + "\n\n...[El contenido continúa, pero ha sido truncado para no exceder la memoria]..."

        return f"CONTENIDO DEL ARTÍCULO:\n\n{content}\n"
    except Exception as e:
        logger.error(f"Error leyendo el artículo: {e}")
        return f"❌ Error leyendo el artículo: {e}"


@action_registry.register("READ_ARTICLE")
async def _cmd_read_article(controller: Any, action: dict, context: str) -> str:
    """Comando para leer el contenido principal de un artículo/página."""
    return await read_article(controller)


@action_registry.register("SCREENSHOT")
async def screenshot_command(controller: Any, action: dict, task_context: str = "") -> str:
    """Toma una captura de la vista actual y la deja en `controller.last_screenshot` (base64 PNG)
    para el siguiente turno del modelo multimodal.
    """
    if not controller.page:
        return "❌ Error: No hay página activa."
    try:
        from browser.watchdogs.screenshot_watchdog import ScreenshotWatchdog
        watchdog = next((w for w in controller.watchdogs if isinstance(w, ScreenshotWatchdog)), None)
        
        if watchdog:
            screenshot_bytes = await watchdog.take_screenshot()
        else:
            screenshot_bytes = await controller.page.screenshot(type="png")
            
        if screenshot_bytes:
            controller.last_screenshot = base64.b64encode(screenshot_bytes).decode("utf-8")

            # La captura solo orienta: solo el DOM sirve para actuar.
            # La URL va en el resultado para que un texto de la imagen no se tome por ID.
            url_actual = ""
            try:
                if controller.page and not controller.page.is_closed():
                    url_actual = f" Estás en: {controller.page.url}."
            except Exception:
                pass

            return (
                f"✅ Captura hecha: la verás en el turno siguiente.{url_actual}\n"
                f"⚠️ La foto es SOLO para orientarte -- ver si la página cargó, si hay un "
                f"cartel encima, dónde está cada cosa. NO se puede interactuar con lo que "
                f"ves en ella: los nombres y textos de la imagen NO son IDs.\n"
                f"Para tocar cualquier cosa usa los IDs numerados del DOM, que es el único "
                f"camino. Si lo que buscas no aparece en el DOM, no te lo inventes: haz "
                f"SCROLL, espera con WAIT, o pregunta con CONSULTAR."
            )
        else:
            return "❌ Error al tomar captura de pantalla."
    except Exception as e:
        logger.error(f"Error al tomar captura de pantalla: {e}")
        return f"❌ Error al tomar captura: {e}"


@action_registry.register("TODO")
async def todo_command(controller: Any, action: dict, task_context: str = "") -> str:
    """Da forma a la lista de pasos de la misión; el orquestador la guarda y la muestra
    (core/todo_store.py).
    """
    todos = action.get("todos") or []
    return f"[TODO]: {len(todos)} pasos"


@action_registry.register("CONSULTAR")
async def consultar_command(controller: Any, action: dict, task_context: str = "") -> str:
    """Marca una pregunta para Atlas; la resuelve el orquestador, que tiene el canal
    (core/consulta.py).
    """
    pregunta = action.get("pregunta") or action.get("value") or "Necesito ayuda para continuar."
    return f"[CONSULTAR]: {pregunta}"


@action_registry.register("HUMAN_INTERVENTION")
async def human_intervention_command(controller: Any, action: dict, task_context: str = "") -> str:
    """Pide intervención humana y pausa la ejecución autónoma (CAPTCHA, inicio de sesión u otra
    situación que no se resuelva sola).
    """
    reason = action.get("value") or "Intervención manual requerida"
    return f"✋ [HUMAN_INTERVENTION]: {reason}"
