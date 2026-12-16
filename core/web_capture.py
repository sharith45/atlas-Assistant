"""Captura de páginas web en segundo plano, en modo headless, sin abrir ventanas."""

import os
import asyncio
from typing import Optional, Dict, Any
from playwright.async_api import async_playwright
from rich.console import Console

console = Console()


async def capturar_pantalla_silenciosa(
    url: str,
    output_path: str = "captura_seccion.png",
    selector: Optional[str] = None,
    click_target: Optional[str] = None,
    wait_seconds: float = 1.5,
    ancho: int = 1440,
    alto: int = 900,
    full_page: bool = True,
    auto_login_admin: bool = True,
) -> Dict[str, Any]:
    """Captura headless de una URL o de una sección (selector CSS).

    Devuelve {"exito", "ruta", "kb", "titulo", "error"}. Sin selector captura la página
    entera, o el viewport si `full_page=False`.
    """
    if not url.startswith(("http://", "https://", "file://")):
        url = f"http://{url}"

    os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled"
                ]
            )
            page = await browser.new_page(
                viewport={"width": ancho, "height": alto},
                # Con `device_scale_factor=2` el texto sale nítido; la copia para el modelo se
                # reduce aparte (`_encoger_para_el_modelo`).
                device_scale_factor=2,
                locale="es-ES"
            )

            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=20000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=4000)
                except Exception:
                    pass
            except Exception as e_goto:
                # Si la navegación inicial falla, no se reintenta el goto: se continúa con lo
                # cargado.
                console.print(f"[yellow]⚠️ Aviso de navegación: {e_goto}[/yellow]")

            # Manejo automático de login si la página lo requiere
            if auto_login_admin:
                try:
                    login_overlay = await page.query_selector("#overlay-login:not(.hidden)")
                    if login_overlay:
                        btn_admin = await page.query_selector("button[onclick*=\"accesoRapidoRol('admin'\"]")
                        if btn_admin:
                            await btn_admin.click()
                            await page.wait_for_timeout(800)
                except Exception:
                    pass

            if click_target:
                try:
                    elem_click = await page.query_selector(click_target)
                    if elem_click:
                        await elem_click.click(timeout=4000)
                        await page.wait_for_timeout(max(400, int(wait_seconds * 1000)))
                    else:
                        console.print(f"[yellow]⚠️ Advertencia: click_target '{click_target}' no encontrado en la página.[/yellow]")
                except Exception as e_click:
                    console.print(f"[yellow]⚠️ Aviso: No se pudo hacer clic en '{click_target}' (continuando captura): {e_click}[/yellow]")
            else:
                if wait_seconds > 0:
                    await page.wait_for_timeout(int(wait_seconds * 1000))

            try:
                titulo = await page.title()
            except Exception:
                titulo = "Sin título"

            # La captura se delega en ScreenshotWatchdog, sin duplicar su lógica.
            from browser.watchdogs.screenshot_watchdog import ScreenshotWatchdog
            watchdog = ScreenshotWatchdog()
            screenshot_bytes = await watchdog.take_screenshot(
                page=page,
                full_page=full_page,
                with_som=False,
                selector=selector,
                path=output_path
            )

            caracteres_texto = 0
            try:
                caracteres_texto = await page.evaluate("() => document.body ? document.body.innerText.trim().length : 0")
            except Exception:
                pass

            pantalla_en_blanco = (caracteres_texto < 10)

            await browser.close()

            tam_kb = 0.0
            if os.path.exists(output_path):
                tam_kb = round(os.path.getsize(output_path) / 1024, 1)

            return {
                "exito": True,
                "ruta": output_path,
                "kb": tam_kb,
                "titulo": titulo,
                "caracteres_texto": caracteres_texto,
                "alerta_pantalla_blanca": pantalla_en_blanco,
                "selector_usado": selector,
                "click_ejecutado": click_target,
                "error": None
            }

    except Exception as e:
        return {
            "exito": False,
            "ruta": output_path,
            "kb": 0.0,
            "titulo": "",
            "caracteres_texto": 0,
            "alerta_pantalla_blanca": True,
            "selector_usado": selector,
            "click_ejecutado": click_target,
            "error": str(e)
        }


def capturar_pantalla_sync(
    url: str,
    output_path: str = "captura_seccion.png",
    selector: Optional[str] = None,
    click_target: Optional[str] = None,
    wait_seconds: float = 1.5,
    full_page: bool = True
) -> Dict[str, Any]:
    """Envoltura síncrona para scripts directos."""
    return asyncio.run(capturar_pantalla_silenciosa(
        url=url,
        output_path=output_path,
        selector=selector,
        click_target=click_target,
        wait_seconds=wait_seconds,
        full_page=full_page
    ))
