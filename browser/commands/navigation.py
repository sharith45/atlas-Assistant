"""Navegación del navegador: abrir URL, pestañas, atrás, adelante y recargar, con espera de carga."""

import logging
import asyncio
from typing import Any, Optional
from core.registry import action_registry, SELECTOR_PULSABLE, Reloj
from rich.console import Console

logger = logging.getLogger('AtlasCommands')
console = Console()


# Mide el pulso de la página: elementos manejables y cuánto se mueve por dentro.
# Hacen falta ambos; ver `esperar_a_que_sirva`.
_JS_PULSO_DE_PAGINA = """
() => {
    // La misma familia que usan la búsqueda y la comprobación de IDs, escrita una
    // sola vez en core/registry.py.
    const SEL = '__SELECTOR_PULSABLE__';
    let m = window.__atlasPulso;
    if (!m) {
        m = window.__atlasPulso = { cambios: 0 };
        try {
            m.obs = new MutationObserver(ls => { m.cambios += ls.length; });
            m.obs.observe(document.documentElement, {
                childList: true, subtree: true, attributes: true, characterData: true
            });
        } catch (e) {}
    }
    // `|| 0`: si otro guion dejo aqui un objeto sin contador, se cuenta cero en
    // vez de reventar en Python con `None / ventana` (paso el 11/09).
    const cambios = m.cambios || 0;
    m.cambios = 0;
    const pulsables = document.querySelectorAll(SEL).length;
    const nodosContenido = document.querySelectorAll('p, h1, h2, h3, table, tr, article, section, main, .card, img, form').length;
    // `innerText` fuerza un LAYOUT COMPLETO de la pagina y serializa todo su
    // texto. Se estaba calculando en CADA muestra -- unas siete por navegacion --
    // justo mientras la pagina se esta montando, que es cuando mas caro sale.
    // Y para nada: quien lo lee (`hay_contenido`) solo lo mira cuando NO hay
    // elementos pulsables. Si los hay, este numero se tira. Ahora solo se
    // calcula en ese caso.
    const largoTexto = (pulsables > 0 || !document.body)
        ? 0 : document.body.innerText.trim().length;
    return [pulsables, cambios, nodosContenido, largoTexto];
}
""".replace("__SELECTOR_PULSABLE__", SELECTOR_PULSABLE)
_PASO_DE_ASENTAMIENTO = 0.12
_TOPE_DE_ASENTAMIENTO = 10.0
# Mutaciones por segundo bajo las que la página se da por quieta. Se mide por tiempo,
# no por muestras, que dependen de la latencia.
_RITMO_EN_CALMA = 4 / _PASO_DE_ASENTAMIENTO  # ≈33 mutaciones/s: ritmo de calma
# Tiempo seguido en calma para dar la página por lista.
_CALMA_SEG = 2 * _PASO_DE_ASENTAMIENTO
# Tiempo seguido con la misma cantidad de elementos, aunque siga habiendo
# movimiento. Sirve para páginas que nunca se quedan quietas.
_SIN_CRECER_SEG = 6 * _PASO_DE_ASENTAMIENTO


# Lectura única, con la página ya calmada: título, texto, muro de CAPTCHA y huella.
# La huella la define `_JS_HUELLA` (dom.py): no se copia aquí.
_JS_LEER_TRAS_ASENTAR = """(sel) => Object.assign({
    titulo: document.title || '',
    texto: document.body ? (document.body.innerText || '').slice(0, 20000) : '',
    muro: (__JS_MURO__)()
}, (__JS_HUELLA__)(sel))"""


async def _leer_tras_asentar(page_owner) -> dict:
    """Titulo, texto, muro y huella de la pagina, en un viaje. `{}` si no contesta."""
    try:
        from browser.commands.dom import _SELECTOR_HUELLA, _JS_HUELLA
        from browser.commands.captcha import js_muro_por_selector
        guion = (_JS_LEER_TRAS_ASENTAR.replace("__JS_HUELLA__", _JS_HUELLA)
                 .replace("__JS_MURO__", js_muro_por_selector()))
        return await asyncio.wait_for(
            page_owner.page.evaluate(guion, _SELECTOR_HUELLA), timeout=4.0) or {}
    except Exception:
        return {}


async def esperar_a_que_sirva(page: Any, tope: float = _TOPE_DE_ASENTAMIENTO,
                              controller: Any = None) -> tuple:
    """Espera a que la página tenga controles o contenido estructurado (tarjetas, párrafos, tablas).

    Una página informativa no sufre esperas innecesarias.
    """
    import time

    # Con navegador remoto, la página espera sola (dom.py, en un solo viaje); en local no cambia
    # nada.
    if controller is not None and getattr(controller, "_remoto", None) is not None:
        t0 = time.monotonic()
        try:
            from browser.commands.dom import _asentar_en_la_pagina, _SELECTOR_HUELLA
            # Usa el selector de huella del guion de arranque: así la huella del turno siguiente
            # casa.
            r = await _asentar_en_la_pagina(controller, _SELECTOR_HUELLA, 1.0, min(tope, 4.0))
            manejables = int(r.get("elemCount") or 0)
            logger.info(f"[NAVIGATE] asentar: {r.get('motivo')} a los {r.get('ms')} ms "
                        f"| manejables {manejables} | hilo libre desde hace {r.get('ocupadaMs')} ms")
            # Hay con qué trabajar si hay controles o al menos un documento con cuerpo.
            # Una página solo de texto no tiene pulsables y también es válida.
            hay_contenido = manejables > 0 or int(r.get("htmlLength") or 0) >= 50
            return (bool(r.get("asentado")) and hay_contenido, manejables, time.monotonic() - t0)
        except Exception as e:
            # Si la pregunta agotó su plazo, la página o el túnel no contestan y sondear repetiría
            # la espera. Solo se sondea si falló por otra causa.
            if isinstance(e, asyncio.TimeoutError):
                logger.info("[NAVIGATE] la pagina no contesto a la pregunta de asentado en "
                            f"{time.monotonic() - t0:.0f} s; no se sondea")
                return (False, 0, time.monotonic() - t0)
            logger.info(f"[NAVIGATE] asentar dentro de la pagina fallo ({type(e).__name__}: {str(e)[:120]}); se sondea como siempre")

    anterior = -1
    en_calma = 0.0
    sin_crecer = 0.0
    manejables = 0
    t0 = time.monotonic()
    ultima_muestra = t0
    while time.monotonic() - t0 < tope:
        # La referencia de tiempo se toma antes de preguntar, no después de recibir
        # la respuesta, así el descuento resta el coste real del viaje.
        t_pregunta = time.monotonic()
        try:
            # Con plazo, para que el tope sea un techo de verdad: sin él, una
            # muestra sin respuesta esperaba lo que hiciera falta.
            manejables, cambios, nodos_contenido, largo_texto = await asyncio.wait_for(
                page.evaluate(_JS_PULSO_DE_PAGINA), timeout=max(0.5, tope - (t_pregunta - t0)))
        except Exception:
            return (False, 0, time.monotonic() - t0)

        # Tiempo de página que abarca la muestra. Convierte el recuento de mutaciones
        # en un ritmo comparable, esté el navegador en local o en remoto.
        ahora = time.monotonic()
        ventana = max(ahora - ultima_muestra, 0.001)
        ultima_muestra = ahora
        ritmo = cambios / ventana

        # Se considera lista si hay controles interactivos o contenido real y visible.
        hay_contenido = (manejables > 0) or (largo_texto >= 50 and nodos_contenido >= 2)
        total_elementos = manejables if manejables > 0 else nodos_contenido
        misma_cantidad = hay_contenido and total_elementos == anterior
        anterior = total_elementos

        if not misma_cantidad:
            en_calma = 0.0
            sin_crecer = 0.0
        else:
            sin_crecer += ventana
            en_calma = en_calma + ventana if ritmo <= _RITMO_EN_CALMA else 0.0
            if en_calma >= _CALMA_SEG or sin_crecer >= _SIN_CRECER_SEG:
                return (True, manejables, time.monotonic() - t0)

        # La espera descuenta el tiempo ya gastado en preguntar, con el viaje incluido.
        resto = _PASO_DE_ASENTAMIENTO - (time.monotonic() - t_pregunta)
        if resto > 0:
            await asyncio.sleep(resto)

    return (False, manejables, time.monotonic() - t0)


def contar_como_cargo(cargo: bool, manejables: int, segundos: float) -> str:
    """Devuelve un texto que indica al agente si la página está lista o no."""
    if cargo:
        det = f"{manejables} elementos interactivos" if manejables > 0 else "contenido estructurado y visual listo"
        return f"✅ La página CARGÓ y está lista ({det})."
    if manejables:
        return (
            f"⚠️ La página SIGUE CARGANDO: tras {segundos:.0f}s aún se estaba montando "
            f"(solo {manejables} elementos por ahora). Usa WAIT y vuelve a mirar el DOM "
            f"antes de decidir nada."
        )
    return (
        f"⚠️ La página NO ha terminado de cargar: tras {segundos:.0f}s todavía no hay "
        f"nada con lo que actuar. Es una pantalla de espera, no la página de verdad. "
        f"Usa WAIT y vuelve a mirar el DOM; no supongas lo que hay ni lo deduzcas de "
        f"una foto."
    )


def _hasta_donde_esperar(controller: Any) -> str:
    """`wait_until` para toda navegación: abrir, retroceder, avanzar y recargar.

    En remoto se espera solo hasta el "commit"; el asentamiento lo decide la página (ver
    `navigate`).
    """
    return "commit" if getattr(controller, "_remoto", None) is not None else "domcontentloaded"


async def navigate(controller: Any, url: str, task_context: str = "") -> str:
    """Navega a una URL con reintentos exponenciales, detección de CAPTCHA, 429, 503 y fallbacks."""
    from browser.commands.dom import huella_de
    original_url = url
    fallback_message = ""

    # Esquemas que el navegador abre tal cual (`file:` para la vista de rutas).
    # Una sola lista decide también si se antepone "https://" a la URL.
    ESQUEMAS_VALIDOS = ("http://", "https://", "about:", "file:")

    if url and len(url) > 4 and not url.startswith(ESQUEMAS_VALIDOS):
        logger.warning(f"URL sin scheme detectada: '{url}'. Añadiendo https://...")
        url = "https://" + url

    # En es.wikipedia.org se fija el idioma de la interfaz con `uselang=es`.
    # No se reescribe el subdominio: el idioma del artículo lo elige quien navega.
    if url and "es.wikipedia.org" in url.lower() and "uselang=" not in url.lower():
        url += ("&uselang=es" if "?" in url else "?uselang=es")
        logger.info(f"Fijando idioma de la interfaz de Wikipedia: {url}")

    if not (url and url.startswith(ESQUEMAS_VALIDOS)):
        logger.warning(f"URL inválida detectada: '{url}'. Aplicando fallback...")
        if "youtube" in task_context.lower() or "video" in task_context.lower():
            url = "https://www.youtube.com"
        else:
            url = "https://www.google.com"
        
        fallback_message = f"⚠️ ATENCIÓN: La URL que introdujiste ('{original_url}') es inválida o está incompleta. El sistema te ha redirigido automáticamente a una URL segura ('{url}') basándose en tu tarea.\n\n"

    max_attempts = 3
    delay = 1.5

    reloj = Reloj()
    for attempt in range(1, max_attempts + 1):
        try:
            logger.info(f"Navegando a (Intento {attempt}/{max_attempts}): {url}")
            if attempt > 1:
                console.print(f"[yellow]⚠️ Intento {attempt} de navegación a {url} tras fallo previo...[/yellow]")
            
            # En remoto se espera solo al "commit"; la página decide el asentamiento
            # (`_JS_ASENTAR_EN_LA_PAGINA`), con guardas si aún carga.
            remoto = getattr(controller, "_remoto", None) is not None
            try:
                resp = await controller.page.goto(url, wait_until=_hasta_donde_esperar(controller),
                                                  timeout=25000)
                reloj.marcar("abrir")
            except Exception as e:
                err_str = str(e)
                if "ERR_NAME_NOT_RESOLVED" in err_str:
                    return f" Error de DNS: El dominio '{url}' no existe o no se pudo resolver. Verifica la URL."
                elif "ERR_CONNECTION_REFUSED" in err_str:
                    return f" Conexión rechazada: El servidor en '{url}' está inactivo o rechaza la conexión."
                elif "net::ERR_BLOCKED_BY_CLIENT" in err_str or "blockedbyclient" in err_str:
                    return f"Seguridad activa: La URL '{url}' fue bloqueada por el Sistema de Seguridad de Atlas."
                
                if attempt == max_attempts:
                    raise e
                
                await asyncio.sleep(delay)
                delay *= 2
                continue

            # Recién abierta, cada `evaluate` agota su plazo en cola tras el JS de la página.
            # Por eso se lee todo en una sola pasada.
            status = 0
            try:
                status = int(resp.status) if resp is not None else 0
            except Exception:
                status = 0

            # En remoto no se espera a domcontentloaded: algunas páginas lo retrasan, y el
            # asentamiento lo decide la propia página.
            if not remoto:
                try:
                    await controller.page.wait_for_load_state("domcontentloaded", timeout=1000)
                except Exception:
                    pass
            reloj.marcar("estado")

            cargo, manejables, segundos = await esperar_a_que_sirva(controller.page, controller=controller)
            estado_de_carga = contar_como_cargo(cargo, manejables, segundos)
            reloj.marcar("asentar")

            lectura = await _leer_tras_asentar(controller)
            reloj.marcar("mirar")
            titulo_pag = str(lectura.get("titulo") or "")
            texto_pag = str(lectura.get("texto") or "")
            content_lower = (titulo_pag + " " + texto_pag).lower()

            from browser.commands.captcha import check_captcha
            captcha_msg = await check_captcha(controller, titulo=titulo_pag, texto=texto_pag,
                                              muro=lectura.get("muro"))
            if captcha_msg:
                logger.warning("¡Detección de CAPTCHA/Cloudflare activa y visible!")
                return captcha_msg

            if status == 429 or ("429" in content_lower and "too many requests" in content_lower):
                if attempt < max_attempts:
                    await asyncio.sleep(delay * 2)
                    continue
                return f" Error 429: Demasiadas solicitudes a '{url}'. Intenta más tarde."

            if status == 503 or ("503" in content_lower and ("service unavailable" in content_lower or "temporarily unavailable" in content_lower)):
                if attempt < max_attempts:
                    await asyncio.sleep(delay * 2)
                    continue
                return f"Error 503: Servicio no disponible en '{url}'."

            # La huella es la de `_esperar_dom_asentado` (dom.py), que salta la espera si nada
            # cambió. Mismo selector y mismos tres datos.
            if cargo and lectura.get("readyState") == "complete" and lectura.get("htmlLength"):
                try:
                    controller._huella_dom_asentado = huella_de(controller.page.url, lectura)
                    controller._ultimo_ready_state = "complete"
                except Exception:
                    pass
            logger.info(reloj.linea("NAVIGATE", f" | intento {attempt}"))
            if hasattr(controller, 'restore_thought'):
                asyncio.create_task(controller.restore_thought())
            await enfocar_pestana(controller.page)
                
            return f"{fallback_message} Navegación a '{url}' completada. {estado_de_carga}"

        except Exception as e:
            logger.error(f"Error en intento {attempt} navegando a {url}: {e}")
            if attempt == max_attempts:
                try:
                    from urllib.parse import urlparse
                    parsed = urlparse(url)
                    base_url = f"{parsed.scheme}://{parsed.netloc}"
                    if base_url != url and base_url.startswith("http"):
                        console.print(f"[orange3]⚠️ Fallback inteligente: Deep link rota. Navegando al dominio base: {base_url}[/orange3]")
                        await controller.page.goto(base_url, wait_until=_hasta_donde_esperar(controller), timeout=15000)
                        return f"Navegación parcial: No se pudo cargar '{url}', redirigido al dominio base '{base_url}'."
                except:
                    pass
                return f" Error crítico navegando a {url}: {e}"

async def enfocar_pestana(page: Any) -> None:
    """Trae la pestaña al frente en la ventana real del navegador.

    Cambiar `controller.page` no cambia la ventana: deben coincidir, porque el pensamiento
    flotante sigue a la ventana activa.
    """
    try:
        # Con plazo: traer la pestaña al frente no debe bloquear la navegación si el
        # túnel está parado.
        await asyncio.wait_for(page.bring_to_front(), timeout=5.0)
    except Exception as e:
        logger.debug(f"No se pudo traer la pestana al frente: {e}")


async def new_tab(controller: Any, url: Optional[str] = None) -> str:
    """Abre una pestaña nueva, navegando a `url` si se pasa; devuelve el resultado como texto."""
    try:
        if not url:
            url = "about:blank"
        elif not url.startswith("http"):
            url = "https://" + url
            
        pages = controller.context.pages
        if len(pages) == 1 and pages[0].url == "about:blank" and url == "about:blank":
            new_page = pages[0]
            logger.info("Reutilizando pestaña inicial vacía...")
        else:
            new_page = await controller.context.new_page()
            
                
        controller.page = new_page
        controller.interactive_elements.clear()
        await enfocar_pestana(new_page)

        if hasattr(controller, 'restore_thought'):
            asyncio.create_task(controller.restore_thought())

        total = len(controller.context.pages)
        cabecera = f"✅ Pestana abierta y al frente ({total} abiertas en total). Ya es la pestana activa. "
        if url == "about:blank":
            return cabecera + "Esta en blanco: NAVIGATE a la URL que toque."
        # Abre la URL con `navigate` (espera, captchas, 429/503). No hace falta un goto propio:
        # el título lo trae el DOM del turno.
        return cabecera + await navigate(controller, url)
    except Exception as e:
        logger.error(f"Error abriendo nueva pestaña: {e}")
        return f"❌ Error abriendo nueva pestaña: {e}"


async def close_tab(controller: Any) -> str:
    """Cierra la pestaña actual y vuelve a la anterior disponible. Devuelve el resultado como texto.
    """
    try:
        pages = controller.context.pages
        if len(pages) <= 1:
            return "⚠️ Solo hay una pestaña abierta. No se puede cerrar."
            
        current = controller.page
        idx = pages.index(current)
        new_idx = idx - 1 if idx > 0 else idx + 1
        controller.page = pages[new_idx]
        controller.interactive_elements.clear()

        await current.close()
        await enfocar_pestana(controller.page)
        return f"✅ Pestana cerrada. Ahora al frente: {await controller.page.title()}"
    except Exception as e:
        logger.error(f"Error cerrando pestaña: {e}")
        return f" Error cerrando pestaña: {e}"


async def switch_tab(controller: Any, index: int) -> str:
    """Cambia el foco a la pestaña del índice indicado (base 0). Devuelve el resultado como texto.
    """
    try:
        pages = controller.context.pages
        if index < 0 or index >= len(pages):
            return f" Índice de pestaña inválido. Hay {len(pages)} pestaña(s) (índice 0 a {len(pages)-1})."
            
        controller.page = pages[index]
        controller.interactive_elements.clear()
        await enfocar_pestana(controller.page)

        title = await controller.page.title()
        url = controller.page.url
        return f"✅ Pestana [{index}] activa y al frente: {title} | {url}"
    except Exception as e:
        logger.error(f"Error cambiando de pestaña: {e}")
        return f" Error cambiando de pestaña: {e}"


async def go_back(controller: Any) -> str:
    """Retrocede en el historial de navegación."""
    try:
        await controller.page.go_back(timeout=10000, wait_until=_hasta_donde_esperar(controller))
        estado = contar_como_cargo(*await esperar_a_que_sirva(controller.page, controller=controller))
        return f" Regresado a la página anterior. {estado}"
    except Exception as e:
        logger.error(f"Error retrocediendo en el historial: {e}")
        return f" Error retrocediendo: {e}"


async def go_forward(controller: Any) -> str:
    """Avanza en el historial de navegación."""
    try:
        await controller.page.go_forward(timeout=10000, wait_until=_hasta_donde_esperar(controller))
        estado = contar_como_cargo(*await esperar_a_que_sirva(controller.page, controller=controller))
        return f" Avanzado a la página siguiente. {estado}"
    except Exception as e:
        logger.error(f"Error avanzando en el historial: {e}")
        return f" Error avanzando: {e}"


async def refresh(controller: Any) -> str:
    """Recarga la página actual."""
    try:
        await controller.page.reload(wait_until=_hasta_donde_esperar(controller), timeout=15000)
        estado = contar_como_cargo(*await esperar_a_que_sirva(controller.page, controller=controller))
        return f" Página recargada. {estado}"
    except Exception as e:
        logger.error(f"Error recargando la página: {e}")
        return f" Error recargando: {e}"


@action_registry.register("NAVIGATE")
async def _cmd_navigate(controller: Any, action: dict, context: str) -> str:
    """Comando para navegar a una URL."""
    url = action.get("url") or action.get("target") or action.get("target_id") or action.get("value") or ""
    return await navigate(controller, url, task_context=context)


# `OPEN_TAB` se ofrece al agente; `NEW_TAB` se acepta por tolerancia.
@action_registry.register("OPEN_TAB")
@action_registry.register("NEW_TAB")
async def _cmd_open_tab(controller: Any, action: dict, context: str) -> str:
    """Abre una pestaña nueva, opcionalmente en una URL."""
    url = action.get("url") or action.get("value") or action.get("target")
    return await new_tab(controller, url)


@action_registry.register("CLOSE_TAB")
async def _cmd_close_tab(controller: Any, action: dict, context: str) -> str:
    """Comando para cerrar la pestaña actual."""
    return await close_tab(controller)


@action_registry.register("SWITCH_TAB")
async def _cmd_switch_tab(controller: Any, action: dict, context: str) -> str:
    """Comando para cambiar a una pestaña específica por índice."""
    try:
        val = action.get("index") or action.get("value") or action.get("target") or "0"
        index = int(str(val).strip())
    except (ValueError, TypeError):
        index = 0
    return await switch_tab(controller, index)


@action_registry.register("BACK")
async def _cmd_back(controller: Any, action: dict, context: str) -> str:
    """Comando para retroceder en el historial de navegación."""
    return await go_back(controller)


@action_registry.register("FORWARD")
async def _cmd_forward(controller: Any, action: dict, context: str) -> str:
    """Comando para avanzar en el historial de navegación."""
    return await go_forward(controller)


@action_registry.register("REFRESH")
async def _cmd_refresh(controller: Any, action: dict, context: str) -> str:
    """Comando para recargar la página."""
    return await refresh(controller)
