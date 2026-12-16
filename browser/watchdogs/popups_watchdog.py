"""Gestiona los diálogos de JavaScript y las ventanas emergentes, bloqueando anuncios."""

import os
import asyncio
import logging
from urllib.parse import urlparse
from rich.console import Console

console = Console()
logger = logging.getLogger("atlas_nexus_v5")

class PopupsWatchdog:
    """Maneja diálogos JS y ventanas emergentes."""
    
    def __init__(self, controller):
        self.controller = controller
        self.ad_domains = set()
        # Tuplas (pestaña, evento, manejador) para soltarlos en `detach`.
        self._page_listeners = []
        self._load_adblock_list()
        
    def _load_adblock_list(self):
        from core.paths import app_root
        base_dir = app_root()
        possible_paths = [
            os.path.join(base_dir, "adblock_list.txt"),
            "adblock_list.txt",
            "../adblock_list.txt"
        ]
        for path in possible_paths:
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        for line in f:
                            domain = line.strip().lower()
                            if domain and not domain.startswith("#"):
                                self.ad_domains.add(domain)
                    console.print(f"[dim green][PopupsWatchdog] 🛡️ Loaded {len(self.ad_domains)} domains from adblock list.[/dim green]")
                    return
                except Exception as e:
                    console.print(f"[dim yellow][PopupsWatchdog] Error loading adblock list: {e}[/dim yellow]")
        console.print("[dim yellow][PopupsWatchdog] ⚠️ adblock_list.txt not found. Using domain keywords fallback.[/dim yellow]")

    def _check_if_ad(self, url: str) -> bool:
        if not url or url.startswith("about:"):
            return False
        
        try:
            parsed = urlparse(url)
            host = parsed.netloc.lower()
            if not host:
                return False
            
            if host.startswith("www."):
                host = host[4:]
            
            # Reglas heurísticas sobre el host, no sobre la ruta.
            # Evitan falsos positivos con subcadenas como "track" en la ruta o la query.
            ad_host_keywords = [
                "doubleclick", "googleads", "googleadservices", "googlead", "adservices", 
                "adservice", "googlesyndication", "popads", "popunder",
                "adsterra", "exoclick", "propellerads", "adclick", "revenuehits",
                "bidvertiser", "clickadu", "popcash", "adcash", "ad-delivery",
                "advertising", "advertisement", "telemetry"
            ]
            for kw in ad_host_keywords:
                if kw in host:
                    return True
            
            tracker_keywords = [".analytics.", "analytics.", "telemetry.", "tracker.", ".tracker."]
            for kw in tracker_keywords:
                if kw in host:
                    return True
            
            parts = host.split(".")
            for i in range(len(parts) - 1):
                sub_domain = ".".join(parts[i:])
                if sub_domain in self.ad_domains:
                    return True
        except Exception:
            pass
            
        return False


    async def attach(self):
        console.print("[dim magenta][PopupsWatchdog] Initializing local Playwright watchdog for popups...[/dim magenta]")
        self.controller.context.on("page", self._on_page_created)
        for page in self.controller.context.pages:
            self._on_page_created(page)

    async def detach(self):
        try:
            self.controller.context.remove_listener("page", self._on_page_created)
        except:
            pass
        # Suelta también los listeners de cada pestaña; si no, un diálogo se procesa dos veces.
        for page, evento, manejador in self._page_listeners:
            try:
                page.remove_listener(evento, manejador)
            except Exception:
                pass
        self._page_listeners.clear()

    def _on_page_created(self, page):
        console.print(f"[dim blue][PopupsWatchdog] 📌 Starting dialog handler setup for target...[/dim blue]")
        
        fn_dialogo = lambda dialog: asyncio.create_task(self._handle_dialog(dialog))
        page.on("dialog", fn_dialogo)
        
        fn_popup = lambda popup: asyncio.create_task(self._handle_popup(popup))
        page.on("popup", fn_popup)
        self._page_listeners.append((page, "dialog", fn_dialogo))
        self._page_listeners.append((page, "popup", fn_popup))

    async def _handle_popup(self, popup):
        try:
            url = popup.url
            if url == "about:blank" or not url:
                try:
                    await popup.wait_for_load_state("domcontentloaded", timeout=3000)
                    url = popup.url
                except Exception:
                    pass
            
            console.print(f"[dim yellow][PopupsWatchdog] 🎯 Detected new popup window: {url}[/dim yellow]")
            
            if self._check_if_ad(url):
                console.print(f"[bold red][PopupsWatchdog] 🛡️ Closing unexpected popup/ad window: {url}[/bold red]")
                logger.warning(f"[PopupsWatchdog] 🛡️ Closing unexpected popup/ad window: {url}")
                await popup.close()
                if not hasattr(self.controller, 'dialog_log'):
                    self.controller.dialog_log = []
                self.controller.dialog_log.append(f"[POPUP_BLOCKED] Closed popup: {url}")
            else:
                console.print(f"[dim green][PopupsWatchdog] ✅ Permitted popup window: {url}[/dim green]")
                logger.info(f"[PopupsWatchdog] ✅ Permitted popup window: {url}")
        except Exception as e:
            console.print(f"[dim red][PopupsWatchdog] Error handling popup: {e}[/dim red]")
            logger.error(f"[PopupsWatchdog] Error handling popup: {e}")

    async def _handle_dialog(self, dialog):
        try:
            message = dialog.message
            dialog_type = dialog.type
            
            should_accept = dialog_type in ('alert', 'confirm', 'beforeunload')
            action_str = 'accepting (OK)' if should_accept else 'dismissing (Cancel)'
            
            console.print(f"[bold yellow][PopupsWatchdog] 🔔 JavaScript {dialog_type} dialog: '{message[:100]}' - {action_str}...[/bold yellow]")
            logger.info(f"[PopupsWatchdog] 🔔 JavaScript {dialog_type} dialog: '{message}' - {action_str}")
            
            if not hasattr(self.controller, 'dialog_log'):
                self.controller.dialog_log = []
            self.controller.dialog_log.append(f"[{dialog_type.upper()}] '{message}' ({action_str})")

            if should_accept:
                await dialog.accept()
            else:
                await dialog.dismiss()
                
            console.print("[dim green][PopupsWatchdog] ✅ Dialog handled successfully via agent focus session[/dim green]")
            logger.info(f"[PopupsWatchdog] ✅ Dialog handled successfully via agent focus session")
        except Exception as e:
            console.print(f"[bold red][PopupsWatchdog] ❌ Critical error in dialog handler: {type(e).__name__}: {e}[/bold red]")
            logger.error(f"[PopupsWatchdog] ❌ Critical error in dialog handler: {type(e).__name__}: {e}")
