"""Esperas del navegador: pausas fijas y espera a que aparezca un elemento o la página esté lista."""

import logging
import asyncio
from typing import Any, Optional
from core.registry import action_registry, resolve_frame_and_selector, extract_target_id

logger = logging.getLogger('AtlasCommands')


async def wait_seconds(controller: Any, seconds: float) -> str:
    """Pausa la ejecución el tiempo indicado en `seconds`, acotado entre 0.5 y 15.

    Devuelve un mensaje confirmando el tiempo esperado.
    """
    secs = min(max(float(seconds), 0.5), 15.0)
    await asyncio.sleep(secs)

    # Tras esperar se informa del estado de la página, para que el agente no
    # tenga que deducirlo de una captura.
    estado = ""
    try:
        from browser.commands.navigation import esperar_a_que_sirva, contar_como_cargo
        if controller.page and not controller.page.is_closed():
            estado = " " + contar_como_cargo(*await esperar_a_que_sirva(controller.page, controller=controller))
    except Exception as e:
        logger.debug(f"[WAIT] No se pudo medir el estado de la página: {e}")

    return f"✅ Esperado {secs:.1f} segundo(s).{estado}"


async def wait_for_element(controller: Any, target_id: Optional[str] = None, timeout: int = 8000) -> str:
    """Espera a que aparezca el elemento o a que el DOM esté listo, hasta `timeout` ms; devuelve un
    mensaje de confirmación o de timeout.
    """
    try:
        if target_id:
            # Espera en el marco del elemento: desde la página principal, un botón de un iframe
            # nunca aparece. Si ningún marco lo tiene, espera en la página.
            marco, selector = await resolve_frame_and_selector(controller, target_id)
            if marco is not None and not selector.startswith("ERROR_ID_NOT_FOUND"):
                await marco.wait_for_selector(selector, state="visible", timeout=timeout)
                return f"✅ Elemento [{target_id}] apareció en la página."
        
        await controller.page.wait_for_load_state("domcontentloaded", timeout=timeout)
        # `domcontentloaded` no basta: en una aplicación de una sola página llega con
        # el cuerpo vacío, así que no equivale a página lista.
        from browser.commands.navigation import esperar_a_que_sirva, contar_como_cargo
        return contar_como_cargo(*await esperar_a_que_sirva(controller.page, controller=controller))
    except Exception as e:
        logger.warning(f"Timeout esperando elemento {target_id}: {e}")
        return f"⚠️ Timeout esperando elemento: {e}"


@action_registry.register("WAIT")
async def _cmd_wait(controller: Any, action: dict, context: str) -> str:
    """Comando para esperar una cantidad fija de segundos."""
    try:
        seconds = float(action.get("seconds", 2.0))
    except (ValueError, TypeError):
        seconds = 2.0
    return await wait_seconds(controller, seconds)


@action_registry.register("WAIT_FOR")
async def _cmd_wait_for(controller: Any, action: dict, context: str) -> str:
    """Comando para esperar la aparición de un elemento en el DOM."""
    tid = extract_target_id(action)
    return await wait_for_element(controller, target_id=tid if tid else None)
