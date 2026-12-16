"""Vuelca a disco las cookies y el localStorage del navegador cada 30 segundos."""

import asyncio
import json
import os
from rich.console import Console

from core.paths import dato

console = Console()

class StorageStateWatchdog:
    """Vigila el estado del navegador (cookies y localStorage) y lo guarda en disco."""

    def __init__(self, controller):
        self.controller = controller
        # Va en `datos/navegador.json`; `os.getcwd()` cambia según dónde se lance Atlas.
        self.save_path = dato("navegador.json")
        self.intervalo_segundos = 30.0  # cada cuánto se vuelca el estado a disco
        self._monitoring_task = None
        
    async def attach(self):
        console.print("[dim magenta][StorageStateWatchdog] 🍪 Initializing auth/cookies sync <-> with storage_state.json file...[/dim magenta]")
        
        if os.path.exists(self.save_path):
            console.print(f"[dim blue][StorageStateWatchdog] Found existing state at {self.save_path}[/dim blue]")
            
        self._monitoring_task = asyncio.create_task(self._monitor_storage_changes())

    def _contexto_vivo(self) -> bool:
        """Indica si el navegador sigue vivo, según Playwright.

        El objeto de contexto sobrevive al cierre del navegador; no basta con que
        `controller.context` no sea None.
        """
        context = self.controller.context
        return context is not None and not context.is_closed()

    async def guardar_ahora(self) -> bool:
        """Vuelca a disco las cookies y sesiones abiertas. Devuelve True si lo hizo.

        Devuelve False solo si ya no hay navegador del que leer el estado; otros errores se
        propagan.
        """
        if not self._contexto_vivo():
            return False
        import time
        t0 = time.perf_counter()
        state = await self.controller.context.storage_state()
        tardo = (time.perf_counter() - t0) * 1000
        if tardo >= 500:
            # Con el navegador remoto, el volcado son viajes por el túnel: cookies y un evaluate
            # por cada origen. Se registra el tiempo si supera 500 ms.
            console.print(f"[dim magenta][StorageStateWatchdog] volcado en {tardo:.0f}ms[/dim magenta]")
        with open(self.save_path, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
        return True

    # Segundos de espera a una acción del agente antes de volcar.
    # Tope de cortesía: si algo se queda colgado, las cookies se guardan igual.
    ESPERA_MAXIMA_SEG = 20.0

    async def _esperar_canal_libre(self) -> None:
        """Espera a que no haya un clic, un type ni una navegación en curso.

        El volcado comparte el canal CDP con las acciones: por el túnel, entrar en medio
        hace esperar a las cookies.
        """
        esperado = 0.0
        while esperado < self.ESPERA_MAXIMA_SEG:
            if not getattr(self.controller, "_acciones_en_curso", 0):
                return
            await asyncio.sleep(0.5)
            esperado += 0.5

    async def _monitor_storage_changes(self):
        # Un fallo aislado al escribir (archivo bloqueado por otro proceso) no para
        # la persistencia; una racha de fallos sí.
        fallos_seguidos = 0
        while True:
            try:
                await asyncio.sleep(self.intervalo_segundos)
                await self._esperar_canal_libre()
                if not await self.guardar_ahora():
                    # Si el navegador ya no existe, el bucle termina sin error: seguir volcando
                    # un contexto muerto no tiene sentido.
                    break
                fallos_seguidos = 0
            except asyncio.CancelledError:
                break
            except Exception as e:
                # El navegador puede cerrarse entre la comprobación y la llamada: el estado se
                # confirma con Playwright, no con el texto del error.
                if not self._contexto_vivo():
                    break
                fallos_seguidos += 1
                console.print(f"[dim yellow][StorageStateWatchdog] Error saving state: {e}[/dim yellow]")
                if fallos_seguidos >= 3:
                    console.print("[dim yellow][StorageStateWatchdog] Auto-guardado detenido tras 3 fallos seguidos.[/dim yellow]")
                    break

    async def detach(self):
        """Cancela limpiamente la tarea de monitoreo en segundo plano."""
        if self._monitoring_task:
            self._monitoring_task.cancel()
            try:
                await self._monitoring_task
            except asyncio.CancelledError:
                pass
            self._monitoring_task = None
