"""Toma capturas con Playwright, de página o de selector, esperando a que haya contenido."""

import asyncio
from typing import Optional
from rich.console import Console

console = Console()

# Lado máximo, en px, que Chrome puede pintar de una vez.
# Por encima, la captura sale recortada o en blanco.
_MAX_TEXTURA = 16384


class ScreenshotWatchdog:
    """Gestiona las capturas de pantalla."""
    
    def __init__(self, controller=None):
        self.controller = controller
        
    async def attach(self):
        console.print("[dim magenta][ScreenshotWatchdog] Initializing local Playwright watchdog for screenshots...[/dim magenta]")

    async def take_screenshot(
        self,
        page=None,
        full_page: bool = False,
        with_som: bool = True,
        selector: str = None,
        path: str = None,
        escala: float = 1.0
    ) -> Optional[bytes]:
        """Captura con Playwright: con etiquetas SoM o limpia, por selector o de página completa.

        Espera a que la página tenga contenido, para no salir en blanco.
        """
        import os
        import base64
        target_page = page or (getattr(self.controller, "page", None) if self.controller else None)
        if not target_page or target_page.is_closed():
            console.print("[bold red][ScreenshotWatchdog] ❌ No hay página activa para tomar captura[/bold red]")
            return None

        try:
            for _ in range(8):
                chars = await target_page.evaluate("() => document.body ? document.body.innerText.trim().length : 0")
                nodes = await target_page.evaluate("() => document.querySelectorAll('button, a, input, table, p, h1, h2, h3, .card, section, main, div').length")
                if chars > 15 or nodes > 6:
                    break
                await asyncio.sleep(0.25)

            chars = await target_page.evaluate("() => document.body ? document.body.innerText.trim().length : 0")
            if chars < 10:
                has_media = await target_page.evaluate("() => !!document.querySelector('canvas, svg, img')")
                if not has_media:
                    console.print(f"[bold red]⚠️ [ScreenshotWatchdog]: Pantalla en blanco detectada en {target_page.url}. Inyectando escudo...[/bold red]")
                    await target_page.evaluate("""() => {
                        if (document.getElementById('atlas-anti-blank-shield')) return;
                        const esc = document.createElement('div');
                        esc.id = 'atlas-anti-blank-shield';
                        esc.style.cssText = 'position:fixed;top:24px;left:24px;right:24px;z-index:999999;background:#0f172a;color:#f8fafc;padding:24px;border-radius:12px;font-family:-apple-system,BlinkMacSystemFont,sans-serif;box-shadow:0 25px 50px -12px rgba(0,0,0,0.5);border:2px solid #ef4444;';
                        esc.innerHTML = `
                            <div style="display:flex;align-items:center;gap:12px;margin-bottom:8px;">
                                <span style="font-size:24px;">⚠️</span>
                                <h2 style="color:#ef4444;margin:0;font-size:18px;font-weight:700;">Atlas Sentinel: Detección de Pantalla en Blanco</h2>
                            </div>
                            <p style="margin:0 0 8px 0;color:#cbd5e1;font-size:14px;line-height:1.5;">
                                El sistema detectó que la URL actual no renderizó contenido visual legible en el DOM.
                            </p>
                            <div style="background:#1e293b;padding:10px 14px;border-radius:8px;font-size:12px;color:#94a3b8;font-family:monospace;">
                                URL: ${window.location.href} | Caracteres de texto: ${document.body ? document.body.innerText.trim().length : 0}
                            </div>
                        `;
                        (document.body || document.documentElement).appendChild(esc);
                    }""")
                    await asyncio.sleep(0.2)
        except Exception:
            pass

        has_tags = False
        try:
            # Añade etiquetas Set-of-Mark (SoM) si se piden; por defecto, para la navegación
            # visual.
            if with_som and not selector:
                js_inject_tags = """
                () => {
                    const oldContainer = document.getElementById('atlas-som-tags-container');
                    if (oldContainer) oldContainer.remove();

                    const container = document.createElement('div');
                    container.id = 'atlas-som-tags-container';
                    container.style.position = 'absolute';
                    container.style.top = '0';
                    container.style.left = '0';
                    container.style.width = '100%';
                    container.style.height = '100%';
                    container.style.pointerEvents = 'none';
                    container.style.zIndex = '2147483647';
                    document.body.appendChild(container);

                    const elements = document.querySelectorAll('[data-atlas-id]');
                    elements.forEach(el => {
                        const idAttr = el.getAttribute('data-atlas-id');
                        const idNum = idAttr.replace('atlas-', '');
                        const rect = el.getBoundingClientRect();
                        
                        if (rect.width > 0 && rect.height > 0 && rect.top < window.innerHeight && rect.bottom > 0 && rect.left < window.innerWidth && rect.right > 0) {
                            const tag = document.createElement('div');
                            tag.className = 'atlas-som-tag';
                            tag.innerText = idNum;
                            tag.style.position = 'absolute';
                            tag.style.backgroundColor = 'rgba(10, 6, 21, 0.95)';
                            tag.style.border = '1.5px solid #00FFFF';
                            tag.style.color = '#FFFFFF';
                            tag.style.fontFamily = "'Outfit', 'Inter', 'Segoe UI', sans-serif";
                            tag.style.fontSize = '10px';
                            tag.style.fontWeight = 'bold';
                            tag.style.padding = '1px 4px';
                            tag.style.borderRadius = '4px';
                            tag.style.boxShadow = '0 0 6px rgba(0, 255, 255, 0.5), 0 1px 3px rgba(0, 0, 0, 0.4)';
                            tag.style.pointerEvents = 'none';
                            tag.style.zIndex = '2147483647';
                            
                            tag.style.top = (window.scrollY + rect.top) + 'px';
                            tag.style.left = (window.scrollX + rect.left) + 'px';
                            container.appendChild(tag);
                        }
                    });
                }
                """
                try:
                    await target_page.evaluate(js_inject_tags)
                    has_tags = True
                except Exception:
                    pass

            if path:
                os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)

            # Sube la densidad solo al disparar, por CDP, y la restaura después.
            # La captura debe salir por ese mismo CDP, o sale a densidad 1.
            screenshot_bytes = None
            cdp = None
            if escala and escala > 1 and not selector:
                try:
                    med = await target_page.evaluate(
                        "() => ({w: window.innerWidth, h: window.innerHeight,"
                        " sw: document.documentElement.scrollWidth,"
                        " sh: document.documentElement.scrollHeight})")
                    ancho = int(med["sw"] if full_page else med["w"])
                    alto = int(med["sh"] if full_page else med["h"])
                    # Chrome no pinta texturas de más de 16384 px de lado. La densidad se baja lo
                    # justo para que la captura quepa, en vez de perderla.
                    cabe = min(float(escala), _MAX_TEXTURA / max(ancho, alto, 1))
                    if cabe >= 1.05:
                        cdp = await target_page.context.new_cdp_session(target_page)
                        await cdp.send("Emulation.setDeviceMetricsOverride", {
                            "width": ancho, "height": alto,
                            "deviceScaleFactor": float(cabe), "mobile": False,
                        })
                        disparo = await cdp.send("Page.captureScreenshot", {
                            "format": "png", "captureBeyondViewport": bool(full_page),
                        })
                        screenshot_bytes = base64.b64decode(disparo["data"])
                        if path:
                            with open(path, "wb") as _fh:
                                _fh.write(screenshot_bytes)
                except Exception as e:
                    console.print(
                        f"[dim]📸 No se pudo doblar la densidad de la captura ({e}); se toma a la de siempre.[/dim]")
                    screenshot_bytes = None

            # Restaura la densidad normal, salga bien o mal la captura:
            # si no, cambia el tamaño de la página para lo siguiente, incluida la medida
            # responsive.
            if cdp is not None:
                try:
                    await cdp.send("Emulation.clearDeviceMetricsOverride")
                except Exception:
                    pass
                try:
                    await cdp.detach()
                except Exception:
                    pass

            if screenshot_bytes is None:
                if selector:
                    elem = await target_page.query_selector(selector)
                    if elem:
                        screenshot_bytes = await elem.screenshot(path=path)
                    else:
                        screenshot_bytes = await target_page.screenshot(path=path, full_page=full_page)
                else:
                    screenshot_bytes = await target_page.screenshot(path=path, full_page=full_page)

            if has_tags:
                try:
                    await target_page.evaluate("""() => {
                        const container = document.getElementById('atlas-som-tags-container');
                        if (container) container.remove();
                    }""")
                except Exception:
                    pass

            if screenshot_bytes and hasattr(self.controller, "last_screenshot"):
                self.controller.last_screenshot = base64.b64encode(screenshot_bytes).decode("utf-8")

            return screenshot_bytes

        except Exception as e:
            console.print(f"[bold red][ScreenshotWatchdog] ❌ Error en captura de pantalla: {e}[/bold red]")
            return None

    async def detach(self):
        pass

