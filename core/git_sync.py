"""Sincroniza la bóveda de Obsidian con Git, inicializando el repositorio si hace falta."""

import os
import asyncio
import logging
from rich.console import Console

console = Console()
logger = logging.getLogger("atlas.git_sync")

class GitSyncManager:
    # vault_path es obligatorio: un valor por defecto relativo dependería del
    # directorio actual y no de OBSIDIAN_VAULT_PATH.
    def __init__(self, vault_path: str, enabled: bool = False):
        self.vault_path = os.path.abspath(vault_path)
        self.enabled = enabled

    async def _run_git_cmd(self, args: list) -> tuple:
        """Ejecuta un comando de git en el directorio de la bóveda."""
        if not self.enabled and args[0] != "init":
            return False, "Sincronización Git desactivada en la configuración."
        
        if not os.path.exists(self.vault_path):
            return False, f"El directorio de la bóveda no existe: {self.vault_path}"

        git_dir = os.path.join(self.vault_path, ".git")
        if not os.path.exists(git_dir) and args[0] != "init":
            console.print("[dim yellow]⚠️ La bóveda no es un repositorio Git. Inicializando repositorio local...[/dim yellow]")
            success, msg = await self._run_git_cmd_raw(["init"])
            if not success:
                return False, f"No se pudo inicializar Git: {msg}"
            
        return await self._run_git_cmd_raw(args)

    async def _run_git_cmd_raw(self, args: list) -> tuple:
        try:
            process = await asyncio.create_subprocess_exec(
                "git", *args,
                cwd=self.vault_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await process.communicate()
            success = (process.returncode == 0)
            output = stdout.decode("utf-8", errors="ignore").strip()
            error_out = stderr.decode("utf-8", errors="ignore").strip()
            
            if not success:
                return False, error_out or output
            return True, output
        except FileNotFoundError:
            return False, "Git no está instalado o no se encuentra en el PATH."
        except Exception as e:
            return False, str(e)

    async def git_pull(self) -> tuple:
        """Descarga cambios remotos en la bóveda."""
        if not self.enabled:
            return True, "Sincronización Git desactivada."
        
        success, remote_info = await self._run_git_cmd(["remote"])
        if not success or not remote_info:
            return False, "No hay repositorios remotos configurados en la bóveda de Obsidian para hacer pull."

        console.print("[dim cyan]🔄 [Git Sync] Descargando actualizaciones de Obsidian (git pull)...[/dim cyan]")
        success, out = await self._run_git_cmd(["pull", "--rebase", "origin", "main"])
        if not success:
            # Si main falla, prueba con master.
            success, out2 = await self._run_git_cmd(["pull", "--rebase", "origin", "master"])
            if not success:
                console.print(f"[bold yellow]⚠️ Advertencia de sincronización (pull):[/bold yellow] {out2 or out}")
                return False, out2 or out
            out = out2
        
        console.print("[green]✅ [Git Sync] Bóveda sincronizada (pull exitoso).[/green]")
        return True, out

    async def git_push(self, commit_message: str = "ATLAS Auto-Sync") -> tuple:
        """Agrega cambios, crea un commit y los sube al repositorio remoto."""
        if not self.enabled:
            return True, "Sincronización Git desactivada."

        success, out = await self._run_git_cmd(["add", "."])
        if not success:
            return False, f"Error al agregar archivos: {out}"

        success, status_out = await self._run_git_cmd(["status", "--porcelain"])
        if not success:
            return False, f"Error al verificar status: {status_out}"
        
        if not status_out.strip():
            return True, "No hay cambios pendientes de guardar."

        success, out = await self._run_git_cmd(["commit", "-m", commit_message])
        if not success:
            return False, f"Error al hacer commit: {out}"

        success, remote_info = await self._run_git_cmd(["remote"])
        if not success or not remote_info:
            return True, f"Guardado localmente en Git. No hay remoto configurado para hacer push."

        # Subir cambios (push)
        console.print(f"[dim cyan]🔄 [Git Sync] Subiendo cambios a GitHub ({commit_message})...[/dim cyan]")
        success, out = await self._run_git_cmd(["push", "origin", "main"])
        if not success:
            success, out2 = await self._run_git_cmd(["push", "origin", "master"])
            if not success:
                console.print(f"[bold yellow]⚠️ Advertencia al subir cambios (push):[/bold yellow] {out2 or out}")
                return False, out2 or out
            out = out2
            
        console.print("[green]✅ [Git Sync] Bóveda guardada y subida correctamente (push exitoso).[/green]")
        return True, out
