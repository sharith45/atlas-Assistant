"""Registro de comandos del agente, resolución de selectores y reintentos de ejecución en el navegador."""

import sys
import time
if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

import logging
import re
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger('AtlasCommands')

class CommandRegistry:
    """Registro de comandos asociados a acciones del agente."""
    def __init__(self):
        self._commands: Dict[str, Callable] = {}

    def register(self, name: str) -> Callable:
        """Decorador que registra un comando por su nombre (`CLICK`, `NAVIGATE`)."""
        def decorator(func: Callable) -> Callable:
            self._commands[name.upper()] = func
            return func
        return decorator

    async def execute(self, command_name: str, controller: Any, action: dict, task_context: str = "") -> str:
        """Ejecuta un comando registrado; devuelve su resultado o un mensaje de error.

        `controller` es el AtlasAgent sobre el que actúa.
        """
        func = self._commands.get(command_name.upper())
        if func:
            try:
                return await func(controller, action, task_context)
            except Exception as e:
                logger.error(f"Error crítico en comando {command_name}: {e}", exc_info=True)
                return f"❌ Error ejecutando {command_name}: {e}"
        return f"❌ Comando '{command_name}' desconocido o no implementado."


# Elementos interactivos. No incluye `label`: el ID de un campo caería en la etiqueta.
# `summary` sí: abre y cierra su `<details>`.
SELECTOR_PULSABLE = (
    'a, button, input, textarea, select, summary, '
    '[role="button"], [role="link"], [role="textbox"], [role="option"], '
    '[role="menuitem"], [role="tab"], [role="checkbox"], [role="radio"], '
    '[role="switch"], [role="listitem"], [role="row"], [role="gridcell"], '
    '[role="treeitem"], [role="combobox"], [role="listbox"], [onclick], '
    '[tabindex]:not([tabindex="-1"]), [contenteditable="true"]'
)


# Tags HTML que un selector puede nombrar sin más.
# Sin esta lista, `CLICK target="button"` se confundiría con texto leído de la pantalla.
_TAGS_HTML = frozenset("""
    a article aside body button canvas div footer form h1 h2 h3 h4 h5 h6 header
    i iframe img input label li main nav ol option p section select small span
    strong summary table tbody td textarea th tr ul video
""".split())


def parece_selector(texto: str) -> bool:
    """Indica si el texto puede ser un selector CSS o solo una palabra de la pantalla.

    Si un nombre leído de la imagen llegara a Playwright, daría un timeout inútil.
    """
    t = (texto or "").strip()
    if not t:
        return False
    if any(c in t for c in "#.[]>+~=*|()"):
        return True
    partes = t.split()
    return bool(partes) and all(p.lower() in _TAGS_HTML for p in partes)


def resolve_selector(controller: Any, target_id_str: str) -> str:
    """Resuelve un ID amigable a su selector DOM. Acepta también un selector manual.

    Devuelve el selector CSS resuelto o un código de error interno.
    """
    logger.debug(f"[REGISTRY] 🔍 resolve_selector() | target_id_str='{target_id_str}'")

    if not target_id_str or str(target_id_str).strip() == "" or str(target_id_str).strip().lower() in ("none", "null", "undefined"):
        logger.error(f"[REGISTRY] ❌ ERROR: target_id_str ESTÁ VACÍO O INVÁLIDO")
        return "ERROR_ID_EMPTY"

    clean_id = str(target_id_str).strip().replace("#", "").replace("atlas-", "")
    logger.debug(f"[REGISTRY] 🧹 ID limpiado: '{clean_id}'")

    try:
        target_id = int(clean_id)
        logger.debug(f"[REGISTRY] 🔢 ID parseado como número: {target_id}")
        logger.debug(f"[REGISTRY] 📦 interactive_elements: {len(controller.interactive_elements)} elementos | IDs: {list(controller.interactive_elements.keys())[:15]}")

        if target_id in controller.interactive_elements:
            selector_entry = controller.interactive_elements[target_id]
            if isinstance(selector_entry, dict):
                selector = selector_entry.get("primary")
            else:
                selector = selector_entry
            logger.debug(f"[REGISTRY] ✅ SELECTOR RESUELTO: {target_id} → '{selector}'")
            return selector
        else:
            logger.error(f"[REGISTRY] ❌ ID {target_id} NO EXISTE en interactive_elements")
            logger.debug(f"[REGISTRY] IDs disponibles: {list(controller.interactive_elements.keys())}")
            return f"ERROR_ID_NOT_FOUND:{target_id}"
    except ValueError:
        crudo = target_id_str.strip()
        if not parece_selector(crudo):
            logger.error(f"[REGISTRY] ❌ '{crudo}' no es ni un ID ni un selector: es texto suelto")
            return f"ERROR_ID_NO_ES_SELECTOR:{crudo}"
        logger.debug(f"[REGISTRY] ℹ️ '{clean_id}' no es número, devolviendo como selector directo")
        return crudo


async def resolve_frame_and_selector(controller: Any, target_id_str: str,
                                     tambien: Optional[list] = None) -> tuple:
    """Resuelve un ID amigable a su selector DOM y al frame en el que está.

    Devuelve la tupla (frame, selector_css).
    """
    logger.debug(f"[REGISTRY] 🔍 resolve_frame_and_selector() | target_id_str='{target_id_str}'")
    
    if not controller.page or controller.page.is_closed():
        return (None, "ERROR_NO_PAGE")

    selector = resolve_selector(controller, target_id_str)
    
    if selector.startswith("ERROR_ID_"):
        return (controller.page, selector)

    # Consulta todos los marcos a la vez, sin Locators (cada uno carga el InjectedScript).
    # Primero la página y luego los subframes; no se reordena.
    import asyncio as _a

    candidatos = [controller.page]
    try:
        for f in controller.page.frames:
            # Un `Frame` nunca es la `Page`: el marco principal ya va como página, así que
            # se excluye aquí para no evaluarlo dos veces.
            if f is controller.page.main_frame or f.is_detached():
                continue
            candidatos.append(f)
    except Exception as e:
        logger.warning(f"[REGISTRY] No se pudo listar los sub-frames: {e}")

    # `tambien`: selectores extra (p. ej. el de respaldo) que se cuentan
    # en el mismo viaje al navegador.
    extras = [s for s in (tambien or []) if s and s != selector]
    respuestas = await _a.gather(
        *[_contar_y_ver(d, [selector] + extras) for d in candidatos], return_exceptions=True)

    con_sintaxis_de_playwright = []
    for destino, resp in zip(candidatos, respuestas):
        if not isinstance(resp, list) or not resp:
            continue
        r = resp[0]
        if r is None:
            # Sintaxis propia de Playwright: solo estos selectores pagan su motor.
            con_sintaxis_de_playwright.append(destino)
            continue
        if r.get("n", 0) > 0:
            if destino is controller.page:
                logger.debug(f"[REGISTRY] 🎯 ID '{target_id_str}' encontrado en el frame principal")
            else:
                nombre = getattr(destino, 'name', '') or getattr(destino, 'url', 'iframe')
                logger.debug(f"[REGISTRY] 🎯 ID '{target_id_str}' encontrado en sub-frame: '{nombre}'")
            _anotar_resolucion(controller, selector, r,
                               extras={s: v for s, v in zip(extras, resp[1:]) if v is not None})
            return (destino, selector)

    for destino in con_sintaxis_de_playwright:
        if (await _contar_con_playwright(destino, selector)).get("n", 0) > 0:
            return (destino, selector)

    return (controller.page, selector)


def explicar_fallo(error: Exception, target_id: str) -> str:
    """Traduce un error de Playwright a algo sobre lo que el agente pueda actuar.

    La traza completa es ruido caro para un modelo: aquí se resume en qué hacer.
    """
    texto = str(error)
    ref = f"[{target_id}]"

    if "resolved to hidden" in texto:
        return (
            f"❌ El elemento {ref} existe en la página pero está oculto, así que no se "
            f"puede usar todavía. Suele pasar con buscadores plegados, menús cerrados o "
            f"paneles que hay que desplegar: pulsa primero el control que lo abre "
            f"(la lupa, el botón de menú) y luego vuelve a intentarlo."
        )
    if "Timeout" in texto and "wait_for_selector" in texto:
        return (
            f"❌ El elemento {ref} no llegó a aparecer. O la página aún está cargando "
            f"—prueba WAIT y mira de nuevo— o ese ID ya no existe: lee el DOM actualizado "
            f"y elige uno de los que ves ahora."
        )
    if "intercepts pointer events" in texto or "element is not stable" in texto:
        return (
            f"❌ Algo tapa al elemento {ref} o se está moviendo (una animación, un cartel "
            f"flotante). Cierra lo que esté encima o espera con WAIT a que se asiente."
        )
    if "outside of the viewport" in texto:
        return f"❌ El elemento {ref} quedó fuera de la vista. Usa SCROLL_TO sobre ese ID."
    if "Element is not an <input>" in texto or "not editable" in texto:
        return (
            f"❌ El elemento {ref} no es un campo de texto. Si querías escribir, busca el "
            f"input de verdad; si querías accionarlo, usa CLICK."
        )
    if "detached" in texto or "Node is detached" in texto:
        return (
            f"❌ El elemento {ref} desapareció del DOM mientras se actuaba sobre él "
            f"(la página se recargó o cambió sola). Vuelve a leer el DOM y reintenta."
        )
    if "Target closed" in texto or "has been closed" in texto:
        return "❌ La pestaña se cerró durante la acción. Comprueba en qué página estás ahora."

    # Resto de errores: solo la primera línea, sin la traza.
    primera_linea = texto.split("\n")[0][:200]
    return f"❌ No se pudo actuar sobre {ref}: {primera_linea}"


async def _es_accionable(frame: Any, selector: str) -> bool:
    """Indica si el selector apunta a algo con lo que se puede actuar.

    Las imágenes también llevan `data-atlas-id` y nunca son pulsables. Un ID
    que no existe debe fallar, no actuar sobre otro elemento.
    """
    try:
        return bool(await frame.locator(selector).first.evaluate(
            "(el, sel) => !!(el && el.matches(sel))", SELECTOR_PULSABLE
        ))
    except Exception:
        return False


async def _hay_algo_visible(frame: Any, selector: str) -> bool:
    """Indica si el selector casa con al menos un elemento visible en el frame.

    Actuar sobre un elemento oculto espera hasta agotar el tiempo, así que
    conviene descartarlo antes.
    """
    # Una sola evaluación para todos los candidatos: cada viaje al navegador
    # remoto es caro. El criterio de visible replica el de Playwright.
    try:
        return bool(await frame.evaluate("""(sel) => {
            const nodos = document.querySelectorAll(sel);
            for (let i = 0; i < Math.min(nodos.length, 10); i++) {
                const e = nodos[i];
                const r = e.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) continue;
                const s = getComputedStyle(e);
                if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') continue;
                return true;
            }
            return false;
        }""", selector))
    except Exception:
        # Si el navegador no sabe parsear el selector (p. ej. `text=`), se usa Playwright.
        try:
            loc = frame.locator(selector)
            total = await loc.count()
            for i in range(min(total, 10)):
                if await loc.nth(i).is_visible():
                    return True
        except Exception:
            pass
    return False


# Cuenta con querySelectorAll en un solo viaje, sin Locators.
# Un selector no parseable da None, no cero: hay que preguntar a Playwright.
_JS_CONTAR_Y_VER = """(sels) => {
    const MARCA = ':has-text(';

    function comoCss(sel) {
        const i = sel.indexOf(MARCA);
        if (i < 0 || !sel.endsWith(')')) return [sel, null];
        const base = sel.slice(0, i) || '*';
        let dentro = sel.slice(i + MARCA.length, -1).trim();
        const c = dentro.charAt(0);
        if (dentro.length >= 2 && (c === '"' || c === "'") &&
            dentro.charAt(dentro.length - 1) === c) {
            dentro = dentro.slice(1, -1);
        }
        return [base, dentro.toLowerCase()];
    }

    // Todas las raices donde puede vivir un elemento: el documento y cada shadow
    // root ABIERTO, incluidos los que cuelgan de otro shadow root. Se calcula
    // UNA vez por llamada aunque se pregunten varios selectores.
    //
    // No es opcional: el motor de Playwright atraviesa la sombra, y
    // extraer_dom.js tambien entra en ella para poner sus data-atlas-id. Un
    // contador que no mire ahi cuenta menos que el motor al que sustituye, y el
    // dia que el elemento del agente viva dentro de un componente web le diria
    // que su boton no existe.
    function todasLasRaices() {
        const raices = [document];
        for (let i = 0; i < raices.length; i++) {
            let todos;
            try {
                todos = raices[i].querySelectorAll('*');
            } catch (e) {
                continue;
            }
            for (let j = 0; j < todos.length; j++) {
                if (todos[j].shadowRoot) raices.push(todos[j].shadowRoot);
            }
        }
        return raices;
    }

    function seVe(e) {
        const r = e.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) return false;
        const s = getComputedStyle(e);
        return !(s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0');
    }

    const raices = todasLasRaices();
    const salida = [];
    for (let k = 0; k < sels.length; k++) {
        const par = comoCss(sels[k]);
        const base = par[0], texto = par[1];
        let nodos = [];
        let valido = true;
        for (let j = 0; j < raices.length && valido; j++) {
            let mas;
            try {
                mas = raices[j].querySelectorAll(base);
            } catch (e) {
                // El selector no es CSS (`text=`, `>> nth=`...). Se avisa con
                // null para que quien llame use el motor de Playwright; decir
                // "cero" seria jurarle al agente que su elemento desaparecio.
                valido = false;
                break;
            }
            for (let m = 0; m < mas.length; m++) nodos.push(mas[m]);
        }
        if (!valido) {
            salida.push(null);
            continue;
        }
        if (texto !== null) {
            nodos = nodos.filter(function (e) {
                const s = (e.innerText || e.textContent || '').trim().toLowerCase();
                return s.indexOf(texto) >= 0;
            });
        }
        let visible = -1;
        for (let i = 0; i < nodos.length && i < 40; i++) {
            if (seVe(nodos[i])) { visible = i; break; }
        }
        salida.push({ n: nodos.length, visible: visible });
    }
    return salida;
}"""

# Plazo, en segundos, para que un marco conteste. Un marco que no responde a
# tiempo (anuncio, iframe dormido, otro origen) se trata como mudo.
_PLAZO_MARCO_SEG = 2.0


async def _contar_y_ver(destino: Any, selectores: list) -> list:
    """Por cada selector: `{'n': cuántos casan, 'visible': índice del primero visible
    o -1}`, o None si el navegador no pudo parsearlo.

    Lista vacía: el marco no contestó.
    """
    import asyncio as _a
    try:
        salida = await _a.wait_for(
            destino.evaluate(_JS_CONTAR_Y_VER, list(selectores)),
            timeout=_PLAZO_MARCO_SEG)
        return list(salida or [])
    except Exception:
        return []


async def _contar_con_playwright(destino: Any, selector: str) -> dict:
    """Camino lento, solo para la sintaxis propia de Playwright (`text=`, `>> nth=`)."""
    try:
        loc = destino.locator(selector)
        total = await loc.count()
        visible = -1
        for i in range(min(total, 10)):
            if await loc.nth(i).is_visible():
                visible = i
                break
        return {"n": total, "visible": visible}
    except Exception:
        return {"n": 0, "visible": -1}


# Vida de lo averiguado, en segundos, corta a propósito: una página puede
# cambiar sola y un viaje extra es mejor que un clic mal puesto.
VIDA_DE_LA_RESOLUCION_SEG = 2.0


def _anotar_resolucion(controller: Any, selector: str, lectura: dict,
                       extras: Optional[dict] = None) -> None:
    """Guarda para la siguiente acción lo que el navegador acaba de contestar.

    `extras`: otros selectores contados en el mismo viaje (el de respaldo), con la
    forma {"n", "visible"}.
    """
    import time as _t
    try:
        controller._resolucion_reciente = {
            "selector": selector,
            "n": int(lectura.get("n", 0)),
            "visible": int(lectura.get("visible", -1)),
            "extras": dict(extras or {}),
            "cuando": _t.monotonic(),
        }
    except Exception:
        pass


def resolucion_reciente(controller: Any, selector: str):
    """Devuelve lo averiguado de este selector hace poco, o None.

    None significa preguntar al navegador, nunca que no hay nada.
    """
    import time as _t
    dato = getattr(controller, "_resolucion_reciente", None)
    if not isinstance(dato, dict):
        return None
    if dato.get("selector") != selector:
        return None
    if _t.monotonic() - float(dato.get("cuando", 0)) > VIDA_DE_LA_RESOLUCION_SEG:
        return None
    return dato


# Cronómetro de tramos, marcado al acabar cada fase. Lo lleva toda orden del túnel.
# [CLICK] resolver Xms | esperar Xms | pulsar Xms | N | TOTAL Xms

class Reloj:
    """Un cronometro de tramos. Se marca al acabar cada fase, no al empezarla."""

    def __init__(self) -> None:
        self.inicio = time.perf_counter()
        self.ultimo = self.inicio
        self.tramos = []

    def marcar(self, nombre: str) -> None:
        ahora = time.perf_counter()
        self.tramos.append((nombre, (ahora - self.ultimo) * 1000))
        self.ultimo = ahora

    def linea(self, etiqueta: str, cola: str = "") -> str:
        """La linea para el log. Los tramos de menos de 1 ms no se imprimen."""
        total = (time.perf_counter() - self.inicio) * 1000
        tramos = " | ".join(f"{n} {ms:.0f}ms" for n, ms in self.tramos if ms >= 1)
        return f"[{etiqueta}] {tramos}{cola} | TOTAL {total:.0f}ms"


async def execute_with_retry(controller: Any, command_func: Callable, target_id: str, *args, **kwargs) -> str:
    """Ejecuta un comando con resolución segura y autocuración ante elementos obsoletos
    o desincronizados.
    """
    import asyncio
    logger.debug(f"[REGISTRY] ▶️ execute_with_retry() | target_id='{target_id}'")
    
    entry = None
    try:
        clean_id = str(target_id).strip().replace("#", "")
        target_id_int = int(clean_id)
        if hasattr(controller, "interactive_elements") and target_id_int in controller.interactive_elements:
            entry = controller.interactive_elements[target_id_int]
    except ValueError:
        pass

    # El respaldo se resuelve en el mismo viaje que el principal: la autocuración
    # lo necesita enseguida.
    _respaldo = entry.get("fallback") if isinstance(entry, dict) else None
    frame, selector = await resolve_frame_and_selector(
        controller, target_id, tambien=[_respaldo] if _respaldo else None)
    frame_name = "None"
    if frame:
        frame_name = getattr(frame, 'name', '') or getattr(frame, 'url', 'main')
    logger.debug(f"[REGISTRY] 🔗 Selector resuelto: '{selector}' en frame '{frame_name}'")

    if selector == "ERROR_NO_PAGE":
        return "❌ Error: No hay ninguna página o pestaña activa en el navegador."

    if selector == "ERROR_ID_EMPTY" or not selector or selector.strip() == "" or selector.strip().lower() in ("none", "null", "undefined"):
        logger.error(f"[REGISTRY] ❌ ERROR: No se proporcionó un ID de destino válido")
        return "❌ Error: No proporcionaste un ID de destino válido o el selector es vacío/inválido. Debes indicar el número del elemento (ej: '44') que ves en el DOM para interactuar."

    # Texto recibido en vez de un ID: se corta aquí, sin reintentos ni re-extracción del DOM.
    if selector.startswith("ERROR_ID_NO_ES_SELECTOR:"):
        texto = selector.split(":", 1)[1]
        return (
            f"❌ '{texto}' no es un ID. Los IDs son los números que salen en el DOM "
            f"(por ejemplo [12] o [37]), no los nombres ni los textos que se leen en la "
            f"foto o en la pantalla.\n"
            f"Busca en el DOM la línea que contiene '{texto}' y usa SU número. "
            f"Si no la encuentras, lanza SEARCH con value=\"{texto}\": te devolverá el "
            f"ID con el que sí puedes actuar."
        )

    # Si el principal ya no está, se prueba el de respaldo solo si apunta a algo visible.
    # Uno oculto haría esperar hasta agotar el tiempo.
    if isinstance(entry, dict) and frame and not (hasattr(frame, 'is_closed') and frame.is_closed()):
        primary = entry.get("primary")
        fallback = entry.get("fallback")
        if primary and fallback and primary != fallback:
            try:
                # Principal y respaldo van en un solo viaje. Si la resolución reciente los contó,
                # se reutiliza; si no (otro marco o plazo vencido), se pregunta.
                sabido = resolucion_reciente(controller, primary)
                if sabido and fallback in (sabido.get("extras") or {}):
                    lectura = [{"n": sabido["n"], "visible": sabido["visible"]},
                               sabido["extras"][fallback]]
                else:
                    lectura = await _contar_y_ver(frame, [primary, fallback])
                if len(lectura) == 2 and lectura[0] is not None and lectura[1] is not None:
                    ve_primary = lectura[0].get("visible", -1) >= 0
                    ve_fallback = lectura[1].get("visible", -1) >= 0
                else:
                    # Si el selector no se parsea o el marco calla, se vuelve a preguntar.
                    ve_primary = await _hay_algo_visible(frame, primary)
                    ve_fallback = (not ve_primary) and await _hay_algo_visible(frame, fallback)
                if not ve_primary:
                    if ve_fallback:
                        logger.info(f"[REGISTRY] 💡 Autocuración: '{primary}' no está visible, usando el de respaldo '{fallback}'")
                        selector = fallback
            except Exception as e:
                logger.warning(f"[REGISTRY] Error evaluando selectores de autocuración: {e}")

    if selector.startswith("ERROR_ID_NOT_FOUND"):
        missing_id = selector.split(":")[1]
        
        atlas_sel = f'[data-atlas-id="atlas-{missing_id}"]'
        found_physically = False
        
        # Debe ser accionable: las imágenes también llevan el atributo,
        # y pulsar una sería peor que fallar.
        if controller.page and not controller.page.is_closed():
            try:
                count = await controller.page.locator(atlas_sel).count()
                if count > 0 and await _es_accionable(controller.page, atlas_sel):
                    logger.info(f"[REGISTRY] 🎯 Encontrado ID físico [{missing_id}] en el frame principal: '{atlas_sel}'")
                    selector = atlas_sel
                    frame = controller.page
                    found_physically = True
            except Exception:
                pass
                
        if not found_physically:
            try:
                frames = controller.page.frames
                for f in frames:
                    # `Frame == Page` nunca es verdad: comparar con `main_frame` para no recorrer
                    # el principal como si fuera un subframe.
                    if f is controller.page.main_frame or f.is_detached():
                        continue
                    try:
                        count = await f.locator(atlas_sel).count()
                        if count > 0 and await _es_accionable(f, atlas_sel):
                            logger.info(f"[REGISTRY] 🎯 Encontrado ID físico [{missing_id}] en subframe: '{atlas_sel}'")
                            selector = atlas_sel
                            frame = f
                            found_physically = True
                            break
                    except Exception:
                        continue
            except Exception as e:
                logger.warning(f"[REGISTRY] Error buscando ID físico en subframes: {e}")
                
            if not found_physically:
                # Sin selectores de sitios concretos: en otra web escribirían en el buscador
                # equivocado. Si el ID falta, se re-extrae el DOM.
                logger.warning(f"[REGISTRY] ⚠️ ID [{missing_id}] no está en el DOM. Re-extrayendo...")
                try:
                    from browser.commands.dom import dom_extract
                    await dom_extract(controller)
                    frame, selector = await resolve_frame_and_selector(controller, target_id)
                    if selector.startswith("ERROR_ID_NOT_FOUND"):
                        return (
                            f"❌ El ID [{missing_id}] no corresponde a nada con lo que se pueda "
                            f"actuar en esta página. O ya no existe, o ese número es de algo que "
                            f"no es pulsable (una imagen, un emoji dentro de un mensaje).\n"
                            f"Los IDs valen para la lectura del DOM en la que salieron: no los "
                            f"arrastres de un turno anterior ni los deduzcas. Mira el DOM de "
                            f"ahora y coge uno de los que ves, o lanza SEARCH con el texto de lo "
                            f"que buscas y usa el ID que te devuelva."
                        )
                    logger.info(f"[REGISTRY] ✅ ID [{missing_id}] recuperado tras re-extraer. Selector: '{selector}'")
                except Exception as dom_err:
                    logger.error(f"[REGISTRY] Error durante la re-extracción automática: {dom_err}")
                    return f"❌ Error: El ID [{missing_id}] no se encuentra y la re-extracción automática falló: {dom_err}"

    # Bucle de reintentos y autocuración.
    max_attempts = 2
    for attempt in range(1, max_attempts + 1):
        try:
            logger.debug(f"[REGISTRY] 🚀 Ejecutando (Intento {attempt}/{max_attempts}) con selector: '{selector}'")
            result = await command_func(controller, frame, selector, *args, **kwargs)
            
            if isinstance(result, str) and result.strip().startswith("❌"):
                logger.warning(f"[REGISTRY] ⚠️ Comando retornó error explícito: {result}")
                raise RuntimeError(result)
                
            logger.debug(f"[REGISTRY] ✅ Función ejecutada exitosamente")
            return result
        except Exception as e:
            err_msg = str(e)
            logger.warning(f"[REGISTRY] ⚠️ Intento {attempt} falló con excepción: {type(e).__name__}: {err_msg}")
            
            if attempt == max_attempts:
                logger.error(f"[REGISTRY] ❌ Todos los intentos fallaron para target_id={target_id}")
                if isinstance(e, RuntimeError) and err_msg.lstrip().startswith("❌"):
                    return err_msg
                return explicar_fallo(e, target_id)

            fallback = entry.get("fallback") if isinstance(entry, dict) else None

            if fallback and selector != fallback and await _hay_algo_visible(frame, fallback):
                from rich.console import Console
                console = Console()
                console.print(f"[bold yellow]🔄 [REGISTRY] Falló selector primario '{selector}'. Activando autocuración: re-intentando con selector de respaldo estable '{fallback}'...[/bold yellow]")
                selector = fallback
                await asyncio.sleep(0.5)
            else:
                logger.info("[REGISTRY] 🔄 Detectado fallo en ejecución. Forzando re-extracción de DOM y re-resolución de selector antes de reintentar...")
                await asyncio.sleep(0.5)
                try:
                    from browser.commands.dom import dom_extract
                    await dom_extract(controller)
                    frame, selector = await resolve_frame_and_selector(controller, target_id)
                    if selector.startswith("ERROR_ID_NOT_FOUND"):
                        logger.error(f"[REGISTRY] ❌ ID [{target_id}] desapareció del DOM tras el fallo.")
                        return f"❌ Error: Tras el fallo, el ID [{target_id}] desapareció del DOM durante el intento de autocuración."
                    logger.info(f"[REGISTRY] 🔄 Selector re-resuelto para reintento: '{selector}'")
                except Exception as dom_err:
                    logger.error(f"[REGISTRY] Error re-extrayendo DOM en reintento: {dom_err}")


def extract_target_id(action: dict) -> str:
    """Devuelve el ID del objetivo tomado del diccionario de la acción."""
    raw_id = action.get("target_id") or action.get("target") or action.get("id") or ""
    raw_id = str(raw_id).strip()
    if raw_id.startswith("[") and raw_id.endswith("]"):
        inner = raw_id[1:-1].strip()
        if inner.isdigit() or inner.startswith("atlas-"):
            raw_id = inner
    return raw_id


# Detecta un campo de contraseña sin tipo declarado.
# `pass` y `pin` solo valen como palabra completa; «palabra clave» es un buscador.
_PISTA_DE_CLAVE = re.compile(
    r"contrase[ñn]a|password|passwd"
    r"|(?<![a-z])(?:pass|pin)(?![a-z])"
    r"|(?<!palabra )(?<!palabras )(?<![a-z])claves?(?![a-z])",
    re.IGNORECASE,
)

# Claves con las que llega el texto de TYPE, de un campo de FILL_FORM o de un paso de cadena.
_CAMPOS_CON_TEXTO = ("value", "text", "texto", "valor")


def enmascarar_clave(texto: Any) -> str:
    """Lo que se enseña en lugar de una contraseña: cuánto mide, y nada más."""
    return f"«•••••• (contraseña, {len(str(texto or ''))} caracteres)»"


def es_campo_de_clave(controller: Any, target_id: Any, *pistas: Any) -> bool:
    """Indica si lo que se escribe en ese destino es una contraseña.

    Usa el campo `clave` de la última lectura de la página; si no lo trae, mira el
    texto del campo, su selector o las pistas de quien llama.
    """
    textos = [str(p or "") for p in pistas]
    crudo = extract_target_id({"target": target_id})
    try:
        entrada = (getattr(controller, "interactive_elements", None) or {}).get(
            int(crudo.replace("#", "").replace("atlas-", "")))
    except ValueError:
        entrada = None
        textos.append(crudo)
    if isinstance(entrada, dict):
        if entrada.get("clave"):
            return True
        textos.append(str(entrada.get("text") or ""))
    return any(_PISTA_DE_CLAVE.search(t) for t in textos)


def sin_claves(controller: Any, action_name: str, datos: Any) -> Any:
    """Copia de la acción con las contraseñas tapadas, para log, consola y panel.

    La acción real usa los datos sin tapar. Tapa TYPE, cada campo de FILL_FORM y
    los pasos TYPE de una cadena con destino clave.
    """
    if not isinstance(datos, dict):
        return datos

    def tapar(paso: dict, comando: str) -> dict:
        if comando != "TYPE" or not es_campo_de_clave(controller, extract_target_id(paso)):
            return paso
        return {k: (enmascarar_clave(v) if k in _CAMPOS_CON_TEXTO and v else v)
                for k, v in paso.items()}

    copia = tapar(dict(datos), str(action_name or "").upper())
    for nombre in ("campos", "fields"):
        campos = copia.get(nombre)
        if isinstance(campos, dict):
            # FILL_FORM también llega como mapa {"25": "valor"}.
            copia[nombre] = {k: (enmascarar_clave(v) if es_campo_de_clave(controller, k) else v)
                             for k, v in campos.items()}
        elif isinstance(campos, list):
            copia[nombre] = [tapar(c, "TYPE") if isinstance(c, dict) else c for c in campos]
    if isinstance(copia.get("chain"), list):
        copia["chain"] = [
            tapar(p, str(p.get("command") or p.get("comando") or p.get("action") or "").upper())
            if isinstance(p, dict) else p
            for p in copia["chain"]
        ]
    return copia


action_registry = CommandRegistry()
