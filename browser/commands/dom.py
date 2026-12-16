"""Lectura del DOM de la página: extrae elementos y texto cuando la página ya se ha asentado."""

import logging
import asyncio
import time
import hashlib
import json
import re
from typing import Any, Optional
from core.registry import (action_registry, execute_with_retry,
                           extract_target_id, SELECTOR_PULSABLE)
from browser.commands.form_utils import con_ayudas
from browser.commands.js_loader import leer_js

logger = logging.getLogger('AtlasCommands')


def _sin_huecos(linea: str) -> str:
    """Quita los dobles espacios que deja la eliminación de emojis y los que ya trae la página.

    Se aplica línea a línea: sobre el texto entero puede comerse los saltos de línea.
    """
    linea = re.sub(r"[ \t]{2,}", " ", str(linea))
    # Quita el espacio que deja un emoji tras el `**` de apertura en los adornos de markdown.
    # Quitar también el de cierre pega la etiqueta al valor.
    linea = re.sub(r"(?<![^\s])\*\* +", "**", linea)
    linea = linea.replace("[ ", "[")
    linea = re.sub(r"^(#{1,6}) *", r"\1 ", linea)
    return linea.rstrip()


def _pie_de_lo_que_no_se_ve(eval_result: dict, can_scroll_down: bool, tras_scroll: bool = False) -> str:
    """Pie con lo que hay fuera de la lectura: no se enseña, pero sí se dice que existe.

    `tras_scroll`: el pie va tras la lectura anterior y lo que destapó el scroll.
    """
    avisos = []
    fuera_arriba = eval_result.get('fueraArriba') or 0
    fuera_abajo = eval_result.get('fueraAbajo') or 0
    if fuera_abajo:
        avisos.append(f"{fuera_abajo} elemento(s) MÁS ABAJO — usa SCROLL direction 'down'")
    if fuera_arriba:
        avisos.append(f"{fuera_arriba} elemento(s) MÁS ARRIBA — usa SCROLL direction 'up'")
    for aviso in (eval_result.get('escondido') or []):
        avisos.append(f"{aviso} — hay contenido que no se ve hasta abrirlo o desplazarlo")

    pie = "\n\n---\nUsa el ID [número] para interactuar con elementos."
    if tras_scroll:
        pie += ("\nLo que sale bajo el último «NUEVO CONTENIDO VISIBLE (SCROLL)» es lo que se ve AHORA en "
                "pantalla; lo de encima se leyó antes de desplazarte y sus ID siguen valiendo.")
    else:
        pie += "\nLo de arriba es lo que se ve AHORA en pantalla, nada más."
    if avisos:
        pie += "\n\nFUERA DE LA VISTA:"
        for a in avisos:
            pie += f"\n  · {a}"
        pie += ("\nQue algo no salga aquí no significa que no esté en la página: "
                "puede estar más abajo, o plegado. Muévete y vuelve a mirar.")
    elif can_scroll_down:
        pie += "\n\nFUERA DE LA VISTA:\n  · La página continúa hacia abajo — usa SCROLL direction 'down'."
    return pie


# El lector de DOM vive en `window` del marco y se invoca por su nombre.
# La definicion se envia una sola vez; despues solo viaja una llamada corta.
_NOMBRE_LECTOR = "__atlasLeerDom"

# Devuelve `null` si el lector no está en el marco (primera vez, o la página navegó).
# En ese caso hay que definirlo.
_LLAMADA_CORTA = (
    "(args) => (typeof window." + _NOMBRE_LECTOR + " === 'function' "
    "? window." + _NOMBRE_LECTOR + "(args) : null)"
)


def _js_que_define(js_code: str) -> str:
    """Envuelve `js_code` para que, además de ejecutarse, la flecha quede guardada en `window`.

    `js_code` llega como `<ayudas>` y `(args) => {...}`; las ayudas van dentro de la función.
    """
    marca = "(args) => {"
    i = js_code.find(marca)
    if i < 0:
        return js_code
    ayudas, flecha = js_code[:i], js_code[i:]
    return ("(args) => {\n"
            + ayudas
            + "\nwindow." + _NOMBRE_LECTOR + " = " + flecha + ";\n"
            + "return window." + _NOMBRE_LECTOR + "(args);\n}")


# Vigía en `window.__atlasVigia`. No usar `__atlasPulso`: lo usa el sondeo de navigation.py.
# Recuenta como mucho cada 250 ms.
_JS_VIGIA_DE_MANEJABLES = """
(() => {
    if (window.__atlasVigia) return;
    const sel = __SEL__;
    const p = window.__atlasVigia = { sel: sel, manejables: -1, desde: 0, ultimaLarga: 0 };
    try {
        new PerformanceObserver((lista) => {
            for (const e of lista.getEntries()) p.ultimaLarga = Math.max(p.ultimaLarga, e.startTime + e.duration);
        }).observe({ type: 'longtask', buffered: true });
    } catch (e) {}
    let programado = false;
    const recontar = () => {
        programado = false;
        let n = 0;
        try { n = document.querySelectorAll(sel).length; } catch (e) {}
        if (n !== p.manejables) { p.manejables = n; p.desde = performance.now(); }
    };
    const programar = () => { if (!programado) { programado = true; setTimeout(recontar, 250); } };
    const vigilar = () => {
        if (!document.documentElement) { setTimeout(vigilar, 50); return; }
        try { new MutationObserver(programar).observe(document.documentElement, { childList: true, subtree: true }); } catch (e) {}
        programar();
    };
    vigilar();
    document.addEventListener('DOMContentLoaded', programar);
})();
"""


def _js_que_instala(js_code: str) -> str:
    """Instala el lector como guion de arranque; no devuelve nada.

    Se envía una vez por sesión: el navegador lo aplica a cada documento y marco nuevo.
    """
    marca = "(args) => {"
    i = js_code.find(marca)
    if i < 0:
        return ""
    ayudas, flecha = js_code[:i], js_code[i:]
    return ("(() => {\n" + ayudas
            + "\nwindow." + _NOMBRE_LECTOR + " = " + flecha + ";\n"
            + _JS_VIGIA_DE_MANEJABLES.replace("__SEL__", json.dumps(_SELECTOR_HUELLA))
            + "\n})();")


async def _asegurar_lector_instalado(controller, js_code: str) -> None:
    """Registra el lector como guion de arranque (`add_init_script`); sobrevive a las
    navegaciones.

    No hace falta servir un fichero: una página https no puede cargar `file://` ni
    `http://127.0.0.1`.
    """
    if getattr(controller, "_lector_dom_instalado", False):
        return
    guion = _js_que_instala(js_code)
    if not guion:
        return
    try:
        await controller.context.add_init_script(guion)
        controller._lector_dom_instalado = True
        logger.debug("[DOM] Lector instalado en el navegador: los siguientes turnos "
                     "solo mandan la llamada corta.")
    except Exception as e:
        # Si no se puede instalar, se sigue: cada marco recibe la definicion la primera vez
        # que se le pide (ver `_leer_con_lector`).
        logger.debug(f"[DOM] No se pudo instalar el lector como guion de arranque: {e}")


async def _leer_con_lector(destino, js_code: str, args: dict, plazo: float):
    """Pide el DOM con el mínimo de datos.

    Primero va la llamada corta. Si el documento es anterior al guion de arranque, va la
    definición completa, que deja el lector en el `window` del marco.
    """
    # Plazo corto (`_PLAZO_SONDEO`) solo como atajo: si vence, se lee con el plazo completo.
    # Una página recién navegada puede estar ocupada, no muda.
    try:
        res = await asyncio.wait_for(destino.evaluate(_LLAMADA_CORTA, args),
                                     timeout=min(_PLAZO_SONDEO, plazo))
    except asyncio.TimeoutError:
        # Marco ocupado (no mudo): se repite la llamada corta con el plazo completo;
        # subir ahí la definición completa sería pagar dos veces.
        res = await asyncio.wait_for(destino.evaluate(_LLAMADA_CORTA, args), timeout=plazo)
    except Exception:
        res = None  # Sin respuesta: se decidira con la lectura completa.
    if res is not None:
        return res
    return await asyncio.wait_for(
        destino.evaluate(_js_que_define(js_code), args), timeout=plazo)


# Plazo de respuesta de un marco. Como se leen a la vez, es el techo de la lectura.
# El remoto tiene más margen: el código sube por la conexión.
_PLAZO_MARCO_LOCAL = 5.0
_PLAZO_MARCO_REMOTO = 8.0

# Plazo para el titulo de la pagina. Es orientativo: si no llega, se informa
# "Pagina en transicion" y se sigue.
_PLAZO_TITULO = 2.0

# Un marco que no contesta en este plazo se da por mudo (anuncio, iframe dormido u otro
# origen sin acceso). Esperarlo más no compensa.
_PLAZO_SONDEO = 1.5


def _plazo_marco(controller) -> float:
    return (_PLAZO_MARCO_REMOTO if getattr(controller, "_remoto", None) is not None
            else _PLAZO_MARCO_LOCAL)


# Huella de la página: nodos, elementos del selector y readyState.
# No usar `innerHTML.length`: serializa el documento entero.
_JS_HUELLA = """(sel) => ({
    htmlLength: document.getElementsByTagName('*').length,
    elemCount: document.querySelectorAll(sel).length,
    readyState: document.readyState
})"""

# Selector de los elementos con los que se puede interactuar. Es el unico que usan
# `_esperar_dom_asentado`, el vigia, NAVIGATE y el pulso del ejecutor.
_SELECTOR_HUELLA = ('a, button, input:not([type="submit"]):not([type="button"])'
                    ':not([type="reset"]), textarea, select, [contenteditable="true"], '
                    '[role="button"], [role="link"], [role="menuitem"], [role="tab"], '
                    '[role="combobox"], [role="checkbox"], [role="radio"], [role="textbox"]')


# Hash de 32 bits del contenido de los manejables (hasta 400).
# Lo usan extraer_dom.js y el pulso: cambiarlo en uno obliga a cambiar el otro.
_JS_FIRMA_FN = """function __atlasFirma(sel) {
    let h = 5381, n = 0, els;
    try { els = document.querySelectorAll(sel); } catch (e) { return 0; }
    for (const e of els) {
        if (++n > 400) break;
        const s = (e.tagName || '') + '|' + (e.getAttribute('aria-label') || '') + '|'
            + (e.value != null ? String(e.value).slice(0, 40) : '') + '|'
            + ((e.textContent || '').trim().slice(0, 40)) + '|'
            + (e.checked ? 1 : 0) + (e.disabled ? 1 : 0) + '|'
            + (e.getAttribute('aria-pressed') || '') + (e.getAttribute('aria-expanded') || '');
        for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0;
    }
    return h;
}"""


def js_pulso_con_firma() -> str:
    """Pulso tras una acción: recuentos y firma en un solo viaje.

    Recibe `_SELECTOR_HUELLA` y devuelve {h: nodos, e: manejables, f: firma}.
    Los recuentos son los de `_JS_HUELLA`, que usa también el ejecutor.
    """
    return ("(sel) => { " + _JS_FIRMA_FN
            + " const p = (" + _JS_HUELLA + ")(sel);"
            + " return {h: p.htmlLength, e: p.elemCount, f: __atlasFirma(sel)}; }")


def huella_de(url: Any, pulso: dict) -> tuple:
    """Huella de una página asentada: (url, nodos del árbol, manejables).

    `pulso` es la respuesta de `_JS_HUELLA` o una lectura con sus mismas claves.
    Toda comparación pasa por aquí para que no diverjan.
    """
    return (url, pulso.get("htmlLength"), pulso.get("elemCount"))


def _sigue_como_se_asento(huella: Any, url: Any, pulso: dict) -> bool:
    """Dice si el pulso actual casa con la huella guardada.
    Solo es fiable con la página cargada del todo.
    """
    return (bool(huella) and pulso.get("readyState") == "complete"
            and tuple(huella) == huella_de(url, pulso))


async def pagina_intacta(controller: Any) -> bool:
    """Dice en un viaje si la página sigue igual que en la última lectura asentada.

    Devuelve False ante la menor duda: sin huella previa, con la página cargando o si la
    consulta falla.
    """
    huella = getattr(controller, "_huella_dom_asentado", None)
    if not huella:
        return False
    if not controller.page or controller.page.is_closed():
        return False
    try:
        p = await asyncio.wait_for(
            controller.page.evaluate(_JS_HUELLA, _SELECTOR_HUELLA), timeout=3.0)
    except Exception:
        return False
    return _sigue_como_se_asento(huella, controller.page.url, p)


# Resuelve al quedar `quietudMs` sin cambios en el DOM, o al vencer `topeMs`.
# No observa atributos: algunas portadas de vídeo los cambian sin parar.
_JS_ASENTAR_EN_LA_PAGINA = """(args) => new Promise((resolve) => {
    const sel = args.sel, quietud = args.quietudMs, tope = args.topeMs;
    const t0 = performance.now();
    let ultimo = t0;
    const contar = () => { try { return document.querySelectorAll(sel).length; } catch (e) { return 0; } };
    // El historial del vigia del guion de arranque, si vigila el MISMO selector:
    // si los manejables ya llevan un rato sin cambiar, no se espera otra vez.
    const vigia = (window.__atlasVigia && window.__atlasVigia.sel === sel) ? window.__atlasVigia : null;
    let manejables = contar();
    let desde = (vigia && vigia.manejables === manejables) ? vigia.desde : t0;
    // La huella la mide `_JS_HUELLA`, la misma funcion con la que luego se
    // compara; aqui habia una copia de sus tres lineas.
    const huella = """ + _JS_HUELLA + """;
    const medir = () => huella(sel);
    let obs = null;
    const fin = (asentado, motivo) => {
        try { if (obs) obs.disconnect(); } catch (e) {}
        const m = medir();
        m.asentado = asentado;
        m.motivo = motivo;
        m.ms = Math.round(performance.now() - t0);
        m.ocupadaMs = vigia ? Math.round(performance.now() - vigia.ultimaLarga) : -1;
        resolve(m);
    };
    try {
        obs = new MutationObserver(() => { ultimo = performance.now(); });
        obs.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    } catch (e) { fin(true, 'sin observador'); return; }
    const tick = () => {
        const ahora = performance.now();
        const n = contar();
        if (n !== manejables) { manejables = n; desde = ahora; }
        // Igual que el sondeo: en el primer segundo, con la pagina aun cargando
        // y sin nada manejable, no se da por quieta aunque no mute.
        // ...y un documento que aun se esta recibiendo y no tiene nada manejable
        // tampoco esta "quieto": esta vacio. Se espera.
        const cargando = (document.readyState !== 'complete' && (ahora - t0) < 1000)
            || (document.readyState === 'loading' && manejables === 0);
        // Con el documento AUN LLEGANDO (YouTube sirve el HTML a chorro y tarda
        // en cerrarlo) LAS DOS salidas exigen el doble de ventana: lo que el
        // parser vaya anadiendo rompe la quietud y la estabilidad, y si no
        // anade nada en 2 s es que lo que hay es lo que hay.
        const necesaria = document.readyState === 'loading' ? quietud * 2 : quietud;
        if (!cargando && ahora - ultimo >= necesaria) { fin(true, 'quieta'); return; }
        // USABLE: el DOM sigue moviendose (miniaturas, anuncios, estantes), pero
        // lo manejable lleva la misma ventana sin cambiar y el documento ya se
        // parseo. La portada de YouTube: nunca se calla y siempre se puede usar.
        // Misma ventana que la quietud: la garantia contra las paginas que pintan
        // por tandas es la misma, solo cambia QUE se mira.
        if (manejables > 0 && ahora - desde >= necesaria) {
            fin(true, 'manejables estables'); return;
        }
        if (ahora - t0 >= tope) {
            let motivo = 'mutando sin parar';
            if (manejables === 0) motivo = document.readyState === 'loading' ? 'documento aun cargando' : 'sin manejables';
            else if (ahora - desde < necesaria) motivo = 'manejables cambiando';
            fin(false, motivo); return;
        }
        setTimeout(tick, 100);
    };
    setTimeout(tick, 100);
})"""


async def _esperar_red_quieta(controller: Any, tope_seg: float) -> dict:
    """Espera, sin viajes, a que el marco principal deje de bajar scripts y hojas de estilo
    (`DOMWatchdog.RED_QUIETA_SEG`).

    Lo cuenta el DOMWatchdog con los eventos recibidos; sin vigilante no espera nada.
    """
    vigilante = getattr(controller, "_vigilante_red", None)
    if vigilante is None or not hasattr(vigilante, "red_del_principal"):
        return {"quieta": True, "esperado": 0.0, "en_vuelo": 0, "alguna_vez": True}
    t0 = time.monotonic()
    while True:
        try:
            red = vigilante.red_del_principal(controller.page)
        except Exception:
            red = {"en_vuelo": 0, "quieta": True, "alguna_vez": True}
        esperado = time.monotonic() - t0
        if red["quieta"] or esperado >= tope_seg:
            return {"quieta": red["quieta"], "esperado": esperado,
                    "en_vuelo": red["en_vuelo"], "alguna_vez": red["alguna_vez"]}
        await asyncio.sleep(0.1)


# Plazo para que la página atienda la pregunta; la respuesta la acota `topeMs`.
# Al arrancar, la pregunta espera tras el JavaScript de la página.
_COLA_MAX_SEG = 15.0


async def _preguntar_si_asentada(controller: Any, args: dict, tope_seg: float) -> dict:
    """Pregunta a la página en un viaje. Si navega a mitad, se vuelve a preguntar al
    documento nuevo, con tope fresco, hasta tres veces.
    """
    for intento in (1, 2, 3):
        try:
            t_pregunta = time.monotonic()
            r = await asyncio.wait_for(
                controller.page.evaluate(_JS_ASENTAR_EN_LA_PAGINA, args), timeout=tope_seg + _COLA_MAX_SEG)
            cola = (time.monotonic() - t_pregunta) * 1000 - float((r or {}).get("ms") or 0)
            if cola > 1000:
                logger.info(f"[DOM] La pagina tardo {cola:.0f} ms en atender la pregunta (hilo ocupado arrancando).")
            return r
        except Exception as e:
            texto = str(e)
            navego = any(m in texto for m in ("destroyed", "navigat", "Cannot find context"))
            if intento == 3 or not navego:
                raise
            # No espera el DOMContentLoaded del documento nuevo, que una página lenta puede
            # retrasar; se pregunta tras un respiro.
            logger.info("[DOM] La pagina navego mientras se asentaba; se pregunta al documento nuevo.")
            await asyncio.sleep(0.25)


async def _asentar_en_la_pagina(controller: Any, selectores: str, quietud_seg: float, tope_seg: float) -> dict:
    """Espera a que la página quede quieta o al tope. Devuelve `motivo`.

    Si el JavaScript aún se descarga, espera y vuelve a preguntar. Si al tope sigue y la red
    nunca estuvo quieta tras navegar, no está asentada.
    """
    args = {
        "sel": selectores,
        "quietudMs": int(quietud_seg * 1000),
        "topeMs": int(tope_seg * 1000),
    }
    t0 = time.monotonic()
    r = await _preguntar_si_asentada(controller, args, tope_seg)
    if not isinstance(r, dict) or not r.get("asentado"):
        return r

    red = await _esperar_red_quieta(controller, max(0.0, tope_seg - (time.monotonic() - t0)))
    if red["quieta"] and red["esperado"] > 0.05:
        args["topeMs"] = int(max(0.5, tope_seg - (time.monotonic() - t0)) * 1000)
        r2 = await _preguntar_si_asentada(controller, args, tope_seg)
        if isinstance(r2, dict):
            r2["motivo"] = f"{r2.get('motivo')} tras {red['esperado'] * 1000:.0f} ms de red"
            return r2
    elif not red["quieta"]:
        if red["alguna_vez"]:
            r["motivo"] = f"{r.get('motivo')} (red ocupada: {red['en_vuelo']} scripts bajando)"
        else:
            r["asentado"] = False
            r["motivo"] = f"aun bajando su codigo ({red['en_vuelo']} scripts, sin un hueco desde que navego)"
    return r


async def _esperar_dom_asentado(controller: Any) -> None:
    """Espera a que la página deje de cambiar antes de leerla.

    Guarda en el controlador la huella del asentamiento. Si en la siguiente lectura nada
    ha cambiado, no hay nada que esperar.
    """
    # En about:blank no hay nada que esperar: el salvapantallas de AboutBlankWatchdog muta el DOM
    # sin parar.
    try:
        if controller.page and controller.page.url == "about:blank":
            return
    except Exception:
        pass
    if controller.page and not controller.page.is_closed():
        try:
            start_time = time.time()
            last_length = 0
            last_elements_count = 0
            # La quietud se mide por reloj, no por lecturas: cada una es un viaje CDP.
            # No bajar del segundo: una página que pinta por tandas se lee a medias.
            QUIETUD = 1.0
            t_ultimo_cambio = start_time
            max_wait = 4.0 


            # Usa `_SELECTOR_HUELLA`, la única fuente del selector: el vigía solo comparte su
            # historial con quien cuenta lo mismo.
            interactive_selectors = _SELECTOR_HUELLA

            # Cuenta nodos sin serializar el documento: en apps grandes serían megabytes.
            # Es `_JS_HUELLA`, la misma que usa `pagina_intacta`.
            async def leer_pulso():
                return await asyncio.wait_for(
                    controller.page.evaluate(_JS_HUELLA, interactive_selectors),
                    timeout=3.0
                )

            # Si la página está como se dejó al asentarse, no hay nada que esperar.
            # Una lectura agotada no guarda huella: no se puede saltar la espera.
            huella_previa = getattr(controller, "_huella_dom_asentado", None)
            controller._huella_dom_asentado = None
            asentado_ya = False
            if huella_previa:
                try:
                    p = await leer_pulso()
                    if _sigue_como_se_asento(huella_previa, controller.page.url, p):
                        logger.info("[DOM] Sin cambios desde la última lectura; no hay nada que esperar.")
                        controller._huella_dom_asentado = huella_previa
                        controller._ultimo_ready_state = p.get('readyState')
                        asentado_ya = True
                except Exception:
                    pass

            # Por el túnel la espera va en un viaje (`_asentar_en_la_pagina`). Si la página navega
            # a mitad y falla, se cae al bucle normal, que sabe tratarlo.
            if not asentado_ya and getattr(controller, "_remoto", None) is not None:
                try:
                    restante = max(0.5, max_wait - (time.time() - start_time))
                    r = await _asentar_en_la_pagina(controller, interactive_selectors, QUIETUD, restante)
                    controller._ultimo_ready_state = r.get('readyState')
                    if r.get('asentado'):
                        logger.info(f"[DOM] DOM settled después de {int((time.time() - start_time) * 1000)}ms "
                                    f"(dentro de la página: {r.get('motivo')})")
                        controller._huella_dom_asentado = huella_de(controller.page.url, r)
                    else:
                        logger.info(f"[DOM] La página no se asentó en {int(restante * 1000)}ms "
                                    f"({r.get('motivo')}); se lee como está.")
                    asentado_ya = True
                except Exception as e:
                    logger.info(f"[DOM] asentar dentro de la página falló ({type(e).__name__}: {str(e)[:120]}); se sondea como siempre")

            while not asentado_ya and time.time() - start_time < max_wait:
                try:
                    stats = await leer_pulso()
                except asyncio.TimeoutError:
                    logger.warning("[DOM] Timeout esperando estadísticas del DOM.")
                    break
                html_len = stats.get('htmlLength', 0)
                elem_cnt = stats.get('elemCount', 0)
                ready_state = stats.get('readyState', 'loading')

                if html_len != last_length or elem_cnt != last_elements_count:
                    t_ultimo_cambio = time.time()

                if elem_cnt == 0 and ready_state != "complete" and (time.time() - start_time < 1.0):
                    t_ultimo_cambio = time.time()
                controller._ultimo_ready_state = ready_state

                last_length = html_len
                last_elements_count = elem_cnt


                # Sale cuando la página lleva un rato sin cambiar, no tras un tiempo fijo.
                # Si pinta a trozos, cualquier trozo nuevo reinicia la espera hasta el tope.
                if time.time() - t_ultimo_cambio >= QUIETUD:
                    logger.info(f"[DOM] DOM settled después de {int((time.time() - start_time) * 1000)}ms")
                    # La huella guardada dice si la próxima lectura debe esperar.
                    try:
                        controller._huella_dom_asentado = huella_de(controller.page.url, stats)
                    except Exception:
                        pass
                    break

                await asyncio.sleep(0.1)
        except Exception as e:
            logger.warning(f"[DOM] Error esperando estabilidad del DOM: {e}")


# Tramo de IDs por marco, para leerlos en paralelo. El JS corta en 250 elementos, así que 1000
# sobra. `search_dom_for_text` usa el mismo reparto.
PASO_IDS = 1000


async def _recoger_de_los_frames(
    controller: Any, js_code: str, start_id: int, is_scroll: bool
) -> Optional[dict]:
    """Ejecuta el lector en la página y en cada uno de sus marcos.

    Cada marco numera desde donde acabó el anterior, para no repetir IDs. Devuelve `None` si la
    pestaña se cerró a mitad.
    """
    if not controller.page or controller.page.is_closed():
        return None

    all_elements_data = []
    clean_url = controller.page.url
    fuera_arriba = 0
    fuera_abajo = 0
    escondido = []

    # Marcos en paralelo: el coste es el del más lento, no la suma. El lector queda instalado en el
    # navegador para las lecturas siguientes.
    await _asegurar_lector_instalado(controller, js_code)

    # En about:blank no hay DOM que transferir; la lectura sale vacía.
    if clean_url == "about:blank":
        return {
            'elements': [], 'cleanUrl': clean_url, 'canScrollDown': False,
            'fueraArriba': 0, 'fueraAbajo': 0, 'escondido': [],
            '_ms_scroll': 0.0, '_marcos': '0/0 marcos (about:blank)',
        }

    marcos = [(i, f) for i, f in enumerate(controller.page.frames) if not f.is_detached()]

    async def _leer_marco(indice, marco, base):
        try:
            return indice, await _leer_con_lector(
                marco, js_code,
                {"start_id": base, "is_scroll": is_scroll},
                _plazo_marco(controller),
            )
        except Exception:
            # Un marco de otro origen, uno desprendido a mitad o uno que no contesta se ignora. Su
            # espera no bloquea a los demás.
            return indice, None

    resultados = await asyncio.gather(*[
        _leer_marco(i, f, start_id + n * PASO_IDS) for n, (i, f) in enumerate(marcos)
    ], return_exceptions=True)

    # El marco principal ya responde sobre el scroll: no hay que volver a preguntarlo (ver
    # `eval_result`).
    scroll_del_principal = False
    # El título y la firma también vienen del lector del marco principal.
    titulo_del_principal = None
    firma_del_principal = None
    for salida in resultados:
        if isinstance(salida, tuple) and salida[0] == 0 and isinstance(salida[1], dict):
            scroll_del_principal = bool(salida[1].get('canScrollDown'))
            titulo_del_principal = salida[1].get('title')
            firma_del_principal = salida[1].get('firma')
            break

    _con_respuesta = sum(1 for s in resultados if isinstance(s, tuple) and s[1])
    _resumen_marcos = f"{_con_respuesta}/{len(marcos)} marcos"

    for salida in resultados:
        if not isinstance(salida, tuple):
            continue
        i, res = salida
        if not res or 'elements' not in res:
            continue
        for el in res['elements']:
            if i > 0:
                el['content'] = f"[FRAME:{i}] {el['content']}"
            all_elements_data.append(el)
        # Lo que cada marco deja fuera de la vista se suma: el resumen es de la página entera, no
        # de un marco.
        fuera_arriba += int(res.get('fueraArriba') or 0)
        fuera_abajo += int(res.get('fueraAbajo') or 0)
        for aviso in (res.get('escondido') or []):
            if aviso not in escondido:
                escondido.append(aviso)

    # Lo que venga de los marcos hay que copiarlo aquí, o se pierde. `canScrollDown` viene de
    # extraer_dom.js (margen de 150 px); no se recalcula.
    eval_result = {
        'elements': all_elements_data,
        'cleanUrl': clean_url,
        'canScrollDown': bool(scroll_del_principal),
        'titulo': titulo_del_principal,
        'firma': firma_del_principal,
        'fueraArriba': fuera_arriba,
        'fueraAbajo': fuera_abajo,
        'escondido': escondido,
        '_ms_scroll': 0.0,
    }

    # Si el recorrido por frames no devuelve elementos, se reintenta sobre la página: en algunos
    # sitios `frames` llega vacío.
    if not eval_result['elements'] and clean_url != "about:blank":
        if controller.page and not controller.page.is_closed():
            try:
                eval_result = await _leer_con_lector(
                    controller.page, js_code,
                    {"start_id": start_id, "is_scroll": is_scroll},
                    _plazo_marco(controller),
                )
            except:
                pass

    eval_result['_marcos'] = _resumen_marcos
    return eval_result


def _redactar_elementos(
    elements_data: list, controller: Any, start_id: int, clean_url: str
) -> list:
    """Convierte los elementos del navegador en líneas de texto para el agente.

    Rellena `controller.interactive_elements`, el mapa de número a selector real. CLICK y TYPE
    usan esos números.
    """
    lineas: list = []
    title_link_contents = set()
    for el in elements_data:
        if el.get('type') == 'Enlace de Título':
            title_link_contents.add(el.get('content', '').strip())

    # El número visible para el agente es `data-atlas-id`. SEARCH, CLICK y `atlas-{id}` deben usar
    # ese mismo: un contador aparte lo desalinearía.
    current_id = start_id
    siguiente_de_reserva = start_id  # Reserva para elementos sin número.
    video_counter = 1
    seen_videos = set()
    text_buffer = []
    previous_section = None

    def flush_text():
        if text_buffer:
            joined_text = "\n\n".join(text_buffer).strip()
            if joined_text:
                lineas.append(joined_text)
            text_buffer.clear()

    has_labeled_related = False

    for element in elements_data:
        tag = element['tag']
        content = element['content']
        # Los tipos se comparan por igualdad más abajo (VACÍO, OBLIGATORIO): sin espacios
        # sobrantes, o la marca se pierde en silencio.
        type_label = str(element.get('type') or '').strip()
        is_interactive = element.get('is_interactive', False)
        if not content or not content.strip() or content == " (sin texto visible)":
            if type_label == "Imagen":
                content = "Imagen sin descripción"
            elif is_interactive:
                content = f"Interactivo sin etiqueta ({tag.upper()})"
            else:
                continue
        href = element.get('href', '')
        is_landmark = element.get('is_landmark', False)
        section = element.get('section', 'main')
        form_name = element.get('formName', '')
        role_annotation = element.get('roleAnnotation', '')

        if section != previous_section:
            flush_text()
            section_names = {
                'header': ' CABECERA / LOGO',
                'nav': ' NAVEGACIÓN PRINCIPAL',
                'main': ' CONTENIDO PRINCIPAL',
                'footer': ' PIE DE PÁGINA',
                'aside': ' BARRA LATERAL',
                'section': ' SECCIÓN',
                'article': ' ARTÍCULO',
                # Una capa fija que tapa la página (aviso de cookies, modal): extraer_dom.js la
                # marca con `capaTapa` y la pone delante de todo.
                'encima': ' ENCIMA DE LA PÁGINA (aviso o ventana fija: tapa lo de debajo, atiéndela primero)'
            }
            friendly = section_names.get(section, section.upper())
            lineas.append(f"\n### {friendly}")
            previous_section = section

        if type_label == 'Miniatura de Video':
            type_label = 'Miniatura de Video'

        if tag in ['li', 'dt', 'dd']:
            content = f"- {content}"

        if is_interactive:
            flush_text()
            id_del_dom = element.get('id')
            if isinstance(id_del_dom, int):
                current_id = id_del_dom
            else:
                current_id = siguiente_de_reserva
            if current_id >= siguiente_de_reserva:
                siguiente_de_reserva = current_id + 1

            controller.interactive_elements[current_id] = {
                "primary": element['selector'],
                "fallback": element.get('fallback_selector'),
                "tag": element['tag'],
                "text": content,
                # Los campos de contraseña no se registran en el log ni en la consola (ver
                # `es_campo_de_clave` en core/registry.py).
                "clave": bool(element.get('clave'))
            }

            if type_label == 'Miniatura de Video' and href:
                clean_href = href.split('&')[0] if 'watch?v=' in href else href
                if clean_href not in seen_videos:
                    seen_videos.add(clean_href)
                    if "youtube.com" in clean_url:
                        if "youtube.com/watch" in clean_url and not has_labeled_related:
                            lineas.append("\n###  VIDEOS RELACIONADOS (Barra Lateral)")
                            has_labeled_related = True
                        lineas.append(f"\n---  [ VIDEO {video_counter} ] ---")
                        video_counter += 1

            # El sufijo de estado distingue un campo relleno de uno vacío. El placeholder se lee
            # aparte del valor escrito, porque mezclados los dos se verían igual.
            status_suffix = ""
            val_text = element.get('value')
            pista = element.get('placeholder')
            # Un campo obligatorio vacío no es lo mismo que uno opcional vacío:
            # es lo que impide enviar el formulario.
            marca = " · OBLIGATORIO" if element.get('obligatorio') else ""
            if val_text == 'CHECKED':
                status_suffix = " [ SELECCIONADO]"
            elif val_text and len(str(val_text).strip()) > 0:
                # Los saltos de línea del valor se cambian por ↵ para no romper el Markdown.
                clean_val = str(val_text).replace('\n', ' ↵ ').replace('\r', '').strip()
                if len(clean_val) > 250: clean_val = clean_val[:247] + "..."
                status_suffix = f" [ YA ESCRITO: '{clean_val}']"
            elif type_label in ['Radio', 'Checkbox']:
                status_suffix = f" [ SIN MARCAR{marca}]"
            elif pista and len(str(pista).strip()) > 0:
                clean_pista = str(pista).replace('\n', ' ').replace('\r', '').strip()
                if len(clean_pista) > 80: clean_pista = clean_pista[:77] + "..."
                status_suffix = f" [ VACÍO{marca} · sugerencia: '{clean_pista}']"
            elif type_label in ['Cuadro de texto', 'Selector (Dropdown)', 'ÁREA DE TEXTO EDITABLE']:
                status_suffix = f" [ VACÍO{marca}]"

            form_context = f"  Form: {form_name}" if form_name else ""

            if type_label in ('Enlace de Título', 'Miniatura de Video', 'Reproductor de Video'):
                desc = f"ID: {current_id} |  {type_label}{role_annotation}: \"{content}\"{status_suffix}{form_context}"
            else:
                desc = f"ID: {current_id} | {type_label.upper()}{role_annotation}: \"{content}\""
                if href and not href.startswith('#'):
                    desc += f" |  URL: {href}"
                desc += f"{status_suffix}{form_context}"
            lineas.append(desc)
        else:
            if tag.startswith('h'):
                flush_text()
                if content.strip() not in title_link_contents:
                    lineas.append(f"\n###  SECCIÓN: {content.upper()}")
            elif is_landmark:
                flush_text()
                lineas.append(f"\n> ** DESTACADO:** {content}")
            elif type_label == 'Duración/Miniatura':
                flush_text()
                lineas.append(f"   [ {content}]")
            elif len(content) > 0:
                text_buffer.append(content)

    flush_text()
    return lineas



async def dom_extract(controller: Any, is_scroll: bool = False) -> str:
    """Devuelve un extracto del DOM en formato Markdown enriquecido y estructurado."""
    if not controller.page:
        return " Error: No hay ninguna página activa."

    _t0 = time.perf_counter()
    _marcas = {}

    def _marcar(nombre):
        ahora = time.perf_counter()
        _marcas[nombre] = (ahora - _marcar.ultimo) * 1000
        _marcar.ultimo = ahora
    _marcar.ultimo = _t0

    # Con navegador remoto no se espera a DOMContentLoaded: páginas como YouTube lo retrasan y el
    # tope se pagaría entero. En local, máximo 1,5 s.
    if controller.page and not controller.page.is_closed() and getattr(controller, "_remoto", None) is None:
        try:
            await controller.page.wait_for_load_state("domcontentloaded", timeout=1500)
        except Exception:
            pass
    _marcar("cargar")

    if not is_scroll:
        controller.interactive_elements.clear()
        start_id = 1
    else:
        start_id = max(controller.interactive_elements.keys()) + 1 if controller.interactive_elements else 1

    try:
       
        await _esperar_dom_asentado(controller)
        _marcar("asentar")

        js_code = leer_js('extraer_dom.js')

        # Las ayudas de campos obligatorios viven en form_utils.py; FILL_FORM las comparte.
        js_code = (con_ayudas(js_code)
                   .replace("__SELECTOR_PULSABLE__", SELECTOR_PULSABLE)
                   .replace("__FIRMA_FN__", _JS_FIRMA_FN)
                   .replace("__SELECTOR_HUELLA__", _SELECTOR_HUELLA))

        eval_result = await _recoger_de_los_frames(controller, js_code, start_id, is_scroll)
        _marcar("leer")
        if eval_result is None:
            return " Error: La pestaña o el navegador se cerró durante la extracción."

        clean_url = eval_result['cleanUrl']
        elements_data = eval_result['elements']
        
        dom_signature = []
        for el in elements_data:
            dom_signature.append({
                "id": el.get("id"),
                "type": el.get("type"),
                "content": el.get("content"),
                "value": el.get("value")
            })
        
        dom_hash = hashlib.sha256(json.dumps(dom_signature, sort_keys=True).encode()).hexdigest()
        if not is_scroll:
            controller.last_dom_hash = dom_hash
            controller._parcial_de_scroll = None
        elif dom_hash != getattr(controller, "_parcial_de_scroll", None):
            # Cada scroll que mueve la vista suma un contador a la firma. Si no, una posición ya
            # vista daría falsa colisión. Un scroll sin efecto la deja igual.
            controller._parcial_de_scroll = dom_hash
            controller._lecturas_de_scroll = getattr(controller, "_lecturas_de_scroll", 0) + 1
            controller.last_dom_hash = hashlib.sha256(
                f"{dom_hash}|scroll|{controller._lecturas_de_scroll}".encode()).hexdigest()

        try:
            if controller.page and not controller.page.is_closed():
                # Con plazo propio (`_PLAZO_TITULO`): sin él, `page.title()` hereda los 30 s de
                # Playwright. Si no llega, se actúa sin título.
                if controller.page.url == "about:blank":
                    title = "about:blank"
                elif eval_result.get('titulo') is not None:
                    # El título llega con la lectura del DOM, sin un viaje extra al navegador.
                    # Si no está, se pide aparte con plazo.
                    title = str(eval_result.get('titulo') or '') or 'Página en transición'
                else:
                    title = await asyncio.wait_for(controller.page.title(),
                                                   timeout=_PLAZO_TITULO)
            else:
                title = "Página en transición"
        except Exception:
            title = "Página en transición"
        _marcar("titulo")

        _marcas["redactar"] = 0.0
        _ms_scroll = float(eval_result.get('_ms_scroll') or 0.0)
        _marcos_txt = eval_result.get('_marcos') or "?"
        # La firma de la lectura es la que compara el ejecutor con el pulso tras la siguiente
        # acción.
        controller._firma_dom = eval_result.get('firma')
        _total = (time.perf_counter() - _t0) * 1000
        logger.info(
            "[DOM] %s | %s | scroll %.0fms | TOTAL %.0fms",
            _marcos_txt,
            " | ".join(f"{k} {v:.0f}ms" for k, v in _marcas.items() if k != "redactar"),
            _ms_scroll, _total,
        )

        def detect_page_type(url, elements):
            if "youtube.com/results" in url:
                return " Resultados de búsqueda (YouTube)"
            if "youtube.com/watch" in url:
                return " Reproductor de video (YouTube)"
            if "google.com/search" in url:
                return " Resultados de búsqueda (Google)"
            if "wikipedia.org" in url:
                return " Artículo enciclopédico (Wikipedia)"
            texts = [el.get('content', '') for el in elements if el.get('type') == 'Enlace de Título']
            if len(texts) >= 3:
                return " Listado / Feed"
            if any('login' in (el.get('content', '') + ' ' + el.get('formName', '')).lower() for el in elements):
                return " Formulario de acceso"
            if any('search' in (el.get('content', '')).lower() and 'EDITABLE' in el.get('type', '').upper() for el in elements):
                return " Página con búsqueda"
            return " Página web"

        page_type = detect_page_type(clean_url, elements_data)

        page_label = "#  TÍTULO:"
        if "youtube.com/results" in clean_url or "google.com/search" in clean_url:
            page_label = "#  BÚSQUEDA:"
            title = title.replace(" - YouTube", "").replace(" - Buscar con Google", "")
        elif "youtube.com/watch" in clean_url:
            page_label = "#  VIENDO VIDEO:"
            title = title.replace(" - YouTube", "")

        # readyState ya viene del pulso de asentamiento: no se vuelve a pedir al navegador.
        ready_state = getattr(controller, "_ultimo_ready_state", None) or "complete"
        load_status = " Completo" if ready_state == "complete" else "⏳ Cargando..."

        tab_info_list = []
        # Los títulos de las pestañas solo se piden si hay más de una: cada uno es un viaje
        # al navegador.
        if hasattr(controller, 'context') and controller.context and len(controller.context.pages) > 1:
            pages = controller.context.pages
            for i, p in enumerate(pages):
                try:
                    p_title = await p.title()
                    p_url = p.url
                    if len(p_url) > 60: p_url = p_url[:57] + "..."
                    active_mark = "  (ACTIVA)" if p == controller.page else ""
                    tab_info_list.append(f"  - [{i}] {p_title} | {p_url}{active_mark}")
                except:
                    pass

        tab_summary = ""
        if len(tab_info_list) > 1:
            tab_summary = "\n##  PESTAÑAS ABIERTAS (Tus pestañas):\n" + "\n".join(tab_info_list) + "\n"

        if is_scroll:
            markdown_lines = ["\n---  NUEVO CONTENIDO VISIBLE (SCROLL) ---"]
        else:
            markdown_lines = [
                "#  ATLAS",
                f"** URL:** `{clean_url}`",
                f"{page_label} {title}",
                f"** Contexto:** {page_type}",
                f"** Estado:** {load_status} | ** Elementos:** {len(elements_data)} | ** Pestañas:** {len(tab_info_list)}",
                tab_summary
            ]

        smart_insights = []
        video_count = sum(1 for el in elements_data if 'watch?v=' in (el.get('href', '') or ''))
        has_load_more = any(w in str(elements_data).lower() for w in ["mostrar más", "load more", "show more"])

        if video_count > 0:
            smart_insights.append(f" Se detectaron **{video_count} videos** disponibles.")
            if "youtube.com" in clean_url:
                smart_insights.append(
                    "\n INSTRUCCIÓN CRÍTICA: Los títulos y URLs ya están visibles en las líneas 'ID: X | Enlace de Título'. "
                    "NO uses EXTRACT para listarlos, lee los datos directamente de aquí."
                )
                if not has_load_more:
                    smart_insights.append("No hay botón 'Mostrar más', esto es todo el contenido disponible.")
        if len(elements_data) == 0:
            if clean_url != "about:blank":
                if "youtube.com" in clean_url or ready_state != "complete":
                    smart_insights.append(" PÁGINA BLOQUEADA O CARGANDO: No se detectan elementos. Usa WAIT o SCREENSHOT.")
                else:
                    smart_insights.append(" POSIBLE BLOQUEO: La página está vacía. Verifica visualmente con SCREENSHOT.")

        if smart_insights:
            markdown_lines.append(">  **GUÍA TÉCNICA:** " + " ".join(smart_insights))
            markdown_lines.append("")

        if len(elements_data) == 0:
            if clean_url == "about:blank":
                markdown_lines.append(">  Estás en una página en blanco. Usa `NAVIGATE` para ir a una web.")
            elif ready_state != "complete":
                # DOM_EXTRACT lo ejecuta el sistema antes de cada turno; el agente no puede
                # llamarlo. Por eso el aviso manda WAIT: al volver ya trae el DOM nuevo.
                markdown_lines.append("> La página está vacía o aún cargando. Usa `WAIT`: al volver tendrás la lectura nueva.")
            markdown_lines.append("")

        markdown_lines.extend(_redactar_elementos(elements_data, controller, start_id, clean_url))

        can_scroll_down = eval_result.get('canScrollDown', False)

        markdown_lines = [_sin_huecos(l) for l in markdown_lines]
        dom_summary = "\n".join(markdown_lines)

        pie = _pie_de_lo_que_no_se_ve(eval_result, can_scroll_down, tras_scroll=is_scroll)
        # Se guarda en el controlador, casando con `interactive_elements`. Una lectura de scroll es
        # parcial y se suma; una completa la sustituye.
        previo = getattr(controller, "_ultimo_dom_cuerpo", None) if is_scroll else ""
        if previo is None:
            controller._ultimo_dom_cuerpo = controller._ultimo_dom_markdown = None
        else:
            controller._ultimo_dom_cuerpo = previo + dom_summary
            controller._ultimo_dom_markdown = controller._ultimo_dom_cuerpo + pie
        return dom_summary + pie

    except Exception as e:
        logger.error(f"Error procesando el DOM: {e}")
        controller._ultimo_dom_cuerpo = controller._ultimo_dom_markdown = None
        return f" Error: {e}"


async def extract_text(controller: Any, target_id: str) -> str:
    async def _logic(ctrl, frame, selector):
        await frame.wait_for_selector(selector, timeout=5000)
        text = await frame.locator(selector).first.evaluate(
            "(e) => { "
            "  if(!e) return ''; "
            "  return e.innerText || e.textContent || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || e.getAttribute('placeholder') || ''; "
            "}"
        )
        text = text.strip()
        msg = f" Texto extraído: {text}" if text else " El elemento no tiene texto visible."
        msg += "\n Recordatorio: Verifica siempre el DOM ('ATLAS VISION') antes de usar EXTRACT. Si el dato ya es visible, no uses este comando."
        return msg
    return await execute_with_retry(controller, _logic, target_id)


@action_registry.register("EXTRACT")
async def _cmd_extract(controller: Any, action: dict, context: str) -> str:
    """Extrae el texto o valor de un elemento específico."""
    return await extract_text(controller, extract_target_id(action))


@action_registry.register("DOM_EXTRACT")
async def _cmd_dom_extract(controller: Any, action: dict, context: str) -> str:
    """Extrae la estructura interactiva de la página actual."""
    return await dom_extract(controller)