"""Interacción con la página: clics, escritura, formularios, teclas y desplazamientos."""

import logging
import asyncio
import unicodedata
from typing import Any, Optional
from rich.console import Console
from rich.markup import escape
from core.registry import (action_registry, execute_with_retry, resolucion_reciente, Reloj,
                           extract_target_id, resolve_frame_and_selector, SELECTOR_PULSABLE,
                           enmascarar_clave, es_campo_de_clave)
from browser.commands.dom import dom_extract, _plazo_marco, PASO_IDS
from browser.commands.form_utils import con_ayudas, JS_ES_CAMPO_DE_CLAVE
from browser.commands.js_loader import leer_js

console = Console()

logger = logging.getLogger('AtlasCommands')

from browser.commands.captcha import check_captcha

# `.type()` teclea letra a letra y cuenta en el timeout total. A partir de
# `_CARACTERES_PARA_FILL_EN_VEZ_DE_TYPE` caracteres se usa `.fill()`.
_CARACTERES_PARA_FILL_EN_VEZ_DE_TYPE = 300

# Multiplica los plazos con navegador remoto (tras el túnel). Con un plazo local, el fallo parece
# de la página, no de la distancia.
_FACTOR_PLAZO_REMOTO = 4


_JS_RATON_VIRTUAL = """() => {
    if (window.moveVirtualMouseAndClick) return;
    window.moveVirtualMouseAndClick = function(el) {
        return new Promise((resolve) => {
            if (!el) { resolve(false); return; }
            const rect = el.getBoundingClientRect();
            const x = rect.left + rect.width / 2;
            const y = rect.top + rect.height / 2;
            let cursor = document.getElementById('atlas-virtual-mouse');
            if (!cursor) {
                cursor = document.createElement('div');
                cursor.id = 'atlas-virtual-mouse';
                cursor.style.position = 'fixed';
                cursor.style.width = '24px';
                cursor.style.height = '24px';
                cursor.style.background = "url(\\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'%3E%3Cpath fill='black' stroke='white' stroke-width='2' d='M4.5,3V17.5L9.3,12.7L13.8,21.8L16.8,20.3L12.3,11.2L17.5,11.2L4.5,3Z'/%3E%3C/svg%3E\\") no-repeat";
                cursor.style.pointerEvents = 'none';
                cursor.style.zIndex = '2147483647';
                cursor.style.left = '50%';
                cursor.style.top = '50%';
                cursor.style.transform = 'translate(-2px, -2px)';
                cursor.style.transition = 'left 0.2s cubic-bezier(0.25, 0.8, 0.25, 1), top 0.2s cubic-bezier(0.25, 0.8, 0.25, 1)';
                document.body.appendChild(cursor);
            }
            cursor.style.display = 'block';
            setTimeout(() => {
                cursor.style.left = `${x}px`;
                cursor.style.top = `${y}px`;
                setTimeout(() => {
                    const clickEffect = document.createElement('div');
                    clickEffect.style.position = 'fixed';
                    clickEffect.style.left = `${x - 15}px`;
                    clickEffect.style.top = `${y - 15}px`;
                    clickEffect.style.width = '30px';
                    clickEffect.style.height = '30px';
                    clickEffect.style.border = '2px solid black';
                    clickEffect.style.borderRadius = '50%';
                    clickEffect.style.pointerEvents = 'none';
                    clickEffect.style.zIndex = '2147483647';
                    clickEffect.style.transition = 'transform 0.3s ease-out, opacity 0.3s ease-out';
                    clickEffect.style.transform = 'scale(0.1)';
                    clickEffect.style.opacity = '1';
                    document.body.appendChild(clickEffect);
                    
                    // Resolver inmediatamente cuando inicia la animación de ripple del clic
                    resolve(true);
                    
                    setTimeout(() => {
                        clickEffect.style.transform = 'scale(1.2)';
                        clickEffect.style.opacity = '0';
                        setTimeout(() => clickEffect.remove(), 300);
                    }, 50);
                    setTimeout(() => {
                        cursor.style.display = 'none';
                    }, 150);
                }, 200);
            }, 50);
        });
    };
}"""

# Se instala una vez por contexto con `add_init_script`, que lo reaplica en cada documento. Así
# cada clic no sube el script.


async def _asegurar_raton_instalado(ctrl) -> None:
    """Instala la animación del cursor en el navegador, una sola vez.

    El script de arranque solo se evalúa, así que lleva la llamada escrita; `evaluate` cubre el
    documento abierto ahora.
    """
    if getattr(ctrl, "_raton_instalado", False):
        return
    try:
        contexto = getattr(ctrl, "context", None)
        if contexto is not None:
            await contexto.add_init_script("(" + _JS_RATON_VIRTUAL + ")();")
    except Exception:
        pass
    try:
        await ctrl.page.evaluate(_JS_RATON_VIRTUAL)
    except Exception:
        pass
    ctrl._raton_instalado = True


def _navegador_remoto(controller: Any) -> bool:
    """True si el navegador corre en la PC del usuario, al otro lado del tunel."""
    try:
        return getattr(controller, "_remoto", None) is not None
    except Exception:
        return False


def _plazo(controller: Any, milisegundos: int) -> int:
    """El plazo de siempre, estirado cuando cada orden cruza el tunel."""
    return milisegundos * _FACTOR_PLAZO_REMOTO if _navegador_remoto(controller) else milisegundos


# Índice del primer visible entre los que casan, o -1. Se miran todos en un viaje; `is_visible()`
# uno a uno costaría uno por candidato.
_JS_INDICE_DEL_VISIBLE = """(els) => {
    for (let i = 0; i < els.length; i++) {
        const e = els[i];
        if (!e.getClientRects().length) continue;
        const s = getComputedStyle(e);
        if (s.visibility === 'hidden' || s.display === 'none') continue;
        return i;
    }
    return -1;
}"""


async def _el_que_se_ve(frame: Any, selector: str, sabido: Optional[dict], etiqueta: str,
                        total: Optional[int] = None):
    """Locator del primero visible de los que casan; si nada se ve o algo falla, el primero.

    `sabido` lo da la resolución del marco o None; con él no se cuenta ni se mira. Sin él,
    `count()`.
    """
    try:
        if total is None:
            total = sabido["n"] if sabido is not None else await frame.locator(selector).count()
        if total > 1:
            idx = sabido.get("visible", -1) if sabido is not None else -1
            if idx < 0:
                idx = await frame.locator(selector).evaluate_all(_JS_INDICE_DEL_VISIBLE)
            if idx is not None and idx >= 0:
                logger.info(f"[{etiqueta}] 💡 Seleccionado elemento visible en índice {idx} para '{selector}'")
                return frame.locator(selector).nth(idx)
    except Exception:
        pass
    return frame.locator(selector).first


# Camino corto para navegador remoto: un `evaluate` y CDP crudo, no una docena de órdenes por el
# túnel. None: sigue `click()` o `type_text()`.

# Busca por selector, también en los shadow root abiertos: extraer_dom.js pone ahí sus
# data-atlas-id, y `document.querySelector` no los ve.
_JS_BUSCAR = """    function buscar(sel) {
        let e = null;
        try { e = document.querySelector(sel); } catch (err) { return null; }
        if (e) return e;
        const raices = [document];
        for (let i = 0; i < raices.length; i++) {
            let todos;
            try { todos = raices[i].querySelectorAll('*'); } catch (err) { continue; }
            for (let j = 0; j < todos.length; j++) {
                if (!todos[j].shadowRoot) continue;
                raices.push(todos[j].shadowRoot);
                try {
                    const hallado = todos[j].shadowRoot.querySelector(sel);
                    if (hallado) return hallado;
                } catch (err) {}
            }
        }
        return null;
    }"""

# Aparta carteles de cookies; la lógica es la de `SmartExecutor.bypass_cookie_banners`. Con remoto
# va en el primer viaje del clic o la escritura.
JS_APARTAR_CARTELES = """() => {
                const contenedores = [
                    '[id*="cookie" i]', '[class*="cookie" i]',
                    '[id*="consent" i]', '[class*="consent" i]',
                    '[id*="gdpr" i]', '[class*="gdpr" i]',
                    '[id*="privacy" i]', '[class*="privacy" i]',
                    '.didomi-popup-container', '#didomi-notice',
                    '.onetrust-consent-sdk', '#onetrust-consent-sdk',
                    '#sp-cc', '.fc-consent-root',
                    'iframe[title*="consent" i]', 'iframe[src*="consent" i]'
                ];

                // Fórmulas completas de consentimiento. Se compara el texto entero del
                // botón contra esta lista, no si la contiene: así "Cookie policy" o
                // "Book a table" dejan de parecer un botón de aceptar.
                const formulas = new Set([
                    'aceptar', 'aceptar todo', 'aceptar todas', 'aceptar todas las cookies',
                    'aceptar y continuar', 'acepto', 'entendido', 'de acuerdo', 'vale',
                    'permitir', 'permitir todo', 'continuar', 'estoy de acuerdo',
                    'accept', 'accept all', 'accept all cookies', 'accept and continue',
                    'i accept', 'i agree', 'agree', 'allow', 'allow all', 'got it',
                    'ok', 'okay', 'yes', 'sí', 'si', 'understood', 'continue'
                ]);

                const esBotonDeVerdad = (el) => {
                    const tag = el.tagName;
                    if (tag === 'BUTTON') return true;
                    if (tag === 'INPUT') return ['submit', 'button'].includes(el.type);
                    if (el.getAttribute('role') === 'button') {
                        // Un <a role="button"> que apunta a otra página sigue siendo un
                        // enlace: pulsarlo nos saca de donde estamos.
                        const href = el.getAttribute('href');
                        return !href || href.startsWith('#') || href.startsWith('javascript:');
                    }
                    return false;
                };

                let disueltos = 0;
                for (const selector of contenedores) {
                    let elementos;
                    try { elementos = document.querySelectorAll(selector); } catch (e) { continue; }

                    for (const el of elementos) {
                        const rect = el.getBoundingClientRect();
                        if (rect.width === 0 || rect.height === 0) continue;

                        for (const btn of el.querySelectorAll('button, input, [role="button"]')) {
                            if (!esBotonDeVerdad(btn)) continue;
                            const texto = (btn.textContent || btn.value || '').toLowerCase().replace(/\\s+/g, ' ').trim();
                            if (formulas.has(texto)) { btn.click(); break; }
                        }

                        el.style.display = 'none';
                        el.style.pointerEvents = 'none';
                        disueltos++;
                    }
                }

                // Devolver el scroll si el cartel lo había bloqueado
                try {
                    for (const nodo of [document.documentElement, document.body]) {
                        if (getComputedStyle(nodo).overflow === 'hidden') nodo.style.overflow = 'auto';
                    }
                } catch (e) {}

                return disueltos;
            }"""


def _avisar_carteles(respuesta) -> None:
    """El mismo aviso que da el ejecutor cuando aparta carteles en local."""
    try:
        n = int((respuesta or {}).get("carteles") or 0)
    except Exception:
        n = 0
    if n > 0:
        console.print(f"[dim green]🛡️ Apartados {n} carteles de cookies.[/dim green]")


_JS_PUNTO_PARA_PULSAR = """(sel) => {
    // Los shadow root ABIERTOS cuentan: extraer_dom.js entra en ellos a poner
    // sus data-atlas-id, asi que un boton dentro de un componente web existe
    // para el agente aunque `document.querySelector` no lo vea.
""" + _JS_BUSCAR + """

    // Carteles de cookies fuera ANTES de mirar si el punto esta libre: el
    // ejecutor hacia esto en un viaje aparte antes de cada clic y escritura.
    const carteles = (""" + JS_APARTAR_CARTELES + """)();

    const el = buscar(sel);
    if (!el) return { ok: false, motivo: 'no existe' };

    try { el.scrollIntoView({ block: 'center', inline: 'center' }); } catch (e) {}
    // El cursor de mentira, en el MISMO viaje: antes era un `evaluate` aparte
    // que costaba 889-1381 ms medidos. Se dispara y no se espera.
    try { if (window.moveVirtualMouseAndClick) window.moveVirtualMouseAndClick(el); } catch (e) {}

    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return { ok: false, motivo: 'sin caja' };

    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') {
        return { ok: false, motivo: 'no se ve' };
    }

    // El punto tiene que estar DENTRO de la ventana: `Input.dispatchMouseEvent`
    // pulsa en coordenadas de ventana, y un punto fuera no le llega a nadie.
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) {
        return { ok: false, motivo: 'fuera de la ventana' };
    }

    // ¿Hay algo por encima? Si lo que responde en ese punto no es el elemento
    // ni algo suyo, es que algo lo tapa -- un cartel de cookies, un modal -- y
    // ahi hace falta Playwright, que sabe lidiar con eso.
    // Ojo con el shadow DOM: `document.elementFromPoint` devuelve el
    // ANFITRION, no el elemento de dentro, y `contains` no cruza la frontera de
    // la sombra. Sin esto, cualquier boton dentro de un componente web se daba
    // por tapado por su propio anfitrion y el camino corto se apartaba siempre.
    // Un `ShadowRoot` tiene su propio `elementFromPoint`, que si ve dentro.
    const raiz = el.getRootNode ? el.getRootNode() : document;
    let encima = null;
    try {
        encima = (raiz && raiz.elementFromPoint)
            ? raiz.elementFromPoint(x, y)
            : document.elementFromPoint(x, y);
    } catch (e) {}
    const esElMismo = encima === el
        || (el.contains && el.contains(encima))
        || (encima && encima.contains && encima.contains(el))
        || (raiz && raiz.host && encima === raiz.host);
    if (encima && !esElMismo) {
        return { ok: false, motivo: 'tapado', tapadoPor: (encima.tagName || '?') };
    }

    return { ok: true, x: x, y: y, tag: (el.tagName || '?'), carteles: carteles };
}"""

# Espera máxima por la respuesta del navegador en el camino corto (3 s); si no llega, se cae al
# camino normal.
_PLAZO_DIRECTO_SEG = 3.0


def _camino_directo_posible(controller: Any, frame: Any) -> bool:
    """Decide si el camino corto aplica: no en local ni fuera del marco principal (los eventos de
    ratón van en coordenadas de ventana).
    """
    if getattr(controller, "_remoto", None) is None:
        return False
    pagina = getattr(controller, "page", None)
    if pagina is None or frame is None:
        return False
    try:
        return frame is pagina or frame is pagina.main_frame
    except Exception:
        return False


async def _raton_por_cdp(sesion, x: float, y: float) -> None:
    """Lanza los tres eventos de ratón sin esperar uno a uno.

    `mouseMoved` va primero: algunos botones solo responden tras pasar el ratón. Llegan en orden
    porque cada `send` escribe en el mismo socket.
    """
    comun = {"x": x, "y": y, "button": "left", "clickCount": 1}
    await asyncio.gather(
        sesion.send("Input.dispatchMouseEvent", dict(comun, type="mouseMoved", clickCount=0)),
        sesion.send("Input.dispatchMouseEvent", dict(comun, type="mousePressed")),
        sesion.send("Input.dispatchMouseEvent", dict(comun, type="mouseReleased")),
    )


async def _sesion_cdp(controller: Any):
    """Sesión CDP de esta pestaña, abierta una vez y reutilizada mientras viva.

    Se guarda junto a la página para la que se abrió: si se navega a otra pestaña, ya no sirve.
    """
    pagina = getattr(controller, "page", None)
    contexto = getattr(controller, "context", None)
    if pagina is None or contexto is None:
        return None
    guardada = getattr(controller, "_sesion_cdp_clic", None)
    if guardada and guardada.get("pagina") is pagina:
        return guardada.get("sesion")
    try:
        sesion = await contexto.new_cdp_session(pagina)
    except Exception as e:
        logger.debug("[CLICK] no se pudo abrir sesion CDP: %s", e)
        return None
    try:
        controller._sesion_cdp_clic = {"pagina": pagina, "sesion": sesion}
    except Exception:
        pass
    return sesion


async def _clic_directo(controller: Any, frame: Any, selector: str) -> Optional[str]:
    """Pulsa en dos viajes. Devuelve None si no actúa; el clic sigue entonces por `element.click()`.

    None no es un fallo del clic: aquí no se hizo nada, y quien llama debe seguir por el camino
    normal.
    """
    if not _camino_directo_posible(controller, frame):
        return None

    try:
        punto = await asyncio.wait_for(
            frame.evaluate(_JS_PUNTO_PARA_PULSAR, selector), timeout=_PLAZO_DIRECTO_SEG)
    except Exception as e:
        logger.debug("[CLICK] el camino corto no pudo mirar la pagina: %s", e)
        return None

    if not isinstance(punto, dict) or not punto.get("ok"):
        motivo = (punto or {}).get("motivo") if isinstance(punto, dict) else "sin respuesta"
        logger.debug("[CLICK] camino corto descartado (%s); sigue el de siempre", motivo)
        return None
    _avisar_carteles(punto)

    sesion = await _sesion_cdp(controller)
    if sesion is None:
        return None

    try:
        await _raton_por_cdp(sesion, float(punto["x"]), float(punto["y"]))
    except Exception as e:
        # Si los eventos fallan a medias no se sabe si el clic llegó: lo hace el camino normal. La
        # sesión se descarta.
        logger.debug("[CLICK] fallaron los eventos de raton: %s", e)
        try:
            controller._sesion_cdp_clic = None
        except Exception:
            pass
        return None

    logger.debug("[CLICK] camino corto: pulsado <%s> en (%.0f, %.0f)",
                 punto.get("tag"), punto["x"], punto["y"])
    return "ok"


# Tipos de `<input>` en los que se escribe texto. Los demás (checkbox, file, date,
# color...) siguen por el camino de siempre.
_TIPOS_DE_TEXTO = "text,search,email,url,tel,number,password"

_JS_CAMPO_PARA_ESCRIBIR = """(args) => {
    const sel = args.sel;
    const tiposTexto = args.tipos.split(',');

""" + _JS_BUSCAR + JS_ES_CAMPO_DE_CLAVE + """

    // Carteles de cookies fuera ANTES de mirar si el punto esta libre: el
    // ejecutor hacia esto en un viaje aparte antes de cada clic y escritura.
    const carteles = (""" + JS_APARTAR_CARTELES + """)();

    const el = buscar(sel);
    if (!el) return { ok: false, motivo: 'no existe' };

    const tag = (el.tagName || '').toUpperCase();
    let esTexto = false;
    if (tag === 'TEXTAREA') esTexto = true;
    else if (tag === 'INPUT') {
        const tipo = (el.getAttribute('type') || 'text').toLowerCase();
        esTexto = tiposTexto.indexOf(tipo) >= 0;
    }
    if (!esTexto) return { ok: false, motivo: 'no es un campo de texto: ' + tag };
    if (el.disabled || el.readOnly) return { ok: false, motivo: 'deshabilitado o solo lectura' };

    try { el.scrollIntoView({ block: 'center', inline: 'center' }); } catch (e) {}

    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return { ok: false, motivo: 'sin caja' };
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') {
        return { ok: false, motivo: 'no se ve' };
    }
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) {
        return { ok: false, motivo: 'fuera de la ventana' };
    }

    const raiz = el.getRootNode ? el.getRootNode() : document;
    let encima = null;
    try {
        encima = (raiz && raiz.elementFromPoint)
            ? raiz.elementFromPoint(x, y) : document.elementFromPoint(x, y);
    } catch (e) {}
    const esElMismo = encima === el
        || (el.contains && el.contains(encima))
        || (encima && encima.contains && encima.contains(el))
        || (raiz && raiz.host && encima === raiz.host);
    if (encima && !esElMismo) {
        return { ok: false, motivo: 'tapado', tapadoPor: (encima.tagName || '?') };
    }
    return { ok: true, x: x, y: y, tag: tag, valorPrevio: (el.value || ''), carteles: carteles,
             clave: __esCampoDeClave(el) };
}"""

# Selecciona lo que hubiera, para que el texto nuevo lo sustituya. `select()` no dispara eventos:
# el `input` lo lanza `Input.insertText`.
_JS_SELECCIONAR_TODO = """(sel) => {
""" + _JS_BUSCAR + """
    const el = buscar(sel);
    if (!el) return false;
    try { el.focus(); } catch (e) {}
    try { if (el.select) el.select(); } catch (e) {}
    return true;
}"""

# Lee el valor de un campo, también en componentes web. FILL_FORM tiene su propia
# `_JS_LEER_VALOR_DE_CAMPO`: al importar, los nombres se pisan.
_JS_LEER_VALOR = """(sel) => {
""" + _JS_BUSCAR + """
    const el = buscar(sel);
    return el ? (el.value == null ? null : String(el.value)) : null;
}"""


async def _enter_por_cdp(sesion) -> None:
    """Enter de verdad: keyDown y keyUp en un viaje.

    El `text: "\\r"` del keyDown es lo que envía el formulario; sin él la web no oye el envío.
    """
    base = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}
    await asyncio.gather(
        sesion.send("Input.dispatchKeyEvent", dict(base, type="keyDown", text="\r", unmodifiedText="\r")),
        sesion.send("Input.dispatchKeyEvent", dict(base, type="keyUp")),
    )


# Pausa entre letras al teclear por CDP, no menor de 20 ms: en Windows, `asyncio.sleep` no baja de
# unos 16 ms.
_PASO_DE_TECLEO_SEG = 0.02
_TOPE_DE_TECLEO_SEG = 0.6


async def _teclear_por_cdp(sesion, texto: str) -> None:
    """Teclea el texto a la vista en un viaje por CDP.

    Las letras van sin esperar una a una: el canal las aplica en orden y disparan
    beforeinput/input. Si una falla, falla todo el tecleo y quien llama se aparta.
    """
    if not texto:
        return
    tandas = max(1, int(_TOPE_DE_TECLEO_SEG / _PASO_DE_TECLEO_SEG))
    largo = -(-len(texto) // tandas)          # letras por orden, redondeando arriba
    trozos = [texto[i:i + largo] for i in range(0, len(texto), largo)]
    en_vuelo = []
    for i, trozo in enumerate(trozos):
        en_vuelo.append(asyncio.ensure_future(sesion.send("Input.insertText", {"text": trozo})))
        if i < len(trozos) - 1:
            await asyncio.sleep(_PASO_DE_TECLEO_SEG)
    for r in await asyncio.gather(*en_vuelo, return_exceptions=True):
        if isinstance(r, BaseException):
            raise r


async def _escritura_directa(controller: Any, frame: Any, selector: str, texto: str,
                   pulsar_enter: bool, clave: bool) -> Optional[str]:
    """Escribe el texto a la vista en seis viajes. Devuelve None si se aparta del camino corto.

    `clave`: el destino es un campo de contraseña (ver `es_campo_de_clave`).
    """
    if not _camino_directo_posible(controller, frame):
        return None

    try:
        campo = await asyncio.wait_for(
            frame.evaluate(_JS_CAMPO_PARA_ESCRIBIR, {"sel": selector, "tipos": _TIPOS_DE_TEXTO}),
            timeout=_PLAZO_DIRECTO_SEG)
    except Exception as e:
        logger.debug("[TYPE] el camino corto no pudo mirar la pagina: %s", e)
        return None
    if not isinstance(campo, dict) or not campo.get("ok"):
        motivo = campo.get("motivo") if isinstance(campo, dict) else "sin respuesta"
        logger.debug("[TYPE] camino corto descartado (%s); sigue el de siempre", motivo)
        return None
    _avisar_carteles(campo)
    # Si el mapa o la propia página dicen que es una contraseña, lo escrito no sale
    # en el log ni en el resultado; solo se devuelve su longitud.
    oculto = clave or bool(campo.get("clave"))

    sesion = await _sesion_cdp(controller)
    if sesion is None:
        return None

    try:
        # Clic de ratón real en el campo: algunas webs (YouTube) solo despliegan la búsqueda con un
        # clic; `el.focus()` no basta siempre.
        await _raton_por_cdp(sesion, float(campo["x"]), float(campo["y"]))
        # Marcar lo que hubiera, para sustituirlo en vez de anadirle.
        if not await asyncio.wait_for(frame.evaluate(_JS_SELECCIONAR_TODO, selector), timeout=_PLAZO_DIRECTO_SEG):
            return None
        await _teclear_por_cdp(sesion, texto)
    except Exception as e:
        # Si falla a medias no se sabe qué quedó escrito; el camino completo lee el campo.
        logger.debug("[TYPE] fallo el camino corto a medias: %s", e)
        try:
            controller._sesion_cdp_clic = None
        except Exception:
            pass
        return None

    # Si la web transforma o rechaza el valor, lo revisa el camino completo antes de Enter.
    try:
        valor = await asyncio.wait_for(frame.evaluate(_JS_LEER_VALOR, selector), timeout=_PLAZO_DIRECTO_SEG)
    except Exception:
        valor = None
    if valor is not None and valor.strip() != texto.strip():
        ver = enmascarar_clave if oculto else repr
        logger.debug("[TYPE] el campo quedo con %s en vez de %s; sigue el de siempre",
                     ver(valor), ver(texto))
        return None

    escrito = (f"{enmascarar_clave(texto)} en el campo de contraseña" if oculto
               else f"'{texto}' en el campo")
    if pulsar_enter:
        try:
            await _enter_por_cdp(sesion)
        except Exception as e:
            logger.debug("[TYPE] fallo el Enter del camino corto: %s", e)
            try:
                controller._sesion_cdp_clic = None
            except Exception:
                pass
            return None
        return (f"✅ Escrito {escrito} y pulsado Enter. "
                f"Comprueba en el DOM qué ha hecho la página con eso.")
    return f"✅ Escrito {escrito}."


async def click(controller: Any, target_id: str) -> str:
    reloj = Reloj()
    captcha_msg = await check_captcha(controller)
    if captcha_msg:
        return captcha_msg

    # La repetición la vigila `core/orchestrator.py`. La URL previa al clic sirve a `_logic` para
    # distinguir un fallo por navegación de otro real.
    current_url = controller.page.url if (controller.page and not controller.page.is_closed()) else ""

    async def _logic(ctrl, frame, selector):
        reloj.marcar("resolver")

        # Si la resolución reciente ve un visible, se ahorran esperas; si no (más de dos segundos o
        # otro selector), se pregunta al marco.
        sabido = resolucion_reciente(ctrl, selector)

        if sabido is None or sabido.get("visible", -1) < 0:
            try:
                await frame.wait_for_selector(selector, state="visible", timeout=_plazo(ctrl, 2000))
            except Exception:
                pass
        reloj.marcar("esperar")

        # Si la cuenta falla se asume un elemento: `.first` lo resuelve más abajo.
        count = 1
        try:
            count = (sabido["n"] if sabido is not None
                     else await frame.locator(selector).count())
            if count == 0:
                info = { "exists": False }
            elif _navegador_remoto(ctrl) and not logger.isEnabledFor(logging.DEBUG):
                # El diagnóstico completo es solo para el log: pedirlo cuesta un viaje extra al
                # navegador remoto. Aquí basta el `count` ya obtenido.
                info = {"exists": count > 0}
                if not info["exists"]:
                    console.print(f"[bold red]❌ [Click] El selector '{escape(selector)}' no existe en el DOM.[/bold red]")
                    return f"❌ Error: El elemento con selector '{selector}' no existe en el DOM actual."
            else:
                info = await frame.locator(selector).first.evaluate("""(el) => {
                    if (!el) return { exists: false };
                    const rect = el.getBoundingClientRect();
                    const style = window.getComputedStyle(el);
                    
                    // Elemento en la coordenada central para ver si está tapado
                    const centerX = rect.left + rect.width / 2;
                    const centerY = rect.top + rect.height / 2;
                    let topElement = null;
                    if (centerX >= 0 && centerY >= 0 && centerX <= window.innerWidth && centerY <= window.innerHeight) {
                        const topEl = document.elementFromPoint(centerX, centerY);
                        if (topEl) {
                            topElement = {
                                tagName: topEl.tagName,
                                id: topEl.id,
                                className: topEl.className,
                                atlasId: topEl.getAttribute('data-atlas-id')
                            };
                        }
                    }
                    
                    return {
                        exists: true,
                        tagName: el.tagName,
                        id: el.id,
                        className: el.className,
                        innerText: el.innerText ? el.innerText.substring(0, 100) : '',
                        outerHTML: el.outerHTML ? el.outerHTML.substring(0, 200) : '',
                        visible: rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0',
                        rect: { x: rect.left, y: rect.top, width: rect.width, height: rect.height },
                        display: style.display,
                        visibility: style.visibility,
                        opacity: style.opacity,
                        topElement: topElement
                    };
                }""")
            
            if not info or not info.get("exists"):
                console.print(f"[bold red]❌ [Click Diagnostic] El selector '{escape(selector)}' no existe en el DOM.[/bold red]")
                return f"❌ Error: El elemento con selector '{selector}' no existe en el DOM actual."
            elif "tagName" not in info:
                # En remoto basta saber que existe; no se pide `tagName`, que el diagnóstico
                # necesita.
                pass
            else:
                console.print(f"[bold cyan]🔍 [Click Diagnostic] Diagnóstico de Elemento '{escape(selector)}':[/bold cyan]")
                console.print(f"   • Tag: [green]{info['tagName']}[/green] | ID: '{info['id']}' | Class: '{info['className']}'")
                console.print(f"   • Texto visible: [yellow]'{info['innerText']}'[/yellow]")
                console.print(f"   • Rectángulo: {info['rect']}")
                console.print(f"   • Estilos CSS: display={info['display']}, visibility={info['visibility']}, opacity={info['opacity']} (¿Visible?: {info['visible']})")
                if info.get("topElement"):
                    top_desc = f"[magenta]{info['topElement']['tagName']}[/magenta] (ID: '{info['topElement']['id']}', Class: '{info['topElement']['className']}')"
                    if info['topElement']['atlasId']:
                        top_desc += f" [cyan]data-atlas-id: {info['topElement']['atlasId']}[/cyan]"
                    console.print(f"   • Elemento más superficial en el centro: {top_desc}")
                console.print(f"   • HTML completo (truncado): [dim]'{info['outerHTML']}'[/dim]")
        except Exception as e:
            logger.warning(f"No se pudo realizar el diagnóstico del elemento: {e}")
        reloj.marcar("mirar")

        try:
            try:
                element = frame.locator(selector).first
                await _asegurar_raton_instalado(ctrl)
                if _navegador_remoto(ctrl):
                    # En remoto el cursor lo pinta `_clic_directo`, en el mismo `evaluate` que
                    # busca.
                    pass
                else:
                    await element.scroll_into_view_if_needed(timeout=_plazo(ctrl, 500))
                    await element.evaluate("el => window.moveVirtualMouseAndClick(el)")
            except Exception as e:
                logger.debug(f"Cursor virtual omitido o falló el scroll de la animación (procediendo con click real): {e}")
            reloj.marcar("raton")

            logger.debug(f"[CLICK] 🎯 Intentando click físico en '{selector}'...")
            
            # El primero visible; lo comparte TYPE (`_el_que_se_ve`).
            element = await _el_que_se_ve(frame, selector, sabido, "CLICK", total=count)
            reloj.marcar("elegir")

            try:
                # Camino corto por CDP; None ante cualquier duda. No `.click()` de Playwright:
                # espera un rectángulo quieto, y un animado nunca lo está.
                if await _clic_directo(ctrl, frame, selector) is None:
                    # Con 1500 ms el `.click()` se agota por el túnel y cae en el camino de
                    # emergencia, que pulsa por JS sin comprobar visible ni tapado.
                    await element.click(timeout=_plazo(ctrl, 1500))
                reloj.marcar("pulsar")
                logger.debug("[CLICK] ✅ Click físico exitoso.")
                await asyncio.sleep(0.1)
                
                url_tras_click = ctrl.page.url
                # En remoto no se pide el título: va en el DOM del siguiente turno y pedirlo cuesta
                # un viaje.
                title = "(en el DOM del siguiente turno)"
                if not _navegador_remoto(ctrl):
                    try:
                        title = await ctrl.page.title()
                    except Exception:
                        title = "N/A"
                return f"✅ Click físico exitoso en '{selector}'. URL actual: {url_tras_click} | Título: '{title}'"
            except Exception as click_err:
                # Un clic puede navegar y Playwright lo da por fallido aunque haya funcionado:
                # `parece_navegacion` reconoce ese error por el mensaje.
                mensaje_err = str(click_err).lower()
                parece_navegacion = (
                    "context was destroyed" in mensaje_err
                    or "navigation" in mensaje_err
                    or "frame was detached" in mensaje_err
                )
                if parece_navegacion:
                    await asyncio.sleep(0.3)  # dar tiempo a que la página nueva asiente
                    url_ahora = ctrl.page.url if (ctrl.page and not ctrl.page.is_closed()) else current_url
                    if url_ahora != current_url:
                        try:
                            title = await ctrl.page.title()
                        except Exception:
                            title = "N/A"
                        logger.debug("[CLICK] ✅ El click disparó una navegación real "
                                     "(el contexto murió a mitad del click); se da por exitoso.")
                        return (f"✅ Click físico exitoso en '{selector}' (disparó una "
                                f"navegación). URL actual: {url_ahora} | Título: '{title}'")

                logger.debug(f"[CLICK] ⚠️ Click físico falló ({type(click_err).__name__}). Activando CLICK HÍBRIDO (Estilo Atlas)...")

                try:
                    clicked = await frame.locator(selector).first.evaluate("""(e) => {
                        try {
                            if (!e) return { success: false, reason: 'elemento_no_encontrado' };

                            // Colección de posibles targets alternativos (el principal primero)
                            const targets = [e];

                            // Encontrar el enlace o href del elemento principal o su ancestro más cercano
                            let mainLink = e.tagName === 'A' ? e : e.closest('a');
                            let href = mainLink ? mainLink.getAttribute('href') : null;

                            if (href) {
                                // 1. Buscar otros elementos que apunten al mismo href (ej: título o miniatura hermanos)
                                let cleanHref = href.split('&')[0]; 
                                document.querySelectorAll('a[href]').forEach(a => {
                                    let aHref = a.getAttribute('href');
                                    if (aHref && aHref.split('&')[0] === cleanHref && a !== e && a !== mainLink) {
                                        targets.push(a);
                                    }
                                });
                            }

                            // 2. Si no hay href directo, buscar dentro del mismo contenedor común (ej. tarjeta de video)
                            const containerSelectors = 'ytd-video-renderer, ytd-rich-item-renderer, ytd-compact-video-renderer, article, li, [role="listitem"], .card, .item';
                            let cardContainer = e.closest(containerSelectors);
                            if (cardContainer) {
                                cardContainer.querySelectorAll('a, button, [role="button"]').forEach(el => {
                                    if (!targets.includes(el)) {
                                        targets.push(el);
                                    }
                                });
                            }

                            // Intentar hacer clic secuencialmente en los targets coleccionados hasta que uno funcione
                            let lastError = 'ninguno_funciono';
                            for (let target of targets) {
                                try {
                                    target.scrollIntoView({behavior: 'instant', block: 'center', inline: 'center'});
                                    
                                    if (typeof target.click === 'function') {
                                        target.click();
                                        return { 
                                            success: true, 
                                            method: 'native_click', 
                                            targetTagName: target.tagName, 
                                            targetText: (target.innerText || '').substring(0, 50) 
                                        };
                                    }
                                    
                                    const evObj = new MouseEvent('click', {
                                        bubbles: true,
                                        cancelable: true,
                                        view: window,
                                        buttons: 1
                                    });
                                    target.dispatchEvent(evObj);
                                    return { 
                                        success: true, 
                                        method: 'dispatch_event', 
                                        targetTagName: target.tagName, 
                                        targetText: (target.innerText || '').substring(0, 50) 
                                    };
                                } catch (err) {
                                    lastError = err.message;
                                }
                            }
                            return { success: false, reason: lastError };
                        } catch(err) {
                            return { success: false, reason: err.message };
                        }
                    }""", timeout=_plazo(ctrl, 3000))

                    if clicked.get('success'):
                        logger.debug(f"[CLICK] ✅ CLICK HÍBRIDO EXITOSO: Click JS funcionó (método: {clicked.get('method')}, tag: {clicked.get('targetTagName')})")
                        await asyncio.sleep(0.2)

                        url_tras_hibrido = ctrl.page.url
                        try:
                            title = await ctrl.page.title()
                        except Exception:
                            title = "N/A"
                        return f"✅ Click realizado con éxito (Estilo Atlas - Click JS) en '{selector}'. URL actual: {url_tras_hibrido} | Título: '{title}'"
                    else:
                        logger.error(f"[CLICK] ❌ CLICK HÍBRIDO FALLÓ: {clicked.get('reason')}")
                        # El mensaje no sugiere DOM_EXTRACT: lo ejecuta el sistema antes de cada
                        # turno y el agente no puede llamarlo.
                        return (
                            f"❌ No se encontró el elemento [{target_id}]. El DOM que te llega "
                            f"cada turno ya es el de ahora: coge un ID de esa lectura, o busca "
                            f"lo que necesitas con SEARCH."
                        )
                except Exception as eval_err:
                    logger.error(f"[CLICK] ❌ Error en click híbrido: {type(eval_err).__name__}: {str(eval_err)[:100]}")
                    return f"❌ Error crítico en click híbrido: {str(eval_err)[:50]}"
        except Exception as outer_e:
            logger.error(f"[CLICK] ❌ ERROR GENERAL: {type(outer_e).__name__}: {str(outer_e)[:100]}")
            return f"❌ Error ejecutando click: {str(outer_e)[:50]}"

    result = await execute_with_retry(controller, _logic, target_id)
    reloj.marcar("cerrar")
    logger.info(reloj.linea("CLICK", f" | {target_id}"))
    return result


async def double_click(controller: Any, target_id: str) -> str:
    async def _logic(ctrl, frame, selector):
        # Los plazos pasan por `_plazo`, que los estira por el túnel. Lo mismo aplica a
        # clic derecho, hover, limpiar, seleccionar, marcar, subir y arrastrar.
        await frame.wait_for_selector(selector, state="visible", timeout=_plazo(ctrl, 5000))
        await frame.dblclick(selector, timeout=_plazo(ctrl, 5000))
        return "✅ Doble click realizado."
    return await execute_with_retry(controller, _logic, target_id)


async def right_click(controller: Any, target_id: str) -> str:
    async def _logic(ctrl, frame, selector):
        await frame.click(selector, button="right", timeout=_plazo(ctrl, 5000))
        return "✅ Clic derecho realizado."
    return await execute_with_retry(controller, _logic, target_id)


async def hover(controller: Any, target_id: str) -> str:
    async def _logic(ctrl, frame, selector):
        element = frame.locator(selector).first
        await element.hover(timeout=_plazo(ctrl, 5000))
        
        # Inyectar eventos de puntero nativos de JS para asegurar la propagación en SPAs
        await frame.locator(selector).first.evaluate("""(e) => {
            if (e) {
                e.dispatchEvent(new MouseEvent('mouseover', { bubbles: true, cancelable: true }));
                e.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true, cancelable: true }));
                e.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, cancelable: true }));
                e.dispatchEvent(new PointerEvent('pointerenter', { bubbles: true, cancelable: true }));
            }
        }""")
        
        await asyncio.sleep(0.2)
        return "✅ Hover realizado y eventos de puntero inyectados para abrir submenús dinámicos."
    return await execute_with_retry(controller, _logic, target_id)


async def type_text(controller: Any, target_id: str, text: str, press_enter: bool = True) -> str:
    reloj = Reloj()
    # Si la lectura previa dice que el destino es una contraseña, el texto no sale en ningún
    # mensaje (`es_campo_de_clave`). `_logic` lo recomprueba.
    clave = es_campo_de_clave(controller, target_id)
    captcha_msg = await check_captcha(controller)
    if captcha_msg:
        return captcha_msg

    # La repetición de acciones la vigila el orquestador, no este módulo (ver `click`).

    async def _logic(ctrl, frame, selector, text_val, do_enter):
        # Todo va al primer visible; un selector puede casar con varios. Con resolución reciente no
        # se espera: `wait_for_selector` mira solo al primero.
        sabido = resolucion_reciente(ctrl, selector)
        if sabido is None or sabido.get("visible", -1) < 0:
            # Plazo por `_plazo`, para estirarlo por el túnel.
            await frame.wait_for_selector(selector, timeout=_plazo(ctrl, 5000), state="visible")
        element = await _el_que_se_ve(frame, selector, sabido, "TYPE")
        
        info = await element.evaluate(con_ayudas("""
        __AYUDAS_DE_FORMULARIO__
        (e) => {
            if (!e) return null;
            const inputType = (e.getAttribute('type') || '').toLowerCase();
            const nonEditableInputTypes = ['submit', 'button', 'reset', 'image', 'radio', 'checkbox', 'file'];
            const isEditableInput = e.tagName === 'INPUT' && !nonEditableInputTypes.includes(inputType);
            return {
                tagName: e.tagName,
                inputType: inputType,
                isEditable: isEditableInput || e.tagName === 'TEXTAREA' || e.isContentEditable || e.getAttribute('role') === 'combobox' || e.getAttribute('role') === 'textbox',
                esContentEditable: !!e.isContentEditable,
                // Cómo se llama el campo: es lo que permite distinguir después un
                // buscador de la caja de escribir un mensaje. Se prueba por orden
                // de fiabilidad. `aria-label` primero porque es lo que usan las
                // apps de chat, donde el campo no tiene <label> ninguno; el
                // `<label>` de verdad se pregunta al ayudante que ya lo sabe leer
                // (ver browser/commands/form_utils.py), que devuelve un objeto.
                etiqueta: (() => {
                    const et = __etiquetaDeCampo(e) || {};
                    const candidatos = [
                        e.getAttribute('aria-label'),
                        e.getAttribute('placeholder'),
                        et.propia,
                        e.getAttribute('title'),
                        e.getAttribute('name')
                    ];
                    for (const c of candidatos) {
                        const t = (c || '').replace(/\\s+/g, ' ').trim();
                        if (t) return t.substring(0, 60);
                    }
                    return '';
                })(),
                value: e.value,
                clave: __esCampoDeClave(e)
            };
        }"""))
        
        if not info:
            return f"❌ No se encontró el elemento con selector: {selector}"

        # Una contraseña nunca se repite: ni en el log, ni en la consola, ni en lo que vuelve
        # al modelo. De ella solo se informa su longitud.
        oculto = bool(info.get('clave')) or es_campo_de_clave(ctrl, target_id, info.get('etiqueta'))

        def sin_la_clave(error: Exception) -> str:
            # Playwright copia el texto en su traza: `fill("...")`, `type("...")`.
            detalle = str(error)
            return detalle.replace(text_val, enmascarar_clave(text_val)) if oculto and text_val else detalle
 
        if info['tagName'] == 'SELECT':
            logger.info(f"  🎯 TYPE detectó un SELECT. Redirigiendo a selección de opción: '{text}'")
            # Como SELECT, usa `_elegir_en_select`. No disparar `change` ni `input` a mano:
            # Playwright ya los dispara y el manejador correría dos veces.
            return await _elegir_en_select(ctrl, frame, selector, text_val)
 
        if not info['isEditable']:
            is_button = await element.evaluate("""(e) => {
                if (!e) return false;
                return e.tagName === 'BUTTON' || (e.tagName === 'INPUT' && ['submit', 'button', 'reset'].includes(e.type));
            }""")
            if is_button:
                nearby_input_sel = await element.evaluate("""(btn) => {
                    if (!btn) return null;
                    const form = btn.closest('form') || btn.parentElement;
                    const input = form?.querySelector('input[type="text"], input[type="search"], textarea');
                    if (input && input.getAttribute('data-atlas-id')) {
                        const id = input.getAttribute('data-atlas-id');
                        return id.startsWith('atlas-') ? `[data-atlas-id="${id}"]` : `[data-atlas-id="atlas-${id}"]`;
                    }
                    return null;
                }""")
                
                if nearby_input_sel:
                    logger.warning(f"⚠️ Auto-corrección TYPE: El ID [{target_id}] era un botón. Redirigiendo a {nearby_input_sel}.")
                    try:
                        await frame.fill(nearby_input_sel, "", timeout=_plazo(ctrl, 5000))
                        if len(text_val) > _CARACTERES_PARA_FILL_EN_VEZ_DE_TYPE:
                            await frame.fill(nearby_input_sel, text_val, timeout=_plazo(ctrl, 5000))
                        else:
                            if _navegador_remoto(ctrl):
                                # Teclear letra a letra por el túnel es inviable; ver
                                # `_FACTOR_PLAZO_REMOTO`.
                                await frame.fill(nearby_input_sel, text_val,
                                                 timeout=_plazo(ctrl, 5000))
                            else:
                                await frame.type(nearby_input_sel, text_val, delay=10, timeout=5000)
                        if do_enter:
                            await frame.press(nearby_input_sel, "Enter")
                        return f"⚠️ Auto-corrección: el ID [{target_id}] era un botón. Se escribió en el campo de texto del mismo formulario."
                    except Exception as e:
                        logger.error(f"Error en auto-corrección TYPE: {sin_la_clave(e)}")
 
                return f"❌ El elemento [{target_id}] es un botón. Usa el comando CLICK en lugar de TYPE."
            logger.info(f"⚠️ El elemento [{target_id}] con selector '{selector}' no es un campo de texto editable. Intentando activarlo mediante CLICK...")
            try:
                await element.click(timeout=_plazo(ctrl, 2000))
                await asyncio.sleep(0.5) # Esperar a que se abra el panel de búsqueda
            except Exception as click_err:
                logger.warning(f"Fallo al cliquear elemento no editable: {click_err}")
                
            # Tras el clic: el elemento con foco o, si no hay, el campo editable visible más
            # cercano. Sin selectores de ningún sitio concreto.
            campo_desplegado = await frame.evaluate("""(sel) => {
""" + _JS_BUSCAR + """
                const editable = (n) => !!n && (n.tagName === 'INPUT' || n.tagName === 'TEXTAREA'
                                                || n.isContentEditable);
                const visible = (n) => {
                    const r = n.getBoundingClientRect();
                    const s = window.getComputedStyle(n);
                    return r.width > 0 && r.height > 0 && s.display !== 'none'
                           && s.visibility !== 'hidden';
                };
                const marcar = (n) => {
                    if (!n) return null;
                    let id = n.getAttribute('data-atlas-id');
                    if (!id) {
                        id = 'atlas-desplegado-' + Date.now();
                        n.setAttribute('data-atlas-id', id);
                    }
                    return `[data-atlas-id="${id}"]`;
                };

                // 1. Lo normal: al desplegarse, el campo se lleva el foco.
                if (editable(document.activeElement) && visible(document.activeElement)) {
                    return marcar(document.activeElement);
                }

                // 2. Si no, el editable visible más cercano al que se pulsó.
                const origen = buscar(sel);
                const centro = origen ? origen.getBoundingClientRect() : null;
                let mejor = null, mejorDistancia = Infinity;
                for (const n of document.querySelectorAll('input, textarea, [contenteditable="true"]')) {
                    if (!editable(n) || !visible(n)) continue;
                    if (n.disabled || n.readOnly) continue;
                    if (!centro) { return marcar(n); }
                    const r = n.getBoundingClientRect();
                    const d = Math.hypot(r.left - centro.left, r.top - centro.top);
                    if (d < mejorDistancia) { mejorDistancia = d; mejor = n; }
                }
                return marcar(mejor);
            }""", selector)

            if not campo_desplegado:
                return (
                    f"❌ El elemento [{target_id}] no es un campo de texto, y tras pulsarlo no "
                    f"apareció ninguno. Mira el DOM actualizado: puede que lo que se abriera "
                    f"sea un menú, o que el campo esté en otro sitio."
                )
            logger.info(f"[TYPE] El campo real apareció tras el clic: '{campo_desplegado}'")
            selector = campo_desplegado
            element = await _el_que_se_ve(frame, selector, None, "TYPE")
            
        try:
            # `element` ya está elegido al inicio de `_logic`: no se vuelve a buscar, porque cada
            # `is_visible()` sería un viaje por el túnel.
            if info.get('esContentEditable'):
                # Editores tipo Lexical, Draft o Quill: `fill()` y `type()` agotan el timeout;
                # enfocar y teclear sí funciona.
                # Medido en WhatsApp Web: `Locator.type: Timeout 5000ms exceeded`
                await element.click(timeout=_plazo(ctrl, 5000))
                await ctrl.page.keyboard.press("Control+A")
                await ctrl.page.keyboard.press("Delete")
                # Sin retardo entre teclas. En remoto, `insert_text` dispara `beforeinput` e
                # `input` (`insertText`), que escuchan los editores; `fill()` no.
                if _navegador_remoto(ctrl):
                    await ctrl.page.keyboard.insert_text(text_val)
                else:
                    await ctrl.page.keyboard.type(text_val)

                # Espera al texto completo antes de enviar, no a un plazo fijo, que dejaría pasar
                # un mensaje cortado. Si deja de avanzar, se corta.
                escrito = await _esperar_texto_completo(element, text_val)
                puesto = _texto_util(escrito)
                pedido = _texto_util(text_val)
                # De una contraseña solo se dice cuánto mide (ver `oculto`).
                cita = enmascarar_clave if oculto else "«{}»".format
                ver = enmascarar_clave if oculto else repr

                # Compara por tamaño, no por prefijo: los editores reordenan puntuación o añaden
                # menciones. Solo es incompleto lo más corto que lo pedido.
                if puesto != pedido and len(puesto) < len(pedido):
                    faltan = len(pedido) - len(puesto)
                    return (
                        f"⚠️ El texto quedó incompleto en [{target_id}]: faltan {faltan} "
                        f"caracteres de {len(pedido)}. Quedó {cita(escrito)} cuando se pedía "
                        f"{cita(text_val.strip())}. NO lo des por enviado ni pulses el botón "
                        f"de enviar: vuelve a escribirlo."
                    )
                if puesto != pedido:
                    # Igual o más largo: el editor lo reformateó (espacios, comillas,
                    # autocorrección). No falta nada.
                    logger.info(
                        f"[TYPE] El editor reformateó el texto: se pidió {ver(pedido)} "
                        f"y quedó {ver(puesto)}"
                    )
            else:
                _remoto = _navegador_remoto(ctrl)
                await element.fill("", timeout=_plazo(ctrl, 5000))
                # En remoto siempre `fill`: `type()` manda una orden CDP por letra, cada una por el
                # túnel. `fill` dispara `input` y `change`.
                if (_remoto
                        or info['tagName'] == 'TEXTAREA'
                        or len(text_val) > _CARACTERES_PARA_FILL_EN_VEZ_DE_TYPE):
                    await element.fill(text_val, timeout=_plazo(ctrl, 5000))
                else:
                    await element.type(text_val, delay=10, timeout=5000)
        except Exception as e:
            return f" No se pudo escribir en el elemento [{target_id}]: {sin_la_clave(e)}"
        
        # Dispara los eventos para que el JS detecte el fin de la escritura.
        # Sobre el mismo campo escrito (`element`), no sobre el primero que case.
        await element.evaluate("""(e) => {
            if (e) {
                e.dispatchEvent(new Event('change', { bubbles: true }));
                e.dispatchEvent(new Event('input', { bubbles: true }));
                e.dispatchEvent(new Event('blur', { bubbles: true }));
            }
        }""")
 
        if do_enter:
            if info.get('esContentEditable'):
                await ctrl.page.keyboard.press("Enter")
            else:
                await element.press("Enter")
            await asyncio.sleep(0.2)
            try:
                await ctrl.page.wait_for_load_state("domcontentloaded", timeout=3000)
            except:
                pass

        # Informa qué se escribió y en qué campo (`donde`), sin valorar si se envió: escribir
        # en un buscador no es enviar un mensaje.
        donde = f"[{target_id}]"
        if info.get('etiqueta'):
            donde += f" «{info['etiqueta']}»"
        escrito_corto = " ".join(text_val.split())
        if len(escrito_corto) > 60:
            escrito_corto = escrito_corto[:57] + "..."
        lo_escrito = f"'{escrito_corto}'"
        if oculto:
            lo_escrito = enmascarar_clave(text_val)
            donde = f"el campo de contraseña {donde}"

        if do_enter:
            return (
                f"✅ Escrito {lo_escrito} en {donde} y pulsado Enter. "
                f"Comprueba en el DOM qué ha hecho la página con eso."
            )
        return (
            f"✅ Escrito {lo_escrito} en {donde}, sin pulsar Enter. "
            f"Si hay que enviarlo, pulsa su botón de enviar."
        )
    reloj.marcar("preparar")
    if _navegador_remoto(controller):
        try:
            frame, selector = await resolve_frame_and_selector(controller, target_id)
        except Exception:
            frame, selector = None, ""
        reloj.marcar("resolver")
        if frame is not None and selector and not str(selector).startswith("ERROR_"):
            rapido = await _escritura_directa(controller, frame, selector, text, press_enter, clave)
            reloj.marcar("escribir")
            if rapido is not None:
                logger.info(reloj.linea("TYPE", f" | {target_id} | directo"))
                return rapido

    resultado = await execute_with_retry(controller, _logic, target_id, text, press_enter)
    reloj.marcar("completo")
    logger.info(reloj.linea("TYPE", f" | {target_id}"))
    return resultado


# `ESPERA_MAX_ESCRITURA` es la espera máxima del editor; `_INTENTOS_SIN_AVANZAR` cuenta las
# comprobaciones sin avance antes de darlo por atascado.
ESPERA_MAX_ESCRITURA = 20.0
_INTENTOS_SIN_AVANZAR = 6
_PASO_DE_ESCRITURA = 0.15


def _texto_util(s: str) -> str:
    """Devuelve el texto sin espacios que un editor puede recolocar.

    Sin esto, normalizar saltos de línea o espacios contaría como texto perdido.
    """
    return " ".join((s or "").split())


async def _esperar_texto_completo(elemento: Any, esperado: str) -> str:
    """Espera a que el editor tenga el texto entero y devuelve lo que haya.

    Los editores de texto rico reconstruyen el contenido al teclear. Sale al coincidir con lo
    pedido o cuando deja de crecer.
    """
    objetivo = (esperado or "").strip()
    ultimo = ""
    quietas = 0
    esperado_total = 0.0

    while esperado_total < ESPERA_MAX_ESCRITURA:
        try:
            actual = (await elemento.evaluate(
                "(e) => (e.innerText || e.textContent || e.value || '')"
            ) or "").strip()
        except Exception:
            return ultimo
        if actual == objetivo:
            return actual
        quietas = quietas + 1 if actual == ultimo else 0
        ultimo = actual
        if quietas >= _INTENTOS_SIN_AVANZAR:
            return actual
        await asyncio.sleep(_PASO_DE_ESCRITURA)
        esperado_total += _PASO_DE_ESCRITURA

    return ultimo


async def clear_field(controller: Any, target_id: str) -> str:
    async def _logic(ctrl, frame, selector):
        await frame.fill(selector, "", timeout=_plazo(ctrl, 5000))
        return "✅ Campo limpiado."
    return await execute_with_retry(controller, _logic, target_id)


# Los JS de formulario buscan con `buscar` (`_JS_BUSCAR`), igual que el clic y el contador de
# `core/registry.py`; entra en shadow roots abiertos.
_JS_BUSCAR_OPCION = """([sel, pedido]) => {
""" + _JS_BUSCAR + """
    const e = buscar(sel);
    if (!e || !e.options) return null;
    const limpiar = (s) => (s || '')
        .normalize('NFD').replace(/[\\u0300-\\u036f]/g, '')
        .toLowerCase().replace(/\\s+/g, ' ').trim();
    const objetivo = limpiar(pedido);
    if (!objetivo) return null;
    const opciones = Array.from(e.options);
    let hallada = opciones.find(o => limpiar(o.text) === objetivo);
    if (!hallada) hallada = opciones.find(o => limpiar(o.value) === objetivo);
    if (!hallada) hallada = opciones.find(o => limpiar(o.text).startsWith(objetivo));
    if (!hallada) hallada = opciones.find(o => limpiar(o.text).includes(objetivo));
    return hallada ? {value: hallada.value, texto: hallada.text} : null;
}"""


def _normalizar(s: str) -> str:
    """Devuelve el texto sin tildes, en minúscula y sin espacios de más, para comparar entradas con
    la página.
    """
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(s.lower().split())


_JS_LISTAR_OPCIONES_ABIERTAS = """() => {
    const visible = (n) => {
        const r = n.getBoundingClientRect();
        const s = window.getComputedStyle(n);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
    };
    const marcar = (n) => {
        let id = n.getAttribute('data-atlas-id');
        if (!id) {
            id = 'atlas-opcion-' + Math.random().toString(36).slice(2);
            n.setAttribute('data-atlas-id', id);
        }
        return `[data-atlas-id="${id}"]`;
    };
    const candidatos = [];
    // `[role="option"]` es el estándar de ARIA para "esto es una opción de un
    // listbox/combobox" -- lo cumplen MUI, Ant Design, Radix, Headless UI y
    // react-select en modo accesible, y muchos lo montan en un portal colgado
    // de <body>, no dentro del propio combobox: por eso se busca en TODO el
    // documento y no solo cerca del elemento pulsado.
    for (const n of document.querySelectorAll('[role="option"]')) {
        if (!visible(n)) continue;
        const texto = (n.innerText || n.textContent || '').replace(/\\s+/g, ' ').trim();
        if (!texto) continue;
        candidatos.push({selector: marcar(n), texto});
    }
    return candidatos.slice(0, 200);
}"""


async def _seleccionar_personalizado(frame, selector: str, val: str, plazo: int = 5000) -> str:
    """Elige en un desplegable no nativo: prefiere la opción exacta, luego la que empieza por el
    texto y luego la que lo contiene.

    Abre el desplegable y espera las opciones. Si no hay ninguna accesible, falla.
    """
    await frame.locator(selector).first.click(timeout=plazo, force=True)

    candidatos = []
    for _ in range(15):  # Hasta ~4.5 s para que cargue una cascada de opciones.
        candidatos = await frame.evaluate(_JS_LISTAR_OPCIONES_ABIERTAS)
        if candidatos:
            break
        await asyncio.sleep(0.3)

    if not candidatos:
        return (
            f"❌ No se pudo seleccionar '{val}': el elemento no es un <select> "
            f"normal, y al pulsarlo no aparecieron opciones con el patrón "
            f"accesible (role=\"option\"). Puede que use un desplegable no "
            f"estándar -- mira el DOM actualizado para ver qué apareció."
        )

    objetivo = _normalizar(val)
    normalizados = [(_normalizar(c["texto"]), c) for c in candidatos]
    hallado = next((c for n, c in normalizados if n == objetivo), None)
    if not hallado:
        hallado = next((c for n, c in normalizados if n.startswith(objetivo)), None)
    if not hallado:
        hallado = next((c for n, c in normalizados if objetivo in n), None)
    if not hallado:
        textos = [c["texto"] for c in candidatos][:12]
        return f"❌ No se encontró la opción '{val}'. Las opciones son: {textos}."

    await frame.locator(hallado["selector"]).first.click(timeout=plazo, force=True)
    return f"✅ Opción '{hallado['texto']}' seleccionada en el dropdown."


async def _elegir_en_select(ctrl: Any, frame: Any, selector: str, val: Any) -> str:
    """Elige una opción en un `<select>` nativo."""
    # Busca antes con búsqueda tolerante; `select_option` solo después: si recibe un texto que no
    # casa, espera su timeout entero (30 s).
    try:
        hallada = await frame.evaluate(_JS_BUSCAR_OPCION, [selector, str(val)])
    except Exception:
        hallada = None

    try:
        if hallada:
            await frame.select_option(selector, value=hallada["value"], timeout=_plazo(ctrl, 5000))
            val = hallada["texto"]
        elif str(val).isdigit():
            await frame.select_option(selector, index=int(val), timeout=_plazo(ctrl, 5000))
        else:
            opciones = await frame.evaluate(
                "(sel) => {\n" + _JS_BUSCAR + "\n const e = buscar(sel); "
                "return e && e.options ? Array.from(e.options).map(o => o.text).slice(0, 12) : []; }",
                selector,
            )
            pista = f" Las opciones son: {opciones}." if opciones else ""
            raise ValueError(f"No se encontró la opción '{val}'.{pista}")
    except Exception as e:
        return f"❌ No se pudo seleccionar '{val}' en el dropdown: {e}"
    
    # No dispara a mano `change` ni `input`: `select_option` ya los emite, y repetirlos
    # haría correr dos veces el manejador de la página.
    return f"✅ Opción '{val}' seleccionada en el dropdown."


async def select_option(controller: Any, target_id: str, value: str) -> str:
    async def _logic(ctrl, frame, selector, val):
        # `select_option` solo entiende `<select>` nativos; los desplegables propios van por
        # `_seleccionar_personalizado`.
        try:
            es_select = await frame.locator(selector).first.evaluate(
                "(e) => !!e && e.tagName.toLowerCase() === 'select'"
            )
        except Exception:
            es_select = False

        if not es_select:
            try:
                return await _seleccionar_personalizado(frame, selector, str(val),
                                                        plazo=_plazo(ctrl, 5000))
            except Exception as e:
                return f"❌ No se pudo seleccionar '{val}' en el dropdown: {e}"
        return await _elegir_en_select(ctrl, frame, selector, val)
    return await execute_with_retry(controller, _logic, target_id, value)


async def check_element(controller: Any, target_id: str) -> str:
    async def _logic(ctrl, frame, selector):
        is_checked = await frame.locator(selector).first.evaluate(
            "(e) => { return e ? e.checked : false; }"
        )
        # `force=True`: el `<label>` tapa la casilla real a propósito; sin force, Playwright
        # esperaría a que deje de taparla, algo que nunca ocurre.
        if is_checked:
            await frame.uncheck(selector, force=True, timeout=_plazo(ctrl, 5000))
            msg = "✅ Elemento desmarcado."
        else:
            await frame.check(selector, force=True, timeout=_plazo(ctrl, 5000))
            msg = "✅ Elemento marcado."

        # `check` y `uncheck` ya disparan los eventos de la página; no hay que emitirlos a mano.
        return msg
    return await execute_with_retry(controller, _logic, target_id)


# Rellena el formulario entero. La página decide la clase de cada control; un fallo no corta el
# resto y se informa de lo que quedó fuera.

# Textos que cuentan como marcado; hay variantes en varios idiomas.
_AFIRMATIVOS = {"true", "1", "si", "sí", "yes", "on", "marcar", "marcado",
                "check", "checked", "activar", "x"}

_JS_CLASE_DE_CONTROL = r"""(sel) => {
    __AYUDAS_DE_FORMULARIO__
""" + _JS_BUSCAR + r"""
    const e = buscar(sel);
    if (!e) return null;
    const tag = e.tagName.toLowerCase();

    // La etiqueta sale del mismo sitio que usa el DOM para marcar los
    // obligatorios (form_utils.py). Tenía su propia copia y se le colaba el
    // texto de las opciones: el informe decía «Ciudad Ciudad Ciudad
    // Barranquilla Barano» en vez de «Ciudad».
    const partes = __etiquetaDeCampo(e);
    const limpia = (t) => (t || '').replace(/[\s*]+/g, ' ').trim();
    let etiqueta = (limpia(partes.propia) || limpia(partes.grupo) ||
                    e.getAttribute('aria-label') || e.getAttribute('placeholder') ||
                    e.name || '').slice(0, 40);

    if (tag === 'select') return {clase: 'select', etiqueta};

    // Muchos sitios "serios" dibujan su propio desplegable con CSS -- un botón
    // o div que abre una lista, no un <select> de toda la vida -- pero para que
    // un lector de pantalla lo entienda le ponen el patrón accesible de ARIA
    // (combobox/listbox). Es el mismo componente que usan MUI, Ant Design,
    // Radix, Headless UI y react-select en modo accesible: cubre la mayoría de
    // los "select con diseño" que se ven en producción.
    //
    // Sin esto, un Día/Mes/Año o un "¿Cómo te enteraste?" con este patrón caía
    // en `clase: 'otro'` y FILL_FORM le intentaba ESCRIBIR el texto encima en
    // vez de elegir una opción -- se quedaba con el placeholder puesto y el
    // formulario sin poder enviarse.
    const rol = (e.getAttribute('role') || '').toLowerCase();
    const haspopup = (e.getAttribute('aria-haspopup') || '').toLowerCase();
    const esComboPersonalizado = rol === 'combobox' || rol === 'listbox' ||
        haspopup === 'listbox' || haspopup === 'true' ||
        !!e.closest('[role="combobox"], [role="listbox"], '
                     + '[aria-haspopup="listbox"], [aria-haspopup="true"]');
    if (esComboPersonalizado) return {clase: 'select', etiqueta};

    if (tag === 'textarea') return {clase: 'texto', etiqueta};
    if (tag === 'input') {
        const t = (e.type || 'text').toLowerCase();
        if (t === 'checkbox' || t === 'radio') return {clase: 'marcable', etiqueta};
        if (t === 'file') return {clase: 'archivo', etiqueta};
        return {clase: 'texto', etiqueta, clave: __esCampoDeClave(e)};
    }
    if (e.isContentEditable) return {clase: 'texto', etiqueta};
    return {clase: 'otro', etiqueta};
}"""

# Distinto de `_JS_LEER_VALOR`: con el mismo nombre, la segunda asignación
# del módulo pisaría a la primera.
_JS_LEER_VALOR_DE_CAMPO = """(sel) => {
""" + _JS_BUSCAR + """
    const e = buscar(sel);
    if (!e) return null;
    if (e.type === 'checkbox' || e.type === 'radio') return e.checked ? 'MARCADO' : 'SIN MARCAR';
    if (e.tagName.toLowerCase() === 'select') {
        const o = e.options[e.selectedIndex];
        return o ? o.text : '';
    }
    return e.isContentEditable ? e.innerText : (e.value || '');
}"""


async def _inspeccionar_control(controller: Any, target_id: str) -> Optional[dict]:
    """Qué clase de control hay en ese ID, según la propia página."""
    try:
        frame, selector = await resolve_frame_and_selector(controller, target_id)
        if not frame or not selector:
            return None
        return await frame.evaluate(con_ayudas(_JS_CLASE_DE_CONTROL), selector)
    except Exception:
        return None


# Tope en segundos para que un desplegable en cascada cargue sus opciones.
ESPERA_MAX_OPCIONES = 6.0
_PASO_DE_ESPERA = 0.3

_JS_BUSCAR_OPCION_PRESENTE = """([sel, pedido]) => {
""" + _JS_BUSCAR + """
    const e = buscar(sel);
    if (!e || !e.options) return {existe: false, n: 0};
    const limpiar = (s) => (s || '')
        .normalize('NFD').replace(/[\\u0300-\\u036f]/g, '')
        .toLowerCase().replace(/\\s+/g, ' ').trim();
    const objetivo = limpiar(pedido);
    const opciones = Array.from(e.options);
    const util = opciones.filter(o => o.value !== '');
    return {
        existe: opciones.some(o => limpiar(o.text).includes(objetivo) ||
                                   limpiar(o.value) === objetivo),
        n: util.length
    };
}"""


async def _esperar_opciones(controller: Any, target_id: str, valor: str) -> None:
    """Espera a que un desplegable en cascada cargue la opción pedida. Sale en cuanto aparece; si
    nunca aparece, `select_option` informa del error.
    """
    if not valor:
        return
    try:
        frame, selector = await resolve_frame_and_selector(controller, target_id)
        if not frame or not selector:
            return
    except Exception:
        return

    esperado = 0.0
    while esperado < ESPERA_MAX_OPCIONES:
        try:
            estado = await frame.evaluate(_JS_BUSCAR_OPCION_PRESENTE, [selector, str(valor)])
        except Exception:
            return
        if estado.get("existe"):
            if esperado:
                console.print(
                    f"[dim cyan]⏳ El desplegable cargó sus opciones en {esperado:.1f}s.[/dim cyan]"
                )
            return
        # Si ya hay opciones y falta la pedida, la opción no existe: esperar no la traerá.
        if estado.get("n", 0) > 1:
            return
        await asyncio.sleep(_PASO_DE_ESPERA)
        esperado += _PASO_DE_ESPERA


# Centra el campo con `behavior: 'instant'`: el scroll suave (muchas webs lo fijan por CSS) pisa
# las animaciones y Playwright no puede tocarlo.
_JS_TRAER_A_LA_VISTA = """(sel) => {
""" + _JS_BUSCAR + """
    const e = buscar(sel);
    if (!e) return false;
    e.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
    return true;
}"""


async def _traer_a_la_vista(controller: Any, target_id: str) -> None:
    """Centra el campo en pantalla. Que esto falle no impide rellenarlo."""
    try:
        frame, selector = await resolve_frame_and_selector(controller, target_id)
        if frame and selector:
            await frame.evaluate(_JS_TRAER_A_LA_VISTA, selector)
    except Exception:
        pass


# Marca desde el propio documento, sin simular el ratón: `frame.check` falla si algo tapa la
# casilla, como un autocompletado.

_JS_MARCAR = """([sel, quiereMarcar]) => {
""" + _JS_BUSCAR + """
    const e = buscar(sel);
    if (!e) return {ok: false, motivo: 'el elemento ya no existe'};
    if (e.disabled) return {ok: false, motivo: 'el elemento está deshabilitado'};
    if (e.checked !== quiereMarcar) {
        e.click();
    }
    return {ok: e.checked === quiereMarcar, estado: e.checked,
            motivo: e.checked === quiereMarcar ? '' : 'la página revirtió el cambio'};
}"""


async def _marcar(controller: Any, target_id: str, quiere_marcar: bool) -> str:
    """Marca o desmarca una casilla o un radio sin usar el ratón."""
    try:
        frame, selector = await resolve_frame_and_selector(controller, target_id)
        if not frame or not selector:
            return "❌ No se pudo localizar el elemento."
        r = await frame.evaluate(_JS_MARCAR, [selector, bool(quiere_marcar)])
    except Exception as e:
        return f"❌ No se pudo marcar: {e}"
    if r.get("ok"):
        return "✅ Elemento marcado." if quiere_marcar else "✅ Elemento desmarcado."
    return f"❌ No se pudo marcar: {r.get('motivo') or 'sin detalle'}."


async def _leer_valor(controller: Any, target_id: str) -> Optional[str]:
    """Devuelve lo que el campo contiene tras escribir, que puede diferir de lo escrito: la página
    puede reformatear, recortar o rechazar el texto.
    """
    try:
        frame, selector = await resolve_frame_and_selector(controller, target_id)
        if not frame or not selector:
            return None
        return await frame.evaluate(_JS_LEER_VALOR_DE_CAMPO, selector)
    except Exception:
        return None


async def rellenar_formulario(controller: Any, campos: list) -> str:
    """Rellena varios campos en una llamada.

    `campos` es una lista de {"target_id": "25", "valor": "Ana"}; la página decide la clase de
    cada control.
    """
    if not campos:
        return (
            "⚠️ FILL_FORM sin campos: manda `campos` como lista de {target_id, valor}.\n"
            "Y si solo es UN campo -- el cuadro de un chat, un buscador --, esto no es "
            "lo tuyo: usa TYPE, que además pulsa Enter y te ahorra el turno del clic."
        )

    lineas = []
    rellenados = 0
    fallidos = []

    for campo in campos:
        if not isinstance(campo, dict):
            continue
        target_id = str(campo.get("target_id") or campo.get("id") or "").strip().replace("#", "")
        valor = campo.get("valor")
        if valor is None:
            valor = campo.get("value", "")
        valor = "" if valor is None else str(valor)

        if not target_id:
            fallidos.append("(campo sin target_id)")
            lineas.append("  ❌ campo sin target_id: no se puede saber dónde escribir")
            continue

        control = await _inspeccionar_control(controller, target_id)
        if not control:
            fallidos.append(target_id)
            lineas.append(f"  ❌ {target_id}: ese ID ya no existe en la página")
            continue

        clase = control.get("clase")
        etiqueta = control.get("etiqueta") or "sin etiqueta"

        await _traer_a_la_vista(controller, target_id)

        if clase == "marcable":
            quiere_marcar = valor.strip().lower() in _AFIRMATIVOS or valor == ""
            resultado = await _marcar(controller, target_id, quiere_marcar)
        elif clase == "select":
            # Un select en cascada puede estar cargando sus opciones por el campo anterior;
            # por eso se espera antes de elegir.
            await _esperar_opciones(controller, target_id, valor)
            resultado = await select_option(controller, target_id, valor)
        elif clase == "archivo":
            resultado = await upload_file(controller, target_id, valor)
        elif clase == "texto":
            resultado = await type_text(controller, target_id, valor, press_enter=False)
        else:
            resultado = await type_text(controller, target_id, valor, press_enter=False)

        if str(resultado).lstrip().startswith("❌"):
            fallidos.append(target_id)
            lineas.append(f"  ❌ {target_id} «{etiqueta}»: {str(resultado).lstrip('❌ ').strip()}")
            continue

        rellenados += 1
        quedo = await _leer_valor(controller, target_id)
        if quedo is None:
            lineas.append(f"  ✅ {target_id} «{etiqueta}»")
        else:
            # Un campo de contraseña no muestra su valor en claro (ver `type_text`).
            oculto = control.get("clave") or es_campo_de_clave(controller, target_id, control.get("etiqueta"))
            lineas.append(f"  ✅ {target_id} «{etiqueta}» → {enmascarar_clave(quedo) if oculto else repr(quedo)}")

    total = len([c for c in campos if isinstance(c, dict)])
    cabecera = f"📝 Formulario: {rellenados} de {total} campos rellenados."
    cierre = ""
    if fallidos:
        cierre = (
            f"\n⚠️ Quedaron sin rellenar: {', '.join(fallidos)}. El resto SÍ está escrito, "
            f"no lo repitas. Mira el DOM actualizado para localizar solo esos y arreglarlos."
        )

    pendientes = await _obligatorios_sin_rellenar(controller, campos)
    if pendientes:
        cierre += (
            f"\n🔴 El formulario TODAVÍA no se puede enviar: quedan {len(pendientes)} "
            f"campos obligatorios vacíos → {', '.join(pendientes)}.\n"
            f"Búscalos en el DOM y rellénalos antes de pulsar el botón de envío. Si te "
            f"falta el dato de alguno, pídelo con HUMAN_INTERVENTION en vez de "
            f"inventártelo — y no des la misión por cumplida hasta que no quede ninguno."
        )
    return cabecera + "\n" + "\n".join(lineas) + cierre


# Obligatorio si tiene `required`, `aria-required` o asterisco en la etiqueta: muchas webs validan
# en JavaScript y solo marcan el asterisco.

_JS_OBLIGATORIOS_VACIOS = r"""(sel) => {
    __AYUDAS_DE_FORMULARIO__
""" + _JS_BUSCAR + r"""
    const ancla = buscar(sel);
    // Sin <form>, la raiz es la del propio campo: el documento, o el shadow
    // root en el que viva (desde `document` sus vecinos no se ven).
    const raiz = (ancla && ancla.closest('form'))
        || (ancla && ancla.getRootNode && ancla.getRootNode()) || document;
    const gruposVistos = new Set();
    const pendientes = [];

    for (const e of raiz.querySelectorAll('input, select, textarea')) {
        const tipo = (e.type || '').toLowerCase();
        if (tipo === 'hidden' || tipo === 'submit' || tipo === 'button' ||
            tipo === 'reset' || e.disabled) continue;
        if (!__esObligatorio(e)) continue;

        const partes = __etiquetaDeCampo(e);
        const limpia = (t) => (t || '').replace(/[\s*]+/g, ' ').trim();
        let etiqueta = limpia(partes.propia) || limpia(partes.grupo) ||
                       e.name || e.id || 'campo';

        if (tipo === 'radio' || tipo === 'checkbox') {
            // Un grupo de radios cuenta una vez: basta con que uno esté marcado.
            // Y se nombra por el título del grupo, que es como lo ve el usuario:
            // "Disponibilidad para trasladarse", no "Sí".
            const grupo = e.name || etiqueta;
            if (gruposVistos.has(grupo)) continue;
            gruposVistos.add(grupo);
            const hermanos = e.name
                ? raiz.querySelectorAll(`input[name="${CSS.escape(e.name)}"]`)
                : [e];
            if (!Array.from(hermanos).some(r => r.checked)) {
                pendientes.push((limpia(partes.grupo) || etiqueta).slice(0, 40));
            }
            continue;
        }
        etiqueta = etiqueta.slice(0, 40);
        if (tipo === 'file') {
            if (!e.files || e.files.length === 0) pendientes.push(etiqueta);
            continue;
        }
        if (!e.value || !String(e.value).trim()) pendientes.push(etiqueta);
    }
    return pendientes.slice(0, 12);
}"""


async def _obligatorios_sin_rellenar(controller: Any, campos: list) -> list:
    """Campos obligatorios que siguen vacíos en el formulario que se acaba de tocar."""
    ancla = ""
    for campo in campos:
        if isinstance(campo, dict):
            ancla = str(campo.get("target_id") or campo.get("id") or "").strip().replace("#", "")
            if ancla:
                break
    if not ancla:
        return []
    try:
        frame, selector = await resolve_frame_and_selector(controller, ancla)
        if not frame or not selector:
            return []
        return await frame.evaluate(con_ayudas(_JS_OBLIGATORIOS_VACIOS), selector) or []
    except Exception:
        return []


async def key_press(controller: Any, key: str, target_id: str = None) -> str:
    try:
        if target_id:
            frame, selector = await resolve_frame_and_selector(controller, target_id)
            if selector.startswith("ERROR_ID_NOT_FOUND"):
                if frame:
                    await frame.focus("body")
                    await frame.page().keyboard.press(key)
                else:
                    await controller.page.keyboard.press(key)
            else:
                await frame.press(selector, key)
        else:
            if controller.page:
                await controller.page.keyboard.press(key)
            else:
                return "❌ Error: No hay ninguna página activa."
        await asyncio.sleep(0.3)
        return f"✅ Tecla/Atajo '{key}' presionado."
    except Exception as e:
        return f"❌ Error presionando tecla/atajo '{key}': {e}"


async def get_visible_elements_in_viewport(controller: Any) -> dict:
    js_reader = """
    () => {
        const normalizeText = (text) => {
            return (text || "").replace(/\\s+/g, ' ').trim();
        };
        
        const scrollY = window.scrollY;
        const innerHeight = window.innerHeight;
        const scrollHeight = document.documentElement.scrollHeight || document.body.scrollHeight;
        const progress = Math.round((scrollY + innerHeight) / scrollHeight * 100);
        
        const all = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6, p, a, button, input, textarea, select, [role="button"], [role="link"]'));
        const visible = [];
        
        for (const el of all) {
            const rect = el.getBoundingClientRect();
            const style = window.getComputedStyle(el);
            const isVisible = (
                rect.top >= -50 && 
                rect.bottom <= innerHeight + 50 &&
                rect.left >= -50 &&
                rect.right <= window.innerWidth + 50 &&
                rect.width > 0 &&
                rect.height > 0 &&
                style.display !== 'none' &&
                style.visibility !== 'hidden' &&
                style.opacity !== '0'
            );
            
            if (isVisible) {
                const tag = el.tagName.toLowerCase();
                const id = el.getAttribute('data-atlas-id') || null;
                let type = "Texto";
                let content = el.innerText || el.textContent || "";
                
                if (tag.startsWith('h')) {
                    type = "Título";
                } else if (tag === 'p') {
                    type = "Párrafo";
                } else if (tag === 'a') {
                    type = "Enlace";
                } else if (tag === 'button' || el.getAttribute('role') === 'button') {
                    type = "Botón";
                } else if (tag === 'input' || tag === 'textarea') {
                    type = "Campo de entrada";
                    content = el.placeholder || el.value || "";
                } else if (tag === 'select') {
                    type = "Selector";
                }
                
                content = normalizeText(content);
                if (content.length > 0) {
                    visible.push({
                        id: id ? parseInt(id.split('-')[1]) : null,
                        tag: tag,
                        type: type,
                        text: content.length > 250 ? content.substring(0, 247) + "..." : content
                    });
                }
            }
        }
        
        return {
            scrollY,
            scrollHeight,
            progress,
            elements: visible
        };
    }
    """
    
    all_elements = []
    scrollY = 0
    scrollHeight = 0
    progress = 0
    
    try:
        # Lee todos los marcos a la vez. Cada uno tiene su propio plazo, para que un marco
        # que no responde no retrase a los demás.
        import asyncio as _a

        _PLAZO = 3.0 if _navegador_remoto(controller) else 2.0

        async def _leer(marco):
            try:
                return await _a.wait_for(marco.evaluate(js_reader), timeout=_PLAZO)
            except Exception:
                return None

        vivos = [f for f in controller.page.frames if not f.is_detached()]
        lecturas = await _a.gather(*[_leer(f) for f in vivos], return_exceptions=True)

        for frame, res in zip(vivos, lecturas):
            try:
                if isinstance(res, BaseException):
                    continue
                if res:
                    # Solo el marco principal aporta scrollY, scrollHeight y progress. Compara con
                    # `controller.page.main_frame`: un Frame nunca es igual a la Page.
                    if frame == controller.page.main_frame:
                        scrollY = res.get("scrollY", 0)
                        scrollHeight = res.get("scrollHeight", 0)
                        progress = res.get("progress", 0)
                    all_elements.extend(res.get("elements", []))
            except:
                continue
    except Exception as e:
        logger.warning(f"Error extracting visible elements in viewport: {e}")
        
    return {
        "scrollY": scrollY,
        "scrollHeight": scrollHeight,
        "progress": progress,
        "elements": all_elements
    }


# Recorrido por defecto: el 80% de la altura visible. El 20% restante se solapa para
# que ninguna línea quede partida entre dos vistas.
FRACCION_DE_PANTALLA = 0.8


def _pixeles_o_none(valor) -> Optional[int]:
    """Convierte la cantidad pedida a píxeles. None si no se pidió ninguna."""
    if valor in (None, "", "None"):
        return None
    try:
        px = int(float(valor))
    except (TypeError, ValueError):
        return None
    # Acota el valor entre 1 y 50000 px. Un 0 o un valor vacío dan None (sin desplazamiento).
    return max(1, min(abs(px), 50000)) if px else None


async def scroll_dentro_de(controller: Any, target_id: str, direction: str,
                           pixels: Optional[int] = None) -> str:
    """Hace scroll dentro de un contenedor concreto (lista, modal, panel de chat), no de la página
    entera.

    `pixels` da una distancia exacta; sin él se avanza una pantalla del contenedor.
    """
    async def _logic(ctrl, frame, selector, sentido, px):
        info = await frame.locator(selector).first.evaluate("""(el, args) => {
            const [sentido, px, fraccion] = args;
            if (!el) return null;

            // El elemento señalado puede ser el contenido, no el que scrollea:
            // se sube por los ancestros hasta encontrar el que tiene el scroll.
            let caja = el;
            for (let i = 0; i < 6 && caja; i++) {
                const estilo = getComputedStyle(caja);
                const desborda = caja.scrollHeight > caja.clientHeight + 4;
                if (desborda && ['auto', 'scroll', 'overlay'].includes(estilo.overflowY)) break;
                caja = caja.parentElement;
            }
            if (!caja) return null;

            const salto = px || Math.max(120, Math.round(caja.clientHeight * fraccion));
            const antes = caja.scrollTop;
            const destino = {
                down:   antes + salto,
                up:     antes - salto,
                bottom: caja.scrollHeight,
                top:    0,
            }[sentido];
            if (destino === undefined) return { error: 'sentido' };

            caja.scrollTo({ top: destino, behavior: 'smooth' });
            return {
                antes,
                salto,
                alto: caja.scrollHeight,
                visible: caja.clientHeight,
                etiqueta: (caja.getAttribute('aria-label') || caja.className || caja.tagName || '').toString().slice(0, 60),
            };
        }""", [sentido, px, FRACCION_DE_PANTALLA])

        if not info:
            return f"❌ No se encontró el elemento [{target_id}] para hacer scroll dentro de él."
        if info.get("error") == "sentido":
            return f"❌ Dirección '{sentido}' no válida. Usa: up, down, top, bottom."

        await asyncio.sleep(0.5)
        await dom_extract(controller, is_scroll=True)

        despues = await frame.locator(selector).first.evaluate("""(el) => {
            let caja = el;
            for (let i = 0; i < 6 && caja; i++) {
                const estilo = getComputedStyle(caja);
                if (caja.scrollHeight > caja.clientHeight + 4 && ['auto','scroll','overlay'].includes(estilo.overflowY)) break;
                caja = caja.parentElement;
            }
            return caja ? caja.scrollTop : 0;
        }""")

        if abs(despues - info["antes"]) < 2:
            tope = "abajo del todo" if sentido in ("down", "bottom") else "arriba del todo"
            return (
                f"⚠️ El contenedor de [{target_id}] ya está {tope}: no se movió. "
                f"Si buscabas más contenido, no hay más por ese lado."
            )

        recorrido = abs(despues - info["antes"])
        avance = round(despues / max(info["alto"] - info["visible"], 1) * 100)
        return (
            f"✅ Scroll '{sentido}' dentro del contenedor \"{info['etiqueta']}\": "
            f"{recorrido}px recorridos, ahora en {despues}px de {info['alto']} ({avance}%). "
            f"El DOM se ha actualizado con lo que quedó a la vista."
        )

    return await execute_with_retry(controller, _logic, target_id, direction, _pixeles_o_none(pixels))


async def scroll(controller: Any, direction: str, pixels: Optional[int] = None) -> str:
    """Recorre la página. `pixels` da una distancia exacta; sin él, avanza una pantalla.

    `top` y `bottom` llevan a los extremos.
    """
    try:
        direction = direction.lower()
        px = _pixeles_o_none(pixels)

        scroll_data = await controller.page.evaluate("""() => {
            return {
                height: window.innerHeight,
                scrollY: window.scrollY,
                scrollHeight: document.documentElement.scrollHeight || document.body.scrollHeight
            };
        }""")

        height = scroll_data["height"]
        scroll_y = scroll_data["scrollY"]
        scroll_height = scroll_data["scrollHeight"]

        salto = px if px else int(height * FRACCION_DE_PANTALLA)

        distance = 0
        if direction == "down":
            distance = salto
        elif direction == "up":
            distance = -salto
        elif direction == "bottom":
            distance = max(0, scroll_height - scroll_y - height)
        elif direction == "top":
            distance = -scroll_y
        else:
            return f"❌ Dirección '{direction}' no válida. Usa: up, down, top, bottom."

        await controller.page.evaluate("""(dist) => {
            return new Promise((resolve) => {
                const duration = 750; // Duración natural de inercia
                const start = performance.now();
                const startY = window.scrollY;
                
                function step(timestamp) {
                    const elapsed = timestamp - start;
                    const progress = Math.min(elapsed / duration, 1);
                    // Curva easeOutQuad f(t) = t * (2 - t)
                    const ease = progress * (2 - progress);
                    window.scrollTo(0, startY + dist * ease);
                    
                    if (progress < 1) {
                        window.requestAnimationFrame(step);
                    } else {
                        resolve();
                    }
                }
                window.requestAnimationFrame(step);
            });
        }""", distance)
        
        await asyncio.sleep(0.4)
        
        await dom_extract(controller, is_scroll=True)
        
        viewer_data = await get_visible_elements_in_viewport(controller)
        
        unique_elems = []
        seen_ids = set()
        for el in viewer_data["elements"]:
            if el["id"]:
                if el["id"] in seen_ids:
                    continue
                seen_ids.add(el["id"])
            unique_elems.append(el)
            
        headings = [el for el in unique_elems if el["type"] == "Título"]
        paragraphs = [el for el in unique_elems if el["type"] in ["Párrafo", "Texto"]]
        interactives = [el for el in unique_elems if el["id"] is not None and el["type"] in ["Enlace", "Botón", "Campo de entrada", "Selector"]]
        
        log_lines = [
            f" Scroll '{direction}' realizado con inercia física suave.",
            "\n [REGISTRO DE LECTURA - ATLAS]:",
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
            f" Posición: {viewer_data['scrollY']}px de {viewer_data['scrollHeight']}px ({viewer_data['progress']}% de la página leída)\n"
        ]
        
        if headings:
            log_lines.append(" TÍTULOS Y CABECERAS EN ESTA VISTA:")
            for h in headings[:5]:
                log_lines.append(f"  • \"{h['text']}\"")
            if len(headings) > 5:
                log_lines.append(f"  ... y {len(headings) - 5} más.")
            log_lines.append("")
            
        if paragraphs:
            log_lines.append(" CONTENIDO TEXTUAL REVELADO:")
            for p in paragraphs[:5]:
                log_lines.append(f"  • \"{p['text']}\"")
            if len(paragraphs) > 5:
                log_lines.append(f"  ... y {len(paragraphs) - 5} más.")
            log_lines.append("")
            
        if interactives:
            log_lines.append(" ELEMENTOS INTERACTIVOS EN ESTA VISTA:")
            for i in interactives[:10]:
                log_lines.append(f"  • [{i['id']}] {i['type']} (tag: <{i['tag']}>) -> \"{i['text']}\"")
            if len(interactives) > 10:
                log_lines.append(f"  ... y {len(interactives) - 10} más interactivos.")
            log_lines.append("")
            
        log_lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        log_lines.append(" GUÍA COGNITIVA: El DOM actual se ha actualizado. Si localizas tu objetivo, interactúa directamente usando su ID. Si necesitas seguir explorando, puedes ejecutar SCROLL 'down' nuevamente.")
        
        return "\n".join(log_lines)
    except Exception as e:
        try:
            logger.warning(f"Scroll suave falló ({e}), aplicando scroll instantáneo...")
            if direction == "down":
                await controller.page.evaluate("window.scrollBy(0, window.innerHeight * 0.8)")
            elif direction == "up":
                await controller.page.evaluate("window.scrollBy(0, -window.innerHeight * 0.8)")
            elif direction == "bottom":
                await controller.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            elif direction == "top":
                await controller.page.evaluate("window.scrollTo(0, 0)")
            await asyncio.sleep(0.2)
            await dom_extract(controller, is_scroll=True)
            return f"✅ Scroll '{direction}' realizado (modo instantáneo fallback)."
        except Exception as ex:
            return f"❌ Error haciendo scroll: {ex}"


async def scroll_to_element(controller: Any, target_id: str) -> str:
    async def _logic(ctrl, frame, selector):
        await frame.locator(selector).first.evaluate(
            "(e) => e?.scrollIntoView({behavior: 'smooth', block: 'center'})"
        )
        await asyncio.sleep(0.8)
        return "✅ Scroll hasta el elemento realizado."
    return await execute_with_retry(controller, _logic, target_id)


async def search_dom_for_text(controller: Any, query: str) -> str:
    try:
        if not controller.page or controller.page.is_closed():
            return "❌ Error: No hay ninguna página activa."
        
        query = query.strip()
        if not query:
            return "❌ Error: La consulta de búsqueda no puede estar vacía."
        
        logger.info(f"[SEARCH]  Iniciando búsqueda case-insensitive y sin tildes para: '{query}'")
        
        # `__SELECTOR_PULSABLE__` sale de core/registry.py, como en la lectura del DOM: si no
        # coinciden, SEARCH da IDs que CLICK no reconoce.
        js_search = con_ayudas(leer_js('buscar_en_dom.js')).replace(
            "__SELECTOR_PULSABLE__", SELECTOR_PULSABLE)

        # Cada marco con su plazo (_plazo_marco): un marco mudo no bloquea la búsqueda.
        # gather devuelve los resultados en el orden de los marcos.
        _plazo_busqueda = _plazo_marco(controller)

        # Cada marco numera desde su propia base (start_id + n * PASO_IDS, como en
        # `_recoger_de_los_frames`), para que los IDs no choquen entre documentos.
        async def _buscar_en(marco, base):
            try:
                return await asyncio.wait_for(
                    marco.evaluate(js_search, {"query": query, "start_id": base}),
                    timeout=_plazo_busqueda)
            except asyncio.TimeoutError:
                return None  # Marco que no contesta: se cuenta aparte.
            except Exception as e:
                logger.debug(f"[SEARCH] Error evaluando frame: {e}")
                return []

        vivos = [f for f in controller.page.frames if not f.is_detached()]
        all_matches = []
        mudos = 0
        principal_mudo = False
        for i, matches in enumerate(await asyncio.gather(*[_buscar_en(f, 1 + n * PASO_IDS)
                                                           for n, f in enumerate(vivos)])):
            if matches is None:
                mudos += 1
                principal_mudo = principal_mudo or i == 0
            elif matches:
                all_matches.extend(matches)

        # Los marcos mudos se avisan siempre. Si el principal (marco 0) es uno,
        # lo encontrado vendría solo de sus iframes.
        no_contestaron = ""
        if mudos:
            no_contestaron = (f"({mudos} de {len(vivos)} marcos de la página no contestaron a tiempo"
                              + (", entre ellos el principal," if principal_mudo else "")
                              + " y no se pudo mirar en ellos.)")

        if not all_matches:
            if mudos:
                # No es lo mismo "no esta" que "no se pudo mirar en todas partes".
                return (f"❌ No se encontró ninguna coincidencia para la búsqueda: '{query}'. "
                        + no_contestaron)
            return f"❌ No se encontró ninguna coincidencia para la búsqueda: '{query}'."
            
        unique_matches = []
        seen_ids = set()
        seen_selectors = set()

        # Ordenar por puntaje antes de quitar repetidos: varios textos de una fila
        # caen en un mismo elemento; queda el que mejor casa, no el primero del HTML.
        all_matches = sorted(all_matches, key=lambda x: x.get("score", 0.0), reverse=True)

        for m in all_matches:
            if m.get("id"):
                if m["id"] in seen_ids:
                    continue
                seen_ids.add(m["id"])
            if m.get("selector"):
                if m["selector"] in seen_selectors:
                    continue
                seen_selectors.add(m["selector"])
            unique_matches.append(m)
            
        registered_count = 0
        for m in unique_matches:
            if m.get("id") is not None:
                controller.interactive_elements[m["id"]] = {
                    "primary": m["selector"],
                    "fallback": m.get("fallback_selector"),
                    "tag": m["tag"],
                    "text": m["content"],
                    "clave": bool(m.get("clave"))
                }
                registered_count += 1
                
        # Los elementos con ID van primero; cada sección se recorta a diez.
        # sorted() es estable: el orden por puntaje se mantiene en cada grupo.
        _con_id_primero = lambda ms: sorted(ms, key=lambda m: m.get("id") is None)
        in_viewport = _con_id_primero([m for m in unique_matches if m.get("in_viewport")])
        out_viewport = _con_id_primero([m for m in unique_matches if not m.get("in_viewport")])

        lines = [
            f" RESULTADOS DE BÚSQUEDA ('{query}'):",
            f"Se encontraron {len(unique_matches)} coincidencias. Se registraron {registered_count} elementos interactivos en la memoria de Atlas.\n"
        ]
        if no_contestaron:
            lines.append(f"⚠️ {no_contestaron} Puede haber más coincidencias que estas.\n")
        
        if in_viewport:
            lines.append(" VISIBLES EN PANTALLA ACTUAL (Interactúa directamente):")
            for m in in_viewport[:10]:
                id_str = f"[{m['id']}]" if m['id'] else "[solo texto]"
                score_pct = int(m.get("score", 1.0) * 100)
                lines.append(f"  • {id_str} {m['type']} (tag: <{m['tag']}>) -> \"{m['content']}\" [Coincidencia: {score_pct}%]")
            if len(in_viewport) > 10:
                lines.append(f"  ... y {len(in_viewport) - 10} más visibles.")
            lines.append("")
            
        if out_viewport:
            lines.append(" FUERA DE PANTALLA (Usa SCROLL o scroll_to para verlos):")
            for m in out_viewport[:10]:
                id_str = f"[{m['id']}]" if m['id'] else "[solo texto]"
                pos_hint = "ABAJO" if m['rect_top'] > 0 else "ARRIBA"
                score_pct = int(m.get("score", 1.0) * 100)
                lines.append(f"  • {id_str} {m['type']} (tag: <{m['tag']}>) -> \"{m['content']}\" [Posición: {pos_hint}] [Coincidencia: {score_pct}%]")
            if len(out_viewport) > 10:
                lines.append(f"  ... y {len(out_viewport) - 10} más fuera de pantalla.")
                
        lines.append(
            "\n💡 Ya puedes interactuar: usa CLICK o TYPE directamente sobre cualquiera de estos IDs, "
            "incluso los que están FUERA DE PANTALLA. El sistema hace el scroll hasta el elemento por ti. "
            "No hace falta que scrollees para llegar a ellos.\n"
            "Los marcados [solo texto] no se pueden pulsar: son para leer. Actúa siempre "
            "con el número, nunca con el texto."
        )

        result_text = "\n".join(lines)

        # Guarda los IDs en el controlador (last_search_ids) para recordárselos si el
        # agente hace scroll en vez de usarlos (ver core/executor.SmartExecutor).
        interactive_ids = [m["id"] for m in unique_matches if m.get("id") is not None]
        if interactive_ids:
            controller.last_search_ids = interactive_ids
            controller.last_search_result_text = result_text

        return result_text
        
    except Exception as e:
        return f" Error ejecutando SEARCH: {e}"


@action_registry.register("CLICK")
async def _cmd_click(controller: Any, action: dict, context: str) -> str:
    """Ejecuta un click en un elemento específico."""
    result = await click(controller, extract_target_id(action))
    await asyncio.sleep(0.2)
    return result


@action_registry.register("DOUBLE_CLICK")
async def _cmd_double_click(controller: Any, action: dict, context: str) -> str:
    """Ejecuta un doble click en un elemento específico."""
    result = await double_click(controller, extract_target_id(action))
    await asyncio.sleep(0.2)
    return result


@action_registry.register("RIGHT_CLICK")
async def _cmd_right_click(controller: Any, action: dict, context: str) -> str:
    """Ejecuta un click derecho en un elemento."""
    return await right_click(controller, extract_target_id(action))


@action_registry.register("HOVER")
async def _cmd_hover(controller: Any, action: dict, context: str) -> str:
    """Pasa el ratón sobre un elemento (útil para menús desplegables)."""
    return await hover(controller, extract_target_id(action))


@action_registry.register("TYPE")
async def _cmd_type(controller: Any, action: dict, context: str) -> str:
    """Escribe texto en un campo de entrada."""
    key_val = action.get("key") or "Enter"
    do_enter = str(key_val).lower() == "enter"
    text = action.get("value") or action.get("text") or ""
    return await type_text(controller, extract_target_id(action), text, press_enter=do_enter)


# Escribir sin pulsar Enter se hace con TYPE y key: "None"; no hay
# comando aparte para ello.


@action_registry.register("FILL_FORM")
async def _cmd_fill_form(controller: Any, action: dict, context: str) -> str:
    """Rellena varios campos de un formulario de una vez."""
    campos = action.get("campos") or action.get("fields") or []
    if isinstance(campos, dict):
        campos = [{"target_id": k, "valor": v} for k, v in campos.items()]
    return await rellenar_formulario(controller, campos)


@action_registry.register("CLEAR")
async def _cmd_clear(controller: Any, action: dict, context: str) -> str:
    """Limpia el contenido de un campo de texto."""
    return await clear_field(controller, extract_target_id(action))


@action_registry.register("SELECT")
async def _cmd_select(controller: Any, action: dict, context: str) -> str:
    """Selecciona una opción en un elemento <select>."""
    val = action.get("value") or action.get("text") or action.get("target_id") or ""
    return await select_option(controller, extract_target_id(action), val)


@action_registry.register("CHECK")
async def _cmd_check(controller: Any, action: dict, context: str) -> str:
    """Marca o desmarca un checkbox o radio button."""
    return await check_element(controller, extract_target_id(action))


@action_registry.register("KEY")
async def _cmd_key(controller: Any, action: dict, context: str) -> str:
    """Presiona una tecla específica en el teclado o en un elemento."""
    tid = extract_target_id(action)
    return await key_press(controller, action.get("key") or "Enter", target_id=tid if tid else None)


@action_registry.register("SCROLL")
async def _cmd_scroll(controller: Any, action: dict, context: str) -> str:
    """Scroll de la página, o de un contenedor si se indica un ID. `pixels` opcional."""
    direccion = action.get("direction") or "down"
    pixels = action.get("pixels") or action.get("amount") or action.get("px")
    dentro_de = extract_target_id(action)
    if dentro_de:
        return await scroll_dentro_de(controller, dentro_de, direccion, pixels)
    return await scroll(controller, direccion, pixels)


@action_registry.register("SCROLL_TO")
async def _cmd_scroll_to(controller: Any, action: dict, context: str) -> str:
    """Hace scroll hasta que un elemento específico sea visible."""
    return await scroll_to_element(controller, extract_target_id(action))


@action_registry.register("SEARCH")
async def _cmd_search(controller: Any, action: dict, context: str) -> str:
    """Busca ocurrencias de un texto o botón en toda la página de forma insensible a mayúsculas y acentos."""
    query = action.get("value") or action.get("query") or action.get("target") or ""
    return await search_dom_for_text(controller, str(query).strip())


async def upload_file(controller: Any, target_id: str, file_path: str) -> str:
    """Sube un archivo local al input de tipo file seleccionado."""
    async def _logic(ctrl, frame, selector, path_val):
        import os
        abs_path = os.path.abspath(path_val)
        if not os.path.exists(abs_path):
            # Si la ruta no existe, busca en el directorio de trabajo y en `datos/descargas`
            # (no en `logs/`): las descargas son archivos del usuario.
            from core.paths import datos_dir
            downloads_dir = os.path.join(datos_dir(), "descargas")
            possible_paths = [
                os.path.join(os.getcwd(), path_val),
                os.path.join(downloads_dir, path_val),
                os.path.join(downloads_dir, os.path.basename(path_val))
            ]
            found = False
            for p in possible_paths:
                if os.path.exists(p):
                    abs_path = p
                    found = True
                    break
            if not found:
                return f" Error: El archivo '{path_val}' no existe en el sistema local."

        await frame.wait_for_selector(selector, timeout=_plazo(ctrl, 5000), state="attached")
        await frame.locator(selector).first.set_input_files(abs_path)
        
        # No disparar `change` ni `input` a mano: set_input_files ya los dispara y la web subiría
        # el archivo dos veces.
        
        file_name = os.path.basename(abs_path)
        return f" Archivo '{file_name}' cargado con éxito en el elemento [{target_id}]."
    
    return await execute_with_retry(controller, _logic, target_id, file_path)


async def drag_and_drop(controller: Any, source_id: str, target_id: str) -> str:
    """Arrastra un elemento origen y lo suelta sobre un elemento destino."""
    try:
        frame_src, selector_src = await resolve_frame_and_selector(controller, source_id)
        frame_dst, selector_dst = await resolve_frame_and_selector(controller, target_id)
        
        if selector_src.startswith("ERROR_ID_") or selector_dst.startswith("ERROR_ID_"):
            return f" Error: No se pudo encontrar el selector de origen [{source_id}] o destino [{target_id}]."
            
        if frame_src != frame_dst:
            name_src = getattr(frame_src, 'name', '') or getattr(frame_src, 'url', 'main')
            name_dst = getattr(frame_dst, 'name', '') or getattr(frame_dst, 'url', 'main')
            return f"⚠️ Limitación: No se puede arrastrar entre diferentes frames (origen en frame '{name_src}' y destino en '{name_dst}')."
            
        await frame_src.wait_for_selector(selector_src, timeout=_plazo(controller, 5000), state="visible")
        await frame_src.wait_for_selector(selector_dst, timeout=_plazo(controller, 5000), state="visible")
        
        # Drag and drop nativo primero; el sintético solo si este falla: lanzar los dos da dos
        # `drop`.
        try:
            await frame_src.drag_and_drop(selector_src, selector_dst, timeout=_plazo(controller, 3000))
            await asyncio.sleep(0.2)
            return f"✅ Elemento [{source_id}] arrastrado y soltado con éxito sobre [{target_id}]."
        except Exception as native_err:
            logger.debug(f"[DRAG] Drag nativo falló/excedió tiempo ({native_err}), procediendo con hybrid dispatch...")

        try:
            js_drag_drop = """
            (args) => {
                const src = document.querySelector(args.src);
                const dst = document.querySelector(args.dst);
                if (!src || !dst) return false;
                
                const dataTransfer = new DataTransfer();
                
                const dragstart = new DragEvent('dragstart', { bubbles: true, cancelable: true, dataTransfer });
                src.dispatchEvent(dragstart);
                
                const dragenter = new DragEvent('dragenter', { bubbles: true, cancelable: true, dataTransfer });
                dst.dispatchEvent(dragenter);
                
                const dragover = new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer });
                dst.dispatchEvent(dragover);
                
                const drop = new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer });
                dst.dispatchEvent(drop);
                
                const dragend = new DragEvent('dragend', { bubbles: true, cancelable: true, dataTransfer });
                src.dispatchEvent(dragend);
                return true;
            }
            """
            soltado = await frame_src.evaluate(js_drag_drop, {"src": selector_src, "dst": selector_dst})
        except Exception as js_err:
            logger.warning(f"[DRAG] Error en fallback JS drag: {js_err}")
            return f"❌ Error ejecutando drag and drop: no funcionó ni el arrastre nativo ni el de respaldo ({js_err})."
        if not soltado:
            return (f"❌ Error ejecutando drag and drop: el arrastre nativo falló y el de respaldo "
                    f"no encontró el origen [{source_id}] o el destino [{target_id}] en la página.")

        await asyncio.sleep(0.3)
        return f"✅ Elemento [{source_id}] arrastrado y soltado con éxito sobre [{target_id}]."
    except Exception as e:
        return f"❌ Error ejecutando drag and drop: {e}"


# UPLOAD es solo un alias de tolerancia de UPLOAD_FILE, no un comando aparte.
@action_registry.register("UPLOAD_FILE")
@action_registry.register("UPLOAD")
async def _cmd_upload(controller: Any, action: dict, context: str) -> str:
    """Sube un archivo local a la página web."""
    tid = extract_target_id(action)
    val = action.get("value") or action.get("text") or action.get("file") or ""
    return await upload_file(controller, tid, val)


# DRAG es un alias de tolerancia de DRAG_AND_DROP; no se ofrece en el esquema.
@action_registry.register("DRAG_AND_DROP")
@action_registry.register("DRAG")
async def _cmd_drag_and_drop(controller: Any, action: dict, context: str) -> str:
    """Arrastra un elemento y lo suelta en otro."""
    source = action.get("source_id") or action.get("source") or extract_target_id(action)
    
    dest = action.get("target_id") or action.get("destination")
    if not dest:
        used_target_as_source = (str(source).strip() == str(action.get("target")).strip())
        if used_target_as_source:
            dest = action.get("value") or ""
        else:
            dest = action.get("target") or action.get("value") or ""
            
    return await drag_and_drop(controller, str(source).strip(), str(dest).strip())






