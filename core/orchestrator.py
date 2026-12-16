"""Orquestador de la navegación: decide cada acción y detecta repeticiones y timeouts."""

import time
import os
import asyncio
import logging
import json
import re
from typing import Optional
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.markdown import Markdown

from core.prompt_manager import PromptManager
from core.fact_extractor import FactExtractor
from browser.commands.dom import dom_extract, pagina_intacta
from browser.commands.tool_schemas import build_nav_tool_schema
from browser.search.tool_schemas import build_tool_schema, FAST_SEARCH_COMMANDS
from core.tareas import tarea_actual
from core.registry import sin_claves

console = Console()
logger = logging.getLogger("Orchestrator")

# Timeouts seguidos antes de abandonar. El turno se repite sin gastar presupuesto,
# por eso hace falta este tope: si no, la misión no terminaría nunca.
MAX_TIMEOUTS_SEGUIDOS = 3

# Repeticiones de la misma acción contra una pantalla que no cambia, antes de dar la
# misión por perdida. Tras la primera se pide otra estrategia.
REPETICIONES_PARA_ABANDONAR = 3

# Lista blanca de campos para el detector de repetición.
# No añadir campos que cambien en cada turno, como `todos`: la firma nunca coincidiría.
_CAMPOS_DE_LA_FIRMA = ("target", "value", "query", "key", "direction", "pixels",
                       "seconds", "chain", "campos")


def firma_de_la_accion(action_name, tool_data) -> str:
    """Huella con la que el detector de repetición compara dos acciones.

    Solo cuentan los campos de `_CAMPOS_DE_LA_FIRMA`; con solo comando y target, dos `chain`
    distintas parecerían iguales.
    """
    datos = {c: tool_data.get(c) for c in _CAMPOS_DE_LA_FIRMA
             if tool_data.get(c) not in (None, "", [], {})}
    return f"{action_name}:" + json.dumps(datos, sort_keys=True, ensure_ascii=False, default=str)

# Rechazos del auditor tolerados antes de aceptar la entrega.
# Sin tope, un auditor equivocado bloquea la misión; dos dan margen a una corrección.
MAX_RECHAZOS_DEL_AUDITOR = 2

_MARCAS_DE_FALLO = ("❌", "⚠️", "🛑")
_AVISOS_DE_BUCLE = ("BLOQUEO DE BUCLE", "DETECCIÓN DE BUCLE")


def es_fallo(resultado) -> bool:
    """Si el resultado de una acción es un fallo o un bloqueo del sistema."""
    if not resultado:
        return False
    texto = str(resultado).lstrip()
    return texto.startswith(_MARCAS_DE_FALLO) or any(a in texto for a in _AVISOS_DE_BUCLE)


# Salidas del Razonador. Se leen por la etiqueta que abre la línea, no por una palabra suelta:
# ABANDONA contiene DONE.
_SALIDAS_DEL_RAZONADOR = {"FINALIZA": "finaliza", "ABANDONA": "abandona", "CAMBIA": "cambia"}


def leer_orientacion(orientacion) -> str:
    """Devuelve la salida del Razonador: 'finaliza', 'cambia' o 'abandona'.

    Usa la primera línea que empieza por etiqueta, sin el adorno del modelo. Sin ninguna,
    'cambia'.
    """
    for linea in str(orientacion or "").upper().splitlines():
        cabeza = linea.strip().lstrip("*#>-\u2013\u2014\u2022\u00b7\"'`\u00ab\u00a1\u00bf \t0123456789.)")
        for etiqueta, salida in _SALIDAS_DEL_RAZONADOR.items():
            if cabeza.startswith(etiqueta):
                return salida
    return "cambia"


class NavigationOrchestrator:
    """Orquesta el ciclo de navegación autónoma, integrando planificación, ejecución y síntesis."""
    def __init__(self, api, planner, executor, memory, controller):
        self.api = api
        self.planner = planner
        self.executor = executor
        self.memory = memory
        self.controller = controller
        # Dónde se abrió el navegador de la misión; None si fue búsqueda por API.
        # Lo fija `run_navigation_mode`; lo lee `_finalize_mission`.
        self._motivo_navegacion: Optional[str] = None

        from core.compactor import UniversalHistoryCompactor
        self.compactor = UniversalHistoryCompactor(self.api)
        self.fact_extractor = FactExtractor(self.api)

    def _perform_step_transition_wipe(self, navigator=None):
        """Limpia la memoria del agente y del orquestador al pasar al siguiente paso del plan."""
        if navigator:
            try:
                navigator.reset()
            except Exception as e:
                logger.warning(f"Error al limpiar la bitácora del navegador: {e}")

        # Limpia solo la bitácora de la navegación.
        # `compact_history` no se toca: la SessionMemory es compartida con el bucle conversacional.
        self.memory.turns_log.clear()
        self.memory.history_str = ""

        self._repeticiones = 0
        self._ultima_firma = None

    def _pausa_tras_clic(self, action_name, resultado) -> float:
        """Segundos de espera tras un clic con éxito, antes de leer la página.

        Solo espera si la huella del DOM sigue puesta. Si el clic la borró
        (`_huella_dom_asentado`), la lectura ya espera y aquí sería doble.
        """
        if action_name != "CLICK" or not resultado or "✅" not in str(resultado):
            return 0.0
        if getattr(self.controller, "_huella_dom_asentado", None) is None:
            return 0.0
        return 1.5

    def _strip_parallel_tag(self, query: str) -> str:
        """Elimina la directiva [PARALLEL_SEARCH] si viene en la consulta del plan."""
        return re.sub(r'\[PARALLEL_SEARCH\]', '', query, flags=re.IGNORECASE).strip()

    def _linea_de_entorno(self) -> str:
        """Devuelve la línea de dónde corrió la navegación: `Navegación ejecutada en la PC del
        usuario (X). <por qué>`.

        Si el controller apuntó un motivo propio, reemplaza al de la decisión.
        """
        donde = "en el servidor"
        donde_corre = getattr(self.controller, "donde_corre", None)
        if callable(donde_corre):
            try:
                donde = donde_corre() or donde
            except Exception:
                pass
        motivo = getattr(self.controller, "motivo_entorno", "") or self._motivo_navegacion or ""
        return f"🖥️ Navegación ejecutada {donde}. {motivo}".rstrip()


    def _historial_de_la_mision_anterior(self) -> str:
        """Devuelve lo que hizo la misión de navegación anterior, como historial del turno 1.

        Sin él, la navegación no sabe qué dejó abierto el navegador. Desde el turno 2 usa el de
        la misión actual.
        """
        previa = getattr(self.memory, "ultima_navegacion", None)
        if not isinstance(previa, dict):
            return ""
        abierta = False
        try:
            page = getattr(self.controller, "page", None)
            abierta = bool(page) and not page.is_closed()
        except Exception:
            abierta = False
        minutos = int((time.time() - float(previa.get("cuando") or time.time())) / 60)
        cuando = f"hace {minutos} min" if minutos >= 1 else "hace un momento"
        donde = ("el navegador sigue abierto donde la dejó" if abierta
                 else "el navegador se cerró después")
        pasos = "\n".join(previa.get("pasos") or []) or "- sin pasos"
        return (
            f"MISIÓN ANTERIOR ({cuando}), ya terminada; {donde}:\n"
            f"  Objetivo: {previa.get('objetivo', '')}\n"
            f"  Resultado: {previa.get('resultado', '')}\n"
            f"  URL al terminar: {previa.get('url', '')}\n"
            f"  Pasos:\n{pasos}\n"
            "Esta misión es OTRA: empieza desde donde está el navegador y no rehagas lo ya hecho. "
            "Si la directiva pide otra pestaña, el primer paso es OPEN_TAB."
        )

    async def run_navigation_mode(self, task: str, is_fast_search: bool = False,
                                  print_response: bool = True, requires_plan: bool = False,
                                  datos_del_usuario: str = "",
                                  resolver_consulta=None, obtener_susurros=None,
                                  target: Optional[str] = None):
        """Ejecuta una misión de navegación o de búsqueda rápida.

        `obtener_susurros` y `target` solo pesan en la navegación gráfica: `target` ("pc", "vps"
        o None) elige la máquina del navegador.
        """
        # La caché de prompts no se vacía: `_load_prompt` relee el .md si cambia.
        # Vaciarla quitaría el último valor bueno si un prompt falta un momento.
        self.memory.reset_nav()
        # La última URL de búsqueda solo vale como URL final de la misión que la hizo.
        # Por eso se borra al empezar otra.
        if getattr(self.controller, "search", None) is not None:
            self.controller.search.last_url = None
        # Solo la navegación gráfica toma el historial de la misión anterior como turno 1: es la
        # que hereda un navegador abierto.
        if not is_fast_search:
            self.memory.history_str = self._historial_de_la_mision_anterior()
            # Los IDs vetados y los clics sin efecto son de la misión: se reinician solo en la
            # gráfica. La búsqueda por API comparte el ejecutor y corre a la vez.
            marcas_al_dia = getattr(self.executor, "marcas_al_dia", None)
            if callable(marcas_al_dia):
                marcas_al_dia(mision_nueva=True)
        current_url = None

        # Solo la gráfica enciende el HUD y el círculo: la API no tiene pestaña.
        # Va después de elegir la máquina, porque el HUD se pinta sobre su página.
        self._motivo_navegacion = None
        if not is_fast_search:
            from core.entorno import entorno_para_navegacion
            entorno_nav, motivo_nav = entorno_para_navegacion(target)
            self._motivo_navegacion = motivo_nav
            donde_nav = "en la PC del usuario" if entorno_nav.es_remoto else "en el servidor"
            console.print(f"[cyan]🖥️ Navegación {donde_nav} ({entorno_nav}): {motivo_nav}.[/cyan]")

            tarea_lower = task.lower()
            if any(k in tarea_lower for k in ["grabar", "grabación", "grabacion", "meet", "reunión", "reunion"]):
                self.controller.grabar_reunion = True
            else:
                self.controller.grabar_reunion = False

            try:
                await self.controller.start(entorno=entorno_nav)
            except Exception as e_arranque:
                # Un fallo al abrir el navegador no aborta la misión: el executor reintenta en el
                # primer NAVIGATE.
                console.print(
                    f"[bold yellow]⚠️ No se pudo abrir el navegador de entrada ({e_arranque}); "
                    "se reintentará en la primera acción.[/bold yellow]"
                )
                logger.warning(f"controller.start(entorno=...) falló al arrancar la misión: {e_arranque}")
            await self.controller.set_hud_active(True)

            # Activa el círculo de contexto al arrancar, con (1, limite): aparece con un porcentaje
            # mínimo hasta el primer turno.
            try:
                gui = getattr(self.api, "gui", None)
                if gui and hasattr(gui, "update_navigate_context_signal"):
                    model_limit = self.compactor.get_model_limit(self.api.model)
                    gui.update_navigate_context_signal.emit(1, model_limit)
            except Exception:
                pass
        

        # Estrategia: plan maestro o acción directa.
        master_plan_data = []
        plan_filename = None
        objetivo_estrategico = task
        self.user_comments = ""
        
        clean_name = task.lower()
        clean_name = re.sub(r'[^\w\s-]', '', clean_name)
        clean_name = re.sub(r'[\s]+', '_', clean_name).strip('_')
        
        possible_paths = [
            os.path.join("missions", f"{clean_name[:50]}.md"),
            os.path.join("missions", f"plan_propuesto_{clean_name[:50]}.md")
        ]
        path_match = re.search(r'missions[\\/][\w\.-]+\.md', task)
        if path_match:
            possible_paths.insert(0, path_match.group(0))
            
        for path in possible_paths:
            if os.path.exists(path):
                plan_filename = path
                break
                
        if plan_filename:
            master_plan_data = self.planner.load_and_parse_plan_file(plan_filename)
            if master_plan_data and all(p.get("estado") == "COMPLETADO" for p in master_plan_data):
                logger.info(f"El plan en {plan_filename} ya está completamente completado. Ignorándolo para la nueva tarea.")
                master_plan_data = []
                plan_filename = None

        if requires_plan and not master_plan_data:
            master_plan_data, plan_filename, objetivo_estrategico = await self.planner.generate_master_plan(task, current_url=current_url)
            if plan_filename and os.path.exists(plan_filename):
                try:
                    with open(plan_filename, "r", encoding="utf-8") as f:
                        master_plan_content = f.read()
                except Exception:
                    master_plan_content = ""
                
                if master_plan_content:
                    console.print()
                    console.print(Panel(
                        f"[bold green]Plan Maestro Generado ({plan_filename}):[/bold green]\n\n"
                        f"{master_plan_content}\n\n",
                        title="📋 Planificación de Misión Web",
                        border_style="green",
                        expand=True
                    ))
                    
                    # En navegación autónoma y búsqueda rápida el plan se aprueba solo, sin
                    # intervención humana.
                    pass

        if master_plan_data:
            has_actual = any(p.get("estado") == "ACTUAL" for p in master_plan_data)
            if not has_actual:
                for p in master_plan_data:
                    if p.get("estado") == "PENDIENTE":
                        p["estado"] = "ACTUAL"
                        break

        


        has_plan = bool(master_plan_data)
        # Solo la búsqueda por API lo escribe: la gráfica comparte el controller.
        # `has_active_plan` lo lee WEB_SEARCH (browser/search/commands.py).
        if is_fast_search:
            self.controller.has_active_plan = has_plan

        if is_fast_search:
            tool_schema = build_tool_schema(is_fast_search=True, has_plan=has_plan)
        else:
            tool_schema = build_nav_tool_schema(has_plan=has_plan)

        
        last_action_result = None
        # Datos crudos de la búsqueda. `last_action_result` se pisa en la rama DONE.
        # No reutilizar `datos_cosechados`: es el dict del Quality Gate.
        datos_reales_busqueda = []
        turn = 1
        max_turns = 30 if is_fast_search else 17
        start_time = time.time()
        total_tokens = 0
        self._repeticiones = 0
        self._ultima_firma = None

        # Fallos seguidos: a partir de 2 entra el razonador anti-estancamiento.
        consecutive_failures = 0
        # Timeouts seguidos del modelo. No cuentan como turno.
        timeouts_seguidos = 0
        from core.config import get_web_turn_timeout
        techo_de_espera = get_web_turn_timeout()

        page = self.controller.page
        is_browser_active = not is_fast_search and page and not page.is_closed()

        # Solo lee el DOM si la misión maneja el navegador: la búsqueda por API corre a la vez.
        # La búsqueda lo lee desde que abre o cambia de pestaña.
        usa_navegador = not is_fast_search

        last_action_name_str = "NAVIGATE" if is_browser_active else None
        last_target_str = "None" if is_browser_active else None
        last_action_result = (
            f"✅ Estado Inicial: Navegador cargado exitosamente en {getattr(page, 'url', 'unknown')}"
            if is_browser_active else None
        )

        from browser.navigator import WebNavigator
        navigator = WebNavigator(self.api)

        web_search_count = 0
        # El tope de búsquedas web depende del plan (15 con plan, 2 sin él), no de `requires_plan`:
        # un plan retomado de disco llega con ese flag en falso.
        max_web_searches = 15 if has_plan else 2

        # Clave de la lista de pasos: sale de la tarea (no hay carpeta de trabajo).
        # Guarda aparte la mejor entrega: `last_action_result` puede ser un rechazo.
        import hashlib as _hashlib
        from core.todo_store import TodoStore
        lista_de_pasos = TodoStore(
            os.getcwd(),
            gui=getattr(self.api, "gui", None) or getattr(self.controller, "gui", None),
            mission_key="nav-" + _hashlib.sha1(task.encode("utf-8", "replace")).hexdigest()[:10],
        )

        rechazos_del_auditor = 0
        # Acción del turno anterior. Solo sirve para no dar turnos infinitos a un
        # modelo que escribe listas en bucle.
        ultima_accion = ""
        entrega_rechazada = ""
        reparo_del_auditor = ""
        had_browser_started = self.controller.page is not None
        # Última URL que vio la misión. Es la «URL final» si el navegador se pierde
        # por el camino (ver `_finalize_mission`).
        url_de_la_mision = ""
        if usa_navegador and self.controller.page and not self.controller.page.is_closed():
            try:
                url_de_la_mision = self.controller.page.url
            except Exception:
                pass
        # Turnos que entraron en history_str al empezar el turno. Los resume la
        # compactación; solo la búsqueda por API los reconstruye.
        turnos_en_el_historial = []

        try:
            while turn <= max_turns:
                gui = getattr(self.api, "gui", None)
                tarjeta = tarea_actual.get() or (getattr(gui, "current_task_id", None) if gui else None)
                if gui and tarjeta:
                    try:
                        # Sin porcentaje inventado: un turno no es una parte fija. Con -1 la
                        # tarjeta sin pasos no muestra cifra.
                        mode_label = "BÚSQUEDA RÁPIDA" if is_fast_search else "NAVEGACIÓN WEB GRÁFICA"
                        gui.update_task_signal.emit(tarjeta, -1, "running", mode_label, f"turno {turn}/{max_turns}")
                    except Exception:
                        pass

                tokens = 0

                # Recados del turno; se vacían al empezar, o borrarían respuestas en curso.
                # Va al contexto del turno: el historial se filtra por paso del plan.
                recados_del_turno = []
                if obtener_susurros is not None:
                    try:
                        recados_del_turno = [
                            t for t in obtener_susurros()
                            if isinstance(t, str) and t.strip() and not t.strip().startswith("[EVENTO DEL SISTEMA") and "\x00ATLAS_EVENTO\x00" not in t
                        ]
                    except Exception:
                        recados_del_turno = []
                for _recado in recados_del_turno:
                    console.print(Panel(_recado, title="💬 [bold cyan]Usuario[/bold cyan]",
                                        border_style="cyan"))
                    # El recado no se vuelve a pintar en el chat: el panel y el servidor ya guardan
                    # la burbuja al enviarla.

                # Apuntar la lista no gasta turno: el encabezado lo indica para no parecer que da
                # vueltas.
                if ultima_accion == "TODO":
                    console.print(f"\n[bold blue]── Turno Web {turn}/{max_turns} "
                                  f"[/bold blue][dim](sigue: apuntar la lista no gasta turno)[/dim]")
                else:
                    console.print(f"\n[bold blue]── Turno Web {turn}/{max_turns} ──[/bold blue]")
                
                # Si el usuario cerró el navegador, se intenta reenganchar otra pestaña antes de
                # darlo por muerto: algunas webs cierran pestañas solas.
                if turn > 1 and had_browser_started and usa_navegador:
                    if not self.controller.recuperar_pagina_viva():
                        url_de_la_mision = getattr(self.controller, "url_pestana_perdida", "") or url_de_la_mision
                        # Si se cortó el túnel con la PC, el navegador sigue abierto allí:
                        # se espera a que vuelva el Sentinel y la misión continúa en el mismo.
                        volver = getattr(self.controller, "reenganchar_tras_corte", None)
                        reenganchado, corte = (await volver()) if volver else (False, "")
                        if reenganchado:
                            # El resultado de la acción cortada habla del corte, no de la página.
                            # El modelo debe saberlo antes de fiarse de él.
                            last_action_result = (
                                f"⚠️ {corte} La acción anterior quedó cortada y su resultado no es "
                                "fiable; mira el DOM de este turno antes de decidir. Lo que devolvió "
                                f"entonces: {str(last_action_result)[:600]}"
                            )
                        else:
                            console.print(f"[bold red]🛑 {corte or 'El navegador fue cerrado.'} "
                                          "Finalizando bucle de navegación.[/bold red]")
                            # Sin este aviso, last_action_result conservaría el resultado del
                            # último turno exitoso y _finalize_mission lo daría por bien terminado.
                            last_action_result = (
                                f"⚠️ {corte} La tarea NO se completó (turno {turn}/{max_turns}): "
                                "hay que retomarla desde donde quedó cuando la PC esté conectada."
                            ) if corte else (
                                f"⚠️ El navegador se cerró o dejó de responder a mitad de la misión "
                                f"(turno {turn}/{max_turns}), antes de que la tarea terminara. "
                                "La tarea NO se completó -- la sesión se cortó sola, probablemente "
                                "por un cierre de pestaña o un crash del navegador. Hace falta "
                                "reabrir el navegador y retomar desde donde quedó."
                            )
                            break
                
                # Limpia la caja de pensamiento al empezar el turno, para que no se vea el texto
                # del anterior mientras se procesa el nuevo.
                if usa_navegador and self.controller.page and not self.controller.page.is_closed():
                    try:
                        curr_url_hud = self.controller.page.url
                        url_de_la_mision = curr_url_hud
                        if not is_fast_search:
                            await self.controller.show_thought(
                                f"⚡ [TURNO {turn}/{max_turns}] Leyendo la página..."
                            )
                        from browser.navigator import WebNavigator
                        await WebNavigator.actualizar_hud(
                            self.controller, curr_url_hud, turn, max_turns, "LEYENDO DOM"
                        )
                    except Exception:
                        pass


                if usa_navegador and hasattr(self.controller, "configure_watchdogs_for_task"):
                    current_url = "about:blank"
                    if self.controller.page and not self.controller.page.is_closed():
                        try: current_url = self.controller.page.url
                        except: pass
                    await self.controller.configure_watchdogs_for_task(task, current_url)

                if usa_navegador and hasattr(self.controller, "ensure_hud_injected"):
                    await self.controller.ensure_hud_injected()

                if is_fast_search:
                    if master_plan_data:
                        active_step = next((p for p in master_plan_data if p["estado"] == "ACTUAL"), None)
                        if active_step:
                            console.print(f"[bold blue]📍 Paso Activo: Paso {active_step['paso']} - {active_step['descripcion']}[/bold blue]")
                else:
                    master_plan_str = self.planner.get_master_plan_visual(master_plan_data)
                    if master_plan_str:
                        console.print(Panel(master_plan_str, title="🗺️ Tracker del Plan Maestro", border_style="blue", expand=False))
                
                # Solo las misiones que usan el navegador leen su página. Una búsqueda por API
                # no la mira: esa página abierta es de otra misión.
                if usa_navegador and self.controller.page and not self.controller.page.is_closed():
                    # La repetición de clics la vigila solo el detector de estancamiento de más
                    # abajo. El aviso de interaction.py es «Ya hiciste CLICK en el elemento».
                    if (ultima_accion in ("TODO", "SCROLL")
                        and getattr(self.controller, "_ultimo_dom_markdown", None)
                        and await pagina_intacta(self.controller)):
                        # TODO y SCROLL no invalidan la lectura anterior: los identificadores no se
                        # renumeran. Tras un scroll, dom_extract guarda también lo destapado.
                        dom_text = self.controller._ultimo_dom_markdown
                        logger.info(f"[DOM] Tras {ultima_accion}: la página no ha cambiado, "
                                    f"se reutiliza la lectura anterior.")
                    else:
                        if not is_fast_search:
                            console.print("[dim]Evaluando DOM...[/dim]")
                        dom_text = await dom_extract(self.controller)
                else:
                    if is_fast_search:
                        dom_text = "⚠️ NAVEGADOR APAGADO. Usa WEB_SEARCH para investigación rápida o NAVIGATE para abrir una URL."
                    else:
                        dom_text = "⚠️ NAVEGADOR APAGADO. El navegador no se ha iniciado. Usa el comando NAVIGATE con el 'value' de la URL (por ejemplo, 'https://wikipedia.org') para iniciar la sesión e ir a la página."
                
                new_hash = getattr(self.controller, "last_dom_hash", None)
                old_hash = getattr(self, "_last_dom_hash", None)
                self._last_dom_hash = new_hash
                
                # La captura pendiente pertenece a quien maneja el navegador: una búsqueda que
                # no lo usa no la consume.
                image_b64 = getattr(self.controller, "last_screenshot", None) if usa_navegador else None
                if image_b64:
                    # A un modelo de solo texto la captura le hace fallar la llamada: se guía por
                    # el DOM.
                    try:
                        from core.models import modelo_no_ve_imagenes
                        if modelo_no_ve_imagenes(str(getattr(self.api, "model", "") or "")):
                            image_b64 = None
                    except Exception:
                        pass
                if usa_navegador and hasattr(self.controller, "last_screenshot"):
                    self.controller.last_screenshot = None
                
                # Paso activo del plan. Lo usan la navegación gráfica y la búsqueda rápida.
                current_active_step = None
                if master_plan_data:
                    current_active_step = next((p for p in master_plan_data if p["estado"] == "ACTUAL"), None)

                # Aviso de imagen, recordatorio de paso y pista de modo: solo los usa la búsqueda
                # rápida. La navegación gráfica arma su mensaje en browser/navigator.py.
                contexto_visual = dom_text
                step_reminder = ""
                planning_instr = None
                mode_hint = None

                if is_fast_search:
                    if image_b64:
                        contexto_visual = dom_text + (
                            "\n\n🖼️ [IMAGEN ADJUNTA EN ESTE MENSAJE]\n"
                            "La imagen de abajo es el SCREENSHOT del estado actual de la página.\n"
                            "Úsala para orientarte visualmente, pero usa los IDs del DOM de abajo para ejecutar tus acciones."
                        )

                    if current_active_step:
                        # Cada acción sin error pasa por auditar_progreso_paso, que marca el paso
                        # solo. El modelo también puede cerrarlo en pasos_completados.
                        step_reminder = (
                            f"💡 **ESTADO**: Estás trabajando en el **Paso {current_active_step['paso']}**. "
                            f"El sistema lo marca solo cuando tu resultado lo cubre; si lo cierras en esta "
                            f"acción, puedes adelantarlo en `pasos_completados`."
                        )

                    if has_plan:
                        mode_hint = "BÚSQUEDA RÁPIDA (Nexus API) + PLAN MAESTRO"
                        # Huecos {current_step} y {task} en una pasada, sin .format: una llave
                        # suelta en el .md no rompe el turno y lo sustituido no se reprocesa.
                        _huecos = {
                            "current_step": f"Paso {current_active_step['paso']}: {current_active_step['descripcion']}" if current_active_step else "Ninguno",
                            "task": task,
                        }
                        planning_instr = re.sub(r"\{(current_step|task)\}", lambda m: _huecos[m.group(1)],
                                                PromptManager.get_planning_tactical_instructions())
                    else:
                        mode_hint = "BÚSQUEDA RÁPIDA (Nexus API)"
                
                    if getattr(self, "user_comments", ""):
                        if not planning_instr:
                            planning_instr = ""
                        planning_instr += f"\n\n⚠️ COMENTARIOS DE AJUSTE DEL USUARIO:\nEl usuario ha revisado el plan maestro y ha solicitado los siguientes ajustes antes de comenzar:\n\"{self.user_comments}\"\nPor favor, ten en cuenta estos comentarios durante la ejecución."

                    # Contexto del paso y hechos ya recopilados.
                    hechos_previos = getattr(self.memory, "fast_search_results", None)
                    bloque_hechos = (
                        "\n📋 **DATOS E INFORMACIÓN RECOPILADA HASTA AHORA (REGISTRO GLOBAL DE HECHOS):**\n"
                        "Usa estos datos directamente para responder a tu tarea. ¡No vuelvas a buscar lo que ya tienes aquí!\n"
                        + "\n".join(hechos_previos)
                    ) if hechos_previos else ""

                    step_context_for_model = ""
                    if current_active_step:
                        step_context_for_model = (
                            f"📍 **PASO ACTUAL DEL PLAN**: Paso {current_active_step['paso']}: {current_active_step['descripcion']}\n"
                            f"📢 *Nota del Sistema: Este es un paso individual del Plan Maestro. El sistema te irá entregando los pasos uno por uno a medida que los completes.*\n"
                            f"{bloque_hechos}"
                        )

                        # Datos cerrados en pasos anteriores
                        resultados_por_paso = getattr(self.memory, "step_results", None)
                        if resultados_por_paso:
                            collected_lines = []
                            for p_num, p_val in sorted(resultados_por_paso.items()):
                                p_desc = next((p["descripcion"] for p in master_plan_data if p["paso"] == p_num), "Paso anterior")
                                val_short = str(p_val).strip()
                                if len(val_short) > 1000:
                                    val_short = val_short[:1000] + "..."
                                collected_lines.append(f"- **Paso {p_num}** ({p_desc}): {val_short}")

                            step_context_for_model += (
                                "\n\n📋 **DATOS RECOPILADOS EN PASOS ANTERIORES (REGISTRO GLOBAL):**\n"
                                + "\n".join(collected_lines)
                            )
                    else:
                        step_context_for_model = bloque_hechos.lstrip("\n")

                    # Historial con memoria deslizante por paso.
                    turnos_en_el_historial = []
                    if getattr(self.memory, "turns_log", None):
                        history_lines = []
                        paso_en_curso = current_active_step["paso"] if current_active_step else None
                        for t in self.memory.turns_log:
                            # Con un plan activo, el historial incluye solo los turnos del paso en
                            # curso; los pasos cerrados ya están resumidos.
                            if paso_en_curso is not None and t.get("paso_asociado") != paso_en_curso:
                                continue

                            turnos_en_el_historial.append(t)
                            clean_tgt = f" ({t['target']})" if t['target'] and t['target'] != "None" else ""
                            history_lines.append(f"Turno {t['turno']}: {t['accion']}{clean_tgt} -> {t['resultado_completo']}")
                        self.memory.history_str = "\n".join(history_lines)

                    scoped_task = current_active_step["descripcion"] if (has_plan and current_active_step) else task

                    # La lista de pasos se reinyecta en cada turno, porque cada turno es un
                    # mensaje nuevo y el agente no la vería.
                    resumen_pasos = lista_de_pasos.pending_summary()
                    separador = chr(10) * 2
                    contexto_con_pasos = (
                        resumen_pasos + separador + contexto_visual
                        if resumen_pasos else contexto_visual
                    )

                    # El recado del usuario va primero: tiene prioridad sobre el volcado del DOM.
                    if recados_del_turno:
                        aviso = separador.join(
                            f"⚠️ EL USUARIO TE DICE, AHORA MISMO: «{r}»"
                            for r in recados_del_turno)
                        contexto_con_pasos = aviso + separador + contexto_con_pasos

                    user_msg = PromptManager.get_user_prompt(
                        task=scoped_task,
                        dom_extract=contexto_con_pasos,
                        last_action_result=last_action_result,
                        compact_history=None,
                        history_ctx=self.memory.history_str if self.memory.history_str else None,
                        image_b64=image_b64,
                        master_plan=step_context_for_model,
                        step_reminder=step_reminder,
                        mode_hint=mode_hint,
                        planning_instructions=planning_instr
                    )

                    # Recordatorio para evitar repeticiones de extracción en fast-search
                    if not master_plan_data and last_action_result and not es_fallo(last_action_result):
                        msg_hint = (
                            "\n\n⚠️ RECORDATORIO CRÍTICO: Ya obtuviste el contenido/resultado de tu acción anterior (se muestra en 'RESULTADO DE TU ÚLTIMA ACCIÓN'). "
                            "El objetivo ha sido alcanzado. ¡NO repitas comandos de extracción (SCRAPE, CRAWL, MAP) ni de búsqueda (WEB_SEARCH)! "
                            "Usa el comando DONE inmediatamente con la información recopilada para finalizar la tarea."
                        )
                        if isinstance(user_msg["content"], list):
                            user_msg["content"][0]["text"] += msg_hint
                        else:
                            user_msg["content"] += msg_hint
                    elif last_action_result and "RESULTADO MÓDULO WEB" in last_action_result and not master_plan_data:
                        msg_hint = "\n\n⚠️ RECORDATORIO CRÍTICO: Ya obtuviste el dato de internet en el paso anterior. ¡No repitas WEB_SEARCH! Usa DONE inmediatamente con la respuesta final."
                        if isinstance(user_msg["content"], list):
                            user_msg["content"][0]["text"] += msg_hint
                        else:
                            user_msg["content"] += msg_hint

                # Los callbacks de abajo alimentan a la vez el overlay del navegador y el bloque de
                # pensamiento.
                from core.thinking_view import BloqueDePensamiento
                gui_chat = getattr(self.controller, "gui", None)
                # El bloque de pensamiento nace con el primer fragmento real, para no mostrar
                # una caja vacía mientras arranca el modelo.
                bloque_pensar = BloqueDePensamiento(gui_chat, agent_source="navigate", detail=f"turno {turn}")

                if is_fast_search:
                    sys_prompt = PromptManager.get_fast_search_prompt()
                    compressed_history = [sys_prompt, user_msg]

                    # Un error en chat_completion no debe romper el bucle.
                    try:
                        is_first_chunk = True
                        async def on_thought_chunk(chunk):
                            nonlocal is_first_chunk
                            # La caja de pensamiento es la de la página: sin navegador propio se
                            # pisaría la de la misión gráfica.
                            if usa_navegador:
                                await self.controller.stream_thought_chunk(chunk, is_start=is_first_chunk)
                            is_first_chunk = False
                            bloque_pensar.chunk(chunk)

                        if is_fast_search:
                            # Desde el segundo turno el agente ya tiene el contenido de las
                            # páginas, así que ese turno es la extracción de datos.
                            _que_hace = ("Leyendo lo encontrado y extrayendo los datos"
                                         if turn > 1 else "Decidiendo qué buscar")
                            console.print(f"[cyan]🔍 Turno {turn}/{max_turns} — {_que_hace}...[/cyan]")
                        else:
                            console.print(f"[cyan]🔍 Analizando Visión y DOM (Turno {turn})...[/cyan]")
                        response = await self.api.chat_completion(
                            compressed_history,
                            parse_json=False,
                            tools=tool_schema,
                            tool_choice={"type": "function", "function": {"name": "execute_web_action"}},
                            streaming_callback=on_thought_chunk if bloque_pensar else None,
                            disable_thinking=not has_plan,
                            agent_source="fast_search"
                        )
                    except Exception as api_err:
                        console.print(f"[bold red]❌ Error de API en turno {turn}: {api_err}[/bold red]")
                        last_action_result = f"❌ Error de conexión con el modelo: {api_err}"
                        bloque_pensar.finish()
                        break
                else:
                    from browser.navigator import WebNavigator
                    url_actual = (
                        self.controller.page.url
                        if (self.controller.page and not self.controller.page.is_closed())
                        else "Desconocida"
                    )
                    await WebNavigator.actualizar_hud(self.controller, url_actual, turn, max_turns, "DECIDIENDO")

                    try:
                        active_step = next((p for p in master_plan_data if p["estado"] == "ACTUAL"), None) if master_plan_data else None
                        active_step_desc = active_step["descripcion"] if active_step else task
                        # Los IDs vetados son de una sola página: si el navegador ya está en otra,
                        # el ejecutor los olvida antes de mostrarlos.
                        marcas_al_dia = getattr(self.executor, "marcas_al_dia", None)
                        if callable(marcas_al_dia):
                            marcas_al_dia()
                        failed_ids = list(self.executor.blacklisted_targets) if hasattr(self.executor, "blacklisted_targets") else []

                        is_first_nav_chunk = True
                        async def on_nav_thought_chunk(chunk):
                            nonlocal is_first_nav_chunk
                            await self.controller.stream_thought_chunk(chunk, is_start=is_first_nav_chunk)
                            is_first_nav_chunk = False
                            bloque_pensar.chunk(chunk)

                        page_title = "Desconocido"
                        if self.controller.page and not self.controller.page.is_closed():
                            try:
                                page_title = await self.controller.page.title()
                            except Exception:
                                pass

                        # Una llamada al modelo por turno, con un techo de tiempo holgado: el
                        # razonamiento alto tarda bastante más que una respuesta simple.
                        response = await asyncio.wait_for(
                            navigator.decidir(
                                task=task,
                                dom=dom_text,
                                url=url_actual,
                                page_title=page_title,
                                last_action=last_action_name_str,
                                last_target=last_target_str,
                                last_result=last_action_result,
                                image_b64=image_b64,
                                master_plan_str=master_plan_str,
                                active_step_desc=active_step_desc,
                                tool_schema=tool_schema,
                                turn=turn,
                                failed_targets=failed_ids,
                                datos_del_usuario=datos_del_usuario,
                                lista_de_pasos=lista_de_pasos.pending_summary(),
                                streaming_callback=on_nav_thought_chunk,
                                # `history_str` solo se pasa en el turno 1; luego manda la bitácora
                                # de la misión.
                                mision_anterior=self.memory.history_str if turn == 1 else "",
                            ),
                            timeout=techo_de_espera
                        )
                        timeouts_seguidos = 0

                    except asyncio.TimeoutError:
                        # Un timeout es un fallo de infraestructura: se reintenta el mismo turno
                        # sin gastar presupuesto y solo se abandona tras varios timeouts seguidos.
                        timeouts_seguidos += 1
                        bloque_pensar.finish()
                        if timeouts_seguidos >= MAX_TIMEOUTS_SEGUIDOS:
                            console.print(
                                f"[bold red]❌ El modelo no respondió en {timeouts_seguidos} intentos "
                                f"seguidos ({techo_de_espera:.0f}s cada uno). Abandonando la misión.[/bold red]"
                            )
                            last_action_result = (
                                f"❌ El modelo dejó de responder tras {timeouts_seguidos} intentos. "
                                f"La misión se interrumpió en el turno {turn}."
                            )
                            break
                        console.print(
                            f"[bold yellow]⚠️ El modelo tardó más de {techo_de_espera:.0f}s en el turno {turn}. "
                            f"Repitiendo el turno ({timeouts_seguidos}/{MAX_TIMEOUTS_SEGUIDOS}) sin gastar presupuesto...[/bold yellow]"
                        )
                        continue
                    except Exception as api_err:
                        console.print(f"[bold red]❌ Error al consultar al modelo en el turno {turn}: {api_err}[/bold red]")
                        last_action_result = f"❌ Error al consultar al modelo en el turno {turn}: {api_err}"
                        bloque_pensar.finish()
                        break

                reasoning = response.get("reasoning")
                uso_pensamiento = response.get("usage") or {}
                tokens_pensamiento = uso_pensamiento.get("completion_tokens") or uso_pensamiento.get("total_tokens")
                # Sin fragmentos previos, `finish` publica el razonamiento entero; sin nada, no
                # deja caja vacía.
                bloque_pensar.finish(seconds=response.get("time", 0.0), tokens=tokens_pensamiento,
                                     fallback_reasoning=reasoning or "")
                if reasoning:
                    clean_r = str(reasoning).replace("\n", " ").strip()
                    console.print(f"[bold blue]🧠 Pensamiento:[/bold blue] [italic dim]{clean_r}[/italic dim]")
                    if not is_fast_search and getattr(self.controller, 'current_thought_text', None) != reasoning:
                        await self.controller.show_thought(clean_r)

                    
                if not response["success"]:
                    console.print(f"[red]Error de modelo en navegación: {response.get('error')}[/red]")
                    last_action_result = f"❌ Error del modelo: {response.get('error')}"
                    break
                    
                tool_data = response.get("data") or {}
                if not response.get("is_tool") or not isinstance(tool_data, dict) or not tool_data.get("comando"):
                    search_sources = []
                    if response.get("reasoning"):
                        search_sources.append(response["reasoning"])
                    if response.get("raw"):
                        search_sources.append(response["raw"])
                    if isinstance(response.get("data"), str):
                        search_sources.append(response["data"])
                    if response.get("content"):
                        search_sources.append(response["content"])
                        
                    found_heal = False
                    for source in search_sources:
                        if not isinstance(source, str):
                            continue
                        # Intentar extraer bloques JSON con la clave 'comando', 'action' o 'command'
                        matches = re.findall(r'```(?:json)?\s*(\{.*?\})\s*```', source, re.DOTALL)
                        if not matches:
                            matches = re.findall(r'(\{.*?\})', source, re.DOTALL)
                            
                        for m in matches:
                            try:
                                parsed = json.loads(m)
                                if isinstance(parsed, dict):
                                    cmd = parsed.get("comando") or parsed.get("action") or parsed.get("command")
                                    if cmd:
                                        parsed["comando"] = cmd
                                        logger.info(f"✨ [Auto-Curación] Encontrado comando '{cmd}' en texto/pensamiento: "
                                                    f"{sin_claves(self.controller, cmd, parsed)}")
                                        tool_data = parsed
                                        response["data"] = parsed
                                        response["is_tool"] = True
                                        found_heal = True
                                        break
                            except Exception:
                                pass
                        if found_heal:
                            break

                if not response.get("is_tool"):
                    # En búsqueda rápida, si un turno anterior ya obtuvo datos reales, la misión
                    # se da por completada.
                    if is_fast_search and datos_reales_busqueda:
                        console.print("[bold green]✅ Búsqueda rápida completada: información obtenida con éxito.[/bold green]")
                        val_res = response.get("raw") or response.get("content") or "Búsqueda rápida finalizada con éxito."
                        if isinstance(response.get("data"), dict):
                            val_res = response["data"].get("value") or val_res
                        last_action_result = str(val_res)
                        break
                    else:
                        console.print("[yellow]Advertencia: El modelo no devolvió un tool call válido.[/yellow]")
                        last_action_result = "⚠️ El modelo no ejecutó ninguna herramienta (tool call)."
                        break
                latencia = response.get("time", 0.0)
                tokens = (response.get("usage") or {}).get("total_tokens", 0)
                total_tokens += tokens
                
                action_name = tool_data.get("comando", tool_data.get("action", "")).upper()
                target_id = str(tool_data.get("target", "")).strip().replace("#", "")
                tool_data["target"] = target_id
                pasos_completados = tool_data.get("pasos_completados", [])
                if isinstance(pasos_completados, (int, str)):
                    pasos_completados = [pasos_completados]
                chain = tool_data.get("chain", [])

                # El navegador rellena los formularios él mismo, en un turno, con su propio chain.

                step_updated_this_turn = False
                if master_plan_data and pasos_completados:
                    updated = False
                    for paso_num in pasos_completados:
                        try:
                            p_idx = int(paso_num) - 1
                            if 0 <= p_idx < len(master_plan_data):
                                if master_plan_data[p_idx]["estado"] != "COMPLETADO":
                                    master_plan_data[p_idx]["estado"] = "COMPLETADO"
                                    console.print(f"[bold green]✨ ¡Paso {paso_num} Completado por el Agente! (Reportado en pasos_completados)[/bold green]")
                                    updated = True
                                    
                                    step_val = tool_data.get("value") or tool_data.get("query") or last_action_result or "Paso completado por el agente"
                                    if not hasattr(self.memory, "step_results"):
                                        self.memory.step_results = {}
                                    self.memory.step_results[int(paso_num)] = step_val
                        except: pass
                    if updated:
                        step_updated_this_turn = True
                        for p in master_plan_data:
                            if p["estado"] == "ACTUAL" and p["paso"] in pasos_completados:
                                p["estado"] = "COMPLETADO"
                        has_actual = any(p["estado"] == "ACTUAL" for p in master_plan_data)
                        if not has_actual:
                            for p in master_plan_data:
                                if p["estado"] == "PENDIENTE":
                                    p["estado"] = "ACTUAL"
                                    break
                        self.planner.update_plan_md_file(master_plan_data, plan_filename, objetivo_estrategico, task, gui=getattr(self.controller, "gui", None))

                # Se acepta `todos` junto a la acción del turno; se guarda igual que TODO.
                # Si la lista es inválida, solo se registra en el log.
                if action_name != "TODO" and tool_data.get("todos"):
                    try:
                        resultado_lista = lista_de_pasos.write(tool_data["todos"])
                        if str(resultado_lista).startswith("[ERROR]"):
                            logger.warning(f"[Navegador] Lista de pasos no guardada: {resultado_lista}")
                    except Exception as e:
                        logger.warning(f"[Navegador] No se pudo guardar la lista de pasos: {e}")

                # CONSULTAR busca el dato en la conversación y la memoria antes de preguntar.
                # HUMAN_INTERVENTION: el usuario debe actuar (CAPTCHA, QR).
                if action_name == "TODO":
                    try:
                        last_action_result = lista_de_pasos.write(tool_data.get("todos") or [])
                    except Exception as e:
                        last_action_result = f"⚠️ No se pudo guardar la lista de pasos: {e}"

                    # Apuntar la lista no consume turno del presupuesto. Dos TODO seguidos sí
                    # cuentan, para no dar vueltas sin fin.
                    if ultima_accion == "TODO":
                        turn += 1
                    ultima_accion = "TODO"
                    continue

                ultima_accion = action_name

                if action_name in ("CONSULTAR", "HUMAN_INTERVENTION"):
                    pregunta = str(
                        tool_data.get("pregunta") or tool_data.get("value") or ""
                    ).strip() or "El agente necesita ayuda para continuar."

                    if action_name == "HUMAN_INTERVENTION":
                        console.print(f"[bold yellow]✋ Hace falta que intervengas: {pregunta}[/bold yellow]")
                        try:
                            from core.registry import action_registry
                            await action_registry.execute("SCREENSHOT", self.controller, {}, task)
                        except Exception:
                            pass

                    if resolver_consulta is not None:
                        from core.consulta import ACCION, DATO
                        last_action_result = await resolver_consulta(
                            pregunta,
                            tarea=task,
                            tipo=ACCION if action_name == "HUMAN_INTERVENTION" else DATO,
                        )
                    else:
                        console.print("[dim yellow]⚠️ No hay canal hacia el usuario; la misión continúa sin respuesta.[/dim yellow]")
                        last_action_result = (
                            f"⚠️ Preguntaste '{pregunta}' pero no hay nadie a quien preguntar "
                            f"en esta sesión. Sigue con lo que puedas hacer solo, y si el dato "
                            f"es imprescindible termina con DONE explicando qué faltó."
                        )

                    # La pregunta se registra en `turns_log` como cualquier otra acción; esta rama
                    # sale antes de donde se apuntan los turnos.
                    self.memory.turns_log.append({
                        "turno": turn,
                        "accion": action_name,
                        "target": None,
                        "value": pregunta,
                        "resultado_completo": last_action_result,
                        "paso_asociado": None,
                    })

                    turn += 1
                    continue

                # La lista de comandos vive junto al esquema del modelo: dos listas separadas
                # podrían discrepar y el esquema ofrecería comandos que el filtro rechaza.
                if is_fast_search and action_name not in FAST_SEARCH_COMMANDS:
                    last_action_result = f"❌ ERROR DE MODO: '{action_name}' no existe en Búsqueda Rápida. Disponibles: {', '.join(FAST_SEARCH_COMMANDS)}."
                    console.print(f"[bold red]{last_action_result}[/bold red]")
                    turn += 1
                    continue
                
                if not is_fast_search and action_name in ["WEB_SEARCH", "SCRAPE", "CRAWL", "MAP", "BATCH_SCRAPE"]:
                    last_action_result = f"❌ ERROR DE MODO: '{action_name}' no está disponible en Navegación Gráfica. Usa CLICK, TYPE o NAVIGATE sobre los elementos del DOM."
                    console.print(f"[bold red]{last_action_result}[/bold red]")
                    turn += 1
                    continue

                if action_name == "EXECUTE_WEB_ACTION":
                    last_action_result = "❌ Usa el nombre correcto del comando (ej: CLICK, TYPE, NAVIGATE, DONE). EXECUTE_WEB_ACTION no es un comando válido."
                    console.print(f"[yellow]{last_action_result}[/yellow]")
                    turn += 1
                    continue

                if action_name == "DOM_EXTRACT":
                    last_action_result = "⚠️ REDUNDANCIA: No necesitas pedir DOM_EXTRACT. El sistema ya te entregó el DOM actualizado al inicio de este turno. Realiza una acción real (CLICK, TYPE, etc.) sobre los IDs que ya ves."
                    console.print(f"[yellow]{last_action_result}[/yellow]")
                    turn += 1
                    continue

                if action_name == "WEB_SEARCH":
                    web_search_count += 1
                    if web_search_count > max_web_searches:
                        last_action_result = (
                            f"⛔ LÍMITE DE BÚSQUEDAS ALCANZADO ({max_web_searches} máximo).\n"
                            "Ya tienes suficiente información en los resultados anteriores. Usa DONE para finalizar la tarea."
                        )
                        console.print(f"[bold red]{last_action_result}[/bold red]")
                        turn += 1
                        continue
                val_param = tool_data.get("value") or tool_data.get("query") or ""

                # La firma incluye todos los datos de la acción: repetir lo que cambia la
                # página es legítimo; el atasco es repetirlo sobre una pantalla congelada.
                firma_accion = firma_de_la_accion(action_name, tool_data)
                pagina_congelada = (
                    (not is_fast_search)
                    and (old_hash == new_hash)
                    and action_name != "DONE"
                )

                if firma_accion == getattr(self, "_ultima_firma", None) and pagina_congelada:
                    self._repeticiones = getattr(self, "_repeticiones", 0) + 1
                else:
                    self._repeticiones = 0
                self._ultima_firma = firma_accion

                if self._repeticiones >= REPETICIONES_PARA_ABANDONAR:
                    console.print(
                        f"[bold red]⛔ '{action_name}' repetido {self._repeticiones + 1} veces contra una pantalla "
                        f"que no se mueve. Abandonando la misión.[/bold red]"
                    )
                    last_action_result = (
                        f"⛔ Misión interrumpida: el agente repitió '{action_name}' "
                        f"{self._repeticiones + 1} veces sin que la página cambiara."
                    )
                    break

                if self._repeticiones >= 1:
                    objetivo = f"el ID {target_id}" if target_id and target_id != "None" else f"'{val_param[:60]}'"
                    last_action_result = (
                        f"🛑 BLOQUEO DE BUCLE: acabas de pedir '{action_name}' sobre {objetivo} y la página "
                        f"no ha cambiado nada respecto al intento anterior. Repetirlo otra vez tampoco va a cambiarla.\n"
                        f"Cambia de estrategia: prueba otro ID, usa SEARCH para localizar una alternativa, "
                        f"REFRESH si crees que la página se quedó colgada, o DONE si en realidad el objetivo ya está cumplido."
                    )
                    console.print(f"[bold red]{last_action_result}[/bold red]")
                    turn += 1
                    continue

                # Muestra la decisión. La consola termina en atlas.log, así que no
                # debe llevar claves (ver `sin_claves` en core/registry.py).
                _a_la_vista = sin_claves(self.controller, action_name, tool_data)
                val_display = _a_la_vista.get("value") or _a_la_vista.get("query") or ""
                if is_fast_search:
                    if action_name == "DONE":
                        console.print(f"[bold cyan]🤖 [Turno {turn}/{max_turns}] Acción: [bold green]{action_name}[/bold green] ->[/bold cyan]\n{val_display}")
                    elif action_name in ("WEB_SEARCH", "SCRAPE", "CRAWL", "MAP", "BATCH_SCRAPE"):
                        # Muestra qué busca y por qué. A partir del segundo turno la búsqueda se
                        # decide sola; sin el motivo no se ve qué le falta a la anterior.
                        _consulta = tool_data.get("query") or tool_data.get("value") or ""
                        _motivo = tool_data.get("resultado_esperado") or ""
                        if turn > 1 and _consulta:
                            console.print(
                                f"[bold cyan]🔁 [Turno {turn}/{max_turns}] Busca otra vez:[/bold cyan] "
                                f"[white]{_consulta[:90]}[/white]"
                                + (f"\n   [dim]porque le falta: {_motivo[:110]}[/dim]" if _motivo else "")
                            )
                    else:
                        val_preview = val_display
                        if len(val_preview) > 120:
                            val_preview = val_preview.replace('\n', ' ')[:120] + "..."
                        console.print(f"[bold cyan]🤖 [Turno {turn}/{max_turns}] Acción: [bold green]{action_name}[/bold green]" + (f" -> [white]{val_preview}[/white]" if val_preview else ""))
                else:
                    # Tabla de decisión
                    table = Table(title="Decisión del Agente Autónomo", style="cyan")
                    table.add_column("Métrica", justify="right", style="magenta")
                    table.add_column("Detalle", style="white")
                    table.add_row("Acción", f"[bold]{action_name}[/bold]")
                    if target_id and target_id != "None": table.add_row("Target ID", target_id)
                    
                    if val_display:
                        table.add_row("Valor/Input", val_display)
                    
                    if has_plan:
                        active_step = next((p for p in master_plan_data if p["estado"] == "ACTUAL"), None)
                        if active_step:
                            table.add_row("Paso", f"Paso {active_step['paso']}: {active_step['descripcion']}")
                        else:
                            table.add_row("Paso", "Sin paso activo")
                        
                        table.add_row("Estado", "En progreso")
                    else:
                        table.add_row("Estado", "Acción directa")
                        
                    # Resultado esperado que el modelo declaró para la acción.
                    # Se muestra para contrastarlo con lo que ocurre en el turno siguiente.
                    _esperado = tool_data.get("resultado_esperado")
                    if _esperado:
                        table.add_row("Espera que", str(_esperado))

                    table.add_row("Latencia IA", f"{latencia:.2f}s")
                    table.add_row("Tokens", f"{tokens:,}")
                    console.print(table)
                
                # El registro se hace al final para capturar el resultado real.
                if action_name == "DONE":
                    has_pending_steps = False
                    if master_plan_data:
                        if not step_updated_this_turn:
                            curr_active = next((p for p in master_plan_data if p["estado"] == "ACTUAL"), None)
                            if curr_active:
                                curr_active["estado"] = "COMPLETADO"
                                console.print(f"[bold green]✨ ¡Paso {curr_active['paso']} Auto-Completado por llamada a DONE![/bold green]")
                                
                                self.planner.update_plan_md_file(master_plan_data, plan_filename, objetivo_estrategico, task, gui=getattr(self.controller, "gui", None))
                                step_val = tool_data.get("value") or tool_data.get("query") or last_action_result or "Paso completado por llamada a DONE"
                                if not hasattr(self.memory, "step_results"):
                                    self.memory.step_results = {}
                                self.memory.step_results[curr_active["paso"]] = step_val

                                next_pending = next((p for p in master_plan_data if p["estado"] == "PENDIENTE"), None)
                                if next_pending:
                                    next_pending["estado"] = "ACTUAL"
                                    console.print(f"[bold blue]📍 Siguiente Paso Activo: Paso {next_pending['paso']}: {next_pending['descripcion']}[/bold blue]")
                                self.planner.update_plan_md_file(master_plan_data, plan_filename, objetivo_estrategico, task, gui=getattr(self.controller, "gui", None))
                        
                        has_pending_steps = any(p["estado"] != "COMPLETADO" for p in master_plan_data)
                    
                    if has_pending_steps:
                        next_step = next((p for p in master_plan_data if p["estado"] == "ACTUAL"), None)
                        if not next_step:
                            next_step = next((p for p in master_plan_data if p["estado"] == "PENDIENTE"), None)
                            if next_step:
                                next_step["estado"] = "ACTUAL"
                                self.planner.update_plan_md_file(master_plan_data, plan_filename, objetivo_estrategico, task, gui=getattr(self.controller, "gui", None))
                        next_step_desc = f"Paso {next_step['paso']}: {next_step['descripcion']}" if next_step else "el siguiente paso"
                        last_action_result = (
                            f"✅ PASO COMPLETADO CON ÉXITO: Los datos de tu búsqueda/acción en el paso anterior fueron registrados en el sistema.\n"
                            f"Tu siguiente paso activo es: \"{next_step_desc}\".\n"
                            f"🚨 INSTRUCCIÓN CRÍTICA DE TRANSICIÓN: Antes de realizar cualquier acción para este nuevo paso, haz un breve razonamiento en tus pensamientos (thinking) sobre lo que ya obtuviste en el paso anterior para evitar redundancias, y define tu estrategia exacta para este nuevo paso. No repitas consultas de búsqueda ni scrapes que ya se realizaron con éxito."
                        )
                        console.print(f"[bold green]✨ Deslizando memoria y cambiando a Paso Activo y continuando loop...[/bold green]")
                        
                        self._perform_step_transition_wipe(navigator)
                        consecutive_failures = 0

                        turn += 1
                        continue

                    # DONE sin `value` se rechaza: sin resultado declarado no es un final.
                    resultado_declarado = str(tool_data.get("value") or "").strip()
                    if not resultado_declarado:
                        console.print("[bold red]🚨 DONE sin resultado. Devuelto al agente.[/bold red]")
                        last_action_result = (
                            "🚨 DONE RECHAZADO: llamaste a DONE sin rellenar 'value', así que no has "
                            "entregado nada.\n"
                            "Si la misión está cumplida, vuelve a llamar a DONE poniendo en 'value' el "
                            "resultado concreto: el dato pedido, o qué confirma que la acción se hizo "
                            "(qué muestra la pantalla, en qué URL acabaste).\n"
                            "Si al escribirlo ves que aún no tienes ese resultado, entonces la misión no "
                            "está cumplida: sigue actuando."
                        )
                        turn += 1
                        continue

                    # Auditoría final, solo en navegación gráfica: recibe las acciones registradas
                    # y la posición final, no listas de comandos ni palabras clave.
                    if not is_fast_search:
                        console.print("[bold purple]🛡️ [Auditoría] Comprobando que el resultado responde a lo pedido...[/bold purple]")

                        try:
                            titulo_final = ""
                            if self.controller.page and not self.controller.page.is_closed():
                                try:
                                    titulo_final = await self.controller.page.title()
                                except Exception:
                                    pass

                            recorrido = [
                                {
                                    "turno": t["turno"],
                                    "comando": t["accion"],
                                    "objetivo": t.get("target") or t.get("value"),
                                    "resultado": str(t["resultado_completo"])[:500],
                                }
                                for t in self.memory.turns_log
                            ]

                            # DONE no cambia la página: `dom_text` sigue siendo la pantalla final.
                            # Al auditor van la cabecera, las líneas con estado y la cola.
                            dom_para_auditor = ""
                            if dom_text:
                                _lineas = str(dom_text).splitlines()
                                _marcas = ("Reproduciendo", "Pausado", "YA ESCRITO", "VACÍO", "Marcado", "Seleccionado", "OBLIGATORIO")
                                _estado = [l for l in _lineas if any(m in l for m in _marcas)]
                                _cab = "\n".join(_lineas[:25])
                                _cola = "\n".join(_lineas[-15:]) if len(_lineas) > 40 else ""
                                dom_para_auditor = (
                                    _cab
                                    + ("\n[... lineas con estado ...]\n" + "\n".join(_estado[:40]) if _estado else "")
                                    + ("\n[...]\n" + _cola if _cola else "")
                                )[:3000]

                            messages = [
                                PromptManager.get_quality_gate_prompt(),
                                PromptManager.build_quality_gate_user_prompt(
                                    task=task,
                                    resultado_final=resultado_declarado,
                                    datos_cosechados=json.dumps(recorrido, ensure_ascii=False),
                                    url_final=self.controller.page.url if (self.controller.page and not self.controller.page.is_closed()) else "Desconocida",
                                    titulo_final=titulo_final,
                                    dom_actual=dom_para_auditor,
                                )
                            ]

                            val_res = await self.api.chat_completion(
                                messages,
                                parse_json=True,
                                temperature=0.1,
                                # Sin `disable_thinking`: el razonamiento lo decide la
                                # configuración de navegación. Para más razonamiento, se sube en
                                # los ajustes.
                                agent_source="navigate",
                            )

                            if val_res["success"]:
                                val_data = val_res["data"]
                                if isinstance(val_data, dict):
                                    aprobado = val_data.get("aprobado", True)
                                    detalles = val_data.get("detalles", "")
                                else:
                                    aprobado = True
                                    detalles = str(val_data)
                            else:
                                aprobado = True  # Fallback seguro en caso de error de API
                                detalles = "Error de API al auditar. Se acepta por defecto."

                        except Exception as e:
                            logger.error(f"Error auditando el resultado final: {e}")
                            aprobado = True
                            detalles = f"Excepción al auditar: {e}. Se acepta por defecto."

                        if not aprobado:
                            rechazos_del_auditor += 1
                            # Se guarda la entrega rechazada: si la misión se agota, es mejor
                            # respuesta que el texto del rechazo, que es interno.
                            entrega_rechazada = resultado_declarado
                            reparo_del_auditor = detalles

                            # Un recorrido vacío no es un desacuerdo: si no se ejecutó ninguna
                            # acción, el tope de rechazos no basta para aceptar la entrega.
                            hizo_algo = bool(getattr(self.memory, "turns_log", None))

                            if rechazos_del_auditor >= MAX_RECHAZOS_DEL_AUDITOR and not hizo_algo:
                                console.print(
                                    "[bold red]⛔ [Auditoría] El agente dice haber terminado "
                                    "pero no ejecutó ni una acción. No se acepta.[/bold red]"
                                )
                                last_action_result = (
                                    f"⛔ Misión no cumplida: se declaró terminada sin haber "
                                    f"ejecutado ninguna acción en el navegador. Lo que se pedía "
                                    f"({task}) no llegó a hacerse."
                                )
                                break

                            if rechazos_del_auditor >= MAX_RECHAZOS_DEL_AUDITOR:
                                # Al llegar al tope se acepta la última entrega, porque solo quien
                                # navegó vio la página; se indica que hubo reparo.
                                console.print(
                                    f"[bold yellow]⚖️ [Auditoría] Segundo rechazo seguido "
                                    f"({rechazos_del_auditor}/{MAX_RECHAZOS_DEL_AUDITOR}). "
                                    f"Se acepta lo que entregó el agente para no bloquear la "
                                    f"misión.[/bold yellow]"
                                )
                            else:
                                console.print(
                                    f"[bold red]🚨 [Auditoría] Resultado rechazado "
                                    f"({rechazos_del_auditor}/{MAX_RECHAZOS_DEL_AUDITOR}): "
                                    f"{detalles}[/bold red]"
                                )
                                last_action_result = (
                                    f"🚨 RESULTADO RECHAZADO: lo que entregaste está incompleto o es insuficiente.\n"
                                    f"Detalles del auditor: {detalles}\n"
                                    f"⚠️ INSTRUCCIÓN: si el reparo es justo, sigue navegando hasta tener el dato "
                                    f"completo. Si ya lo tenías y el reparo se equivoca, vuelve a llamar a DONE "
                                    f"con el mismo resultado y explica en 'value' de dónde sale."
                                )
                                # El DONE rechazado se registra en turns_log, para que la siguiente
                                # revisión del auditor conozca el reparo anterior.
                                try:
                                    self.memory.turns_log.append({
                                        "turno": turn, "accion": "DONE (rechazado)", "target": None,
                                        "value": resultado_declarado,
                                        "resultado_completo": f"El auditor lo rechazó: {detalles}",
                                        "paso_asociado": None,
                                    })
                                except Exception:
                                    pass
                                turn += 1
                                continue
                        else:
                            console.print("[bold green]✅ [Auditoría] Resultado aprobado.[/bold green]")
                    
                    console.print("[bold green]✅ El agente ha marcado la tarea web como COMPLETADA.[/bold green]")
                    self.memory.session_summary_log.append({
                        "turno": turn,
                        "accion": action_name,
                        "valor": resultado_declarado,
                        "resultado": "COMPLETADO"
                    })
                    # Nunca se usa como respuesta el resultado técnico del turno anterior.
                    last_action_result = resultado_declarado
                    break

                if action_name in ("NAVIGATE", "OPEN_TAB", "SWITCH_TAB", "CLOSE_TAB"):
                    usa_navegador = True

                # Qué buscar lo decide el plan; aquí se ejecuta.
                if action_name == "WEB_SEARCH":
                    query_val = self._strip_parallel_tag(
                        tool_data.get("value") or tool_data.get("query") or ""
                    )
                    tool_data["value"] = query_val
                    tool_data["query"] = query_val
                    last_action_result = await self.executor.execute(action_name, tool_data, task, chain)
                else:
                    if is_fast_search:
                        console.print(f"[cyan]⚡ Ejecutando {action_name}...[/cyan]")
                    else:
                        console.print(f"[yellow]⚡ Ejecutando {action_name} en Playwright...[/yellow]")
                    last_action_result = await self.executor.execute(action_name, tool_data, task, chain)
                        
                    pausa = self._pausa_tras_clic(action_name, last_action_result)
                    if pausa:
                        await asyncio.sleep(pausa)

                if last_action_result and isinstance(last_action_result, str):
                    last_action_result = self.compactor.truncate_tool_output(
                        last_action_result,
                        workspace_dir=getattr(self.controller, "workspace_dir", None)
                    )

                    # Guarda íntegro el resultado de las acciones que recogen datos, para que
                    # llegue entero a la respuesta final (ver `datos_reales_busqueda`).
                    if action_name in ("WEB_SEARCH", "SCRAPE", "CRAWL", "MAP", "BATCH_SCRAPE"):
                        if not es_fallo(last_action_result):
                            datos_reales_busqueda.append(last_action_result)

                try:
                    from core.tool_call_view import emit_web_action
                    _resultado_str = str(last_action_result or "")
                    _fallo = es_fallo(_resultado_str)
                    emit_web_action(
                        getattr(self.controller, "gui", None),
                        action_name,
                        sin_claves(self.controller, action_name, tool_data),
                        result=_resultado_str,
                        failed=_fallo,
                    )
                except Exception:
                    pass

                # Solo con Plan Maestro, que acumula hechos para el reporte y el auditor.
                # Se omite en búsquedas sueltas y en WEB_SEARCH paralelo.
                _hechos_extraidos = None
                if is_fast_search and master_plan_data and action_name in ["WEB_SEARCH", "SCRAPE", "BATCH_SCRAPE"] and last_action_result and not es_fallo(last_action_result):
                    query_or_url = tool_data.get("value") or tool_data.get("query") or ""
                    console.print("[dim purple]📝 Extrayendo hechos relevantes...[/dim purple]")
                    hechos = await self.fact_extractor.extraer_hechos_rapido(query_or_url, last_action_result)
                    if hechos:
                        if not hasattr(self.memory, "fast_search_results"):
                            self.memory.fast_search_results = []
                        self.memory.fast_search_results.append(f"- **[{action_name}] {query_or_url}**:\n  {hechos}")
                        console.print(f"[dim purple]📌 Hecho registrado:[/dim purple]\n  {hechos}")
                        _hechos_extraidos = hechos

                if is_fast_search and master_plan_data and action_name != "DONE" and last_action_result and not es_fallo(last_action_result):
                    curr_active = next((p for p in master_plan_data if p["estado"] == "ACTUAL"), None)
                    if curr_active:
                        console.print(f"[dim purple]🛡️ [Progreso] Auditando progreso del plan...[/dim purple]")
                        # Audita con los hechos extraídos si los hay, por ser más limpios; si no,
                        # con el resultado crudo.
                        audit_input = _hechos_extraidos if _hechos_extraidos else last_action_result
                        audit_res = await self.planner.auditar_progreso_paso(master_plan_data, audit_input, self.memory, self.api)
                        
                        if audit_res.get("completado"):
                            paso_num = audit_res.get("paso_num") or curr_active["paso"]
                            
                            for p in master_plan_data:
                                if p["paso"] <= paso_num:
                                    if p["estado"] != "COMPLETADO":
                                        p["estado"] = "COMPLETADO"
                                        console.print(f"[bold green]✨ ¡Paso {p['paso']} Completado/Bypasado por el Sistema! (Auditoría exitosa)[/bold green]")
                                        
                                        step_val = audit_res.get("dato_encontrado") or last_action_result
                                        if not hasattr(self.memory, "step_results"):
                                            self.memory.step_results = {}
                                        self.memory.step_results[p["paso"]] = step_val

                            # Sin pasos restantes termina con respuesta final; no da por hechos los
                            # pendientes por lo que diga el agente
                            # (`auto_complete_synthesis_steps`).
                            completed_all, auto_res = await self.planner.auto_complete_synthesis_steps(
                                master_plan_data, plan_filename, objetivo_estrategico, last_action_result, task, self.memory, self.api
                            )
                            if completed_all:
                                last_action_result = auto_res
                                break
                            
                            next_pending = next((p for p in master_plan_data if p["estado"] == "PENDIENTE"), None)
                            if next_pending:
                                next_pending["estado"] = "ACTUAL"
                                console.print(f"[bold blue]📍 Siguiente Paso Activo: Paso {next_pending['paso']}: {next_pending['descripcion']}[/bold blue]")
                                last_action_result = (
                                    f"✅ PASO COMPLETADO CON ÉXITO (Validado por el Sistema):\n"
                                    f"El dato registrado fue: \"{step_val}\".\n"
                                    f"Tu siguiente paso activo es: \"Paso {next_pending['paso']}: {next_pending['descripcion']}\".\n"
                                    f"🚨 INSTRUCCIÓN: Ejecuta tu siguiente acción de búsqueda/extracción para este nuevo paso."
                                )
                            else:
                                last_action_result = (
                                    f"✅ TODO EL PLAN HA SIDO COMPLETADO (Validado por el Sistema).\n"
                                    f"Dato final registrado: \"{step_val}\".\n"
                                    f"Usa el comando DONE de inmediato para entregar la respuesta final consolidada."
                                )
                            
                            self.planner.update_plan_md_file(master_plan_data, plan_filename, objetivo_estrategico, task, gui=getattr(self.controller, "gui", None))
                            self._perform_step_transition_wipe()
                            consecutive_failures = 0
                            
                        elif audit_res.get("error_detectado"):
                            err_feedback = audit_res.get("error_detectado")
                            console.print(f"[bold red]⚠️ Auditoría de Paso detectó anomalía/error: {err_feedback}[/bold red]")

                is_failed = False
                if es_fallo(last_action_result):
                    # Los errores de comando desconocido, redundancia o sistema no cuentan como
                    # fallo de navegación.
                    is_system_error = any(x in last_action_result for x in [
                        "desconocido o no implementado",
                        "Usa el nombre correcto del comando",
                        "REDUNDANCIA",
                        "ERROR DE MODO",
                        "Usa el comando correcto"
                    ])
                    if not is_system_error:
                        is_failed = True

                if is_failed:
                    consecutive_failures += 1
                    console.print(f"[bold yellow]⚠️ Acción fallida. Fallos seguidos: {consecutive_failures}[/bold yellow]")
                else:
                    consecutive_failures = 0

                # El orquestador no corrige el destino de las URLs: lo decide el agente.


                if self.controller.page:
                    had_browser_started = True
                    
                # Sin vuelta atrás automática: BACK lo decide el agente y el detector de bucles
                # corta las repeticiones.
                if usa_navegador and self.controller.page and not self.controller.page.is_closed() and action_name not in ["WAIT", "SCREENSHOT", "DONE", "WEB_SEARCH"]:
                    url_de_la_mision = self.controller.page.url

                # El agente decide cuándo termina; no hay auto-finalización tras cada acción.
                pass
                
                # Las alertas pertenecen a la página: sin navegador propio serían de otra misión.
                if usa_navegador and hasattr(self.controller, 'dialog_log') and self.controller.dialog_log:
                    dialogs_str = "\n".join([f"⚠️ SISTEMA: {d}" for d in self.controller.dialog_log])
                    last_action_result = f"{last_action_result}\n\n{dialogs_str}\n(Alerta aceptada automáticamente)."
                    self.controller.dialog_log.clear()

                # Registro final del turno.
                self.memory.session_summary_log.append({
                    "turno": turn,
                    "accion": action_name,
                    "target": target_id if target_id and target_id != "None" else None,
                    "valor": tool_data.get('value') if tool_data.get('value') else None,
                    "resultado": str(last_action_result)[:100]
                })

                active_step_num = current_active_step["paso"] if (master_plan_data and current_active_step) else None

                self.memory.turns_log.append({
                    "turno": turn,
                    "accion": action_name,
                    "target": target_id,
                    "value": tool_data.get("value") or tool_data.get("query"),
                    "resultado_completo": last_action_result,
                    "paso_asociado": active_step_num
                })
                
                if is_fast_search:
                    if last_action_result:
                        from browser.search.search_module import vistazo_datos, fuentes_leidas
                        vistazo = vistazo_datos(str(last_action_result))
                        if vistazo:
                            _de_donde = ", ".join(fuentes_leidas(str(last_action_result))) or "la web"
                            console.print(Panel(
                                vistazo,
                                title=f"[bold]📄 Lo que trajo[/bold] [dim]· {_de_donde}[/dim]",
                                title_align="left", border_style="dim cyan", padding=(0, 1),
                            ))
                else:
                    console.print(f"[dim]Resultado Ejecución:[/dim] {last_action_result}")
                last_action_result = await self.executor.handle_human_intervention(last_action_result, task)
                
                last_action_name_str = action_name
                last_target_str = target_id
                
                # Solo en búsqueda rápida, tras dos fallos seguidos; el consejo se añade al
                # fallo del turno. FINALIZA y ABANDONA siguen cortando la misión.
                if is_fast_search and consecutive_failures >= 2:
                    console.print(f"[bold yellow]🧠 [Razonador] {consecutive_failures} fallos seguidos. Pidiendo orientación...[/bold yellow]")
                    try:
                        modo_ctx = "BÚSQUEDA RÁPIDA (sin navegador). Comandos disponibles: WEB_SEARCH, SCRAPE, CRAWL, MAP, BATCH_SCRAPE, DONE."

                        razonador_prompt = [
                            {"role": "system", "content": (
                                "Eres un sistema de diagnóstico y recuperación para un agente web autónomo. "
                                "El agente está atascado y necesita orientación clara y concisa. "
                                "Tu respuesta debe ser directa, no más de 3 líneas, y debe indicar exactamente qué hacer a continuación.\n\n"
                                "Si la información ya está disponible en los resultados anteriores: di 'FINALIZA: usa DONE con el resumen de: [resumen breve]'\n"
                                "Si hay un error técnico repetido: di 'CAMBIA ESTRATEGIA: [acción alternativa concreta]'\n"
                                "Si el objetivo es inalcanzable: di 'ABANDONA: usa DONE indicando que no fue posible obtener la información porque [motivo]'"
                            )},
                            {"role": "user", "content": (
                                f"TAREA ORIGINAL: {task}\n\n"
                                f"MODO ACTIVO: {modo_ctx}\n\n"
                                f"ÚLTIMO RESULTADO (fallido): {str(last_action_result)[:1500]}\n\n"
                                f"ACCIÓN QUE FALLÓ: {action_name} (target: {target_id or 'N/A'}, value: {val_param[:100] if val_param else 'N/A'})\n\n"
                                f"¿Qué debe hacer el agente ahora?"
                            )}
                        ]
                        razon_res = await self.api.chat_completion(razonador_prompt, parse_json=False, temperature=0.2, disable_thinking=True, agent_source="navigate")
                        if razon_res["success"] and razon_res.get("data"):
                            orientacion = str(razon_res["data"]).strip()
                            console.print(f"[bold cyan]💡 [Razonador] {orientacion}[/bold cyan]")

                            salida = leer_orientacion(orientacion)
                            if salida == "finaliza":
                                last_action_result = (
                                    f"🧠 [Recuperación] La información disponible se considera suficiente.\n"
                                    f"Orientación: {orientacion}\n\n"
                                    f"Contenido previo disponible:\n{str(last_action_result)[:2000]}"
                                )
                                break
                            if salida == "abandona":
                                # Objetivo inalcanzable: la misión termina como con FINALIZA, pero
                                # no se entrega como cumplida; solo sube el motivo.
                                console.print(
                                    "[bold red]⛔ [Razonador] Objetivo declarado inalcanzable. "
                                    "Se abandona la misión.[/bold red]"
                                )
                                last_action_result = (
                                    f"⛔ Misión no cumplida: el objetivo se declaró inalcanzable tras "
                                    f"{consecutive_failures} fallos seguidos.\n"
                                    f"Motivo: {orientacion}"
                                )
                                break
                            last_action_result = (
                                f"{last_action_result}\n\n"
                                f"🧠 [Anti-estancamiento] {consecutive_failures} fallos seguidos.\n"
                                f"⚡ Orientación: {orientacion}"
                            )
                            consecutive_failures = 0  # Dar oportunidad al agente de corregirse
                    except Exception as razon_err:
                        console.print(f"[dim yellow]⚠️ [Razonador Universal] Error: {razon_err}[/dim yellow]")

                # Compactación por contexto.
                limit_ctx = self.compactor.get_model_limit(self.api.model)
                should_compact = False
                reason_comp = ""
                # Compacta solo por contexto: al 97 % del modelo del rol (ver
                # `umbral_compactacion`).
                if self.compactor.is_context_overflow(tokens, limit_ctx):
                    should_compact = True
                    reason_comp = "contexto al 97 % del modelo de navegación"
                    
                # Compacta `history_str` (la bitácora del modelo) y sustituye en `turns_log`
                # los turnos resumidos; `datos_reales_busqueda` no se compacta.
                if should_compact and is_fast_search and self.memory.history_str and turnos_en_el_historial:
                    console.print(f"[dim purple]🔄 Compactando historial por: {reason_comp}...[/dim purple]")
                    resumen_turnos = await self.compactor.compact_plain_text_history(
                        self.memory.history_str, api_override=self.api, context_type="WEB_MISSION"
                    )
                    if resumen_turnos and resumen_turnos != self.memory.history_str:
                        resumidos = {id(t) for t in turnos_en_el_historial}
                        sitio = next((i for i, t in enumerate(self.memory.turns_log) if id(t) in resumidos), None)
                        if sitio is not None:
                            primero = turnos_en_el_historial[0]
                            desde = str(primero["turno"]).split("-")[0]
                            hasta = str(turnos_en_el_historial[-1]["turno"]).split("-")[-1]
                            quedan = [t for t in self.memory.turns_log if id(t) not in resumidos]
                            quedan.insert(sitio, {
                                "turno": desde if desde == hasta else f"{desde}-{hasta}",
                                "accion": "RESUMEN",
                                "target": None,
                                "value": None,
                                "resultado_completo": resumen_turnos,
                                "paso_asociado": primero.get("paso_asociado"),
                            })
                            self.memory.turns_log[:] = quedan
                
                turn += 1
        except Exception as e:
            import traceback
            console.print(f"[bold red]❌ Error crítico en run_navigation_mode: {e}[/bold red]")
            logger.error(f"Error en run_navigation_mode:\n{traceback.format_exc()}")
            last_action_result = f"❌ Error interno durante la navegación: {e}"

        # Si se acaban los turnos con un rechazo del auditor pendiente, se entrega lo último que
        # formuló el agente, no el texto del rechazo.
        if entrega_rechazada and str(last_action_result).startswith("🚨 RESULTADO RECHAZADO"):
            console.print(
                "[bold yellow]⚖️ Se acabaron los turnos con un reparo del auditor pendiente. "
                "Se entrega lo último que el agente llegó a formular.[/bold yellow]"
            )
            logger.warning(f"Entrega recuperada tras rechazo del auditor: {reparo_del_auditor}")
            last_action_result = entrega_rechazada

        return await self._finalize_mission(task, last_action_result, start_time, turn, max_turns, total_tokens, print_response=print_response, datos_reales=datos_reales_busqueda, is_fast_search=is_fast_search, url_de_la_mision=url_de_la_mision, usa_navegador=usa_navegador)

    async def _finalize_mission(self, task, last_action_result, start_time, turn, max_turns, total_tokens, print_response=True, datos_reales=None, is_fast_search=False, url_de_la_mision="", usa_navegador=True):
        """Sintetiza los resultados de la misión y actualiza la memoria a largo plazo.

        Lo que sale de la misión pasa por `limpiar_andamiaje` antes de llegar al
        conversacional.
        """
        from browser.search.search_module import limpiar_andamiaje

        try:
            gui = getattr(self.api, "gui", None)
            if gui and hasattr(gui, "update_navigate_context_signal"):
                gui.update_navigate_context_signal.emit(0, 0)
        except Exception:
            pass
        # Apaga el HUD solo si la misión usó el navegador (`usa_navegador`).
        # En una búsqueda por API el HUD puede ser de una misión gráfica en marcha.
        if usa_navegador:
            await self.controller.set_hud_active(False)
            await self.controller.clear_thought()
        total_time = time.time() - start_time
        stat_panel = Panel(
            f"⏳ [bold]Tiempo Total:[/bold] {total_time:.2f} segundos\n"
            f"🔄 [bold]Turnos Usados:[/bold] {turn if turn <= max_turns else max_turns}/{max_turns}\n"
            f"🪙 [bold]Tokens Totales (Sesión Web):[/bold] {total_tokens:,}",
            title="[bold magenta]📊 Estadísticas de la Misión[/bold magenta]",
            border_style="magenta",
            expand=False
        )
        console.print(stat_panel)
        
        curr_url = "Desconocida"
        if usa_navegador and self.controller.page and not self.controller.page.is_closed():
            try: curr_url = self.controller.page.url
            except: pass
        elif url_de_la_mision:
            # Sin URL actual, se usa la última que vio esta misión, no la de otra búsqueda.
            curr_url = url_de_la_mision
            
        if curr_url == "Desconocida" and hasattr(self.controller, "search") and self.controller.search:
            if hasattr(self.controller.search, "last_url") and self.controller.search.last_url:
                curr_url = self.controller.search.last_url
                
        # Resumen determinista, sin llamadas al modelo.
        # Usa `session_summary_log`, que contiene todos los pasos.
        steps_lines = []
        for item in self.memory.session_summary_log:
            t      = item.get("turno", "?")
            cmd    = item.get("accion", "?")
            target = item.get("target") or "—"
            # Traza por turno; los datos completos van en DATOS OBTENIDOS. Se recorta sin
            # puntos suspensivos: el agente los leería como texto truncado.
            res_val = limpiar_andamiaje(str(item.get("resultado", "Pendiente"))).replace("\n", " ").strip()
            if len(res_val) > 120:
                res_val = res_val[:120]
            steps_lines.append(f"- Turno {t}: {cmd} → {target} → {res_val}")
        steps_str = "\n".join(steps_lines) if steps_lines else "- Sin pasos registrados."

        last_action_result = limpiar_andamiaje(str(last_action_result)) if last_action_result else ""
        result_summary = last_action_result or "Sin resultado."

        # Solo en navegación gráfica: la búsqueda por API no abre ningún navegador.
        if self._motivo_navegacion is not None:
            result_summary = f"{self._linea_de_entorno()}\n{result_summary}"

        if getattr(self.controller, "grabar_reunion", False):
            info_archivos = []
            if getattr(self.controller, "ruta_transcripcion", None) and os.path.isfile(self.controller.ruta_transcripcion):
                info_archivos.append(f"📄 **Transcripción en vivo:** `{self.controller.ruta_transcripcion}`")
            if getattr(self.controller, "ruta_video_grabado", None) and os.path.isfile(self.controller.ruta_video_grabado):
                info_archivos.append(f"🎬 **Video grabado:** `{self.controller.ruta_video_grabado}`")
            if info_archivos:
                result_summary += "\n\n" + "\n".join(info_archivos)

        if hasattr(self.memory, "step_results") and self.memory.step_results:
            step_details = []
            for p_num, p_val in sorted(self.memory.step_results.items()):
                step_details.append(f"- **Paso {p_num}**: {p_val}")
            if step_details:
                result_summary += "\n\n📊 **DATOS CONSOLIDADOS POR PASO:**\n" + "\n".join(step_details)

        # Datos crudos íntegros. Si la entrega lleva MARCA_ENTREGA, aquí solo se citan
        # las fuentes; si no, va el contenido crudo entero.
        bloque_datos = ""
        if datos_reales:
            from browser.search.search_module import MARCA_ENTREGA, solo_fuentes
            # Con la marca de `prompts/api/fast_search.md` bastan las fuentes; sin ella, el crudo.
            # Mira la marca, no el largo: un texto largo puede estar vacío.
            entrega_vacia = MARCA_ENTREGA not in result_summary
            limpios = [limpiar_andamiaje(x) for x in datos_reales]
            if not entrega_vacia:
                limpios = [solo_fuentes(d) for d in limpios]
            limpios = [d for d in limpios if d and d not in result_summary]
            if limpios:
                encabezado = (
                    "\n📊 **DATOS OBTENIDOS EN LA BÚSQUEDA** — son los hechos verificados: "
                    "no inventes ni cambies ninguno. Pero esto es tu materia prima, **no tu "
                    "respuesta**: redáctalo con tu voz y nunca pegues este bloque tal cual.\n"
                    if entrega_vacia else
                    "\n🌐 **DE DÓNDE SALIERON ESTOS DATOS** (por si necesitas citar la fuente; "
                    "los datos en sí ya están arriba):\n"
                )
                bloque_datos = encabezado + "\n\n".join(limpios) + "\n"

        clean_title = task[:65] + "..." if len(task) > 65 else task
        resumen_final = (
            f"📁 MEMORIA DE NAVEGACIÓN WEB: {clean_title}\n"
            f"{'─' * 60}\n"
            f"🎯 **OBJETIVO:** {task}\n"
            f"✅ **RESULTADO FINAL:**\n"
            f" - {result_summary}\n"
            f" - **URL Final:** {curr_url}\n"
            f"{bloque_datos}"
            f"👣 **HISTORIAL TÉCNICO (Pasos por Turno):**\n"
            f"{steps_str}"
        )

        # Se guarda para la siguiente navegación gráfica: es su historial de turno 1 (ver
        # `_historial_de_la_mision_anterior`).
        if not is_fast_search:
            self.memory.ultima_navegacion = {
                "objetivo": task, "resultado": result_summary[:300], "url": curr_url,
                "pasos": steps_lines[:8], "cuando": time.time(),
            }
        console.print(Panel(resumen_final, title="Memoria de Navegación", border_style="green"))

        _fast_facts = getattr(self.memory, "fast_search_results", [])
        _result_clean = str(last_action_result).strip() if last_action_result else ""
        _has_real_data = _result_clean and not _result_clean.startswith("❌") and len(_result_clean) > 30
        if _has_real_data:
            bot_text = _result_clean
        elif _fast_facts:
            bot_text = "📊 **Datos recopilados:**\n" + "\n".join(_fast_facts)
        else:
            bot_text = result_summary

        # No suma turno ni poda el historial: lo hace el bucle conversacional
        # (core/conversational_loop.py::_synthesize_and_respond).

        return resumen_final, bot_text, curr_url

