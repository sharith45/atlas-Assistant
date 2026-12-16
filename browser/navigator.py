"""Agente del navegador gráfico: decide la siguiente acción con el DOM, la URL y el resultado del
turno anterior.
"""

import json
import logging
from typing import Any, Dict, List, Optional

from rich.console import Console

from core.dom_pruner import DOMPruner
from core.prompt_manager import PromptManager

console = Console()
logger = logging.getLogger("WebNavigator")

_PROMPT_DE_EMERGENCIA = (
    "Eres el módulo de navegación gráfica de Atlas. Recibes el DOM de la página con "
    "cada elemento interactivo numerado y decides UNA acción física por turno "
    "(NAVIGATE, CLICK, TYPE, SCROLL, SEARCH, DONE...). Si el objetivo ya se ve "
    "cumplido en la URL o en la pantalla, responde DONE."
)

# Turnos de bitácora que viajan en el prompt: bastan para no repetir lo último
# sin dejar que crezca sin fin.
TURNOS_DE_BITACORA = 5


class WebNavigator:
    """Decide la siguiente acción física del navegador. Una llamada al modelo por turno."""

    def __init__(self, api: Any):
        self.api = api
        self.system_prompt = PromptManager.get_agent_prompt(
            "web_grafica", "navegador.md", _PROMPT_DE_EMERGENCIA
        )
        self.bitacora: List[Dict[str, Any]] = []

    # Bitácora: el historial es una tabla de "qué se pidió y qué pasó", no mensajes
    # de chat. Así no se arrastra el DOM completo de cada turno anterior.

    def reset(self):
        """Borra la memoria del agente. Se llama al cambiar de paso del plan."""
        self.bitacora.clear()

    def registrar(self, turno: int, comando: str, target: str, value: str):
        self.bitacora.append({
            "turno": turno,
            "comando": comando,
            "target": target,
            "value": (value or "")[:120],
            "resultado": "Pendiente (se sabrá al inicio del turno siguiente)",
        })
        if len(self.bitacora) > TURNOS_DE_BITACORA * 2:
            self.bitacora.pop(0)

    def anotar_resultado(self, resultado: str):
        """Cierra el último turno de la bitácora con su resultado."""
        if self.bitacora and resultado:
            self.bitacora[-1]["resultado"] = str(resultado)[:200].replace("\n", " ")

    def _bitacora_str(self) -> str:
        if not self.bitacora:
            return ""
        lineas = ["--- 📜 LO QUE LLEVAS HECHO ---"]
        for item in self.bitacora[-TURNOS_DE_BITACORA:]:
            objetivo = f" → ID {item['target']}" if item["target"] and item["target"] != "None" else ""
            valor = f" ({item['value']})" if item["value"] else ""
            lineas.append(f"Turno {item['turno']}: {item['comando']}{objetivo}{valor}")
            lineas.append(f"   Resultado: {item['resultado']}")
        lineas.append("--------------------------------\n")
        return "\n".join(lineas)

    # Decisión

    def _construir_mensaje(
        self,
        task: str,
        dom: str,
        url: str,
        page_title: str,
        last_action: Optional[str],
        last_target: Optional[str],
        last_result: Optional[str],
        master_plan_str: str,
        active_step_desc: str,
        failed_targets: List[str],
        datos_del_usuario: str,
        lista_de_pasos: str,
        mision_anterior: str = "",
    ) -> str:
        dom_podado = DOMPruner.prune_for_searcher(dom)

        plan = ""
        if master_plan_str:
            plan = (
                f"🗺️ PLAN MAESTRO:\n{master_plan_str}\n"
                f"📍 PASO ACTIVO: {active_step_desc}\n\n"
            )

        anterior = ""
        if last_action:
            objetivo = f" (ID {last_target})" if last_target and last_target != "None" else ""
            anterior = (
                f"🎦 TU ÚLTIMA ACCIÓN: {last_action}{objetivo}\n"
                f"📌 RESULTADO: {last_result}\n\n"
            )

        # Datos del usuario que no están en la orden. Son contexto, no una orden: solo se
        # usan si un campo de la página los pide.
        del_usuario = ""
        if datos_del_usuario:
            del_usuario = (
                f"👤 DATOS DEL USUARIO (úsalos SOLO si un campo de la página los "
                f"pide; no los ofrezcas por tu cuenta ni los menciones si no hacen "
                f"falta):\n{datos_del_usuario}\n\n"
            )

        # Lista de pasos del agente. Se reinyecta en cada turno, porque cada turno es un
        # mensaje nuevo, sin memoria de los anteriores.
        pasos = (lista_de_pasos + "\n\n") if lista_de_pasos else ""

        # Historial de la navegación anterior. Solo llega en el turno 1 y lo decide el
        # orquestador; va delante de la bitácora.
        anterior_mision = (mision_anterior.strip() + "\n\n") if mision_anterior else ""

        bloqueados = ""
        if failed_targets:
            bloqueados = (
                f"🚨 IDs BLOQUEADOS (fallaron o no responden): {failed_targets}\n"
                f"No vuelvas a usarlos: busca una alternativa o cambia de estrategia.\n\n"
            )

        return (
            f"{PromptManager.DIRECTIVA_JERARQUIA.format(task=task)}\n"
            f"------------------------------------------\n\n"
            f"{plan}"
            f"{pasos}"
            f"{anterior_mision}"
            f"{self._bitacora_str()}"
            f"{del_usuario}"
            f"{anterior}"
            f"{bloqueados}"
            f"🔗 URL ACTUAL: {url}\n"
            f"📌 TÍTULO DE LA PÁGINA: \"{page_title}\"\n\n"
            f"🖥️ ATLAS VISION (DOM de la página, usa estos IDs para interactuar):\n"
            f"{dom_podado}\n\n"
            f"Decide tu siguiente acción. Si la URL, el título o la pantalla ya confirman "
            f"que la misión está cumplida, responde DONE con el resultado obtenido."
        )

    async def decidir(
        self,
        *,
        task: str,
        dom: str,
        url: str,
        page_title: str,
        last_action: Optional[str],
        last_target: Optional[str],
        last_result: Optional[str],
        image_b64: Optional[str],
        master_plan_str: str,
        active_step_desc: str,
        tool_schema: List[Dict[str, Any]],
        turn: int,
        failed_targets: Optional[List[str]] = None,
        datos_del_usuario: str = "",
        lista_de_pasos: str = "",
        streaming_callback=None,
        mision_anterior: str = "",
    ) -> Dict[str, Any]:
        """Pide la siguiente acción al modelo y devuelve la respuesta tal cual.

        `mision_anterior`: historial de la misión previa, si el navegador viene de ella.
        """
        self.anotar_resultado(last_result)

        mensaje = self._construir_mensaje(
            task, dom, url, page_title, last_action, last_target,
            last_result, master_plan_str, active_step_desc, failed_targets or [],
            datos_del_usuario=datos_del_usuario,
            lista_de_pasos=lista_de_pasos,
            mision_anterior=mision_anterior,
        )

        contenido: Any = mensaje
        if image_b64:
            contenido = [
                {"type": "text", "text": mensaje + (
                    "\n\n🖼️ Va adjunta una captura del estado actual de la pantalla. "
                    "Úsala para orientarte, pero actúa con los IDs del DOM."
                )},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
            ]

        mensajes = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": contenido},
        ]

        respuesta = await self.api.chat_completion(
            mensajes,
            parse_json=False,
            tools=tool_schema,
            tool_choice={"type": "function", "function": {"name": "execute_web_action"}},
            temperature=0.1,
            disable_thinking=False,
            # `agent_source="navigate"`: usa el modelo y proveedor que `agent_providers.json`
            # asigna a la navegación; sin él, el modelo global.
            agent_source="navigate",
            streaming_callback=streaming_callback,
        )

        if respuesta.get("success"):
            self._registrar_decision(respuesta, turn)

        return respuesta

    def _registrar_decision(self, respuesta: Dict[str, Any], turno: int):
        """Anota la decisión en la bitácora. No dibuja nada: el orquestador ya la muestra en su
        tabla de decisiones.
        """
        datos = respuesta.get("data") or {}
        if isinstance(datos, list):
            datos = datos[0] if datos and isinstance(datos[0], dict) else {}
        elif not isinstance(datos, dict):
            datos = {}

        self.registrar(
            turno,
            datos.get("comando", "None"),
            str(datos.get("target", "") or ""),
            str(datos.get("value", "") or ""),
        )

    # HUD del navegador

    @staticmethod
    async def actualizar_hud(controller: Any, url: str, turno: int, max_turnos: int, estado: str):
        """Refresca la cabecera del HUD en la pestaña activa.

        Los argumentos van como parámetros del script, no interpolados: una comilla simple en la
        URL rompe el JavaScript.
        """
        page = getattr(controller, "page", None)
        if not page or page.is_closed():
            return

        async def _pintar():
            try:
                await page.evaluate(
                    "([modo, url, turno, estado]) => {"
                    "  if (window.updateAtlasHUD) window.updateAtlasHUD(modo, url, turno, estado);"
                    "}",
                    ["NAV", url, f"{turno}/{max_turnos}", estado],
                )
            except Exception as e:
                logger.debug(f"No se pudo actualizar el HUD: {e}")

        if getattr(controller, "_remoto", None) is not None:
            # Con el navegador en la PC del usuario, cada llamada cruza el túnel. Se lanza como
            # tarea y no se espera, porque solo actualiza el rótulo del HUD.
            import asyncio
            asyncio.create_task(_pintar())
            return

        await _pintar()
