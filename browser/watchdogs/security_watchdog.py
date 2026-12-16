"""Aplica la política de seguridad de las URL y bloquea dominios prohibidos y anuncios."""

import asyncio
import logging
from rich.console import Console

console = Console()
logger = logging.getLogger("atlas_nexus_v5")

class SecurityWatchdog:
    """Aplica la política de seguridad de las URL."""
    
    def __init__(self, controller):
        self.controller = controller
        # Lista negra básica convertida a Set para búsquedas O(1)
        self.prohibited_domains = {"malware.com", "phishing.com", "evil-tracker.net"}
        
    # Tope de patrones que se entregan al navegador.
    # En remoto se omite la lista de anuncios: miles de patrones frenan cada petición.
    TOPE_PATRONES_NATIVOS = 40

    def _navegador_remoto(self) -> bool:
        """True si el navegador corre en la PC del usuario, al otro lado del túnel."""
        return getattr(self.controller, "_remoto", None) is not None

    async def attach(self):
        import asyncio

        # En remoto, el bloqueo va en el navegador (`Network.setBlockedURLs`).
        # `context.route` pasaría cada petición a Python: dos viajes por recurso.
        if self._navegador_remoto():
            # En remoto no se carga la lista dinámica de anuncios: nada la consulta.
            if await self._bloquear_en_el_navegador():
                return
            console.print("[dim yellow][SecurityWatchdog] El navegador de la PC no acepto la lista "
                          "de bloqueo; se sigue SIN bloqueo de anuncios para no frenar cada "
                          "peticion por el tunel.[/dim yellow]")
            return

        asyncio.create_task(self._load_dynamic_filters())

        await self.controller.context.route("**/*", self._route_handler)

    async def _bloquear_en_el_navegador(self) -> bool:
        """Entrega la lista al navegador con una orden CDP. Devuelve True si la acepta."""
        peligrosos = {"malware.com", "phishing.com", "evil-tracker.net"}
        patrones = []
        for dominio in peligrosos:
            d = str(dominio).strip().lower()
            if not d or "/" in d or " " in d:
                continue
            patrones.append(f"*://{d}/*")
            patrones.append(f"*://*.{d}/*")
            if len(patrones) >= self.TOPE_PATRONES_NATIVOS:
                break
        if not patrones:
            return False
        try:
            pagina = getattr(self.controller, "page", None)
            if pagina is None:
                return False
            sesion = await self.controller.context.new_cdp_session(pagina)
            await sesion.send("Network.setBlockedURLs", {"urls": patrones})
            self._sesion_cdp = sesion
            console.print(f"[dim green][SecurityWatchdog] 🛡️ {len(patrones)} patrones de dominios "
                          f"peligrosos entregados al navegador de la PC (sin viajes por peticion). "
                          f"El bloqueo de anuncios queda para el navegador del usuario.[/dim green]")
            return True
        except Exception as e:
            logger.debug(f"[SecurityWatchdog] setBlockedURLs no disponible: {e}")
            return False

    async def detach(self):
        sesion = getattr(self, "_sesion_cdp", None)
        if sesion is not None:
            try:
                await sesion.send("Network.setBlockedURLs", {"urls": []})
            except Exception:
                pass
            self._sesion_cdp = None
            return
        try:
            await self.controller.context.unroute("**/*", self._route_handler)
        except:
            pass

    def _fetch_domains_sync(self):
        import urllib.request
        url = "https://pgl.yoyo.org/adservers/serverlist.php?hostformat=nohtml&showintro=0&mimetype=plaintext"
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.read().decode('utf-8')

    async def _load_dynamic_filters(self):
        try:
            import os
            from core.paths import app_root
            # Se lee de la raíz de Atlas, donde la busca PopupsWatchdog, no de `os.getcwd()`, que
            # cambia según cómo se lance.
            cache_path = os.path.join(app_root(), "adblock_list.txt")
            
            if os.path.exists(cache_path):
                with open(cache_path, "r", encoding="utf-8") as f:
                    domains = [line.strip() for line in f if line.strip() and not line.startswith("#")]
                self.prohibited_domains.update(domains)
                console.print(f"[dim green][SecurityWatchdog] 🛡️ Cargados {len(domains)} dominios bloqueados desde caché.[/dim green]")
                return

            console.print("[dim yellow][SecurityWatchdog] 🛡️ Descargando lista dinámica de bloqueo de ads/trackers...[/dim yellow]")
            text = await asyncio.to_thread(self._fetch_domains_sync)
            domains = [line.strip() for line in text.split("\n") if line.strip() and not line.startswith("#")]
            self.prohibited_domains.update(domains)
            
            with open(cache_path, "w", encoding="utf-8") as f:
                f.write("\n".join(domains))
                
            console.print(f"[dim green][SecurityWatchdog] 🛡️ {len(domains)} dominios de bloqueo cargados dinámicamente.[/dim green]")
        except Exception as e:
            console.print(f"[dim red][SecurityWatchdog] No se pudo cargar la lista dinámica (usando fallback estático): {e}[/dim red]")

    async def _route_handler(self, route, request):
        url = request.url
        try:
            from urllib.parse import urlparse
            hostname = urlparse(url).hostname
            
            # Bypass instantáneo para tráfico local (evita demoras e intercepciones en aplicaciones de desarrollo)
            if not hostname or hostname in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or hostname.endswith(".local"):
                await route.fallback()
                return

            if hostname:
                if hostname in self.prohibited_domains:
                    logger.debug(f"[SecurityWatchdog] ⛔️ BLOCKED DYNAMIC REQUEST: {url} (matched domain {hostname})")
                    await route.abort("blockedbyclient")
                    return
                    
                # Comprobación del dominio base (ej. api.tracker.com -> tracker.com)
                parts = hostname.split('.')
                if len(parts) > 2:
                    base_domain = '.'.join(parts[-2:])
                    if base_domain in self.prohibited_domains:
                        logger.debug(f"[SecurityWatchdog] ⛔️ BLOCKED DYNAMIC REQUEST: {url} (matched base domain {base_domain})")
                        await route.abort("blockedbyclient")
                        return
        except Exception:
            pass

        # Dominios fijos: coincidencia como subcadena de la URL.
        for domain in ["malware.com", "phishing.com", "evil-tracker.net"]:
            if domain in url:
                console.print(f"[bold red][SecurityWatchdog] ⛔️ BLOCKED MALICIOUS REQUEST: {url}[/bold red]")
                logger.warning(f"[SecurityWatchdog] ⛔️ BLOCKED MALICIOUS REQUEST: {url}")
                await route.abort("blockedbyclient")
                return
        
        # Si no está en la lista negra, hacer fallback para permitir otros interceptores (ej. Modo Ahorro)
        try:
            await route.fallback()
        except Exception:
            await route.continue_()
