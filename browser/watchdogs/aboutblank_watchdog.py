"""Mantiene una pestaña about:blank con un salvapantallas DVD, vía Playwright."""

import asyncio
from rich.console import Console

console = Console()

class AboutBlankWatchdog:
    """Mantiene una pestaña about:blank con el salvapantallas DVD, vía Playwright."""
    
    def __init__(self, controller):
        self.controller = controller
        
    async def attach(self):
        console.print("[dim magenta][AboutBlankWatchdog] Initializing local Playwright watchdog for about:blank...[/dim magenta]")
        
        self._listener = lambda p: asyncio.create_task(self._on_page_created(p))
        self.controller.context.on("page", self._listener)
        
        for page in self.controller.context.pages:
            asyncio.create_task(self._on_page_created(page))

    async def detach(self):
        if hasattr(self, "_listener") and self._listener:
            try:
                self.controller.context.remove_listener("page", self._listener)
            except:
                pass
            self._listener = None

    async def _on_page_created(self, page):
        try:
            # Espera un instante a que la URL de la pestaña se establezca.
            await asyncio.sleep(0.2)
            if page.is_closed():
                return
            url = page.url
            if url == 'about:blank':
                # No se registra la creación de about:blank: es el comportamiento normal de
                # Playwright.
                await self._show_dvd_screensaver_on_about_blank_tabs(page)
        except Exception:
            pass  # Ignora errores de transiciones rápidas de pestañas.

    async def _show_dvd_screensaver_on_about_blank_tabs(self, page):
        try:
            if page.is_closed() or page.url != 'about:blank':
                return
            console.print("[dim cyan][AboutBlankWatchdog] Injecting DVD screensaver in about:blank[/dim cyan]")
            script = """
            (function(browser_session_label) {
                if (window.location.href !== 'about:blank' && window.location.href !== '') return;
                if (window.__dvdAnimationRunning) return;
                window.__dvdAnimationRunning = true;
                
                const animated_title = `Atlas - Iniciando agente ${browser_session_label}...`;
                document.title = animated_title;

                const loadingOverlay = document.createElement('div');
                loadingOverlay.id = 'pretty-loading-animation';
                loadingOverlay.style.position = 'fixed';
                loadingOverlay.style.top = '0';
                loadingOverlay.style.left = '0';
                loadingOverlay.style.width = '100vw';
                loadingOverlay.style.height = '100vh';
                loadingOverlay.style.background = '#000';
                loadingOverlay.style.zIndex = '99999';
                loadingOverlay.style.overflow = 'hidden';

                const logo = document.createElement('div');
                logo.id = 'atlas-dvd-logo';
                logo.innerHTML = `<div style="display:flex;align-items:center;gap:12px;background:rgba(15,23,42,0.9);border:1.5px solid rgba(99,102,241,0.5);border-radius:14px;padding:12px 20px;box-shadow:0 0 30px rgba(99,102,241,0.35);backdrop-filter:blur(8px);pointer-events:none;"><svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#818cf8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="m4.93 4.93 4.24 4.24"/><path d="m14.83 9.17 4.24-4.24"/><path d="m14.83 14.83 4.24 4.24"/><path d="m9.17 14.83-4.24 4.24"/><circle cx="12" cy="12" r="4"/></svg><span style="color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,sans-serif;font-weight:700;font-size:15px;letter-spacing:1.5px;">ATLAS NAVIGATOR</span></div>`;
                logo.style.position = 'absolute';
                loadingOverlay.appendChild(logo);
                document.body.appendChild(loadingOverlay);

                let x = Math.random() * (window.innerWidth - 300);
                let y = Math.random() * (window.innerHeight - 300);
                let dx = 1.5;
                let dy = 1.5;

                function animate() {
                    if (!document.getElementById('pretty-loading-animation')) return;
                    const logoWidth = logo.offsetWidth || 220;
                    const logoHeight = logo.offsetHeight || 60;
                    x += dx; y += dy;

                    if (x <= 0 || x + logoWidth >= window.innerWidth) dx = -dx;
                    if (y <= 0 || y + logoHeight >= window.innerHeight) dy = -dy;

                    logo.style.left = `${x}px`;
                    logo.style.top = `${y}px`;
                    requestAnimationFrame(animate);
                }
                animate();
            })('NativePlaywright');
            """
            await page.evaluate(script)
            console.print("[bold green][AboutBlankWatchdog] ✅ DVD screensaver successfully injected![/bold green]")
        except Exception as e:
            error_msg = str(e)
            if "Execution context was destroyed" in error_msg or "Target closed" in error_msg:
                # Con cambios rápidos de página, el contexto destruido es normal y no se registra.
                pass
            else:
                console.print(f"[bold red][AboutBlankWatchdog] Error inyectando salvapantallas: {e}[/bold red]")
