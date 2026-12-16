"""Carga los prompts de la carpeta prompts/ con caché que se renueva al cambiar el fichero."""

import os

from core.paths import app_root

def _nombre_del_usuario():
    """Nombre del usuario de esta instalación. Se lee solo de `core.config`."""
    from core.config import nombre_del_usuario
    return nombre_del_usuario()


class PromptManager:
    """Carga los prompts desde la carpeta `prompts/`."""
    _cache = {}
    # Fecha y tamaño en disco de lo que `_load_prompt` dejó en `_cache`.
    _marcas = {}

    # Encargo (`DIRECTIVA_JERARQUIA`) a los agentes gráficos y de búsqueda.
    # El DONE llega a Atlas tal cual: no lleva formato propio.
    DIRECTIVA_JERARQUIA = (
        "📋 ENCARGO (te lo pasa Atlas, que habla con el usuario; el resultado de DONE lo lee ella "
        "para contárselo):\n"
        "{task}\n"
        "Lo que pongas en el DONE es lo que ella recibe: los datos concretos y completos (o la "
        "confirmación de lo hecho) y, si algo falló o no se pudo, qué. En llano, sin fórmulas de "
        "informe («en cumplimiento de…», «se procedió a…»)."
    )

    @classmethod
    def _load_prompt(cls, subfolder: str, filename: str) -> str:
        """Devuelve el texto de `prompts/<subfolder>/<filename>`; la caché se renueva si cambia el
        fichero.

        Lanza FileNotFoundError si no existe. Si desaparece tras una lectura correcta, sirve el
        último texto.
        """
        cache_key = f"{subfolder}/{filename}"
        filepath = os.path.join(app_root(), "prompts", subfolder, filename)
        try:
            estado = os.stat(filepath)
        except OSError:
            if cache_key in cls._cache:
                return cls._cache[cache_key]
            raise FileNotFoundError(f"No se encontró el archivo de prompt {filename} en {subfolder} ({filepath})")
        marca = (estado.st_mtime_ns, estado.st_size)
        if cache_key not in cls._cache or cls._marcas.get(cache_key) != marca:
            with open(filepath, "r", encoding="utf-8") as f:
                cls._cache[cache_key] = f.read()
            cls._marcas[cache_key] = marca
        return cls._cache[cache_key]

    @classmethod
    def get_agent_prompt(cls, subfolder: str, filename: str, fallback_default: str = "") -> str:
        # Lee vía `_load_prompt`. Si falla, devuelve `fallback_default` sin guardarlo en caché.
        try:
            return cls._load_prompt(subfolder, filename)
        except Exception:
            return fallback_default


    @staticmethod
    def get_master_plan_prompt() -> dict:
        return {"role": "system", "content": PromptManager._load_prompt("planning", "master_plan.md")}

    @staticmethod
    def get_navigation_decision_prompt() -> dict:
        return {"role": "system", "content": PromptManager._load_prompt("planning", "planning_decision.md")}

    @staticmethod
    def get_os_task_decision_prompt() -> dict:
        return {"role": "system", "content": PromptManager._load_prompt("planning", "os_task_decision.md")}

    @staticmethod
    def _get_skills_summary() -> str:
        import os
        skills_dir = os.path.join(app_root(), "prompts", "os_developer", "skills")
        if not os.path.exists(skills_dir):
            return "No hay habilidades específicas de desarrollo registradas en el sistema en este momento."
            
        # Lee el frontmatter de cada habilidad con el lector compartido de `os_agent.validator`,
        # para no mantener copias del mismo formato.
        from os_agent.validator import read_skill_metadata

        summary_lines = []
        for file in sorted(os.listdir(skills_dir)):
            if not file.endswith(".md"):
                continue
            meta = read_skill_metadata(os.path.join(skills_dir, file))
            if meta.get("enabled") is False:
                continue
            skill_id = file[:-3]
            name = meta.get("name", skill_id)
            description = meta.get("description", "Sin descripción.")
            # Cada línea empieza por el identificador literal, que es el valor que se escribe en
            # "skills": [...] al delegar.
            summary_lines.append(f'- `{skill_id}` — **{name}**: {description}')
        return "\n".join(summary_lines) if summary_lines else "No hay habilidades específicas de desarrollo activas en el sistema."

    @staticmethod
    def _sustituir_perfil_de_usuario(content: str, local_time_str: str = "", user_location_str: str = "", whatsapp_status_str: str = "") -> str:
        """Sustituye los placeholders del perfil de usuario y los dos de la voz de Atlas.

        Lo usan el prompt conversacional y el de contactos de WhatsApp: un solo sitio evita
        desincronizarlos.
        """
        # Sin fecha y hora, se toman de `core/entorno.py` (zona del usuario).
        # Sin nombre de zona, para no revelar el país (lo hereda el prompt de contactos).
        if not local_time_str:
            try:
                from core.entorno import fecha_y_hora_del_usuario
                local_time_str = fecha_y_hora_del_usuario()
            except Exception:
                import datetime
                now = datetime.datetime.now()
                local_time_str = now.strftime("%Y-%m-%d %H:%M:%S")
                day_of_week = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"][now.weekday()]
                local_time_str = f"{day_of_week}, {local_time_str}"

        content = content.replace("[[fecha y hora]]", local_time_str)

        # Sin permiso de ubicación, el hueco dice que no se sabe, sin insinuar que llegará.
        # Va con nombre y hora: es un dato del usuario.
        content = content.replace(
            "[[ubicacion usuario]]",
            user_location_str or ("NO LO SABES y no puedes comprobarlo: no te ha dado permiso "
                                  "para usar su ubicación (ver `## PERMISOS DEL USUARIO`)"),
        )

        # Sin el estado de WhatsApp el modelo no sabe si la cuenta está conectada.
        # El real está en `core/gui.py::whatsapp_state`.
        content = content.replace("[[estado whatsapp]]", whatsapp_status_str or "no vinculado en esta sesión")

        # Identidad del usuario: nombre y perfil.
        import os
        user_name = _nombre_del_usuario()
        user_details = os.getenv("USER_DETAILS", "Usuario del sistema ATLAS.")
        content = content.replace("[[nombre usuario]]", user_name)
        content = content.replace("[[perfil usuario]]", user_details)

        # Voz de Atlas, la misma que sintetiza notas y llamadas. Va en la parte fija del prompt.
        # Solo se calcula si el prompt tiene hueco de voz.
        if "[[acento de tu voz]]" in content or "[[nombre de tu voz]]" in content:
            try:
                from modulos.whatsapp.configuracion import nombre_y_acento
                nombre_voz, acento_voz = nombre_y_acento()
            except Exception:
                nombre_voz, acento_voz = "la de Ajustes", "en español"
            content = content.replace("[[nombre de tu voz]]", nombre_voz)
            content = content.replace("[[acento de tu voz]]", acento_voz)

        # Planes pendientes, solo si el prompt tiene `{pending_missions}` (leer el disco cuesta).
        # Pendiente: solo `plan_propuesto_*` sin aprobar.
        pending_plans_str = "Ninguno esperando aprobación."
        if "{pending_missions}" in content and os.path.isdir("missions"):
            try:
                propuestos = [os.path.join("missions", f) for f in os.listdir("missions")
                              if f.startswith("plan_propuesto_") and f.endswith(".md")]
                if propuestos:
                    ultimo = max(propuestos, key=os.path.getmtime)
                    import datetime
                    fecha = datetime.datetime.fromtimestamp(os.path.getmtime(ultimo)).strftime("%Y-%m-%d")
                    pending_plans_str = f"Plan propuesto esperando aprobación: '{ultimo}' (del {fecha})"
            except Exception:
                pass
        content = content.replace("{pending_missions}", pending_plans_str)

        return content

    @staticmethod
    def get_conversational_prompt(inject_skills: bool = True, inject_browser: bool = True, inject_cwd: bool = True, local_time_str: str = "", user_location_str: str = "", whatsapp_status_str: str = "", canal_str: str = "") -> dict:
        content = PromptManager._load_prompt("conversational", "conversational.md")
        content = PromptManager._sustituir_perfil_de_usuario(content, local_time_str, user_location_str, whatsapp_status_str)

        try:
            skills_summary_str = PromptManager._get_skills_summary()
        except Exception:
            skills_summary_str = "No hay habilidades específicas de desarrollo activas en el sistema."

        content = content.replace("{available_skills}", skills_summary_str)

        # Habilidades del escritorio, leídas de `prompts/escritorio/skills` con su propio lector.
        try:
            from escritorio.agente import habilidades_del_escritorio
            desktop_skills_str = "\n".join(
                f"- `{h['id']}` — **{h['nombre']}**: {h['descripcion']}" for h in habilidades_del_escritorio())
        except Exception:
            desktop_skills_str = ""
        content = content.replace("{desktop_skills}", desktop_skills_str or "- (ahora mismo no hay ninguna activa)")

        # Servidores MCP activos, solo por nombre, para decidir cuándo delegar.
        # El catálogo lo carga `mcp_objetivo` en `os_agent/orchestrator.py`.
        try:
            from core.mcp_client import mcp_manager
            activos = mcp_manager.listar_activos()
            todos = mcp_manager.listar_todos()
            if activos:
                mcp_summary_str = "\n".join(f"- `{n}`" for n in sorted(activos))
            elif todos:
                mcp_summary_str = (
                    "Ninguno activo ahora mismo (instalados pero apagados: "
                    + ", ".join(f"`{n}`" for n in sorted(todos)) + ")."
                )
            else:
                mcp_summary_str = "No hay ningún servidor MCP instalado todavía."
        except Exception:
            mcp_summary_str = "No hay ningún servidor MCP instalado todavía."

        content = content.replace("{available_mcps}", mcp_summary_str)

        # Dispositivos conectados
        try:
            from core.node_manager import node_manager
            nodes_summary_str = node_manager.get_conversational_summary()
        except Exception:
            nodes_summary_str = "No hay información de nodos conectables en este momento."

        content = content.replace("{connected_nodes}", nodes_summary_str)

        # En qué equipo corre Atlas; no es lo mismo que los dispositivos conectados.
        # La fuente es `core/entorno.py`.
        try:
            from core.entorno import resumen_para_prompt
            entorno_str = resumen_para_prompt()
        except Exception:
            entorno_str = "- **En qué equipo te estás ejecutando**: no se pudo determinar."

        content = content.replace("{entorno_atlas}", entorno_str)

        # Comandos válidos en `comandos` de un agente creado por Atlas.
        # Sale de los schemas de `core/agentes.py::despensa`.
        try:
            from core.agentes import despensa_para_prompt
            despensa_str = despensa_para_prompt()
        except Exception:
            despensa_str = ("(no se pudo leer la despensa; valen al menos read_file, write_file, "
                            "execute_command, reportar y done)")
        content = content.replace("{despensa_de_agentes}", despensa_str)

        # Agentes existentes, leídos de `agentes/<nombre>/<nombre>.md` en cada
        # turno. No se declaran a mano, así que no se desincronizan del disco.
        try:
            from core.agentes import catalogo_para_prompt
            agentes_str = catalogo_para_prompt()
        except Exception:
            agentes_str = "(no se pudo leer la carpeta `agentes/` en este momento)"

        content = content.replace("{mis_agentes}", agentes_str)

        # Canal del turno (`turno_origen`), para no pedir «haz clic» en WhatsApp.
        # No va en `_sustituir_perfil_de_usuario`, que usan también los contactos.
        content = content.replace("{canal_del_turno}", canal_str or "el panel de Atlas")

        return {"role": "system", "content": content}

    @staticmethod
    def get_whatsapp_contact_prompt(
        contact_name: str,
        local_time_str: str = "",
        user_location_str: str = "",
        whatsapp_status_str: str = "",
    ) -> dict:
        """Prompt de un chat con un contacto de WhatsApp.

        La conversación viaja aparte, como turnos (`agente._turnos_del_chat`).
        Aislado: sin habilidades, CWD ni memoria; solo comparte el perfil de usuario.
        """
        # Nombre del contacto sin recortar: `|` y `/` pueden formar parte de él.
        # El historial (`agente._turnos_del_chat`) usa el mismo texto.
        nombre_limpio = (contact_name or "").strip() or "un contacto sin nombre guardado"
        content = PromptManager._load_prompt("whatsapp", "whatsapp.md")
        content = PromptManager._sustituir_perfil_de_usuario(content, local_time_str, user_location_str, whatsapp_status_str)
        content = content.replace("{contacto_nombre}", nombre_limpio)
        return {"role": "system", "content": content}

    @staticmethod
    def get_fast_search_prompt() -> dict:
        return {"role": "system", "content": PromptManager._load_prompt("api", "fast_search.md")}



    @staticmethod
    def get_planning_tactical_instructions() -> str:
        return PromptManager._load_prompt("planning", "planning_tactical.md")

    @staticmethod
    def get_user_prompt(
        task: str,
        dom_extract: str,
        last_action_result: str = None,
        compact_history: str = None,
        history_ctx: str = None,
        image_b64: str = None,
        master_plan: str = None,
        step_reminder: str = None,
        mode_hint: str = None,
        planning_instructions: str = None
    ) -> dict:
        """Construye el mensaje dinámico de usuario para el agente web."""
        text_content = ""
        
        if compact_history:
            text_content += f"📜 HISTORIAL DE CONVERSACIÓN:\n{compact_history.strip()}\n"
            text_content += "------------------------------------------\n\n"

        if planning_instructions:
            text_content += f"{planning_instructions}\n"

        directive_content = PromptManager.DIRECTIVA_JERARQUIA.format(task=task)
        text_content += f"{directive_content}\n------------------------------------------\n\n"

        if master_plan:
            text_content += f"🗺️ PLAN MAESTRO ESTRATÉGICO:\n{master_plan}\n"
            if step_reminder:
                text_content += f"{step_reminder}\n"
            text_content += "\n"

        if history_ctx:
            text_content += f"📜 HISTORIAL DE NAVEGACIÓN:\n{history_ctx}\n"

        if last_action_result:
            if "# 🌐 ATLAS VISION" in str(last_action_result):
                text_content += f"🖥️ ATLAS VISION (DOM ACTUALIZADO):\n{last_action_result}\n\n"
            else:
                text_content += f"📌 RESULTADO DE TU ÚLTIMA ACCIÓN:\n{last_action_result}\n\n"
                text_content += f"🖥️ ATLAS VISION (ESTADO):\n{dom_extract}\n\n"
        else:
            text_content += f"🖥️ ATLAS VISION (ESTADO):\n{dom_extract}\n\n"

        if mode_hint:
            text_content += f"⚠️ MODO ACTIVO: {mode_hint}\n\n"

        text_content += "→ Indica tu siguiente paso en formato JSON."

        if image_b64:
            return {
                "role": "user",
                "content": [
                    {"type": "text", "text": text_content},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}}
                ]
            }
        else:
            return {"role": "user", "content": text_content}

    @staticmethod
    def get_auditor_progress_prompt() -> dict:
        """System prompt del Auditor de Progreso de plan."""
        return {"role": "system", "content": (
            "Eres el Auditor de Progreso de Atlas. Tu única tarea es evaluar si la COMBINACIÓN "
            "del resultado de la última acción MÁS los hechos registrados acumulados en memoria "
            "contienen la información suficiente para considerar completado alguno de los pasos del plan.\n\n"
            "CONTEXTO IMPORTANTE: El agente puede necesitar múltiples turnos para completar un paso. "
            "Los hechos se acumulan turno a turno. Debes evaluar el estado ACUMULADO, no solo el último resultado.\n\n"
            "Reglas:\n"
            "1. Lee tanto el 'Resultado obtenido de la última acción' como los 'Hechos registrados hasta ahora en memoria'.\n"
            "2. Un paso se considera completado si la SUMA de ambas fuentes cubre los datos requeridos "
            "por la descripción del paso. Por ejemplo: si el paso pide 'capital + población + año de fundación' "
            "y tienes la capital y población en el registro + el año de fundación en el resultado actual → COMPLETADO.\n"
            "3. Cada paso del plan se refiere a UNA SOLA entidad (un país o ciudad). No es necesario "
            "tener datos de múltiples entidades en un mismo resultado para marcar el paso como completado.\n"
            "4. REGLA ESPECIAL PARA PASOS DE PRECIO/FINANCIERO: Si el paso pide el 'precio actual' de un activo "
            "(dólar, bitcoin, cripto, acciones, etc.) y el resultado contiene CUALQUIERA de estos datos financieros "
            "relacionados: capitalización de mercado, volumen (24h), valor de TRM, spread, cotización, variación, "
            "o el precio numérico explícito → el paso se considera COMPLETADO. Los datos de mercado son suficientes "
            "aunque no sea el precio spot exacto. NO rechaces el paso solo por falta del número exacto.\n"
            "5. Usa 'error_detectado' SOLO para errores técnicos explícitos (403, 404, captcha, "
            "sin resultados). No para datos incompletos.\n"
            "6. Responde estrictamente en JSON:\n"
            "{\n"
            "  \"completado\": true/false,\n"
            "  \"paso_num\": <entero o null>,\n"
            "  \"dato_encontrado\": \"resumen breve de los datos completos encontrados o null\",\n"
            "  \"error_detectado\": \"descripción del error técnico o null\"\n"
            "}"
        )}


    @staticmethod
    def get_fact_extractor_prompt() -> dict:
        """System prompt del extractor rápido de hechos."""
        return {"role": "system", "content": (
            "Eres un extractor de datos factuales de alta precisión. "
            "Tu tarea es extraer la información relevante de los resultados de búsqueda.\n"
            "Reglas estrictas:\n"
            "1. Extrae solo datos concretos y hechos verificables (nombres, cifras, fechas, etc.).\n"
            "2. Escribe la respuesta como uno o dos bullet points muy breves y directos en español.\n"
            "3. Si el texto no contiene información relevante para el objetivo, responde 'No relevante'."
        )}

    @staticmethod
    def get_synthesis_prompt() -> dict:
        """System prompt del sintetizador de respuesta final consolidada."""
        return {"role": "system", "content": (
            "Eres un sintetizador de información de alta precisión. "
            "Tu tarea es generar la respuesta final consolidada que responda al objetivo de la "
            "misión, en el formato exacto que solicita el usuario (tabla markdown, reporte, lista, etc.), "
            "utilizando únicamente los hechos y datos recopilados. "
            "Sigue las instrucciones de formato del usuario de manera estricta."
        )}

    @staticmethod
    def get_quality_gate_prompt() -> dict:
        """System prompt del Auditor del resultado final de una misión web."""
        return {"role": "system", "content": (
            "Eres el auditor del sistema Atlas. Compruebas si lo que un agente entrega "
            "responde de verdad al encargo que recibió, y si es coherente con lo que ese "
            "agente hizo y con dónde acabó el navegador. Eres estricto pero razonable: "
            "rechazas lo que no cumple, no lo que simplemente no te gusta cómo está escrito."
        )}

    @staticmethod
    def build_quality_gate_user_prompt(
        task: str,
        resultado_final: str,
        datos_cosechados: str,
        url_final: str = "",
        titulo_final: str = "",
        dom_actual: str = "",
    ) -> dict:
        """User prompt del auditor: recorrido de la misión y estado final del navegador.

        `dom_actual` es lo único que el agente no redactó: la pantalla real del DONE, para
        contrastar lo declarado.
        """
        pantalla_actual = (
            f"LA PANTALLA EN ESTE MOMENTO (extraída de nuevo, no es lo que el agente "
            f"narra -- si contradice lo que declara, pesa más esto):\n{dom_actual}\n\n"
            if dom_actual else ""
        )
        content = (
            f"ENCARGO ORIGINAL: {task}\n\n"
            f"LO QUE EL AGENTE ENTREGA COMO RESULTADO:\n{resultado_final}\n\n"
            f"DÓNDE ACABÓ EL NAVEGADOR:\n"
            f" - URL: {url_final or 'desconocida'}\n"
            f" - Título de la página: {titulo_final or 'desconocido'}\n\n"
            f"{pantalla_actual}"
            f"LO QUE HIZO, TURNO A TURNO:\n{datos_cosechados}\n\n"
            f"Primero mira QUÉ TIPO de encargo es, porque no se juzgan igual:\n\n"
            f"📄 **Si pedía información** (dime, cuál es, busca el precio, qué dice):\n"
            f"   Lo único que importa es si la entrega contiene el dato pedido.\n"
            f"   **Da igual de dónde lo sacara.** Si el dato se veía en una portada, en un\n"
            f"   listado o en un resultado de búsqueda, leerlo ahí es perfectamente válido:\n"
            f"   NO exijas que entrara en una página concreta para 'verificarlo'. Exigir un\n"
            f"   recorrido que no hacía falta gasta turnos sin mejorar la respuesta.\n"
            f"   Recházala solo si: falta el dato, es genérico donde se pedía concreto, o\n"
            f"   contradice lo que el propio recorrido muestra que se leyó.\n\n"
            f"🎬 **Si pedía una acción** (reproduce, envía, entra, compra, rellena):\n"
            f"   Aquí sí: el recorrido tiene que respaldar que se hizo. Recházala si dice\n"
            f"   que envió algo y en el recorrido no hay ni rastro del envío.\n"
            f"   Dos avisos sobre el recorrido, porque son la causa de los rechazos\n"
            f"   injustos que se han medido:\n"
            f"   · **La URL no es prueba de nada en una web de una sola página.**\n"
            f"     WhatsApp, Gmail, Twitter: se navega entera sin que la URL cambie\n"
            f"     jamás. Que acabe donde empezó NO significa que no se hiciera nada.\n"
            f"   · **Lee lo que dice cada paso, no solo el nombre del comando.** Un\n"
            f"     TYPE te dice QUÉ se escribió y EN QUÉ CAMPO. Mira el nombre del\n"
            f"     campo antes de dar nada por hecho: escribir en «Buscar un chat»\n"
            f"     es buscar, no enviar; escribir en «Escribe un mensaje» sí es\n"
            f"     enviar si además se pulsó Enter. Un agente declaró cumplida una\n"
            f"     misión de WhatsApp habiendo escrito solo en el buscador.\n"
            f"   · **La ruta no es el encargo.** Se juzga el ESTADO FINAL, no el camino.\n"
            f"     Si se pedía reproducir algo y la pantalla muestra '(Reproduciendo)',\n"
            f"     da igual que se llegara buscando, por un enlace o desde la portada:\n"
            f"     NO rechaces porque falte un comando concreto (un TYPE, una búsqueda).\n"
            f"     Eso es exigir una receta, no un resultado. Y si la pantalla confirma\n"
            f"     el objetivo, el recorrido ya no se mira.\n\n"
            f"En ambos casos, recházala si es solo un 'tarea completada' sin decir qué se\n"
            f"consiguió. Y apruébala aunque la redacción sea escueta: juzgas el contenido,\n"
            f"no el estilo.\n\n"
            f"Responde solo con JSON:\n"
            f"{{\n"
            f"  \"aprobado\": true/false,\n"
            f"  \"detalles\": \"qué falta o por qué está bien, en una frase\"\n"
            f"}}"
        )
        return {"role": "user", "content": content}

    @staticmethod
    def get_encargo_gate_prompt() -> dict:
        """System prompt del auditor de alcance: comprueba que el disco cumple el encargo.

        Las otras puertas de `done` miran si está bien hecho; esta, si es lo pedido. Juzga
        ficheros y lo que pintan.
        """
        return {"role": "system", "content": (
            "Eres el auditor de alcance del sistema Atlas. Te dan un encargo y lo que "
            "quedó EN DISCO al terminarlo: el árbol de ficheros leído del sistema de "
            "archivos y, si la hubo, la radiografía de la página que hizo el navegador. "
            "Nada de eso lo escribió quien hizo el trabajo.\n"
            "Contestas UNA sola pregunta: ¿lo que hay es lo que se pidió?\n"
            "NO juzgas si está bien hecho, ni si es bonito, ni cómo está escrito: de eso "
            "se ocupan otras ocho comprobaciones que ya han pasado ANTES que tú y que "
            "han salido limpias. Tú solo miras si falta algo que el encargo pedía.\n"
            "Rechazas lo flagrante y dejas pasar lo discutible."
        )}

    @staticmethod
    def build_encargo_gate_user_prompt(
        task: str,
        evidencia: str,
        summary: str = "",
    ) -> dict:
        """User prompt del auditor de alcance: encargo, evidencia (ficheros y DOM) y resumen del
        agente.

        El resumen va como declaración de parte. Las reglas evitan rechazos injustos, como pedir
        botones en Word.
        """
        declarado = (
            f"LO QUE EL AGENTE DICE HABER HECHO (esto lo escribió ÉL: es una declaración "
            f"de parte, no una prueba. Úsalo para entender qué intentaba, nunca como "
            f"evidencia de que algo existe):\n{summary}\n\n"
            if summary else ""
        )
        content = (
            f"ENCARGO ORIGINAL:\n{task}\n\n"
            f"LO QUE HAY DE VERDAD (leído del disco y del navegador):\n{evidencia}\n\n"
            f"{declarado}"
            f"Compara el encargo con la evidencia y responde: ¿está lo que se pidió?\n\n"
            f"⚠️ **LO PRIMERO, Y ES DONDE SE FALLA: LOS NOMBRES DE LOS FICHEROS NO SON\n"
            f"PRUEBA DE NADA.** Que exista `simulador.js` no quiere decir que haya un\n"
            f"simulador: quiere decir que hay un fichero con ese nombre. La radiografía\n"
            f"del navegador es lo que se VE, con el JavaScript YA EJECUTADO. Cuando el\n"
            f"árbol promete y la pantalla no lo enseña, **gana la pantalla**. Se entregó\n"
            f"tal cual: 108 KB de JavaScript con tres módulos y una pantalla que no\n"
            f"cambiaba al navegar entre ellos.\n\n"
            f"❌ **RECHAZA** si puedes señalar algo CONCRETO del encargo que NO está:\n"
            f"   · El encargo pedía varias cosas distintas y en disco solo aparece una.\n"
            f"   · Pedía un fichero o documento concreto y ese fichero no está, o pesa\n"
            f"     unos pocos cientos de bytes (el caso del zip de 148 bytes).\n"
            f"   · Pedía módulos, pantallas o secciones navegables y la radiografía dice\n"
            f"     que al pulsarlas la pantalla se queda con el MISMO texto. Entonces la\n"
            f"     navegación es decorativa y esos módulos no existen para quien los usa,\n"
            f"     por mucho fichero que haya en disco.\n"
            f"   · Pedía una web CON CONTENIDO --módulos, catálogo, glosario, panel,\n"
            f"     formularios, temario-- y la pantalla entera pinta unos pocos cientos\n"
            f"     de caracteres, o no tiene ni botones ni secciones. Es una cáscara.\n\n"
            f"✅ **APRUEBA** en todo lo demás. Estos NO son motivo de rechazo, y cada uno\n"
            f"   está aquí porque es un rechazo injusto que cuesta turnos:\n"
            f"   · **No cuentes ficheros ni bytes como si fueran el encargo.** Un módulo\n"
            f"     correcto puede ser un fichero de 3 KB. Pocos ficheros no es poco trabajo.\n"
            f"   · **Si no hay radiografía del navegador, no rechaces por eso.** Que nadie\n"
            f"     haya mirado la página es asunto de OTRA puerta, no tuyo. Sin ella,\n"
            f"     juzga solo con los ficheros.\n"
            f"   · **Lo que no es una web no tiene botones.** Un documento de Word, un\n"
            f"     script de Python, un juego de escritorio, un plan en markdown: se\n"
            f"     juzgan por sus ficheros. No les pidas pantallas.\n"
            f"   · **Si el encargo era hacer un PLAN, el plan ES el entregable.** «Diseñar\n"
            f"     y guardar un plan maestro» se cumple con el `.md`, no con la\n"
            f"     aplicación que ese plan describe.\n"
            f"   · **«Completo», «profesional», «robusto» y «moderno» no son requisitos.**\n"
            f"     No conviertas un adjetivo en algo que falta.\n"
            f"   · **No exijas lo que el encargo no dijo.** Si no pidió pruebas, que no\n"
            f"     haya pruebas no es un fallo. Si no pidió desplegar, ni lo menciones.\n"
            f"   · **El plan de `missions/` no es cosa tuya.** El sistema guarda ahí su\n"
            f"     propio plan, fuera de este árbol: que no lo veas NO es que falte, y\n"
            f"     nunca es el entregable. Con el ENTREGABLE es al revés y hay que ser\n"
            f"     estricto: un documento compilado (`.docx`, `.xlsx`, `.pptx`, `.pdf`)\n"
            f"     aparece abajo en «OTRAS SEÑALES DURAS» en cuanto existe, así que si\n"
            f"     el encargo pedía uno y ahí no hay ninguno, es que NO se generó.\n"
            f"   · **Un juego o cualquier cosa dibujada en un lienzo (`<canvas>`) casi no\n"
            f"     tiene texto en pantalla.** Si el encargo pedía un juego, NO lo midas\n"
            f"     por caracteres: ahí el trabajo vive en los ficheros de niveles,\n"
            f"     entidades y sistemas, y ciento y pico caracteres es lo normal.\n"
            f"   · Que haya cosas DE MÁS no es un fallo.\n\n"
            f"**ANTE LA DUDA, APRUEBA.** Un rechazo por capricho gasta turnos y acaba\n"
            f"entregando lo mismo. Solo rechazas cuando puedes escribir en una frase QUÉ\n"
            f"falta, con las palabras del encargo.\n\n"
            f"Responde solo con JSON:\n"
            f"{{\n"
            f"  \"aprobado\": true/false,\n"
            f"  \"detalles\": \"qué pidió el encargo y no está, en una frase; o por qué está bien\"\n"
            f"}}"
        )
        return {"role": "user", "content": content}
