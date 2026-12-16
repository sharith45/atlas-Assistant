"""Vigila cambios del DOM, red en reposo y navegación de cada pestaña del navegador."""

import asyncio
import time
from rich.console import Console

console = Console()

class DOMWatchdog:
    """Monitors DOM changes, network idle states, and navigation events natively in Playwright."""
    
    def __init__(self, controller):
        self.controller = controller
        self._last_url = ""
        # Última URL anunciada. Evita repetir el aviso en cada `load` de una web
        # de una sola página.
        self._ultima_anunciada = None
        self._page_listeners = []
        # Peticiones de código en vuelo: {page: {request: instante}}.
        # {page: t}: desde cuándo no baja código; None si no hubo hueco desde la navegación.
        self._en_vuelo = {}
        self._red_quieta_desde = {}
        # {page: True} si desde la última navegación la red ha estado quieta al menos
        # RED_QUIETA_SEG seguidos alguna vez.
        self._red_estuvo_quieta = {}
        # {page: True} cuando el documento actual ya disparó `load`. Hasta entonces,
        # sus peticiones de datos cuentan como carga (ver _es_codigo_del_principal).
        self._cargado = {}
        
    async def attach(self):
        console.print("[dim magenta][DOMWatchdog] Initializing local Playwright watchdog for DOM events...[/dim magenta]")
        
        self.controller.context.on("page", self._on_page_created)
        for page in self.controller.context.pages:
            self._on_page_created(page)
        # Lo consulta browser/commands/dom.py al asentar la página.
        self.controller._vigilante_red = self

    async def detach(self):
        try:
            if getattr(self.controller, "_vigilante_red", None) is self:
                self.controller._vigilante_red = None
        except Exception:
            pass
        try:
            self.controller.context.remove_listener("page", self._on_page_created)
        except Exception:
            pass
        for page, event_name, handler in self._page_listeners:
            try:
                page.remove_listener(event_name, handler)
            except Exception:
                pass
        self._page_listeners.clear()

    def _on_page_created(self, page):
        # Solo se vigila el frame principal (main_frame): los iframes no deben limpiar la caché.
        fn_nav = lambda frame: self._on_navigate(frame, page) if frame == page.main_frame else None
        fn_load = lambda p: self._on_load(p)
        page.on("framenavigated", fn_nav)
        page.on("load", fn_load)
        self._page_listeners.append((page, "framenavigated", fn_nav))
        self._page_listeners.append((page, "load", fn_load))
        self._red_quieta_desde[page] = time.monotonic()
        self._en_vuelo[page] = {}
        self._cargado[page] = True
        fn_req = lambda req: self._on_request(page, req)
        fn_fin = lambda req: self._on_request_done(page, req)
        page.on("request", fn_req)
        page.on("requestfinished", fn_fin)
        page.on("requestfailed", fn_fin)
        for nombre, fn in (("request", fn_req), ("requestfinished", fn_fin), ("requestfailed", fn_fin)):
            self._page_listeners.append((page, nombre, fn))

    # Scripts y hojas de estilo del marco principal en vuelo; imágenes y medios no.
    # Playwright ya emite estos eventos: no añade viajes.

    # Segundos que una petición puede estar en vuelo. Pasado ese tiempo se da por
    # perdida (abortada sin aviso) para que no deje la red ocupada.
    _VIDA_EN_VUELO = 20.0
    # Segundos sin descargar código que hacen falta para dar la red por quieta.
    RED_QUIETA_SEG = 0.3

    # Carga pendiente: scripts y hojas de estilo siempre; xhr y fetch solo hasta el `load`.
    # Después, el sondeo de una web viva no cuenta como carga.
    _TIPOS_CODIGO = ("script", "stylesheet")
    _TIPOS_DATOS = ("xhr", "fetch")

    def _es_codigo_del_principal(self, page, req) -> bool:
        try:
            if req.frame != page.main_frame:
                return False
            tipo = req.resource_type
            if tipo == "document":
                # Un documento nuevo cuenta sus datos como carga hasta su `load`. Una navegación
                # por pushState no carga documento y no cambia esto.
                self._cargado[page] = False
                return False
            if tipo in self._TIPOS_CODIGO:
                return True
            return tipo in self._TIPOS_DATOS and not self._cargado.get(page, True)
        except Exception:
            return False

    def _on_request(self, page, req):
        if not self._es_codigo_del_principal(page, req):
            return
        vivos = self._en_vuelo.setdefault(page, {})
        ahora = time.monotonic()
        if not vivos:
            self._apuntar_si_estuvo_quieta(page, ahora)
            self._red_quieta_desde[page] = None
        vivos[req] = ahora

    def _on_request_done(self, page, req):
        vivos = self._en_vuelo.get(page)
        if not vivos or req not in vivos:
            return
        vivos.pop(req, None)
        if not vivos:
            self._red_quieta_desde[page] = time.monotonic()

    def _apuntar_si_estuvo_quieta(self, page, ahora):
        desde = self._red_quieta_desde.get(page)
        if desde is not None and ahora - desde >= self.RED_QUIETA_SEG:
            self._red_estuvo_quieta[page] = True

    def red_del_principal(self, page) -> dict:
        """`en_vuelo`: código bajando; `quieta`: sin nada desde hace RED_QUIETA_SEG;
        `alguna_vez`: si ha estado quieta al menos una vez desde la navegación.
        """
        ahora = time.monotonic()
        vivos = self._en_vuelo.get(page)
        if vivos is None:
            return {"en_vuelo": 0, "quieta": True, "alguna_vez": True}
        for r, desde in list(vivos.items()):
            if ahora - desde > self._VIDA_EN_VUELO:
                vivos.pop(r, None)
        if not vivos and self._red_quieta_desde.get(page) is None:
            self._red_quieta_desde[page] = ahora
        self._apuntar_si_estuvo_quieta(page, ahora)
        desde = self._red_quieta_desde.get(page)
        quieta = not vivos and desde is not None and ahora - desde >= self.RED_QUIETA_SEG
        return {"en_vuelo": len(vivos), "quieta": quieta,
                "alguna_vez": bool(self._red_estuvo_quieta.get(page)) or quieta}

    def _on_navigate(self, frame, page):
        url = frame.url
        
        if not url or url == "about:blank" or url.startswith("chrome-error://"):
            return

        # Un vigilante observa; no conduce. El idioma de destino lo decide el agente al navegar
        # (ver browser/commands/navigation.py).

        normalized_url = url.split('?')[0].rstrip('/')
        last_normalized = self._last_url.split('?')[0].rstrip('/')
        
        # Documento nuevo: la red empieza de cero y todavía no ha estado quieta.
        try:
            self._en_vuelo[page] = {}
            self._red_quieta_desde[page] = time.monotonic()   # quieta desde ya, hasta el primer script
            self._red_estuvo_quieta[page] = False
        except Exception:
            pass

        if normalized_url != last_normalized:
            self._last_url = url
            
            # Solo informar si realmente hay algo que limpiar (evita spam en redirecciones vacías)
            has_elements = hasattr(self.controller, 'interactive_elements') and self.controller.interactive_elements
            if has_elements:
                console.print(f"[dim cyan][DOMWatchdog] 🚀 Cambio de ruta detectado: {url}. Limpiando mapa de elementos previos...[/dim cyan]")
                self.controller.interactive_elements.clear()
            else:
                # Si no hay elementos, es una navegación inicial o limpia, no hace falta alarmar al usuario
                pass
        else:
            # Cambio menor (p. ej. ?themeRefresh=1): solo se actualiza la URL interna, sin
            # limpiar ni registrar.
            self._last_url = url

    def _on_load(self, page):
        """Anuncia que la página está lista, solo si la URL cambió desde el último aviso.

        Las webs de una sola página disparan `load` al cambiar de vista; por eso se compara la
        URL.
        """
        self._cargado[page] = True
        url = page.url
        if not url or url == "about:blank" or url.startswith("chrome-error://"):
            return

        normalizada = url.split('?')[0].rstrip('/')
        if normalizada == getattr(self, "_ultima_anunciada", None):
            return
        ya_estaba = self._ultima_anunciada is not None
        self._ultima_anunciada = normalizada

        if ya_estaba:
            console.print(f"[dim blue][DOMWatchdog] ✅ Página lista: {url}[/dim blue]")
        else:
            console.print(f"[dim blue][DOMWatchdog] ✅ Navigation complete to {url}, DOM is ready for extraction[/dim blue]")
