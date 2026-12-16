"""Ejecuta los comandos del agente y registra cada acción, con sus consultas a internet."""

import asyncio
import logging
import re
from urllib.parse import urlsplit
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from core.registry import action_registry, sin_claves

logger = logging.getLogger('AtlasExecutor')

console = Console()

# Campos con el dato principal de cada comando, en orden de interés.
# No es una lista por comando: se muestra el primero que traiga cada uno.
_CAMPOS_DEL_LOG = ("target", "target_id", "id", "value", "url", "direction",
                   "seconds", "pixels", "key", "pregunta")

# Estos campos son listas: se cuentan, no se vuelcan en el log.
_LISTAS_DEL_LOG = ("campos", "todos")

# Una consulta a internet es una petición real hecha para el usuario.
# Se cuenta una vez, cuando la acción sale bien (`es_consulta_a_internet`).
_CONSULTAS_DEL_BUSCADOR = ("WEB_SEARCH", "SCRAPE", "CRAWL", "MAP", "BATCH_SCRAPE")
_NAVEGACIONES = ("NAVIGATE", "OPEN_TAB", "NEW_TAB")

# Cómo empieza un resultado fallido: marcas de `_MARCAS_DE_FALLO` (orquestador
# y buscador), CAPTCHA y los errores de `web_search_api`.
_FALLOS_DE_CONSULTA = ("❌", "⚠️", "🛑", "[Error", "[Bot-Wall", "[Aviso:", "[HUMAN_INTERVENTION]",
                       "Error:", "Error del Módulo")

# Marca de navegación hecha, tras la cabecera de OPEN_TAB. Ni los errores (DNS, CAPTCHA, 429, 503)
# ni la caída al dominio base la escriben.
_NAVEGACION_HECHA = re.compile(r"Navegación a '.*' completada\.")


def _misma_pagina(url) -> str:
    """La dirección sin el ancla ni la barra final: `…/planes#precios` es `…/planes`."""
    return str(url or "").split("#", 1)[0].rstrip("/")


def _sale_a_internet(url) -> bool:
    """Solo http(s) fuera del propio equipo: un servidor local no es internet."""
    try:
        partes = urlsplit(str(url or ""))
        return partes.scheme in ("http", "https") and (partes.hostname or "") not in ("localhost", "127.0.0.1", "::1")
    except ValueError:
        return False


def es_consulta_a_internet(accion, resultado, url_antes=None, url_despues=None) -> bool:
    """Indica si la acción, ya hecha, cuenta como consulta a internet: las del buscador si trajeron
    algo; la navegación solo al abrir una página nueva, no con error ni CAPTCHA.
    """
    texto = str(resultado or "").lstrip()
    if accion in _CONSULTAS_DEL_BUSCADOR:
        return bool(texto) and not texto.startswith(_FALLOS_DE_CONSULTA)
    if accion in _NAVEGACIONES:
        hecha = _NAVEGACION_HECHA.search(texto)
        # Antes de la frase de éxito solo puede haber la cabecera de OPEN_TAB, nunca el
        # aviso de URL inválida.
        if not hecha or any(marca in texto[:hecha.start()] for marca in _FALLOS_DE_CONSULTA):
            return False
        return _sale_a_internet(url_despues) and _misma_pagina(url_despues) != _misma_pagina(url_antes)
    return False


def resumir_accion(tool_data: dict) -> str:
    """Resume la acción para el log: NAVIGATE, WAIT, SCROLL y FILL_FORM no usan `target`, así que se
    resume su `value` (en NAVIGATE, la URL).
    """
    partes = []
    for clave in _CAMPOS_DEL_LOG:
        valor = tool_data.get(clave)
        if valor in (None, "", [], {}):
            continue
        texto = " ".join(str(valor).split())
        if len(texto) > 80:
            texto = texto[:77] + "..."
        partes.append(f"{clave}={texto}")

    for clave in _LISTAS_DEL_LOG:
        elementos = tool_data.get(clave)
        if isinstance(elementos, list) and elementos:
            partes.append(f"{clave}={len(elementos)}")

    return " | ".join(partes) if partes else "sin parámetros"


class CommandExecutor:
    """Ejecuta comandos de Playwright con sus reintentos e intervención."""
    def __init__(self, controller):
        self.controller = controller

    async def execute(self, action_name, tool_data, task, chain=None):
        """Ejecuta una acción o cadena de acciones en el navegador."""
        # El veredicto del pulso es de esta acción; una cadena no pulsa.
        self._ultimo_dom_cambio = None
        # Lo que se muestra oculta las contraseñas; lo que se ejecuta usa los valores
        # reales (ver `sin_claves`).
        a_la_vista = sin_claves(self.controller, action_name, tool_data)
        logger.info(f"\n[EXECUTOR] ▶️ EJECUTANDO: {action_name} | {resumir_accion(a_la_vista)}")
        logger.debug(f"[EXECUTOR] Datos completos: {a_la_vista}")
        # Con chain, se ejecuta siempre en modo cadena, sin importar el comando principal,
        # que podría llegar con el target vacío.
        if chain and len(chain) > 0:
            if not self.controller.page: await self.controller.start()
            last_action_result = ""
            for paso, step in enumerate(chain, 1):
                cmd = str(step.get("command") or step.get("comando") or step.get("action") or "").upper().strip()
                tid = str(step.get("target_id") or step.get("target") or step.get("id") or "").strip()
                val = str(step.get("text") or step.get("value") or step.get("texto") or step.get("valor") or "")
                # KEY y SCROLL no necesitan elemento; el resto de sub-acciones sí.
                if not cmd or (not tid and cmd not in ("KEY", "SCROLL")):
                    continue

                step_action = {"action": cmd, "target": tid, "value": val}
                if cmd in ("TYPE", "KEY"):
                    # En una cadena, TYPE no envía por defecto; para enviar, el modelo pide un paso
                    # KEY (Enter).
                    step_action["key"] = step.get("key") or ("Enter" if cmd == "KEY" else "None")

                res = await action_registry.execute(cmd, self.controller, step_action, task)
                destino = f" en {tid}" if tid else ""
                last_action_result += f"[{paso}. {cmd}{destino}]: {res}\n"

                # Si una sub-acción falla, la cadena se detiene: los pasos siguientes asumen un
                # estado de la página que ya no se cumple.
                if str(res).lstrip().startswith("❌"):
                    last_action_result += (
                        f"⚠️ Cadena interrumpida en el paso {paso} de {len(chain)}. "
                        f"Los pasos posteriores no se ejecutaron.\n"
                    )
                    break

                # Breve pausa para estabilidad del DOM entre acciones del chain
                await asyncio.sleep(0.2)
            return last_action_result.strip() if last_action_result else "✅ Chain ejecutado (sin sub-acciones válidas)."
        else:
            if action_name not in ["WEB_SEARCH", "SCRAPE", "CRAWL", "MAP", "BATCH_SCRAPE"] and not self.controller.page:
                console.print("[yellow]🚀 Iniciando navegador para acción manual...[/yellow]")
                await self.controller.start()
            
            if action_name == "NAVIGATE":
                url_candidate = tool_data.get("value") or tool_data.get("target", "")
                if not str(tool_data.get("target", "")).startswith("http"):
                    tool_data["target"] = url_candidate
            
            old_url = self.controller.page.url if self.controller.page else None
            old_hash = self.controller.last_dom_hash
            logger.debug(f"[EXECUTOR] 📊 Estado ANTES: URL='{old_url}' | DOM_hash={old_hash[:8] if old_hash else 'None'}...")

            # Mientras dura la acción, los vigilantes de fondo (como el volcado de cookies)
            # esperan a que termine (`_acciones_en_curso`).
            self.controller._acciones_en_curso = getattr(
                self.controller, "_acciones_en_curso", 0) + 1
            try:
                exec_res = await action_registry.execute(action_name, self.controller, tool_data, task)
            finally:
                self.controller._acciones_en_curso = max(
                    0, getattr(self.controller, "_acciones_en_curso", 1) - 1)
            logger.debug(f"[EXECUTOR] 📤 Resultado de {action_name}: {str(exec_res)[:80].replace('\n', ' ')}...")
            
            # Espera mínima para actualizaciones AJAX/SPA (el DOM se re-extrae inmediatamente después)
            if action_name in ["CLICK", "TYPE"]:
                await asyncio.sleep(0.2)
            
            new_url = self.controller.page.url if self.controller.page else None
            # El cambio se mira con un pulso barato contra la huella de la última extracción
            # asentada: una extracción completa por acción duplica el coste.
            dom_cambio = None
            if action_name in ["CLICK", "TYPE"] and self.controller.page and not self.controller.page.is_closed():
                if old_url != new_url:
                    # Si la URL cambió no hay nada que comparar: el pulso se encolaría tras la
                    # página nueva. Veredicto: cambio; la lectura siguiente vuelve a esperar.
                    self.controller._huella_dom_asentado = None
                    dom_cambio = True
                else:
                    try:
                        huella = getattr(self.controller, "_huella_dom_asentado", None)
                        # El pulso incluye la firma del contenido, la misma que usa el lector de
                        # DOM: los recuentos no detectan toggles ni valores escritos.
                        from browser.commands.dom import huella_de, js_pulso_con_firma, _SELECTOR_HUELLA
                        p = await asyncio.wait_for(self.controller.page.evaluate(
                            js_pulso_con_firma(), _SELECTOR_HUELLA), timeout=3.0)
                        # La huella se construye solo con `huella_de`, para que no haya dos
                        # fórmulas.
                        actual = huella_de(self.controller.page.url,
                                           {"htmlLength": p.get("h"), "elemCount": p.get("e")})
                        firma_previa = getattr(self.controller, "_firma_dom", None)
                        firma_cambio = firma_previa is not None and p.get("f") != firma_previa
                        dom_cambio = (huella is None) or (tuple(huella) != actual) or firma_cambio
                        if dom_cambio:
                            # Si la página ya no es la que se asentó, la siguiente lectura vuelve a
                            # esperar.
                            self.controller._huella_dom_asentado = None
                    except Exception:
                        dom_cambio = None
            self._ultimo_dom_cambio = dom_cambio
            # Relee la URL: la navegación puede confirmarse mientras se pulsa.
            try:
                if self.controller.page:
                    new_url = self.controller.page.url
            except Exception:
                pass
            new_hash = self.controller.last_dom_hash

            # Cuenta la consulta en `controller.api.tracker`, solo si la acción salió bien. El
            # websearch de os_agent/tool_registry.py cuenta aparte.
            if es_consulta_a_internet(action_name, exec_res, old_url, new_url):
                tracker = getattr(getattr(self.controller, "api", None), "tracker", None)
                if tracker is not None:
                    tracker.record_web_search()

            logger.debug(f"[EXECUTOR] 📊 Estado DESPUÉS: URL='{new_url}' | DOM_hash={new_hash[:8] if new_hash else 'None'}...")
            logger.debug(f"[EXECUTOR] 🔍 Cambios: URL_cambió={old_url != new_url} | DOM_cambió={old_hash != new_hash}")
            
            # Verificación de éxito de un clic sin cambio de URL.
            if action_name == "CLICK" and "✅" in str(exec_res):
                if old_url and old_url == new_url:
                    # Sin pulso, `last_dom_hash` solo cuenta si indica un cambio: tras una acción
                    # no se recalcula.
                    cambio = dom_cambio if dom_cambio is not None else (True if old_hash != new_hash else None)
                    if cambio is None:
                        exec_res = "✅ Clic hecho, pero no se pudo comprobar si la página cambió (la comprobación no respondió a tiempo). Mira el DOM de este turno antes de repetirlo."
                    elif cambio:
                        exec_res = "✅ Éxito parcial (Actualización interna): La URL no cambió pero se detectaron cambios en el DOM. El contenido se ha actualizado dinámicamente."
                    else:
                        exec_res = "⚠️ Acción completada (URL y DOM sin cambios): El clic se ejecutó pero no parece haber provocado cambios visibles en la estructura. Verifica con SCREENSHOT si es un modal o un cambio visual puro."
                else:
                    exec_res = "✅ Navegación detectada: El recurso se ha cargado en una nueva URL. Analiza el nuevo estado."



            return exec_res

    async def handle_human_intervention(self, last_action_result, task):
        """No bloquea: la petición sale por el canal de consulta del orquestador (core/consulta.py,
        «PREGUNTAS DEL AGENTE» en core/orchestrator.py).
        """
        return last_action_result


class SmartExecutor(CommandExecutor):
    """Extiende CommandExecutor con validaciones y reintentos."""
    def __init__(self, controller):
        super().__init__(controller)
        self.click_fail_count = {}
        self.blacklisted_targets = set()
        # URL en la que se registraron las dos marcas (ver `marcas_al_dia`).
        self._url_de_las_marcas = None

    def marcas_al_dia(self, mision_nueva=False):
        """Olvida los IDs vetados y los clics sin efecto que ya no son de esta página. Los IDs son
        del documento: solo valen en la URL donde se registraron.
        """
        page = self.controller.page
        url = page.url if page and not page.is_closed() else None
        if mision_nueva or url != self._url_de_las_marcas:
            self.click_fail_count.clear()
            self.blacklisted_targets.clear()
            self._url_de_las_marcas = url

    async def bypass_cookie_banners(self):
        """Acepta carteles de cookies y modales que tapan la página: solo botones (nunca enlaces) en
        contenedores de banner, modal, popup, overlay o dialog. La fórmula debe ser completa:
        «ok» coincide dentro de «book».
        """
        if not self.controller.page or self.controller.page.is_closed():
            return 0
        try:
            # El guion está en interaction.py. Con el navegador remoto va dentro del
            # primer viaje del clic y de la escritura.
            from browser.commands.interaction import JS_APARTAR_CARTELES
            dissolved = await self.controller.page.evaluate(JS_APARTAR_CARTELES)
            if dissolved > 0:
                console.print(f"[dim green]🛡️ Apartados {dissolved} carteles de cookies.[/dim green]")
            return dissolved
        except Exception as e:
            logger.warning(f"Error apartando carteles de cookies: {e}")
            return 0

    async def execute(self, action_name, tool_data, task, chain=None):
        # Tras un SEARCH la acción siempre se ejecuta. El aviso sobre los IDs
        # encontrados viaja pegado al resultado y no bloquea el comando.
        aviso_de_busqueda = ""
        last_search_ids = getattr(self.controller, "last_search_ids", None)
        if last_search_ids:
            first_cmd = action_name
            first_target = tool_data.get("target", "")

            if chain and len(chain) > 0:
                first_step = chain[0]
                first_cmd = str(first_step.get("command") or first_step.get("comando") or first_step.get("action") or "").upper().strip()
                first_target = str(first_step.get("target_id") or first_step.get("target") or first_step.get("id") or "").strip()

            clean_target = str(first_target).strip().replace("#", "").replace("atlas-", "")
            try:
                target_id_int = int(clean_target)
            except ValueError:
                target_id_int = None

            interactua_con_lo_hallado = (first_cmd in ["CLICK", "TYPE"]) and (target_id_int in last_search_ids)

            if interactua_con_lo_hallado:
                logger.info(f"[SmartExecutor] ✅ Interacción con el ID {target_id_int} hallado por SEARCH.")
                self.controller.last_search_ids = None
                self.controller.last_search_result_text = None
            elif first_cmd == "SCROLL":
                # CLICK o TYPE sobre un ID encontrado hace el scroll solo, aunque el
                # elemento esté fuera de pantalla.
                aviso_de_busqueda = (
                    f"\n\n💡 Recuerda: la búsqueda anterior dejó estos IDs listos {last_search_ids[:10]}. "
                    "No hace falta scrollear para llegar a ellos: CLICK o TYPE sobre el ID hace el scroll solo, "
                    "aunque el elemento esté fuera de pantalla."
                )
            else:
                # Cualquier otra acción (NAVIGATE, WAIT, REFRESH...) descarta los IDs de
                # la búsqueda anterior.
                self.controller.last_search_ids = None
                self.controller.last_search_result_text = None

        target_id = str(tool_data.get("target", "")).strip().replace("#", "")
        
        # En local, los carteles se apartan antes de cada clic o escritura. Con navegador remoto va
        # dentro del primer viaje de la acción.
        if action_name in ["CLICK", "TYPE"] and getattr(self.controller, "_remoto", None) is None:
            await self.bypass_cookie_banners()
            
        if action_name == "CLICK" and target_id and target_id != "None" and self.controller.page and not self.controller.page.is_closed():
            current_url = self.controller.page.url.lower()
            is_results_page = any(x in current_url for x in ["/results", "/search", "?q=", "?s=", "?search_query="])
            if is_results_page:
                try:
                    from core.registry import resolve_frame_and_selector
                    frame, resolved_sel = await resolve_frame_and_selector(self.controller, target_id)
                    if frame:
                        # Frame.evaluate y no Locator.evaluate, que hace varios viajes internos.
                        # Pasar esto a Python ampliaría el criterio e interceptaría campos de
                        # texto.
                        is_search_button = await frame.evaluate("""(sel) => {
                            const e = document.querySelector(sel);
                            if (!e) return false;
                            const text = (e.innerText || e.value || '').toLowerCase().trim();
                            const aria = (e.getAttribute('aria-label') || '').toLowerCase().trim();
                            const title = (e.getAttribute('title') || '').toLowerCase().trim();
                            const isBtn = e.tagName === 'BUTTON' || (e.tagName === 'INPUT' && ['submit', 'button'].includes(e.type));
                            const hasSearchText = text.includes('buscar') || text.includes('search') || 
                                                  aria.includes('buscar') || aria.includes('search') || 
                                                  title.includes('buscar') || title.includes('search') ||
                                                  e.querySelector('svg') !== null;
                            return isBtn && hasSearchText;
                        }""", resolved_sel)
                        if is_search_button:
                            console.print(f"[bold yellow]🛡️ [Guardia Anti-Clic Redundante] Interceptado clic redundante en el botón de búsqueda (ID {target_id}). Evitando latencia y redirección innecesaria.[/bold yellow]")
                            return "⚠️ Intercepción de la Guardia: La búsqueda ya está activa y los resultados están completamente cargados en el DOM actual. Está prohibido hacer clic redundante en el botón de búsqueda/lupa. Usa el comando físico SEARCH con el término o botón que buscas para localizar sus IDs exactos instantáneamente sin necesidad de cliquear botones redundantes."
                except Exception as guard_err:
                    logger.debug(f"Error evaluando Guardia Anti-Clic: {guard_err}")

        # Lo apuntado en otra página no vale para esta (ver `marcas_al_dia`).
        self.marcas_al_dia()

        old_url = self.controller.page.url if self.controller.page and not self.controller.page.is_closed() else None
        old_hash = self.controller.last_dom_hash
        old_pages_count = len(self.controller.context.pages) if (self.controller and self.controller.context) else 0

        exec_res = await super().execute(action_name, tool_data, task, chain)

        if not self.controller.page or self.controller.page.is_closed():
            return f"{exec_res}{aviso_de_busqueda}"

        new_url = self.controller.page.url
        new_hash = self.controller.last_dom_hash

        if action_name == "CLICK" and target_id and target_id != "None":
            new_pages_count = len(self.controller.context.pages) if self.controller.context else 0
            has_url_changed = old_url != new_url
            # El cambio de DOM lo decide el pulso barato (`_ultimo_dom_cambio`); el hash completo
            # daría «sin cambios» en cualquier clic sin navegación.
            has_dom_changed = (old_hash != new_hash) or (getattr(self, "_ultimo_dom_cambio", None) is True)
            # Sin veredicto del pulso (None) no se sabe si hubo cambio: no se cuenta como
            # fallo, porque el clic JS forzado deshace un clic que sí había funcionado.
            sin_comprobar = getattr(self, "_ultimo_dom_cambio", None) is None and not has_dom_changed
            has_new_tabs = new_pages_count > old_pages_count

            if has_new_tabs:
                self.click_fail_count[target_id] = 0
                exec_res = f"✅ Éxito: El click abrió una nueva pestaña/popup. Pestañas activas totales: {new_pages_count}. Recuerda usar el comando SWITCH_TAB para cambiar el foco a la nueva pestaña si deseas interactuar en ella."
            elif not has_url_changed and sin_comprobar:
                pass
            elif not has_url_changed and not has_dom_changed:
                self.click_fail_count[target_id] = self.click_fail_count.get(target_id, 0) + 1
                console.print(f"[bold yellow]⚠️ [SmartExecutor] Clic sin cambios detectado en ID {target_id}. Intento {self.click_fail_count[target_id]}/2[/bold yellow]")

                if self.click_fail_count[target_id] >= 2:
                    console.print(f"[bold purple]⚡ [SmartExecutor] Clic repetido sin cambios en ID {target_id}. Inyectando clic JS forzado...[/bold purple]")
                    try:
                        from core.registry import resolve_selector
                        selector = resolve_selector(self.controller, target_id)
                        if selector and not selector.startswith("ERROR_ID_NOT_FOUND"):
                            # Clic forzado con dispatchEvent vía page.evaluate, no Locator.evaluate
                            # (varios viajes). Busca también en shadow DOM, como el resto.
                            from browser.commands.interaction import _JS_BUSCAR
                            js_clicked = await self.controller.page.evaluate("""(sel) => {
                                """ + _JS_BUSCAR + """
                                const e = buscar(sel);
                                try {
                                    if (!e) return false;
                                    
                                    let target = e;
                                    if (e.tagName !== 'A' && e.tagName !== 'BUTTON' && e.tagName !== 'INPUT' && 
                                        e.getAttribute('role') !== 'button' && e.getAttribute('role') !== 'link') {
                                        const parent = e.closest('a, button, input, [role="button"], [role="link"]');
                                        if (parent) {
                                            target = parent;
                                        } else {
                                            const child = e.querySelector('a, button, input, [role="button"], [role="link"]');
                                            if (child) {
                                                target = child;
                                            }
                                        }
                                    }
                                    
                                    target.scrollIntoView({behavior: 'instant', block: 'center', inline: 'center'});
                                    
                                    if (typeof target.click === 'function') {
                                        target.click();
                                        return true;
                                    }
                                    
                                    const evObj = new MouseEvent('click', {
                                        bubbles: true,
                                        cancelable: true,
                                        view: window,
                                        buttons: 1
                                    });
                                    target.dispatchEvent(evObj);
                                    return true;
                                } catch(err) {
                                    return false;
                                }
                            }""", selector)

                            if js_clicked:
                                await asyncio.sleep(1.5)
                                from browser.commands.dom import dom_extract
                                await dom_extract(self.controller)
                                if self.controller.last_dom_hash != old_hash:
                                    exec_res = "✅ Clic JS forzado exitoso: El DOM ha mutado después de la inyección del script directo de SmartExecutor."
                                    self.click_fail_count[target_id] = 0
                                else:
                                    exec_res = "⚠️ Clic JS forzado inyectado, pero no se reportan cambios estructurales en el DOM."
                                    self.blacklisted_targets.add(target_id)
                            else:
                                exec_res = f"❌ [SmartExecutor] El selector '{selector}' no pudo ser cliqueado mediante JS."
                                self.blacklisted_targets.add(target_id)
                    except Exception as e:
                        logger.error(f"Error inyectando JS clic en SmartExecutor: {e}")
                        self.blacklisted_targets.add(target_id)
            else:
                self.click_fail_count[target_id] = 0

        if action_name == "TYPE" and target_id and target_id != "None":
            if "❌" in str(exec_res):
                self.blacklisted_targets.add(target_id)

        # Si la acción cambió de página, los IDs apuntados eran de la anterior y los
        # de la nueva son otros elementos.
        self.marcas_al_dia()

        return f"{exec_res}{aviso_de_busqueda}"


# Alias de compatibilidad: otros módulos (atlas.py) siguen importando
# CommandExecutor.
CommandExecutor = SmartExecutor

