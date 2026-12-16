"""Genera y decide los planes maestros de las misiones complejas."""

import os
import re
import json
import logging
from rich.console import Console
from rich.table import Table
from core.prompt_manager import PromptManager

console = Console()
logger = logging.getLogger("MasterPlanner")

class MasterPlanner:
    """Gestiona la generación y decisión de planes estratégicos para misiones complejas."""
    def __init__(self, api):
        self.api = api
        # Aprobación del último plan; leer tras
        # `generate_master_plan(request_approval_assessment=True)`. No va en la tupla: no rompe a
        # quien no la pide.
        self.last_plan_requires_approval = True
        self.last_plan_approval_reason = ""

    def _set_approval_assessment(self, requested: bool, requiere_aprobacion: object, razon: str) -> None:
        """Fija la auto-evaluación de aprobación del último plan.

        Si no se pidió o el modelo no devolvió el campo, se pausa para aprobación humana: la
        falta de juicio nunca cuenta como aprobación.
        """
        if not requested:
            self.last_plan_requires_approval = True
            self.last_plan_approval_reason = ""
            return
        self.last_plan_requires_approval = True if requiere_aprobacion is None else bool(requiere_aprobacion)
        self.last_plan_approval_reason = razon or ""

    async def generate_master_plan(
        self,
        task: str,
        current_url: str = None,
        skills_context: str = None,
        request_approval_assessment: bool = False,
    ) -> tuple:
        console.print("[dim]Diseñando Plan Maestro...[/dim]")
        sys_prompt = PromptManager.get_master_plan_prompt()

        user_content = f"Objetivo: {task}"
        if skills_context:
            user_content += f"\n\n{skills_context}\n"
        if current_url:
            user_content += f"\n\n📍 ESTADO ACTUAL: El navegador ya está abierto y cargado en: {current_url}\n"
            user_content += "🚨 INSTRUCCIÓN CRÍTICA: NO incluyas pasos de 'abrir navegador' ni 'buscar en Google'. Empieza el plan directamente interactuando con los elementos de la página actual."

        # Forma del JSON del modelo; escala y claves solo en prompts/planning/master_plan.md.
        # Los objetivos se describen, no los archivos (salvo ofimática).
        user_content += (
            "\n\n🚨 INSTRUCCIÓN DE FORMATO OBLIGATORIA (JSON ESTRICTO):\n"
            "Tu respuesta debe ser un objeto JSON válido con estas tres claves obligatorias:\n"
            "1. 'archivo_plan': nombre del archivo de plan descriptivo con extensión .md (ej: 'landing_ciberseguridad.md').\n"
            "2. 'objetivo_ejecutivo': resumen breve del éxito de la misión.\n"
            "3. 'plan_maestro': un array de OBJETIVOS, con las claves 'paso' (número) y 'descripcion' (texto),\n"
            "   tantos como diga la escala de tus instrucciones de planificación.\n"
            "   · Cada descripción dice QUÉ hay que conseguir, no con qué archivos ni en qué orden interno.\n"
            "     ✅ 'Persistencia de las tareas, con guardado seguro ante escrituras simultáneas'\n"
            "     ❌ 'Crear models/task.js con la clase Task y sus métodos load y save'\n"
            "     Eso lo decide quien ejecuta, que es quien tendrá el trabajo delante.\n"
            "   · Única excepción, la de tus instrucciones: en documentos ofimáticos (Word, Excel, PowerPoint)\n"
            "     cada paso SÍ nombra el archivo y la herramienta, porque depende del anterior.\n"
            "Y las opcionales de tus instrucciones, solo si vienen al caso: 'desglose_tecnico' (software),\n"
            "'desglose_tematico' y 'fuentes_academicas' (documentos).\n"
            "Es CRÍTICO que la clave 'plan_maestro' no sea omitida ni contenga nulos."
        )
        if request_approval_assessment:
            user_content += (
                "\n\n🧠 EVALUACIÓN DE APROBACIÓN HUMANA (dos claves adicionales, en el mismo JSON):\n"
                "4. 'requiere_aprobacion_humana': true/false — ¿este plan, tal como está, contiene decisiones "
                "genuinamente ambiguas, irreversibles, de alto impacto, o que dependen de información que no "
                "tienes y no puedes inferir razonablemente? Si NO — si ya cuentas con todo lo necesario para "
                "ejecutarlo con buen criterio (convenciones de la skill activa, buenas prácticas del dominio, "
                "alcance ya claro en la tarea) — responde false y el sistema procederá solo, sin pausar a "
                "preguntar. Decisiones puramente estéticas o de implementación técnica (colores, tipografía, "
                "qué librería usar, cómo nombrar archivos) NUNCA ameritan pausar. Ambigüedad real de alcance, "
                "acciones destructivas/irreversibles, o información crítica faltante SÍ ameritan pausar.\n"
                "5. 'razon_aprobacion': una frase corta explicando el porqué de tu decisión."
            )

        user_prompt = {"role": "user", "content": user_content}

        plan_data = []
        filename = None
        objetivo_ejecutivo = None
        requiere_aprobacion_humana = None
        razon_aprobacion = ""

        with console.status("[cyan]Creando estrategia jerárquica...[/cyan]"):
            response = await self.api.chat_completion([sys_prompt, user_prompt], parse_json=True, disable_thinking=True, agent_source=getattr(self.api, "role", None) or "os_agent")

        def extract_plan(resp) -> bool:
            nonlocal plan_data, filename, objetivo_ejecutivo, requiere_aprobacion_humana, razon_aprobacion
            if resp["success"] and isinstance(resp.get("data"), dict):
                raw_plan = resp["data"].get("plan_maestro", [])
                filename = resp["data"].get("archivo_plan")
                objetivo_ejecutivo = resp["data"].get("objetivo_ejecutivo", task)
                requiere_aprobacion_humana = resp["data"].get("requiere_aprobacion_humana")
                razon_aprobacion = resp["data"].get("razon_aprobacion") or ""
                
                curr_plan_data = []
                if raw_plan:
                    for idx, p in enumerate(raw_plan, 1):
                        if isinstance(p, dict):
                            paso = p.get("paso") or p.get("step") or idx
                            desc = p.get("descripcion") or p.get("description") or ""
                            curr_plan_data.append({
                                "paso": int(paso),
                                "descripcion": str(desc).strip()
                            })
                
                raw_content = resp["data"].get("response", "") or resp.get("raw", "")
                
                if not curr_plan_data and raw_content:
                    steps = []
                    lines = str(raw_content).split("\n")
                    step_num = 1
                    for line in lines:
                        line_stripped = line.strip()
                        if not line_stripped:
                            continue
                        match = re.match(r'^(?:(?:-\s*\[\s*\]\s*|-\s*|\*\s*|\d+\.\s*)(?:Paso\s*\d+\s*:\s*|\b(?:Paso|Step)\b\s*\d+\s*|)|(?:Paso|Step)\s*\d+\s*:\s*)(.*)', line_stripped, re.IGNORECASE)
                        if match:
                            desc = match.group(1).strip()
                            if len(desc) > 8:
                                desc = re.sub(r'^\[\s*\]\s*', '', desc).strip()
                                steps.append({"paso": step_num, "descripcion": desc})
                                step_num += 1
                    
                    if steps:
                        curr_plan_data = steps
                    else:
                        curr_plan_data = [{"paso": 1, "descripcion": "Ejecutar la tarea según el plan detallado propuesto"}]
                    
                    objetivo_ejecutivo = objetivo_ejecutivo or task
                
                if curr_plan_data:
                    plan_data = curr_plan_data
                    return True
            return False

        success = extract_plan(response)
        
        if not success:
            err_msg = response.get("error") or "Formato de respuesta vacío o JSON no recuperable"
            console.print(f"[dim yellow]⚠️ Fallo en el primer intento de planificación ({err_msg}). Reintentando de forma defensiva...[/dim yellow]")
            with console.status("[cyan]Reintentando estrategia...[/cyan]"):
                response = await self.api.chat_completion([sys_prompt, user_prompt], parse_json=True, disable_thinking=True, agent_source=getattr(self.api, "role", None) or "os_agent")
            success = extract_plan(response)

        if success:
            if not filename:
                clean_name = task.lower()
                clean_name = re.sub(r'[^\w\s-]', '', clean_name)
                clean_name = re.sub(r'[\s]+', '_', clean_name).strip('_')
                filename = f"{clean_name[:50]}.md"
            
            # Solo el nombre base del archivo: evita rutas duplicadas como missions/missions/.
            filename = os.path.basename(filename)
            
            if not filename.endswith(".md"):
                filename += ".md"
            
            mission_dir = "missions"
            if not os.path.exists(mission_dir):
                os.makedirs(mission_dir)
            
            filepath = os.path.join(mission_dir, filename)
            
            with open(filepath, "w", encoding="utf-8") as f:
                # Si el plan viene del fallback y la respuesta original es markdown (empieza por
                # «#»), se guarda tal cual para no perder detalle.
                is_fallback_raw = "plan_maestro" not in response.get("data", {}) and (response.get("data", {}).get("response", "") or response.get("raw", ""))
                if is_fallback_raw:
                    raw_content = response.get("data", {}).get("response", "") or response.get("raw", "")
                    if str(raw_content).strip().startswith("#"):
                        f.write(raw_content)
                    else:
                        f.write(f"# 🗺️ PLAN: {task}\n\n")
                        f.write(f"## Objetivo\n{objetivo_ejecutivo}\n\n")
                        f.write(f"## Estrategia Detallada\n\n{raw_content}\n")
                else:
                    f.write(f"# 🗺️ PLAN MAESTRO: {task}\n\n")
                    f.write(f"## Objetivo\n{objetivo_ejecutivo}\n\n")
                    
                    data_obj = response.get("data", {}) if isinstance(response.get("data"), dict) else {}
                    
                    desglose_tecnico = data_obj.get("desglose_tecnico", [])
                    if desglose_tecnico:
                        f.write(f"## 🛠️ Arquitectura y Desglose Técnico\n")
                        for item in desglose_tecnico:
                            f.write(f"- {item}\n")
                        f.write("\n")

                    desglose = data_obj.get("desglose_tematico", [])
                    if desglose:
                        f.write(f"## 📌 Desglose Temático y Estructura por Capítulos/Secciones\n")
                        for item in desglose:
                            f.write(f"- {item}\n")
                        f.write("\n")
                        
                    fuentes = data_obj.get("fuentes_academicas", [])
                    if fuentes:
                        f.write("## 🔎 Qué hay que buscar (nada de esto es una fuente verificada: se busca y se abre antes de citarlo)\n")
                        for f_item in fuentes:
                            f.write(f"- {f_item}\n")
                        f.write("\n")
                        
                    # El plan no lleva casillas: el estado de la misión vive solo en la lista de
                    # tareas, para no tener dos fuentes que se desincronicen.
                    f.write(f"## 🚀 Objetivos de la misión\n")
                    for p in plan_data:
                        f.write(f"{p.get('paso')}. {p.get('descripcion')}\n")
            
            table = Table(title=f"🗺️ Misión: {filename}", style="magenta")
            table.add_column("Paso", style="cyan", justify="center")
            table.add_column("Intención Estratégica", style="white")
            
            for p in plan_data:
                p["estado"] = "PENDIENTE"
                paso = str(p.get("paso", ""))
                desc = p.get("descripcion", "")
                table.add_row(paso, desc)
            
            console.print(table)
            console.print(f"[dim green]✅ Plan profesional guardado en '{filepath}'[/dim green]")
            self._set_approval_assessment(request_approval_assessment, requiere_aprobacion_humana, razon_aprobacion)
            return plan_data, filepath, objetivo_ejecutivo

        clean_name = task.lower()
        clean_name = re.sub(r'[^\w\s-]', '', clean_name)
        clean_name = re.sub(r'[\s]+', '_', clean_name).strip('_')
        filename = f"{clean_name[:50]}.md"
        filepath = os.path.join("missions", filename)
        os.makedirs("missions", exist_ok=True)
        
        # Plan de reserva: navegación, un paso con la tarea; resto, diseño e implementación.
        if getattr(self.api, "role", None) == "navigate":
            plan_data = [{"paso": 1, "descripcion": task}]
        else:
            plan_data = [
                {"paso": 1, "descripcion": f"Diseñar e implementar la estructura principal para: {task[:60]}..."},
                {"paso": 2, "descripcion": "Completar la lógica de negocio, estilos visuales y componentes del proyecto"},
                {"paso": 3, "descripcion": "Verificar la correcta integración y finalizar el desarrollo"}
            ]
        obj_exec = f"Completar la tarea: {task}"
        
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(f"# 🗺️ PLAN: {task}\n\n")
                f.write(f"## Objetivo\n{obj_exec}\n\n")
                f.write(f"## Objetivos\n")
                for p in plan_data:
                    f.write(f"{p.get('paso')}. {p.get('descripcion')}\n")
            err_msg_final = response.get("error") or "Fallo en la API y formato de respuesta inválido"
            console.print(f"[dim yellow]⚠️ Usando plan maestro por defecto debido a un fallo en la API del planificador ({err_msg_final}).[/dim yellow]")
            # Plan de emergencia, sin clasificar de verdad: requiere aprobación humana, igual que
            # cuando el clasificador falla.
            self._set_approval_assessment(request_approval_assessment, True, "Plan generado por fallback tras fallo del planificador; requiere revisión humana por seguridad.")
            return plan_data, filepath, obj_exec
        except Exception as e:
            logger.error(f"Error escribiendo plan maestro de fallback: {e}")
            self._set_approval_assessment(request_approval_assessment, True, "No se pudo generar el plan maestro.")
            return [], None, None




    async def decide_strategy(self, task: str, is_fast_search: bool = False) -> tuple:
        """Clasifica una tarea y devuelve (requires_plan, task_level, reason).

        Solo sin modo explícito: decide el modelo con `planning_decision.md` (navegación) u
        `os_task_decision.md` (desarrollo, ofimática).
        """
        sys_prompt = (
            PromptManager.get_navigation_decision_prompt() if is_fast_search
            else PromptManager.get_os_task_decision_prompt()
        )
        user_prompt = {"role": "user", "content": f"Tarea a evaluar: {task}"}

        response = await self.api.chat_completion(
            [sys_prompt, user_prompt],
            parse_json=True,
            disable_thinking=True,
            agent_source=getattr(self.api, "role", None) or "os_agent",
        )

        if response.get("success") and isinstance(response.get("data"), dict):
            data = response["data"]
            requires_plan = bool(data.get("requires_plan", False))
            task_level = data.get("task_level") or "Level 2"
            reason = data.get("reason") or "Clasificación automática sin motivo detallado."
            return requires_plan, task_level, reason

        # Si el clasificador falla, asume complejidad media y pide plan: cuesta una planificación
        # de más, pero nunca deja la misión sin estrategia.
        logger.warning(f"decide_strategy: fallo de clasificación ({response.get('error')}). Usando fallback Level 2.")
        return True, "Level 2", "No se pudo clasificar la tarea (fallo del clasificador); se asume complejidad media por seguridad."

    @staticmethod
    def load_and_parse_plan_file(filepath: str) -> list:
        """Carga y parsea un archivo de plan markdown para reconstruir plan_data."""
        if not filepath or not os.path.exists(filepath):
            return []
        
        plan_data = []
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                lines = f.readlines()
            for line in lines:
                line_stripped = line.strip()
                # Captura el número de paso opcional («Paso X:») sin duplicarlo en la descripción.
                match = re.match(r'^-\s*\[([\sXx])\]\s*(?:(?:Paso|Step)\s*(\d+)\s*[:.-]?\s*)?(.*)', line_stripped, re.IGNORECASE)
                if match:
                    checked = match.group(1).lower() == 'x'
                    paso_num = match.group(2)
                    desc = match.group(3).strip()
                    if not paso_num:
                        paso_num = len(plan_data) + 1
                    plan_data.append({
                        "paso": int(paso_num),
                        "descripcion": desc,
                        "estado": "COMPLETADO" if checked else "PENDIENTE"
                    })
        except Exception:
            pass
        return plan_data

    @staticmethod
    def get_master_plan_visual(plan_data: list) -> str:
        """Genera una representación visual del plan maestro con iconos de estado."""
        if not plan_data:
            return ""
        # Si no hay ningún paso ACTUAL, marcar el primer PENDIENTE como ACTUAL
        active_step = None
        for p in plan_data:
            if p["estado"] == "ACTUAL":
                active_step = p
                break

        if not active_step:
            for p in plan_data:
                if p["estado"] == "PENDIENTE":
                    p["estado"] = "ACTUAL"
                    active_step = p
                    break

        lines = []
        for p in plan_data:
            icon = "⬜ PENDIENTE"
            if p["estado"] == "COMPLETADO":
                icon = "✅ COMPLETADO"
            elif p["estado"] == "ACTUAL":
                icon = "⏳ EN PROGRESO"
            lines.append(f"[{icon}] Paso {p.get('paso')}: {p.get('descripcion')}")
        return "\n".join(lines)

    def update_plan_md_file(self, plan_data: list, filename: str, objective: str, task: str, gui=None):
        """Actualiza el .md del plan con los estados actuales.

        Con `gui`, refleja el plan en la tarjeta de todo_write con paso/descripcion/estado. Sin
        él, solo escribe el .md.
        """
        if not filename:
            return
        try:
            with open(filename, "w", encoding="utf-8") as f:
                f.write(f"# 🗺️ PLAN: {task}\n\n")
                f.write(f"## Objetivo\n{objective}\n\n")
                f.write(f"## Estrategia\n")
                for p in plan_data:
                    check = "X" if p["estado"] == "COMPLETADO" else " "
                    f.write(f"- [{check}] Paso {p.get('paso')}: {p.get('descripcion')}\n")
        except Exception as e:
            console.print(f"[dim red]Error al actualizar {filename}: {e}[/dim red]")

        if gui:
            try:
                from core.tool_call_view import emit_plan_progress
                emit_plan_progress(gui, plan_data)
            except Exception:
                pass

    async def auditar_progreso_paso(self, plan_data: list, resultado_accion: str, memory, api) -> dict:
        """Audita semánticamente si el resultado de la última acción completa alguno de los pasos del plan."""
        pasos_pendientes = [p for p in plan_data if p["estado"] != "COMPLETADO"]
        if not pasos_pendientes:
            return {"completado": False, "paso_num": None, "dato_encontrado": None, "error_detectado": None}

        hechos_registrados = ""
        if hasattr(memory, "fast_search_results") and memory.fast_search_results:
            hechos_registrados = "\n\nHechos registrados hasta ahora en memoria:\n" + "\n".join(memory.fast_search_results)

        pasos_str = "\n".join([f"- Paso {p['paso']}: {p['descripcion']} (Estado actual: {p['estado']})" for p in pasos_pendientes])

        prompt = [
            PromptManager.get_auditor_progress_prompt(),
            {"role": "user", "content": f"Pasos Pendientes:\n{pasos_str}\n\nResultado obtenido de la última acción:\n{str(resultado_accion)[:4000]}{hechos_registrados}"}
        ]

        try:
            res = await api.chat_completion(
                prompt,
                parse_json=True,
                temperature=0.1,
                disable_thinking=True,
                agent_source=getattr(api, "role", None) or "os_agent"
            )
            if res["success"] and isinstance(res.get("data"), dict):
                data = res["data"]
                # Si el modelo marca el paso como completado sin paso_num, se usa el paso ACTUAL.
                if data.get("completado") and data.get("paso_num") is None:
                    active = next((p for p in pasos_pendientes if p["estado"] == "ACTUAL"), None)
                    if active:
                        data["paso_num"] = active["paso"]
                return data
        except Exception as e:
            logger.error(f"Error en auditoría semántica de progreso: {e}")

        return {"completado": False, "paso_num": None, "dato_encontrado": None, "error_detectado": None}

    async def auto_complete_synthesis_steps(
        self,
        master_plan_data: list,
        plan_filename: str,
        objetivo_estrategico: str,
        last_action_result: str,
        task: str,
        memory,
        api
    ):
        """Sin pasos pendientes, sintetiza la respuesta: (True, nuevo_last_action_result); si no,
        (False, last_action_result).

        No deduce por palabras: lo marca `auditar_progreso_paso`, `pasos_completados` o el DONE.
        """
        if not master_plan_data:
            return False, last_action_result

        if any(p["estado"] != "COMPLETADO" for p in master_plan_data):
            return False, last_action_result

        self.update_plan_md_file(master_plan_data, plan_filename, objetivo_estrategico, task)

        console.print("[dim purple]📝 Generando respuesta final consolidada automáticamente...[/dim purple]")
        try:
            synth_prompt = [
                PromptManager.get_synthesis_prompt(),
                {"role": "user", "content": (
                    f"TAREA ORIGINAL: {task}\n\n"
                    f"DATOS RECOPILADOS:\n{str(last_action_result)}\n"
                    f"Memoria de pasos:\n{json.dumps(getattr(memory, 'step_results', {}), ensure_ascii=False)}\n"
                    f"Resultados de búsquedas:\n{json.dumps(getattr(memory, 'fast_search_results', []), ensure_ascii=False)}\n\n"
                    "Genera la respuesta final consolidada."
                )}
            ]
            synth_res = await api.chat_completion(synth_prompt, parse_json=False, temperature=0.1, disable_thinking=True, agent_source=getattr(api, "role", None) or "os_agent")
            if synth_res["success"] and synth_res.get("data"):
                new_result = str(synth_res["data"]).strip()
                console.print("[bold green]✅ [Auto-Completado] Respuesta final sintetizada. Terminando loop de búsqueda.[/bold green]")
                return True, new_result
        except Exception as synth_err:
            logger.warning(f"Error al sintetizar respuesta final en auto-completado: {synth_err}")

        return False, last_action_result
