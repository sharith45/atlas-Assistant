"""Comprueba la sintaxis de los ficheros del Agente OS y aplica validaciones duras."""

import os
import sys
import time
import json
import subprocess
import platform
import shutil
import fnmatch
import re
import tokenize
from enum import Enum
from datetime import datetime
from typing import Optional, Dict, List, Any


# Si el comprobador de un lenguaje no está instalado, no se valida ni se bloquea: nunca produce un
# fallo falso.

def _sintaxis_python(filepath: str):
    # Usar `compile()` en memoria: `py_compile` escribiría `__pycache__` en el workspace.
    # `tokenize.open` respeta la codificación del fichero.
    try:
        with tokenize.open(filepath) as f:
            compile(f.read(), filepath, "exec", dont_inherit=True)
    except SyntaxError as err:
        return f"Fallo de compilación Python: {err.msg}"
    except Exception:
        pass
    return None


def _sintaxis_node(filepath: str):
    if not shutil.which("node"):
        return None
    try:
        proc = subprocess.run(
            ["node", "--check", filepath],
            capture_output=True, text=True, timeout=20,
        )
    except Exception:
        return None
    if proc.returncode == 0:
        return None
    # De la salida de node interesa el mensaje del parser; el resto es la pila de Node,
    # que no describe el archivo.
    detalle = " ".join((proc.stderr or proc.stdout or "").split())[:300]
    return f"Fallo de sintaxis JavaScript: {detalle or 'node --check rechazó el archivo'}"


def _sintaxis_json(filepath: str):
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            json.load(f)
    except json.JSONDecodeError as err:
        return f"JSON inválido: {err.msg} (línea {err.lineno}, columna {err.colno})"
    except Exception:
        pass
    return None


_COMPROBADORES_DE_SINTAXIS = {
    ".py": _sintaxis_python,
    ".js": _sintaxis_node,
    ".mjs": _sintaxis_node,
    ".cjs": _sintaxis_node,
    ".json": _sintaxis_json,
}


def revisar_sintaxis(filepath: str):
    """Devuelve el error de sintaxis del archivo, o None si está bien o no aplica."""
    comprobador = _COMPROBADORES_DE_SINTAXIS.get(os.path.splitext(filepath)[1].lower())
    return comprobador(filepath) if comprobador else None


def tiene_comprobador_de_sintaxis(extension: str) -> bool:
    return (extension or "").lower() in _COMPROBADORES_DE_SINTAXIS


# Etiqueta de sintaxis verificada por extensión. Es la única fuente para el servidor y para la PC:
# el prompt del Agente OS depende de estos textos.
ETIQUETAS_DE_SINTAXIS = {".py": "Sintaxis Python verificada", ".json": "JSON válido"}


def veredicto_de_sintaxis(target: str, extension: str, fallo, nota_extra: str = "") -> str:
    """Texto tras el `[SUCCESS]` de una escritura: marca de verificado o bloque de error.

    `fallo` es lo que devuelve `revisar_sintaxis` (None si está bien); `nota_extra` va al final
    del bloque de error.
    """
    if not fallo:
        return f"\n\n✅ {ETIQUETAS_DE_SINTAXIS.get(extension, 'Sintaxis verificada')}."
    m = re.search(r"(?:línea|line|linea)\s+(\d+)", fallo, re.IGNORECASE)
    pista_linea = f"\nLínea {m.group(1)}." if m else ""
    return (
        f"\n\n❌ VERIFICACIÓN DE SINTAXIS FALLIDA en '{target}'.{pista_linea}\n"
        f"{fallo}\n"
        f"👉 El archivo quedó escrito pero NO es válido. Corrígelo ahora, antes de "
        f"escribir nada más: lee el rango del error con read_file y aplica el parche. "
        f"No ejecutes ni construyas encima hasta que pase.{nota_extra}"
    )

class PermissionAction(Enum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"

class Permission:
    def __init__(self, rules):
        self.rules = []
        if isinstance(rules, list):
            self.rules = rules
        elif isinstance(rules, dict):
            for k, v in rules.items():
                action_str = v.value if hasattr(v, "value") else str(v)
                self.rules.append({
                    "permission": k,
                    "pattern": "*",
                    "action": action_str
                })

    def check(self, tool: str, pattern: str = "*") -> PermissionAction:
        if not self.rules:
            return PermissionAction.ALLOW

        # Los alias salen del registro de herramientas, no de una lista paralela: una herramienta
        # sin alias caería en la denegación final.
        aliases = self._aliases_for(tool)

        for rule in self.rules:
            rule_perm = rule.get("permission", "*")
            rule_pattern = rule.get("pattern", "*")
            rule_action = rule.get("action", "deny")
            
            matches_perm = (rule_perm == "*" or any(alias == rule_perm for alias in aliases))
            if matches_perm and self._match(rule_pattern, pattern):
                try:
                    return PermissionAction(rule_action.lower())
                except ValueError:
                    return PermissionAction.DENY
        return PermissionAction.DENY
      
    def _aliases_for(self, tool: str) -> list:
        """Alias de permiso de una herramienta, según `os_agent/tool_registry.py`.

        Import perezoso: `tool_registry` importa este módulo, y hacerlo arriba crearía un ciclo.
        """
        try:
            from os_agent.tool_registry import permission_aliases
            return permission_aliases(tool)
        except Exception:
            return [tool]

    def _match(self, pattern: str, value: str) -> bool:
        p = pattern.replace("\\", "/").lower()
        v = value.replace("\\", "/").lower()
        return fnmatch.fnmatchcase(v, p)


def read_skill_metadata(ruta: str) -> dict:
    """Extrae el frontmatter YAML simple de una skill.

    Lo usan `skill` y `PromptSelector`: un único lector evita que discrepen en el formato, p. ej.
    en `enabled`.
    """
    return leer_frontmatter(ruta)[0]


def leer_frontmatter(ruta: str) -> tuple:
    """Devuelve `(metadatos, cuerpo)` de un fichero con cabecera `---`.

    Las fichas de agente (`agentes/pablito/pablito.md`, ver `core/agentes.py`) usan este formato.
    """
    meta: dict = {}
    try:
        with open(ruta, "r", encoding="utf-8", errors="ignore") as f:
            contenido = f.read()
    except Exception:
        return meta, ""

    # La cabecera se cierra con una línea `---` exacta, no con cualquier subcadena:
    # un `---` dentro de un valor no debe cortarla.
    limpio = contenido.lstrip()
    lineas = limpio.splitlines(True)
    if not lineas or lineas[0].strip() != "---":
        return meta, limpio
    cierre = next((i for i in range(1, len(lineas)) if lineas[i].strip() == "---"), None)
    if cierre is None:
        return meta, limpio

    for linea in lineas[1:cierre]:
        if ":" not in linea:
            continue
        clave, valor = linea.split(":", 1)
        meta[clave.strip().lower()] = valor.strip()

    # `enabled` se convierte a booleano: la cadena "false" es verdadera en Python.
    if "enabled" in meta:
        meta["enabled"] = str(meta["enabled"]).lower() == "true"
    return meta, "".join(lineas[cierre + 1:]).lstrip("\n")


def render_skill_card_html(name: str, file: str, description: str, body: str, metodo: str = "Seleccionada por el Coordinador Atlas",
                           compacta: bool = False) -> str:
    """Genera la tarjeta verde desplegable de Skill.

    Con `compacta`, una línea plegable como las acciones (`core.tool_call_view._render_block`),
    escapada y con alto máximo.
    """
    import html
    from core import tool_call_view as _vista
    if compacta:
        verbo, color = _vista._ACCIONES["read_file"]
        nombre = " ".join(str(name or file or "").split())
        datos = [f"Fichero: {file}" if str(file or "").strip() else "",
                 f"Descripción: {description}" if str(description or "").strip() else "",
                 str(metodo or "").strip()]
        cuerpo = "\n".join(d for d in datos if d) + "\n\n" + (body or "").strip()
        return _vista._render_block(f"tc{next(_vista._id_counter)}", f"{verbo} la habilidad de {nombre}",
                                    cuerpo.strip(), color)
    body_escaped = html.escape((body or "").strip())
    name_escaped = html.escape(str(name or file))
    desc_escaped = html.escape(str(description or "Sin descripción."))
    file_escaped = html.escape(str(file or ""))
    metodo_escaped = html.escape(str(metodo or "Inyectada"))
    return f"""<details style="cursor: pointer; outline: none; background: rgba(34, 197, 94, 0.05); border: 1px solid rgba(34, 197, 94, 0.2); border-radius: 8px; padding: 10px; margin: 6px 0; font-family: sans-serif;">
    <summary style="font-weight: 600; color: #22c55e; display: flex; align-items: center; gap: 6px; user-select: none; font-size: 12px;">
        <span>✓</span> Revisar SKILL.md de {name_escaped}
    </summary>
    <div style="margin-top: 8px; font-size: 11px; border-top: 1px solid var(--pane-border); padding-top: 8px; color: var(--text-sub); line-height: 1.4;">
        <strong>Estado:</strong> <span style="color: #22c55e; font-weight: bold;">Leído con éxito (Inyectada)</span><br>
        <strong>Archivo:</strong> {file_escaped}<br>
        <strong>Descripción:</strong> {desc_escaped}<br>
        <strong>Método:</strong> {metodo_escaped}<br>
        <div style="margin-top: 6px; font-weight: bold;">Contenido de la Skill:</div>
        <pre style="white-space: pre-wrap; font-family: monospace; background: rgba(0,0,0,0.05); padding: 8px; border-radius: 6px; margin-top: 4px; border: 1px solid var(--pane-border); max-height: 150px; overflow-y: auto; color: var(--text-main);">{body_escaped}</pre>
    </div>
</details>""".strip()


# PDF no está aquí: se hace escribiendo HTML, que activa las puertas web de `done` y necesita su
# sección del prompt.
SKILLS_DE_DOCUMENTO = frozenset({"docx_generation", "xlsx_generation", "pptx_generation"})


def clase_de_mision(skill_ids, con_manifiesto: bool = False, con_mcp: bool = False, encargo: str = "") -> str:
    """«documento» si todas las habilidades son Word, Excel o PowerPoint y el encargo no pide web,
    servidor ni programa; si no, cadena vacía. Sin habilidades, con manifiesto o MCP: vacía. El
    encargo solo la quita.
    """
    ids = {str(s).strip().lower() for s in (skill_ids or ()) if str(s).strip()}
    if con_manifiesto or con_mcp or not ids:
        return ""
    if not ids <= SKILLS_DE_DOCUMENTO:
        return ""
    return "" if _encargo_pide_algo_mas(encargo) else "documento"


# Frases que nombran una página de un documento, no una web: «que quepa en una página»,
# «el número de página». Se quitan antes de buscar una web.
_RE_PAGINA_DE_DOCUMENTO = re.compile(
    r"(?<![a-z])(?:(?:numer\w*|salto\w*|pie\w*|encabezado\w*|margen\w*|orientacion|tamano|final|principio"
    r"|mitad|cambio\w*) de|en (?:una|la|otra|esa|esta|cada|su)(?: (?:sola|misma|primera|ultima|segunda"
    r"|nueva|siguiente))?|por|cada|media|una sola|(?:la|una|otra) (?:primera|ultima|segunda|siguiente"
    r"|anterior|nueva|misma)) paginas?(?![a-z])")
# Servidores, programas y juegos: ni web ni documento.
_RE_ENCARGO_DE_PROGRAMA = re.compile(
    r"(?<![a-z])(?:servidor(?:es)?|server|apis?|apps?|aplicacion(?:es)? (?:web|movil|de escritorio)|backend"
    r"|bases? de datos|scripts?|(?:video)?juegos?|express|django|flask|fastapi|node(?:js)?|react|pygame)(?![a-z])")


def _encargo_pide_algo_mas(encargo: str) -> bool:
    """Si el encargo habla de una web, un servidor o un programa además del documento."""
    if not (encargo or "").strip():
        return False
    try:
        # Mismo detector de «encargo web» que la brújula (`mission_phases`); el import va dentro
        # para no cargarlo al importar.
        from os_agent.mission_phases import _RE_ENCARGO_WEB, _sin_tildes
    except Exception:
        return True  # Sin poder comprobarlo, se manda el prompt entero.
    bajo = _RE_PAGINA_DE_DOCUMENTO.sub(" ", _sin_tildes(encargo))
    return bool(_RE_ENCARGO_WEB.search(bajo) or _RE_ENCARGO_DE_PROGRAMA.search(bajo))


# Bloques `omitir_en: <clases>` o `solo_en: <clases>`: solo viajan en esas clases de misión.
# El fichero en disco se conserva entero.
_BLOQUE_DE_CLASE = re.compile(
    r"^<!-- (omitir_en|solo_en): ([a-z_, ]+) -->\n(.*?)^<!-- /\1 -->\n(\n?)", re.M | re.S)


def recortar_por_clase(texto: str, clase: str = "") -> str:
    """Texto de un prompt para una clase de misión: sin marcas ni bloques ajenos a esa clase."""
    def _sustituir(m):
        clases = {c.strip() for c in m.group(2).split(",") if c.strip()}
        dentro = bool(clase) and clase in clases
        queda = (not dentro) if m.group(1) == "omitir_en" else dentro
        if queda:
            return m.group(3) + m.group(4)
        # Quita la línea en blanco de después si ya hay una delante.
        return "" if m.string[max(0, m.start() - 2):m.start()] == "\n\n" else m.group(4)
    return _BLOQUE_DE_CLASE.sub(_sustituir, texto or "")


class PromptSelector:
    def __init__(self, prompts_dir: str):
        self.prompts_dir = os.path.abspath(prompts_dir)
        self.prompts = {}
        self.last_matched_skill_ids = []
        self._load_prompts()

    def _load_prompts(self):
        if not os.path.exists(self.prompts_dir):
            return
            
        for file in os.listdir(self.prompts_dir):
            # Los ficheros environment_* no son prompts de sistema: los sirve
            # get_environment_context según dónde corra la misión.
            if file.endswith(".md") and not file.startswith("environment_"):
                name = file[:-3]
                content = self._read_prompt(file)
                if content:
                    self.prompts[name] = content

    # Plantillas ya leídas, por ruta, con la marca (fecha, tamaño) del fichero.
    # Se releen solo si el fichero cambió. Es atributo de clase, no de instancia.
    _leidos: dict = {}

    def _read_prompt(self, filename: str) -> str:
        filepath = os.path.join(self.prompts_dir, filename)
        try:
            estado = os.stat(filepath)
        except OSError:
            return ""
        marca = (estado.st_mtime_ns, estado.st_size)
        guardado = PromptSelector._leidos.get(filepath)
        if guardado and guardado[0] == marca:
            return guardado[1]
        try:
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                texto = f.read()
        except Exception:
            return ""
        PromptSelector._leidos[filepath] = (marca, texto)
        return texto

    def get_available_skills_summary(self, clase: str = "") -> str:
        skills_dir = os.path.join(self.prompts_dir, "skills")
        if not os.path.exists(skills_dir):
            return "No hay habilidades adicionales registradas."

        # En misiones de documento solo se listan las de ofimática.
        solo = (SKILLS_DE_DOCUMENTO | {"pdf_generation"}) if clase == "documento" else None
        summary_lines = []
        for file in sorted(os.listdir(skills_dir)):
            if not file.endswith(".md"):
                continue
            # La cabecera la parsea `leer_frontmatter`, única fuente de este formato.
            # Sin cabecera la habilidad no se lista.
            meta, _cuerpo = leer_frontmatter(os.path.join(skills_dir, file))
            if not meta or meta.get("enabled") is False:
                continue
            skill_id = file[:-3]
            if solo is not None and skill_id.lower() not in solo:
                continue
            name = meta.get("name", skill_id)
            desc = meta.get("description", "Sin descripción.")
            summary_lines.append(f"- `{skill_id}` ({name}): {desc}")
        if solo is not None and summary_lines:
            summary_lines.append("- Para webs, servidores, juegos, MCP y auditorías hay más: `skill()` sin "
                                 "argumentos lista el catálogo entero.")
        return "\n".join(summary_lines) if summary_lines else "No hay habilidades adicionales registradas."

    def get_prompt_for_model(self, model_id: str, clase: str = "") -> str:
        # `clase` filtra con `clase_de_mision`; sin ella, prompt completo sin marcas.
        base = recortar_por_clase(self.prompts.get("default", ""), clase)
        if "{available_skills}" in base:
            try:
                summary = self.get_available_skills_summary(clase)
                base = base.replace("{available_skills}", summary)
            except Exception:
                pass
        return base

    def get_requested_skills(self, skills_list: list = None, gui=None) -> str:
        """Inyecta el cuerpo de las habilidades pedidas expresamente (`skills_list`).

        Es la única vía: el texto de la tarea no se coteja con keywords. Durante la misión, el
        agente las pide con `skill(name=...)`.
        """
        skills_dir = os.path.join(self.prompts_dir, "skills")
        # IDs de las habilidades inyectadas en la última llamada; leer como atributo, no del
        # retorno. Lo usa get_os_tools().
        if hasattr(sys.stdout, 'reconfigure'):
            try:
                sys.stdout.reconfigure(encoding='utf-8', errors='replace')
                sys.stderr.reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass

        self.last_matched_skill_ids = []
        if not os.path.exists(skills_dir) or not skills_list:
            return ""

        # Una cadena se trata como lista de ids separados por comas.
        # Los valores vacíos se descartan: "" casaría con cualquier id.
        if isinstance(skills_list, str):
            skills_list = skills_list.split(",")
        pedidas = {p for p in (str(s).strip().lower() for s in skills_list if s) if p}
        if not pedidas:
            return ""
        matched_instructions = []

        for file in sorted(os.listdir(skills_dir)):
            if not file.endswith(".md"):
                continue

            filepath = os.path.join(skills_dir, file)
            try:
                # Cabecera y cuerpo salen de `leer_frontmatter`, que parte por líneas: un
                # `---` dentro de un campo no corta la cabecera.
                meta, body = leer_frontmatter(filepath)
                if not meta:
                    continue

                is_enabled = meta.get("enabled") is not False
                name = meta.get("name", file[:-3])
                description = meta.get("description", "Sin descripción.")

                if not is_enabled:
                    try:
                        print(f"⚙️ [SKILLS] Analizando habilidad: {name} ({file})\n   ➔ ESTADO: Desactivada (✕ Deshabilitada en el gestor)")
                    except Exception:
                        pass
                    continue

                # Acepta el id o el nombre, también parcial: el modelo puede escribir
                # "docx" en vez de "docx_generation".
                skill_id = file[:-3].lower()
                name_lower = name.lower()
                should_inject = any(p in skill_id or p in name_lower for p in pedidas)

                if should_inject:
                    self.last_matched_skill_ids.append(skill_id)
                    matched_instructions.append(
                        f"🧠 [MEMORIA DE TRABAJO INYECTADA - SKILL: {name}]\n"
                        f"Propósito: {description}\n"
                        f"Directivas a seguir:\n{body.strip()}"
                    )
                    try:
                        from rich.console import Console
                        from rich.panel import Panel
                        Console().print(Panel(
                            f"[bold green]✓ Revisar SKILL.md de {name}[/bold green]\n"
                            f"[bold white]Archivo:[/] [cyan]{file}[/]\n"
                            f"[bold white]Descripción:[/] [dim]{description}[/]\n"
                            f"[bold white]Estado:[/] [bold green]Leído con éxito (Inyectada)[/]",
                            title="🧠 [bold green]SKILL CARGADA[/bold green]",
                            border_style="green"
                        ))
                    except Exception:
                        try:
                            print(f"[SKILL CARGADA] Revisar SKILL.md de {name} ({file})")
                        except Exception:
                            pass

                    if gui and hasattr(gui, "append_chat_signal"):
                        html_matched = render_skill_card_html(
                            name=name,
                            file=file,
                            description=description,
                            body=body,
                            metodo="Seleccionada por el Coordinador Atlas"
                        )
                        try:
                            gui.append_chat_signal.emit("system_skill", html_matched)
                        except Exception:
                            pass
            except Exception as e:
                try:
                    print(f"⚠️ [SKILLS ERROR] Fallo al procesar {file}: {e}")
                except Exception:
                    pass
                
        return "\n\n" + "\n\n".join(matched_instructions) if matched_instructions else ""

    def get_environment_context(self, working_dir: str, worktree: str, target: Optional[str] = None,
                                nodo: Optional[Any] = None, clase: str = "") -> str:
        """Entorno de la máquina donde corren las herramientas. `nodo`, si se pasa, manda: es el
        elegido al arrancar la misión. Una caída breve no lo cambia.
        """
        # Determinar si el objetivo es Windows (PC de usuario/temporal) o Linux (VPS)
        nodo_activo = nodo
        if nodo_activo is None:
            try:
                from core.node_manager import node_manager
                nodo_activo = node_manager.obtener_nodo_activo()
            except Exception:
                pass

        # `target` ("pc" | "vps") lo fija el orquestador. Sin él, manda el SO del nodo si está en
        # línea. Con `nodo`, su conexión no cuenta.
        nodo_dado = nodo is not None
        nodo_online = bool(nodo_activo and (nodo_dado or nodo_activo.online))
        remoto = False
        if target in ("cloud", "vps"):
            es_windows = (platform.system() == "Windows")
        elif target in ("pc", "local"):
            remoto = nodo_online
            es_windows = ("windows" in (getattr(nodo_activo, "os_info", "") or "").lower()) if nodo_online else (platform.system() == "Windows")
        elif nodo_online:
            remoto = True
            es_windows = ("windows" in (getattr(nodo_activo, "os_info", "") or "").lower())
        else:
            es_windows = (platform.system() == "Windows")

        nombre_template = "environment_windows.md" if es_windows else "environment_linux.md"
        template = self._read_prompt(nombre_template)
        if not template:
            template = self._read_prompt("environment_linux.md" if es_windows else "environment_windows.md")
        if not template:
            return f"\n[WARNING] {nombre_template} no encontrado en {self.prompts_dir}\n"
        # En misiones de documento se omiten las secciones de servidores,
        # instaladores y APIs (`clase_de_mision`).
        template = recortar_por_clase(template, clase)

        os_info = nodo_activo.os_info if remoto else f"{platform.system()} {platform.release()}"
        shell_info = "powershell" if es_windows else "bash"
        platform_info = f"Python {sys.version.split()[0]}" if not remoto else ("PowerShell + Python en la PC del usuario" if es_windows else "Bash + Python en la PC del usuario")
        python_exe = "python" if es_windows else "python3"
        # Fecha de hoy para el usuario, no para el servidor (que corre en UTC).
        try:
            from core.entorno import ahora_del_usuario
            today_date = ahora_del_usuario().strftime('%Y-%m-%d')
        except Exception:
            today_date = datetime.now().strftime('%Y-%m-%d')

        # El SO no basta para saber de quién es la máquina: el servidor y la PC pueden ser Windows.
        # Lo resuelve `core/entorno.py`.
        try:
            from core.entorno import equipo_de_la_mision
            equipo = equipo_de_la_mision(remoto, nodo_activo)
        except Exception:
            equipo = "esta misma máquina"

        replacements = {
            "{working_dir}": str(working_dir),
            "{worktree}": str(worktree),
            "{os_info}": os_info,
            "{shell_info}": shell_info,
            "{platform_info}": platform_info,
            "{python_exe}": python_exe,
            "{today_date}": today_date,
            "{equipo}": equipo
        }
        res = template
        for var_name, val in replacements.items():
            res = res.replace(var_name, val)

        if remoto:
            res += self._bloque_ejecucion_remota(nodo_activo, working_dir)
        return res

    @staticmethod
    def _bloque_ejecucion_remota(nodo, working_dir: str) -> str:
        """Hechos que cambian cuando las herramientas corren en la PC del usuario (Atlas Sentinel),
        no en el servidor.
        """
        software = ", ".join(str(s) for s in (getattr(nodo, "software_detectado", None) or [])) or "sin detectar"
        tipo = getattr(nodo, "tipo", "permanente")
        # `encerrado` lo declara el nodo y no es lo mismo que `temporal`.
        # Sin declaración vale `tipo == "temporal"`.
        encerrado = getattr(nodo, "encerrado", tipo == "temporal")
        limite_temporal = ""
        if encerrado:
            limite_temporal = (
                f"\n- Esta PC está **encerrada en su carpeta** ({getattr(nodo, 'tiempo_restante_str', '')}): solo puedes leer y "
                f"escribir dentro de `{working_dir}`; cualquier ruta fuera se rechaza. En `execute_command` y `mcp_call` "
                f"el ejecutable de la PC también rechaza rutas absolutas fuera del workspace, `..`, carpetas del usuario "
                f"(`$env:USERPROFILE`, `%APPDATA%`), el registro de Windows y comandos de administración del sistema "
                f"(schtasks, reg, net user, shutdown, diskpart…). No los intentes: usa solo la carpeta de trabajo."
            )
        elif tipo == "temporal":
            limite_temporal = (
                f"\n- Esta PC es un nodo **temporal sin encierro** ({getattr(nodo, 'tiempo_restante_str', '')}): el usuario "
                f"la conectó para que la manejes de verdad. Puedes abrir programas y ficheros fuera de la carpeta de trabajo "
                f"(Escritorio, Documentos) y cambiar lo que te pida de la pantalla, p. ej. duplicarla o extenderla al "
                f"proyector con `DisplaySwitch.exe /clone` o `/extend`. Nada que sobreviva a la sesión: nada de tareas "
                f"programadas ni autoarranque."
            )
        pantallas = getattr(nodo, "pantallas", 0) or 0
        if isinstance(pantallas, int) and pantallas > 1:
            limite_temporal += f"\n- Tiene **{pantallas} pantallas** conectadas (una suele ser el proyector)."
        return (
            f"\n\n---\n\n## 🖥️ ESTA MISIÓN SE EJECUTA EN LA PC DEL USUARIO (Atlas Sentinel)\n\n"
            f"- Máquina: **{getattr(nodo, 'nombre_visible', None) or getattr(nodo, 'name', 'PC')}** ({getattr(nodo, 'os_info', '')}). "
            f"`execute_command`, `read_file`, `write_file`, `append_file`, `edit_file_patch`, `apply_patch`, "
            f"`list_directory`, `grep`, `glob`, `create_workspace` y `mcp_call` actúan **allí**, no en el servidor.\n"
            f"- Tu carpeta de trabajo en la PC es `{working_dir}`. Usa **rutas relativas**; nunca rutas absolutas del servidor "
            f"ni de `workspace/` del VPS.\n"
            f"- **El CWD no persiste entre comandos** en la PC: cada `execute_command` arranca en la carpeta de trabajo. "
            f"Usa el parámetro `workdir` en vez de `cd`.\n"
            f"- `run_in_background: true` lanza el proceso desprendido en la PC y te devuelve su PID; su salida y su "
            f"código de salida quedan en un registro que puedes leer con `read_file`. Es para servidores y procesos "
            f"con bucle propio, NO para un instalador (ese termina: va en primer plano, se espera y se comprueba su "
            f"código y su log). Comprueba además que funciona con otro comando (puerto, proceso, petición HTTP).\n"
            f"- Las aplicaciones de escritorio (Blender, Packet Tracer, navegador, editores) se abren en la pantalla del usuario "
            f"con `Start-Process`. Es una PC real con sesión de usuario: no cierres sesión, no reinicies, no cambies configuración del sistema "
            f"que no te hayan pedido.\n"
            f"- Software detectado en la PC: {software}.\n"
            f"- Los MCP registrados con `cwd` de Windows viven en esa PC: `mcp_call` los ejecuta allí.\n"
            f"- Los documentos de la PC se trabajan con sus herramientas de siempre: `abrir_documento` (un PDF, un Word, "
            f"una CAPTURA .png que quieras mirar), `editar_documento`, `compile_html_to_pdf`, `compile_json_to_docx`, `compile_docx_to_pdf`, "
            f"`compile_json_to_xlsx`, `compile_yaml_to_pptx` y `compile_json_to_project` leen el fichero de la PC (y las "
            f"imágenes que cite), lo trabajan en el servidor y dejan el resultado EN LA PC, con sus fotos. No te escribas "
            f"scripts para leer un PDF, mirar una imagen (OCR) ni compilar con Chrome: usa esas. `generate_image` también "
            f"llega a la PC. `take_web_screenshot`, `inspect_web`, `webfetch` y `websearch` corren en el servidor.\n"
            f"- Los documentos que el usuario haya enviado están en el servidor, no en la PC: si los necesitas allí, "
            f"léelos y escríbelos tú (`read_file` no los verá en la PC).{limite_temporal}\n"
        )

def detect_environment() -> dict:
    """Detecta el sistema operativo, el shell y los runtimes disponibles."""
    os_name = platform.system()
    python_version = platform.python_version()
    
    if os_name == "Windows":
        shell = "PowerShell"
    else:
        shell = os.environ.get("SHELL", "/bin/sh")
        
    runtimes = {}
    for cmd in ["python", "python3", "node", "npm", "dotnet", "java", "docker", "git", "curl"]:
        runtimes[cmd] = shutil.which(cmd) is not None
        
    return {
        "os": os_name,
        "shell": shell,
        "python_version": python_version,
        "runtimes": runtimes,
        "architecture": platform.machine(),
    }

class HardValidator:
    """Validación determinista basada en evidencia del sistema. Expone `check_log_errors`."""
    def __init__(self, workspace_dir: str = None):
        self.workspace_dir = workspace_dir or os.path.abspath(os.path.join(os.getcwd(), "workspace"))

    def check_log_errors(self, log_filepath: str, desde_byte: int = 0) -> dict:
        """Busca errores en el log de fondo desde `desde_byte` (bytes); lo anterior no se reporta.
        El corte se mide justo antes de ejecutar la acción, así que solo se mira lo que ella
        produjo.
        """
        if not os.path.exists(log_filepath):
            return {"exito": True, "detalles": "No hay log de fondo."}
        try:
            # Lee en binario y decodifica con errors="ignore": `desde_byte` es un
            # desplazamiento en bytes y puede caer a mitad de un carácter multibyte.
            with open(log_filepath, "rb") as f:
                if desde_byte:
                    f.seek(desde_byte)
                content = f.read().decode("utf-8", errors="ignore")
            if not content.strip():
                return {"exito": True, "detalles": "Sin salida nueva en el log."}
            error_patterns = [
                "traceback (most recent call last)",
                "address already in use",
                "port already in use",
                "modulenotfounderror",
                "importerror",
                "syntaxerror",
                "permissionerror",
                "runtimeerror",
                "failed to bind"
            ]
            for pattern in error_patterns:
                if pattern in content.lower():
                    lines = content.split("\n")
                    context = "\n".join(lines[-10:])
                    return {"exito": False, "error": f"Excepción en log ({pattern}):\n{context}"}
            return {"exito": True, "detalles": "Log sin errores conocidos."}
        except Exception as e:
            return {"exito": True, "detalles": f"Fallo al leer log: {e}"}
