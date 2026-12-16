"""Controlador del navegador Playwright: arranca Chromium, aplica stealth y coordina los watchdogs."""

import asyncio
import os
import sys
import time

import logging
from rich.console import Console
from playwright.async_api import async_playwright
from browser.search.search_module import SearchModule

# Admite las dos APIs de playwright-stealth: la clase Stealth (versión 2) y stealth_async
# (versiones anteriores).
try:
    from playwright_stealth import Stealth as _Stealth

    async def aplicar_stealth(page_o_contexto):
        await _Stealth().apply_stealth_async(page_o_contexto)

    HAS_STEALTH = True
    _VERSION_STEALTH = "2.x"
except ImportError:
    try:
        from playwright_stealth import stealth_async as _stealth_async

        async def aplicar_stealth(page_o_contexto):
            await _stealth_async(page_o_contexto)

        HAS_STEALTH = True
        _VERSION_STEALTH = "1.x"
    except ImportError:
        HAS_STEALTH = False
        _VERSION_STEALTH = None

from browser.watchdogs import (
    AboutBlankWatchdog, 
    CrashWatchdog, 
    DownloadsWatchdog, 
    DOMWatchdog, 
    DefaultActionWatchdog,
    PopupsWatchdog,
    LocalBrowserWatchdog,
    ScreenshotWatchdog,
    SecurityWatchdog,
    StorageStateWatchdog
)
from core.registro import logs_tecnicos

logger = logging.getLogger('WebController')

console = Console()

def preparar_perfil_sin_burbujas(user_data_dir: str) -> None:
    """Quita del perfil las burbujas de Chromium que roban el foco: la de restaurar tras un
    cierre brusco (exit_type Crashed) y la de traducir.

    Cualquier fallo se ignora: no debe impedir el arranque.
    """
    import glob
    import json
    import os

    candidatos = [os.path.join(user_data_dir, "Default", "Preferences")]
    candidatos += glob.glob(os.path.join(user_data_dir, "Profile *", "Preferences"))

    for ruta in candidatos:
        if not os.path.exists(ruta):
            continue
        try:
            with open(ruta, "r", encoding="utf-8") as f:
                prefs = json.load(f)

            perfil = prefs.setdefault("profile", {})
            traduccion = prefs.setdefault("translate", {})
            ya_estaba_bien = (
                perfil.get("exit_type") == "Normal"
                and perfil.get("exited_cleanly") is True
                and traduccion.get("enabled") is False
            )
            if ya_estaba_bien:
                continue

            perfil["exit_type"] = "Normal"
            perfil["exited_cleanly"] = True
            traduccion["enabled"] = False

            with open(ruta, "w", encoding="utf-8") as f:
                json.dump(prefs, f)
        except Exception:
            pass


def _motivo_exe_anterior() -> str:
    """Texto que explica que el Sentinel de la PC es anterior a la navegación remota.

    Sale de `core.entorno`, importado al llamar como `_api_de_entorno`.
    """
    try:
        from core.entorno import MOTIVO_EJECUTABLE_ANTERIOR
        return MOTIVO_EJECUTABLE_ANTERIOR
    except ImportError:
        return "el ejecutable instalado en la PC no sabe abrir el navegador"


def _api_de_entorno():
    """Devuelve lo que `core.entorno` sabe de la navegación por PC, o None.

    Se importa al llamar: si falta una función, la navegación local no debe caerse.
    Sin esa API, el controlador se queda en el servidor.
    """
    try:
        from core.entorno import entorno_para_navegacion, _es_esta_misma_maquina
    except ImportError:
        return None
    return entorno_para_navegacion, _es_esta_misma_maquina


def _clases_de_navegador_remoto():
    """Devuelve `(NavegadorRemoto, NavegadorRemotoNoDisponible)`, o `(None, None)` si el módulo
    no está. Se importa al llamar, como `_api_de_entorno`.
    """
    try:
        from browser.navegador_remoto import NavegadorRemoto, NavegadorRemotoNoDisponible
    except ImportError:
        return None, None
    return NavegadorRemoto, NavegadorRemotoNoDisponible


def _nodo_sabe_navegar(nodo) -> bool:
    """Indica si el nodo declaró la capacidad `browser` al conectarse.

    La regla es la de `core.entorno._nodo_sabe_navegar`, para que no discrepen.
    Sin `core.entorno`, solo se mira la lista `capacidades`.
    """
    try:
        from core.entorno import _nodo_sabe_navegar as _regla
    except ImportError:
        return "browser" in (getattr(nodo, "capacidades", None) or ())
    return _regla(nodo)


def _hay_pantalla() -> bool:
    """Indica si hay escritorio donde dibujar una ventana.

    Windows y macOS siempre lo tienen. En Linux hacen falta `DISPLAY` o `WAYLAND_DISPLAY`:
    sin ellas, Chromium en modo ventana no arranca.
    """
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def guion_del_hud() -> str:
    """Devuelve el HUD como guion de arranque: el CSS, dentro del JS (interacciones y base).

    Lo recibe el contexto en `_tras_abrir` y lo usa el banco de pruebas del HUD.
    """
    import os
    from core.paths import app_root
    hud_assets_dir = os.path.join(app_root(), "browser", "hud_assets")

    def _leer(carpeta, nombres):
        trozos = []
        for nombre in nombres:
            ruta = os.path.join(hud_assets_dir, carpeta, nombre)
            try:
                if os.path.exists(ruta):
                    with open(ruta, "r", encoding="utf-8") as f:
                        trozos.append(f.read())
            except Exception as e:
                console.print(f"[bold red]Error al cargar módulo del HUD {nombre}: {e}[/bold red]")
        return "\n".join(trozos)

    # Orden: primero las acciones y al final la inicialización base.
    css = _leer("css", ["base.css", "interactions.css"])
    js = _leer("js", ["interactions.js", "base.js"])
    return js.replace("__HUD_CSS_CONTENT__", css)


class WebController:
    """Maneja únicamente la lógica de bajo nivel de Playwright (Navegador)"""

    # Solo con navegador local, de perfil persistente.
    # Con el remoto volcarían a `datos/navegador.json` las cookies personales del usuario.
    _VIGILANTES_SOLO_LOCALES = (LocalBrowserWatchdog, StorageStateWatchdog)

    # Espera a que la PC vuelva tras cortarse el túnel en una misión, en segundos.
    # El Sentinel reintenta varias veces: la espera cubre esos intentos.
    GRACIA_RECONEXION_SEG = 25.0

    def __init__(self):
        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None
        self.interactive_elements = {}
        self.last_screenshot = None
        self.last_dom_hash = None
        # Últimos errores de consola y de red de la página, para diagnosticar sin
        # reproducirlos. Ver `_registrar_diagnostico`.
        self.errores_consola_recientes = []
        self.search = SearchModule()
        self.watchdogs = []
        self.current_thought_text = None
        self.hud_active = False
        self.overlay = None
        self.headless = False
        # Dónde corre el navegador: "local" (lo lanza este proceso) o "remoto" (el de la PC,
        # por CDP a través del Sentinel). Lo decide `start()`.
        self.modo = "local"
        self.grabar_reunion = False
        self.ruta_video_grabado = None
        self.ruta_transcripcion = None
        # NodeSession de la PC, solo si `modo == "remoto"`.
        self.nodo_remoto = None
        #: El `NavegadorRemoto` que sostiene el relé y el navegador de la PC.
        self._remoto = None
        # Motivo, en una frase para el usuario, de que el navegador acabara donde acabó.
        # Lo muestra el orquestador al principio del resumen.
        self.motivo_entorno = ""
        # URL de la pestaña de trabajo si se cerró sin que Atlas la cerrara (ver
        # `handle_page_close` en `_tras_abrir`). Vacía mientras sigue abierta.
        self.url_pestana_perdida = ""


    def _enganchar_diagnostico(self, page) -> None:
        """Guarda los errores de JS y las peticiones fallidas o bloqueadas de cada página.
        `errores_consola_recientes` los lee.

        Sirve para ver páginas a medias por un dominio bloqueado por SecurityWatchdog.
        """
        tope = 40
        # Una repetición no se reimprime: suma «(×N)» a su entrada del búfer.
        # Si ya no está, cuenta como nueva. `vistas` tiene el mismo tope que el búfer.
        vistas = {}  # entrada -> [veces, texto con el que está en el búfer]
        # La entrada se imprime escapada: rich tomaría «[https://...]» por una etiqueta
        # de estilo, y un «[/algo]» dentro del mensaje provocaría MarkupError.
        from rich.markup import escape as _escapar

        def _guardar(entrada: str):
            recientes = self.errores_consola_recientes
            vista = vistas.get(entrada)
            if vista is not None:
                for i in range(len(recientes) - 1, -1, -1):
                    if recientes[i] == vista[1]:
                        vista[0] += 1
                        vista[1] = recientes[i] = f"{entrada} (×{vista[0]})"
                        return
                del vistas[entrada]
            elif len(vistas) >= tope:
                del vistas[next(iter(vistas))]
            vistas[entrada] = [1, entrada]
            recientes.append(entrada)
            del recientes[:-tope]
            if logs_tecnicos():
                console.print(f"[dim red][WebController/Diagnóstico] {_escapar(entrada)}[/dim red]")

        def _en_consola(msg):
            if msg.type == "error":
                _guardar(f"[{page.url}] consola error: {msg.text[:300]}")

        def _en_error_de_pagina(error):
            _guardar(f"[{page.url}] error de JS sin capturar: {error}")

        def _en_fallo_de_peticion(request):
            url_req = request.url
            if url_req.endswith("favicon.ico"):
                return
            fallo = request.failure
            motivo = fallo.get("errorText", "desconocido") if isinstance(fallo, dict) else str(fallo)
            _guardar(f"[{page.url}] petición fallida ({motivo}): {url_req}")

        try:
            page.on("console", _en_consola)
            page.on("pageerror", _en_error_de_pagina)
            page.on("requestfailed", _en_fallo_de_peticion)
        except Exception:
            pass

    async def set_hud_active(self, active: bool):
        """Enciende o apaga el aura en la página (hud_assets) y, si lo hay, en el overlay
        de escritorio.

        Avisa a la página de si el modelo razona, para mostrar la caja de pensamiento
        solo si hay algo que enseñar.
        """
        self.hud_active = active
        razona = self._modelo_razona()
        if self.page and not self.page.is_closed():
            try:
                await self.page.evaluate(
                    "([activo, razona]) => { if (window.setAtlasHUDActive) window.setAtlasHUDActive(activo, razona); }",
                    [bool(active), razona])
            except Exception:
                pass
        if self.overlay:
            self.overlay.hud_active_signal.emit(active)

    @staticmethod
    def _modelo_razona() -> bool:
        """Indica si el modelo de navegación razona (`check_current_model_reasoning`)."""
        try:
            from core.config import current_model_supports_reasoning
            return bool(current_model_supports_reasoning(role="navigate"))
        except Exception:
            return True

    def _enganchar_hud(self, page) -> None:
        """Repone el estado del HUD en cada documento nuevo del marco principal.

        Chrome descarta el estado al cambiar de origen, así que se repone en cada
        navegación.
        """
        try:
            page.on("framenavigated",
                    lambda frame: self._reaplicar_hud(page) if frame == page.main_frame else None)
        except Exception:
            pass

    def _reaplicar_hud(self, page) -> None:
        """Envía a la página, en un solo viaje, el estado del HUD, si el modelo
        razona y el pensamiento.

        El apagado también se envía: cada origen guarda su estado, y uno visitado
        con el HUD encendido lo recuperaría.
        """
        if not page or page.is_closed():
            return

        async def _mandar():
            try:
                await page.evaluate(
                    "([activo, razona, texto]) => {"
                    "  if (window.setAtlasHUDActive) window.setAtlasHUDActive(activo, razona);"
                    "  if (texto && window.atlasHUDPensamiento) window.atlasHUDPensamiento(texto, 'restaurar');"
                    "}",
                    [bool(self.hud_active), self._modelo_razona(),
                     str(self.current_thought_text or "") if self.hud_active else ""])
            except Exception:
                pass

        asyncio.ensure_future(_mandar())

    # Como mucho cada 0,25 s (`_RITMO_PENSAMIENTO_SEG`) se envía a la página
    # el pensamiento que llega en trozos. Cada envío es un viaje por el túnel.
    _RITMO_PENSAMIENTO_SEG = 0.25

    async def _pintar_pensamiento(self, texto: str, modo: str) -> None:
        """Pone en la caja de la página el texto ('nuevo', 'sigue' o 'limpiar').
        Con el navegador en la PC se lanza sin esperar: es decorativo y el agente
        no espera por él.
        """
        page = self.page
        if not page or page.is_closed():
            return

        async def _mandar():
            try:
                await page.evaluate(
                    "([t, m]) => { if (window.atlasHUDPensamiento) window.atlasHUDPensamiento(t, m); }",
                    [str(texto or ""), modo])
            except Exception:
                pass

        if getattr(self, "_remoto", None) is not None:
            asyncio.ensure_future(_mandar())
        else:
            await _mandar()

    async def _volcar_pensamiento(self) -> None:
        await asyncio.sleep(self._RITMO_PENSAMIENTO_SEG)
        await self._pintar_pensamiento(self.current_thought_text or "", "sigue")

    async def apply_stealth_fallback(self):
        """Inyecta un bypass de automatización manual en el contexto actual"""
        stealth_js = """
        () => {
            // 1. Ocultar webdriver
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined
            });

            // 2. Simular window.chrome
            window.chrome = {
                app: {
                    isInstalled: false,
                    InstallState: { DISABLED: 'disabled', INSTALLED: 'installed', NOT_INSTALLED: 'not_installed' },
                    RunningState: { CANNOT_RUN: 'cannot_run', READY_TO_RUN: 'ready_to_run', RUNNING: 'running' },
                    getDetails: () => {},
                    getIsInstalled: () => {},
                    install: () => {}
                },
                runtime: {
                    OnInstalledReason: { CHROME_UPDATE: 'chrome_update', INSTALL: 'install', SHARED_MODULE_UPDATE: 'shared_module_update', UPDATE: 'update' },
                    OnRestartRequiredReason: { APP_UPDATE: 'app_update', OS_UPDATE: 'os_update', PERIODIC: 'periodic' },
                    PlatformArch: { ARM: 'arm', ARM64: 'arm64', MIPS: 'mips', MIPS64: 'mips64', X86_32: 'x86-32', X86_64: 'x86-64' },
                    PlatformNaclArch: { ARM: 'arm', MIPS: 'mips', MIPS64: 'mips64', X86_32: 'x86-32', X86_64: 'x86-64' },
                    PlatformOs: { ANDROID: 'android', CROS: 'cros', LINUX: 'linux', MAC: 'mac', OPENBSD: 'openbsd', WIN: 'win' },
                    RequestUpdateCheckStatus: { NO_UPDATE: 'no_update', THROTTLED: 'throttled', UPDATE_AVAILABLE: 'update_available' },
                    connect: () => {},
                    sendMessage: () => {}
                },
                loadTimes: () => {},
                csi: () => {}
            };

            // 3. Modificar lenguajes
            Object.defineProperty(navigator, 'languages', {
                get: () => ['es-ES', 'es', 'en-US', 'en']
            });

            // 4. Parchear permissions.query
            if (window.navigator.permissions) {
                const originalQuery = window.navigator.permissions.query;
                window.navigator.permissions.query = (parameters) =>
                    parameters.name === 'notifications'
                        ? Promise.resolve({ state: Notification.permission })
                        : originalQuery(parameters);
            }

            // 5. Parchear plugins
            Object.defineProperty(navigator, 'plugins', {
                get: () => [
                    { name: 'PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
                    { name: 'Chrome PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' }
                ]
            });
        }
        """
        try:
            await self.context.add_init_script(stealth_js)
            console.print("[dim green][WebController] 🛡️ Evasión de bot (Manual Stealth Script) inyectada con éxito.[/dim green]")
        except Exception as e:
            console.print(f"[bold red]Error inyectando manual stealth script: {e}[/bold red]")

    def _preferencia_de_entorno(self, entorno):
        """Devuelve `remoto`, `local` o `None` (sin preferencia); con `local`,
        también el motivo.

        El remoto exige que la PC declare la capacidad `browser` y no sea esta
        máquina. Con `None` decide `_decidir_sola`.
        """
        if entorno is None:
            return None, ""
        nodo = getattr(entorno, "nodo", None)
        if not getattr(entorno, "es_remoto", False) or nodo is None:
            return "local", getattr(entorno, "motivo", "") or ""
        if not _nodo_sabe_navegar(nodo):
            return "local", _motivo_exe_anterior()
        api = _api_de_entorno()
        if api is None:
            return "local", "esta versión de core.entorno aún no decide la navegación por PC"
        _, es_esta_misma_maquina = api
        if es_esta_misma_maquina(nodo):
            return "local", "Atlas corre en tu propia PC: el navegador ya se abre aquí"
        return "remoto", ""

    def _decidir_sola(self):
        """Sin entorno del llamador, pregunta a `core.entorno` lo que preguntaría el
        orquestador. Devuelve `(nodo o None, motivo)`.
        """
        api = _api_de_entorno()
        if api is None:
            return None, "esta versión de core.entorno aún no decide la navegación por PC"
        entorno_para_navegacion, _ = api
        try:
            entorno, motivo = entorno_para_navegacion(None)
        except Exception as e:
            return None, f"no se pudo decidir el entorno ({e})"
        preferencia, motivo_local = self._preferencia_de_entorno(entorno)
        if preferencia == "remoto":
            return entorno.nodo, motivo
        # Devuelve el motivo de la decisión («no hay PC conectada»); la descripción del
        # entorno solo sirve si no hay motivo.
        return None, motivo or motivo_local

    def _mismo_sitio(self, preferencia, entorno) -> bool:
        """¿El navegador que ya está abierto está donde pide `preferencia`?"""
        if preferencia != self.modo:
            return False
        if preferencia == "remoto":
            pedido = getattr(getattr(entorno, "nodo", None), "node_id", None)
            actual = getattr(self.nodo_remoto, "node_id", None)
            return pedido == actual
        return True

    def _vigilante_aplica(self, watchdog_cls) -> bool:
        """Si este vigilante tiene sentido con el navegador tal y como está abierto."""
        if self.modo == "remoto" and issubclass(watchdog_cls, self._VIGILANTES_SOLO_LOCALES):
            console.print(
                f"[dim][WebController] {watchdog_cls.__name__} se salta: el navegador corre "
                f"en la PC del usuario, no en este proceso.[/dim]"
            )
            return False
        return True

    async def start(self, headless: bool = None, entorno=None):
        """Abre el navegador en esta máquina o en la PC del usuario.

        `entorno` lo pasa el orquestador; sin él se decide aquí con la misma regla.
        Dónde quedó el navegador y por qué se guarda en `motivo_entorno`.
        """
        preferencia, motivo = self._preferencia_de_entorno(entorno)

        if self.page:
            # Si ya hay navegador y no se pide otro sitio, no se toca: los ejecutores
            # llaman aquí antes de cada acción. Solo se reabre al pedir otro sitio.
            if preferencia is None or self._mismo_sitio(preferencia, entorno):
                return
            destino = "la PC del usuario" if preferencia == "remoto" else "el servidor"
            console.print(
                f"[dim blue][WebController] 🔁 El navegador está {self.donde_corre()} "
                f"y se pide en {destino}: se reabre allí.[/dim blue]"
            )
            await self.stop()
        elif self.playwright is not None:
            # Navegador a medias: si no se pide otro sitio, se reengancha el de la PC.
            # Si no, se libera lo que quedó sin cerrar el de la PC.
            if preferencia is None or self._mismo_sitio(preferencia, entorno):
                reenganchado, _ = await self.reenganchar_tras_corte()
                if reenganchado:
                    return
            await self.stop(dejar_navegador_abierto=True)

        if headless is not None:
            self.headless = headless

        nodo = None
        if preferencia == "remoto":
            nodo = entorno.nodo
        elif preferencia is None:
            nodo, motivo = self._decidir_sola()

        self.motivo_entorno = ""
        if nodo is not None and await self._intentar_remoto(nodo):
            return

        # En local `motivo_entorno` queda vacío a propósito, para no tapar el
        # `motivo` de la navegación. Solo lo rellenan la rama remota y el fallback.
        if motivo:
            console.print(f"[dim blue][WebController] 🖥️ Navegador en el servidor: {motivo}.[/dim blue]")

        await self._arrancar_local()

    async def _intentar_remoto(self, nodo) -> bool:
        """Abre el navegador en la PC de `nodo`. Si falla, deja limpio lo a medias,
        anota el motivo en `motivo_entorno` y devuelve False.

        Cualquier fallo cae a local, no solo `NavegadorRemotoNoDisponible`.
        """
        NavegadorRemoto, NoDisponible = _clases_de_navegador_remoto()
        if NavegadorRemoto is None:
            motivo = "esta versión de Atlas no trae browser.navegador_remoto"
        else:
            try:
                await self._arrancar_remoto(nodo, self.headless)
                return True
            except NoDisponible as e:
                motivo = str(e) or "sin motivo"
            except Exception as e:
                detalle = " ".join(str(e).split())[:200] or type(e).__name__
                motivo = f"falló la conexión con el navegador de tu PC: {detalle}"
            # `stop()` sabe deshacerlo todo, incluido el relé y el navegador
            # de la PC si llegaron a abrirse; no hace falta una limpieza aparte.
            await self.stop()
        self.motivo_entorno = f"No pude abrir el navegador en tu PC ({motivo}); seguí en el servidor."
        console.print(f"[yellow][WebController] ⚠️ {self.motivo_entorno}[/yellow]")
        return False

    async def _arrancar_remoto(self, nodo, headless: bool, pestana_preferida: str = ""):
        """Navegador de la PC del usuario, por CDP.

        El Sentinel lo abre con `--remote-debugging-port=0` y reenvía CDP por el túnel;
        aquí un relé local en `ws://127.0.0.1:<puerto>/cdp` lo expone a Playwright.
        """
        NavegadorRemoto, _ = _clases_de_navegador_remoto()
        from core.registry import Reloj
        reloj = Reloj()
        self.playwright = await async_playwright().start()
        self._remoto = NavegadorRemoto(nodo)
        url = await self._remoto.abrir(headless)
        reloj.marcar("sentinel")
        descripcion = getattr(self._remoto, "descripcion", "el navegador de la PC")
        console.print(f"[dim blue][WebController] 🌐 Conectando a {descripcion} por {url}[/dim blue]")
        # Plazo de 60 s: cada trama cruza el túnel de ida y vuelta, y la primera
        # conexión puede esperar a que el navegador de la PC pinte su ventana.
        self.browser = await self.playwright.chromium.connect_over_cdp(url, timeout=60000)
        if self.browser.contexts:
            # Contexto por defecto de la PC, el que se ve en su pantalla. Es un perfil
            # propio (`.atlas_navegador`), sin sesiones del usuario.
            self.context = self.browser.contexts[0]
        else:
            self.context = await self.browser.new_context(
                locale="es-ES", color_scheme="dark", no_viewport=True
            )
        vivas = [p for p in self.context.pages if not p.is_closed()]
        if pestana_preferida:
            # Tras un corte vuelve a la pestaña de trabajo, no a la primera del navegador.
            # La comparación ignora el fragmento (`#...`): la web lo cambia solo.
            base = pestana_preferida.split("#")[0]
            vivas.sort(key=lambda p: p.url.split("#")[0] != base)
        self.page = vivas[0] if vivas else await self.context.new_page()
        try:
            await self.page.bring_to_front()
        except Exception:
            pass
        reloj.marcar("conectar")

        self.modo = "remoto"
        self.nodo_remoto = nodo
        self.motivo_entorno = f"Navegador abierto en la PC del usuario ({getattr(nodo, 'name', '?')})."
        console.print(f"[dim green][WebController] 🖥️ {self.motivo_entorno}[/dim green]")
        await self._tras_abrir(reloj)

    def _headless_en_esta_maquina(self) -> bool:
        """Indica si el navegador de este proceso debe ir sin ventana.

        No toca `self.headless`: esa preferencia viaja al Sentinel, y escribirla aquí
        dejaría las siguientes aperturas en la PC sin ventana.
        """
        return bool(self.headless) or not _hay_pantalla()

    async def _arrancar_local(self):
        headless_aqui = self._headless_en_esta_maquina()
        """Rama local: el Chromium de Playwright en esta máquina, con el perfil
        persistente. Es la navegación de siempre; aquí no cambia nada."""
        import asyncio
        from core.navegador_setup import asegurar_navegador
        await asyncio.to_thread(
            asegurar_navegador,
            lambda m: console.print(f"[cyan][Navegador][/cyan] {m}"),
        )

        import sys
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-infobars",
            "--window-position=0,0",
            "--ignore-certificate-errors",
            "--disable-extensions",
            "--disable-dev-shm-usage",
            "--start-maximized",
            # Refuerza `preparar_perfil_sin_burbujas()`: si el perfil llega marcado
            # igualmente, este flag impide la burbuja de restauración.
            "--hide-crash-restore-bubble",
            # Permite que los vídeos con sonido arranquen sin gesto del usuario. Atlas
            # navega solo, sin gestos, y Chromium dejaría el vídeo parado al inicio.
            "--autoplay-policy=no-user-gesture-required",
        ]
        # `--ozone-platform=x11` solo se añade si hay un servidor X; sin él Chromium
        # fallaría al buscarlo.
        if sys.platform != 'win32' and _hay_pantalla():
            launch_args.append("--ozone-platform=x11")

        self.playwright = await async_playwright().start()
        
        import os
        from core.paths import app_root
        base_dir = app_root()
        # Sin `record_video_dir`: Playwright grabaría todas las pestañas en .webm,
        # con coste de codificación. La grabación se activa a petición.
        
        # Ruta del perfil del navegador persistente para mantener caché
        user_data_dir = os.path.join(base_dir, "atlas_cache", "browser_profile")
        os.makedirs(user_data_dir, exist_ok=True)
        preparar_perfil_sin_burbujas(user_data_dir)
        
        context_args = {
            "headless": headless_aqui,
            "args": launch_args,
            "viewport": {"width": 1440, "height": 900} if headless_aqui else None,
            "no_viewport": not headless_aqui,
            "color_scheme": 'dark',

            # No se fuerza `user_agent`: debe coincidir con las Client Hints (Sec-CH-UA);
            # uno distinto delata la automatización.
            "locale": "es-ES",
            "permissions": ['microphone', 'camera', 'geolocation', 'notifications'],
            # No `bypass_csp`: desactivaría la CSP de todas las webs. El CSS del HUD va
            # por CSSOM, que la CSP no restringe (`browser/hud_assets/js/base.js`).
        }
        
        # Activación condicional de grabación para reuniones/videollamadas
        if getattr(self, "grabar_reunion", False):
            import time
            grabaciones_dir = os.path.join(base_dir, "grabaciones")
            os.makedirs(grabaciones_dir, exist_ok=True)
            context_args["record_video_dir"] = grabaciones_dir
            context_args["record_video_size"] = {"width": 1280, "height": 720}
            ts = time.strftime("%Y%m%d_%H%M%S")
            self.ruta_transcripcion = os.path.join(grabaciones_dir, f"transcripcion_{ts}.txt")
            try:
                with open(self.ruta_transcripcion, "w", encoding="utf-8") as f_stt:
                    f_stt.write(
                        "========================================================================\n"
                        "🎙️ TRANSCRIPCIÓN EN TIEMPO REAL - REUNIÓN ATLAS\n"
                        f"📅 Fecha y hora de inicio: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                        "========================================================================\n\n"
                    )
                console.print(f"[bold cyan]🎙️ Transcripción en vivo activada: {self.ruta_transcripcion}[/bold cyan]")
            except Exception as e_txt:
                logger.warning(f"No se pudo inicializar archivo de transcripción: {e_txt}")

        console.print(f"[dim blue][WebController] 🍪 Iniciando navegador con perfil persistente en {user_data_dir}[/dim blue]")
        self.context = await self.playwright.chromium.launch_persistent_context(
            user_data_dir,
            **context_args
        )
        self.browser = None # launch_persistent_context controla el browser directamente
        
        if self.context.pages:
            self.page = self.context.pages[0]
        else:
            self.page = await self.context.new_page()

        self.modo = "local"
        self.nodo_remoto = None
        await self._tras_abrir()

    async def _tras_abrir(self, reloj=None):
        """Instala listeners de pestañas, HUD, evasión de bot y vigilantes cuando ya
        hay contexto y página, dé igual dónde corra el navegador.
        """
        if reloj is None:
            from core.registry import Reloj
            reloj = Reloj()

        # Una apertura nueva descarta lo anotado de la anterior.
        self.url_pestana_perdida = ""
        # Se bajan las marcas `_lector_dom_instalado` y `_raton_instalado` en cada
        # apertura: el guion vive en el contexto y hay que reinstalarlo en el nuevo.
        self._lector_dom_instalado = False
        self._raton_instalado = False

        def handle_page_close(p):
            if self.page == p:
                # Guarda solo la URL de la primera pestaña cerrada: al caer el túnel se
                # cierran todas, y la adoptada después no debe pisarla.
                if not self.url_pestana_perdida:
                    self.url_pestana_perdida = p.url
                if self.context:
                    open_pages = [pg for pg in self.context.pages if not pg.is_closed() and pg != p]
                    if open_pages:
                        self.page = open_pages[-1]
                    else:
                        self.page = None
                else:
                    self.page = None

        def setup_page_listeners(p):
            console.print(f"[dim cyan]ℹ️ Nueva pestaña detectada: {p.url}[/dim cyan]")
            p.on("close", lambda pg: handle_page_close(pg))
            self._enganchar_diagnostico(p)
            self._enganchar_hud(p)

        self.context.on("page", setup_page_listeners)
        # Aviso de cierre en todas las pestañas: también en la que se adopte tras un cierre.
        for pg in self.context.pages:
            pg.on("close", handle_page_close)
        self._enganchar_diagnostico(self.page)
        self._enganchar_hud(self.page)

        # Receptor de transcripción en tiempo real para reuniones.
        async def _guardar_linea_transcripcion(source, data):
            if not getattr(self, "ruta_transcripcion", None):
                return
            import time
            speaker = data.get("speaker", "Participante")
            text = str(data.get("text", "")).strip()
            if not text:
                return
            ahora = time.strftime("%H:%M:%S")
            linea = f"[{ahora}] {speaker}: {text}\n"
            try:
                with open(self.ruta_transcripcion, "a", encoding="utf-8") as f_stt:
                    f_stt.write(linea)
                    f_stt.flush()
            except Exception as e_w:
                logger.warning(f"Error escribiendo transcripción: {e_w}")

        try:
            await self.context.expose_binding("__atlas_guardar_transcripcion", _guardar_linea_transcripcion)
        except Exception:
            pass

        _JS_TRANSCRIBER_MEET = """
        (() => {
            if (window.__atlasMeetTranscriptInstalled) return;
            window.__atlasMeetTranscriptInstalled = true;
            let ultimoTexto = "";
            setInterval(() => {
                try {
                    const items = document.querySelectorAll('div[jscontroller="D1tKsf"], div[aria-live="polite"], .bh44bd, .iOno7');
                    items.forEach(el => {
                        const sp = el.querySelector('[jsname="V67aGc"], .zs75Ib');
                        const tx = el.querySelector('[jsname="tgaKEf"], .bh44bd') || el;
                        const speaker = sp ? sp.innerText.trim() : "Participante";
                        const text = tx ? tx.innerText.trim() : "";
                        if (text && text !== ultimoTexto && text.length > 2) {
                            ultimoTexto = text;
                            if (window.__atlas_guardar_transcripcion) {
                                window.__atlas_guardar_transcripcion({ speaker: speaker, text: text });
                            }
                        }
                    });
                } catch (e) {}
            }, 1000);
        })();
        """
        try:
            await self.context.add_init_script(_JS_TRANSCRIBER_MEET)
        except Exception as e_meet:
            logger.debug(f"No se pudo instalar transcriptor de Meet: {e_meet}")

        # El HUD se inyecta como guion de arranque: Chrome lo reaplica en cada documento
        # (hud_assets).
        await self.context.add_init_script(guion_del_hud())

        # Cursor virtual del clic, guion que Chrome reaplica en cada documento.
        # Se instala al abrir para no pagar dos viajes en el primer clic.
        try:
            from browser.commands.interaction import _JS_RATON_VIRTUAL
            await self.context.add_init_script("(" + _JS_RATON_VIRTUAL + ")();")
            self._raton_instalado = True
        except Exception as e:
            logger.debug(f"No se pudo instalar el cursor virtual al abrir: {e}")


        if getattr(self, "_remoto", None) is not None:
            # Solo el Chromium del servidor lleva evasión. Los disfraces (WebGL, plugins,
            # chrome.runtime) crean incoherencias que YouTube detecta.
            console.print("[dim green][WebController] 🛡️ Evasión de bot: no hace falta en el Chrome real de la PC.[/dim green]")
        elif HAS_STEALTH:
            try:
                # Se aplica al contexto, no a la página: así también lo heredan las
                # pestañas que la web abra por su cuenta.
                await aplicar_stealth(self.context)
                console.print(f"[dim green][WebController] 🛡️ Evasión de bot activa (playwright-stealth {_VERSION_STEALTH}).[/dim green]")
            except Exception as e:
                console.print(f"[dim yellow]⚠️ playwright-stealth falló ({e}). Aplicando el parche manual...[/dim yellow]")
                await self.apply_stealth_fallback()
        else:
            console.print("[dim yellow]⚠️ playwright-stealth no está instalado. Aplicando el parche manual (cubre menos).[/dim yellow]")
            await self.apply_stealth_fallback()

        reloj.marcar("preparar")

        console.print("\n[bold cyan]🛡️ Activando matriz de seguridad Core (Watchdogs)...[/bold cyan]")
        self.watchdogs = [
            cls(self)
            for cls in (
                CrashWatchdog,
                DOMWatchdog,
                DefaultActionWatchdog,
                ScreenshotWatchdog,
                StorageStateWatchdog,
            )
            if self._vigilante_aplica(cls)
        ]
        
        for watchdog in self.watchdogs:
            await watchdog.attach()

        if hasattr(self, "last_task") and self.last_task:
            await self.configure_watchdogs_for_task(self.last_task, self.last_url)
        reloj.marcar("vigilantes")
        self._reaplicar_hud(self.page)
        logger.info(reloj.linea("ABRIR", f" | {getattr(self, 'modo', '?')}"))

    async def stop(self, dejar_navegador_abierto: bool = False):
        """Cierra el navegador y libera lo que lo sostiene.

        Con `dejar_navegador_abierto` y el navegador en la PC, solo se suelta la conexión.
        """
        import asyncio
        # Al soltar, no se cierran ni el contexto ni el navegador: sin conexión no hay a quién
        # avisar, y con ella viva cerrarían las pestañas del usuario.
        soltar = dejar_navegador_abierto and self._remoto is not None
        try:
            for watchdog in self.watchdogs:
                try:
                    if hasattr(watchdog, "detach"):
                        await watchdog.detach()
                except: pass
            
            # Limpiar listeners para evitar que disparen eventos durante el cierre
            if self.context:
                try:
                    for p in getattr(self.context, "pages", []):
                        try:
                            p.remove_all_listeners("framenavigated")
                            p.remove_all_listeners("load")
                            p.remove_all_listeners("crash")
                            p.remove_all_listeners("close")
                        except Exception:
                            pass
                except Exception:
                    pass
                try: self.context.remove_all_listeners("page")
                except: pass
                # El estado de la sesión lo guarda el StorageStateWatchdog, dueño del archivo, y
                # solo si el navegador sigue vivo.
                for w in getattr(self, "watchdogs", []):
                    if not isinstance(w, StorageStateWatchdog):
                        continue
                    try:
                        if await w.guardar_ahora():
                            console.print(f"[dim green][WebController] 🍪 Session state saved successfully on exit to {w.save_path}[/dim green]")
                    except Exception as e:
                        console.print(f"[dim yellow][WebController] Warning: Could not save session state on exit: {e}[/dim yellow]")
                    break
                if getattr(self, "grabar_reunion", False) and self.page and getattr(self.page, "video", None):
                    try:
                        vid_obj = self.page.video
                        await self.page.close()
                        vid_path = await vid_obj.path()
                        if vid_path and os.path.exists(vid_path):
                            self.ruta_video_grabado = vid_path
                            console.print(f"[bold green]🎬 Grabación de video guardada en: {vid_path}[/bold green]")
                    except Exception as e_vid:
                        logger.debug(f"Error obteniendo ruta del video: {e_vid}")

                if not soltar:
                    try:
                        await self.context.close()
                    except Exception:
                        pass
                self.context = None
            
            if self.browser:
                if not soltar:
                    try:
                        await self.browser.close()
                    except Exception:
                        pass
                self.browser = None

            # `browser.close()` sobre CDP solo cuelga el hilo: el Chrome de la PC sigue abierto.
            # Por eso se pide al Sentinel que lo cierre y se apaga el relé.
            await self._cerrar_remoto(dejar_navegador_abierto)
                
            if self.playwright:
                try:
                    await self.playwright.stop()
                except Exception:
                    pass
                self.playwright = None
                
            # Breve pausa para que el proceso de Node.js termine de cerrarse.
            await asyncio.sleep(0.2)
        except (asyncio.CancelledError, BrokenPipeError, Exception):
            pass
        finally:
            self.page = None
            self.watchdogs = []
            self.url_pestana_perdida = ""
            # Respaldo por si el cierre falló antes del relé; es idempotente.
            await self._cerrar_remoto(dejar_navegador_abierto)

    async def show_thought(self, text: str):
        """Muestra el pensamiento o intención actual, sin streaming: en la caja de la
        página y, si lo hay, en el overlay de escritorio.
        """
        self.current_thought_text = text
        await self._pintar_pensamiento(text, "nuevo")
        if self.overlay:
            self.overlay.thought_signal.emit(text)

    async def stream_thought_chunk(self, chunk: str, is_start: bool = False):
        """Muestra fragmentos de pensamiento en tiempo real, en la caja de la página
        (ritmo `_RITMO_PENSAMIENTO_SEG`) y en el overlay.
        """
        if is_start:
            self.current_thought_text = chunk
        else:
            if self.current_thought_text is None:
                self.current_thought_text = ""
            self.current_thought_text += chunk

        tarea = getattr(self, "_volcado_pensamiento", None)
        if tarea is None or tarea.done():
            self._volcado_pensamiento = asyncio.ensure_future(self._volcar_pensamiento())
            
        if self.overlay:
            if is_start:
                self.overlay.stream_start_signal.emit(chunk)
            else:
                self.overlay.stream_chunk_signal.emit(chunk)

    async def restore_thought(self):
        """Restaura el cuadro de pensamiento si es necesario."""
        if hasattr(self, 'current_thought_text') and self.current_thought_text:
            await self.show_thought(self.current_thought_text)



    async def clear_thought(self):
        """Limpia el cuadro de pensamiento de forma inmediata (sin delay ni fade)."""
        self.current_thought_text = None
        await self._pintar_pensamiento("", "limpiar")
        if self.overlay:
            self.overlay.clear_thought_signal.emit()

    async def configure_watchdogs_for_task(self, task: str, url: str):
        """Configura y activa en caliente los vigilantes adecuados para la situación y el peligro actual."""
        self.last_task = task
        self.last_url = url
        task_lower = task.lower()
        url_lower = url.lower() if url else ""
        
        # Los vigilantes no se activan por palabras sueltas del enunciado: la
        # grabación de pantalla tampoco se deduce de una frase.
        needs_downloads = any(kw in task_lower for kw in ["descargar", "download", "pdf", "csv", "file", "archivo", "xls"])
        is_about_blank = url_lower in ["about:blank", "", "desconocida"]
        is_local_host = any(local_kw in url_lower for local_kw in ["localhost", "127.0.0.1", "0.0.0.0", "::1", "file://"])
        is_external_web = url_lower.startswith("http") and not is_local_host and not any(safe in url_lower for safe in ["wikipedia.org", "wiktionary.org"])
        # Sin PermissionsWatchdog: los permisos los da `context_args` en local y ninguno en el del
        # usuario. En about:blank se acoplan ya seguridad y popups.
        is_external_web = is_external_web or is_about_blank

        # Mapa de vigilantes dinámicos y sus estados de activación ideales
        dynamic_configs = {
            AboutBlankWatchdog: is_about_blank,
            DownloadsWatchdog: needs_downloads,
            SecurityWatchdog: is_external_web,
            PopupsWatchdog: is_external_web,
        }

        for watchdog_cls, should_activate in dynamic_configs.items():
            await self.ensure_watchdog_active(watchdog_cls, should_activate)

    async def ensure_watchdog_active(self, watchdog_cls, should_activate: bool):
        """Asegura de forma segura que un vigilante dinámico esté acoplado o desacoplado."""
        if should_activate and not self._vigilante_aplica(watchdog_cls):
            return

        if should_activate and not self.context:
            # Si el navegador o el contexto aún no existen, el acople se pospone hasta el final de
            # start().
            return

        existing = next((w for w in self.watchdogs if isinstance(w, watchdog_cls)), None)
        
        if should_activate:
            if not existing:
                try:
                    watchdog = watchdog_cls(self)
                    self.watchdogs.append(watchdog)
                    await watchdog.attach()
                    console.print(f"[dim green][Watchdog Manager] 🛡️ Escudo dinámico acoplado: {watchdog_cls.__name__}[/dim green]")
                except Exception as e:
                    console.print(f"[bold red][Watchdog Manager] Error al acoplar {watchdog_cls.__name__}: {e}[/bold red]")
        else:
            if existing:
                try:
                    await existing.detach()
                    self.watchdogs.remove(existing)
                    console.print(f"[dim yellow][Watchdog Manager] 🔓 Escudo dinámico liberado: {watchdog_cls.__name__} (Innecesario)[/dim yellow]")
                except Exception as e:
                    console.print(f"[bold red][Watchdog Manager] Error al liberar {watchdog_cls.__name__}: {e}[/bold red]")

    def recuperar_pagina_viva(self) -> bool:
        """Si se cerró la pestaña activa y quedan otras, se acopla a una. Devuelve
        True si hay página utilizable.

        Una web puede cerrar sus pestañas sola: no es un cierre del navegador.
        """
        if self.page and not self.page.is_closed():
            self.url_pestana_perdida = ""
            return True

        if not self.context:
            return False

        try:
            if self.context.is_closed():
                return False
            vivas = [p for p in self.context.pages if not p.is_closed()]
        except Exception:
            return False

        if not vivas:
            return False

        self.page = vivas[-1]
        self.interactive_elements.clear()
        self.url_pestana_perdida = ""
        console.print(
            f"[dim yellow][WebController] 🔄 La pestaña activa se cerró sola; "
            f"reenganchando a otra abierta ({len(vivas)} disponibles).[/dim yellow]"
        )
        return True

    async def reenganchar_tras_corte(self, espera_max: float = GRACIA_RECONEXION_SEG) -> tuple:
        """Vuelve al navegador de la PC tras un corte, sin cerrarlo; espera como
        mucho `espera_max`.

        Devuelve `(reenganchado, explicacion)`. Sin corte de túnel, la explicación
        va vacía y no se toca nada.
        """
        nodo = self.nodo_remoto
        if nodo is None or not getattr(self._remoto, "perdio_el_tunel", False):
            return False, ""
        nombre = getattr(nodo, "name", "?")
        url = self.url_pestana_perdida
        await self.stop(dejar_navegador_abierto=True)

        # Cuenta desde el corte, no desde ahora: si la conexión ya volvió, no hay nada que esperar.
        corte = getattr(nodo, "ultima_desconexion", None) or time.time()
        if not getattr(nodo, "online", False):
            console.print(f"[yellow][WebController] 🔌 Se cortó la conexión con {nombre}; espero "
                          "a que vuelva para seguir en el mismo navegador.[/yellow]")
        while not getattr(nodo, "online", False) and time.time() - corte < espera_max:
            await asyncio.sleep(0.5)
        if not getattr(nodo, "online", False):
            return False, (f"Se cortó la conexión con tu PC ({nombre}) y no volvió en "
                           f"{int(espera_max)} s; su navegador se quedó abierto allí.")
        if not (getattr(nodo, "navegador", None) or {}).get("abierto"):
            return False, (f"La conexión con tu PC ({nombre}) se cortó y volvió, pero su Sentinel "
                           "no da el navegador por abierto; no abrí otro por mi cuenta.")
        try:
            await self._arrancar_remoto(nodo, self.headless, pestana_preferida=url)
        except Exception as e:
            await self.stop(dejar_navegador_abierto=True)
            detalle = " ".join(str(e).split())[:160] or type(e).__name__
            return False, (f"La conexión con tu PC ({nombre}) se cortó y volvió, pero no pude "
                           f"reengancharme a su navegador ({detalle}).")
        # Los identificadores de elementos y la huella del DOM pertenecen a la conexión anterior.
        # Se descartan al reengancharse.
        self.interactive_elements.clear()
        self._huella_dom_asentado = None
        explicacion = (f"La conexión con tu PC ({nombre}) se cortó un momento; me reenganché al "
                       f"mismo navegador {int(time.time() - corte)} s después, en {self.page.url}.")
        console.print(f"[green][WebController] 🔌 {explicacion}[/green]")
        return True, explicacion

    def donde_corre(self) -> str:
        """Dónde corre el navegador, para contárselo al usuario: la PC (con su nombre)
        o el servidor.
        """
        if self.modo == "remoto" and self.nodo_remoto is not None:
            return f"en la PC del usuario ({getattr(self.nodo_remoto, 'name', '?')})"
        return "en el servidor"

    async def _cerrar_remoto(self, dejar_abierto: bool = False):
        """Apaga el relé y pide al Sentinel cerrar el navegador de la PC, salvo con
        `dejar_abierto`.

        Es idempotente: `stop()` lo llama también en su `finally`.
        """
        remoto, self._remoto = self._remoto, None
        if remoto is not None:
            try:
                await remoto.cerrar(dejar_abierto=dejar_abierto)
            except Exception as e:
                console.print(f"[dim yellow][WebController] El navegador de la PC no se cerró limpio: {e}[/dim yellow]")
        self.modo = "local"
        self.nodo_remoto = None

    async def ensure_hud_injected(self):
        """Asegura el HUD en la página actual. No se llama en el navegador de la PC,
        porque sería un viaje extra por turno.

        `add_init_script` lo aplica en cada documento y `base.js` lo repone cada
        500 ms.
        """
        if getattr(self, "_remoto", None) is not None:
            return
        if self.page and not self.page.is_closed():
            try:
                await self.page.evaluate("""(active) => {
                    if (window._injectCgiFunc) {
                        window._injectCgiFunc();
                    }
                    if (window.setAtlasHUDActive) {
                        window.setAtlasHUDActive(active);
                    }
                }""", self.hud_active)
            except:
                pass

