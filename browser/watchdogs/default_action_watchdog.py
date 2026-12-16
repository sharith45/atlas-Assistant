"""Detecta los selectores de archivos del navegador y avisa de que hace falta subir un archivo."""

import asyncio
from rich.console import Console

console = Console()

class DefaultActionWatchdog:
    """Handles default browser generic actions natively."""
    
    def __init__(self, controller):
        self.controller = controller
        # Tupla (pestaña, evento, manejador) para quitar en `detach`.
        self._page_listeners = []
        
    async def attach(self):
        console.print("[dim magenta][DefaultActionWatchdog] Initializing local Playwright watchdog for default actions...[/dim magenta]")
        self.controller.context.on("page", self._on_page_created)
        for page in self.controller.context.pages:
            self._on_page_created(page)

    async def detach(self):
        try:
            self.controller.context.remove_listener("page", self._on_page_created)
        except:
            pass
        # Quita también los escuchadores de cada pestaña; si no, al volver a acoplar
        # se duplican los avisos de selector de archivos.
        for page, evento, manejador in self._page_listeners:
            try:
                page.remove_listener(evento, manejador)
            except Exception:
                pass
        self._page_listeners.clear()

    def _on_page_created(self, page):
        fn_selector = lambda fc: console.print("[bold yellow][DefaultActionWatchdog] 📁 FileChooser detectado. Se requiere acción de subida de archivo.[/bold yellow]")
        page.on("filechooser", fn_selector)
        self._page_listeners.append((page, "filechooser", fn_selector))

