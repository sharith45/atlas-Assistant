"""Detecta muros de verificación humana (captcha) en la página antes de actuar."""

import asyncio
import time
import logging
from typing import Any, Optional

logger = logging.getLogger('AtlasCommands')

# Preventiva, con plazo (`_PLAZO_CAPTCHA`): si no responde, la acción sigue.
# Un muro real se verá en el DOM del turno.
_PLAZO_CAPTCHA = 2.0

# Última página comprobada sin muro. Solo se recuerda si no había muro: con muro se
# mira siempre, porque el usuario puede haberlo resuelto.
_ULTIMA_LIMPIA = {"url": None, "cuando": 0.0}

# Frases de muro que busca el JS de la página, para usarlas con el texto
# ya leído sin pedirlo otra vez.
_FRASES_DE_MURO = (
    'please verify you are human',
    'please verify you are a human',
    # Las frases de muro solo cuentan en páginas cortas (la de Cloudflare incluida).
    'verifying you are human',
    'verify you are human',
    'verify that you are human',
    'comprueba que no eres un robot',
    'comprobar que no eres un robot',
    'unusual traffic from your computer network',
    'tráfico inusual de tu red de ordenadores',
    # Frases de Google en español. Sin ellas, su muro pasa por limpio en un Chrome en español.
    'tráfico inusual procedente de tu red de ordenadores',
    'please complete the security check',
    'solve the challenge',
    'please verify you are not a robot',
    'complete the captcha',
    'hcaptcha challenge',
    'recaptcha challenge',
    'security check to access',
    'enable cookies and enable javascript',
)
# Se mira el título, que Cloudflare traduce al idioma del navegador.
# Su widget va en un shadow root cerrado, inaccesible con querySelector.
_TITULOS_DE_MURO = ('just a moment...', 'please wait...', 'un momento…', 'un momento...')
_PREFIJO_TITULO_MURO = 'attention required'

# Tope de caracteres visibles para que una frase de muro cuente: una página más larga
# no es un muro aunque la cite. El título cuenta siempre.
_TOPE_TEXTO_DE_MURO = 2000

# Lado minimo, en pixeles, que debe tener la parte visible de un elemento de
# muro para contar como a la vista.
_LADO_MINIMO_MURO = 30

# Selectores que delatan un muro sin frase conocida. NAVIGATE los mide con
# `js_muro_por_selector()`.
_SELECTORES_DE_MURO = (
    '#challenge-running',
    '#cf-challenge',
    '#turnstile-wrapper',
    'iframe[src*="recaptcha/api2/bframe"]',
    'iframe[src*="recaptcha/api2/anchor"]',
    'iframe[src*="hcaptcha.com/box"]',
    '#captcha-container',
    '.captcha-delivery',
    # El muro de DataDome es un iframe sin título ni texto: se detecta por el origen de su src.
    'iframe[src*="captcha-delivery.com"]',
    '#px-captcha',
)

# A la vista: dentro de la ventana, con lado mínimo `_LADO_MINIMO_MURO` y sin
# antepasados ocultos. La placa invisible de reCAPTCHA nunca cuenta.
_JS_MURO_POR_SELECTOR = """() => {
            const captchaSelectors = __SELECTORES_DE_MURO__;
            const lado = __LADO_MINIMO_MURO__;
            const anchoVentana = window.innerWidth || document.documentElement.clientWidth || 0;
            const altoVentana = window.innerHeight || document.documentElement.clientHeight || 0;
            const seVe = (el) => {
                if (el.tagName === 'IFRAME' && /[?&]size=invisible(&|$)/i.test(el.getAttribute('src') || '')) {
                    return false;
                }
                const rect = el.getBoundingClientRect();
                const ancho = Math.min(rect.right, anchoVentana) - Math.max(rect.left, 0);
                const alto = Math.min(rect.bottom, altoVentana) - Math.max(rect.top, 0);
                if (ancho < lado || alto < lado) {
                    return false;
                }
                if (window.getComputedStyle(el).visibility !== 'visible') {
                    return false;
                }
                let opacidad = 1;
                for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
                    const estilo = window.getComputedStyle(n);
                    opacidad *= parseFloat(estilo.opacity);
                    if (estilo.display === 'none' || !(opacidad >= 0.1)) {
                        return false;
                    }
                }
                return true;
            };
            for (const selector of captchaSelectors) {
                try {
                    for (const el of document.querySelectorAll(selector)) {
                        if (seVe(el)) {
                            return selector;
                        }
                    }
                } catch (e) {}
            }
            return '';
        }"""


def _js_con_las_frases(js: str) -> str:
    """Inserta en `js` las frases y los selectores de muro de sus tuplas.

    Las tuplas son la única fuente: el JS y `_hay_muro_en` las comparten.
    """
    import json
    return (js.replace('__FRASES_DE_MURO__', json.dumps(list(_FRASES_DE_MURO), ensure_ascii=False))
              .replace('__TITULOS_DE_MURO__', json.dumps(list(_TITULOS_DE_MURO), ensure_ascii=False))
              .replace('__PREFIJO_TITULO_MURO__', json.dumps(_PREFIJO_TITULO_MURO))
              .replace('__SELECTORES_DE_MURO__', json.dumps(list(_SELECTORES_DE_MURO)))
              .replace('__TOPE_TEXTO_DE_MURO__', json.dumps(_TOPE_TEXTO_DE_MURO))
              .replace('__LADO_MINIMO_MURO__', json.dumps(_LADO_MINIMO_MURO)))


def js_muro_por_selector() -> str:
    """Devuelve el JS que dice si hay algún selector de muro a la vista (true o false),
    para llamarlo desde otro guion.
    """
    return "() => !!(" + _js_con_las_frases(_JS_MURO_POR_SELECTOR) + ")()"


def _hay_muro_en(titulo: str, texto: str) -> bool:
    t = (titulo or '').lower().strip()
    if t in _TITULOS_DE_MURO or t.startswith(_PREFIJO_TITULO_MURO):
        return True
    # Igual que el JS de `check_captcha`: espacios juntados y, si el texto pasa de
    # `_TOPE_TEXTO_DE_MURO`, las frases no cuentan.
    visible = ' '.join((texto or '').split())
    if len(visible) > _TOPE_TEXTO_DE_MURO:
        return False
    cuerpo = visible.lower()
    return any(f in cuerpo for f in _FRASES_DE_MURO)
_VIDA_SEG = 30.0

async def check_captcha(controller: Any, titulo: Optional[str] = None,
                        texto: Optional[str] = None,
                        muro: Optional[bool] = None) -> Optional[str]:
    """Dice si hay un CAPTCHA o bloqueo de Cloudflare en pantalla.

    Con `titulo` y `texto` no relee la página: una evaluate puede agotar su plazo.
    `muro` viene de `js_muro_por_selector`; None si no se sabe.
    """
    if not controller.page or controller.page.is_closed():
        return None
    if titulo is not None and texto is not None:
        if muro or _hay_muro_en(titulo, texto):
            try:
                url = controller.page.url
            except Exception:
                url = "?"
            logger.warning(f"Muro de CAPTCHA en '{url}' por "
                           f"{'selector' if muro else 'titulo o frase'}")
            return (f"[HUMAN_INTERVENTION] 🚨 Bloqueo por CAPTCHA/Cloudflare detectado en "
                    f"'{url}'. Se requiere resolver el desafío en el navegador.")
        # Solo se anota en `_ULTIMA_LIMPIA` si se comprobaron también los selectores de muro.
        # Si no, el siguiente CLICK o TYPE vuelve a mirar.
        if muro is not None and getattr(controller, "_remoto", None) is not None:
            try:
                _ULTIMA_LIMPIA["url"] = controller.page.url
                _ULTIMA_LIMPIA["cuando"] = time.time()
            except Exception:
                pass
        return None
    remoto = getattr(controller, "_remoto", None) is not None
    url_actual = None
    if remoto:
        try:
            url_actual = controller.page.url
        except Exception:
            url_actual = None
        if (url_actual and _ULTIMA_LIMPIA["url"] == url_actual
                and (time.time() - _ULTIMA_LIMPIA["cuando"]) < _VIDA_SEG):
            return None  # Comprobada hace poco y sin muro.
    try:
        # Con plazo: es preventiva y no debe retrasar la acción pedida por el usuario.
        # Devuelve el motivo ('titulo', la frase o el selector) o ''.
        captcha_detected = await asyncio.wait_for(controller.page.evaluate(_js_con_las_frases("""() => {
            const title = (document.title || '').toLowerCase().trim();
            if (__TITULOS_DE_MURO__.includes(title) || title.startsWith(__PREFIJO_TITULO_MURO__)) {
                return 'titulo';
            }
            if (document.body) {
                // Los primeros 20.000 caracteres bastan: un muro de CAPTCHA o de
                // Cloudflare no esconde su aviso en el pie, es lo unico que hay en
                // la pagina. Serializar el texto ENTERO fuerza un layout completo,
                // y esto corre al empezar cada NAVIGATE y cada CLICK: 1.440 ms
                // medidos en el log del 11/09 a las 05:40.
                // Y por lo mismo, en una pagina larga las frases no cuentan: un
                // articulo que CITA el aviso no es un muro (01/11/2026, tope en
                // `_TOPE_TEXTO_DE_MURO`; `_hay_muro_en` hace la misma cuenta).
                const visible = (document.body.innerText || '').slice(0, 20000).replace(/\\s+/g, ' ').trim();
                if (visible.length <= __TOPE_TEXTO_DE_MURO__) {
                    const bodyText = visible.toLowerCase();
                    const captchaPhrases = __FRASES_DE_MURO__;
                    for (const phrase of captchaPhrases) {
                        if (bodyText.includes(phrase)) {
                            return 'frase "' + phrase + '"';
                        }
                    }
                }
            }
            // Los selectores de muro: los mismos que mide la lectura de NAVIGATE.
            const selector = (__JS_MURO_POR_SELECTOR__)();
            return selector ? 'selector ' + selector : '';
        }""".replace("__JS_MURO_POR_SELECTOR__", _JS_MURO_POR_SELECTOR))), timeout=_PLAZO_CAPTCHA)
        if captcha_detected:
            current_url = controller.page.url
            logger.warning(f"Muro de CAPTCHA en '{current_url}' por {captcha_detected}")
            return f"[HUMAN_INTERVENTION] 🚨 Bloqueo por CAPTCHA/Cloudflare detectado en '{current_url}'. Se requiere resolver el desafío en el navegador."
        if remoto and url_actual:
            _ULTIMA_LIMPIA["url"] = url_actual
            _ULTIMA_LIMPIA["cuando"] = time.time()
    except Exception as e:
        logger.debug(f"Error detectando CAPTCHA: {e}")
    return None
