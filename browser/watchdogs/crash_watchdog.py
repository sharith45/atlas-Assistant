"""Vigila que el navegador y sus pestañas sigan respondiendo, con pulsos periódicos."""

import asyncio
from rich.console import Console

console = Console()

class CrashWatchdog:
    """Vigila los fallos del navegador con los eventos nativos de Playwright."""
    
    def __init__(self, controller):
        self.controller = controller
        
    async def attach(self):
        console.print("[dim magenta][CrashWatchdog] Browser connected event received, beginning monitoring[/dim magenta]")
        
        self.controller.context.on("page", self._on_page_created)
        
        for page in self.controller.context.pages:
            self._on_page_created(page)
            
        self._monitoring_task = asyncio.create_task(self._periodic_ping())

    # Pulso de salud: 10 s en local y 60 s con navegador remoto (por el túnel, cada pulso es un
    # viaje). Los crashes ya los avisa `page.on("crash")`.
    INTERVALO_LOCAL = 10
    INTERVALO_REMOTO = 60

    def _intervalo(self) -> int:
        remoto = getattr(self.controller, "_remoto", None) is not None
        return self.INTERVALO_REMOTO if remoto else self.INTERVALO_LOCAL

    async def _periodic_ping(self):
        while True:
            try:
                await asyncio.sleep(self._intervalo())
                # Si el agente hace un clic o navega, el pulso espera al siguiente ciclo.
                if getattr(self.controller, "_acciones_en_curso", 0):
                    continue
                if self.controller.page and not self.controller.page.is_closed():
                    await self.controller.page.evaluate("1+1")
            except asyncio.CancelledError:
                break
            except Exception as e:
                # Solo se reporta una página sin respuesta si el contexto y la página siguen
                # activos.
                if self.controller.context and self.controller.page and not self.controller.page.is_closed():
                    console.print(f"[dim yellow][CrashWatchdog] Page unresponsive or closed: {e}[/dim yellow]")

    async def detach(self):
        """Cancela limpiamente la tarea de monitoreo en segundo plano."""
        if hasattr(self, "_monitoring_task") and self._monitoring_task:
            self._monitoring_task.cancel()
            try:
                await self._monitoring_task
            except (asyncio.CancelledError, Exception):
                pass
            self._monitoring_task = None
        if getattr(self, "controller", None) and getattr(self.controller, "context", None):
            try:
                self.controller.context.remove_listener("page", self._on_page_created)
            except Exception:
                pass

    def _on_page_created(self, page):
        console.print(f"[dim blue][CrashWatchdog] Added target to monitoring...[/dim blue]")
        
        page.on("crash", lambda p: self._handle_crash(p))
        
        page.on("close", lambda p: console.print("[dim blue][CrashWatchdog] Removed target from monitoring (tab closed)[/dim blue]"))

    def _handle_crash(self, page):
        url = page.url if page else "Unknown"
        console.print(f"[bold red][CrashWatchdog] 💥 Target crashed: {url}[/bold red]")

        # Un crash no emite `close`: la pestaña muerta se trata como cerrada. Sin otra abierta,
        # queda None y el siguiente NAVIGATE relanza el navegador.
        ctrl = self.controller
        if ctrl is not None and getattr(ctrl, "page", None) is page:
            vivas = []
            try:
                if ctrl.context and not ctrl.context.is_closed():
                    vivas = [p for p in ctrl.context.pages if not p.is_closed() and p is not page]
            except Exception:
                vivas = []

            ctrl.page = vivas[-1] if vivas else None
            if hasattr(ctrl, "interactive_elements"):
                try:
                    ctrl.interactive_elements.clear()
                except Exception:
                    pass

            if vivas:
                console.print(f"[bold red][CrashWatchdog] 🔄 Pestaña activa reventada; reenganchada a otra abierta ({len(vivas)} disponibles).[/bold red]")
            else:
                console.print("[bold red][CrashWatchdog] 🔄 Pestaña activa reventada y no queda ninguna otra abierta; navegador marcado como apagado (se relanza solo en la próxima acción).[/bold red]")
        else:
            console.print(f"[dim yellow][CrashWatchdog] Pestaña en segundo plano reventada ({url}), no era la activa -- ignorada.[/dim yellow]")
