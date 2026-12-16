"""Concede permisos de Playwright en el navegador de Atlas, nunca en el del usuario."""

import asyncio
from rich.console import Console

console = Console()

class PermissionsWatchdog:
    """Concede permisos del navegador."""
    
    def __init__(self, controller):
        self.controller = controller
        
    # Concede permisos solo en el navegador desechable de Atlas.
    # En el del usuario, `grant_permissions` daría micrófono y cámara a cualquier página.
    PERMISOS = ['microphone', 'camera', 'geolocation', 'notifications']

    def _navegador_del_usuario(self) -> bool:
        return getattr(self.controller, "_remoto", None) is not None

    async def attach(self):
        console.print("[dim magenta][PermissionsWatchdog] Initializing local Playwright watchdog for permissions...[/dim magenta]")

        if self._navegador_del_usuario():
            console.print("[dim yellow][PermissionsWatchdog] 🔒 Navegador del usuario: no se concede "
                          "ningun permiso. Micrófono, cámara y ubicación los decide él en su Chrome."
                          "[/dim yellow]")
            return

        permissions = self.PERMISOS
        console.print(f"[dim blue][PermissionsWatchdog] 🔓 Granting browser permissions: {permissions}[/dim blue]")
        
        try:
            # `grant_permissions` concede a nivel de contexto, para todos los orígenes.
            await self.controller.context.grant_permissions(permissions)
            console.print(f"[dim green][PermissionsWatchdog] ✅ Successfully granted permissions: {permissions}[/dim green]")
        except Exception as e:
            console.print(f"[bold red][PermissionsWatchdog] ❌ Failed to grant permissions: {str(e)}[/bold red]")

    async def detach(self):
        pass
