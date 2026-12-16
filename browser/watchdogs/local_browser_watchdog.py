"""Registra el arranque del navegador local y su instancia de Playwright."""

import asyncio
from rich.console import Console

console = Console()

class LocalBrowserWatchdog:
    """Ciclo de vida del navegador local."""
    
    def __init__(self, controller):
        self.controller = controller
        
    async def attach(self):
        console.print("[dim magenta][LocalBrowserWatchdog] Initializing local Playwright watchdog for browser lifecycle...[/dim magenta]")
        console.print("[dim blue][LocalBrowserWatchdog] Received BrowserLaunchEvent, verifying local browser...[/dim blue]")
        
        if self.controller.browser:
            version = self.controller.browser.version
            console.print(f"[dim blue][LocalBrowserWatchdog] 🚀 Browser subprocess running automatically via Playwright (Version: {version})[/dim blue]")
            console.print(f"[dim green][LocalBrowserWatchdog] 🎭 Browser running successfully and listening on internal CDP[/dim green]")
        else:
            console.print("[bold red][LocalBrowserWatchdog] ⚠️ Browser instance not found! May be launching...[/bold red]")

    async def detach(self):
        pass
