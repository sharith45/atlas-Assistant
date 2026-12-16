"""Vigila las descargas del navegador y las guarda en datos/descargas."""

import asyncio
import os
import logging
from rich.console import Console

console = Console()
logger = logging.getLogger("atlas_nexus_v5")

from core.paths import app_root
_ROOT_DIR = app_root()


def _carpeta_de_descargas() -> str:
    """Carpeta de las descargas del navegador: `datos/descargas`.

    Son archivos del usuario, no registros: no van en `logs/`.
    """
    try:
        from core.paths import datos_dir
        raiz = datos_dir()
    except Exception:
        raiz = os.path.join(_ROOT_DIR, "datos")
    return os.path.join(raiz, "descargas")

class DownloadsWatchdog:
    """Vigila las descargas y los PDF que se abren inline."""
    
    def __init__(self, controller):
        self.controller = controller
        # Tupla (pestaña, evento, manejador) para quitar en `detach`.
        self._page_listeners = []
        
    async def attach(self):
        self.controller.context.on("page", self._on_page_created)
        for page in self.controller.context.pages:
            self._on_page_created(page)

    async def detach(self):
        try:
            self.controller.context.remove_listener("page", self._on_page_created)
        except:
            pass
        # Quita también los escuchadores de cada pestaña; si no, al volver a acoplar
        # cada PDF se guardaría dos veces (`_detected_urls` es de cada instancia).
        for page, evento, manejador in self._page_listeners:
            try:
                page.remove_listener(evento, manejador)
            except Exception:
                pass
        self._page_listeners.clear()

    def _on_page_created(self, page):
        fn_descarga = lambda d: asyncio.create_task(self._handle_download(d))
        page.on("download", fn_descarga)
        
        fn_respuesta = lambda r: asyncio.create_task(self._check_for_pdf_response(r, page))
        page.on("response", fn_respuesta)
        self._page_listeners.append((page, "download", fn_descarga))
        self._page_listeners.append((page, "response", fn_respuesta))

    async def _check_for_pdf_response(self, response, page):
        try:
            url = response.url
            if not url.startswith("http"):
                return
            headers = response.headers
            content_type = headers.get("content-type", "").lower()
            content_disposition = headers.get("content-disposition", "").lower()
            
            is_pdf = "application/pdf" in content_type
            is_attachment = "attachment" in content_disposition
            
            if is_pdf or is_attachment:
                ignore_patterns = [
                    "google.com/async/",
                    "youtube.com/complete/search",
                    "suggestqueries.google.com",
                    "google.com/complete/search",
                    "play.google.com/log",
                    "doubleclick.net",
                    "googleads",
                    "youtube.com/api/timedtext",
                    "youtube.com/error_204",
                    "googlevideo.com",
                    "/gen_204",
                    "ogp.me",
                    "schema.org",
                    "google-analytics.com",
                    "stats.g.doubleclick.net",
                    "ytimg.com"
                ]
                if any(p in url for p in ignore_patterns):
                    return
                
                if "f.txt" in url or (content_type == "text/plain" and not is_attachment):
                    return
                
                if hasattr(self, "_detected_urls") and url in self._detected_urls:
                    return
                if not hasattr(self, "_detected_urls"):
                    self._detected_urls = set()
                self._detected_urls.add(url)
                
                context = page.context
                api_req = await context.request.get(url)
                body = await api_req.body()
                
                import re
                filename = "document.pdf" if is_pdf else "download"
                if "filename=" in content_disposition:
                    match = re.search(r'filename[^;=\n]*=(([\'"]).*?\2|[^;\n]*)', content_disposition)
                    if match:
                        filename = match.group(1).strip('\'"')
                else:
                    filename = os.path.basename(url.split("?")[0]) or filename
                
                downloads_dir = _carpeta_de_descargas()
                os.makedirs(downloads_dir, exist_ok=True)
                
                final_path = os.path.join(downloads_dir, filename)
                base, ext = os.path.splitext(filename)
                counter = 1
                while os.path.exists(final_path):
                    final_path = os.path.join(downloads_dir, f"{base} ({counter}){ext}")
                    counter += 1
                    
                with open(final_path, "wb") as f:
                    f.write(body)
                
                file_size = os.path.getsize(final_path)
                console.print(f"[bold green][DownloadsWatchdog] ✅ Auto-downloaded inline file: {os.path.basename(final_path)} ({file_size} bytes)[/bold green]")
                logger.info(f"[DownloadsWatchdog] Auto-downloaded inline file: {os.path.basename(final_path)} ({file_size} bytes) saved to {final_path}")
        except Exception as e:
            logger.error(f"[DownloadsWatchdog] Error downloading inline file {url}: {e}")
            
    async def _handle_download(self, download):
        try:
            suggested_filename = download.suggested_filename
            url = download.url
            console.print(f"[dim blue][DownloadsWatchdog] ⬇️ File download starting: {suggested_filename} from {url[:100]}...[/dim blue]")
            logger.info(f"[DownloadsWatchdog] File download starting: {suggested_filename} from {url[:100]}")
            
            downloads_dir = _carpeta_de_descargas()
            os.makedirs(downloads_dir, exist_ok=True)
            
            final_path = os.path.join(downloads_dir, suggested_filename)
            base, ext = os.path.splitext(suggested_filename)
            counter = 1
            while os.path.exists(final_path):
                final_path = os.path.join(downloads_dir, f"{base} ({counter}){ext}")
                counter += 1
            
            await download.save_as(final_path)
            
            if os.path.exists(final_path):
                file_size = os.path.getsize(final_path)
                console.print(f"[bold green][DownloadsWatchdog] ✅ File download completed: {os.path.basename(final_path)} ({file_size} bytes) saved to {final_path}[/bold green]")
                logger.info(f"[DownloadsWatchdog] File download completed: {os.path.basename(final_path)} ({file_size} bytes) saved to {final_path}")
            else:
                console.print(f"[bold red][DownloadsWatchdog] ❌ Failed to write file: {final_path}[/bold red]")
                logger.error(f"[DownloadsWatchdog] Failed to write file: {final_path}")
            
        except Exception as e:
            console.print(f"[bold red][DownloadsWatchdog] ❌ Failed to download file: {e}[/bold red]")
            console.print(f"[dim yellow][DownloadsWatchdog] No se pudo extraer texto del archivo: {e}[/dim yellow]")
            logger.error(f"[DownloadsWatchdog] Failed to download file: {e}")
