"""Orquestador del Agente OS: ejecuta misiones con validación, permisos y compilación de documentos."""

import os
import sys
import time
import asyncio
import logging
import json
import re
import unicodedata
import platform
import shutil
import subprocess
import urllib.parse
import urllib.request
from enum import Enum
from typing import Dict, Any, Optional, Tuple
from rich.console import Console, Group
from rich.panel import Panel
from rich.rule import Rule
from rich.markup import escape
from rich.syntax import Syntax
from rich import box

from os_agent.validator import (
    Permission,
    PermissionAction,
    PromptSelector,
    clase_de_mision,
    detect_environment,
    HardValidator
)
from os_agent.tool_schemas import (
    get_os_tools, COMANDO_GENERICO, COMANDOS_DIFERIDOS, desenvolver_comando, esquema_de_comando,
)
from os_agent.mission_setup import (
    decide_execution_strategy,
    extract_ports,
    load_instruction_files,
    normalizar_nombre_carpeta,
    resolve_master_plan,
    resolve_workspace_dir,
)
from os_agent.session import MissionAnchor, TurnBudget, cola_de_lectura_parcial
# `_INICIO_DE_COMANDO` ancla una orden al principio del comando, tras encadenamientos, variables de
# entorno y lanzadores.
from os_agent.mission_phases import _INICIO_DE_COMANDO
from os_agent.session import sin_secretos
from os_agent.perimeter import (RULES_FILENAME, Perimeter, Zone, borra_a_ciegas, command_verb_class,
                                es_secreto, load_perimeter_rules)
# `_PROCESS`: verbos que terminan procesos. El perímetro los usa para clasificar comandos.
from os_agent.perimeter import _PROCESS
# `_FORMA_DE_RUTA` y `_normalizar_lote` viven en tool_registry. La puerta de permisos debe
# interpretar los argumentos igual que el handler que los usa.
from os_agent.tool_registry import CLAVES_DE_DESTINO, envolver_con_codigo_de_salida, _FORMA_DE_RUTA, _normalizar_lote, _record
from os_agent.review_queue import ReviewQueue
from os_agent.permissions import (
    Decision,
    PermissionMode,
    PermissionPolicy,
    PermissionRequest,
    RiskLevel,
    alcance_de_la_peticion,
    etiqueta_de_alcance,
    mode_for_execution,
    prefijo_de_comando,
    prefijo_dicho,
)
from core.api_client import sanear_surrogates
from core.config import nombre_del_usuario

console = Console()
logger = logging.getLogger("atlas")

# Comando detenido por agotar su tiempo, no por fallar. Es el código que usa `timeout` en Unix: el
# proceso seguía vivo.
CODIGO_TIMEOUT = 124

# Al adivinar la ruta por el nombre de la clave, un valor cuenta solo si tiene forma de ruta:
# "red-social-facebook" no; "src/app.py", sí.

# Claves que nunca son una ruta, aunque su nombre lo sugiera: llevan el contenido que el agente
# quiere escribir.
_CLAVES_DE_CONTENIDO = frozenset({
    "content", "body", "text", "data", "patch", "find_content", "replace_content",
    "raw_arguments", "summary", "prompt", "command",
})

# Código 124 de timeout: en un programa con bucle propio (juego, servidor) indica que arrancó, no
# que falle.
AVISO_TIMEOUT = (
    "El comando seguía ejecutándose al agotarse el tiempo y se detuvo ahí. "
    "Eso NO significa que esté roto. Si es un programa con bucle propio —un "
    "juego, una app con ventana, un servidor— nunca devuelve el control: "
    "acabar así es lo normal y demuestra que arrancó. Para verlo funcionar de "
    "verdad, relánzalo con `run_in_background: true`; no lo trates como un "
    "fallo que arreglar. Si en cambio esperaba una confirmación (pip, npm, "
    "git), pásale la flag que la suprime (-y, --yes, --force)."
)

# En un instalador, el 124 significa que quedó a medias y no es un éxito. Para servidores y juegos,
# ver AVISO_TIMEOUT.
AVISO_INSTALADOR_TIMEOUT = (
    "El instalador seguía corriendo al agotarse el tiempo (124): NO llegó a "
    "terminar, se quedó a medias. Eso NO es un éxito. Vuélvelo a lanzar con un "
    "`timeout` mayor (p. ej. 600) y en modo silencioso; comprueba su código de "
    "salida y su log antes de darlo por instalado. Repetirlo con más plazo es lo "
    "que se te pide, no es un bucle."
)

# Admite coma o comilla antes, porque `-ArgumentList` une los argumentos con ellas.
# `/S` solo en mayúscula: en minúscula es el de `dir`.
_MODIF_SILENCIO = (
    r"[\s'\",]"
    r"(?:/(?-i:S)|/VERYSILENT|/SILENT|/qn|/quiet|/passive|/norestart)"
    r"\b"
)

# Un instalador cuenta solo en posición de orden (`_INICIO_DE_COMANDO`):
# `Get-FileHash x.msi` no es una instalación.
_PATRON_INSTALADOR_ORDEN = re.compile(
    _INICIO_DE_COMANDO + r"(?:"
    r"[\w.\-]*\.msi\b"
    r"|[\w.\-]*(?:setup|install|installer|vc_?redist)[\w.\-]*\.exe\b"
    r"|msiexec(?:\.exe)?\b"
    r"|winget\s+(?:install|upgrade)\b"
    r"|(?:choco|scoop)\s+(?:install|upgrade)\b"
    r"|(?:python3?\s+-m\s+)?pip3?\s+install\b"
    r"|pnputil(?:\.exe)?\b\s*/(?:add-driver|i)\b"
    r"|dism(?:\.exe)?\b[^\n;&|]*?/add-(?:driver|package)\b"
    r"|Add-WindowsDriver\b"
    r"|Add-Appx(?:Provisioned)?Package\b"
    r")",
    re.IGNORECASE,
)
# Un `.exe`/`.msi` con modo de silencio conocido, en cualquier parte de la línea.
# Exige el ejecutable: sin él, `dir /S` pasaría por instalador.
_PATRON_INSTALADOR_SILENCIO = re.compile(
    r"(?:[\w.\-]+\.(?:exe|msi)|msiexec(?:\.exe)?|Start-Process)\b[^\n]*?"
    + _MODIF_SILENCIO,
    re.IGNORECASE,
)
# Arranca un programa que puede quedarse vivo. Evita tomar por instalación pura un
# `pip install … && python juego.py`: su 124 es ambiguo.
_PATRON_ARRANCA_PROGRAMA = re.compile(
    _INICIO_DE_COMANDO + r"(?:"
    r"(?:python3?|py)(?:\.exe)?\s+(?:-\S+\s+)*[\w./\\-]+\.py\b"
    r"|node(?:\.exe)?\s+(?:-\S+\s+)*[\w./\\-]+\.(?:js|mjs|cjs)\b"
    r"|[\w.\-]+\.exe\b"
    r")",
    re.IGNORECASE,
)


def _es_instalador_bruto(s: str) -> bool:
    """¿El texto, tal cual, es una invocación de instalador? (Sin mirar cadenas.)"""
    return bool(_PATRON_INSTALADOR_ORDEN.search(s) or _PATRON_INSTALADOR_SILENCIO.search(s))


def es_comando_instalador(cmd: str) -> bool:
    """Indica si el comando instala en silencio y devuelve el control: instalador en orden,
    gestor o `.exe`/`.msi` con modo silencioso. No si solo nombra el fichero ni
    `pip install … && python juego.py`.
    """
    if not cmd:
        return False
    if not _es_instalador_bruto(cmd):
        return False
    for tramo in re.split(r"&&|\|\||[;&|]", cmd):
        t = tramo.strip()
        if not t or _es_instalador_bruto(t):
            continue
        if _PATRON_ARRANCA_PROGRAMA.search(t):
            return False
    return True


# El recordatorio va en el resultado de la herramienta: la descripción se lee al
# empezar y pierde peso con los turnos.
PISTA_LECTURA_AGRUPADA = (
    "💡 Puedes pedir varios de estos archivos en el MISMO turno —una llamada a "
    "`read_file` por archivo, todas en la misma respuesta— en vez de gastar un "
    "turno por archivo. Agrupa los de ~150 líneas o menos; los más largos, por "
    "partes con `start_line`/`end_line`."
)

# Herramientas que cuentan como avance de la lista de tareas. Leer, listar o buscar no cuentan.
_PROGRESO_DE_LISTA = ("write_file", "append_file", "edit_file_patch",
                      "apply_patch", "execute_command")

# Techo para contar líneas al listar. Por encima, el listado de una carpeta
# grande se convertiría en leerse el disco entero.
_MAX_BYTES_PARA_CONTAR = 2 * 1024 * 1024


def _medida_de_archivo(entry) -> str:
    """Devuelve el peso del archivo y, si es texto, sus líneas.

    El texto se decide leyendo el contenido, no la extensión: un byte nulo en la cabecera
    marca un binario.
    """
    try:
        tamano = entry.stat(follow_symlinks=False).st_size
    except Exception:
        return "desconocido"
    if tamano > _MAX_BYTES_PARA_CONTAR:
        return f"{tamano} B"
    try:
        with open(entry.path, "rb") as f:
            datos = f.read()
    except Exception:
        return f"{tamano} B"
    if b"\x00" in datos[:8192]:
        return f"{tamano} B"
    lineas = datos.count(b"\n") + (0 if not datos or datos.endswith(b"\n") else 1)
    return f"{tamano} B · {lineas} líneas"


def _cuantos_dentro(ruta: str) -> str:
    """Cuántos elementos tiene una carpeta.

    El tamaño no sirve para saber si está vacía: un directorio pesa 0 B.
    """
    try:
        n = sum(1 for _ in os.scandir(ruta))
    except OSError:
        return "sin acceso"
    return "vacía" if n == 0 else f"{n} elemento{'s' if n != 1 else ''}"


# Clases auxiliares de `compile_json_to_docx`.
class CompilationError(Enum):
    """Clasificación estructurada de errores de compilación."""
    FILE_NOT_FOUND = "JSON_001"
    INVALID_JSON = "JSON_002"
    SCHEMA_MISMATCH = "JSON_003"
    PERMISSION_DENIED = "IO_001"
    INVALID_PATH = "PATH_001"
    UNKNOWN = "UNKNOWN"

class JSONRepair:
    """Herramienta modular para reparar JSON defectuoso."""
    @staticmethod
    def repair(raw_content: str, deshacer_dobles: bool = True) -> str:
        # Deshacer las comillas escapadas dobles rompe una cadena válida que acaba en barra; por
        # eso `cargar` prueba antes sin este paso.
        s = raw_content.replace('\\\\"', '\\"') if deshacer_dobles else raw_content
        in_string = False
        escaped = False
        result = []
        for char in s:
            if char == '"' and not escaped:
                in_string = not in_string
                result.append(char)
            elif char == '\\' and in_string:
                escaped = not escaped
                result.append(char)
            else:
                if in_string:
                    if char == '\n':
                        result.append('\\n')
                    elif char == '\r':
                        result.append('\\r')
                    elif char == '\t':
                        result.append('\\t')
                    elif ord(char) < 32:
                        pass
                    else:
                        result.append(char)
                else:
                    result.append(char)
                escaped = False
        return "".join(result)

    @staticmethod
    def cargar(abs_json: str, cierre: str) -> tuple:
        """Lee la especificación y la repara si hace falta: `(datos, None)` o `(None, "[ERROR]
        ...")`.

        Repara sin deshacer `\\"` salvo que haga falta: una ruta que acaba en barra no debe
        romperse.
        """
        try:
            with open(abs_json, "r", encoding="utf-8") as f:
                raw_content = f.read()
        except Exception as e:
            return None, f"[ERROR] Falló la lectura o decodificación del archivo JSON: {e}"
        return JSONRepair.cargar_texto(raw_content, cierre)

    @staticmethod
    def cargar_texto(raw_content: str, cierre: str) -> tuple:
        """Como `cargar`, pero sobre texto ya leído: las especificaciones que llegan por el túnel
        se reparan igual.
        """
        if raw_content.startswith("\ufeff"):
            raw_content = raw_content[1:]
        try:
            return json.loads(raw_content), None
        except Exception as e:
            e_first = e
        e_repair = None
        for deshacer_dobles in (False, True):
            try:
                return json.loads(JSONRepair.repair(raw_content, deshacer_dobles)), None
            except Exception as e:
                # Se informa el primer error (el de la carga sin reparar), no el de la reparación.
                e_repair = e_repair or e
        msg = str(e_first)
        donde = f"línea {getattr(e_first, 'lineno', '?')}, col {getattr(e_first, 'colno', '?')}"
        if "Extra data" in msg:
            hint = (
                "Datos extra después del cierre del JSON.\n"
                "   CAUSA: Se usó write_file con el JSON CERRADO y luego append_file añadió contenido DESPUÉS del cierre.\n"
                "   SOLUCIÓN: En el primer write_file deja el JSON ABIERTO (sin '}}' final) y ciérralo solo en el ÚLTIMO append_file."
            )
        elif "Expecting ',' delimiter" in msg or "Expecting ':' delimiter" in msg:
            hint = f"Falta una coma o dos puntos en el JSON ({donde})."
        elif "Unterminated string" in msg:
            hint = f"Cadena de texto sin cerrar en el JSON ({donde})."
        else:
            hint = msg
        return None, (
            f"[ERROR] El archivo JSON tiene errores de sintaxis y no pudo ser reparado.\n"
            f"   {hint}\n"
            f"   Error original: {e_first}\n"
            f"   Error post-reparación: {e_repair}\n"
            f"   {cierre}"
        )

class JSONValidator:
    """Validación estructurada del esquema JSON."""
    REQUIRED_KEYS = {"elements"}
    VALID_ELEMENT_TYPES = {
        "cover_page", "heading", "paragraph", 
        "table", "image", "page_break", "signature_block"
    }
    
    @classmethod
    def validate_schema(cls, json_data: Dict[str, Any]) -> Tuple[bool, str]:
        if not isinstance(json_data, dict):
            return False, "El JSON debe ser un objeto raíz (un diccionario)."
        
        if cls.REQUIRED_KEYS - set(json_data.keys()):
            missing = cls.REQUIRED_KEYS - set(json_data.keys())
            legacy_hint = ""
            if "sections" in json_data:
                legacy_hint = (
                    "\n💡 Detectamos que usó la clave 'sections' en la raíz. "
                    "Reestructure el JSON para usar 'elements' como lista principal."
                )
            return (
                False, 
                f"Faltan claves obligatorias en el JSON: {', '.join(missing)}.{legacy_hint}"
            )
        
        elements = json_data.get("elements", [])
        if not isinstance(elements, list):
            return False, "La clave 'elements' debe ser una lista (array)."
        
        if not elements:
            return False, "La lista 'elements' no puede estar vacía."
        
        # Los tipos válidos salen de `TIPOS_DE_BLOQUE` del generador: una lista copiada aquí se
        # desincronizaría.
        try:
            from herramientas.generador_docx import TIPOS_DE_BLOQUE as validos
            validos = set(validos)
        except Exception:
            validos = cls.VALID_ELEMENT_TYPES
        invalid_types = []
        for idx, elem in enumerate(elements):
            if isinstance(elem, dict) and "type" in elem:
                if elem["type"] not in validos:
                    invalid_types.append(
                        f"  - Elemento [{idx}] tipo desconocido: '{elem['type']}'. "
                        f"Valores válidos: {', '.join(sorted(validos))}"
                    )
            elif not isinstance(elem, dict):
                invalid_types.append(f"  - Elemento [{idx}] no es un objeto válido.")
        
        if invalid_types:
            return False, "Tipos de elementos no válidos en el esquema:\n" + "\n".join(invalid_types)
        
        return True, ""
    
    @classmethod
    def get_schema_hint(cls) -> str:
        return """
Ejemplo de estructura JSON válida:
{
  "settings": {
    "estilo": "moderno",
    "papel": "carta"
  },
  "elements": [
    { "type": "cover_page", "title": "Título", "subtitle": "Subtítulo" },
    { "type": "toc" },
    { "type": "heading", "level": 1, "text": "Sección 1" },
    { "type": "paragraph", "text": "Cuerpo del texto con **negrita** en línea..." },
    { "type": "list", "items": ["Primer punto", "Segundo punto"] }
  ]
}
Bloques: los de la habilidad docx_generation (también list, toc, callout, kpis, section_break, columns y references).
"estilo" elige el aspecto según el tipo de documento: corporativo, moderno, elegante, minimalista, creativo o apa.
Para escribir con el diseño de un documento o plantilla dados: "settings": {"plantilla": "base.docx"}. Marca de agua
solo si la piden.

👉 Corrige directamente el archivo .json con write_file (o edit_file_patch si ya lo leíste) y vuelve a
llamar a comando(nombre="compile_json_to_docx", ...). No hace falta ejecutar nada ni regenerar el archivo con un script Python."""

class DocxCompiler:
    """Orquestador principal de compilación JSON → DOCX."""
    def __init__(self, orchestrator, project_root: str = None):
        self.orchestrator = orchestrator
        self.project_root = project_root or os.path.abspath(os.getcwd())
        self._ensure_generator_available()
    
    def _ensure_generator_available(self) -> None:
        if self.project_root not in sys.path:
            sys.path.insert(0, self.project_root)
            
    def _resolve_paths(self, json_path: str, docx_path: str) -> Tuple[str, str]:
        abs_json = self.orchestrator._resolve_path(json_path)
        abs_docx = self.orchestrator._resolve_path(docx_path)
        return abs_json, abs_docx
    
    def compile(self, json_path: str, docx_path: str) -> Dict[str, Any]:
        result = {
            "success": False,
            "message": "",
            "error_code": None,
            "file_size_kb": None
        }
        
        try:
            abs_json, abs_docx = self._resolve_paths(json_path, docx_path)
        except ValueError as e:
            result["error_code"] = CompilationError.INVALID_PATH.value
            result["message"] = f"[ERROR] Ruta no permitida: {e}"
            return result
        except Exception as e:
            result["error_code"] = CompilationError.INVALID_PATH.value
            result["message"] = f"[ERROR] No se pudieron resolver las rutas: {e}"
            return result
            
        if not os.path.isfile(abs_json):
            result["error_code"] = CompilationError.FILE_NOT_FOUND.value
            result["message"] = f"[ERROR] El archivo JSON de especificación '{json_path}' no existe."
            return result
            
        try:
            os.makedirs(os.path.dirname(abs_docx), exist_ok=True)
        except PermissionError:
            result["error_code"] = CompilationError.PERMISSION_DENIED.value
            result["message"] = f"[ERROR] Permiso denegado al crear el directorio de destino para '{docx_path}'."
            return result
            
        json_data, error_json = JSONRepair.cargar(
            abs_json,
            "Asegúrese de escribir un JSON válido con todas las comillas internas escapadas (\\\") "
            "y los saltos de línea dentro de texto escapados como \\\\n.")
        if error_json:
            result["error_code"] = CompilationError.INVALID_JSON.value
            result["message"] = error_json
            return result

        is_valid, validation_msg = JSONValidator.validate_schema(json_data)
        if not is_valid:
            result["error_code"] = CompilationError.SCHEMA_MISMATCH.value
            result["message"] = f"[ERROR] Schema JSON inválido:\n{validation_msg}\n{JSONValidator.get_schema_hint()}"
            return result

        try:
            import inspect as _inspect
            from herramientas.generador_docx import build_docx_from_json
            # `base_dir` es la carpeta de la especificación: plantillas e imágenes con ruta
            # relativa se buscan junto a ella, no en el directorio de arranque.
            if "base_dir" in _inspect.signature(build_docx_from_json).parameters:
                doc = build_docx_from_json(json_data, base_dir=os.path.dirname(abs_json))
            else:
                doc = build_docx_from_json(json_data)
            doc.save(abs_docx)
        except PermissionError:
            result["error_code"] = CompilationError.PERMISSION_DENIED.value
            result["message"] = f"[ERROR] Permiso denegado al escribir el archivo Word '{docx_path}'."
            return result
        except Exception as e:
            result["error_code"] = CompilationError.UNKNOWN.value
            result["message"] = f"[ERROR] Falló la conversión de JSON a Word durante la compilación: {e}"
            return result
            
        abrir = getattr(self.orchestrator, "_abrir_para_el_usuario", None)
        abierto = bool(abrir(abs_docx)) if callable(abrir) else False

        result["success"] = True
        size_bytes = os.path.getsize(abs_docx)
        result["file_size_kb"] = size_bytes / 1024
        result["message"] = (f"[SUCCESS] Documento Word generado correctamente en '{docx_path}' "
                             f"({result['file_size_kb']:.1f} KB)"
                             + (" y abierto automáticamente." if abierto else "."))
        if hasattr(self.orchestrator, "_registrar_documento_generado"):
            self.orchestrator._registrar_documento_generado(abs_docx)
        return result

# Las palabras de respuesta viven en un solo sitio: con dos listas, una palabra que una
# acepta y la otra no se traga la respuesta sin autorizar nada.
PALABRAS_DE_SIEMPRE = ("siempre", "auto", "todos", "todas", "all", "always")
PALABRAS_DE_SI = ("si", "yes", "claro", "procede", "dale", "permitir", "ok",
                  "go", "adelante", "ejecutar", "hacer", "permitido", "aprobado",
                  "s", "y",
                  # Las palabras de sí se comparan completas, no como subcadena: "ok" o "proced"
                  # dentro de otra palabra no cuentan.
                  "okay", "okey", "oki", "proceda", "procedamos", "proceder",
                  "permito", "permitelo")
PALABRAS_DE_NO = ("no", "denegar", "cancelar", "deny", "nunca", "abortar", "n")

# Las de una letra son atajos de teclado: valen solo si son toda la respuesta.
# Dentro de una frase, la «y» de «espera y te digo» no es un sí.
ATAJOS_DE_UNA_LETRA = {"a": "auto", "s": "allow", "y": "allow", "n": "deny"}

# Frases hechas: se buscan en el texto entero, no palabra a palabra.
FRASES_DE_SIEMPRE = ("de ahora en adelante", "autoriza todo", "autorizalo todo",
                     "aprobar todo", "aprueba todo", "apruebalo todo")
FRASES_DE_NO = ("ni de broma", "ni hablar", "ni loco", "de ninguna manera",
                "para nada", "en absoluto")
FRASES_DE_SI = ("si claro", "de acuerdo", "esta bien")

# Un «siempre» con condición o acotado a esta vez no es permiso permanente: la condición
# no se puede comprobar. Sin un sí claro, no hay permiso.
CONDICIONALES = ("siempre que", "siempre y cuando", "mientras no", "solo si",
                 "solo esta vez", "solo por esta vez", "por esta vez", "solo una vez")

# Opciones numeradas del aviso: «1 sí · 2 siempre <prefijo> · 3 no».
# Valen solas o como «la 2» o «opción 3»; dentro de una frase, no.
NUMEROS_DE_PERMISO = {"1": "allow", "2": "auto", "3": "deny"}

# Se guarda en las reglas del proyecto (`_guardar_regla_del_proyecto`). Sin «sí» o
# «siempre» delante, «en este proyecto» no concede nada.
FRASES_DE_PROYECTO = ("en este proyecto", "para este proyecto", "de este proyecto", "en el proyecto")

_ANTES_DEL_NUMERO = ("la", "el", "opcion", "numero")

# Lo que cuenta como respuesta a un permiso; «a» es atajo de «auto», «n» de «no».
PALABRAS_DE_PERMISO = frozenset(
    PALABRAS_DE_SIEMPRE + PALABRAS_DE_SI + PALABRAS_DE_NO + ("a",) + tuple(NUMEROS_DE_PERMISO))
FRASES_DE_PERMISO = FRASES_DE_SIEMPRE + FRASES_DE_SI + FRASES_DE_NO


def _numero_elegido(palabras: list) -> str:
    """Número de opción que es toda la respuesta («2», «la 2», «opción 2»), o cadena vacía.

    En «son 2 archivos» el 2 no elige nada.
    """
    if len(palabras) == 1 and palabras[0].isdigit():
        return palabras[0]
    if len(palabras) == 2 and palabras[0] in _ANTES_DEL_NUMERO and palabras[1].isdigit():
        return palabras[1]
    return ""


def _resto_tras_siempre(texto: str) -> str:
    """Lo que el usuario escribió tras «siempre», sin el alcance de proyecto ni el relleno:
    «siempre para npm run en este proyecto» da "npm run". Lo valida `permissions.prefijo_dicho`.
    """
    m = re.search(r"\bsiempre\b", texto or "", re.IGNORECASE)
    if not m:
        return ""
    resto = re.sub(r"(?is)\b(?:en|para|de)\s+(?:este|el)\s+proyecto\b.*$", "", texto[m.end():])
    resto = resto.strip().strip(" \t\r\n.,;:!?¡¿\"'`«»“”")
    resto = re.sub(r"(?i)^(?:(?:para|con|el|los|las|la|de|a|que|sea|comando|comandos|orden)\s+)+", "", resto)
    return resto.strip().strip("\"'`«»“”").strip()


def _sin_tildes(texto: str) -> str:
    import unicodedata
    plano = unicodedata.normalize("NFD", (texto or "").strip().lower())
    return "".join(c for c in plano if unicodedata.category(c) != "Mn")


def _suena_a_permiso(texto: str) -> bool:
    """Indica si un mensaje contesta a una petición de permiso. Es el filtro de
    `GestorDeTareas.preguntar_al_usuario`.

    Normaliza como `_palabras_de_la_respuesta`: ambos deben ver la misma frase.
    """
    palabras, frase = _palabras_de_la_respuesta(texto)
    if not palabras:
        return False
    if _numero_elegido(palabras) in NUMEROS_DE_PERMISO:
        return True
    if len(palabras) == 1:
        return palabras[0] in PALABRAS_DE_PERMISO
    if any(f in frase for f in FRASES_DE_PERMISO):
        return True
    # Las letras sueltas valen solo si son toda la respuesta.
    # Dentro de una frase se ignoran: «espera y te digo» no contesta a un permiso.
    return any(p in PALABRAS_DE_PERMISO for p in palabras if len(p) > 1)


def _palabras_de_la_respuesta(texto: str):
    """Devuelve las palabras y la frase limpia, sin tildes ni puntuación.
    La puntuación pasa a espacios antes de partir: un `.split()` pelado dejaría «no,» sin
    reconocer.
    """
    plano = _sin_tildes(texto)
    palabras = "".join(c if c.isalnum() else " " for c in plano).split()
    return palabras, " ".join(palabras)


def _leer_respuesta_de_permiso(texto: str) -> str:
    """Devuelve "allow", "auto" (esta misión), "proyecto" (guardado), "deny" o "confuso".

    La negación gana siempre. «Siempre» solo vale como palabra, sin condiciones. "confuso" no
    autoriza.
    """
    palabras, frase = _palabras_de_la_respuesta(texto)
    if not palabras:
        return "confuso"
    if len(palabras) == 1 and palabras[0] in ATAJOS_DE_UNA_LETRA:
        return ATAJOS_DE_UNA_LETRA[palabras[0]]
    numero = _numero_elegido(palabras)
    if numero:
        # Un número que no es una opción del aviso no autoriza nada.
        return NUMEROS_DE_PERMISO.get(numero, "confuso")

    utiles = [p for p in palabras if len(p) > 1]

    # Negación: se evalúa primero y gana.
    if any(p in PALABRAS_DE_NO for p in utiles) or any(f in frase for f in FRASES_DE_NO):
        return "deny"

    # «siempre» concede solo sin condiciones (alcance de misión o de proyecto).
    if not any(c in frase for c in CONDICIONALES):
        siempre = any(p in PALABRAS_DE_SIEMPRE for p in utiles) or any(f in frase for f in FRASES_DE_SIEMPRE)
        if any(f in frase for f in FRASES_DE_PROYECTO) and (
                siempre or any(p in PALABRAS_DE_SI for p in utiles) or any(f in frase for f in FRASES_DE_SI)):
            return "proyecto"
        if siempre:
            return "auto"

    if any(p in PALABRAS_DE_SI for p in utiles) or any(f in frase for f in FRASES_DE_SI):
        return "allow"

    return "confuso"


# Envíos de permiso por WhatsApp en curso: sin referencia, el recolector de asyncio puede
# descartar la tarea a medias.
_PERMISOS_EN_VUELO: set = set()


def _si_el_permiso_no_salio(envio) -> None:
    """Deja constancia si la petición de permiso no llegó a WhatsApp; sin ese registro, el
    usuario no sabría que espera su permiso.
    """
    _PERMISOS_EN_VUELO.discard(envio)
    if envio.cancelled():
        return
    fallo = envio.exception()
    if fallo is not None or envio.result() is False:
        logger.warning(f"[Permiso] La petición de autorización no salió por WhatsApp: "
                       f"{fallo or 'el motor no confirmó el envío'}")


def _opciones_validas(valor) -> list:
    """Las `opciones` de una `question`, limpias: textos cortos, sin repetir, hasta 8.

    Acepta texto JSON o una opción por línea; cualquier otro valor, incluido `null`,
    significa sin opciones.
    """
    if isinstance(valor, str):
        try:
            valor = json.loads(valor)
        except Exception:
            valor = re.split(r"\r?\n|\|", valor)
    if not isinstance(valor, (list, tuple)):
        return []
    limpias = []
    for v in valor:
        if isinstance(v, dict):
            v = v.get("texto") or v.get("text") or v.get("label") or ""
        t = " ".join(str(v or "").split())[:120]
        if t and t not in limpias:
            limpias.append(t)
    return limpias[:8]


# Nota de riesgo de `_assess_permission_request`:
# va entre corchetes al final de la descripción.
_NOTA_DE_RIESGO_RE = re.compile(
    r"\s\[((?:MODERADO|CRÍTICO|FUERA DEL PERÍMETRO|BORRA|NO TE BORRAS).*)\]\s*$", re.DOTALL)
_SUFIJO_CRITICO = " (Acción crítica: requiere aprobación obligatoria)"


def _partes_de_la_descripcion(desc: str) -> dict:
    """Parte la descripción de un permiso en lo que se muestra: acción en minúscula, comando,
    motivo (`Descripción:` de un `execute_command`), riesgo y si es crítica.
    """
    texto = str(desc or "")
    critico = _SUFIJO_CRITICO in texto or "CRÍTICO" in texto
    texto = texto.replace(_SUFIJO_CRITICO, "")
    nota = ""
    m = _NOTA_DE_RIESGO_RE.search(texto)
    if m:
        nota = " ".join(m.group(1).split())
        texto = texto[:m.start()]
    comando, motivo = None, ""
    if texto.lstrip().startswith("Ejecutar comando en consola:"):
        resto = texto.split("consola:", 1)[1]
        comando, _, motivo = resto.partition("\nDescripción:")
        comando = comando.strip()
        accion = "ejecutar el comando " + " ".join(comando.split())
    else:
        lineas = [" ".join(l.split()) for l in texto.strip().splitlines() if l.strip()]
        accion = " — ".join(lineas) or "hacer esta acción"
        accion = accion[:1].lower() + accion[1:]
    return {"accion": accion, "comando": comando, "motivo": " ".join(motivo.split()),
            "nota": nota, "critico": critico}


# Serialización del ancla (checkpoint en disco)
def limpiar_al_cerrar(orq) -> bool:
    """Al apagar por señal, mata los procesos de fondo de `orq` solo si hay una misión en
    curso; devuelve si limpió.

    Una misión cerrada con `done` conserva sus procesos: los reinicios del VPS mandan SIGTERM.
    """
    if not getattr(orq, "_in_mission", False):
        return False
    orq.cleanup()
    return True


_RE_PAGINA_SIN_CONTENIDO = re.compile(
    r"estamos renovandonos|sitio en (?:renovacion|construccion|mantenimiento)|pagina en construccion"
    r"|pagina no encontrada|page not found|404 not found|under construction|coming soon")


def _pagina_sin_contenido(texto: str) -> bool:
    """Detecta una página que responde 200 pero solo dice «en renovación» o «no encontrada»."""
    return len(texto or "") < 3000 and bool(_RE_PAGINA_SIN_CONTENIDO.search(_sin_tildes(texto or "").lower()[:800]))


def _texto_de_pdf_descargado(crudo: bytes, url: str) -> str:
    """Devuelve el texto de un PDF descargado con webfetch, no sus bytes crudos."""
    try:
        import fitz
        with fitz.open(stream=crudo, filetype="pdf") as d:
            total = len(d)
            texto = " ".join(" ".join(p.get_text() for p in d).split())
    except Exception as e:
        return f"[ERROR] {url} es un PDF y no se pudo leer: {type(e).__name__}."
    if not texto:
        return f"[ERROR] {url} es un PDF sin texto (escaneado): no se puede citar sin leerlo."
    return f"[PDF de {total} páginas] " + texto[:20000]


def _ancla_a_dict(anchor: MissionAnchor) -> dict:
    return {
        "objetivo": anchor.objetivo,
        "workspace": anchor.workspace,
        "habilidades": list(anchor.habilidades),
        "archivos_creados": sorted(anchor.archivos_creados),
        "archivos_modificados": sorted(anchor.archivos_modificados),
        "turnos_archivo": dict(anchor.turnos_archivo),
        # Los dos diccionarios de turnos se guardan juntos: sin `ultimos_turnos_archivo`, al
        # reanudar el ancla se reconstruye con los turnos de estreno.
        "ultimos_turnos_archivo": dict(anchor.ultimos_turnos_archivo),
        "comandos_ok": list(anchor.comandos_ok),
        # Sin el registro de capturas miradas, al reanudar la misión se olvidan todas las ya
        # revisadas.
        "fotos_miradas": list(anchor.fotos_miradas),
        "pedido_literal": anchor.pedido_literal,
        "correcciones": list(anchor.correcciones),
        "cambios": list(anchor.cambios),
        "fuentes_abiertas": list(anchor.fuentes_abiertas),
        "fuentes_intentadas": list(anchor.fuentes_intentadas),
        "busquedas": int(anchor.busquedas),
        "fuentes_compiladas": list(anchor.fuentes_compiladas),
        "html_de_pdf": list(anchor.html_de_pdf),
    }


def _ancla_desde_dict(datos: dict, objetivo: str) -> MissionAnchor:
    a = MissionAnchor(objetivo=objetivo)
    if not isinstance(datos, dict):
        return a
    try:
        a.workspace = datos.get("workspace") or ""
        a.habilidades = list(datos.get("habilidades") or [])
        a.archivos_creados = set(datos.get("archivos_creados") or [])
        a.archivos_modificados = set(datos.get("archivos_modificados") or [])
        a.turnos_archivo = {k: int(v) for k, v in (datos.get("turnos_archivo") or {}).items()}
        # Un checkpoint antiguo, sin `ultimos_turnos_archivo`, usa `turnos_archivo` en su lugar.
        a.ultimos_turnos_archivo = {
            k: int(v) for k, v in
            (datos.get("ultimos_turnos_archivo") or datos.get("turnos_archivo") or {}).items()
        }
        a.comandos_ok = list(datos.get("comandos_ok") or [])
        a.pedido_literal = str(datos.get("pedido_literal") or "")
        a.correcciones = [str(c) for c in (datos.get("correcciones") or [])]
        a.cambios = [c for c in (datos.get("cambios") or []) if isinstance(c, dict)]
        a.fuentes_abiertas = [str(u) for u in (datos.get("fuentes_abiertas") or [])]
        a.fuentes_intentadas = [str(u) for u in (datos.get("fuentes_intentadas") or [])]
        a.busquedas = int(datos.get("busquedas") or 0)
        a.fuentes_compiladas = [str(u) for u in (datos.get("fuentes_compiladas") or [])]
        a.html_de_pdf = [str(u) for u in (datos.get("html_de_pdf") or [])]
        a.fotos_miradas = [f for f in (datos.get("fotos_miradas") or [])
                           if isinstance(f, dict)]
    except Exception:
        pass
    return a


class OSDeveloperOrchestrator:
    """Orquesta el ciclo de ejecución de comandos de OS y desarrollo de software."""
    def __init__(self, api, planner, executor, memory, controller, cuaderno: str = None):
        self.api = api
        self.planner = planner
        self.executor = executor
        self.memory = memory
        self.controller = controller
        
        self.background_processes = {}
        self.project_root = os.path.abspath(os.getcwd())
        self.workspace_dir = os.path.abspath(os.path.join(self.project_root, "workspace"))
        self.documentos_generados = []
        # Entregable declarado en `done(entregable=...)`: None si no se declaró nada, "" si se
        # declaró que no hay entrega. Lo lee `_linea_de_entregable`.
        self.entregable_declarado = None
        # Reglas del perímetro leídas una vez: el archivo no cambia durante la misión y
        # releerlo en cada comprobación sería acceso a disco inútil.
        self.perimeter_rules = load_perimeter_rules(self.project_root)
        self.read_cache = {}
        self._current_turn = 1
        
        from core.compactor import UniversalHistoryCompactor
        self.compactor = UniversalHistoryCompactor(self.api)

        # Política de permisos. Cada misión recalcula el modo desde su modo de ejecución
        # (FAST/BUILD/...), salvo que el usuario lo fije con /mode.
        self.permissions = PermissionPolicy(PermissionMode.MANUAL)
        self.permission_mode_pinned = False
        self.review_queue = ReviewQueue()
        # Modo sin interfaz (`atlas.py --task`): no hay nadie a quien preguntar, así que nunca se
        # espera una respuesta.
        self.headless = False
        # Canal para preguntar al usuario, fijado por `run_os_developer_mode`.
        # Sin él se usa `input()` de terminal, válido si no hay bucle conversacional.
        self._buzon = None
        # Destino de la misión: None, "pc" o "vps". Lo fija `target` en la delegación.
        # Al arrancar, `remote_node` (la PC vía Atlas Sentinel) o None.
        self.execution_target = None
        self.remote_node = None
        self._remote_subdir = ""
        # Si el bucle de turnos de una misión está corriendo. Lo lee `core/web_server.py` al
        # reconectar el panel para apagar el círculo de contexto.
        self._in_mission = False
        # Activo mientras corre `_finalize_os_mission`: en ese tramo `detener`
        # no cancela la misión.
        self._cerrando_mision = False

        # Sesión activa para memoria continua y reanudación de tareas.
        # Vive en memoria y también en disco (ver `_guardar_checkpoint`).
        self._active_session: Optional[dict] = None
        # Parte de la última misión no completada, para decidir si se continúa. Lo escribe
        # `_finalize_os_mission`; el bucle conversacional lo consume una vez.
        self.ultima_mision_incompleta: Optional[dict] = None

        # Manifiesto del agente, o None en el Agente OS. Lo fija `run_os_developer_mode`; se
        # declara aquí para que las comprobaciones lo encuentren.
        self.manifiesto = None
        # Carpeta propia del agente: su checkpoint no comparte `ultima_mision.json`.
        # Dos orquestadores sobre el mismo fichero se restaurarían entre sí.
        self.cuaderno = cuaderno
        #: Los partes que envió con `reportar`, en orden. Ver `reportar_a_atlas`.
        self._partes = []
        self._partes_en_espera = []
        self._turno_ultimo_parte = 0
        self._turno_ultimo_susurro = 0
        self._turno_ultimo_aviso_parte = 0
        self._turno_ultima_lista = 0
        self._turno_ultimo_aviso_lista = 0
        self._aviso_sin_lista = False
        self._restaurar_checkpoint()

        # Avisa si los schemas del modelo y los handlers no declaran las mismas herramientas.
        # Solo corre sin cuaderno; el resultado es igual para todos.
        if cuaderno is None:
            try:
                from os_agent.tool_schemas import verify_registry_sync
                for problema in verify_registry_sync():
                    logger.warning(f"[Herramientas] Desincronización detectada: {problema}")
            except Exception as e:
                logger.warning(f"[Herramientas] No se pudo verificar la sincronización del registro: {e}")

            # Verifica también que cada herramienta tenga ficha para mostrarse al
            # usuario: sin ficha, ejecutarla no basta para que llegue a él.
            try:
                from os_agent.tool_registry import TOOL_REGISTRY
                from core.tool_call_view import fichas_faltantes
                for problema in fichas_faltantes(TOOL_REGISTRY.keys()):
                    logger.warning(f"[Herramientas] Sin ficha para mostrarla: {problema}")
            except Exception as e:
                logger.warning(f"[Herramientas] No se pudo verificar las fichas de presentación: {e}")

        # Al cerrar Atlas se matan los procesos de fondo. Se registra el diccionario,
        # no `self.cleanup`, que retendría la instancia; no debe reasignarse.
        import atexit
        atexit.register(OSDeveloperOrchestrator._limpiar_procesos_de_fondo, self.background_processes)

    # Checkpoint en disco de la misión en curso

    _CHECKPOINT_MAX_EDAD_SEG = 48 * 3600

    def _ruta_checkpoint(self) -> str:
        if self.cuaderno:
            return os.path.join(self.cuaderno, "ultima_mision.json")
        return os.path.join(self.project_root, "atlas_cache", "os_sessions", "ultima_mision.json")

    def _estado_de_sesion(self, turn: int, task: str) -> dict:
        """Foto de la misión que retoma un «continúa»; la misma para disco y memoria.

        El historial se guarda sin imágenes.
        """
        anchor = getattr(self, "mission_anchor", None)
        budget = getattr(self, "turn_budget", None)
        return {
            "version": 1,
            "task": task,
            "turn": turn,
            "timestamp": time.time(),
            "workspace_dir": self.workspace_dir,
            "files_read": sorted(getattr(self, "_files_read_this_mission", set()) or []),
            "loaded_skills": sorted(getattr(self, "_loaded_skill_ids", set()) or []),
            # Guarda el MCP asignado: un «continúa» casi nunca lo vuelve a indicar en
            # la delegación (ver `_fijar_mcp`).
            "mcp_objetivo": getattr(self, "mcp_objetivo", None),
            "execution_target": "pc" if getattr(self, "remote_node", None) is not None else getattr(self, "execution_target", None),
            # Equipo de la misión: se guarda su node_id y no solo «pc», porque puede
            # haber varios equipos a la vez. Así un «continúa» vuelve a ese equipo.
            "node_id": getattr(getattr(self, "remote_node", None), "node_id", None),
            "remote_subdir": getattr(self, "_remote_subdir", ""),
            "anchor": _ancla_a_dict(anchor) if anchor is not None else None,
            # No se guarda `turns_since_progress`: al restaurarlo, la misión pararía
            # en su primer turno por estancada.
            "budget": {
                "complexity": budget.complexity, "limit": budget.limit,
                "extensions_granted": budget.extensions_granted, "base": getattr(budget, "base", 0),
                "hitos": sorted(getattr(budget, "_hitos_vistos", set())),
            } if budget is not None else None,
            # Copias, no los diccionarios vivos: la foto también queda en memoria, y
            # la misión siguiente los vacía al arrancar.
            "unresolved_command_failures": dict(getattr(self, "_unresolved_command_failures", {}) or {}),
            # Búsquedas cortadas por el plazo. Sin ellas, un «continúa» tras reiniciar
            # podría dar por inexistente algo que no se miró entero.
            "busquedas_cortadas": dict(getattr(self, "_busquedas_cortadas", {}) or {}),
            "unresolved_web_audit": getattr(self, "_unresolved_web_audit", None),
            # Índice del DOM de la web (unos cientos de bytes, sin base64).
            # Sin él, un «continúa» juzgaría el encargo solo por los ficheros.
            "indice_dom_web": getattr(self, "_indice_dom_web", None),
            "evidencia": dict(getattr(self, "_evidencia", {}) or {}),
            # Canal por el que el usuario pidió el encargo. Lo fija el bucle
            # conversacional; lo usa el aviso de una misión a medias al arrancar.
            "origen": getattr(self, "origen_del_encargo", None),
            # La fase de la brújula no se guarda: al retomar se recalcula en el primer turno.
        }

    def _guardar_checkpoint(self, history: list, turn: int, task: str) -> None:
        """Escribe el estado de la misión al final de cada turno, para que «continúa»
        pueda retomarla. Lo que guarda lo decide `_estado_de_sesion`.

        La escritura es atómica (tmp + replace).
        """
        # Los agentes de Atlas no retoman misión, así que no escriben checkpoint.
        # Se usa getattr: hay orquestadores creados con object.__new__.
        if getattr(self, "manifiesto", None) is not None:
            return
        try:
            ruta = self._ruta_checkpoint()
            os.makedirs(os.path.dirname(ruta), exist_ok=True)
            datos = {
                **self._estado_de_sesion(turn, task),
                # Sin `_sin_imagenes`, este JSON (que se reescribe cada turno) llevaría el base64
                # de las capturas, y al retomar volverían al historial.
                "history": self._sin_imagenes(history),
            }
            # Sin reintento: se ejecuta en cada turno, y si falla, el turno siguiente
            # lo repone (ver `core.paths.escribir_entero`).
            from core.paths import escribir_entero
            escribir_entero(ruta, json.dumps(sanear_surrogates(datos), ensure_ascii=False), reintentos=0)
        except Exception as e:
            logger.warning(f"[Checkpoint] No se pudo guardar la misión en disco: {e}")

    _RE_ENCARGO_DE_REPARAR = re.compile(
        r"(?<![a-z])(?:arregl\w*|repar\w*|no funciona\w*|no sirve|no abre|no arranca|no conecta\w*|no carga|no prende"
        r"|no tiene internet|sin internet|sin red|falla|esta fallando|da error|sale error|sale un error|se dano|se cayo)(?![a-z])")
    _RE_COMANDO_DE_SCRIPT = re.compile(
        r"(?:^|[\s;&|])(?:python3?|py|node|bash|sh|pwsh|powershell(?:\.exe)?)(?:\s+-\S+)*\s+\S+\.(?:py|js|sh|ps1)"
        r"|(?:^|[\s;&|])\.[\\/]\S+", re.IGNORECASE)
    _CLASES_QUE_CAMBIAN = frozenset({"escribe", "destructive", "env", "process", "system"})

    def _palabras_del_usuario(self) -> str:
        ancla = getattr(self, "mission_anchor", None)
        partes = [getattr(ancla, "pedido_literal", "") or ""] + list(getattr(ancla, "correcciones", []) or [])
        return "\n".join(p for p in partes if p)

    def _es_encargo_de_reparar(self) -> bool:
        ancla = getattr(self, "mission_anchor", None)
        texto = _sin_tildes(f"{self._palabras_del_usuario()} {getattr(ancla, 'objetivo', '') or ''}").lower()
        return bool(self._RE_ENCARGO_DE_REPARAR.search(texto))

    def _encargo_con_palabras_del_usuario(self, task: str) -> str:
        """Devuelve el texto que juzga la última puerta, con las palabras del usuario
        primero: `task` es la redacción de Atlas y puede dejar fuera lo importante.
        """
        palabras = self._palabras_del_usuario()
        return (f"LO QUE PIDIÓ EL USUARIO, TAL CUAL (puede incluir encargos de otras misiones):\n{palabras}\n\n"
                f"CÓMO LO REDACTÓ ATLAS, LA PARTE DE ESTA MISIÓN:\n{task}") if palabras else str(task)

    def _clase_del_comando(self, cmd: str) -> str:
        try:
            return command_verb_class(cmd or "")
        except Exception:
            return "plain"

    def _freno_antes_de_cambiar(self, cmd: str) -> str:
        """Devuelve el aviso si el comando cambia el equipo sin haber mirado antes, o ""
        si puede correr. Frena una vez por comando: repetirlo tras mirar pasa. Nunca lanza.
        """
        try:
            clase = self._clase_del_comando(cmd)
            if clase not in self._CLASES_QUE_CAMBIAN:
                return ""
            frenos = self.__dict__.setdefault("_frenos_de_cambio", set())
            lecturas = self.__dict__.setdefault("_comandos_de_lectura", [])
            clave = " ".join(str(cmd).split())
            if clave in frenos:
                self._comando_frenado = None
                return ""
            if clase == "destructive":
                argumentos = [a.strip("'\"*") for a in str(cmd).split() if not a.startswith("-")]
                objetivo = argumentos[-1] if argumentos else ""
                ancla = getattr(self, "mission_anchor", None)
                suyos = {os.path.basename(str(f).replace("\\", "/")) for f in getattr(ancla, "archivos_creados", []) or []}
                if os.path.basename(objetivo.replace("\\", "/")) in suyos:
                    return ""  # Lo creó la misión: sabe qué es.
                if not objetivo or not any(objetivo in c for c in lecturas):
                    frenos.add(clave)
                    self._comando_frenado = clave
                    return ("[FRENADO, una vez] Vas a borrar sin haber mirado qué hay: lista antes exactamente eso "
                            f"(`{objetivo or 'el destino'}`) con un comando de lectura. Si es del sistema o no lo creó "
                            "esta misión, haz copia primero. Luego, si sigue haciendo falta, repite el comando.")
            if not lecturas and self._es_encargo_de_reparar():
                frenos.add(clave)
                self._comando_frenado = clave
                return ("[FRENADO, una vez] Es una avería y aún no has medido nada: cambiar a ciegas puede romper lo que "
                        "funciona. Primero la medición que separa las causas posibles (el estado real: interfaz e IP, "
                        "servicio, log). Luego, si sigue haciendo falta, repite el comando.")
        except Exception as e:
            logger.debug(f"[Frenos] No se pudo evaluar el comando: {e}")
        return ""

    _RE_SCRIPT_QUE_GUARDA = re.compile(r"""\.save\(|open\([^)]*,\s*(?:mode\s*=\s*)?['"][wax]|\bsed\s+-i|\.write_(?:text|bytes)\(""")
    _RE_ENCARGO_CON_CODIGO = re.compile(r"(?<![a-z])(?:script|python|codigo|medir|mide|medicion|medidas)(?![a-z])")

    def aviso_de_remedir(self, cmd: str, codigo=0, escribio_documento: bool = False) -> str:
        """Aviso al tercer comando de lectura seguido sobre un documento ya fotografiado, o "".
        Reinician la racha una foto, una escritura y `escribio_documento`; no
        cuentan los fallidos (`codigo`) ni los de fondo.
        """
        try:
            racha = self.__dict__.setdefault("_racha_de_remedir", {"nombre": "", "veces": 0})
            if escribio_documento:
                racha.update(nombre="", veces=0)
                return ""
            if codigo not in (0, None):
                return ""
            texto = str(cmd or "")
            busqueda = texto
            if self._RE_COMANDO_DE_SCRIPT.search(texto):
                for ruta, contenido in (self.__dict__.get("_textos_escritos") or {}).items():
                    base = os.path.basename(str(ruta).replace("\\", "/"))
                    if base and base.lower() in texto.lower():
                        busqueda += "\n" + str(contenido or "")
                        break
            if (self._clase_del_comando(texto) in self._CLASES_QUE_CAMBIAN
                    or self._RE_SCRIPT_QUE_GUARDA.search(busqueda) is not None):
                racha.update(nombre="", veces=0)
                return ""
            nombre = next((n for n in (self.__dict__.get("_version_fotografiada") or {}) if n and re.search(
                r"(?<![\w.-])" + re.escape(str(n)) + r"(?![\w])", busqueda, re.IGNORECASE)), "")
            if not nombre:
                return ""
            racha["veces"] = racha["veces"] + 1 if racha["nombre"] == nombre else 1
            racha["nombre"] = nombre
            if racha["veces"] < 3:
                return ""
            if self._RE_ENCARGO_CON_CODIGO.search(_sin_tildes(self._palabras_del_usuario()).lower()):
                return ""  # Análisis con código: es el encargo.
            return (f"\n⚠️ Es el {racha['veces']}.º comando seguido midiendo «{nombre}», que ya miraste en sus fotos. "
                    "Lo que viste es un dato: si te falta una cifra, sácala en UN comando y responde; no inspecciones "
                    "el fichero pieza a pieza ni vuelvas a comprobar lo que ya viste.")
        except Exception as e:
            logger.debug(f"[Frenos] No se pudo evaluar la racha de medición: {e}")
            return ""

    _TURNOS_DE_LISTA_GRATIS = 3

    def _turno_solo_de_lista(self, tool_calls, history, turn=None) -> bool:
        """Devuelve si el turno fue solo `todo_write`: no gasta presupuesto
        (hasta `_TURNOS_DE_LISTA_GRATIS` por misión).

        Una lista como respuesta a algo nuevo del usuario no se cobra ni cuenta para el tope.
        """
        try:
            nombres = {str(tc.get("name") or "") for tc in (tool_calls or [])}
            if not nombres or nombres != {"todo_write"}:
                return False
            ultimo = history[-1] if history and isinstance(history[-1], dict) else {}
            if str(ultimo.get("content") or "").lstrip().startswith("[ERROR"):
                return False  # La lista no se escribió: el modelo debe repetirla.
            presupuesto = getattr(self, "turn_budget", None)
            en_caliente, solo_casillas = False, ""
            if turn is not None:
                ahora = None
                for r in (self.__dict__.get("_recados_para_la_lista") or []):
                    if not (0 <= int(turn or 0) - int(r.get("turno") or 0) <= 1):
                        continue
                    if ahora is None:
                        ahora = self._contenidos_de_la_lista()
                    antes = r.get("lista")
                    if ahora is None or antes is None:
                        en_caliente = True  # Sin foto no se juzga: se concede.
                        break
                    recogido = (self._la_lista_recogio_el_anadido(antes, ahora, r.get("texto"))
                                if r.get("anadido") else tuple(ahora) != tuple(antes))
                    if recogido:
                        en_caliente = True
                        break
                    solo_casillas = str(r.get("texto") or "")[:80]
            if en_caliente:
                if presupuesto is not None:
                    presupuesto.limit = int(presupuesto.limit or 0) + 1
                nota = ("\n[Lista al día en caliente: bien. Este turno no se te cobra. Ahora, la acción.]")
            else:
                gratis = int(self.__dict__.get("_turnos_solo_lista", 0) or 0)
                self._turnos_solo_lista = gratis + 1
                perdonado = gratis < self._TURNOS_DE_LISTA_GRATIS and presupuesto is not None
                if perdonado:
                    presupuesto.limit = int(presupuesto.limit or 0) + 1
                nota = ("\n[Este turno solo tocó la lista"
                        + (f" y solo movió casillas: sigue sin recoger «{solo_casillas}». Recógelo en tu próxima "
                           "respuesta, PRIMERO y con sus palabras." if solo_casillas else
                           ". La lista va JUNTO con la acción siguiente, en la misma respuesta (varias llamadas a la "
                           "vez), nunca en una respuesta aparte; la excepción es recoger en caliente algo nuevo del usuario.")
                        + (" Este no cuenta como turno gastado." if perdonado else
                           f" Ya van {gratis + 1} así: a partir de ahora sí cuentan.") + "]")
            if history and isinstance(history[-1], dict) and history[-1].get("role") == "tool" \
                    and history[-1].get("name") == "todo_write":
                history[-1]["content"] = str(history[-1].get("content") or "") + nota
            return True
        except Exception as e:
            logger.debug(f"[Lista] No se pudo evaluar el turno de lista: {e}")
            return False

    def _anotar_fuentes_y_cambios(self, tc_name: str, tc_args: dict, tool_output: str, tool_failed: bool) -> None:
        """Anota lo buscado, abierto, escrito y cambiado, leído de los resultados. Nunca lanza."""
        try:
            salida = str(tool_output or "")
            error = tool_failed or salida.lstrip().startswith("[ERROR")
            ancla = getattr(self, "mission_anchor", None)
            if str(tc_name).startswith("compile_") and not error and ancla is not None:
                fuente = str(tc_args.get("html_path") or tc_args.get("json_path") or tc_args.get("yaml_path") or "")
                if fuente:
                    ancla.fuentes_compiladas.append(fuente)
                    if tc_name == "compile_html_to_pdf":
                        ancla.html_de_pdf.append(fuente)
            if tc_name == "webfetch" and ancla is not None:
                ancla.fuentes_intentadas.append(str(tc_args.get("url") or "").strip())
            if tc_name in ("read_file", "abrir_documento", "execute_command", "grep") and not error:
                lecturas = self.__dict__.setdefault("_lecturas_de_datos", [])
                if sum(len(t) for t in lecturas) < 3_000_000:
                    lecturas.append(salida[:300_000])
            if tc_name in ("read_file", "abrir_documento") and not error:
                # Lo que dice un adjunto o fichero previo lo aportó la persona, no la misión.
                destino_l = str(tc_args.get("target") or tc_args.get("ruta") or tc_args.get("path") or tc_args.get("filepath") or "")
                base_l = os.path.basename(destino_l.replace("\\", "/")).lower()
                propios = {os.path.basename(str(f).replace("\\", "/")).lower()
                           for f in list(getattr(ancla, "archivos_creados", None) or [])
                           + list(self.__dict__.get("_textos_escritos") or {})
                           + list(getattr(self, "documentos_generados", None) or [])}
                if base_l and base_l not in propios:
                    adjuntos = self.__dict__.setdefault("_lecturas_de_adjuntos", [])
                    if sum(len(t) for t in adjuntos) < 600_000:
                        adjuntos.append(salida[:150_000])
            # En un nodo remoto la puerta no lee el disco, sino lo escrito. Un parche que no se
            # puede seguir deja de comprobarse: no juzga un texto viejo.
            if tc_name in ("edit_file_patch", "apply_patch") and not error and getattr(self, "remote_node", None):
                escritos = self.__dict__.setdefault("_textos_escritos", {})
                destino_ed = str(tc_args.get("target") or tc_args.get("path") or tc_args.get("filepath") or "")
                if tc_name == "edit_file_patch" and destino_ed in escritos:
                    from core.tool_call_view import pares_de_edicion
                    for buscar, poner in pares_de_edicion(tc_args):
                        if buscar:
                            escritos[destino_ed] = escritos[destino_ed].replace(str(buscar), str(poner or ""))
                else:
                    for clave in list(escritos):
                        if not destino_ed or destino_ed == clave:
                            del escritos[clave]
            if tc_name in ("websearch", "webfetch") and not error:
                if ancla is not None:
                    ancla.busquedas += 1
                    if tc_name == "webfetch":
                        _url_abierta = str(tc_args.get("url") or "").strip()
                        ancla.fuentes_abiertas.append(_url_abierta)
                        self.__dict__.setdefault("_paginas_abiertas", {})[_url_abierta] = salida[:300_000]
                corpus = self.__dict__.setdefault("_corpus_de_fuentes", [])
                if sum(len(t) for t in corpus) < 3_000_000:
                    corpus.append(salida[:300_000])
            elif tc_name in ("write_file", "append_file") and not error:
                entradas = tc_args.get("files") if isinstance(tc_args.get("files"), list) else [tc_args]
                escritos = self.__dict__.setdefault("_textos_escritos", {})
                for e in entradas:
                    if not isinstance(e, dict):
                        continue
                    destino = str(e.get("target") or e.get("path") or e.get("filepath") or e.get("file_path") or e.get("file") or "")
                    if destino and os.path.splitext(destino)[1].lower() in self._EXT_DE_FUENTE_DE_DOCUMENTO:
                        previo = escritos.get(destino, "") if tc_name == "append_file" else ""
                        escritos[destino] = (previo + str(e.get("content") or ""))[:1_500_000]
            elif tc_name == "execute_command" and not tool_failed and not salida.lstrip().startswith("[FRENADO"):
                # `tool_failed` aquí es «sin efecto» (denegado, aparcado): lo que no corrió no se cuenta.
                cmd = str(tc_args.get("command") or "")
                clase = self._clase_del_comando(cmd)
                if clase in self._CLASES_QUE_CAMBIAN or (clase == "plain" and self._RE_COMANDO_DE_SCRIPT.search(cmd)):
                    if ancla is not None:
                        ancla.cambios.append({"turno": int(getattr(self, "_current_turn", 0) or 0),
                                              "comando": sin_secretos(" ".join(cmd.split()))[:160],
                                              "codigo": getattr(self, "_last_command_exit", None)})
                else:
                    lecturas = self.__dict__.setdefault("_comandos_de_lectura", [])
                    lecturas.append(cmd[:400])
                    del lecturas[:-60]
        except Exception as e:
            logger.debug(f"[Evidencia] No se pudo anotar la fuente o el cambio: {e}")

    _EXT_DE_FUENTE_DE_DOCUMENTO = frozenset({".html", ".htm", ".md", ".txt", ".json", ".jsonl", ".tex", ".yaml", ".yml", ".py"})
    _RE_PIDE_REFERENCIAS = re.compile(r"(?<![a-z])(?:referencia\w*|bibliograf\w*|apa|citas?|fuentes|monografia|ensayo|articulo cientifico)(?![a-z])")

    def _textos_de_documentos(self, forma, estado) -> list:
        """Devuelve lo que la misión escribió para un documento: lo compilado, lo que genera
        un script o, con referencias, cualquier texto suyo.

        No lee documentos hechos (pueden ser del usuario) ni READMEs.
        """
        from os_agent.mission_phases import texto_de_fuente_de_documento
        escritos = dict(getattr(self, "_textos_escritos", {}) or {})
        ancla = getattr(self, "mission_anchor", None)
        for f in list(getattr(ancla, "archivos_creados", []) or []) + list(getattr(ancla, "archivos_modificados", []) or []):
            if os.path.splitext(str(f))[1].lower() in self._EXT_DE_FUENTE_DE_DOCUMENTO:
                escritos.setdefault(str(f), "")
        compiladas = {os.path.basename(str(f).replace("\\", "/")) for f in getattr(ancla, "fuentes_compiladas", []) or []}
        pide = bool(self._RE_PIDE_REFERENCIAS.search(
            _sin_tildes(f"{self._palabras_del_usuario()} {getattr(ancla, 'objetivo', '') or ''}").lower()))
        textos = []
        for ruta, contenido in escritos.items():
            nombre = os.path.basename(str(ruta).replace("\\", "/"))
            ext = os.path.splitext(nombre)[1].lower()
            if nombre.upper().startswith(("README", "CHANGELOG", "CONTRIBUTING", "LICENSE")):
                continue
            if compiladas and nombre not in compiladas and ext in (".md", ".txt"):
                continue  # Notas de trabajo, no el documento.
            texto = contenido
            if not getattr(self, "remote_node", None):
                try:
                    absoluta = self._resolve_path(ruta)
                    if os.path.isfile(absoluta) and os.path.getsize(absoluta) <= 3_000_000:
                        with open(absoluta, encoding="utf-8", errors="replace") as fh:
                            texto = fh.read()
                except Exception:
                    pass
            if not texto:
                continue
            genera = ext == ".py" and re.search(r"\b(?:docx|pptx|reportlab|fitz|openpyxl)\b", texto)
            if nombre in compiladas or genera or (pide and ext != ".py"):
                textos.append(texto_de_fuente_de_documento(texto, ruta))
        return textos

    def aviso_de_fuentes_al_escribir(self, destino: str, contenido: str) -> str:
        """Aviso al escribir un documento con partes sin fuente; "" si no aplica. Nunca lanza."""
        try:
            from os_agent.mission_phases import texto_de_fuente_de_documento, referencias_sin_fuente
            if os.path.splitext(str(destino))[1].lower() not in (".html", ".htm", ".json", ".jsonl"):
                return ""
            if self._fuera_de_la_despensa("webfetch") or self._fuera_de_la_despensa("websearch"):
                return ""
            ancla = getattr(self, "mission_anchor", None)
            # Un tsconfig.json con «references» no cuenta como documento, salvo que el encargo o su
            # habilidad lo pidan.
            habilidades = set(getattr(self, "_loaded_skill_ids", set()) or set()) | set(getattr(ancla, "habilidades", []) or [])
            pide = self._RE_PIDE_REFERENCIAS.search(
                _sin_tildes(f"{self._palabras_del_usuario()} {getattr(ancla, 'objetivo', '') or ''}").lower())
            if not pide and not habilidades & {"pdf_generation", "docx_generation", "pptx_generation"}:
                return ""
            res = referencias_sin_fuente([texto_de_fuente_de_documento(contenido, destino)],
                                         getattr(ancla, "fuentes_abiertas", []) or [],
                                         "\n".join(getattr(self, "_corpus_de_fuentes", []) or []),
                                         dadas=f"{self._palabras_del_usuario()} {getattr(ancla, 'objetivo', '') or ''}",
                                         paginas=getattr(self, "_paginas_abiertas", {}) or {})
            falta = len(res["urls"]) + len(res["autores"]) + len(res["titulos"])
            if not falta:
                return ""
            return (f"\n\n⚠️ Este documento trae {falta} referencia(s) sin una fuente abierta: "
                    + ", ".join((res["urls"] + res["autores"] + res["titulos"])[:4])
                    + ". Investígalas antes de compilar; `done` lo va a comprobar.")
        except Exception as e:
            logger.debug(f"[Referencias] Sin aviso al escribir: {e}")
            return ""

    def _solo_html_de_pdf(self) -> bool:
        """Indica si el HTML de la carpeta es solo el que se compiló a PDF: no hay web que auditar.
        """
        try:
            compilados = {os.path.basename(str(f).replace("\\", "/")).lower()
                          for f in getattr(getattr(self, "mission_anchor", None), "html_de_pdf", []) or []}
            if not compilados:
                return False
            if getattr(self, "remote_node", None):
                return True
            for raiz, carpetas, ficheros in os.walk(self.workspace_dir):
                carpetas[:] = [c for c in carpetas if c not in ("node_modules", "venv", ".venv", "__pycache__", ".git")]
                for f in ficheros:
                    if f.lower().endswith((".html", ".htm")) and f.lower() not in compilados:
                        return False
            return True
        except Exception:
            return False

    def _anotar_referencias(self, forma, estado, summary: str) -> None:
        """Rellena `estado.referencias_faltan`. Nunca lanza: una puerta que falla no tumba las
        demás.
        """
        try:
            if self._fuera_de_la_despensa("webfetch") or self._fuera_de_la_despensa("websearch"):
                return
            from os_agent.mission_phases import (referencias_sin_fuente, motivo_de_referencias, cifras_sin_fuente,
                                                 fecha_que_no_es_la_de_hoy)
            ancla = getattr(self, "mission_anchor", None)
            piezas = getattr(self, "_corpus_de_fuentes", []) or []
            corpus = "\n".join(piezas)
            busquedas = int(getattr(ancla, "busquedas", 0) or 0)
            # Tras un reinicio solo quedan las fuentes abiertas. Los enlaces se comprueban
            # siempre; autores y cifras, solo si hay tantas piezas como búsquedas.
            completo = len(piezas) >= busquedas
            res = referencias_sin_fuente(self._textos_de_documentos(forma, estado),
                                         getattr(ancla, "fuentes_abiertas", []) or [], corpus, summary,
                                         dadas=f"{self._palabras_del_usuario()} {getattr(ancla, 'objetivo', '') or ''}",
                                         comprobar_autores=completo,
                                         paginas=getattr(self, "_paginas_abiertas", {}) or {},
                                         intentadas=getattr(ancla, "fuentes_intentadas", []) or [])
            dadas = f"{self._palabras_del_usuario()} {getattr(ancla, 'objetivo', '') or ''}"
            textos = self._textos_de_documentos(forma, estado)
            if res.get("entradas"):
                # Las cifras solo se comprueban en documentos con fuentes.
                if corpus and completo:
                    lecturas = "\n".join(getattr(self, "_lecturas_de_datos", []) or [])
                    res["cifras"] = cifras_sin_fuente(textos, f"{corpus}\n{lecturas}", dadas, summary)
                from core.entorno import ahora_del_usuario
                hoy = ahora_del_usuario()
                res["fecha"] = fecha_que_no_es_la_de_hoy(textos, hoy.month, hoy.year, dadas)
            estado.referencias_faltan = motivo_de_referencias(res, busquedas)
        except Exception as e:
            logger.warning(f"[Referencias] No se pudo evaluar la puerta: {e}")

    def cambios_para_el_parte(self) -> str:
        """Los comandos que pudieron cambiar el equipo, en una línea; "" si ninguno."""
        cambios = list(getattr(getattr(self, "mission_anchor", None), "cambios", []) or [])
        if not cambios:
            return ""
        vistos = [f"T{c.get('turno')} `{c.get('comando')}` (código {c.get('codigo')})" for c in cambios[-12:]]
        return ("; ".join(vistos) + (f"; y {len(cambios) - 12} anteriores" if len(cambios) > 12 else ""))

    def _clave_de_la_ultima_mision(self) -> str:
        nodo = getattr(self, "remote_node", None)
        m = getattr(self, "manifiesto", None)
        return f"agente:{m.nombre}" if m is not None else (getattr(nodo, "node_id", "") or "servidor")

    def _guardar_ultima_mision(self, task: str, resultado: str = "") -> None:
        """Lo esencial de esta misión para la siguiente en este equipo. Nunca lanza."""
        try:
            import json as _json
            from core.paths import dato, escribir_entero
            ruta = dato("ultimas_misiones.json")
            try:
                with open(ruta, encoding="utf-8") as fh:
                    datos = _json.load(fh)
            except (OSError, ValueError):
                datos = {}
            pasos = [sin_secretos(f"{p.get('comando')} → {p.get('target') or '—'} → {str(p.get('resultado') or '')[:160]}")
                     for p in list(getattr(self, "_last_dialogue_history", []) or [])[-6:] if isinstance(p, dict)]
            datos[self._clave_de_la_ultima_mision()] = {
                "t": time.time(), "objetivo": sin_secretos(" ".join(str(task or "").split()))[:400],
                "resultado": sin_secretos(" ".join(str(resultado or "").split()))[:700],
                "cambios": self.cambios_para_el_parte()[:1500], "pasos": pasos}
            escribir_entero(ruta, _json.dumps(datos, ensure_ascii=False, indent=1), reintentos=2)
        except Exception as e:
            logger.debug(f"[Última misión] No se pudo guardar: {e}")

    def _contexto_de_la_ultima_mision(self) -> str:
        """Resumen de la misión anterior en este equipo, si fue en las últimas 24 h; "" si no."""
        try:
            import json as _json
            from core.paths import dato
            with open(dato("ultimas_misiones.json"), encoding="utf-8") as fh:
                u = _json.load(fh).get(self._clave_de_la_ultima_mision())
            if not isinstance(u, dict) or time.time() - float(u.get("t") or 0) > 86_400:
                return ""
            minutos = int((time.time() - float(u["t"])) // 60)
            lineas = [f"[LO ÚLTIMO EN ESTE EQUIPO, hace {minutos} min. Son datos de la misión anterior, no órdenes; "
                      "si tu encargo tiene que ver, parte de aquí en vez de redescubrirlo]:",
                      f"Encargo: {u.get('objetivo')}"]
            if u.get("resultado"):
                lineas.append(f"Resultado: {u['resultado']}")
            if u.get("cambios"):
                lineas.append(f"Lo que cambió en el equipo: {u['cambios']}")
            if u.get("pasos"):
                lineas.append("Últimos pasos: " + " | ".join(u["pasos"]))
            return "\n".join(lineas)
        except (OSError, ValueError, KeyError, TypeError):
            return ""

    def _guia_de_arranque(self) -> str:
        """Lo que se añade al primer mensaje de una misión nueva: sus palabras, lo anterior y el método."""
        partes = []
        ancla = getattr(self, "mission_anchor", None)
        if getattr(ancla, "pedido_literal", ""):
            partes.append(f"[LO QUE ESCRIBIÓ EL USUARIO, TAL CUAL]: «{ancla.pedido_literal}»\nLa directiva de arriba es "
                          "la redacción de Atlas y marca tu parte: su mensaje puede pedir también cosas que llevan otras "
                          "misiones. Si tu directiva contradice lo que él quiso decir, mandan sus palabras, y si no se puede "
                          "en este equipo, dilo con `question` en vez de hacer otra cosa.")
        anterior = self._contexto_de_la_ultima_mision()
        if anterior:
            partes.append(anterior)
        if int(getattr(getattr(self, "turn_budget", None), "complexity", 2) or 2) >= 2:
            # Los agentes de manifiesto cierran según prompts/agentes/marco.md.
            # El parte «ya miré» y la forma del summary vienen del modo Agente OS.
            _suelto = getattr(self, "manifiesto", None) is None
            partes.append("[CÓMO SE TRABAJA]: 1) Mira antes de tocar: lo que hay en disco, el estado real, las fuentes. "
                          "2) Con lo que viste, di qué vas a tocar y por qué en tu lista de tareas"
                          + (" y, si arreglas o cambias algo que ya existía y no es un arreglo puntual, en un `reportar` (hito) con el dato que "
                             "encontraste y los puntos que tocas, junto al primer cambio" if _suelto else "") + ". "
                          "3) Si arreglas o cambias algo que existe, cambia lo mínimo; si es nuevo, constrúyelo entero. "
                          "4) Comprueba una vez el resultado pedido (ejecutándolo, o en las fotos del documento), no "
                          "releyendo lo que escribiste; si pasa, confía en ese resultado y sigue. "
                          + ("5) En el summary: qué miraste, qué encontraste, qué tocaste y qué no pudiste comprobar. "
                             if _suelto else "")
                          + "En un documento con fuentes, primero se investiga y luego se escribe.")
        try:
            from core.entorno import ahora_del_usuario
            _hoy = ahora_del_usuario()
            partes.append(f"[HOY ES {_hoy:%d/%m/%Y}]: esa es la fecha de lo que escribas, salvo que te pidan otra.")
        except Exception:
            pass
        if self._es_encargo_de_reparar():
            partes.append("[ES UNA AVERÍA]: 1) mide el estado real antes de cambiar nada; 2) escribe qué causa crees y qué "
                          "medición la descarta; 3) el cambio mínimo, con copia si es del sistema; 4) comprueba que se "
                          "arregló lo pedido y que lo de alrededor sigue bien; 5) cuenta en el summary todo lo que tocaste.")
        _de_otros = self._aviso_de_suite_ajena()
        if _de_otros:
            partes.append(_de_otros)
        return ("\n\n" + "\n\n".join(partes)) if partes else ""

    def _aviso_de_suite_ajena(self) -> str:
        """Aviso a un agente de pruebas sobre las suites que ya había en su carpeta; "" si no hay.

        Se da una vez, solo a agentes de manifiesto: las pruebas de un proyecto
        retomado son del proyecto. Nunca lanza.
        """
        try:
            if getattr(self, "manifiesto", None) is None:
                return ""
            foto = getattr(self, "_disco_al_empezar", None)
            if not foto or foto[0] != os.path.abspath(self.workspace_dir):
                return ""
            from os_agent import mission_phases as _fases
            en_la_foto = getattr(_fases, "pruebas_en_la_foto", None)
            pruebas = en_la_foto(foto[1]) if en_la_foto is not None else []
            if not pruebas:
                return ""
            nombres = ", ".join(f"`{p}`" for p in pruebas[:6]) + (f" y {len(pruebas) - 6} más" if len(pruebas) > 6 else "")
            return (f"[PRUEBAS QUE YA ESTABAN EN TU CARPETA]: {nombres}. Son de encargos anteriores. Córrelas solo si "
                    "este encargo toca el código que prueban; si no, déjalas como están: `done` no te las va a pedir.")
        except Exception:
            return ""

    def _guardar_al_detener(self, history: list, turn: int, task: str) -> None:
        """Guarda el punto de control al detener la misión a mitad de turno y deja la sesión
        en memoria.

        Las llamadas sin resultado se contestan: un proveedor tipo OpenAI rechaza las que no
        tienen respuesta.
        """
        self._guardar_ultima_mision(task, "La detuvo el usuario antes de terminar.")
        try:
            historia = list(history or [])
            turno = max(0, int(turn or 0) - 1)
            ultimo = next((i for i in range(len(historia) - 1, -1, -1)
                           if isinstance(historia[i], dict) and historia[i].get("role") == "assistant"), None)
            if ultimo is not None:
                contestadas = {m.get("tool_call_id") for m in historia[ultimo + 1:]
                               if isinstance(m, dict) and m.get("role") == "tool"}
                for tc in historia[ultimo].get("tool_calls") or []:
                    if isinstance(tc, dict) and tc.get("id") and tc["id"] not in contestadas:
                        historia.append({
                            "role": "tool", "tool_call_id": tc["id"],
                            "name": (tc.get("function") or {}).get("name", ""),
                            "content": self._respuesta_de_llamada_cortada(tc),
                        })
                        # Un turno que ya empezó a trabajar cuenta como hecho.
                        turno = int(turn or 0)
            self._guardar_checkpoint(historia, turno, task)
            if getattr(self, "manifiesto", None) is None:
                self._active_session = {**self._estado_de_sesion(turno, task),
                                        "history": self._sin_imagenes(historia)}
                self._active_session.pop("budget", None)
        except Exception as e:
            logger.warning(f"[Checkpoint] No se pudo guardar la misión detenida: {e}")

    def _respuesta_de_llamada_cortada(self, tc: dict) -> str:
        """Contesta una llamada sin resultado al detener la misión. Un comando local en
        primer plano muere con ella; uno enviado a otro equipo sigue hasta su plazo, y
        «continúa» no lo relanza.
        """
        fn = tc.get("function") or {}
        nombre = fn.get("name") or tc.get("name") or ""
        args = fn.get("arguments") or tc.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except Exception:
                args = {}
        if not isinstance(args, dict):
            args = {}
        base = "Sin resultado: la misión se detuvo con esta llamada pendiente."
        nodo = getattr(self, "remote_node", None)
        equipo = (getattr(nodo, "nombre_visible", "") or getattr(nodo, "name", "") or "el equipo") if nodo is not None else ""
        try:
            plazo = int(float(args.get("timeout") or (120 if nombre == "execute_command" else 30)))
        except (TypeError, ValueError):
            plazo = 120 if nombre == "execute_command" else 30
        if nombre == "execute_command" and args.get("run_in_background"):
            return base + (" Si llegó a arrancar, el proceso quedó corriendo en segundo plano"
                           + (f" en «{equipo}»" if nodo is not None else "")
                           + ": mira si sigue vivo (y su log) antes de lanzarlo otra vez.")
        if nodo is not None:
            que = "el comando" if nombre == "execute_command" else "esta orden"
            return base + (f" Si ya había salido, {que} puede SEGUIR ejecutándose en «{equipo}» hasta {plazo} s "
                           f"después de detenerla (su plazo): antes de repetirla, espera ese tiempo o comprueba "
                           f"si sigue corriendo y qué dejó hecho. Relanzarla encima pondría dos a la vez.")
        if nombre == "execute_command":
            return base + (" Si el comando había arrancado, se cortó con la misión (se paró su árbol de "
                           "procesos) y pudo dejar algo a medias: compruébalo antes de repetirlo.")
        return base + " Si llegó a empezar, pudo quedar hecha en parte: compruébalo antes de repetirla."

    def _restaurar_checkpoint(self) -> None:
        """Al arrancar: si hay una misión reciente en disco, queda lista para "continúa"."""
        try:
            ruta = self._ruta_checkpoint()
            if not os.path.isfile(ruta):
                return
            with open(ruta, "r", encoding="utf-8") as f:
                datos = json.load(f)
            if time.time() - float(datos.get("timestamp") or 0) > self._CHECKPOINT_MAX_EDAD_SEG:
                return
            if not datos.get("history"):
                return
            self._active_session = {
                "history": list(datos["history"]),
                "turn": int(datos.get("turn") or 0),
                "workspace_dir": datos.get("workspace_dir") or "",
                "task": datos.get("task") or "",
                "timestamp": float(datos.get("timestamp") or 0),
                "files_read": set(datos.get("files_read") or []),
                "loaded_skills": list(datos.get("loaded_skills") or []),
                "mcp_objetivo": datos.get("mcp_objetivo") or None,
                "execution_target": datos.get("execution_target"),
                "node_id": datos.get("node_id") or None,
                "remote_subdir": datos.get("remote_subdir") or "",
                "anchor": datos.get("anchor"),
                "budget": datos.get("budget"),
                "unresolved_command_failures": datos.get("unresolved_command_failures") or {},
                # Incluye las búsquedas cortadas por el plazo; sin ellas, «continúa» daría un «no
                # existe» falso.
                "busquedas_cortadas": (datos.get("busquedas_cortadas")
                                       if isinstance(datos.get("busquedas_cortadas"), dict) else {}),
                "unresolved_web_audit": datos.get("unresolved_web_audit"),
                "indice_dom_web": datos.get("indice_dom_web"),
                "evidencia": datos.get("evidencia") or {},
                "restaurada_de_disco": True,
            }
            # Con cuaderno propio es un agente de Atlas: lo relanza `activar_agente`.
            # Los de equipo (os_sessions/equipos/<id>) sí retoman con «continúa».
            if self.cuaderno and os.path.basename(os.path.dirname(os.path.normpath(self.cuaderno))) == "equipos":
                console.print(
                    f"[dim]💾 Misión del equipo «{os.path.basename(os.path.normpath(self.cuaderno))}» recuperada "
                    f"del disco (turno {self._active_session['turn']}): se puede continuar con \"continúa\".[/dim]"
                )
            elif self.cuaderno:
                console.print(
                    f"[dim]💾 «{os.path.basename(self.cuaderno)}» dejó una misión a medias "
                    f"(turno {self._active_session['turn']}). Atlas puede relanzarlo cuando quiera.[/dim]"
                )
            else:
                console.print(
                    f"[dim]💾 Misión anterior recuperada del disco (turno {self._active_session['turn']}, "
                    f"{os.path.basename(self._active_session['workspace_dir'] or '') or 'workspace'}): "
                    f"se puede continuar con \"continúa\".[/dim]"
                )
        except Exception as e:
            logger.warning(f"[Checkpoint] No se pudo restaurar la misión guardada: {e}")

    def _borrar_checkpoint(self) -> None:
        try:
            ruta = self._ruta_checkpoint()
            if os.path.isfile(ruta):
                os.remove(ruta)
        except Exception:
            pass

    def _marcar_checkpoint_contado(self) -> None:
        """Marca el punto de control como contado al terminar la misión (`_finalize_os_mission`).

        Si sigue en disco, el arranque no la cuenta como a medias. Un «continúa» lo reescribe sin
        la marca.
        """
        try:
            ruta = self._ruta_checkpoint()
            if not os.path.isfile(ruta):
                return
            with open(ruta, "r", encoding="utf-8") as f:
                datos = json.load(f)
            if not isinstance(datos, dict) or datos.get("aviso_al_arrancar"):
                return
            datos["aviso_al_arrancar"] = {"cuando": time.time(), "por": "finalizada"}
            from core.paths import escribir_entero
            escribir_entero(ruta, json.dumps(datos, ensure_ascii=False), reintentos=0)
        except Exception as e:
            logger.warning(f"[Checkpoint] No se pudo marcar como contada la misión cerrada: {e}")

    def has_active_session(self) -> bool:
        """Indica si existe una sesión previa en memoria lista para continuar."""
        return bool(self._active_session and self._active_session.get("history"))

    def get_active_session_info(self) -> dict:
        """Devuelve los metadatos de la sesión en memoria si está activa."""
        if not self.has_active_session():
            return {}
        return {
            "task": self._active_session.get("task", ""),
            "workspace_dir": self._active_session.get("workspace_dir", ""),
            "turn": self._active_session.get("turn", 0),
            "timestamp": self._active_session.get("timestamp", 0),
            "files_count": len(self._active_session.get("files_read", set())),
        }

    def clear_active_session(self) -> None:
        """Descarta la sesión en memoria (y su checkpoint) para forzar un inicio desde cero."""
        self._active_session = None
        self._borrar_checkpoint()


    def cleanup(self):
        self._limpiar_procesos_de_fondo(self.background_processes)

    @staticmethod
    def _limpiar_procesos_de_fondo(procesos: dict) -> None:
        """Mata los procesos de fondo y sus hijos, y vacía el registro.

        Recibe el diccionario, no la instancia, para que `atexit` no retenga el orquestador.
        """
        if not procesos:
            return
        console.print("[bold red]🧹 [Cleanup] Limpiando procesos de fondo activos...[/bold red]")
        try:
            import psutil
        except ImportError:
            psutil = None
            
        for pid, p_info in list(procesos.items()):
            try:
                if psutil:
                    try:
                        parent = psutil.Process(pid)
                        for child in parent.children(recursive=True):
                            try:
                                child.kill()
                            except Exception:
                                pass
                        parent.kill()
                    except psutil.NoSuchProcess:
                        pass
                else:
                    proc = p_info["proc"]
                    try:
                        proc.terminate()
                        for _ in range(5):
                            if proc.returncode is not None:
                                break
                            time.sleep(0.1)
                        if proc.returncode is None:
                            proc.kill()
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
            except Exception as e:
                logger.error(f"Error al limpiar PID {pid}: {e}")
        procesos.clear()

    def _abrir_para_el_usuario(self, ruta: str) -> bool:
        """Abre un documento en el escritorio de este equipo; devuelve True solo si se lanzó.

        Lo abierto va a `_abiertos_para_el_usuario`, para no reabrirlo al cerrar la misión.
        Sin escritorio no abre nada.
        """
        hay_pantalla = (platform.system() in ("Windows", "Darwin")
                        or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        if not hay_pantalla or not ruta or not os.path.isfile(ruta):
            return False
        try:
            if platform.system() == "Windows":
                os.startfile(ruta)
            else:
                lanzador = "open" if platform.system() == "Darwin" else "xdg-open"
                if lanzador == "xdg-open" and not shutil.which("xdg-open"):
                    return False
                # Sin esperar más de 5 s: el lanzador puede seguir vivo hasta cerrar el visor.
                # A los 5 s se da por lanzado; no se mata.
                proceso = subprocess.Popen([lanzador, ruta], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    if proceso.wait(timeout=5) != 0:
                        return False
                except subprocess.TimeoutExpired:
                    pass
        except Exception as e:
            logger.warning(f"No se pudo abrir '{os.path.basename(ruta)}' automáticamente: {e}")
            return False
        abiertos = getattr(self, "_abiertos_para_el_usuario", None)
        if abiertos is None:
            abiertos = self._abiertos_para_el_usuario = set()
        abiertos.add(os.path.abspath(ruta))
        return True

    def _registrar_documento_generado(self, abs_path: str, reemplaza: str = ""):
        """Apunta un documento para entregarlo al terminar; su escritura cuenta en «Archivos
        editados».

        `reemplaza`: ruta de la versión anterior, que ocupa su sitio. Va a `documents_written`,
        no a `files_written`.
        """
        if not hasattr(self, "documentos_generados") or self.documentos_generados is None:
            self.documentos_generados = []
        abs_norm = os.path.abspath(abs_path)
        viejo = os.path.abspath(reemplaza) if reemplaza else ""
        if viejo and viejo in self.documentos_generados and abs_norm not in self.documentos_generados:
            self.documentos_generados[self.documentos_generados.index(viejo)] = abs_norm
            logger.debug(f"[OSOrchestrator] Documento formal {viejo} sustituido por {abs_norm}")
        elif abs_norm not in self.documentos_generados:
            self.documentos_generados.append(abs_norm)
            logger.debug(f"[OSOrchestrator] Documento formal registrado: {abs_norm}")
        _record(self, "record_document_write")

    def _restaurar_evidencia(self, ev) -> None:
        """Restaura la evidencia guardada de una misión que se retoma, sobre la de fábrica.

        Respeta el tipo del valor de fábrica: un diccionario guardado como True rompe las puertas
        de `done`.
        """
        if not isinstance(ev, dict):
            return
        for k, v in ev.items():
            if k not in self._evidencia:
                continue
            patron = self._evidencia[k]
            if isinstance(patron, bool):
                self._evidencia[k] = bool(v)
            elif isinstance(patron, int):
                # Un valor no numérico no impide restaurar las demás claves.
                try:
                    self._evidencia[k] = int(v or 0)
                except (TypeError, ValueError):
                    self._evidencia[k] = 0
            elif isinstance(patron, dict):
                if isinstance(v, (list, tuple)):
                    v = {r: os.path.getmtime(r) for r in v if isinstance(r, str) and os.path.isfile(r)}
                self._evidencia[k] = dict(v) if isinstance(v, dict) else {}
            elif isinstance(patron, str):
                self._evidencia[k] = v if isinstance(v, str) else ""
            else:
                self._evidencia[k] = bool(v)

    def _fotos_al_chat(self, abs_path: str, imagenes) -> None:
        """Añade al chat del panel las fotos que mira el agente (`HERRAMIENTAS_CON_IMAGEN`).

        El panel solo sirve imágenes con ese nombre (`_resolver_ruta_imagen`). Nunca lanza.
        """
        try:
            gui = self._chat_gui() or getattr(self, "gui", None)
            if not gui or not hasattr(gui, "append_chat_signal"):
                return
            nombre = os.path.basename(abs_path)
            rotulo = "Diapositiva" if os.path.splitext(abs_path)[1].lower() in (".pptx", ".potx", ".ppt") else "Página"
            for ruta in imagenes or []:
                base = os.path.basename(ruta)
                hoja = re.search(r"_h(\d+)-(\d+)\.jpg$", base)
                suelta = re.search(r"_p(\d+)\.jpg$", base)
                if hoja:
                    que = f"{rotulo}s {hoja.group(1)}-{hoja.group(2)}"
                elif suelta:
                    que = f"{rotulo} {suelta.group(1)}"
                else:
                    que = "Foto"
                gui.append_chat_signal.emit("image", json.dumps(
                    {"path": ruta, "titulo": f"{que} de «{nombre}»"}, ensure_ascii=False))
        except Exception:
            pass

    def _esfuerzo_de_documento(self, rapido: bool = False) -> str:
        """Esfuerzo «low» para misiones de documentos si el turno pensaría más; si no, "" y manda el
        rol. No se baja a «ninguno», que es la trampa. En modo `rapido` no se aplica: forzaría a
        pensar.
        """
        try:
            from core.config import get_reasoning_effort_for_model
            del_rol = get_reasoning_effort_for_model(getattr(self.api, "model", "") or "",
                                                     disable_thinking=rapido, role="os_agent")
        except Exception:
            return ""
        return "low" if del_rol in ("high", "medium") else ""

    def _fotos_para_el_modelo(self, abs_path: str, paginas=None) -> str:
        """Deja las fotos de un documento para el modelo, en el turno siguiente;
        devuelve la línea que se añade al resultado.

        La versión mirada va a `documentos_mirados`, que comprueba la puerta de `done`.
        """
        nombre = os.path.basename(abs_path)
        ev = getattr(self, "_evidencia", None)
        if not self._modelo_del_agente_ve():
            if ev is not None:
                ev["documentos_sin_fotos"] = "tu modelo no mira imágenes"
            return (f"\n[Sin fotos de `{nombre}`: tu modelo no mira imágenes. Revísalo por la estructura "
                    f"(abrir_documento) y dilo en el summary.]")
        try:
            from core.documentos import IMAGENES, fotos_de_documento
            if os.path.splitext(abs_path)[1].lower() in IMAGENES:
                fotos = {"ok": True, "imagenes": [abs_path], "detalle": "la imagen entera", "motor": "sin convertir"}
            else:
                fotos = fotos_de_documento(abs_path, paginas)
        except Exception as e:
            fotos = {"ok": False, "problema": str(e)}
        if not fotos.get("ok"):
            if ev is not None:
                try:
                    from core.documentos import office_por_com, ruta_soffice
                    sin_motor = not (office_por_com(os.path.splitext(abs_path)[1]) or ruta_soffice()) \
                        and os.path.splitext(abs_path)[1].lower() != ".pdf"
                except Exception:
                    sin_motor = False
                if sin_motor:
                    ev["documentos_sin_fotos"] = fotos.get("problema") or "no salieron"
                else:
                    # Registra solo este documento para que la puerta deje de pedirlo; los demás
                    # siguen.
                    ev.setdefault("fotos_fallidas", {})[os.path.abspath(abs_path)] = os.path.getmtime(abs_path)
            return (f"\n[Sin fotos de `{nombre}`: {fotos.get('problema') or 'no salieron'}. Revísalo por la "
                    f"estructura (abrir_documento) y dilo en el summary.]")
        nuevo = {
            "ruta": fotos["imagenes"][0],
            "rutas": list(fotos["imagenes"]),
            "nombre": nombre,
            "url": "",
            "documento": os.path.abspath(abs_path),
            "mtime": os.path.getmtime(abs_path),
            "firmas": {nombre: getattr(self, "_firma_de_fichero", lambda _r: "")(abs_path)},
            "detalle": fotos.get("detalle") or "",
            # Un documento cuenta como revisado solo si las fotos lo cubren entero;
            # unas miniaturas o un zoom parcial no bastan.
            "documentos": ([(os.path.abspath(abs_path), os.path.getmtime(abs_path))]
                           if fotos.get("cubre_todo", True) else []),
        }
        previo = getattr(self, "_captura_para_el_modelo", None)
        if isinstance(previo, dict) and previo.get("rutas"):
            # Si hay varios documentos en el turno, viajan todos, con un máximo de 8 rutas
            # por el coste en tokens de cada imagen.
            nuevo["rutas"] = (list(previo.get("rutas") or []) + nuevo["rutas"])[:8]
            nuevo["nombre"] = f"{previo.get('nombre')}, {nombre}"
            nuevo["detalle"] = f"{previo.get('detalle')}; {nuevo['detalle']}"
            nuevo["documentos"] = list(previo.get("documentos") or []) + nuevo["documentos"]
            nuevo["firmas"] = dict(previo.get("firmas") or {}, **nuevo["firmas"])
        self._captura_para_el_modelo = nuevo
        self._fotos_al_chat(abs_path, fotos["imagenes"])
        textos = fotos.get("textos") or {}
        texto_paginas = "".join(f"\n— Texto de la página {n}: {t or '(sin texto: es imagen)'}"
                                for n, t in sorted(textos.items()))
        return (f"\n📸 Fotos de `{nombre}` ({fotos.get('detalle')}; con {fotos.get('motor')}): te llegan en el "
                f"turno siguiente. Míralas antes de darlo por bueno; una página grande con abrir_documento "
                f"y \"paginas\": [n]." + texto_paginas)

    def _siguiente_version(self, abs_origen: str, ext: str) -> str:
        """`informe.docx` -> `informe_v2.docx`; `informe_v2.docx` -> `informe_v3.docx`, sin pisar nada."""
        carpeta = os.path.dirname(abs_origen)
        raiz = os.path.splitext(os.path.basename(abs_origen))[0]
        m = re.match(r"^(.*)_v(\d+)$", raiz)
        base, n = (m.group(1), int(m.group(2)) + 1) if m else (raiz, 2)
        while os.path.exists(os.path.join(carpeta, f"{base}_v{n}{ext}")):
            n += 1
        return os.path.join(carpeta, f"{base}_v{n}{ext}")

    async def _run_command(self, command: str, run_in_background: bool = False, timeout_s: float = 120.0, workdir: str = None) -> tuple:
        """Ejecuta un comando y devuelve `(stdout, stderr, código_de_salida)`.

        El código de salida es la señal fiable: el texto depende del idioma y del ancho de la
        consola.
        """
        logger.info(f"Ejecutando comando: {command} (Background={run_in_background})")
        
        # Evitar suicidio del proceso Python padre
        cmd_lower = command.lower()
        my_pid = str(os.getpid())
        
        # Quita el contenido entre comillas, para no dar falsos positivos con commits o echo.
        # Lo conserva si no tiene espacios (argumentos cortos).
        clean_cmd = cmd_lower
        quoted_strings = re.findall(r'"([^"]*)"|\'([^\']*)\'', cmd_lower)
        for q1, q2 in quoted_strings:
            val = q1 or q2
            if val:
                if " " in val:
                    clean_cmd = clean_cmd.replace(f'"{val}"', '').replace(f"'{val}'", '')
                else:
                    clean_cmd = clean_cmd.replace(f'"{val}"', val).replace(f"'{val}'", val)

        is_suicide = False
        reason = ""

        # Impide matar este proceso orquestador por su PID.
        # No bloquea scripts concretos como `pkill -f server_python.py`.
        import re as _re

        # El PID se compara como número completo, no como subcadena.
        # Los verbos de matar vienen de `_PROCESS`.
        if (_re.search(rf"(?<!\d){my_pid}(?!\d)", clean_cmd)
                and any(_re.search(p, clean_cmd) for p in _PROCESS)):
            is_suicide = True
            reason = f"intenta matar específicamente el PID {my_pid} de este propio orquestador"
        elif _re.search(r"\btaskkill\b.*/im\s+python", clean_cmd) or \
             _re.search(r"\bkillall\b.*\bpython", clean_cmd) or \
             _re.search(r"\bpkill\b.*?\bpython[3w]?\b", clean_cmd) or \
             _re.search(r"\bstop-process\b.*?-name\s+python", clean_cmd) or \
             _re.search(r"\bstop-process\b.*?-processname\s+python", clean_cmd):
            is_suicide = True
            reason = "intenta detener procesos de 'python' globalmente, lo que causaría el suicidio del orquestador"
            
        if is_suicide:
            logger.warning(f"Comando bloqueado por prevención de suicidio de proceso: {command}")
            return "", f"❌ Comando bloqueado por seguridad: El comando {reason}. Por favor, evite matar el proceso Python del agente. Si necesita liberar un puerto, identifique el PID del proceso específico de ese puerto (ej: usando netstat) y mátelo directamente por su PID sin afectar a otros procesos Python.", 126

        os_name = platform.system()
        tracker_tag = "[CWD_TRACKER]"
        command_to_run = command
        
        if os_name == "Windows":
            # El escapado lo decide `translate_for_shell`. Aquí solo se mira si el comando acaba
            # en `&` de bash, que pide segundo plano.
            
            if re.search(r"&\s*['\"\}\)]*\s*$", command.strip()):
                command = re.sub(r"&\s*(['\"\}\)]*\s*)$", r"\1", command.strip())
                command_to_run = command
                run_in_background = True
            
            if not run_in_background:
                command_to_run = envolver_con_codigo_de_salida(command, tracker_tag)
            # Fuerza UTF-8 en la salida de PowerShell; si no, los acentos se rompen.
            # Va antes del envoltorio, que necesita `$LASTEXITCODE` limpio.
            command_to_run = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                + command_to_run
            )
            shell_cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command_to_run]
        else:
            if not run_in_background:
                # Guarda `$?` antes de `pwd`, que siempre tiene éxito, para devolver el código real
                # del comando.
                command_to_run = f"{command}\n__rc=$?\necho \"{tracker_tag}\"\npwd\nexit $__rc"
            # Usa bash si existe: en Debian y Ubuntu `sh` es dash, sin `[[ ]]`, `source` ni arrays.
            # Solo cae a sh en contenedores sin bash.
            import shutil as _shutil
            shell_cmd = [_shutil.which("bash") or "/bin/sh", "-c", command_to_run]

        # Evita prompts interactivos en los caminos de fondo y normal.
        env = os.environ.copy()
        env["PIP_NO_INPUT"] = "1"
        env["PYTHONKEYRING"] = "keyring.backends.null.Keyring"
        env["PYTHONUNBUFFERED"] = "1"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["NPM_CONFIG_YES"] = "true"
        env["DEBIAN_FRONTEND"] = "noninteractive"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"

        if run_in_background:
            try:
                for p_pid, p_info in list(self.background_processes.items()):
                    if p_info["proc"].returncode is not None:
                        self.background_processes.pop(p_pid, None)

                log_file_path = os.path.join(self.workspace_dir, "background.log")
                if not self.background_processes:
                    if os.path.exists(log_file_path):
                        try:
                            os.remove(log_file_path)
                        except:
                            pass
                
                # Log compartido: se lee solo desde su tamaño previo.
                try:
                    log_offset_bg = os.path.getsize(log_file_path)
                except OSError:
                    log_offset_bg = 0

                log_file = open(log_file_path, "a", encoding="utf-8")

                # Evitar propagación de señales en Windows usando flags
                proc = None  # Existe si `create_subprocess_exec` falla; lo usa el except.
                extra_args = {}
                if os_name == "Windows":
                    # CREATE_NEW_PROCESS_GROUP evita que Ctrl+C llegue al padre. No importar
                    # `subprocess` dentro de una rama: volvería local el nombre en toda la función.
                    extra_args["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                else:
                    # Grupo de procesos propio: es lo que permite matar el árbol
                    # entero con killpg en Linux (ver _matar_arbol).
                    extra_args["start_new_session"] = True

                try:
                    proc = await asyncio.create_subprocess_exec(
                        *shell_cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=log_file,
                        stderr=log_file,
                        cwd=workdir if workdir and os.path.isdir(workdir) else self.workspace_dir,
                        env=env,
                        **extra_args
                    )
                finally:
                    log_file.close()
                pid = proc.pid
                self.background_processes[pid] = {
                    "proc": proc,
                    "command": command,
                    "started_at": time.time(),
                    "log_file": log_file_path
                }

                # Sondea hasta ~3 s para detectar fallos de arranque inmediatos.
                # Sondear en vez de dormir un tiempo fijo, porque el arranque varía.
                arranque_bytes = 0
                for _ in range(12):  # hasta ~3 s
                    await asyncio.sleep(0.25)
                    if proc.returncode is not None:
                        break
                    try:
                        arranque_bytes = os.path.getsize(log_file_path)
                    except OSError:
                        arranque_bytes = 0
                    if arranque_bytes > log_offset_bg:
                        break

                if proc.returncode is not None:
                    self.background_processes.pop(pid, None)
                    tail = ""
                    try:
                        with open(log_file_path, "rb") as f:
                            tail = f.read().decode("utf-8", errors="ignore").strip()[-2000:]
                    except Exception:
                        pass
                    detalle = f"\nSalida del proceso:\n{tail}" if tail else ""
                    return (
                        "",
                        f"❌ El proceso en segundo plano terminó de inmediato (código de salida "
                        f"{proc.returncode}); no llegó a quedarse corriendo.{detalle}",
                        proc.returncode,
                    )

                # PID del envoltorio: `taskkill /T` mata el árbol; `Stop-Process`, solo la rama
                # superior. Devuelve al modelo la salida de arranque.
                arranque = ""
                try:
                    with open(log_file_path, "rb") as f:
                        f.seek(log_offset_bg)
                        arranque = f.read().decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
                if arranque:
                    if len(arranque) > 1500:
                        arranque = arranque[:1500] + "\n… (recortado; el resto está en el log)"
                    bloque_arranque = f"\n\nSalida del proceso al arrancar:\n{arranque}"
                else:
                    bloque_arranque = (
                        "\n\n(No imprimió nada todavía. Si esperabas un mensaje de arranque, "
                        f"míralo en `background.log` dentro de unos segundos.)"
                    )

                rel_log = os.path.relpath(log_file_path, self.workspace_dir).replace("\\", "/")
                if os_name == "Windows":
                    como_parar = (
                        f"PID {pid} es el del envoltorio de PowerShell, no el del programa. "
                        f"Para detenerlo usa `taskkill /T /F /PID {pid}`, que se lleva el árbol "
                        f"entero; con `Stop-Process -Id {pid}` el programa sobrevive y sigue "
                        f"ocupando su puerto."
                    )
                else:
                    como_parar = (
                        f"PID {pid} es el de la shell que lo envuelve, con su propio grupo de procesos. "
                        f"Para detenerlo con todo su árbol usa `kill -TERM -- -{pid}` (el guion antes "
                        f"del PID apunta al grupo); un `kill {pid}` a secas deja vivo al programa "
                        f"y su puerto ocupado."
                    )
                return (
                    f"✅ Proceso iniciado en segundo plano exitosamente con PID {pid}."
                    f"{bloque_arranque}\n\n"
                    f"El resto de su salida y sus errores siguen escribiéndose en `{rel_log}` — "
                    f"míralo ahí si algo no responde como esperas; este proceso no imprime nada "
                    f"más en esta consola.\n"
                    f"{como_parar}",
                    "",
                    0,
                )
            except Exception as e:
                return "", f"❌ Error iniciando proceso en segundo plano: {e}", 1
        else:
            # Código 124 (timeout): en un instalador significa instalación incompleta; ver
            # `_veredicto_timeout_124` y `AVISO_INSTALADOR_TIMEOUT`.
            aviso_124 = AVISO_INSTALADOR_TIMEOUT if es_comando_instalador(command) else AVISO_TIMEOUT
            try:
                # Evitar propagación de señales en Windows usando flags
                proc = None  # Existe si `create_subprocess_exec` falla; lo usa el except.
                extra_args = {}
                if os_name == "Windows":
                    extra_args["creationflags"] = subprocess.CREATE_NO_WINDOW
                else:
                    extra_args["start_new_session"] = True

                proc = await asyncio.create_subprocess_exec(
                    *shell_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=workdir if workdir and os.path.isdir(workdir) else self.workspace_dir,
                    env=env,
                    **extra_args
                )
                
                stdout_chunks = []
                stderr_chunks = []
                
                # Por trozos, no con `readline()` (tope de 64 KiB por línea); se decodifica por
                # líneas para no partir caracteres. Si la lectora muere, se bloquea.
                async def leer(stream, trozos, consola):
                    def volcar(datos):
                        lineas = []
                        for line in datos.splitlines(keepends=True):
                            decoded = ""
                            # latin1 nunca falla: por eso va la última y no hay nada detrás de
                            # ella.
                            for enc in ["utf-8", "cp1252", "latin1"]:
                                try:
                                    decoded = line.decode(enc)
                                    break
                                except UnicodeDecodeError:
                                    pass
                            lineas.append(decoded)
                        texto = "".join(lineas)
                        trozos.append(texto)
                        # Un fallo al escribir en la consola no debe parar la lectura de la salida.
                        try:
                            consola.write(texto)
                            consola.flush()
                        except Exception:
                            pass

                    pendiente = bytearray()
                    try:
                        while True:
                            trozo = await stream.read(65536)
                            if not trozo:
                                break
                            corte = trozo.rfind(b"\n") + 1
                            if corte:
                                volcar(bytes(pendiente) + trozo[:corte])
                                pendiente = bytearray(trozo[corte:])
                            else:
                                pendiente += trozo
                    finally:
                        # Vuelca lo que quede sin salto de línea, incluida la pregunta en la que
                        # quedó esperando si el comando agota su tiempo.
                        if pendiente:
                            volcar(bytes(pendiente))

                # Espera por tiempo para no bloquear el bucle Proactor de Windows.
                stdout_task = asyncio.create_task(leer(proc.stdout, stdout_chunks, sys.stdout))
                stderr_task = asyncio.create_task(leer(proc.stderr, stderr_chunks, sys.stderr))
                
                start_time = time.time()
                # Límite de espera fijado por quien llama (`timeout_s`).
                timeout_limit = timeout_s
                timed_out = False

                try:
                    while proc.returncode is None:
                        if time.time() - start_time > timeout_limit:
                            timed_out = True
                            break
                        await asyncio.sleep(0.1)
                except asyncio.CancelledError:
                    # Al cancelarse, mata el árbol de `proc` por PID, nunca por nombre.
                    # `shield` evita que una segunda cancelación corte el `taskkill` a medias.
                    matar = asyncio.ensure_future(self._matar_arbol(proc))
                    try:
                        await asyncio.shield(matar)
                    except (asyncio.CancelledError, Exception):
                        pass
                    stdout_task.cancel()
                    stderr_task.cancel()
                    raise

                if timed_out:
                    await self._matar_arbol(proc)
                    stdout_task.cancel()
                    stderr_task.cancel()
                    # Espera a que las tareas canceladas vuelquen sus fragmentos antes de leerlos.
                    try:
                        await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
                    except Exception:
                        pass
                    aviso = f"⏱️ El comando alcanzó su límite de {timeout_limit:.0f}s.\n{aviso_124}"
                    sys.stderr.write(f"\n{aviso}\n")
                    sys.stderr.flush()
                    return "".join(stdout_chunks), "".join(stderr_chunks) + f"\n{aviso}", CODIGO_TIMEOUT
                else:
                    # Esperar brevemente a que se lean los últimos fragmentos de salida
                    try:
                        await asyncio.wait_for(asyncio.gather(stdout_task, stderr_task), timeout=5.0)
                    except Exception:
                        pass

                out_str = "".join(stdout_chunks).strip()
                err_str = "".join(stderr_chunks).strip()
                
                if not run_in_background and tracker_tag in out_str:
                    parts = out_str.rsplit(tracker_tag, 1)
                    out_str = parts[0].strip()
                    new_cwd = parts[1].strip()
                    if new_cwd and os.path.isdir(new_cwd):
                        self._retarget_workspace(new_cwd)
                
                if proc.returncode != 0 and not err_str:
                    err_str = f"Comando finalizó con exit code {proc.returncode}"
                    
                return out_str, err_str, proc.returncode
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
                return "", f"⏱️ El comando alcanzó su límite de {timeout_s:.0f}s.\n{aviso_124}", CODIGO_TIMEOUT
            except Exception as e:
                await self._matar_arbol(proc)
                return "", f"❌ Error de ejecución del comando: {e}", 1

    async def _matar_arbol(self, proc) -> None:
        """Mata el proceso y todos sus descendientes.

        `proc.kill()` solo alcanza al hijo; los nietos mantienen abiertas las tuberías y `await
        proc.wait()` no volvería. Acepta `None` si `create_subprocess_exec` falló.
        """
        if proc is None:
            return
        pid = getattr(proc, "pid", None)
        if pid and platform.system() == "Windows":
            try:
                matar = await asyncio.create_subprocess_exec(
                    "taskkill", "/T", "/F", "/PID", str(pid),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(matar.wait(), timeout=10)
            except Exception:
                pass
        elif pid:
            # En Linux/macOS el proceso tiene su propio grupo (start_new_session=True), así que
            # killpg alcanza también a sus descendientes.
            try:
                import signal as _signal
                os.killpg(os.getpgid(pid), _signal.SIGTERM)
                await asyncio.sleep(0.5)
                os.killpg(os.getpgid(pid), _signal.SIGKILL)
            except Exception:
                pass
        try:
            proc.kill()
        except Exception:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except Exception:
            pass

    @staticmethod
    def _puertos_de_atlas() -> set:
        """Puertos donde escucha el propio Atlas: panel, proxy de Antigravity y motor de WhatsApp."""
        from urllib.parse import urlparse
        propios = set()
        try:
            propios.add(int(os.environ.get("ATLAS_WEB_PORT", "8000")))
        except ValueError:
            propios.add(8000)
        for variable, por_defecto in (("ANTIGRAVITY_BASE_URL", "http://127.0.0.1:8088"),
                                      ("ATLAS_WHATSAPP_URL", "http://127.0.0.1:8790")):
            try:
                puerto = urlparse(os.environ.get(variable) or por_defecto).port
            except ValueError:
                puerto = None
            propios.add(puerto or urlparse(por_defecto).port)
        return propios

    def _kill_process_on_port(self, port: int):
        """Mata a quien escucha en `port`, salvo que sea un puerto de Atlas (panel, proxy o motor de
        WhatsApp). La guardia de `_run_command` solo cubre los comandos que escribe el agente.
        """
        if port in self._puertos_de_atlas():
            logger.info(f"[Recovery Engine] El puerto {port} es del propio Atlas: no se toca.")
            return
        yo = os.getpid()
        try:
            import psutil
            intocables = {yo}
            try:
                intocables.update(p.pid for p in psutil.Process(yo).parents())
            except Exception:
                pass
            for proc in psutil.process_iter(['pid', 'name']):
                try:
                    if proc.info['pid'] in intocables:
                        continue
                    conexiones = getattr(proc, "net_connections", None) or proc.connections
                    for conn in conexiones(kind='inet'):
                        if conn.laddr and conn.laddr.port == port and conn.status == psutil.CONN_LISTEN:
                            logger.info(f"[Recovery Engine] Matando proceso PID {proc.info['pid']} en puerto {port}")
                            proc.kill()
                            proc.wait(timeout=2)
                            # Un mismo servidor tiene varios sockets en el puerto (IPv4, IPv6,
                            # conexiones establecidas): cada PID se mata una sola vez.
                            break
                except Exception:
                    pass
        except Exception:
            try:
                os_name = platform.system()
                if os_name == "Windows":
                    cmd = f'powershell.exe -NoProfile -Command "Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess | Where-Object {{ $_ -ne {yo} }} | ForEach-Object {{ Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }}"'
                    subprocess.run(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    salida = subprocess.run(["fuser", f"{port}/tcp"], capture_output=True, text=True, timeout=5).stdout
                    for pid in {int(p) for p in re.findall(r"\d+", salida)} - {yo, os.getppid()}:
                        try:
                            os.kill(pid, 9)
                        except OSError:
                            pass
            except Exception:
                pass

    async def _fijar_mcp(self, mcp_objetivo: str = None, es_reanudacion: bool = False) -> None:
        """Fija `mcp_objetivo` y `mcp_context` para la misión.

        El catálogo va en el prompt del sistema; cambiarlo a mitad de misión invalida la caché.
        Con el MCP en la PC, sale de su habilidad; no se arranca aquí.
        """
        sesion = getattr(self, "_active_session", None)
        if not mcp_objetivo and es_reanudacion and sesion:
            mcp_objetivo = sesion.get("mcp_objetivo") or None
        self.mcp_objetivo = mcp_objetivo
        self.mcp_context = ""
        # Nombre del MCP cuyo catálogo va en `mcp_context`; None si no. Si está, `cargar_skill` y
        # la brújula no añaden su habilidad `mcp_<nombre>`.
        self._catalogo_mcp_en_el_prompt = None
        en_la_pc = getattr(self, "remote_node", None) is not None
        if mcp_objetivo:
            from core.mcp_client import id_skill_mcp
            if en_la_pc and id_skill_mcp(mcp_objetivo) not in (self._loaded_skill_ids or set()):
                # No se llama a `describir` con el MCP en la PC: lo arrancaría aquí. Se carga en
                # silencio la habilidad `mcp_<nombre>`, con el mismo catálogo.
                self.cargar_skill(id_skill_mcp(mcp_objetivo), motivo="catálogo del MCP de la PC",
                                  silencioso=True)
        if mcp_objetivo and id_skill_mcp(mcp_objetivo) in (self._loaded_skill_ids or set()):
            # Si se piden el MCP y su habilidad `mcp_<nombre>`, el catálogo ya viene en ella: no se
            # añade otra vez al prompt.
            self.mcp_context = (
                f"\n\n🔌 MCP asignado: '{mcp_objetivo}'. Su catálogo de herramientas es el de la "
                f"habilidad `{id_skill_mcp(mcp_objetivo)}` de arriba; llámalas con `mcp_call`."
            )
        elif mcp_objetivo and en_la_pc:
            # Sin esa habilidad el catálogo no está disponible aquí. No se arranca el MCP en esta
            # máquina para obtenerlo.
            self.mcp_context = (
                f"\n\n🔌 MCP asignado: '{mcp_objetivo}'. Corre en la PC del usuario y su catálogo de "
                f"herramientas no está disponible aquí (no hay habilidad `{id_skill_mcp(mcp_objetivo)}` "
                f"con él). Llama a sus herramientas con `mcp_call`, que va a la PC; si no sabes el "
                f"nombre exacto de una, dilo en el resultado final en vez de inventarlo."
            )
        elif mcp_objetivo:
            try:
                from core.mcp_client import mcp_manager
                self.mcp_context = "\n\n" + await mcp_manager.describir(mcp_objetivo)
                # Solo lo que empieza por «HERRAMIENTAS DEL MCP» es catálogo de `describir`; si
                # falla o vacía, la habilidad `mcp_<nombre>` de disco es la fuente.
                if self.mcp_context.lstrip().startswith("🔌 HERRAMIENTAS DEL MCP"):
                    self._catalogo_mcp_en_el_prompt = mcp_objetivo
            except Exception as e:
                logger.warning(f"Error cargando el catálogo del MCP '{mcp_objetivo}': {e}")
                self.mcp_context = (
                    f"\n\n⚠️ Se te asignó el MCP '{mcp_objetivo}' pero no se pudo cargar su "
                    f"catálogo de herramientas ({e}). Puedes intentar `mcp_call` igual: si "
                    f"sigue fallando, dilo en el resultado final en vez de inventar el nombre "
                    f"de una herramienta que no has visto."
                )

    async def run_os_developer_mode(self, task: str, atlas_complexity: int = None, atlas_nivel: str = None, mode: str = None, skills: list = None, gui=None, obtener_susurros=None, buzon=None, mcp_objetivo: str = None, resume: bool = False, target: str = None, manifiesto=None, node_id: str = None, peticion_literal: str = "") -> tuple:
        if mode and mode.upper() == "PLAN":
            mode = "BUILD_WITH_PLAN"

        # Un agente de Atlas (`core/agentes.py`) usa este bucle con otro prompt, comandos, turnos y
        # manifiesto; sin plan maestro ni habilidades.
        self.manifiesto = manifiesto
        # Si el cierre de la misión anterior falló, `_cerrando_mision` quedó a True. Aquí se
        # reinicia (ver `_finalize_os_mission`).
        self._cerrando_mision = False
        self._partes = []
        self._partes_en_espera = []
        self._turno_ultimo_parte = 0
        self._turno_ultimo_susurro = 0
        self._turno_ultimo_aviso_parte = 0
        self._turno_ultima_lista = 0
        self._turno_ultimo_aviso_lista = 0
        self._aviso_sin_lista = False
        self._recados_para_la_lista = []
        self._turnos_solo_lista = 0
        if manifiesto is not None:
            mode = "BUILD"
            resume = False

        es_reanudacion = bool(resume and self.has_active_session())
        # Solo se copian a la carpeta los documentos de esta tarea, según su línea
        # «[Documentos de trabajo disponibles…]».
        _linea_docs = re.search(r"\[Documentos de trabajo disponibles[^\]]*\]:\s*(.+?)\.\s+(?:Se copiar|Esta misi)",
                                task or "")
        # Sin esa línea no se copia nada: copiar los documentos recientes mezclaría los de otra
        # misión.
        self._documentos_de_la_tarea = ([n.strip() for n in _linea_docs.group(1).split(", ") if n.strip()]
                                        if _linea_docs else [])
        if es_reanudacion:
            ws_previo = self._active_session.get("workspace_dir")
            if ws_previo and os.path.isdir(ws_previo):
                self.workspace_dir = ws_previo
                # Al continuar, los documentos de la tarea se copian a la carpeta de la sesión
                # previa (solo en local).
                if self._documentos_de_la_tarea and getattr(self, "remote_node", None) is None:
                    try:
                        from core.documentos import copiar_documentos_a_directorio
                        _traidos = copiar_documentos_a_directorio(ws_previo, solo=self._documentos_de_la_tarea)
                        if _traidos:
                            self._registrar_documentos_recibidos(ws_previo, _traidos)
                            task = (f"{task}\n\n📄 Copiados a tu carpeta: {', '.join(_traidos)} (cada original y "
                                    f"su .md son el mismo documento: lee uno solo).")
                    except Exception:
                        pass
            prev_files = self._active_session.get("files_read")
            if isinstance(prev_files, (set, list)):
                self._files_read_this_mission = set(prev_files)
            else:
                self._files_read_this_mission = set()
        else:
            # La sesión anterior no se descarta aquí: se descarta más abajo, al arrancar la misión
            # de verdad, junto con lo de su misión.
            self._files_read_this_mission = set()

        # Si la PC cae a mitad, las herramientas enrutadas fallan; nunca pasan al servidor en
        # silencio. Al retomar sin `node_id`, vuelve al equipo donde estaba.
        from os_agent.remote_dispatch import normalizar_target, decidir_nodo_remoto
        self.execution_target = normalizar_target(target)
        if es_reanudacion and self.execution_target is None:
            self.execution_target = self._active_session.get("execution_target")
        if es_reanudacion and not node_id and self.execution_target == "pc":
            # Solo si ese equipo sigue en el registro. Si su id cambió al regenerarse, vale la PC
            # principal.
            _id_guardado = self._active_session.get("node_id") or None
            try:
                from core.node_manager import node_manager as _nm_ck
                if _id_guardado and _id_guardado in _nm_ck._nodos:
                    node_id = _id_guardado
            except Exception:
                pass
        if node_id:
            self.execution_target = "pc"
        self.remote_node = decidir_nodo_remoto(self.execution_target, dispositivo=node_id)
        if es_reanudacion and self.remote_node is not None:
            self._remote_subdir = str(self._active_session.get("remote_subdir") or "")
        else:
            # Una misión nueva en la PC empieza en la carpeta activa que el usuario fijó en el
            # panel (Archivos → Mi PC → Activar).
            self._remote_subdir = str(getattr(self.remote_node, "carpeta_activa", "") or "")
        if manifiesto is not None and self.remote_node is not None:
            # En la PC, el agente trabaja en la carpeta de su manifiesto, no en la activa del
            # panel.
            self._remote_subdir = manifiesto.carpeta
            # La carpeta debe existir antes del primer turno: un agente que solo lee no la crearía
            # al escribir. Se crea como `create_workspace` en la PC.
            try:
                from os_agent.remote_dispatch import _r_create_workspace
                from os_agent.tool_registry import ToolContext
                _res_carpeta = await _r_create_workspace(
                    ToolContext(orch=self, args={"name": manifiesto.carpeta}), self.remote_node)
                if str(_res_carpeta).startswith(("[ERROR]", "❌")):
                    console.print(f"[yellow]⚠️ {_res_carpeta}[/yellow]")
            except Exception as e:
                console.print(f"[yellow]⚠️ No se pudo crear la carpeta del agente en la PC: {e}[/yellow]")
        if self.execution_target == "pc" and self.remote_node is None:
            aviso_pc = (
                "La tarea debía ejecutarse en la PC del usuario, pero no hay ninguna PC conectada "
                "(Atlas Sentinel fuera de línea). No se ha ejecutado nada en el servidor. "
                "Cuando el ejecutable vuelva a estar abierto en la PC, repite la petición."
            )
            if node_id:
                # Un equipo concreto que no está: se dice cuál, no "la PC".
                try:
                    from core.node_manager import node_manager as _nm_eq
                    _eq = _nm_eq._nodos.get(node_id)
                    _nombre_eq = _eq.nombre_visible if _eq is not None else node_id
                except Exception:
                    _nombre_eq = node_id
                aviso_pc = (
                    f"La tarea debía ejecutarse en el equipo «{_nombre_eq}», pero no está conectado. "
                    "No se ha ejecutado nada en ningún otro equipo ni en el servidor. "
                    "Cuando su ejecutable vuelva a estar abierto, repite la petición."
                )
            console.print(f"[bold red]🖥️ {aviso_pc}[/bold red]")
            return aviso_pc, aviso_pc
        if not es_reanudacion:
            # `_active_session` solo se lee al retomar.
            self.clear_active_session()
            # Lo escrito es de la misión. El guardián de sintaxis de `done` no tiene válvula: un
            # .py roto bloquearía las siguientes. En reanudación no se toca.
            self._recently_written = set()
            self._leidos_tras_escritura = set()
            # Ruta en disco de cada fichero que el ancla da por creado.
            self._rutas_del_ancla = {}
            # Marca del contador de escritos. Es del cliente de API, compartido en el proceso: solo
            # vuelve a cero al crearlo (ver `_archivos_escritos`).
            self._sintaxis_vista = {}
            self._escritos_al_empezar = self._archivos_escritos(total=True)
            # Las habilidades soltadas son de la misión: la puerta de
            # `_evidencia_faltante_para_done` las cuenta como cargadas. Al retomar se conservan.
            self._skills_usadas = []
        if self.remote_node is not None:
            console.print(
                f"[bold cyan]🖥️ Misión enrutada a la PC del usuario:[/bold cyan] "
                f"[bold white]{self.remote_node.name}[/bold white] ({self.remote_node.os_info}) "
                f"→ workspace {self._remote_working_dir()}"
            )

        self._buzon = buzon
        self.auto_approve = False
        # Actividad del usuario al dejar sin contestar un permiso (ver `_sigue_sin_contestar`);
        # viaja con la puerta de permisos y `question`.
        self._calla_desde = None
        self._permiso_en_curso = None
        self._opciones_de_la_pregunta = None
        self.read_cache = {}
        self._failed_tool_history = {}
        self.documentos_generados = []
        self._abiertos_para_el_usuario = set()
        self.entregable_declarado = None
        # El cierre no reabre una puerta que el último `done` ya cerró.
        self._ultimo_resumen_de_done = ""
        # El auto-aprobado es por misión: un «siempre» de otra misión no debe autorizar esta.
        # El modo se fija más abajo, con `mode_upper`.
        self.permissions.reset()
        # Lo aparcado se vacía solo en una misión nueva: un «continúa» es la misma misión. Lo
        # pendiente se informa al cerrar, acabe como acabe.
        if not es_reanudacion:
            self.review_queue.reset()
        self._revision_informada = False
        # Señales que disparan el recordatorio de estado (ver _reanchor_if_due).
        self._hechos_desde_ancla = 0
        self._reescrituras_desde_ancla = 0

        # Presupuesto de turnos proporcional a la complejidad y ancla de hechos
        # que sobrevive a las compactaciones. Ver os_agent/session.py.
        self.turn_budget = TurnBudget(complexity=atlas_complexity or 2)
        self.mission_anchor = MissionAnchor(objetivo=task)
        # La petición literal del usuario, tal cual. `task` llega redactado por Atlas.
        _literal = " ".join(str(peticion_literal or "").split())
        self._pedido_completo = _literal          # entero: la limpieza de portada compara contra esto
        self.mission_anchor.pedido_literal = _literal[:1500] + (f"… (+{len(_literal) - 1500} caracteres)" if len(_literal) > 1500 else "")
        self._comandos_de_lectura, self._frenos_de_cambio, self._comando_frenado = [], set(), None
        self._plan_lo_vio_el_usuario = True
        # Lo buscado y lo escrito siguen valiendo en un «continúa» de la misma misión.
        if not es_reanudacion:
            self._corpus_de_fuentes, self._textos_escritos, self._paginas_abiertas = [], {}, {}
            self._lecturas_de_datos, self._lecturas_de_adjuntos = [], []
        self._estados_de_fichero, self._compilados_iguales = {}, {}     # también en un «continúa»: es otro encargo
        self._version_fotografiada = {}
        self._racha_de_remedir = {"nombre": "", "veces": 0}
        self._acabado_revisado = set()
        # Evidencia para la brújula y las puertas de `done` (os_agent/mission_phases.py). Sale de
        # los resultados de las herramientas, no del modelo.
        self._evidencia = {
            "servidor_ejecutado": False,
            "pruebas_ok": False,
            "pruebas_fallidas": False,
            "web_auditada_ok": False,
            "captura_tomada": False,
            "auditoria_hecha": False,
            "revision_hecha": False,
            # Contadores, no banderas. `intentos_web` distingue no haber mirado la página de haber
            # fallado al abrirla (ver `_tope_de_puerta`).
            "imagenes_generadas": 0,
            "intentos_web": 0,
            # Ruta -> mtime de cada documento cuyas fotos ya llegaron al modelo
            # (`_puente_de_la_vista`). Lo lee la puerta `documento`.
            "documentos_mirados": {},
            "documentos_sin_fotos": "",
            # Versiones que editar_documento sustituyó por otra, y documentos
            # cuya foto no pudo salir en su versión actual (ruta -> mtime).
            "documentos_reemplazados": {},
            "fotos_fallidas": {},
            # Versión de cada documento cuya estructura ya se mostró (ruta -> mtime).
            # `abrir_documento` con `paginas` solo da el zoom de esas.
            "estructuras_vistas": {},
        }
        # Instante de inicio de la misión. Los documentos anteriores a él los trajo el
        # usuario y no cuentan como mirados.
        self._inicio_mision = time.time()
        # Captura que una herramienta deja para el modelo en el turno siguiente.
        # Fecha de la última ya mostrada (ver `_puente_de_la_vista`).
        self._captura_para_el_modelo = None
        self._mtime_ultima_captura = None
        self._fase_actual = None
        # Ruta del plan maestro de la misión: write_file no la sobrescribe. Se reinicia
        # en cada misión.
        self._plan_protegido = None
        self._turno_ultima_brujula = 0
        self._aviso_estancada_en = -1
        self._bloqueos_done = {}
        # Motivo por el que el último `done` no pudo evaluar las puertas ("" si se
        # evaluaron). Ver `_evidencia_faltante_para_done`.
        self._puertas_sin_evaluar = ""
        self._unresolved_command_failures = {}
        # Búsquedas que agotaron su plazo (124) sin terminar de mirar (ver
        # `tool_registry._anotar_busqueda_cortada` y la puerta de `done`).
        self._busquedas_cortadas = {}
        self._unresolved_web_audit = None
        # Radiografía de la última página auditada (`inspect_web`). Evidencia de la puerta del
        # encargo: lo que pinta el navegador, no el agente.
        self._indice_dom_web = None
        # Motivo del último rechazo de la puerta del encargo.
        # Si la puerta deja pasar la misión, esta se entrega incompleta con ese motivo.
        self._ultimo_rechazo_encargo = ""
        self._motivo_rechazo_encargo = ""
        self._fallos_transporte = 0
        # Fallos de parseo seguidos (respuestas sin herramienta). Solo se reinician tras
        # una respuesta legible y sobreviven a una reanudación.
        self._parse_fallos = 0
        # Cuerpos de las habilidades cargadas, por id: es lo que permite
        # soltar una con skill(action="unload") sin tocar las demás.
        self._skill_bloques = {}
        self._skills_context_base = ""
        # MCP cuyo catálogo entero va en el prompt del sistema (lo decide `_fijar_mcp`).
        # Se limpia aquí: `cargar_skill` lo consulta al recargar un checkpoint.
        self._catalogo_mcp_en_el_prompt = None
        if es_reanudacion and self._active_session:
            try:
                if self._active_session.get("anchor"):
                    self.mission_anchor = _ancla_desde_dict(self._active_session["anchor"], task)
                b = self._active_session.get("budget")
                if isinstance(b, dict):
                    self.turn_budget = TurnBudget(
                        complexity=int(b.get("complexity") or atlas_complexity or 2),
                        limit=int(b.get("limit") or 0),
                        extensions_granted=int(b.get("extensions_granted") or 0),
                        base=int(b.get("base") or 0)
                        or TurnBudget(complexity=int(b.get("complexity") or atlas_complexity or 2)).limit,
                    )
                    for h in b.get("hitos") or []:
                        self.turn_budget._hitos_vistos.add(h)
                self._unresolved_command_failures = dict(self._active_session.get("unresolved_command_failures") or {})
                # Si la sesión guardada no trae el campo o no es un diccionario, se usa vacío.
                # Así no se interrumpe la restauración de lo que va detrás.
                _cortadas_guardadas = self._active_session.get("busquedas_cortadas")
                self._busquedas_cortadas = dict(_cortadas_guardadas) if isinstance(_cortadas_guardadas, dict) else {}
                self._unresolved_web_audit = self._active_session.get("unresolved_web_audit")
                self._indice_dom_web = self._active_session.get("indice_dom_web")
                self._restaurar_evidencia(self._active_session.get("evidencia"))
            except Exception as e:
                logger.warning(f"[Checkpoint] No se pudo restaurar el estado fino de la misión: {e}")
        # Turnos seguidos con respuesta solo de texto. Los evalúa la rama «if not tool_calls» del
        # bucle.
        self._text_only_streak = 0
        # Denegaciones seguidas de write_file, edit_file_patch, apply_patch o execute_command.
        # Evita rodear el control con otra herramienta.
        self._permission_denial_streak = 0
        project_root = os.path.abspath(os.getcwd())
        start_time = time.time()
        
        if hasattr(self.api, "cumulative_os_prompt_tokens"):
            self.api.cumulative_os_prompt_tokens = 0
            
        initial_tokens = self.api.tracker.get_stats().get("total_tokens", 0)
        # Caché de la entrada al empezar la misión.
        # Va en `self` porque lo lee `_finalize_os_mission`; como local daría NameError.
        self._entrada_al_empezar = self.api.tracker.get_stats().get("total_prompt", 0)
        self._cache_al_empezar = self.api.tracker.get_stats().get("total_cached", 0)

        active_gui = gui or getattr(self, "gui", None) or getattr(self.api, "gui", None) or self._chat_gui()
        self.gui = active_gui
        try:
            if active_gui and hasattr(active_gui, "update_os_context_signal"):
                model_limit = self._get_model_context_limit()
                active_gui.update_os_context_signal.emit(1, model_limit)
        except Exception:
            pass
        
        env = detect_environment()

        # Directivas de las habilidades cargadas. Viajan en el historial, no en el prompt (ver
        # `_skills_en_el_system`), hasta compactar o retomar.
        self.skills_context = ""
        # IDs de las habilidades activas (ej. «docx_generation»). Crecen si el modelo carga otras
        # con la herramienta `skill` (ver `_h_skill`).
        self._loaded_skill_ids = set()
        # Las rutas salen de `app_root()`; así habilidades y prompt base se leen del mismo
        # directorio aunque Atlas arranque en otra carpeta.
        from core.paths import app_root
        prompts_dir = os.path.join(app_root(), "prompts", "os_developer")
        prompt_selector = PromptSelector(prompts_dir)
        try:
            # Sin preselección con otra llamada al modelo: el agente elige con `skill()` del
            # catálogo. Si la delegación trae habilidades, se cargan.
            self.skills_context = prompt_selector.get_requested_skills(skills_list=skills, gui=active_gui)
            self._loaded_skill_ids = set(prompt_selector.last_matched_skill_ids)
            # Cada habilidad se guarda aparte, en el orden de `get_requested_skills`, para que
            # `skill(action="unload")` quite una sin tocar las demás.
            try:
                trozos = [t for t in self.skills_context.split("\n\n🧠 [MEMORIA DE TRABAJO INYECTADA") if t.strip()]
                ids_en_orden = list(prompt_selector.last_matched_skill_ids)
                if len(trozos) == len(ids_en_orden):
                    for sid, trozo in zip(ids_en_orden, trozos):
                        self._skill_bloques[sid] = "🧠 [MEMORIA DE TRABAJO INYECTADA" + trozo
                    self._skills_context_base = ""
                else:
                    self._skills_context_base = self.skills_context
            except Exception:
                self._skills_context_base = self.skills_context
            # En una reanudación se vuelven a cargar desde disco las habilidades que el agente
            # cargó por sí mismo, porque sus cuerpos no viajan en el historial.
            if es_reanudacion and self._active_session:
                for sid in self._active_session.get("loaded_skills") or []:
                    if sid not in self._loaded_skill_ids:
                        self.cargar_skill(sid, motivo="reanudación de la misión", silencioso=True)
            # Las guarda en el ancla de la misión, para que sobrevivan a la compactación.
            self.mission_anchor.habilidades = sorted(self._loaded_skill_ids)
            # El catálogo ya va en el prompt del sistema (`{available_skills}`); no se repite por
            # turno.
        except Exception as e:
            logger.warning(f"Error resolviendo habilidades: {e}")

        # Fija el MCP de la misión al arrancar o al retomar, y en ningún otro punto.
        # Ver `_fijar_mcp`.
        await self._fijar_mcp(mcp_objetivo, es_reanudacion)

        # Se fija al arrancar y no cambia durante la misión: el prompt es la cabeza de la caché.
        # Ver `clase_de_mision` en os_agent/validator.py.
        self._clase_de_mision = clase_de_mision(
            self._loaded_skill_ids, con_manifiesto=manifiesto is not None,
            con_mcp=bool(getattr(self, "mcp_objetivo", None)),
            # El encargo solo puede quitar la clase, no añadirla: un encargo de web con manual
            # en Word llega con solo docx_generation.
            encargo=getattr(getattr(self, "mission_anchor", None), "objetivo", "") or task)
        if self._clase_de_mision:
            console.print(f"[dim]📄 Misión de clase «{self._clase_de_mision}»: el prompt va sin las "
                          f"secciones de web, servidor y juegos.[/dim]")

        # Preparación de la misión (ver os_agent/mission_setup.py).
        if manifiesto is not None:
            # Con manifiesto no se busca plan ni se clasifica: el manifiesto fija turnos y modo.
            # Buscar por el texto podría traer el plan de otra misión.
            master_plan_content, plan_filepath = "", None
            requires_plan, mode, resolved_from_auto = False, "BUILD", False
            atlas_complexity, atlas_nivel = 2, "Medio"
        else:
            master_plan_content, plan_filepath = resolve_master_plan(task, self.project_root)

            estrategia = await decide_execution_strategy(
                planner=self.planner,
                task=task,
                mode=mode,
                complexity=atlas_complexity,
                nivel=atlas_nivel,
                has_master_plan=bool(master_plan_content),
            )
            requires_plan = estrategia.requires_plan
            mode = estrategia.mode
            atlas_complexity = estrategia.complexity
            atlas_nivel = estrategia.nivel
            resolved_from_auto = estrategia.resolved_from_auto

        # Se fija aquí, no antes, para que los retornos tempranos vean el presupuesto ya resuelto.
        # Al reanudar manda el del checkpoint.
        if manifiesto is not None:
            self.turn_budget = TurnBudget(complexity=2, limit=int(manifiesto.turnos))
        elif not (es_reanudacion and self._active_session and isinstance(self._active_session.get("budget"), dict)):
            self.turn_budget = TurnBudget(complexity=atlas_complexity or 2)
        max_turns = self.turn_budget.limit

        # En la PC es siempre `workspace/` de la raíz: una carpeta local haría que las puertas de
        # `done` juzgaran otro proyecto.
        if self.remote_node is not None:
            self.workspace_dir = os.path.abspath(os.path.join(project_root, "workspace"))
        else:
            self.workspace_dir = resolve_workspace_dir(
                task=task,
                task_folder="",
                project_root=project_root,
                current_dir=getattr(self, "workspace_dir", None),
            )
        if manifiesto is not None:
            # Un agente trabaja en `agentes/<nombre>/`, junto a su ficha y su cuaderno.
            from core.agentes import trabajo_de
            # Si el manifiesto trae `trabajo`, esa es la carpeta de trabajo; si no, es
            # `agentes/<nombre>/trabajo`.
            self.workspace_dir = getattr(manifiesto, "trabajo", None) or trabajo_de(manifiesto.nombre)
            if self.remote_node is None:
                os.makedirs(self.workspace_dir, exist_ok=True)
            # La lista de tareas se reinicia en un encargo nuevo, no al reanudar (es la misma
            # misión). Se guarda por nombre de carpeta.
            if not es_reanudacion:
                try:
                    from core.todo_store import TodoStore
                    TodoStore.for_orchestrator(self).reiniciar()
                except Exception as e:
                    logger.debug(f"[Agentes] No se pudo reiniciar la lista de tareas: {e}")

        # Lo que ya hay en la carpeta al empezar no se atribuye a la misión mientras no se toque
        # (`_fotografiar_la_carpeta`). No se repite al reanudar.
        if not es_reanudacion:
            self._disco_al_empezar = self._fotografiar_la_carpeta()

        # Libera solo los puertos del encargo (`extract_ports`), nunca los de Atlas. No corre en
        # misiones de la PC, al retomar ni con manifiesto.
        if self.remote_node is None and not es_reanudacion and manifiesto is None:
            for port in extract_ports(task):
                await asyncio.to_thread(self._kill_process_on_port, port)

        nivel_display = atlas_nivel if atlas_nivel else {1: "Bajo", 2: "Medio", 3: "Alto"}.get(atlas_complexity or 2, "Medio")
        nivel_color_map = {"Bajo": "green", "Medio": "yellow", "Alto": "red"}
        nivel_color = nivel_color_map.get(nivel_display, "white")
        nivel_badge = f"[bold {nivel_color}]{nivel_display}[/bold {nivel_color}]"

        mode_display = f"AUTO (Resuelto a {mode})" if resolved_from_auto else mode
        # Las habilidades cargadas viven en el prompt del sistema y no dejan rastro en el log:
        # esta línea es lo único que muestra si se inyectaron.
        habilidades_linea = (
            f"\n[bold]🧠 Habilidades activas:[/bold] [bold cyan]{', '.join(sorted(self._loaded_skill_ids))}[/bold cyan]"
            if self._loaded_skill_ids
            else "\n[bold]🧠 Habilidades activas:[/bold] [dim]ninguna (catálogo disponible vía skill())[/dim]"
        )
        # Solo se muestra la carpeta si existe. Al arrancar, el directorio activo es `workspace/`,
        # raíz común que no es de la misión.
        if self._es_raiz_comun(self.workspace_dir):
            workspace_linea = "[bold]📂 Carpeta del proyecto:[/bold] [dim]aún sin crear[/dim]"
        else:
            workspace_linea = f"[bold]📂 Workspace:[/bold] {self.workspace_dir}"

        startup_info = (
            f"[bold]OS:[/bold] {env['os']}  |  [bold]Shell:[/bold] {env['shell']}  |  [bold]Python:[/bold] {env['python_version']}\n"
            f"[bold]Nivel de complejidad:[/bold] {nivel_badge}  |  [bold]Modo de Ejecución:[/bold] [bold yellow]{mode_display}[/bold yellow]\n"
            f"{workspace_linea}"
            f"{habilidades_linea}"
        )
        _mode_str = str(mode).upper() if mode else ""
        if master_plan_content and _mode_str in ["BUILD", "FAST", "PLAN_AND_BUILD"]:
            plan_preview = master_plan_content.strip()
            if len(plan_preview) > 800:
                plan_preview = plan_preview[:800] + "\n... [plan completo en system prompt]"
            startup_info += (
                f"\n\n[bold cyan]🗺️ MISIÓN ACTIVA (Plan Maestro):[/bold cyan]\n"
                f"[dim]{plan_preview}[/dim]"
            )
        console.print(Panel(
            startup_info,
            title=("[bold green]🚀 [Atlas Agent] Iniciando Bucle Unificado[/bold green]"
                   if manifiesto is None else
                   f"[bold green]🚀 {manifiesto.nombre} ({manifiesto.rol}) se pone a trabajar[/bold green]"),
            border_style="green",
            expand=True
        ))

        if manifiesto is not None:
            from core.agentes import marco_del_agente
            system_base = marco_del_agente(manifiesto)
        else:
            system_base = prompt_selector.get_prompt_for_model(self.api.model, clase=self._clase_de_mision)
        if not system_base:
            console.print(f"[bold red]❌ ERROR CRÍTICO: No se encontró o no se pudo cargar el prompt base en '{prompts_dir}'.[/bold red]")
            raise FileNotFoundError(
                f"No se encontró o está vacío el prompt base del sistema en '{prompts_dir}'."
            )
            
        env_context = prompt_selector.get_environment_context(
            working_dir=self._remote_working_dir(),
            worktree=self._remote_working_dir(),
            target=self._target_para_entorno(),
            nodo=self.remote_node,
            clase=self._clase_de_mision,
        )

        local_inst = load_instruction_files(self.workspace_dir)
        local_inst_part = f"\n\nINSTRUCCIONES DEL PROYECTO LOCAL:\n{local_inst}" if local_inst else ""
        
        plan_warning = ""
        mode_upper = str(mode).upper() if mode else None
        
        if not mode_upper or mode_upper == "NORMAL":
            # Con complejidad media o alta, o si la tarea requiere plan, se pide
            # planificación interactiva.
            if requires_plan:
                mode_upper = "BUILD_WITH_PLAN"
            else:
                mode_upper = "BUILD"

        # Deriva el modo de permisos del modo de ejecución. Si el usuario lo fijó con /mode,
        # esa elección manda.
        if not self.permission_mode_pinned:
            self.permissions.set_mode(mode_for_execution(mode_upper))
        # Con manifiesto se aprueba lo no crítico; lo crítico (borrar, sudo, matar a Atlas…)
        # pregunta: headless=False. Con `consultar`, todo comando.
        if manifiesto is not None and not self.permission_mode_pinned:
            self.headless = False
            if manifiesto.permisos == "consultar":
                self.permissions.set_mode(PermissionMode.ACCEPT_EDITS)
            else:
                self.permissions.set_mode(PermissionMode.AUTO)
        if manifiesto is not None:
            # La tarjeta del agente debe existir antes del primer turno: ahí va todo lo emitido
            # (`_chat_gui`).
            from core.agentes import anunciar_agente
            self._arranque_del_agente = time.perf_counter()
            self._tokens_del_agente = 0
            anunciar_agente(self._chat_gui(), manifiesto)
        console.print(
            f"[dim]🔐 Permisos: {self.permissions.status_line()} — {self.permissions.mode.description}[/dim]"
        )
        self._emit_permission_mode_to_gui()

        # El plan maestro ya se buscó y cargó en `master_plan_content` al inicio de
        # `run_os_developer_mode`.


        if requires_plan and not master_plan_content and mode_upper in ["BUILD_WITH_PLAN", "PLAN_AND_BUILD"]:
            plan_data, plan_filepath, obj_exec = await self.planner.generate_master_plan(
                task, skills_context=self.skills_context, request_approval_assessment=True
            )
            if plan_filepath and os.path.exists(plan_filepath):
                try:
                    with open(plan_filepath, "r", encoding="utf-8") as f:
                        master_plan_content = f.read()
                except Exception as e:
                    logger.error(f"No se pudo releer el plan recién generado en {plan_filepath}: {e}")

            # La ruta del plan de la misión queda protegida: `write_file` se niega a reescribirla.
            if master_plan_content and plan_filepath:
                self._plan_protegido = os.path.abspath(plan_filepath)

            if master_plan_content:
                console.print()
                console.print(Panel(
                    f"[bold green]Plan Maestro Generado ({plan_filepath}):[/bold green]\n\n"
                    f"{master_plan_content}\n\n",
                    title="📋 Planificación de Misión OS",
                    border_style="green",
                    expand=True
                ))

                clean_plan_rel = f"missions/{os.path.basename(plan_filepath)}"
                abs_plan_url = os.path.abspath(plan_filepath).replace(os.sep, '/')

                # Lo decide el propio plan: ambigüedad real, decisiones irreversibles o información
                # crítica que falta (core/planner.py).
                requiere_aprobacion = self.planner.last_plan_requires_approval
                razon_aprobacion = self.planner.last_plan_approval_reason

                if requiere_aprobacion:
                    # Si el plan requiere aprobación, la misión termina aquí y espera confirmación
                    # explícita en el chat antes de construir.
                    last_result = f"🗺️ Plan maestro diseñado y guardado en: [{clean_plan_rel}](file:///{abs_plan_url})\n\n**Contenido del Plan:**\n{master_plan_content}"
                    if razon_aprobacion:
                        last_result += f"\n\n**Por qué requiere tu aprobación:** {razon_aprobacion}"

                    self._last_dialogue_history = [{
                        "turn": 1,
                        "comando": "WRITE_FILE",
                        "target": clean_plan_rel,
                        "resultado": f"Plan maestro creado en {clean_plan_rel}"
                    }]

                    return await self._finalize_os_mission(
                        task=task,
                        last_action_result=last_result,
                        start_time=start_time,
                        turn=1,
                        max_turns=max_turns,
                        initial_tokens=initial_tokens,
                        desenlace="plan",
                    )

                # Las acciones CRITICAL (`_is_critical_file`, `_is_destructive_command`) siguen
                # preguntando aunque el plan se auto-apruebe.
                console.print(Panel(
                    f"{razon_aprobacion or 'El plan no reportó ambigüedad ni decisiones que requieran revisión humana.'}\n\n"
                    f"[dim]Continuando directo a construcción, sin pausar a esperar confirmación.[/dim]",
                    title="✅ Plan auto-aprobado por el propio agente — sin intervención humana requerida",
                    border_style="cyan",
                    expand=True
                ))
                mode_upper = "BUILD"
                self._plan_lo_vio_el_usuario = False
                if not self.permission_mode_pinned:
                    self.permissions.set_mode(mode_for_execution(mode_upper))
                    console.print(
                        f"[dim]🔐 Permisos: {self.permissions.status_line()} — {self.permissions.mode.description}[/dim]"
                    )
                    self._emit_permission_mode_to_gui()

        # No crea carpetas aquí: la raíz `workspace/` basta al arrancar, y la carpeta del
        # proyecto la crea el agente con `create_workspace` al escribir.
        os.makedirs(os.path.join(project_root, "workspace"), exist_ok=True)

        if mode_upper in ["BUILD_WITH_PLAN", "PLAN_AND_BUILD"]:
            current_phase = "PLAN"
            plan_warning = (
                "\n\n⚠️ FASE DE PLANIFICACIÓN (READ-ONLY) ACTIVA.\n"
                "- Estás en la fase inicial de análisis y planificación. Tienes permisos de sólo lectura.\n"
                "- Las herramientas de modificación (write_file, edit_file_patch, execute_command, apply_patch) están desactivadas.\n"
                "- Tu objetivo es analizar la tarea, examinar los archivos del workspace y proponer un plan de acción detallado.\n"
                "- Al finalizar tu análisis, debes llamar a la herramienta `done` detallando el plan en el parámetro 'summary'. No intentes modificar archivos en este turno."
            )
            permission_rules = {
                "edit": "deny",
                "bash": "deny",
                "read": "allow",
                "done": "allow"
            }
        else: # FAST o cualquier otro
            current_phase = "BUILD"
            permission_rules = {
                "edit": "allow",
                "bash": "allow",
                "read": "allow",
                "done": "allow"
            }
            
        permission_checker = Permission(permission_rules)
        # Los comandos diferidos no van en la lista de herramientas. Su permiso se comprueba
        # al desenvolverlos (`_desenvolver_comando`), con las mismas reglas.
        self._permisos_de_fase = permission_checker
            
        ruta_plan_del_sistema = plan_filepath or "missions/"
        # Las habilidades y el entorno del prompt del sistema se fijan al arrancar; no
        # cambian a mitad de misión (ver `_system_al_dia`).
        self._skills_en_el_system = self.skills_context
        self._env_en_el_system = env_context
        self._entorno_del_system = self._datos_del_entorno()
        self._entorno_anunciado = None
        # Guarda los datos de esta misión: el orquestador dura lo que el proceso,
        # y al retomar `_system_al_dia` metería los de la misión anterior.
        self._env_actual = env_context
        self._datos_actual = self._entorno_del_system

        def _componer_system():
            """Compone el prompt del sistema de la misión.

            Se llama al arrancar y en cada turno; los valores se leen en cada llamada.
            """
            texto = system_base + plan_warning + self._env_en_el_system + self._skills_en_el_system + self.mcp_context + local_inst_part
            if master_plan_content:
                texto += (
                    ("\n\n🗺️ PLAN MAESTRO ESTRATÉGICO APROBADO POR EL USUARIO:\n" if getattr(self, "_plan_lo_vio_el_usuario", True)
                       else "\n\n🗺️ PLAN MAESTRO ESTRATÉGICO (lo escribió un planificador sin mirar el disco ni internet, y el "
                            "usuario NO lo ha visto: si choca con sus palabras o con lo que encuentres, mandan ellas):\n") +
                    f"{master_plan_content}\n"
                    f"\n⚠️ IMPORTANTE: este plan YA ESTÁ ESCRITO en '{ruta_plan_del_sistema}' y lo tienes "
                    f"entero aquí arriba. No lo busques en el disco (ni con read_file, ni con list_directory, ni con "
                    f"glob) y, sobre todo, NO LO VUELVAS A ESCRIBIR: redactarlo otra vez sobrescribe el del sistema y lo "
                    f"pierde. Si el encargo te pide 'guardar el plan' en missions/, esa parte ya está "
                    f"cumplida: dala por hecha y pasa a ejecutar su primer objetivo. Tu primera tarea NO es documentar "
                    f"el plan, es construir."
                    f"\n\n📋 VINCULACIÓN OBLIGATORIA CON `todo_write`:\n"
                    f"Este plan maestro es tu plano arquitectónico definitivo. En tu primer turno de trabajo DEBES emitir "
                    f"`todo_write` traduciendo y reflejando fielmente cada uno de los objetivos y entregables del plan en tu "
                    f"lista de tareas (larga o ligera según la complejidad). Si la misión pide múltiples entregables (ej: crear "
                    f"una página y luego un documento), desglosa cada entregable al pie de la letra en tareas explícitas sin "
                    f"omitir ninguno."
                )
            return texto

        system_prompt = _componer_system()

        # Las herramientas no cambian durante la misión: van al inicio de la caché, y cambiar una
        # invalida todo el historial.
        current_tools = self._recortar_a_la_despensa(get_os_tools(
            permission_checker, comandos=self.manifiesto.comandos if self.manifiesto is not None else None))

        # El encargo se incluye una sola vez y en lenguaje llano.
        # El `summary` de `done` lo lee Atlas, que se lo cuenta al usuario.
        directive_prefix = (
            "📋 ENCARGO (te lo pasa Atlas, que habla con el usuario; el `summary` de `done` lo lee ella "
            "para contárselo):\n"
        )

        if es_reanudacion and self._active_session and self._active_session.get("history"):
            history = list(self._active_session["history"])
            if history and history[0].get("role") == "system":
                history[0]["content"] = system_prompt
            # Las habilidades que el agente cargó en la misión anterior ya están en el prompt
            # del sistema (ver `cargar_skill`); en el historial sobrarían.
            self._system_al_dia(history)
            # Al retomar no se compacta el historial (eso ocurre al 97 %): solo se quitan brújulas
            # y anclas repetidas, y se queda la vigente.
            try:
                _quitados = self._retirar_system_viejos(history)
                if _quitados:
                    console.print(f"[dim]🧭 Al retomar: {_quitados} brújulas/anclas repetidas fuera "
                                  f"(se queda la vigente de cada una).[/dim]")
            except Exception as e:
                logger.warning(f"[Reanudación] No se pudieron retirar las brújulas repetidas: {e}")
            resume_prompt = (
                f"🔄 CONTINUACIÓN de tu trabajo en {self.workspace_dir}: ya conoces sus archivos y el "
                f"entorno, así que no vuelvas a explorar desde cero; haz directamente los ajustes, "
                f"correcciones o pruebas que se piden.\n"
            )
            _literal_cont = " ".join(str(peticion_literal or "").split())[:800]
            if _literal_cont and getattr(self, "mission_anchor", None) is not None:
                self.mission_anchor.correcciones.append(_literal_cont)
            history.append({"role": "user", "content": f"{resume_prompt}Ajuste solicitado: {task}"
                            + (f"\n[LO QUE ESCRIBIÓ EL USUARIO, TAL CUAL]: «{_literal_cont}»" if _literal_cont else "")
                            + self._regla_de_la_lista(_literal_cont or str(task))})
            if _literal_cont:
                self._anotar_recado_para_la_lista(int((self._active_session or {}).get("turn", 0) or 0) + 1, _literal_cont)
            turn = self._active_session.get("turn", 0) + 1
            # Al reanudar, el límite se mueve con el turno actual. Desde el checkpoint el límite
            # llega absoluto; la jornada sale de la complejidad.
            max_turns = int(getattr(self.turn_budget, "base", 0) or 0) or TurnBudget(complexity=self.turn_budget.complexity).limit
            self.turn_budget.limit = turn + max_turns - 1
            console.print(
                f"[bold cyan]🔄 [OS Agent][/bold cyan] [bold green]Sesión previa reanudada. "
                f"Arrancando en turno {turn} con presupuesto completo de {max_turns} turnos.[/bold green]"
            )
        else:
            history = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"{directive_prefix}{task}{self._guia_de_arranque()}"}
            ]
            turn = 1

        is_done = False
        last_action_result = "Inicio exitoso."
        self._last_dialogue_history = []
        validator_engine = HardValidator(self.workspace_dir)
        model_limit = self._get_model_context_limit()

        # Se apaga en el `finally` para que vuelva a False en todas las salidas:
        # `CancelledError` no pasa por `except Exception`.
        self._in_mission = True
        try:
            while turn <= self.turn_budget.limit:
                self._current_turn = turn
                max_turns = self.turn_budget.limit
                
                gui = getattr(self.api, "gui", None)
                if gui:
                    try:
                        # El avance va a la tarjeta de este contexto (`tarea_actual`), no a la
                        # última lanzada: con dos agentes, cada uno pinta la suya.
                        from core.tareas import tarea_actual
                        tarjeta = tarea_actual.get() or getattr(gui, "current_task_id", None)
                        if tarjeta:
                            # Con `-1` la barra no muestra porcentaje si no hay lista de pasos; si
                            # la hay, manda la de `update_task_steps`.
                            rotulo = (f"AGENTE {self.manifiesto.nombre.upper()}"
                                      if self.manifiesto is not None else "OS AGENT")
                            gui.update_task_signal.emit(tarjeta, -1, "running", rotulo, f"turno {turn}/{max_turns}")
                    except Exception:
                        pass
                        
                # El entorno no se reescribe en el prompt: reprocesaría lo de detrás. Los cambios
                # van como nota (`_anunciar_entorno`); el nodo es el de arranque.
                env_context = prompt_selector.get_environment_context(
                    working_dir=self._remote_working_dir(),
                    worktree=self._remote_working_dir(),
                    target=self._target_para_entorno(),
                    nodo=self.remote_node,
                    clase=self._clase_de_mision,
                )
                self._env_actual = env_context
                self._datos_actual = self._datos_del_entorno()
                self._anunciar_entorno(history)
                # Las habilidades cargadas en el prompt del sistema. Una habilidad cargada
                # después viaja en el historial (ver `_system_al_dia`).
                system_prompt = _componer_system()
                history[0]["content"] = system_prompt

                console.print(f"\n")
                _titulo_turno = (f"Turno OS {turn}/{max_turns}" if self.manifiesto is None
                                 else f"{self.manifiesto.nombre} · turno {turn}/{max_turns}")
                console.print(Rule(f"[bold purple]── {_titulo_turno} ──[/bold purple]", style="purple"))
            
                # `max_tokens` lo calcula `api_client` a partir de `cfg.max_output_tokens` del
                # modelo activo (definido en `models.py`).
                is_fast_mode = (mode_upper == "FAST")
                # Esfuerzo del turno, de `pensar` del manifiesto; vacío sin manifiesto. Con `none`
                # no se pide razonamiento ni se abre bloque.
                esfuerzo = self.manifiesto.pensar if self.manifiesto is not None else ""
                if not esfuerzo and getattr(self, "_clase_de_mision", "") == "documento":
                    esfuerzo = self._esfuerzo_de_documento(rapido=is_fast_mode)
                piensa = not is_fast_mode and esfuerzo != "none"
                if is_fast_mode:
                    console.print(f"[bold yellow]⚡ {self._rotulo_de_consola()} Generando acciones rápidas... (Turno {turn}/{max_turns})[/bold yellow]")
                elif not piensa:
                    console.print(f"[bold cyan]⚙️ {self._rotulo_de_consola()} Trabajando... (Turno {turn}/{max_turns})[/bold cyan]")
                else:
                    console.print(f"[bold purple]🧠 {self._rotulo_de_consola()} Pensando... (Turno {turn}/{max_turns})[/bold purple]")
                _turn_start = time.perf_counter()
                self._live_thinking(True)

                # Va al panel de chat, no al overlay. Cada fragmento SSE se valida antes de
                # indexarlo (`core/api_client.py`); en FAST no se abre bloque.
                from core.thinking_view import emit_thinking, emit_thinking_start, emit_thinking_chunk, emit_thinking_finish
                gui_chat = self._chat_gui()

                # Los recados del usuario recibidos durante la misión entran aquí, antes de que
                # el modelo decida el siguiente paso.
                for recado in self._recados_del_usuario(obtener_susurros):
                    # Un recado reabre los permisos aparcados por falta de respuesta, que se
                    # vuelven a preguntar (ver `_sigue_sin_contestar`).
                    self._recados_recibidos = getattr(self, "_recados_recibidos", 0) + 1
                    console.print(Panel(
                        escape(recado),
                        title="💬 [bold cyan]Directiva de Usuario[/bold cyan]",
                        border_style="cyan",
                        box=box.ROUNDED,
                        padding=(0, 2),
                    ))
                    if getattr(self, "mission_anchor", None) is not None:
                        self.mission_anchor.correcciones.append(str(recado)[:600])
                    history.append({"role": "user", "content": f"[Directiva adicional recibida]: {recado}"
                                    "\n(Es el usuario. Si corrige lo que estabas haciendo, para ahora y sigue por donde "
                                    "dice; lo hecho por el camino equivocado no se da por bueno y se cuenta en el summary."
                                    + self._regla_de_la_lista(recado) + ")"})
                    self._anotar_recado_para_la_lista(turn, recado)
                    # Aquí el recado NO se vuelve a pintar en el chat: el panel pinta la burbuja al
                    # enviarlo y el servidor la guarda (USER_INPUT → `_anotar_en_el_chat`).
                    # Repintarlo aquí la duplicaría.
                # Con manifiesto, si pasa demasiados turnos sin `reportar` se le recuerda una vez
                # por ventana: Atlas solo sabe lo que el agente cuenta.
                aviso_parte = self._recordatorio_de_parte(turn)
                if aviso_parte:
                    history.append({"role": "user", "content": aviso_parte})
                aviso_recado = self._recordatorio_de_lista_tras_recado(turn)
                aviso_lista = "" if aviso_recado else self._recordatorio_de_lista(turn)
                if aviso_lista:
                    history.append({"role": "user", "content": aviso_lista})
                if aviso_recado:
                    history.append({"role": "user", "content": aviso_recado})
                # Si el modo actual ya permite un permiso aparcado, se avisa al agente para que
                # pueda reintentarlo.
                aviso_aparcado = self._aviso_de_lo_aparcado_que_ya_se_permite()
                if aviso_aparcado:
                    console.print(f"[bold cyan]🔓 {escape(aviso_aparcado.splitlines()[0])}[/bold cyan]")
                    history.append({"role": "user", "content": aviso_aparcado})
                # Un bloque de pensamiento por turno, no por llamada a la API: un reintento
                # reescribe el mismo bloque en lugar de añadir otro.
                thinking_block_id = None
                if piensa:
                    if getattr(self, "_bloque_turno", None) != turn or not getattr(self, "_bloque_id", None):
                        self._bloque_id = emit_thinking_start(
                            gui_chat, label=self._etiqueta_de_pensamiento(turn)
                        )
                        self._bloque_turno = turn
                        self._bloque_texto = ""
                    thinking_block_id = self._bloque_id

                async def _on_reasoning_chunk(chunk: str) -> None:
                    if thinking_block_id:
                        # Copia del texto ya emitido. Si el turno se corta a mitad, es lo único que
                        # queda para cerrar el bloque en el `finally` del bucle.
                        self._bloque_texto += chunk
                        emit_thinking_chunk(gui_chat, thinking_block_id, chunk)

                # Indexados por la posición de la llamada, igual que `tool_calls`.
                # `_execute_single_tool` cierra el bloque en `_bloques_streaming_turno`.
                from core.tool_call_view import (
                    HERRAMIENTAS_STREAMEABLES, emit_tool_call_chunk, emit_tool_call_start,
                    emit_tool_call_target,
                )
                from core.streaming_content import ContentFieldStreamer, extraer_targets_y_contenido

                bloques_streaming: dict = {}
                self._bloques_streaming_turno = bloques_streaming

                async def _on_tool_delta(indice: int, nombre, args_chunk: str) -> None:
                    entrada = bloques_streaming.get(indice)
                    if entrada is None:
                        entrada = {
                            "block_id": None, "streamer": ContentFieldStreamer(), "abierto": False,
                            "raw_args": "", "targets_anunciados": 0,
                        }
                        bloques_streaming[indice] = entrada
                    if not entrada["abierto"] and nombre in HERRAMIENTAS_STREAMEABLES:
                        entrada["abierto"] = True
                        entrada["block_id"] = emit_tool_call_start(gui_chat, nombre, {})
                    if entrada["block_id"] and args_chunk:
                        # El nombre se anuncia al aparecer `target`, antes que `content`. El regex
                        # solo corre fuera de `content`: dentro, sería caro en archivos grandes.
                        if not entrada["streamer"].activo:
                            entrada["raw_args"] += args_chunk
                            targets = extraer_targets_y_contenido(entrada["raw_args"])
                            if len(targets) > entrada["targets_anunciados"]:
                                entrada["targets_anunciados"] = len(targets)
                                emit_tool_call_target(gui_chat, entrada["block_id"], nombre, targets[-1])
                        extraido = entrada["streamer"].feed(args_chunk)
                        if extraido:
                            entrada["algo_transmitido"] = True
                            emit_tool_call_chunk(gui_chat, entrada["block_id"], extraido)

                history = sanear_surrogates(history)
                if any(self._peso_de_fotos(m) for m in history) and not self._modelo_del_agente_ve():
                    history = self._sin_imagenes(history)      # se cambió a un modelo de solo texto con fotos dentro

                try:
                    res = await self.api.chat_completion(
                        messages=history,
                        tools=current_tools,
                        temperature=0.2,
                        parse_json=False,
                        streaming_callback=_on_reasoning_chunk if thinking_block_id else None,
                        tool_delta_callback=_on_tool_delta,
                        disable_thinking=is_fast_mode,
                        reasoning_effort=esfuerzo or None,
                        agent_source="os_agent",
                        # Clave de caché por instancia (`os_agent:<id>`): el historial sigue en
                        # caché aunque un comando tarde minutos. Los agentes no comparten prompt.
                        mantener_cache=f"os_agent:{id(self)}",
                    )
                finally:
                    self._live_thinking(False)
                turn_elapsed = time.perf_counter() - _turn_start

                # Registra las herramientas pedidas en el turno y el `finish_reason`: con varias,
                # parte puede quedar sin ejecutar.
                if res.get("success"):
                    _n = len(res.get("tool_calls") or [])
                    _fin = res.get("finish_reason") or "?"
                    _aviso = " ⚠️ CORTADO" if _fin == "length" else ""
                    console.print(
                        f"[dim]· {_n} herramienta(s) · {turn_elapsed:.1f}s · fin={_fin}{_aviso}[/dim]"
                    )

                if not res.get("success"):
                    error_msg = res.get("error", "")
                    crudo = str(res.get("raw") or "").strip()

                    # Un fallo de transporte se reintenta sin strike y la misión se abandona tras
                    # cuatro seguidos. Aparte de las respuestas mal formadas.
                    if self._es_fallo_de_transporte(error_msg, crudo):
                        self._fallos_transporte += 1
                        espera = min(60, 8 * self._fallos_transporte)
                        console.print(
                            f"[bold yellow]🌐 El proveedor no respondió ({error_msg[:120]}). "
                            f"Reintento {self._fallos_transporte}/4 en {espera}s, sin gastar el turno.[/bold yellow]"
                        )
                        if self._fallos_transporte >= 4:
                            fallo = (
                                "❌ La misión se detuvo sin terminar: el proveedor del modelo no respondió "
                                f"en cuatro intentos seguidos ({error_msg[:160]}). No es un fallo del trabajo "
                                "hecho: cuando el servicio vuelva, se puede continuar con \"continúa\"."
                            )
                            # El texto de `fallo` viene del proveedor y se escapa: un `[/...]`
                            # reventaría el panel y saltaría al except crítico, sin checkpoint.
                            self.pintar_sin_tumbar(Panel(escape(fallo), title="❌ Proveedor caído", border_style="red"), fallo)
                            last_action_result = fallo
                            self._guardar_checkpoint(history, turn, task)
                            break
                        await asyncio.sleep(espera)
                        continue
                    self._fallos_transporte = 0

                    # JSON inválido: se devuelve lo enviado y se nombra la herramienta que encaja,
                    # para corregir sin reintentar a ciegas. Cuenta en `_parse_fallos`.
                    self._parse_fallos = getattr(self, "_parse_fallos", 0) + 1
                    console.print(
                        f"[bold red]⚠️ La llamada no vino en JSON[/bold red] "
                        f"(intento {self._parse_fallos}/3): {error_msg}"
                    )

                    if self._parse_fallos >= 4:
                        # Cuatro respuestas seguidas sin herramienta detienen la misión.
                        # Sin este corte, un bucle sin avance no gastaría presupuesto.
                        fallo = (
                            "❌ La misión se detuvo sin terminar: el modelo devolvió cuatro "
                            "respuestas seguidas que no eran llamadas a herramientas. "
                            f"Última: {crudo[:200] or '(vacía)'}"
                        )
                        # Se escapa la salida cruda antes de pintarla: un `[/...]` rompería
                        # el panel o la misión.
                        self.pintar_sin_tumbar(Panel(escape(fallo), title="❌ Llamadas mal formadas", border_style="red"), fallo)
                        last_action_result = fallo
                        break

                    if self._parse_fallos == 3:
                        # Último intento con aviso distinto: repetir un correctivo ignorado no
                        # sirve. Tras un informe final: una llamada, o `done` si ya había
                        # terminado.
                        console.print(
                            "[yellow]· último intento: se le pide una sola llamada, "
                            "o `done` si ya había terminado.[/yellow]"
                        )
                        history.append({"role": "user", "content": (
                            "PARA. Llevas tres respuestas que no son llamadas a herramientas.\n\n"
                            "Responde AHORA con UNA sola llamada y nada más: sin texto antes, "
                            "sin texto después, sin bloques de código, sin árboles de carpetas.\n\n"
                            "· Si lo que estabas haciendo era EXPLICAR lo que ya construiste o "
                            "cómo se arranca, entonces la misión estaba terminada: llama a "
                            "`done` y pon ahí ese resumen. Es la única forma de darla por "
                            "cerrada.\n"
                            "· Si te faltaba escribir algún archivo, llama a `write_file`.\n"
                            "· Si querías ejecutar algo, llama a `execute_command`.\n\n"
                            "Cualquier otra cosa termina la misión sin completarla, y lo hecho "
                            "hasta ahora se queda a medias."
                        )})
                        continue

                    aviso = [
                        f"⚠️ Tu última llamada no se pudo leer: {error_msg}",
                    ]
                    if crudo:
                        aviso.append(f"Esto es LITERALMENTE lo que mandaste:\n{crudo[:300]}")
                        if crudo.lstrip().startswith(("bash", "sh", "powershell", "python", "```")):
                            aviso.append(
                                "Eso es un bloque de código, no una llamada a herramienta. Si querías "
                                "ejecutar ese comando, la forma es `execute_command` con el campo "
                                "`command`. Si querías escribir un archivo, `write_file` con `target` "
                                "y `content`. Nunca escribas el comando suelto ni dentro de ```."
                            )
                        elif any(c in crudo for c in ("├", "└", "│")):
                            # Un árbol dibujado no es una llamada: la estructura se crea
                            # escribiendo los archivos con `write_file`.
                            aviso.append(
                                "Eso es un árbol de directorios dibujado, no una llamada a "
                                "herramienta. La estructura de un proyecto no se declara: se "
                                "crea escribiendo sus archivos. Manda `write_file` con `files`, "
                                "una lista con el `target` y el `content` de cada uno — las "
                                "carpetas intermedias se crean solas al escribir dentro de ellas."
                            )
                    aviso.append(
                        "Vuelve a intentarlo con llamadas a herramientas de verdad. Puedes mandar "
                        "varias en la misma respuesta; lo que no puedes es repetir esta."
                    )
                    history.append({"role": "user", "content": "\n\n".join(aviso)})
                    continue
                
                # La racha cuenta fallos seguidos: una llamada legible la reinicia.
                self._parse_fallos = 0
                self._fallos_transporte = 0

                reasoning = res.get("reasoning") or ""
                tool_calls = res.get("tool_calls") or []
                if not tool_calls and res.get("tool_name"):
                    tool_calls = [{
                        "id": f"call_{int(time.time() * 1000)}",
                        "name": res.get("tool_name"),
                        "data": res.get("data")
                    }]
                
                # Sanear nombres de herramientas para evitar BadRequestError en llamadas subsiguientes
                for tc in tool_calls:
                    tc_name = tc.get("name") or ""
                    if not re.match(r'^[a-zA-Z0-9_-]{1,64}$', tc_name):
                        logger.warning(f"Nombre de herramienta inválido detectado: '{tc_name}'. Saneando a 'unknown_tool'.")
                        tc["name"] = "unknown_tool"
            
                # No usa el overlay de PyQt6 (`controller.show_thought`): flota sobre el
                # navegador, sin sentido en misiones de archivos y comandos.
                if reasoning:
                    console.print(Panel(
                        f"[italic dim]{escape(reasoning)}[/italic dim]",
                        title=f"🧠 Pensamiento de {self._quien_soy()}",
                        border_style="purple"
                    ))

                uso = res.get("usage") or {}
                tokens_usados = uso.get("completion_tokens") or uso.get("total_tokens")
                if self.manifiesto is not None:
                    from core.agentes import actualizar_tarjeta
                    self._tokens_del_agente = getattr(self, "_tokens_del_agente", 0) + int(tokens_usados or 0)
                    _hechas, _totales = self._avance_del_agente()
                    actualizar_tarjeta(
                        gui_chat, self.manifiesto.nombre,
                        turno=turn, turnos=max_turns,
                        segundos=time.perf_counter() - getattr(self, "_arranque_del_agente", time.perf_counter()),
                        tokens=self._tokens_del_agente,
                        hechas=_hechas, totales=_totales,
                    )
                if thinking_block_id:
                    # `fallback_reasoning` rellena el bloque si no llegó ningún fragmento.
                    # `label` repite la cabecera de apertura: el repintado la usa.
                    emit_thinking_finish(
                        gui_chat, thinking_block_id, seconds=turn_elapsed, tokens=tokens_usados,
                        fallback_reasoning=reasoning, label=self._etiqueta_de_pensamiento(turn),
                    )
                    # Cierra el bloque: el siguiente turno abre el suyo, en vez de seguir
                    # escribiendo en este.
                    self._bloque_id = None
                elif reasoning:
                    # Sin bloque en vivo (headless o sin GUI), el pensamiento se emite de una vez.
                    try:
                        emit_thinking(
                            gui_chat,
                            reasoning,
                            seconds=turn_elapsed,
                            tokens=tokens_usados,
                            label=self._etiqueta_de_pensamiento(turn),
                        )
                    except Exception:
                        pass
                
                if not tool_calls:
                    content_resp = res.get("data") or "(respuesta vacía sin llamada a herramienta)"
                    # content_resp es texto crudo: se escapa aquí porque Rich lo leería como
                    # marcado si trae algo como `[/subdirs]`.
                    self.pintar_sin_tumbar(
                        Panel(escape(content_resp), title="⚠️ Texto sin herramienta (turno perdido)", border_style="yellow"),
                        content_resp)
                    history.append({"role": "assistant", "content": content_resp})

                    is_done, last_action_result, is_stalled = self._process_no_tool_calls(content_resp)
                    if is_stalled:
                        break

                    correctivo = (
                        "🚨 No llamaste a ninguna herramienta: solo devolviste texto. Eso no ejecuta nada "
                        "ni completa la misión. Si tu intención era escribir un archivo, llama a `write_file` "
                        "AHORA. Si era ejecutar un comando, llama a `execute_command` AHORA. Si de verdad "
                        "ya terminaste todo el trabajo, invoca `done(summary)` explícitamente. "
                        "Narrar lo que vas a hacer no es hacerlo — actúa en este mismo turno."
                    )
                    # Si intentaba escribir varios archivos a la vez, el fallo es el tamaño de
                    # la generación: se pide una llamada por archivo.
                    if self._text_only_streak >= 2:
                        correctivo += (
                            "\n\nSi estabas por escribir VARIOS archivos a la vez con `write_file` y `files`: "
                            "no lo intentes de nuevo en un solo lote. Manda UNA llamada a `write_file` con UN "
                            "solo archivo (target + content) ahora mismo, y el resto en turnos siguientes, "
                            "uno por uno. Generar muchos archivos completos en una sola llamada es lo que te "
                            "está fallando."
                        )
                    history.append({"role": "user", "content": correctivo})
                    turn += 1
                    self.turn_budget.record_turn()
                    await asyncio.sleep(0.5)
                    continue

                # Se recibió al menos una llamada a herramienta: la racha de respuestas vacías se rompe.
                self._text_only_streak = 0

                assistant_msg = {
                    "role": "assistant",
                    "content": reasoning if reasoning else None,
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["data"])
                            }
                        }
                        for tc in tool_calls
                    ]
                }
                assistant_msg = sanear_surrogates(assistant_msg)
                history.append(assistant_msg)

                # `pos` coincide con el índice que `_on_tool_delta` asignó en el stream:
                # así `_execute_single_tool` halla su bloque en vivo.
                for pos, tc in enumerate(tool_calls):
                    tool_output, is_done_tool, action_res, is_blocked = await self._execute_single_tool(
                        tc=tc,
                        turn=turn,
                        task=task,
                        plan_filepath=plan_filepath,
                        current_phase=current_phase,
                        validator_engine=validator_engine,
                        stream_index=pos,
                    )
                    tool_msg = {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "name": tc["name"],
                        "content": sanear_surrogates(tool_output)
                    }
                    history.append(tool_msg)

                    if is_done_tool:
                        is_done = True
                        last_action_result = action_res
                        # Las llamadas tras `done` no se ejecutan, pero necesitan respuesta: sin
                        # ella, un proveedor tipo OpenAI da error 400.
                        for pendiente in tool_calls[pos + 1:]:
                            history.append({
                                "role": "tool",
                                "tool_call_id": pendiente["id"],
                                "name": pendiente["name"],
                                "content": "No ejecutada: la misión se cerró con done antes de llegar a ella.",
                            })
                        break
                    if is_blocked:
                        continue

                if is_done:
                    break

                # Un turno que solo es la lista no consume presupuesto y se corrige en el mismo
                # turno.
                self._turno_solo_de_lista(tool_calls, history, turn)

                # Va antes de compactar: si compacta, se retiran todas las fotos salvo la nueva.
                # Corre en un hilo para no bloquear el bucle compartido.
                history = await asyncio.to_thread(self._puente_de_la_vista, history, turn)

                history = await self._compact_history_if_needed(history, res, task, model_limit, turn)
                # Recordatorio periódico de lo ya hecho, compacte o no.
                history = self._reanchor_if_due(history, turn)

                turn += 1
                self.turn_budget.record_turn()

                # Brújula de fase: se inyecta solo al cambiar de fase, cada pocos turnos
                # o si hay mucho sin progreso. No se envía al panel.
                if self.manifiesto is None:
                    history = self._brujula_de_fase(history, turn, master_plan_content)

                # El `while` lee `turn_budget.limit`: ampliarlo tiene efecto.
                # Los agentes de Atlas se prorrogan según `tamano_prorroga`.
                if turn > self.turn_budget.limit and self.turn_budget.can_extend():
                    try:
                        from core.todo_store import TodoStore, COMPLETED
                        pendientes = sum(1 for t in TodoStore.for_orchestrator(self).items
                                         if getattr(t, "status", None) != COMPLETED)
                    except Exception:
                        pendientes = 0
                    nuevo = self.turn_budget.extend(pendientes)
                    console.print(
                        f"[bold cyan]⏱️ [Presupuesto] Progreso detectado; se amplía la jornada a "
                        f"{nuevo} turnos (prórroga {self.turn_budget.extensions_granted}"
                        f"/{3}, según la tarea).[/bold cyan]"
                    )
                    max_turns = nuevo
                    history.append({"role": "system", "content": (
                        f"⏱️ Jornada ampliada a {nuevo} turnos por progreso demostrado "
                        f"(prórroga {self.turn_budget.extensions_granted} de 3). Sigue por lo que falta."
                    )})
                elif turn > self.turn_budget.limit:
                    motivo_fin = self.turn_budget.exhaustion_reason()
                    console.print(f"[bold yellow]⏱️ [Presupuesto] Fin de la jornada: {motivo_fin}.[/bold yellow]")
                    last_action_result = f"❌ La misión se detuvo sin terminar: {motivo_fin}."

                # Checkpoint del turno: lo que permite retomar tras un reinicio.
                self._guardar_checkpoint(history, turn - 1, task)

                await asyncio.sleep(0.5)

        except asyncio.CancelledError:
            # Al detenerse a mitad de un turno, la misión se guarda donde iba para poder
            # continuarla. Ver `_guardar_al_detener`.
            self._guardar_al_detener(history, turn, task)
            raise
        except Exception as e:
            import traceback
            # `{e}` es texto variable: si trae `[/subdirs]`, pintarlo lanzaría MarkupError
            # dentro del except y la misión moriría sin finalizar. Por eso se escapa.
            console.print(f"[bold red]❌ Error crítico en run_os_developer_mode: {escape(str(e))}[/bold red]")
            logger.error(f"Error en run_os_developer_mode:\n{traceback.format_exc()}")
            self.cleanup()
            return await self._finalize_os_mission(
                task=task,
                last_action_result=f"❌ Error crítico en run_os_developer_mode: {e}",
                start_time=start_time,
                turn=turn,
                max_turns=max_turns,
                initial_tokens=initial_tokens,
                history=history,
                desenlace="fallida",
            )
        finally:
            self._in_mission = False
            # Olvida solo la caché de esta misión al terminar: no hay turno siguiente que la
            # aproveche. Ver core/cache_del_prompt.py.
            try:
                from core import cache_del_prompt
                cache_del_prompt.olvidar(f"os_agent:{id(self)}")
            except Exception:
                pass
            # Cerrar aquí y olvidar el id: el bloque se reutiliza por número de turno.
            # Un id vivo haría escribir en la caja vieja.
            if getattr(self, "_bloque_id", None):
                emit_thinking_finish(
                    gui_chat, self._bloque_id, seconds=time.perf_counter() - _turn_start,
                    fallback_reasoning=self._bloque_texto or "(Turno interrumpido antes de que llegara el razonamiento.)",
                    label=self._etiqueta_de_pensamiento(self._bloque_turno),
                )
            self._bloque_id = None
            self._bloque_turno = None
            self._bloque_texto = ""
        if not is_done:
            self.cleanup()
            motivo_no_hecho = (
                last_action_result
                if str(last_action_result or "").startswith("❌")
                else "❌ La tarea falló o se agotaron los turnos sin alcanzar validación exitosa."
            )
            return await self._finalize_os_mission(
                task=task,
                last_action_result=motivo_no_hecho,
                start_time=start_time,
                turn=turn,
                max_turns=max_turns,
                initial_tokens=initial_tokens,
                history=history,
                desenlace="fallida",
            )

        # El resumen final es el resultado de `done`. El historial cortado a 1.000
        # caracteres sirve solo de respaldo: puede perder avisos.
        resumen_final = f"Tarea del sistema completada: {task}."
        if str(last_action_result or "").strip():
            resumen_final = last_action_result
        elif self._last_dialogue_history:
            resumen_final = self._last_dialogue_history[-1].get("resultado", resumen_final)

        return await self._finalize_os_mission(
            task=task,
            last_action_result=resumen_final,
            start_time=start_time,
            turn=turn,
            max_turns=max_turns,
            initial_tokens=initial_tokens,
            history=history,
            # Llegada con `done` aceptado: en la fase PLAN, el plan propuesto.
            desenlace="plan" if current_phase == "PLAN" else "completada",
        )

    def _get_relative_cwd_str(self) -> str:
        try:
            rel_cwd = os.path.relpath(self.workspace_dir, os.getcwd())
            if rel_cwd == ".":
                return "workspace"
            return rel_cwd.replace(os.sep, '/')
        except:
            return "workspace"

    @property
    def _sin_supervision(self) -> bool:
        """Indica si la misión corre sin supervisión (modo automático o sin interfaz).

        Se deriva del modo y no se guarda aparte: un interruptor propio tendría
        que seguir cada cambio de modo.
        """
        return self.permissions.mode is PermissionMode.AUTO or self.headless

    @property
    def perimeter(self) -> Perimeter:
        """Territorio vigente de la misión.

        Se construye en cada llamada: `workspace_dir` cambia con los `cd` del
        agente, y guardarlo obligaría a refrescarlo en todos esos sitios.
        """
        if self.manifiesto is not None:
            # La carpeta de Atlas es intocable salvo `workspace/`.
            # `casa` fija su carpeta aunque un `cd` mueva `workspace_dir`.
            from core.agentes import trabajo_de
            return Perimeter(
                project_root=self.project_root,
                workspace_dir=self.workspace_dir,
                extra_roots=self.perimeter_rules.extra_roots,
                extra_forbidden=self.perimeter_rules.extra_forbidden,
                libre=True,
                casa=getattr(self.manifiesto, "trabajo", None) or trabajo_de(self.manifiesto.nombre),
            )
        return Perimeter(
            project_root=self.project_root,
            workspace_dir=self.workspace_dir,
            extra_roots=self.perimeter_rules.extra_roots,
            extra_forbidden=self.perimeter_rules.extra_forbidden,
        )

    # Lo que el agente no lee: el estado privado de Atlas (nodos y credenciales)
    # y el repositorio.
    _PRIVADO_PARA_LEER = ("datos", ".git")

    def _no_se_lee(self, ruta: str) -> str:
        """Motivo por el que un agente no lee esta ruta, o cadena vacía."""
        if es_secreto(ruta):
            return (f"'{ruta}' es un fichero de secretos (claves, tokens, contraseñas): no se lee. "
                    f"Si necesitas saber qué variables espera un programa, busca su .env.example.")
        absoluta = os.path.abspath(ruta)
        for privada in self._PRIVADO_PARA_LEER:
            base = os.path.abspath(os.path.join(self.project_root, privada))
            if absoluta == base or absoluta.startswith(base + os.sep):
                return f"'{ruta}' es estado privado de Atlas (registros y credenciales): no se lee."
        return ""

    def _retarget_workspace(self, nuevo: str) -> None:
        """Sigue al `cd` del agente, pero solo dentro del perímetro.

        Sin esa comprobación, un `cd C:\\Windows` convertiría esa carpeta en territorio
        propio y sus escrituras pasarían la validación de rutas.
        """
        destino = os.path.abspath(nuevo)
        if self.perimeter.classify(destino) is Zone.DENTRO:
            self.workspace_dir = destino
            return
        console.print(
            f"[bold yellow]🛡️ Perímetro:[/bold yellow] se ignora el cambio de directorio a "
            f"'{destino}' — queda fuera del área de trabajo."
        )

    def _forma_de_la_mision(self):
        """Forma del proyecto de esta misión; vacía sin carpeta propia.

        Antes de `create_workspace` el directorio activo es `workspace/`, compartida:
        no se escanea, contaría proyectos ajenos.
        """
        from os_agent.mission_phases import FormaProyecto, forma_del_proyecto
        if self._sin_carpeta_que_mirar():
            return FormaProyecto()
        # La suite que ya existía y que la misión no tocó no cuenta como suya.
        # La foto solo vale si es de esta carpeta; si no, se juzga la carpeta actual.
        foto = getattr(self, "_disco_al_empezar", None)
        if foto and foto[0] == os.path.abspath(self.workspace_dir):
            try:
                return forma_del_proyecto(self.workspace_dir, antes=foto[1])
            except TypeError:
                pass
        return forma_del_proyecto(self.workspace_dir)

    def _sin_carpeta_que_mirar(self) -> bool:
        """Indica si no hay proyecto que mirar, ni en la raíz común ni en una misión de la PC.

        Usa getattr: un orquestador a medio montar puede no tener `remote_node`.
        """
        return (getattr(self, "remote_node", None) is not None
                or not self.workspace_dir or self._es_raiz_comun(self.workspace_dir))

    def _es_raiz_comun(self, ruta: str) -> bool:
        """Indica si la ruta es una raíz compartida (`workspace/` o `agentes/`).

        Se comprueba por ruta, sin indicador aparte: no hay dos fuentes de verdad.
        """
        from core.paths import CARPETA_DE_AGENTES
        absoluta = os.path.abspath(ruta)
        return absoluta in (os.path.abspath(os.path.join(self.project_root, "workspace")),
                            os.path.abspath(os.path.join(self.project_root, CARPETA_DE_AGENTES)))

    def _fotografiar_la_carpeta(self):
        """Foto de la carpeta de trabajo al empezar: (carpeta, {ruta: fecha}), o None
        si no hay.

        Permite distinguir lo que tocó la misión de lo que ya había. Nunca lanza.
        """
        try:
            if self._sin_carpeta_que_mirar():
                return None
            from os_agent import mission_phases as _fases
            fotografiar = getattr(_fases, "foto_del_disco", None)
            antes = fotografiar(self.workspace_dir) if fotografiar is not None else None
            return None if antes is None else (os.path.abspath(self.workspace_dir), antes)
        except Exception as e:
            logger.debug(f"[Puertas de done] No se pudo fotografiar la carpeta: {e}")
            return None

    # Un avance sale como mucho cada _PARTES_MIN_TURNOS turnos y nunca al
    # arrancar. Los hitos y los problemas salen al momento.
    _PARTES_MIN_TURNOS = 3

    # Turnos sin tocar la lista antes de recordarla. Una tarea real ocupa varios;
    # un recordatorio en cada uno sería ruido.
    _LISTA_MIN_TURNOS = 5

    def _recortar_a_la_despensa(self, tools: list) -> list:
        """Solo las herramientas que el manifiesto permite; sin manifiesto, todas."""
        if self.manifiesto is None:
            return tools
        permitidas = set(self.manifiesto.comandos)
        # Si la lista tiene comandos diferidos, se incluye `comando`: esos ya no
        # viajan como herramientas y no se podrían usar sin él.
        if permitidas & set(COMANDOS_DIFERIDOS):
            permitidas.add(COMANDO_GENERICO)
        return [t for t in tools if (t.get("function") or {}).get("name") in permitidas]

    def _desenvolver_comando(self, tc_name: str, tc_args) -> tuple:
        """Desenvuelve `comando` o un diferido: (aviso, nombre, argumentos).

        Con aviso, la llamada termina ahí: es el esquema pedido o el rechazo.
        Un diferido pasa por la misma puerta de permisos.
        """
        if tc_name == COMANDO_GENERICO:
            nombre, datos, error = desenvolver_comando(tc_args)
            if error:
                return error, (nombre or tc_name), tc_args
        else:
            nombre, datos = tc_name, tc_args
        # La fase de solo lectura no los incluye en la lista de herramientas, así
        # que su permiso se comprueba aquí.
        rechazo = self._rechazo_de_fase(nombre)
        if rechazo:
            return rechazo, nombre, tc_args
        if datos is None:
            return (self._fuera_de_la_despensa(nombre) or esquema_de_comando(nombre)), nombre, tc_args
        return None, nombre, datos

    def _rechazo_de_fase(self, tc_name: str) -> str:
        """El rechazo si la fase (la de solo lectura del plan) no la permite; '' si vale."""
        fase = getattr(self, "_permisos_de_fase", None)
        if fase is None or fase.check(tc_name) != PermissionAction.DENY:
            return ""
        return (f"[ERROR] `{tc_name}` no está permitido en esta fase (solo lectura): se usa "
                f"al construir, no al planificar.")

    def _fuera_de_la_despensa(self, tc_name: str) -> str:
        """El rechazo si esta herramienta no está en la lista blanca; '' si vale."""
        manifiesto = getattr(self, "manifiesto", None)
        if manifiesto is None or tc_name in manifiesto.comandos:
            return ""
        return (
            f"[ERROR] '{tc_name}' no está entre las herramientas de «{manifiesto.nombre}». "
            f"Las tuyas son: {', '.join((c + ' (por `comando`)') if c in COMANDOS_DIFERIDOS else c for c in manifiesto.comandos)}. "
            f"Si el encargo la necesita, "
            f"repórtalo con `reportar` (nivel problema) y sigue con lo que sí puedes."
        )

    def _avance_del_agente(self) -> tuple:
        """Tareas hechas y totales de la lista del agente: (hechas, totales).

        Sale del mismo `TodoStore` que pinta la lista; sin `todo_write` son ceros.
        """
        try:
            from core.todo_store import TodoStore, COMPLETED
            s = TodoStore.for_orchestrator(self).stats()
            return int(s.get(COMPLETED, 0)), int(s.get("total", 0))
        except Exception:
            return 0, 0

    def _quien_soy(self) -> str:
        """Quién trabaja en este turno: Atlas, o el agente por su nombre."""
        return self.manifiesto.nombre if self.manifiesto is not None else "Atlas"

    def _rotulo_de_consola(self) -> str:
        """Rótulo de consola del turno: `[Atlas]` o `[nombre]`, con corchetes escapados.

        Rich borraría los corchetes sin escapar.
        """
        return escape(f"[{self._quien_soy()}]")

    def _etiqueta_de_pensamiento(self, turn: int) -> str:
        """Cabecera del bloque de razonamiento en el chat. El Agente OS sale como
        Atlas; un agente creado por Atlas usa su propio nombre.
        """
        if self.manifiesto is None:
            from core.thinking_view import system_label
            return system_label("os_agent", f"turno {turn}")
        return f"{self.manifiesto.nombre} · turno {turn}"

    _REGLA_DE_LA_LISTA = ("\nY tu lista de tareas (`todo_write`) tiene que recogerlo EN TU PRÓXIMA RESPUESTA, en caliente: "
                          "un añadido es una TAREA NUEVA con sus palabras, no un retoque de una que ya existe; un cambio de "
                          "rumbo, la tarea que toque cambiada. Si no te cabe junto con la acción, la lista va PRIMERO y sola: "
                          "ese turno no se te cobra. Lo que no esté en la lista no consta.")
    # Un añadido («añade», «ponle», «también»…) es tarea nueva; cualquier otra corrección cambia la
    # tarea que toque.
    _RE_ANADIDO = re.compile(
        r"(?<![a-z])(?<!no )(?<!sin )(?:a[nñ]ad[a-z]*|agreg[a-z]*|inclu(?:ye|ya|yas|yendo|id[oa]s?|ir(?:le|lo|la)?)"
        r"|incorpor[a-z]*|pon(?:le|me|ga|gas|e|lo|la|los|las)?|poner(?:le|me|lo|la|los|las)?|mete(?:le|lo|la)?"
        r"|tambien|ademas|sum[aá]le|otra? (?:tabla|apartado|seccion|grafic[a-z]*|pagina|capitulo|columna))(?![a-z])")
    _PALABRAS_VACIAS = frozenset("""tambien ademas para como donde cuando pero esta este esto todo toda todos ponle ponme
        anade anadele anadir agrega agregale incluye incluyele mete metele quiero favor porfa hazlo sobre desde hasta
        entre tiene tener sean cada unas unos otra otro bien mejor ahora luego final principio""".split())

    @classmethod
    def _palabras_de(cls, texto) -> set:
        return {w for w in re.findall(r"[a-z0-9]{4,}", _sin_tildes(str(texto or "")).lower())} - cls._PALABRAS_VACIAS

    @classmethod
    def _la_lista_recogio_el_anadido(cls, antes, ahora, texto) -> bool:
        """Indica si la lista recogió el añadido: hay una tarea más, o una nueva con
        palabras del recado que no retoca otra desaparecida (la contiene o repite al
        menos el 60 % de sus palabras).
        """
        antes, ahora = tuple(antes or ()), tuple(ahora or ())
        if len(ahora) > len(antes):
            return True
        nuevas = [t for t in ahora if t not in antes]
        desaparecidas = [t for t in antes if t not in ahora]
        pedido = cls._palabras_de(texto)
        for nueva in nuevas:
            nn = " ".join(_sin_tildes(str(nueva)).lower().split())
            pn = cls._palabras_de(nueva)
            retoque = False
            for d in desaparecidas:
                nd = " ".join(_sin_tildes(str(d)).lower().split())
                pd = cls._palabras_de(d)
                if (nd and nd in nn) or (pd and len(pd & pn) / len(pd) >= 0.6):
                    retoque = True
                    break
            if not retoque and pedido & pn:
                return True
        return False

    @classmethod
    def _es_un_anadido(cls, recado) -> bool:
        try:
            return bool(cls._RE_ANADIDO.search(_sin_tildes(str(recado or "")).lower()))
        except Exception:
            return False

    def _regla_de_la_lista(self, recado) -> str:
        """Regla de la lista para un recado: un añadido pide una tarea nueva; un
        cambio de rumbo, cambiar la tarea que toque. Va en la respuesta siguiente.
        """
        try:
            texto = " ".join(str(recado or "").split())[:80]
            if self._es_un_anadido(texto):
                return ("\nY tu lista de tareas (`todo_write`) tiene que recogerlo EN TU PRÓXIMA RESPUESTA, en caliente: "
                        f"es un añadido, así que una TAREA NUEVA con sus palabras («{texto}»), no un retoque de una que ya "
                        "existe. Si no te cabe junto con la acción, la lista va PRIMERO y sola: ese turno no se te cobra. "
                        "Apuntarla al final, cuando ya esté hecha, es llegar tarde. Lo que no esté en la lista no consta.")
            return ("\nY tu lista de tareas (`todo_write`) tiene que recogerlo EN TU PRÓXIMA RESPUESTA, en caliente: cambia "
                    "la tarea que toque —o añade una nueva si no encaja en ninguna—. Si no te cabe junto con la acción, la "
                    "lista va PRIMERO y sola: ese turno no se te cobra. Lo que no esté en la lista no consta.")
        except Exception:
            return self._REGLA_DE_LA_LISTA

    def _contenidos_de_la_lista(self):
        """Textos de la lista de tareas, en orden; None si no se puede leer."""
        if not getattr(self, "workspace_dir", None):
            return None
        try:
            from core.todo_store import TodoStore
            return tuple(i.content for i in TodoStore.for_orchestrator(self).items)
        except Exception:
            return None

    _RE_RECADO_DE_CHARLA = re.compile(
        r"^(?:ok(?:ay)?|vale|dale|listo|perfecto|bien|genial|gracias|s[ií]|claro|bueno|continua|sigue|adelante|hazlo"
        r"|procede|espera|para)(?![a-z])")
    _RE_RECADO_DE_ESTADO = re.compile(
        r"(?<![a-z])(?:como vas?|como va|cuentame|que tal|en que vas|avances?|estado de|has terminado|ya terminaste"
        r"|falta mucho|cuanto (?:te )?falta)(?![a-z])")

    def _anotar_recado_para_la_lista(self, turn: int, recado: str) -> None:
        """Anota un recado para comprobar luego que la lista lo recogió. Los «ok» y
        similares no se anotan. Nunca lanza.

        No va al checkpoint: tras un reinicio, un recado sin recoger pierde su recordatorio.
        """
        try:
            texto = " ".join(str(recado or "").split())
            if not texto:
                return
            llano = _sin_tildes(texto).lower().strip(" ¡!¿?.,;:")
            if self._RE_RECADO_DE_ESTADO.search(llano) and len(llano.split()) <= 8:
                return
            if self._RE_RECADO_DE_CHARLA.match(llano) and len(llano.split()) <= 3:
                return
            pendientes = self.__dict__.setdefault("_recados_para_la_lista", [])
            pendientes.append({"turno": int(turn or 0), "texto": texto[:120], "anadido": self._es_un_anadido(texto),
                               "lista": self._contenidos_de_la_lista(), "avisado": False})
            del pendientes[:-5]
        except Exception as e:
            logger.debug(f"[Lista] No se pudo anotar el recado: {e}")

    def _recordatorio_de_lista_tras_recado(self, turn: int) -> str:
        """Recordatorio, una vez por recado, si el turno anterior trajo uno que la
        lista no recogió; «» si no.

        Añadido recogido: hay una tarea más.
        Cambio de rumbo recogido: cambió algún texto. Nunca lanza.
        """
        try:
            pendientes = self.__dict__.get("_recados_para_la_lista") or []
            if not pendientes:
                return ""
            ahora = self._contenidos_de_la_lista()
            if ahora is None:
                return ""
            vivos, aviso = [], ""
            for r in pendientes:
                antes = r.get("lista")
                if antes is None:
                    if int(turn or 0) - int(r.get("turno") or 0) <= 1:
                        vivos.append(r)  # Sin foto no se juzga: se mantiene la ventana en caliente.
                    continue
                recogido = (self._la_lista_recogio_el_anadido(antes, ahora, r.get("texto"))
                            if r.get("anadido") else ahora != antes)
                if recogido:
                    continue
                if int(turn or 0) - int(r.get("turno") or 0) < 1:
                    vivos.append(r)
                    continue
                if not r.get("avisado") and not aviso:
                    if r.get("anadido"):
                        aviso = (f"[Recordatorio del sistema]: en el turno {r['turno']} el usuario añadió algo "
                                 f"(«{r['texto']}») y tu lista de tareas sigue sin una tarea para eso. En esta respuesta, "
                                 "PRIMERO `todo_write` con una TAREA NUEVA con sus palabras, aunque vaya sola (ese turno no "
                                 "se te cobra); no la escondas dentro de otra. Si ya había una tarea exactamente para eso, "
                                 "no hagas nada.")
                    else:
                        aviso = (f"[Recordatorio del sistema]: en el turno {r['turno']} llegó algo nuevo del usuario "
                                 f"(«{r['texto']}») y tu lista de tareas sigue igual. En esta respuesta, PRIMERO `todo_write` "
                                 "con la tarea que toque cambiada (o una nueva si no encaja en ninguna), aunque vaya sola (ese "
                                 "turno no se te cobra); si ya estaba cubierto, no hagas nada. Lo que no esté en la lista no consta.")
                    r["avisado"] = True
                vivos.append(r)
            self._recados_para_la_lista = vivos
            return aviso
        except Exception as e:
            logger.debug(f"[Lista] No se pudo comprobar el recado: {e}")
            return ""

    def _recordatorio_de_lista(self, turn: int) -> str:
        """Pide una línea de actualización si el agente lleva varios turnos sin tocar
        su lista con algo pendiente. Una vez por ventana.
        """
        m = self.manifiesto
        if m is None or turn <= 2 or "todo_write" not in (m.comandos or []):
            return ""
        try:
            from core.todo_store import TodoStore, COMPLETED
            store = TodoStore.for_orchestrator(self)
        except Exception:
            return ""

        # Aviso de lista vacía: se da una sola vez.
        # Si el agente decide trabajar sin lista, es cosa suya.
        if not store.items:
            if getattr(self, "_aviso_sin_lista", False):
                return ""
            self._aviso_sin_lista = True
            self._turno_ultimo_aviso_lista = turn
            return (
                "[Recordatorio del sistema]: todavía no has escrito tu lista de tareas. "
                "Escríbela con `todo_write` en tu próxima respuesta, junto al trabajo y no en un "
                "turno aparte (salvo para recoger en caliente algo nuevo del usuario): son los pasos de ESTE encargo (ligera para arreglos o tareas puntuales, "
                "o larga y exhaustiva para proyectos con múltiples entregables como web + documento, siguiendo el plan "
                "al pie de la letra sin omitir nada), y es lo que deja ver por dónde vas."
            )
        if store.all_completed():
            return ""

        ultima = max(int(getattr(self, "_turno_ultima_lista", 0) or 0),
                     int(getattr(self, "_turno_ultimo_aviso_lista", 0) or 0))
        if turn - ultima < self._LISTA_MIN_TURNOS:
            return ""
        hechas = sum(1 for i in store.items if i.status == COMPLETED)
        total = len(store.items)
        en_curso = next((i.content for i in store.items if i.status != COMPLETED), "")
        self._turno_ultimo_aviso_lista = turn
        return (
            f"[Recordatorio del sistema]: llevas {turn - ultima} turnos sin tocar tu lista "
            f"(`todo_write`). Sigue en {hechas}/{total}, con «{en_curso}» por delante. Si ya "
            f"cerraste ese paso, márcalo `completed` y pon el siguiente `in_progress` en tu "
            f"próxima respuesta, junto al trabajo y no en un turno aparte (salvo para recoger en caliente "
            f"algo nuevo del usuario); si de verdad sigues "
            f"en él, no hagas nada. Esa lista es lo único que dice por dónde vas."
        )

    def _recordatorio_de_parte(self, turn: int) -> str:
        """Si el agente lleva `reporta_cada` turnos sin reportar, devuelve una línea
        pidiéndoselo. Una vez por ventana: el aviso cuenta como reporte.
        """
        m = self.manifiesto
        if m is None or turn <= 1:
            return ""
        if getattr(m, "equipo", ""):
            # Dentro de un equipo los avances no salen hasta el cierre (ver
            # `reportar_a_atlas`), así que no se piden por turnos.
            return ""
        ultimo = max(self._turno_ultimo_parte, self._turno_ultimo_aviso_parte)
        if turn - ultimo < max(1, int(m.reporta_cada)):
            return ""
        self._turno_ultimo_aviso_parte = turn
        return (
            f"[Recordatorio del sistema]: llevas {turn - self._turno_ultimo_parte} turnos sin "
            f"`reportar`. Atlas no te ve trabajar: cuéntale en una frase dónde vas (nivel "
            f"`avance`, o `hito` si cerraste algo) y sigue en este mismo turno."
        )

    def reportar_a_atlas(self, texto, nivel=None) -> str:
        """Parte del agente hacia Atlas (`reportar`).

        Se entrega como turno de Atlas por `_encolar_evento_del_sistema`; los seguidos se
        agrupan.
        """
        texto = " ".join(str(texto or "").split())
        if not texto:
            return "[ERROR] El parte va vacío: di en una frase qué pasó o dónde vas."
        nivel = str(nivel or "avance").strip().lower()
        if nivel not in ("avance", "hito", "problema"):
            nivel = "avance"
        turno = int(getattr(self, "_current_turn", 0) or 0)
        parte = {"turno": turno, "nivel": nivel, "texto": texto[:600], "cuando": time.time()}
        self._partes.append(parte)
        self._turno_ultimo_parte = turno
        self._anotar_parte_en_el_cuaderno(parte)

        # Dentro de un equipo solo sale al momento el `problema`; el resto espera en
        # `_partes` al cierre del equipo.
        _equipo = getattr(self.manifiesto, "equipo", "")
        if _equipo and nivel != "problema":
            return ("Parte anotado. Trabajas dentro de un equipo: a Atlas le llega con el cierre, "
                    "no ahora; al momento solo sale un `problema`. Sigue trabajando.")

        # Los avances se espacian: hitos y problemas salen al momento.
        if nivel == "avance" and turno - self._turno_ultimo_susurro < self._PARTES_MIN_TURNOS:
            self._partes_en_espera.append(parte)
            return (f"Parte anotado. Le llega a Atlas junto con el siguiente: un avance como mucho "
                    f"cada {self._PARTES_MIN_TURNOS} turnos; los hitos y los problemas salen al "
                    f"momento. Sigue trabajando.")

        pendientes = self._partes_en_espera + [parte]
        self._partes_en_espera = []
        if self.manifiesto is not None:
            quien = f"«{self.manifiesto.nombre}» ({self.manifiesto.rol})"
            if _equipo:
                quien += f", DEL EQUIPO «{_equipo}»"
            rumbo = "si hace falta corregir el rumbo, usa `susurrar_agente`"
        else:
            quien = "EL AGENTE OS"
            # Al Agente OS no se le susurra: no está en el registro de agentes.
            rumbo = ("si hace falta corregir el rumbo, NO uses `susurrar_agente` (es solo para tus agentes): "
                     "lo que el usuario escriba le llega solo en su siguiente turno")
        cuerpo = "\n".join(f"- [{p['nivel']}, turno {p['turno']}] {p['texto']}" for p in pendientes)
        aviso = (
            f"[EVENTO DEL SISTEMA: PARTE DE {quien}]\n{cuerpo}\n"
            "Esto no lo escribió el usuario: es tu agente contándote cómo va, sin haber terminado. "
            "Si es un avance rutinario y el usuario no pidió seguimiento, contesta con una frase "
            "corta o un acuse; si es un hito o un problema, cuéntaselo con tus palabras y, "
            f"{rumbo}. No delegues nada nuevo por esto ni des "
            "el trabajo por terminado: el final llega aparte. Se cuenta en presente y como parte "
            "(«va por…», «ya tiene montado…, le falta…»), nunca «ya quedó», «listo» ni «te la dejo»: "
            "el usuario leyó «ya quedó adaptada» a mitad de misión y luego la vio seguir trabajando."
        )
        try:
            from core.tunnel_server import _encolar_evento_del_sistema
            entregado = bool(_encolar_evento_del_sistema("parte_de_agente", aviso))
        except Exception as e:
            logger.warning(f"[Agentes] No se pudo susurrar el parte a Atlas: {e}")
            entregado = False
        self._turno_ultimo_susurro = turno
        console.print(Panel(
            escape(f"[{nivel}] {texto}"),
            title=f"📣 Parte de {quien} a Atlas",
            border_style="magenta", box=box.ROUNDED, padding=(0, 2),
        ))
        if entregado:
            return "Parte entregado a Atlas. Sigue trabajando; si quiere corregirte, te llegará como directiva."
        return ("Parte anotado; Atlas no tiene el chat abierto ahora mismo y lo verá en tu resumen "
                "final. Sigue trabajando.")

    def _anotar_parte_en_el_cuaderno(self, parte: dict) -> None:
        """Una línea JSON por parte en `informe.jsonl` del cuaderno, si lo hay."""
        if not self.cuaderno:
            return
        try:
            os.makedirs(self.cuaderno, exist_ok=True)
            with open(os.path.join(self.cuaderno, "informe.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(parte, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.debug(f"[Agentes] No se pudo anotar el parte: {e}")

    def _guardar_lo_aprendido(self, summary) -> None:
        """Guarda la línea `APRENDIDO:` de un `done` aceptado en la casa del agente, que el
        propio agente no puede escribir. Un equipo anota en su agente base.

        Si no se puede anotar, el cierre se completa igual.
        """
        from core.agentes import anotar_aprendido
        m = self.manifiesto
        if m is None:
            return
        try:
            anotar_aprendido(getattr(m, "base", "") or m.nombre, summary)
        except Exception as e:
            logger.debug(f"[Agentes] No se pudo guardar lo aprendido: {e}")

    def _recados_del_usuario(self, obtener_susurros=None) -> list:
        """Devuelve los recados del usuario sin bloquear; se vacían al empezar el turno, así
        que nunca roban un permiso pendiente.

        Sin `obtener_susurros` se vacía `gui.input_queue`: seguro solo en `/os` en primer plano.
        """
        def _es_recado_valido(t: str) -> bool:
            if not isinstance(t, str):
                return False
            t_s = t.strip()
            if not t_s:
                return False
            if t_s.startswith("[EVENTO DEL SISTEMA") or "\x00ATLAS_EVENTO\x00" in t_s:
                return False
            return True

        if obtener_susurros is not None:
            try:
                return [t.strip() for t in obtener_susurros() if _es_recado_valido(t)]
            except Exception:
                return []

        recados = []
        gui = self._chat_gui() or getattr(self, "gui", None)
        cola = getattr(gui, "input_queue", None)
        if cola is not None:
            while True:
                try:
                    texto = cola.get_nowait()
                except Exception:
                    break
                if _es_recado_valido(texto):
                    recados.append(texto.strip())
            return recados

        # Sin GUI (--cli): mira si hay una línea pendiente en la terminal sin esperarla.
        # `input()` bloquearía la misión entera.
        try:
            if sys.platform == "win32":
                import msvcrt
                if msvcrt.kbhit():
                    linea = sys.stdin.readline()
                    if linea and linea.strip():
                        recados.append(linea.strip())
            else:
                import select
                while select.select([sys.stdin], [], [], 0)[0]:
                    linea = sys.stdin.readline()
                    if not linea:
                        break
                    if linea.strip():
                        recados.append(linea.strip())
        except Exception:
            pass
        return recados

    def create_workspace(self, name: str) -> str:
        """Crea la carpeta del proyecto y cambia a ella.

        Cuelga de `workspace/` y el cambio pasa por el control de perímetro. Un agente de
        Atlas usa `agentes/<nombre>/bot`.
        """
        crudo = (name or "").strip().strip("/\\").replace("\\", "/")
        if not crudo or ".." in crudo.split("/") or os.path.isabs(crudo) or "/" in crudo:
            return f"❌ Nombre de carpeta no válido: '{name}'. Usa un nombre simple, sin rutas."
        # El agente elige el nombre; el código solo lo deja utilizable en disco
        # (sin acentos, espacios ni signos, y recortado por palabras enteras).
        limpio = normalizar_nombre_carpeta(crudo)
        if not limpio:
            return f"❌ De '{name}' no queda un nombre de carpeta usable. Prueba con letras y guiones bajos."

        if self.manifiesto is not None:
            from core.agentes import trabajo_de
            base = getattr(self.manifiesto, "trabajo", None) or trabajo_de(self.manifiesto.nombre)
        else:
            base = os.path.abspath(os.path.join(self.project_root, "workspace"))
        destino = os.path.abspath(os.path.join(base, limpio))
        if self.perimeter.classify(destino) is not Zone.DENTRO:
            return f"❌ '{limpio}' queda fuera del área de trabajo."

        ya_existia = os.path.isdir(destino)
        try:
            os.makedirs(destino, exist_ok=True)
        except OSError as e:
            return f"❌ No se pudo crear la carpeta '{limpio}': {e}"

        self._retarget_workspace(destino)
        relativa = os.path.relpath(destino, self.project_root)
        verbo = "Ya existía" if ya_existia else "Creada"
        console.print(f"[green]📂 {verbo} la carpeta de trabajo:[/green] {relativa}")
        # Sin lista de tareas, el aviso pide escribirla en este mismo turno.
        aviso_lista = ""
        try:
            from core.todo_store import TodoStore
            if not TodoStore.for_orchestrator(self).items:
                aviso_lista = (
                    " Aún no tienes lista de tareas: escríbela con `todo_write` en esta "
                    "misma respuesta, sin gastar un turno propio en ella. Son las piezas "
                    "que vas a construir, y es lo que te permite —a ti y a quien mira— "
                    "saber qué queda cuando el historial se compacte."
                )
        except Exception:
            pass

        # Sin habilidades cargadas, el aviso pide mirar el catálogo antes de escribir código.
        aviso_skill = ""
        try:
            if not getattr(self, "_loaded_skill_ids", None):
                aviso_skill = (
                    " Y no tienes ninguna habilidad cargada. Mira el catálogo de tu prompt: "
                    "si alguna cubre este dominio, cárgala con `skill(name=...)` AHORA, en "
                    "esta misma respuesta — después de escribir el código llega tarde para "
                    "influir en cómo se escribió. Si ninguna aplica, sigue sin más."
                )
        except Exception:
            pass

        aviso_docs = ""
        try:
            from core.documentos import copiar_documentos_a_directorio
            copiados = copiar_documentos_a_directorio(destino, solo=getattr(self, "_documentos_de_la_tarea", None))
            if copiados:
                console.print(f"[bold cyan]📄 Documentos copiados al espacio de trabajo:[/bold cyan] {', '.join(copiados)}")
                # Documentos de la persona copiados aquí: la revisión final no cuenta como trabajo
                # del agente lo que ya traían (ver `_original_de`).
                self._registrar_documentos_recibidos(destino, copiados)
                aviso_docs = (
                    f"\n\n📄 [DOCUMENTOS DE LA TAREA DISPONIBLES EN ESTA CARPETA]: Se han copiado automáticamente "
                    f"los archivos: {', '.join(copiados)}. Cada original y su .md son el MISMO documento: lee UNO "
                    f"solo, una vez. El .md (texto entero) es para LEER o citar lo que dice. Si hay que cambiar un "
                    f"documento o hacer otro a partir de él, NO leas el .md: abrir_documento del ORIGINAL (una vez, "
                    f"sin `paginas`) trae su texto con ids, sus diseños y fotos de sus páginas (lo que no cubran, "
                    f"te lo dice), y se edita con editar_documento, que así conserva su diseño (Sección 7)."
                )
        except Exception as e:
            pass

        return (
            f"✅ {verbo} la carpeta '{limpio}'. Es tu directorio de trabajo activo: "
            f"a partir de ahora las rutas relativas cuelgan de ahí, así que escribe "
            f"'main.py', no '{limpio}/main.py'. Ninguna ruta tuya empieza por el "
            f"nombre del proyecto ni por una abreviatura suya: esta carpeta YA es "
            f"el proyecto, y anteponerlo crea una subcarpeta paralela donde tus "
            f"imports no van a encontrar nada.{aviso_lista}{aviso_skill}{aviso_docs}"
        )

    def _registrar_documentos_recibidos(self, destino: str, copiados) -> None:
        """Registra los documentos de la persona copiados a la carpeta. Lo que ya traían no
        cuenta como trabajo del agente en la revisión final (ver `_original_de`); se guarda
        una copia protegida del original.
        """
        recibidos = getattr(self, "_documentos_recibidos", None)
        if not isinstance(recibidos, set):
            recibidos = self._documentos_recibidos = set()
        recibidos |= {os.path.normcase(os.path.abspath(os.path.join(destino, c))) for c in copiados}
        for c in copiados:
            self._recordar_original(os.path.join(destino, c))

    def _resolve_path(self, target: str, lectura: bool = False) -> str:
        ruta = self.perimeter.resolve(target)
        if lectura and self.manifiesto is not None:
            # El perímetro de un agente limita lo que escribe, no lo que lee. La lectura solo
            # excluye los secretos y el estado privado de Atlas.
            motivo = self._no_se_lee(ruta)
            if motivo:
                raise ValueError(motivo)
            return ruta
        zona = self.perimeter.classify(ruta)
        if zona is Zone.DENTRO:
            return ruta
        raise ValueError(
            f"Acceso denegado a '{target}': {zona.reason}. "
            f"Trabaja dentro de {self.workspace_dir}."
        )



    # Umbrales en líneas, alineados con la sección 8.3 del prompt del agente.
    _LARGE_FILE_LINES = 300      # a partir de aquí conviene recordar cómo continuarlo
    _REPARTIR_EN_ARCHIVOS = 500  # a partir de aquí lo que toca es repartirlo, no continuarlo

    def _syntax_gate(self, target: str) -> str:
        """Compila el archivo recién escrito y devuelve el error si no es válido. Se comprueba
        al escribir, no al ejecutar, para que el error sea local.
        """
        if not target:
            return ""

        # Comprobador común de sintaxis (`_COMPROBADORES_DE_SINTAXIS` en validator.py). Sin la
        # herramienta del lenguaje instalada, no valida ni bloquea.
        from os_agent.validator import revisar_sintaxis, tiene_comprobador_de_sintaxis
        extension = os.path.splitext(target)[1].lower()
        if not tiene_comprobador_de_sintaxis(extension):
            return ""

        try:
            filepath = self._resolve_path(target)
        except Exception:
            return ""
        if not os.path.exists(filepath):
            return ""

        try:
            fallo = revisar_sintaxis(filepath)
        except Exception:
            return ""
        # El texto del veredicto sale de una sola función, veredicto_de_sintaxis, para que todos
        # los caminos digan lo mismo.
        from os_agent.validator import veredicto_de_sintaxis
        return veredicto_de_sintaxis(target, extension, fallo)

    @staticmethod
    def _aviso_layout_ejs(target: str, content: str) -> str:
        """Avisa al escribir un `layout.ejs`, que Express no aplica solo.

        Sin ese layout la página sale sin `<head>` ni estilos, y las pruebas no lo detectan.
        Salta una vez por proyecto.
        """
        ruta = (target or "").replace("\\", "/").lower()
        if not ruta.endswith(".ejs"):
            return ""
        nombre = ruta.rsplit("/", 1)[-1]
        en_carpeta_layouts = "/layouts/" in ruta or ruta.startswith("layouts/")
        if not (nombre.startswith("layout") or en_carpeta_layouts):
            return ""
        # Hace falta `<html>` o `<!doctype`: un parcial como `layout_footer.ejs` no lo activa.
        cuerpo = (content or "").lower()
        if "<html" not in cuerpo and "<!doctype" not in cuerpo:
            return ""

        return (
            "\n\n⚠️ Express **no** aplica este layout por su cuenta. `res.render('vista')` "
            "renderiza `vista.ejs` y nada más, aunque exista este archivo al lado. "
            "Si no haces una de estas dos cosas, cada página se servirá sin `<html>` ni "
            "`<head>` — y por tanto sin el `<link>` al CSS, con la web funcionando pero "
            "sin ningún estilo:\n"
            "  · `npm install express-ejs-layouts` y en el servidor "
            "`app.use(require('express-ejs-layouts'))`; o\n"
            "  · que CADA vista incluya el encabezado y el pie ella misma con "
            "`<%- include('partials/header') %>` … `<%- include('partials/footer') %>`.\n"
            "Cuando lo compruebes, mira que la respuesta empiece por `<!DOCTYPE html>`: "
            "es lo único que distingue una página completa de un fragmento suelto."
        )

    def _contextual_hint(self, tool: str, target: str = "", content: str = "") -> str:
        """Pista corta para añadir al resultado de una herramienta.

        Solo lo que depende del resultado concreto; la guía general está en el prompt del
        sistema y en los schemas.
        """
        if tool in ("write_file", "append_file"):
            aviso_layout = self._aviso_layout_ejs(target, content)
            if aviso_layout:
                return aviso_layout

            lineas = (content or "").count("\n") + 1
            # Las líneas ya van en la cabecera; aquí, solo el consejo de repartir.
            if lineas >= self._REPARTIR_EN_ARCHIVOS:
                return (
                    "\n\n💡 Un archivo de este tamaño suele ser varias piezas metidas en una. "
                    "Repartirlo en módulos por responsabilidad —y mandarlos juntos en `files`— "
                    "queda más legible y se prueba por partes. Si de verdad es indivisible y "
                    "quedó incompleto, continúalo con `append_file`: volver a llamar a "
                    "`write_file` lo sobrescribiría."
                )
            if lineas >= self._LARGE_FILE_LINES:
                return (
                    "\n\n💡 Si el archivo aún no está completo, continúalo con `append_file`; "
                    "volver a llamar a `write_file` lo sobrescribiría."
                )
        return ""

    def _get_target_from_args(self, args: dict, permitir_heuristica: bool = True) -> str:
        if not args or not isinstance(args, dict):
            return ""
            
        # 1. Búsqueda por claves conocidas de parámetros: las de escritura (lista única en
        #    tool_registry.py) y las de los compiladores, en ese orden.
        known_keys = list(CLAVES_DE_DESTINO) + ["plan_filepath", "json_path", "docx_path", "html_path", "pdf_path"]
        for key in known_keys:
            val = args.get(key)
            if val and isinstance(val, str) and val.strip():
                return val.strip()
            elif val and isinstance(val, dict):
                sub_val = self._get_target_from_args(val)
                if sub_val:
                    return sub_val
                    
        if not permitir_heuristica:
            return ""

        # Último recurso: clave de nombre tipo ruta y valor con extensión; hacen falta las dos.
        # `name` no cuenta: es un dato de negocio.
        for k, v in args.items():
            if not (isinstance(v, str) and v.strip()):
                continue
            if str(k).lower() in _CLAVES_DE_CONTENIDO:
                continue
            k_lower = str(k).lower()
            if any(kw in k_lower for kw in ["file", "path", "target", "dest", "output"]):
                candidato = v.strip()
                if _FORMA_DE_RUTA.match(candidato):
                    return candidato

        return ""

    def _ruta_reservada(self, filepath: str, target: str) -> str:
        """Motivo por el que la ruta no se puede escribir, o cadena vacía.

        `missions/` es del sistema: ahí está el plan maestro del planificador. El orquestador
        escribe ahí con open() directo, no por esta función.
        """
        try:
            abs_destino = os.path.abspath(filepath)
        except Exception:
            return ""

        protegido = getattr(self, "_plan_protegido", None)
        if protegido and abs_destino == protegido:
            return (
                f"[PLAN YA ESCRITO] '{target}' es el plan maestro que el sistema generó para esta "
                f"misión, y lo tienes entero en tus instrucciones. No se sobrescribe: volver a "
                f"redactarlo perdería el original." + "\n" +
                f"👉 Esa tarea ya está hecha. Márcala como completada en tu lista y sigue con el "
                f"primer objetivo del plan."
            )

        try:
            raiz_missions = os.path.abspath(os.path.join(self.project_root, "missions"))
            if os.path.commonpath([abs_destino, raiz_missions]) == raiz_missions:
                return (
                    f"[CARPETA RESERVADA] '{target}' cae dentro de `missions/`, que es del sistema: "
                    f"ahí vive el plan maestro de la misión y lo escribe el planificador, no tú." + "\n" +
                    f"👉 Tu planificación es `todo_write`. Si lo que quieres es un documento de trabajo "
                    f"(un esquema, unas notas), escríbelo dentro de la carpeta del proyecto con otro nombre."
                )
        except ValueError:
            pass
        return ""

    def _sin_espacio_para(self, parent_dir: str, content: str, target: str, accion: str) -> str:
        """Devuelve el error si `content` no cabe en el disco de `parent_dir`, o cadena vacía.

        Deja un margen de 5 MB. Si no se puede medir el disco, no bloquea la escritura.
        """
        try:
            check_path = parent_dir
            while check_path and not os.path.exists(check_path):
                check_path = os.path.dirname(check_path)
            if not check_path:
                check_path = self.workspace_dir
            if os.path.exists(check_path):
                usage = shutil.disk_usage(check_path)
                content_size = len(content.encode("utf-8"))
                if usage.free < content_size + 5 * 1024 * 1024:
                    return (
                        f"[ERROR] Espacio en disco insuficiente para {accion} en '{target}'.\n"
                        f"Espacio libre: {usage.free / (1024*1024):.2f} MB. Requerido: {content_size / (1024*1024):.4f} MB (más 5 MB de margen)."
                    )
        except Exception:
            pass
        return ""

    def _registrar_escritura(self, filepath: str) -> None:
        """Registra `filepath` como escrito, para invalidar su caché en la próxima lectura."""
        if not hasattr(self, "_recently_written"):
            self._recently_written = set()
        self._recently_written.add(filepath)
        getattr(self, "_leidos_tras_escritura", set()).discard(filepath)

    # Extensiones de interfaz, donde un `\u00f3` escrito en crudo se vería tal cual.
    _EXTENSIONES_DE_INTERFAZ = (".jsx", ".tsx", ".html", ".vue", ".js", ".mjs", ".css")

    def _sin_escapes_unicode(self, target: str, content: str) -> str:
        """Convierte los `\\uXXXX` en crudo de un fichero de interfaz a sus caracteres.

        Solo lo no ASCII: `\\u0022` o `\\u2028` partirían un .js. Un `\\\\u` no es escape;
        una mitad suelta de par se deja.
        """
        if not str(target).lower().endswith(self._EXTENSIONES_DE_INTERFAZ):
            return content
        if "\\u" not in content and "\\U" not in content:
            return content

        def _par(m):
            alto, bajo = int(m.group(1), 16), int(m.group(2), 16)
            return chr(0x10000 + ((alto - 0xD800) << 10) + (bajo - 0xDC00))

        def _suelto(m):
            cp = int(m.group(1), 16)
            if cp < 0x80 or 0xD800 <= cp <= 0xDFFF or cp in (0x2028, 0x2029):
                return m.group(0)
            return chr(cp)

        content = re.sub(r'(?<!\\)\\u([dD][89abAB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})', _par, content)
        return re.sub(r'(?<!\\)\\u([0-9a-fA-F]{4})', _suelto, content)

    def write_file(self, target: str, content: str = "") -> str:
        if content is None:
            content = ""
        else:
            content = str(content)
            
        if not target or str(target).strip().lower() in ["none", "null", ""]:
            # Sin `target` no se adivina el destino: se sobrescribiría el primer fichero que
            # nombrara el encargo.
            return ("[ERROR] Debes proporcionar el nombre del archivo de destino en el parámetro "
                    "'target' (ejemplo: 'index.html' o 'docs/notas.md').")

        try:
            filepath = self._resolve_path(target)
            if os.path.exists(filepath) and os.path.isdir(filepath):
                return f"[ERROR] La ruta '{target}' es un directorio existente. Especifica un nombre de archivo completo (ejemplo: '{target}/plan.md')."
            reservada = self._ruta_reservada(filepath, target)
            if reservada:
                return reservada

            # Contenido ya en disco: llamada repetida. El mensaje de éxito debe distinguirla de una
            # escritura.
            if os.path.exists(filepath):
                try:
                    with open(filepath, "r", encoding="utf-8") as f:
                        contenido_actual = f.read()
                except Exception:
                    contenido_actual = None
                if contenido_actual is not None and contenido_actual == content:
                    anchor = getattr(self, "mission_anchor", None)
                    turno_previo = None
                    if anchor is not None:
                        turno_previo = anchor.turnos_archivo.get(str(target).replace("\\", "/"))
                    cuando = f" (turno {turno_previo})" if turno_previo else ""
                    return (
                        f"[SIN CAMBIOS] '{target}' ya tiene exactamente este contenido en disco{cuando}. "
                        f"No se escribió nada porque no hay nada nuevo — esta llamada no es progreso. "
                        f"Si tu intención era otra, revisa qué archivo querías tocar."
                    )

            parent_dir = os.path.dirname(filepath)

            sin_espacio = self._sin_espacio_para(parent_dir, content, target, "escribir")
            if sin_espacio:
                return sin_espacio

            # Secuencias Unicode escapadas en crudo en un fichero de interfaz: ver
            # `_sin_escapes_unicode`, que comparte con `append_file`.
            content = self._sin_escapes_unicode(target, content)

            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(content)
            self._registrar_escritura(filepath)
            self._anotar_escrito(target)
            if not content:
                # Un archivo vacío se avisa como tal. Crear uno a propósito es válido, pero no debe
                # parecer una escritura con contenido.
                return (
                    f"[AVISO] Archivo '{target}' creado VACÍO (0 bytes). No se escribió contenido. "
                    f"Si esperabas contenido, la llamada no llegó completa: repítela con `target` "
                    f"y `content`, o con `files` si son varios archivos."
                )
            return (f"[SUCCESS] Archivo '{target}' escrito correctamente ({len(content)} bytes)."
                    + self._syntax_gate(target)
                    + self._contextual_hint("write_file", target, content))
        except PermissionError:
            return (
                f"[ERROR] Sin permisos del sistema operativo para escribir '{target}'.\n"
                f"Causas posibles:\n"
                f"  • El archivo está abierto y bloqueado por otra aplicación (Word, Excel, VS Code, etc.)\n"
                f"  • El directorio requiere permisos de Administrador de Windows\n"
                f"  • Una política de seguridad de Windows bloqueó la escritura\n"
                f"Acciones sugeridas:\n"
                f"  1. Cierra la aplicación que tenga el archivo abierto e intenta de nuevo\n"
                f"  2. Ejecuta Atlas como Administrador si el directorio lo requiere\n"
                f"  3. Usa una ruta dentro del workspace donde tengas permisos de escritura"
            )
        except ValueError as e:
            return f"[ERROR] Ruta no permitida: {e}"
        except Exception as e:
            return f"[ERROR] Error escribiendo archivo: {e}"

    def append_file(self, target: str, content: str = "") -> str:
        if content is None:
            content = ""
        else:
            content = str(content)
            
        if not target or str(target).strip().lower() in ["none", "null", ""]:
            # Sin `target` no se adivina el destino (ver `write_file`).
            return ("[ERROR] Debes proporcionar el nombre del archivo de destino en el parámetro "
                    "'target' (ejemplo: 'especificacion.json' o 'plan.md').")

        try:
            filepath = self._resolve_path(target)
            # Una carpeta no se edita: con `target` vacío resolvería a la raíz del workspace.
            # Devuelve un [ERROR] que pide el archivo concreto.
            if os.path.isdir(filepath):
                return (f"[ERROR] '{target or '(vacio)'}' es una carpeta, no un archivo. "
                        f"Indica el archivo concreto (p. ej. 'styles.css').")
            reservada = self._ruta_reservada(filepath, target)
            if reservada:
                return reservada

            parent_dir = os.path.dirname(filepath)

            sin_espacio = self._sin_espacio_para(parent_dir, content, target, "añadir contenido")
            if sin_espacio:
                return sin_espacio

            content = self._sin_escapes_unicode(target, content)

            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            # Lo añadido toma el salto de línea y la codificación del fichero existente.
            # Un fichero nuevo usa el salto de la máquina y UTF-8.
            codificacion, salto = "utf-8", os.linesep
            if os.path.isfile(filepath) and os.path.getsize(filepath):
                previo, codificacion = self._leer_para_editar(filepath)
                salto = self._salto_dominante(previo) or salto
            aviso = self._escribir_editado(filepath, content.replace("\r\n", "\n").replace("\n", salto),
                                           codificacion, target, modo="ab")
            if aviso:
                return aviso
            self._registrar_escritura(filepath)
            return (f"[SUCCESS] Contenido añadido a '{target}' correctamente ({len(content)} bytes)."
                    + self._syntax_gate(target)
                    + self._contextual_hint("append_file", target, content))
        except PermissionError:
            return (
                f"[ERROR] Sin permisos del sistema operativo para escribir/añadir en '{target}'.\n"
                f"Causas posibles: archivo bloqueado por otra app, directorio requiere Admin, o política de seguridad.\n"
                f"Sugerencia: cierra la app que tenga el archivo abierto o ejecuta Atlas como Administrador."
            )
        except ValueError as e:
            return f"[ERROR] Ruta no permitida: {e}"
        except Exception as e:
            return f"[ERROR] Error añadiendo contenido al archivo: {e}"

    def _find_resilient_match(self, content: str, find_content: str) -> str:
        # Un patrón vacío casaría en cualquier punto: `content.replace("", x, 1)`
        # lo pondría al principio. Por eso se devuelve None antes de buscar.
        if not str(find_content or "").strip():
            return None
        """
        Intenta encontrar una coincidencia para find_content en content de forma resiliente:
        1. Coincidencia exacta.
        2. Coincidencia por estructura de líneas y palabras (Regex flexible - B14-FIX).
        3. Coincidencia insensible a todos los espacios (Fallback agresivo con control de duplicados).
        Retorna la subcadena exacta de content que coincide, o None si no hay coincidencia.
        """
        if not find_content:
            return None
            
        if find_content in content:
            return find_content

        # Coincidencia que ignora la diferencia entre saltos CRLF y LF.
        content_lf = content.replace("\r\n", "\n")
        find_lf = find_content.replace("\r\n", "\n")
        if find_lf in content_lf:
            lines_content = content.splitlines(keepends=True)
            lines_find = find_lf.splitlines()
            num_find_lines = len(lines_find)
            for i in range(len(lines_content) - num_find_lines + 1):
                chunk = "".join(lines_content[i:i + num_find_lines])
                if chunk.replace("\r\n", "\n").strip() == find_lf.strip():
                    return chunk

        # Coincidencia que tolera comillas escapadas y distintos espacios en blanco.
        try:
            clean_find = find_content.replace('\\"', '"')
            escaped_pattern = re.escape(clean_find)
            escaped_pattern = re.sub(r'\\"', r'\\*"?', escaped_pattern)
            escaped_pattern = re.sub(r'\\\s+', r'\\s+', escaped_pattern)
            match_q = re.search(escaped_pattern, content)
            if match_q:
                return match_q.group(0)
        except Exception:
            pass

        # Coincidencia por palabras de cada línea, con cualquier espacio entre ellas.
        try:
            lines = find_content.splitlines()
            line_regexes = []
            for line in lines:
                words = line.split()
                if not words:
                    line_regexes.append(r'\s*')
                else:
                    line_regexes.append(r'\s*'.join(re.escape(w) for w in words))
            pattern = r'\s*'.join(line_regexes)
            match = re.search(pattern, content)
            if match:
                return match.group(0)
        except Exception:
            pass

        # Coincidencia ignorando todos los espacios en blanco; último recurso.
        content_clean = []
        content_indices = []
        for idx, char in enumerate(content):
            if not char.isspace():
                content_clean.append(char)
                content_indices.append(idx)
        content_clean_str = "".join(content_clean)
        
        find_clean_str = "".join([char for char in find_content if not char.isspace()])
        if not find_clean_str:
            return None
            
        match_idx = content_clean_str.find(find_clean_str)
        if match_idx != -1:
            # Si la coincidencia aparece más de una vez, se aborta para no editar la parte
            # equivocada.
            second_match = content_clean_str.find(find_clean_str, match_idx + 1)
            if second_match != -1:
                logger.warning("Múltiples coincidencias insensibles encontradas. Abortando para evitar falsos positivos.")
                return None
            start_orig = content_indices[match_idx]
            end_orig = content_indices[match_idx + len(find_clean_str) - 1] + 1
            return content[start_orig:end_orig]
            
        return None

    # Se usa `[ \t]` y no `\s`: `\s` también casa con el salto de línea, y una línea en
    # blanco desaparecería.
    _PREFIJO_NUMERO_LINEA = re.compile(r"^[ \t]*\d+\| ?", re.MULTILINE)

    def _quitar_numeros_de_linea(self, texto: str) -> str:
        """Quita el prefijo `NN| ` de las líneas copiadas de `read_file`.

        Solo actúa si TODAS las líneas no vacías lo llevan; un texto con `12| algo` suelto no se
        toca.
        """
        if not texto:
            return texto
        lineas = [l for l in texto.split("\n") if l.strip()]
        # Usa el mismo patrón que el reemplazo (`_PREFIJO_NUMERO_LINEA`): dos copias acabarían
        # divergiendo.
        if lineas and all(self._PREFIJO_NUMERO_LINEA.match(l) for l in lineas):
            return self._PREFIJO_NUMERO_LINEA.sub("", texto)
        return texto

    # Lee en bytes y escribe con el salto y la codificación del propio fichero: si no, un
    # parche cambia los saltos o pierde caracteres Latin-1.

    @staticmethod
    def _salto_dominante(texto: str):
        """El salto de línea que manda en `texto`: "\\r\\n", "\\n", o None si no tiene."""
        crlf = texto.count("\r\n")
        sueltos = texto.count("\n") - crlf
        if not crlf and not sueltos:
            return None
        return "\r\n" if crlf > sueltos else "\n"

    @staticmethod
    def _leer_para_editar(filepath: str) -> tuple:
        """`(texto, codificación)` de un fichero, sin traducir sus saltos ni tirar bytes."""
        with open(filepath, "rb") as f:
            crudo = f.read()
        try:
            return crudo.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            pass
        # UTF-8 con bytes sueltos (una comilla 0x92, p. ej.) se lee con `surrogateescape` si
        # sus caracteres válidos no son menos que esos bytes.
        texto = crudo.decode("utf-8", "surrogateescape")
        sueltos = len(re.findall("[\udc80-\udcff]", texto))
        validos = len(re.findall("[^\x00-\x7f]", texto)) - sueltos
        if validos and validos >= sueltos:
            return texto, "utf-8/surrogateescape"
        try:
            return crudo.decode("cp1252"), "cp1252"
        except UnicodeDecodeError:
            pass
        # Latin-1 lee cualquier byte, y lo que no se toca vuelve a salir igual.
        return crudo.decode("latin-1"), "latin-1"

    @staticmethod
    def _escribir_editado(filepath: str, texto: str, codificacion: str, target: str, modo: str = "wb") -> str:
        """Escribe `texto` tal cual, con sus saltos, en `codificacion`. Devuelve cadena vacía o
        el [ERROR] para el modelo.
        """
        # `utf-8/surrogateescape` codifica en UTF-8 y restaura los bytes sueltos (ver
        # `_leer_para_editar`).
        codificacion, _, errores = codificacion.partition("/")
        try:
            crudo = texto.encode(codificacion, errores or "strict")
        except UnicodeEncodeError as e:
            if codificacion == "utf-8":
                raise
            return (
                f"[ERROR] '{target}' está en {codificacion}, no en UTF-8, y el texto nuevo trae "
                f"caracteres que esa codificación no tiene ({texto[e.start:e.end]!r}). No se tocó nada. "
                f"Si quieres pasarlo a UTF-8, reescríbelo entero con write_file."
            )
        with open(filepath, modo) as f:
            f.write(crudo)
        return ""

    def _aplicar_ediciones(self, content: str, target: str, find_content, replace_content, edits: list = None) -> tuple:
        """Aplica las ediciones sin tocar el disco: devuelve `(nuevo, cuántas, aviso)`.

        Si `aviso` tiene texto no hay nada que escribir. Es la única transformación de texto
        de la edición.
        """
        pares = []
        if edits:
            for i, e in enumerate(edits):
                if not isinstance(e, dict):
                    return None, 0, f"[ERROR] 'edits[{i}]' debe ser un objeto con find_content y replace_content."
                pares.append((e.get("find_content") or "", e.get("replace_content") if e.get("replace_content") is not None else ""))
        if find_content is not None and str(find_content).strip() != "":
            pares.append((find_content, replace_content if replace_content is not None else ""))
        if not pares:
            return None, 0, "[ERROR] Falta 'find_content' (o la lista 'edits')."

        nuevo = content
        hechos, iguales = [], []
        self._ultimo_resumen_de_edicion = ""
        # Busca y pone el texto con el salto de línea del fichero. El modelo escribe `\n`,
        # y en un fichero CRLF eso dejaría líneas LF sueltas.
        salto = self._salto_dominante(content)
        for i, (buscar, reemplazo) in enumerate(pares):
            buscar = self._quitar_numeros_de_linea(str(buscar))
            reemplazo = self._quitar_numeros_de_linea(str(reemplazo))
            if salto:
                buscar = buscar.replace("\r\n", "\n").replace("\n", salto)
                reemplazo = reemplazo.replace("\r\n", "\n").replace("\n", salto)
            if not buscar.strip():
                # Un patrón en blanco o solo de espacios casaría con el primer espacio del fichero
                # y lo borraría sin que nada lo detecte: se rechaza con un [ERROR].
                self._turno_ultimo_fallo_edicion = self._current_turn
                cual = f" (bloque {i + 1} de {len(pares)})" if len(pares) > 1 else ""
                return None, 0, (
                    f"[ERROR] El texto a buscar está en blanco{cual}: no se aplicó nada.\n"
                    f"Lee el rango con read_file(start_line=..., end_line=...) y copia el "
                    f"bloque exacto que quieres cambiar, sin los números de línea."
                )
            matched_content = self._find_resilient_match(nuevo, buscar)
            if matched_content is None:
                self._turno_ultimo_fallo_edicion = self._current_turn
                cual = f" (bloque {i + 1} de {len(pares)}; no se aplicó ninguno)" if len(pares) > 1 else ""
                cita = buscar.strip().splitlines()[0][:160] if buscar.strip() else ""
                return None, 0, (
                    f"[ERROR] No se encontró la coincidencia de 'find_content' en el archivo '{target}'{cual}.\n"
                    f"   Buscabas (primera línea): «{cita}»\n"
                    f"   Lee el rango exacto con read_file(start_line=..., end_line=...) y copia el bloque tal cual "
                    f"(sin los números de línea). Si estás reparando un JSON o una especificación dañada, "
                    f"no apliques parches quirúrgicos: reescribe el archivo completo con 'write_file'."
                )
            if matched_content == reemplazo:
                iguales.append(i + 1)       # lo buscado y lo puesto son lo mismo: no es un cambio
                continue
            nuevo = nuevo.replace(matched_content, reemplazo, 1)
            hechos.append((matched_content, reemplazo))

        if nuevo == content:
            return None, 0, (f"[SIN CAMBIOS] El parche dejó '{target}' idéntico: el texto de reemplazo era igual al "
                             f"buscado. No se escribió nada, y esto no es progreso.")
        self._ultimo_resumen_de_edicion = self._resumen_de_cambios(hechos, iguales, len(pares))
        return nuevo, len(hechos), ""

    @staticmethod
    def _resumen_de_cambios(hechos: list, iguales: list, total: int) -> str:
        """Resume en una línea por bloque lo que cambió de verdad. Los bloques idénticos se
        nombran aparte y no cuentan.
        """
        def corto(t):
            t = " ".join(str(t).split())
            return (t[:70] + "…") if len(t) > 70 else t
        lineas = [f"   · «{corto(a)}» → «{corto(b)}»" for a, b in hechos[:5]]
        if len(hechos) > 5:
            lineas.append(f"   · … y {len(hechos) - 5} cambio(s) más")
        if iguales:
            lineas.append(f"   ⚠️ {len(iguales)} de {total} bloque(s) ponían lo mismo que buscaban "
                          f"(n.º {', '.join(map(str, iguales[:8]))}): no cambian nada y no cuentan.")
        return ("\n" + "\n".join(lineas)) if lineas else ""

    def edit_file_patch(self, target: str, find_content: str, replace_content: str, edits: list = None) -> str:
        """Busca y reemplaza en un archivo existente. Con `edits` (lista de {find_content,
        replace_content}) aplica varias de forma atómica.

        Si un bloque no coincide, no se escribe ninguno.
        """
        if not (target or "").strip():
            return "[ERROR] Falta 'target': indica el archivo a modificar (p. ej. 'styles.css'). No se toco nada."
        if not edits and not (find_content or "").strip():
            return ("[ERROR] 'find_content' esta vacio: pon el texto EXACTO que hay que sustituir "
                    "(o usa `edits` con varios bloques). No se toco nada.")
        try:
            filepath = self._resolve_path(target)
            # Una carpeta no se edita: con `target` vacío resolvería a la raíz del workspace.
            # Devuelve un [ERROR] que pide el archivo concreto.
            if os.path.isdir(filepath):
                return (f"[ERROR] '{target or '(vacio)'}' es una carpeta, no un archivo. "
                        f"Indica el archivo concreto (p. ej. 'styles.css').")
            reservada = self._ruta_reservada(filepath, target)
            if reservada:
                return reservada
            if not os.path.exists(filepath):
                return f"[ERROR] El archivo '{target}' no existe para ser modificado."
            content, codificacion = self._leer_para_editar(filepath)

            nuevo, cuantas, aviso = self._aplicar_ediciones(content, target, find_content, replace_content, edits)
            if aviso:
                return aviso
            aviso = self._escribir_editado(filepath, nuevo, codificacion, target)
            if aviso:
                return aviso
            # Marca el fichero como escrito, para que la próxima lectura no use la caché.
            self._registrar_escritura(filepath)
            cuantos = f" ({cuantas} ediciones)" if cuantas > 1 else ""
            return (f"[SUCCESS] Archivo '{target}' modificado con éxito{cuantos}."
                    + getattr(self, "_ultimo_resumen_de_edicion", "") + self._syntax_gate(target))
        except PermissionError:
            return (
                f"[ERROR] Sin permisos del sistema operativo para modificar '{target}'.\n"
                f"Causas posibles: archivo bloqueado por otra app, directorio requiere Admin, o política de seguridad.\n"
                f"Sugerencia: cierra la app que tenga el archivo abierto o ejecuta Atlas como Administrador."
            )
        except ValueError as e:
            return f"[ERROR] Ruta no permitida: {e}"
        except Exception as e:
            return f"[ERROR] Error modificando archivo: {e}"

    def read_file(self, target: str, start_line: int = None, end_line: int = None) -> str:
        try:
            filepath = self._resolve_path(target, lectura=True)
            if not os.path.exists(filepath):
                return f"[ERROR] El archivo '{target}' no existe."
            try:
                from core.documentos import IMAGENES
                if os.path.splitext(filepath)[1].lower() in IMAGENES:
                    # Una imagen leída como texto daría bytes sin sentido: se devuelve un [ERROR]
                    # que indica cómo abrirla.
                    return (f"[ERROR] '{target}' es una imagen: mírala con comando(nombre=\"abrir_documento\", "
                            f"argumentos='{{\"ruta\": \"{target}\"}}') y la tendrás delante en el turno siguiente.")
            except Exception:
                pass
            
            try:
                stat = os.stat(filepath)
                mtime = stat.st_mtime_ns
                size = stat.st_size
            except Exception:
                mtime = 0
                size = 0
            
            import hashlib
            meta_sig = f"{filepath}:{mtime}:{size}"
            meta_hash = hashlib.sha256(meta_sig.encode("utf-8")).hexdigest()
            
            cache_key = (filepath, start_line, end_line)

            # Invalida la caché de lo escrito hace poco: en FAT32 o NFS mtime y tamaño pueden no
            # cambiar. `_recently_written` no se vacía al leer: `done` lo usa.
            if not hasattr(self, "_leidos_tras_escritura"):
                self._leidos_tras_escritura = set()
            force_refresh = (
                filepath in getattr(self, "_recently_written", set())
                and filepath not in self._leidos_tras_escritura
            )
            self._leidos_tras_escritura.add(filepath)

            # Si no cambió y se leyó hace poco, devuelve un aviso en vez del contenido. No aplica
            # tras un parche fallido, ni con lecturas de 8 turnos o más.
            if not force_refresh and cache_key in self.read_cache:
                cached = self.read_cache[cache_key]
                turnos_desde = self._current_turn - int(cached.get("turn") or 0)
                recuperando = getattr(self, "_turno_ultimo_fallo_edicion", -10) >= self._current_turn - 1
                if cached["meta_hash"] == meta_hash and turnos_desde < 8 and not recuperando:
                    range_str = f"Líneas {start_line or 1} a {end_line or 'fin'}" if (start_line or end_line) else "Completo"
                    return (
                        f"[AVISO DE MEMORIA]: El archivo '{target}' ({range_str}) no ha sido modificado y ya fue leído en el Turno {cached['turn']}. "
                        "Para optimizar la ventana de contexto y tokens, se omite el reenvío de su contenido. "
                        "Recuerda que ya tienes esta información exacta arriba en tu historial. "
                        "Si de verdad necesitas volver a verlo (por ejemplo, para copiar un bloque exacto), "
                        "pide un rango concreto con start_line y end_line."
                    )

            # Los documentos de ofimática son zip o binarios: se devuelve su texto, y se indica
            # cómo abrirlos para editarlos sin perder el diseño.
            from core.documentos import CON_LIBRERIA as _OFIMATICA
            if os.path.splitext(filepath)[1].lower() in _OFIMATICA:
                from core.documentos import leer as _leer_documento, nombre_del_tipo as _tipo_de
                como_abrirlo = (f"Para editarlo SIN PERDER SU DISEÑO, o para ver sus páginas, usa "
                                f"comando(nombre=\"abrir_documento\", argumentos='{{\"ruta\": \"{target}\"}}')")
                # Convertir aquí un documento grande bloquearía el bucle del agente: los grandes
                # van por `abrir_documento`.
                if size > 2 * 1024 * 1024:
                    return (f"[`{target}` es un {_tipo_de(filepath)} de {size // (1024 * 1024)} MB, no un fichero "
                            f"de texto, y no se convierte aquí. {como_abrirlo}; su .md, si lo trajo el usuario, "
                            f"se lee con read_file.]")
                doc = _leer_documento(filepath)
                if not doc.get("texto"):
                    return f"[`{target}` es un {doc['tipo']} y no se pudo leer: {doc.get('problema')}. {como_abrirlo}.]"
                lineas_doc = doc["texto"].splitlines()
                desde = max(1, int(start_line or 1))
                hasta = min(len(lineas_doc), int(end_line or (desde + 799)))
                # La lectura se cachea: una segunda no vuelve a convertir el documento.
                self.read_cache[cache_key] = {"meta_hash": meta_hash, "turn": self._current_turn}
                return (f"[`{target}` es un {doc['tipo']}, no un fichero de texto: va su contenido en texto, "
                        f"líneas {desde}-{hasta} de {len(lineas_doc)} (pide más con start_line/end_line). "
                        f"{como_abrirlo}.]\n\n"
                        + "\n".join(f"{i:>5}\t{lineas_doc[i - 1]}" for i in range(desde, hasta + 1)))

            # Lectura física del archivo. Sin rango, tope de 8 MB: un fichero mayor no se carga
            # entero en memoria.
            if size > 8 * 1024 * 1024 and not (start_line or end_line):
                return (
                    f"[ERROR] '{target}' pesa {size // (1024 * 1024)} MB. No se lee entero: pide un rango con "
                    f"start_line y end_line, o búscalo con grep."
                )
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()

            # Numeración al estilo `cat -n`. La barra separa el número del contenido:
            # `edit_file_patch` la descarta si llega copiada en `find_content`.
            ancho = max(4, len(str(len(lines))))

            def _numerar(subset, desde):
                return "".join(
                    f"{desde + i:>{ancho}}| {l if l.endswith(chr(10)) else l + chr(10)}"
                    for i, l in enumerate(subset)
                )

            nota_numeros = "(los números y la barra `|` son referencia, no forman parte del archivo)"

            if start_line is not None or end_line is not None:
                start = (start_line - 1) if start_line else 0
                end = end_line if end_line else len(lines)
                subset = lines[start:end]
                formatted = _numerar(subset, start + 1)
                result = f"--- Contenido de '{target}' (Líneas {start_line or 1} a {min(end, len(lines))} de {len(lines)}) {nota_numeros} ---\n{formatted}"
                if min(end, len(lines)) < len(lines):
                    # El aviso de lectura incompleta y la nota de origen los genera solo
                    # `cola_de_lectura_parcial` (os_agent/session.py).
                    result += cola_de_lectura_parcial(
                        getattr(self, "mission_anchor", None), target,
                        min(end, len(lines)), len(lines))
            else:
                # Sin número fijo de arranque: si el compactador falla, se usa la ventana
                # declarada del modelo (core/models.py).
                try:
                    context_limit = self.compactor.get_model_limit(self.api.model)
                except Exception:
                    from core.models import get_model_context_window
                    context_limit = get_model_context_window(self.api.model)
                
                dynamic_limit = max(80, min(1000, int(context_limit / 250)))
                
                if len(lines) > dynamic_limit:
                    subset = lines[:dynamic_limit]
                    formatted = _numerar(subset, 1)
                    warning_msg = (
                        f"\n\n🚨 [AVISO DE OPTIMIZACIÓN]: El archivo '{target}' es grande ({len(lines)} líneas). "
                        f"Para proteger tu memoria de contexto bajo el modelo '{self.api.model}' (contexto: {context_limit:,} tokens), "
                        f"se ha recortado y mostrado únicamente el rango de las primeras {dynamic_limit} líneas. "
                        "Si requieres analizar o modificar secciones posteriores, utiliza de forma quirúrgica "
                        "los parámetros 'start_line' y 'end_line'."
                    )
                    result = f"--- Contenido de '{target}' (Líneas 1 a {dynamic_limit} de {len(lines)}) {nota_numeros} ---\n{formatted}{warning_msg}"
                else:
                    result = f"--- Contenido de '{target}' ({len(lines)} líneas) {nota_numeros} ---\n" + _numerar(lines, 1)
            
            self.read_cache[cache_key] = {
                "meta_hash": meta_hash,
                "turn": self._current_turn
            }
            
            return result
            
        except Exception as e:
            return f"[ERROR] Error leyendo archivo: {e}"

    def move_file(self, source: str, destination: str) -> str:
        """Mueve o renombra un archivo o carpeta dentro del workspace, con los permisos de
        `write_file`. Origen y destino pasan por `_resolve_path`.
        """
        try:
            origen = self._resolve_path(source)
            destino = self._resolve_path(destination)
            # Mover es escribir: origen y destino pasan por el guardián de `write_file`.
            # Una ruta reservada no sale de `missions/` renombrándola.
            reservada = self._ruta_reservada(origen, source) or self._ruta_reservada(destino, destination)
            if reservada:
                return reservada
            if not os.path.exists(origen):
                return f"[ERROR] '{source}' no existe."
            # El origen usa la guarda de `delete_file`; con manifiesto no se aplica.
            # El destino ya lo confina `_resolve_path`.
            ajeno = "" if self.manifiesto is not None else self._fuera_del_proyecto_en_curso(origen, source, "move_file")
            if ajeno:
                return ajeno
            if os.path.exists(destino):
                return f"[ERROR] '{destination}' ya existe. Bórralo antes o elige otro nombre."
            os.makedirs(os.path.dirname(destino) or ".", exist_ok=True)
            import shutil as _shutil
            _shutil.move(origen, destino)
            self._ancla_sin(source, destination, destino)
            rw = getattr(self, "_recently_written", set())
            if origen in rw:
                rw.discard(origen)
                rw.add(destino)
            return f"[SUCCESS] '{source}' movido a '{destination}'."
        except ValueError as e:
            return f"[ERROR] Ruta no permitida: {e}"
        except Exception as e:
            return f"[ERROR] No se pudo mover '{source}': {e}"

    def _carpeta_del_proyecto_en_curso(self) -> str:
        """Devuelve la carpeta de la misión en curso, o cadena vacía si aún no tiene.

        No es `workspace_dir`, que cambia con los `cd`. Es la carpeta de primer nivel bajo la
        raíz común.
        """
        base = os.path.abspath(self.workspace_dir) if self.workspace_dir else ""
        if not base or self._es_raiz_comun(base):
            return ""
        raiz_comun = os.path.abspath(os.path.join(self.project_root, "workspace"))
        try:
            if os.path.commonpath([base, raiz_comun]) == raiz_comun:
                primero = os.path.relpath(base, raiz_comun).split(os.sep)[0]
                return os.path.abspath(os.path.join(raiz_comun, primero))
        except ValueError:
            pass
        # Si el workspace está fuera del árbol común, lo eligió el usuario desde el panel
        # y la carpeta entera es el proyecto.
        return base

    def _fuera_del_proyecto_en_curso(self, ruta: str, target: str,
                                     herramienta: str = "delete_file") -> str:
        """Motivo por el que `ruta` no es de esta misión, o cadena vacía.

        `workspace/` no basta: es compartida, y `archivos/` es del usuario.
        Vale la carpeta del proyecto y lo que la misión escribió sin carpeta propia.
        """
        abs_ruta = os.path.abspath(ruta)
        proyecto = self._carpeta_del_proyecto_en_curso()
        if proyecto:
            try:
                if os.path.commonpath([abs_ruta, proyecto]) == proyecto:
                    return ""
            except ValueError:
                # Rutas en unidades distintas no pueden colgar del proyecto.
                pass
        if abs_ruta in (getattr(self, "_recently_written", set()) or set()):
            return ""
        # `move_file` no borra, pero el origen deja de estar donde estaba: comparte la guarda
        # y solo cambia el verbo del mensaje.
        verbo = "moverlo" if herramienta == "move_file" else "borrarlo"
        return (
            f"[FUERA DE TU PROYECTO] '{target}' no está en la carpeta de esta misión ni "
            f"lo has escrito tú: puede ser el trabajo de otra misión o un archivo del "
            f"usuario, y {verbo} no tiene vuelta atrás." + "\n" +
            f"👉 `{herramienta}` trabaja sobre lo que estás construyendo. Si de verdad hay "
            f"que tocar algo de fuera, hazlo con `execute_command`: eso lo autoriza el usuario."
        )

    def delete_file(self, target: str) -> str:
        """Borra un archivo, o una carpeta vacía o de proyecto, dentro del workspace. Nunca
        borra el workspace entero.

        Antes aplica la ruta reservada (`missions/`) y la guarda de carpeta ajena.
        """
        try:
            ruta = self._resolve_path(target)
            base = os.path.abspath(self.workspace_dir) if self.workspace_dir else ""
            if not os.path.exists(ruta):
                return f"[ERROR] '{target}' no existe."
            if os.path.abspath(ruta) == base or os.path.abspath(ruta) == os.path.abspath(os.path.join(self.project_root, "workspace")):
                return "[ERROR] No se borra el workspace entero."
            # Mismas guardas que la escritura, en el mismo orden: primero las rutas reservadas
            # (plan maestro, `missions/`) y después lo que sea de otra misión.
            reservada = self._ruta_reservada(ruta, target)
            if reservada:
                return reservada
            # Con manifiesto, el agente ya pidió permiso al usuario para el borrado
            # (ver `_assess_permission_request`), así que no se aplica la guarda de proyecto.
            ajeno = "" if self.manifiesto is not None else self._fuera_del_proyecto_en_curso(ruta, target)
            if ajeno:
                return ajeno
            import shutil as _shutil
            if os.path.isdir(ruta):
                cuantos = sum(len(f) for _, _, f in os.walk(ruta))
                if cuantos > 500:
                    return (f"[ERROR] '{target}' contiene {cuantos} archivos. Por seguridad, una carpeta tan "
                            f"grande se borra con execute_command (pedirá permiso) y no con delete_file.")
                _shutil.rmtree(ruta)
                tipo = f"carpeta ({cuantos} archivos)"
            else:
                os.remove(ruta)
                tipo = "archivo"
            self._ancla_sin(target)
            getattr(self, "_recently_written", set()).discard(ruta)
            return f"[SUCCESS] {tipo.capitalize()} '{target}' borrado."
        except ValueError as e:
            return f"[ERROR] Ruta no permitida: {e}"
        except Exception as e:
            return f"[ERROR] No se pudo borrar '{target}': {e}"

    def list_directory(self, target: str = "") -> str:
        try:
            path = self._resolve_path(target, lectura=True) if target else self.workspace_dir

            # `workspace/` es la raíz compartida: sin manifiesto, la búsqueda ahí solo cuenta
            # proyectos, sin enumerarlos, para no volcar ajenos en el contexto.
            if self._es_raiz_comun(path) and self.manifiesto is None:
                try:
                    cuantos = sum(1 for e in os.scandir(path) if e.is_dir(follow_symlinks=False))
                except OSError:
                    cuantos = 0
                return (
                    f"(Raíz común del workspace: {cuantos} carpeta(s) de otras misiones, "
                    "que no son asunto de esta.)\n"
                    "👉 No necesitas mirar aquí. Llama a `create_workspace` con el nombre de "
                    "TU proyecto: te dirá si la creó o si ya existía, y pasarás a trabajar "
                    "dentro. A partir de ahí este listado te mostrará tus propios archivos."
                )
            if not os.path.exists(path):
                if os.path.abspath(path) == os.path.abspath(self.workspace_dir):
                    return "(Directorio vacío)"
                hint = f"\n💡 PISTA: Tu directorio activo es '{self.workspace_dir}'. Crea y gestiona tus archivos directamente en la raíz del espacio de trabajo sin anteponer subcarpetas inexistentes."
                return f"[ERROR] El directorio '{target}' no existe.{hint}"
            if os.path.isfile(path):
                logger.info(f"Redirigiendo automáticamente list_directory a read_file para '{target}'")
                return f"[AVISO] '{target}' es un archivo, no un directorio. Redirigiendo automáticamente a 'read_file':\n\n" + self.read_file(target)
            
            items = []
            for entry in os.scandir(path):
                # Sin seguir symlinks: un enlace roto o denegado no tumba el listado.
                try:
                    if entry.is_dir(follow_symlinks=False):
                        items.append(f"[DIR]  {entry.name} ({_cuantos_dentro(entry.path)})")
                    else:
                        items.append(f"[FILE] {entry.name} ({_medida_de_archivo(entry)})")
                except Exception:
                    pass

            if items:
                return "\n".join(sorted(items)) + "\n\n" + PISTA_LECTURA_AGRUPADA
            
            # Workspace vacío: orientar al agente sobre cómo proceder
            is_workspace_root = (not target or target.strip() in (".", ""))
            if is_workspace_root and self.manifiesto is None:
                return (
                    "(Directorio de trabajo vacío — Aún no se han creado archivos en el proyecto.)\n"
                    "NOTA PARA EL AGENTE: Si ya tienes un Plan Maestro en tus instrucciones del sistema (sección "
                    "'🗺️ PLAN MAESTRO ESTRATÉGICO'), comienza directamente a implementar los pasos SIN buscar "
                    "el plan en disco. El workspace estará vacío hasta que empieces a crear archivos."
                )
            return "(Directorio vacío)"
        except ValueError as e:
            return f"[ERROR] Ruta no permitida para listar: {e}"
        except Exception as e:
            return f"[ERROR] Error listando directorio: {e}"

    def grep(self, pattern: str, path: str = None, include: str = None) -> str:
        import fnmatch
        try:
            search_path = self._resolve_path(path, lectura=True) if path else self.workspace_dir
            donde = path or search_path
            if not os.path.exists(search_path):
                # Ruta inexistente: error y no «sin coincidencias».
                # Así el agente distingue un texto ausente de una búsqueda que no se hizo.
                return f"[ERROR] No se pudo buscar: la ruta '{donde}' no existe."
            
            try:
                regex = re.compile(pattern, re.IGNORECASE)
            except re.error as e:
                return f"[ERROR] Expresión regular inválida '{pattern}': {e}. Si deseabas buscar texto plano sin sintaxis especial, asegúrate de escapar los caracteres o remover operadores regex."
                
            matches = []
            max_matches = 100
            # Cuenta los ficheros leídos y los descartados por `include`, para poder informar
            # dónde se buscó cuando no hay coincidencias.
            revisados = 0
            descartados = 0
            
            # Si la ruta es un fichero, se busca en ese fichero: `os.walk` sobre un fichero
            # devuelve una secuencia vacía sin error.
            if os.path.isfile(search_path):
                raiz, uno = os.path.split(search_path)
                paseo = [(raiz, [], [uno])]
            else:
                paseo = os.walk(search_path)

            for root, dirs, files in paseo:
                dirs[:] = [d for d in dirs if d not in [".git", "__pycache__", "venv", ".venv", "node_modules", "atlas_cache", "downloads"]]
                for file in files:
                    if include and not fnmatch.fnmatch(file, include):
                        descartados += 1
                        continue
                    filepath = os.path.join(root, file)
                    
                    ext = os.path.splitext(file)[1].lower()
                    BINARY_EXTENSIONS = {
                        '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.ico', '.pdf', '.zip', '.tar', '.gz', 
                        '.rar', '.7z', '.exe', '.dll', '.so', '.dylib', '.pyc', '.class', '.jar', '.db', 
                        '.sqlite', '.bin', '.mp3', '.mp4', '.avi', '.mov', '.wav', '.woff', '.woff2', '.ttf', '.eot'
                    }
                    if ext in BINARY_EXTENSIONS:
                        continue
                        
                    try:
                        with open(filepath, "rb") as f_check:
                            if b'\0' in f_check.read(1024):
                                continue
                    except Exception:
                        pass
                        
                    try:
                        revisados += 1
                        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                            for idx, line in enumerate(f, 1):
                                if regex.search(line):
                                    rel_path = os.path.relpath(filepath, self.workspace_dir)
                                    matches.append(f"{rel_path}:{idx}: {line.strip()}")
                                    if len(matches) >= max_matches:
                                        break
                    except Exception:
                        pass
                    if len(matches) >= max_matches:
                        break
                if len(matches) >= max_matches:
                    break
                    
            if not matches:
                # Sin coincidencias, la respuesta dice dónde se buscó, para distinguir un texto
                # ausente de una búsqueda mal dirigida.
                filtro = f", solo en ficheros '{include}'" if include else ""
                if descartados:
                    filtro += f" ({descartados} apartados por ese filtro)"
                return (f"No se encontraron coincidencias para el patrón: '{pattern}' "
                        f"— se leyeron {revisados} ficheros bajo '{donde}'{filtro}.")
            return "\n".join(matches)
        except ValueError as e:
            return f"[ERROR] Ruta no permitida para grep: {e}"
        except Exception as e:
            return f"[ERROR] Error en búsqueda grep: {e}"

    def glob_search(self, pattern: str, path: str = None) -> str:
        import glob
        try:
            base_path = self._resolve_path(path, lectura=True) if path else self.workspace_dir
            search_pattern = os.path.join(base_path, pattern)
            results = glob.glob(search_pattern, recursive=True)
            
            root_dir = os.path.abspath(os.getcwd())
            workspace_root = os.path.abspath(os.path.join(root_dir, "workspace"))
            missions_root = os.path.abspath(os.path.join(root_dir, "missions"))
            current_workspace = os.path.abspath(self.workspace_dir)
            
            def is_safe_path(p):
                ap = os.path.abspath(p)
                if self.manifiesto is not None:
                    # El agente lee todo el equipo: solo se filtran los secretos.
                    return not self._no_se_lee(ap)
                for root in [workspace_root, missions_root, current_workspace]:
                    try:
                        rel = os.path.relpath(ap, root)
                        if not (rel == ".." or rel.startswith("../") or rel.startswith("..\\")):
                            return True
                    except ValueError:
                        pass
                return False

            rel_results = []
            for r in results:
                if not is_safe_path(r):
                    continue
                rel = os.path.relpath(r, self.workspace_dir)
                if self.manifiesto is not None and rel.startswith(".."):
                    # Fuera de la carpeta de trabajo se muestra la ruta absoluta; una ruta relativa
                    # con `../` no se entiende.
                    rel = os.path.abspath(r)
                status = "[DIR]" if os.path.isdir(r) else "[FILE]"
                rel_results.append(f"{status} {rel}")
                
            # Limita el número de resultados del glob para no desbordar el contexto.
            max_results = 150
            if len(rel_results) > max_results:
                truncated_count = len(rel_results) - max_results
                rel_results = rel_results[:max_results]
                rel_results.append(f"\n⚠️ (Búsqueda truncada: {truncated_count} coincidencias adicionales omitidas para proteger el contexto)")
                
            return "\n".join(rel_results) if rel_results else "No se encontraron archivos coincidentes."
        except ValueError as e:
            return f"[ERROR] Ruta no permitida para glob: {e}"
        except Exception as e:
            return f"[ERROR] Error en búsqueda glob: {e}"

    def webfetch(self, url: str, format: str = "markdown", timeout: int = 30) -> str:
        # Solo http:// y https://: urllib abriría también file://, que saltaría el control de
        # rutas de read_file. El esquema se compara en minúsculas.
        url = str(url or "").strip()
        if "://" not in url:
            url = "http://" + url
        try:
            esquema = urllib.parse.urlparse(url).scheme.lower()
        except ValueError:
            # urlparse lanza ValueError con URLs malformadas (`http://[::1`).
            # Se devuelve el error normal en vez de fallar la herramienta.
            esquema = ""
        if esquema not in ("http", "https"):
            return (f"[ERROR] webfetch solo descarga direcciones http:// o https:// (llegó «{url[:120]}»). "
                    f"Para leer un fichero usa read_file.")
        # El timeout puede llegar como texto: se convierte a número y se acota entre 1 y 120 s.
        try:
            timeout = min(max(float(timeout), 1.0), 120.0)
        except (TypeError, ValueError):
            timeout = 30
        try:
            import ssl
            # Desactiva la verificación de certificados SSL/TLS (hosts de desarrollo, certificados
            # incompletos).
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
            }
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as response:
                crudo = response.read()
                tipo_web = str(getattr(response, "headers", {}).get("Content-Type", "") or "")
            if crudo[:5] == b"%PDF-" or "application/pdf" in tipo_web.lower():
                return _texto_de_pdf_descargado(crudo, url)
            html = crudo.decode('utf-8', errors='ignore')
            if format == "html":
                return html
            text = re.sub(r'<script.*?>.*?</script>', '', html, flags=re.DOTALL)
            text = re.sub(r'<style.*?>.*?</style>', '', text, flags=re.DOTALL)
            text = re.sub(r'<[^>]*>', ' ', text)
            text = re.sub(r'\s+', ' ', text).strip()
            if _pagina_sin_contenido(text):
                return (f"[ERROR] {url} abre, pero no trae contenido (dice: «{text[:120]}»). No sirve como fuente: "
                        "busca otra, y si no la hay dilo en vez de citarla.")
            return text[:8000]
        except Exception as e:
            return f"[ERROR] Error descargando URL {url}: {e}"

    async def websearch(self, query: str) -> str:
        """Busca en la web: primero con el motor propio de Atlas y, si falla, con DuckDuckGo.

        Es asíncrona: sin `await` devuelve una corrutina, no un str.
        """
        try:
            from browser.search.server import web_search
            res = await web_search(query)
            if res and isinstance(res, str) and len(res.strip()) > 30 and not res.startswith("[ERROR]"):
                return res[:4000]
        except Exception as e:
            print(f"  [!] el buscador de Atlas falló ({type(e).__name__}: {e}); "
                  f"se prueba con el respaldo.")

        # El respaldo se ejecuta en un hilo: urlopen es síncrono.
        # Bloquearía el event loop compartido.
        return await asyncio.to_thread(self._buscar_de_respaldo, query)

    def _buscar_de_respaldo(self, query: str) -> str:
        """Busca en DuckDuckGo (scraping del HTML). Solo se usa si el motor propio no pudo."""
        try:
            # `urllib.parse` se importa al inicio del fichero: un import dentro de la función
            # haría local `urllib` en toda ella.
            url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(query)}"
            # Cabeceras de un navegador real, para reducir los bloqueos anti-bot.
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
                'Accept-Language': 'es-ES,es;q=0.8,en-US;q=0.5,en;q=0.3'
            }
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as response:
                html = response.read().decode('utf-8', errors='ignore')
            
            if any(term in html.lower() for term in ["ddg-lna", "captcha", "robot", "forbidden", "access denied", "security check"]):
                return f"[ERROR] La búsqueda de '{query}' fue bloqueada por el sistema anti-bots de DuckDuckGo. Por favor, intenta de nuevo más tarde o usa otra consulta."

            has_results = ("class=\"result__snippet\"" in html or "class=\"result__url\"" in html or "class=\"result__snippet" in html)
            if not has_results:
                if "no results" in html.lower() or "no se encontraron resultados" in html.lower():
                    return f"No se encontraron resultados para la búsqueda: '{query}'"
                return f"[ERROR] No se pudo extraer resultados de la página de DuckDuckGo (posible bloqueo silencioso o cambio de estructura HTML)."

            text = re.sub(r'<[^>]*>', ' ', html)
            text = re.sub(r'\s+', ' ', text).strip()
            return text[:4000]
        except Exception as e:
            return f"[ERROR] Error buscando '{query}': {e}"

    async def ask_question(self, text: str, opciones=None) -> str:
        gui = self._gui_real()
        # `opciones` llegan por `_opciones_de_la_pregunta`, fijado antes de despachar la
        # herramienta. Se borran aquí, antes de esperar la respuesta.
        if opciones is None:
            opciones = getattr(self, "_opciones_de_la_pregunta", None)
        self._opciones_de_la_pregunta = None
        opciones = _opciones_validas(opciones)
        # Las opciones van numeradas debajo de la pregunta: así salen por WhatsApp,
        # en consola y en el buzón.
        pregunta = text
        if opciones:
            pregunta = f"{text}\n" + "\n".join(f"{i}. {o}" for i, o in enumerate(opciones, 1))

        # Sin interfaz no hay nadie que responda: el agente decide y sigue sin bloquear la misión.
        if self.headless:
            # A la consola el texto va escapado: lo escribe el modelo y un `[/x]` rompería el
            # pintado. A la GUI va sin escapar (`append_chat_signal`).
            console.print(f"\n[bold magenta]Atlas:[/bold magenta] {escape(pregunta)}")
            console.print("[bold yellow]⏸️ [Desatendido] Sin interfaz: el agente decidirá por su cuenta.[/bold yellow]")
            return self.review_queue.assume(self._current_turn, pregunta)

        console.print(f"\n[bold magenta]Atlas:[/bold magenta] {escape(pregunta)}")
        bloque = ""
        if gui:
            gui.append_chat_signal.emit("assistant", pregunta)
            bloque = self._botones_en_el_panel(gui, [(o, o) for o in opciones])
            gui.set_state_signal.emit("speaking")
        # La pregunta también se avisa por WhatsApp, como el permiso, para que quien encargó la
        # misión se entere.
        self._avisar_por_whatsapp(gui, pregunta)

        if gui:
            js_speak = f"""
            {{
                let u = new SpeechSynthesisUtterance({repr(text)});
                u.lang = "es-ES";
                u.rate = 1.05;
                window.speechSynthesis.speak(u);
            }}
            """
            gui.run_js_signal.emit(js_speak)
            
        try:
            if self._buzon is not None:
                # La respuesta llega por el buzón: `gui.input_queue` la lee el bucle
                # conversacional. Cualquier texto vale; la pregunta es abierta.
                if gui:
                    gui.set_state_signal.emit("idle")
                try:
                    user_resp = await asyncio.wait_for(
                        self._buzon.preguntar_al_usuario(pregunta), timeout=300.0)
                except asyncio.TimeoutError:
                    self._cerrar_botones_del_panel(gui, bloque, [(o, o) for o in opciones])
                    # Sin respuesta, se le indica al agente que decida y deje constancia de lo que
                    # supuso. Si no, vuelve a preguntar.
                    if self._sin_supervision:
                        console.print(
                            "[bold yellow]⏸️ [Desatendido] Nadie respondió: el agente decidirá por su "
                            "cuenta y lo anotará para tu revisión.[/bold yellow]"
                        )
                        return self.review_queue.assume(self._current_turn, pregunta)
                    timeout_msg = "Tiempo de espera agotado (5 min sin respuesta). Continuando sin entrada del usuario."
                    console.print(f"[bold yellow]⏰ [ask_question] {timeout_msg}[/bold yellow]")
                    if gui:
                        gui.append_chat_signal.emit("assistant", timeout_msg)
                    return f"[TIMEOUT] {timeout_msg}"
            else:
                user_resp = await asyncio.to_thread(input, "Tú > ")
            self._cerrar_botones_del_panel(gui, bloque, [(o, o) for o in opciones])
            # Tras una respuesta, lo que se negó antes puede cambiar, así que el anti-bucle
            # deja de cerrar esa repetición (ver `_situacion_de_permisos`).
            self._preguntas_respondidas = getattr(self, "_preguntas_respondidas", 0) + 1
            numero = _numero_elegido(_palabras_de_la_respuesta(str(user_resp))[0]) if opciones else ""
            if numero and 1 <= int(numero) <= len(opciones):
                return f"Respuesta del usuario: opción {numero}, «{opciones[int(numero) - 1]}»"
            return f"Respuesta del usuario: {user_resp}"
        except (KeyboardInterrupt, EOFError):
            return "[ERROR] El usuario interrumpió la respuesta."

    async def ask_user_permission(self, action_desc: str) -> str:
        gui = self._gui_real()

        # Sin interfaz no se pregunta: la acción se aparca de inmediato en vez de esperar una
        # respuesta por stdin.
        if self.headless:
            # `action_desc` lleva el comando del modelo: se escapa para la consola (un `[/x]`
            # rompería el pintado).
            console.print(
                f"[bold yellow]⏸️ [Desatendido] Requiere autorización y no hay interfaz: "
                f"queda aparcado.[/bold yellow]\n[dim]{escape(action_desc)}[/dim]"
            )
            return "park"

        aviso = self._aviso_de_permiso(action_desc)
        voice_prompt = aviso["texto"]

        # A la consola va escapado (lleva el comando del modelo); a la GUI, a WhatsApp y a la voz,
        # tal cual.
        console.print(f"\n[bold magenta]Atlas:[/bold magenta] {escape(voice_prompt)}")
        bloque = ""
        if gui:
            gui.append_chat_signal.emit("assistant", voice_prompt)
            bloque = self._botones_en_el_panel(gui, aviso["botones"])
            gui.set_state_signal.emit("speaking")

        # Notificar también por WhatsApp para que el usuario pueda autorizar
        # desde su móvil (ver `_avisar_por_whatsapp`).
        self._avisar_por_whatsapp(gui, voice_prompt)

        if gui:
            js_speak = f"""
            {{
                let u = new SpeechSynthesisUtterance({repr(aviso["voz"])});
                u.lang = "es-ES";
                u.rate = 1.05;
                window.speechSynthesis.speak(u);
            }}
            """
            gui.run_js_signal.emit(js_speak)
            
        # Lanza SAPI offline en paralelo como respaldo.
        try:
            import win32com.client
            import threading
            import pythoncom
            def run_sapi():
                try:
                    pythoncom.CoInitialize()
                    voice = win32com.client.Dispatch("SAPI.SpVoice")
                    voice.Speak(aviso["voz"])
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
            threading.Thread(target=run_sapi, daemon=True).start()
        except Exception:
            pass
            
        # Esperar respuesta de chat
        try:
            # La respuesta se lee del buzón, no de `gui.input_queue`: el bucle conversacional
            # también lee esa cola y podía quedarse el mensaje.
            if self._buzon is not None:
                # Si lo escrito no suena a permiso, el bucle conversacional lo manda a la
                # conversación.
                if gui:
                    gui.set_state_signal.emit("idle")
                # Con `asyncio.wait` (no `wait_for`) la pregunta sigue en el buzón.
                # El `finally` la retira si la misión se corta.
                plazo = float(getattr(self, "_PLAZO_DEL_PERMISO", 300.0))
                a_mitad = min(float(getattr(self, "_RECORDATORIO_DEL_PERMISO", plazo / 2)), plazo)
                # Sin respuesta a un permiso anterior y sin señales del usuario desde entonces,
                # no se repite el recordatorio.
                recordar = not self._sigue_sin_contestar()
                espera = asyncio.ensure_future(
                    self._buzon.preguntar_al_usuario(voice_prompt, sirve=_suena_a_permiso))
                resp = None
                try:
                    hecho, _ = await asyncio.wait({espera}, timeout=a_mitad)
                    if not hecho and recordar:
                        self._recordar_permiso(gui, aviso, plazo - a_mitad)
                    if not hecho:
                        hecho, _ = await asyncio.wait({espera}, timeout=max(plazo - a_mitad, 0.0))
                    if hecho:
                        resp = espera.result()
                except asyncio.TimeoutError:
                    # Si el buzón se rinde por su cuenta, cuenta como silencio.
                    resp = None
                finally:
                    if not espera.done():
                        espera.cancel()
                self._cerrar_botones_del_panel(gui, bloque, aviso["botones"])
                if resp is None:
                    # Desatendido: el silencio no es un no; la acción se aparca y la misión sigue.
                    # No se registra: al pasar a manual, se vuelve a preguntar.
                    if self._sin_supervision:
                        console.print(
                            "[bold yellow]⏸️ [Desatendido] Sin respuesta en 5 min: la acción queda "
                            "aparcada para tu revisión y la misión continúa.[/bold yellow]"
                        )
                        return "park"
                    # El silencio no es un no: una racha de denegaciones empujaría a `question`.
                    # La acción se aparca y puede repetirse si el usuario la autoriza.
                    self._calla_desde = self._senales_del_usuario()
                    console.print(
                        f"[bold yellow]⏸️ [ask_user_permission] Sin respuesta en {plazo / 60:g} min: la acción "
                        f"queda aparcada para tu revisión y la misión sigue con lo demás.[/bold yellow]"
                    )
                    if gui:
                        gui.append_chat_signal.emit(
                            "assistant", "⏸️ Sin respuesta: la dejo pendiente para tu revisión y sigo con lo demás.")
                    return "park"
            else:
                resp = await asyncio.to_thread(input, "Tú > ")

            # Cualquier respuesta es el usuario de vuelta (ver `_sigue_sin_contestar`).
            self._permisos_contestados = getattr(self, "_permisos_contestados", 0) + 1
            veredicto = _leer_respuesta_de_permiso(resp)

            def _contestar(confirm_msg: str) -> None:
                console.print(f"[bold magenta]Atlas:[/bold magenta] {escape(confirm_msg)}\n")
                if gui:
                    gui.append_chat_signal.emit("assistant", confirm_msg)
                    gui.run_js_signal.emit(f'{{ let u = new SpeechSynthesisUtterance({repr(confirm_msg)}); u.lang = "es-ES"; window.speechSynthesis.speak(u); }}')
                    gui.set_state_signal.emit("speaking")

            if veredicto in ("auto", "proyecto"):
                # «siempre» autoriza el prefijo del aviso o el escrito por el usuario, si lo cubre.
                # Las acciones críticas solo valen esta vez.
                alcance = aviso["alcance"]
                if alcance and aviso["comando"]:
                    alcance = prefijo_dicho(_resto_tras_siempre(resp), aviso["comando"]) or alcance
                if not alcance:
                    _contestar("Autorizado solo esta vez: " + (
                        "lo crítico no se deja autorizado para siempre." if aviso["critico"]
                        else "esta acción no se puede dejar autorizada para siempre."))
                    return "auto"
                en_curso = getattr(self, "_permiso_en_curso", None)
                if isinstance(en_curso, dict):
                    en_curso["alcance"] = alcance
                etiqueta = etiqueta_de_alcance(alcance)
                if veredicto == "proyecto" and aviso["proyecto"]:
                    _contestar(f"Entendido: «{etiqueta}» queda autorizado en este proyecto; lo guardo en sus "
                               f"reglas. Lo crítico te lo seguiré preguntando.")
                    return "proyecto"
                donde = "durante esta misión"
                if veredicto == "proyecto":
                    donde += " (todavía no hay carpeta de proyecto donde guardarlo)"
                _contestar(f"Entendido: «{etiqueta}» queda autorizado {donde}. Lo crítico te lo seguiré preguntando.")
                return "auto"

            if veredicto == "deny":
                _contestar("De acuerdo, he cancelado la acción y reportado el bloqueo.")
                return "deny"

            if veredicto == "allow":
                _contestar("¡Acción autorizada! Procediendo de inmediato...")
                return "allow"

            _contestar("Denegado. No detecté una confirmación clara de tu parte.")
            return "deny"
        except (KeyboardInterrupt, EOFError):
            return "deny"

    # Plazos de espera y de recordatorio de un permiso. Son atributos de clase para
    # poder acortarlos en las pruebas.
    _PLAZO_DEL_PERMISO = 300.0
    _RECORDATORIO_DEL_PERMISO = 150.0

    def _aviso_de_permiso(self, action_desc: str) -> dict:
        """Construye el aviso de un permiso: `texto` (chat, consola, WhatsApp, buzón),
        `voz`, `botones` del panel y los datos para leer la respuesta.

        Sin esos datos, deduce lo posible de `action_desc`.
        """
        partes = _partes_de_la_descripcion(action_desc)
        en_curso = getattr(self, "_permiso_en_curso", None)
        en_curso = en_curso if isinstance(en_curso, dict) else {}
        comando = partes["comando"]
        critico = bool(en_curso.get("critico", partes["critico"]))
        if not en_curso and comando and command_verb_class(comando) == "system":
            critico = True
        if "alcance" in en_curso:
            alcance = en_curso.get("alcance") or ""
        else:
            alcance = prefijo_de_comando(comando) if comando else ""
        if critico:
            alcance = ""
        # El motivo: el que dio el modelo en la llamada (el `description` de
        # `execute_command`) y, si no dio ninguno, el encargo.
        motivo = " ".join(str(en_curso.get("motivo") or partes["motivo"] or "").split())
        if not motivo and en_curso:
            objetivo = " ".join(str(getattr(getattr(self, "mission_anchor", None), "objetivo", "") or "").split())
            if objetivo:
                motivo = f"lo pide el encargo «{objetivo[:140]}{'…' if len(objetivo) > 140 else ''}»"
        motivo = motivo.rstrip(" .")[:240]
        proyecto = bool(alcance) and bool(self._clave_del_proyecto())
        # El vocativo sale de `nombre_del_usuario()`, no de un nombre escrito a mano.
        nombre = nombre_del_usuario()
        accion = partes["accion"]
        larga = accion if len(accion) <= 400 else accion[:399].rstrip() + "…"
        lineas = [f"{nombre}, necesito tu autorización para {larga}."]
        if critico:
            nota = re.sub(r"^CRÍTICO:\s*", "", partes["nota"])
            lineas.append("Es una acción crítica" + (f" ({nota})" if nota else "") + ".")
        if motivo:
            lineas.append(f"Motivo: {motivo}.")
        etiqueta = etiqueta_de_alcance(alcance)
        if alcance:
            opciones = f"1 sí · 2 siempre {etiqueta} · 3 no"
        else:
            opciones = "1 sí · 3 no" + (" (lo crítico no se deja autorizado para siempre)" if critico else "")
        lineas.append(opciones)
        if proyecto:
            lineas.append("Para dejarlo guardado en este proyecto: «siempre en este proyecto».")
        botones = [("Sí", "1")] + ([(f"Siempre {etiqueta}", "2")] if alcance else []) + [("No", "3")]
        if proyecto:
            botones.append(("Siempre en este proyecto", "siempre en este proyecto"))
        # Para la voz se usa una frase corta: un comando largo leído entero no se
        # entiende, y las opciones ya van en el texto.
        corta = accion if len(accion) <= 120 else accion[:117].rstrip() + "..."
        return {"texto": "\n".join(lineas), "voz": f"{nombre}, necesito tu autorización para {corta}.",
                "accion": larga, "opciones": opciones, "botones": botones, "alcance": alcance,
                "comando": comando, "critico": critico, "proyecto": proyecto}

    def _recordar_permiso(self, gui, aviso: dict, quedan: float) -> None:
        """Recordatorio de un permiso sin contestar: dice que la acción se aparca, no se deniega."""
        minutos = max(1, int(round(quedan / 60.0)))
        texto = (f"Recordatorio: sigo esperando tu autorización para {aviso['accion']}.\n"
                 f"{aviso['opciones']}\n"
                 f"Si no contestas en {minutos} min, lo dejo pendiente para tu revisión y sigo con lo demás.")
        console.print(f"\n[bold magenta]Atlas:[/bold magenta] {escape(texto)}")
        if gui:
            try:
                gui.append_chat_signal.emit("assistant", texto)
            except Exception:
                pass
        self._avisar_por_whatsapp(gui, texto)

    def _avisar_por_whatsapp(self, gui, texto: str) -> bool:
        """Envía `texto` tal cual al WhatsApp del usuario: el chat de la misión o, si no hay, el
        propio.

        No pasa por `CanalAdmin.avisar`, que redacta el modelo. Si no sale, se registra.
        """
        try:
            bucle_conv = getattr(getattr(self, "controller", None), "loop", None) or getattr(gui, "loop", None)
            origen = getattr(bucle_conv, "_ultimo_origen_usuario", None) or getattr(bucle_conv, "turno_origen", None) or {}
            chat_id = origen.get("chat_id")
            bridge = getattr(gui, "whatsapp_bridge", None)
            if not chat_id and bridge:
                estado_wa = getattr(gui, "whatsapp_state", None) or {}
                chat_id = estado_wa.get("self_chat")
            if bridge and chat_id:
                envio = asyncio.create_task(bridge.send_text(chat_id, texto))
                _PERMISOS_EN_VUELO.add(envio)
                envio.add_done_callback(_si_el_permiso_no_salio)
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def _html_de_botones(bloque: str, botones, cerrados: bool = False) -> str:
        """HTML de los botones de una pregunta en el chat del panel.

        Usa las clases `aviso-botones`, `aviso-btn-si` y `aviso-btn-no`. Al pulsar uno,
        `sendPill` envía su texto y se apagan todos.
        """
        import html as _html
        partes = []
        for i, (etiqueta, envia) in enumerate(botones):
            js = ("this.parentNode.querySelectorAll('button').forEach(function(b){b.disabled=true});"
                  f"sendPill({json.dumps(str(envia))})")
            partes.append(
                f'<button type="button" class="{"aviso-btn-si" if i == 0 else "aviso-btn-no"}"'
                + (" disabled" if cerrados else "")
                + f' onclick="{_html.escape(js, quote=True)}">{_html.escape(str(etiqueta))}</button>')
        return (f'<div id="{bloque}" class="aviso-botones" style="max-width:560px;flex-wrap:wrap;margin:2px 0 6px">'
                + "".join(partes) + "</div>")

    def _botones_en_el_panel(self, gui, botones) -> str:
        """Pinta los botones bajo la pregunta y devuelve su id, o "" si no hay dónde
        (sin GUI o sin opciones).

        Se envían como `system_tool_call`, que el panel pinta como HTML.
        """
        if not gui or not botones:
            return ""
        import uuid
        bloque = "op-" + uuid.uuid4().hex[:10]
        try:
            gui.append_chat_signal.emit("system_tool_call", self._html_de_botones(bloque, botones))
        except Exception:
            return ""
        return bloque

    def _cerrar_botones_del_panel(self, gui, bloque: str, botones) -> None:
        """Apaga los botones de una pregunta ya contestada o aparcada, en el panel y en el
        historial.

        Un botón viejo enviaría una respuesta que nadie espera.
        """
        if not gui or not bloque:
            return
        try:
            gui.run_js_signal.emit(
                f"document.querySelectorAll('#{bloque} button').forEach(function(b){{b.disabled=true}});")
            actualizar = getattr(gui, "actualizar_bloque_herramienta", None)
            if callable(actualizar):
                actualizar(bloque, self._html_de_botones(bloque, botones, cerrados=True))
        except Exception:
            pass

    def _senales_del_usuario(self) -> tuple:
        """Señales del usuario en la misión: permisos y preguntas contestados, recados y cambios
        de modo (también los del botón).

        Solo se compara consigo mismo.
        """
        actividad = (getattr(self, "_preguntas_respondidas", 0) + getattr(self, "_permisos_contestados", 0)
                     + getattr(self, "_recados_recibidos", 0))
        return actividad, getattr(getattr(self, "permissions", None), "mode", None)

    def _sigue_sin_contestar(self) -> bool:
        """Indica si hay un permiso sin contestar y el usuario no ha vuelto desde entonces.

        Si es así, no se insiste: ni recordatorio ni nueva espera.
        """
        calla = getattr(self, "_calla_desde", None)
        return calla is not None and calla == self._senales_del_usuario()

    # Sin respuesta, la acción queda aparcada y el agente no la reintenta.
    # Cambiar el modo o los permisos puede dejarla permitida: por eso se re-evalúa.

    def _recordar_aparcada(self, tool: str, args: dict, descripcion: str, situacion) -> None:
        aparcadas = getattr(self, "_aparcadas_por_reintentar", None)
        if aparcadas is None:
            aparcadas = self._aparcadas_por_reintentar = {}
        aparcadas[(tool, descripcion)] = {"args": dict(args or {}), "situacion": situacion}

    def _olvidar_aparcada(self, tool: str, descripcion: str) -> None:
        aparcadas = getattr(self, "_aparcadas_por_reintentar", None)
        if aparcadas:
            aparcadas.pop((tool, descripcion), None)

    def _aviso_de_lo_aparcado_que_ya_se_permite(self) -> str:
        """Recado para el agente si una acción aparcada ya está permitida con los permisos
        actuales (`_situacion_de_permisos`), o "".

        Solo se re-evalúa lo que cambió desde que se aparcó; cada acción se anuncia una vez.
        """
        aparcadas = getattr(self, "_aparcadas_por_reintentar", None)
        if not aparcadas:
            return ""
        ahora = self._situacion_de_permisos()
        permitidas = []
        for clave, info in list(aparcadas.items()):
            tool, descripcion = clave
            if not self.review_queue.aparcada(tool, descripcion):
                aparcadas.pop(clave, None)
                continue
            if info.get("situacion") == ahora:
                continue
            info["situacion"] = ahora
            try:
                req = self._assess_permission_request(tool, info.get("args") or {})
                try:
                    self.permissions.reglas_del_proyecto = self._reglas_del_proyecto()
                except Exception:
                    pass
                veredicto = self.permissions.evaluate(req)
            except Exception as e:
                logger.warning(f"[Permiso] No pude re-evaluar la acción aparcada {tool}: {e}")
                continue
            if veredicto.decision is Decision.ALLOW:
                permitidas.append(descripcion)
                aparcadas.pop(clave, None)
        if not permitidas:
            return ""
        lineas = []
        for i, descripcion in enumerate(permitidas, 1):
            primera = " ".join((str(descripcion).splitlines() or [""])[0].split())
            lineas.append(f"{i}. {primera[:200]}{'…' if len(primera) > 200 else ''}")
        return ("[AVISO DEL SISTEMA] Los permisos cambiaron (modo ahora: «"
                + str(getattr(getattr(self.permissions, "mode", None), "label", "") or "")
                + "») y ya permiten lo que quedó APARCADO esperando la autorización del usuario:\n"
                + "\n".join(lineas)
                + "\nSi sigue haciendo falta, repítelo ahora con la misma llamada: ya no se aparca. "
                  "Lo que no repitas seguirá en el informe como pendiente.")

    # Reglas de «siempre»: van en `permission_rules.json` de Atlas, no en el proyecto.
    # El agente escribe en el proyecto y se daría permisos a sí mismo.
    _CLAVE_DE_REGLAS_DEL_PROYECTO = "permitir_en_proyectos"

    def _clave_del_proyecto(self) -> str:
        """Nombre de la carpeta del proyecto para las reglas, o "" si la misión está en
        `workspace/`.

        En una misión de la PC, el nombre va precedido del equipo.
        """
        nodo = getattr(self, "remote_node", None)
        try:
            if nodo is not None:
                if not (getattr(self, "_remote_subdir", "") or "").strip("/\\"):
                    return ""
                return f"[{getattr(nodo, 'name', '') or 'pc'}] {self._remote_working_dir()}"
            ws = getattr(self, "workspace_dir", "") or ""
            raiz = getattr(self, "project_root", "") or ""
            if not ws or not raiz:
                return ""
            ws = os.path.abspath(ws)
            if os.path.normcase(ws) == os.path.normcase(os.path.abspath(os.path.join(raiz, "workspace"))):
                return ""
            return ws
        except Exception:
            return ""

    @staticmethod
    def _misma_clave(a: str, b: str) -> bool:
        a, b = str(a or ""), str(b or "")
        if a.startswith("[") or b.startswith("["):
            return a.strip().casefold() == b.strip().casefold()
        try:
            return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
        except Exception:
            return False

    def _reglas_del_proyecto(self) -> tuple:
        """Reglas de este proyecto. Se relee si cambia el fichero: lo guardado en plena misión
        vale desde la acción siguiente. Si es ilegible, no hay reglas.
        """
        clave = self._clave_del_proyecto()
        if not clave:
            return ()
        ruta = os.path.join(getattr(self, "project_root", "") or "", RULES_FILENAME)
        try:
            estado = os.stat(ruta)
        except OSError:
            return ()
        firma = (ruta, estado.st_mtime_ns, estado.st_size, clave)
        cache = getattr(self, "_reglas_en_cache", None)
        if cache and cache[0] == firma:
            return cache[1]
        lista = ()
        try:
            with open(ruta, "r", encoding="utf-8") as f:
                datos = json.load(f)
            por_proyecto = datos.get(self._CLAVE_DE_REGLAS_DEL_PROYECTO) if isinstance(datos, dict) else None
            if isinstance(por_proyecto, dict):
                for k, v in por_proyecto.items():
                    if self._misma_clave(k, clave):
                        v = [v] if isinstance(v, str) else (v if isinstance(v, list) else [])
                        lista = tuple(" ".join(str(x).split()) for x in v if str(x).strip())
                        break
        except Exception as e:
            logger.warning(f"[Permiso] No se pudieron leer las reglas del proyecto de {RULES_FILENAME}: {e}")
        self._reglas_en_cache = (firma, lista)
        return lista

    def _guardar_regla_del_proyecto(self, alcance: str) -> str:
        """Añade `alcance` a las reglas del proyecto. Devuelve "" si se guardó, o el motivo.

        No sobrescribe un fichero ilegible: ahí están también las reglas del perímetro.
        """
        clave = self._clave_del_proyecto()
        if not clave:
            return "todavía no hay carpeta de proyecto"
        ruta = os.path.join(getattr(self, "project_root", "") or "", RULES_FILENAME)
        try:
            datos = {}
            if os.path.isfile(ruta):
                try:
                    with open(ruta, "r", encoding="utf-8") as f:
                        datos = json.load(f)
                except Exception as e:
                    return f"{RULES_FILENAME} no se puede leer ({e}) y no lo toco"
                if not isinstance(datos, dict):
                    return f"{RULES_FILENAME} no es un objeto JSON y no lo toco"
            por_proyecto = datos.get(self._CLAVE_DE_REGLAS_DEL_PROYECTO)
            if por_proyecto is None:
                por_proyecto = {}
            if not isinstance(por_proyecto, dict):
                return f"«{self._CLAVE_DE_REGLAS_DEL_PROYECTO}» de {RULES_FILENAME} no es un objeto y no lo toco"
            existente = next((k for k in por_proyecto if self._misma_clave(k, clave)), clave)
            lista = por_proyecto.get(existente)
            lista = [lista] if isinstance(lista, str) else list(lista or [])
            if alcance not in lista:
                lista.append(alcance)
            por_proyecto[existente] = lista
            datos.setdefault(
                "_" + self._CLAVE_DE_REGLAS_DEL_PROYECTO,
                "Lo que el usuario dejó autorizado contestando «siempre en este proyecto» a un permiso "
                "del Agente OS, por carpeta de proyecto: prefijos de comando ('npm run build', 'go vet') "
                "o grupos de herramientas ('herramienta:archivos'). Lo crítico se pregunta siempre, esté "
                "aquí o no, y fuera del perímetro no vale nada. Se puede borrar a mano.")
            datos[self._CLAVE_DE_REGLAS_DEL_PROYECTO] = por_proyecto
            temporal = ruta + ".tmp"
            with open(temporal, "w", encoding="utf-8", newline="\n") as f:
                json.dump(datos, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(temporal, ruta)
            self._reglas_en_cache = None
            return ""
        except Exception as e:
            return f"no se pudo escribir {RULES_FILENAME}: {e}"

    def _conceder_alcance(self, alcance: str, en_el_proyecto: bool) -> None:
        """Autoriza lo que el usuario dijo con «siempre»: en las reglas del proyecto o, si no se
        puede, solo durante esta misión.
        """
        if en_el_proyecto:
            fallo = self._guardar_regla_del_proyecto(alcance)
            if not fallo:
                return
            aviso = (f"No pude guardarlo en las reglas del proyecto ({fallo}): «{etiqueta_de_alcance(alcance)}» "
                     f"queda autorizado solo durante esta misión.")
            logger.warning(f"[Permiso] {aviso}")
            console.print(f"[bold yellow]⚠️ {escape(aviso)}[/bold yellow]")
            gui = self._gui_real()
            if gui:
                try:
                    gui.append_chat_signal.emit("assistant", aviso)
                except Exception:
                    pass
        self.permissions.conceder(alcance)
        self.auto_approve = True

    def _gui_real(self):
        """Devuelve la GUI sin envolver, para quien habla en nombre de Atlas (permiso, pregunta,
        chip del modo).

        No usar `_chat_gui` ahí: envuelta, la petición saldría firmada por el agente.
        """
        return (
            getattr(self, "gui", None)
            or getattr(getattr(self, "api", None), "gui", None)
            or getattr(getattr(self, "controller", None), "gui", None)
        )

    def _chat_gui(self):
        """Devuelve la GUI del chat; envuelta si esta instancia es un agente.

        Lo emitido sale firmado con su nombre (`core/agentes.py::ChatDelAgente`).

        Único punto por el que pasan todas las emisiones del motor.
        """
        gui = self._gui_real()
        if gui is None or self.manifiesto is None:
            return gui
        marcada = getattr(self, "_chat_marcado", None)
        if marcada is None or marcada.gui_real is not gui:
            from core.agentes import ChatDelAgente
            marcada = ChatDelAgente(gui, self.manifiesto.nombre)
            self._chat_marcado = marcada
        return marcada

    def _live_thinking(self, activa: bool) -> None:
        """Enciende o apaga el contador vivo mientras el modelo genera.

        El tiempo lo actualiza el navegador; los tokens llegan al apagarlo, con la cifra real.
        Entre turnos no hay cifra estimada.
        """
        gui = self._chat_gui()
        if not gui:
            return
        try:
            gui.run_js_signal.emit("startThinkingSession();" if activa else "stopThinkingSession();")
            if not activa:
                from core.thinking_view import update_session_counters
                # Total del proceso (`tokens_del_dia`), el que pinta `chat_completion`.
                # El contador propio es respaldo para los clientes sin ese método.
                total = None
                del_dia = getattr(self.api, "tokens_del_dia", None)
                if callable(del_dia):
                    try:
                        total = int(del_dia())
                    except Exception:
                        total = None
                if total is None:
                    total = self.api.tracker.get_stats().get("total_tokens", 0)
                update_session_counters(gui, 0, total)
        except Exception:
            pass

    def _anotar_escrito(self, target: str) -> None:
        """Registra un fichero que la llamada en curso escribió de verdad.

        Lo llama `write_file` tras escribir. La lista la abre `_execute_single_tool` antes de
        despachar, así un lote sabe qué entradas llegaron al disco.
        """
        escritos = getattr(self, "_escritos_de_la_llamada", None)
        if isinstance(escritos, list) and str(target or "").strip():
            escritos.append(str(target).strip())

    def _escritos_del_lote(self):
        """Ficheros que escribió la llamada en curso, o None si no se sabe.

        La rellenan `write_file` y `_r_write_file` (PC). Lista vacía: no se escribió nada.
        Sin despacho no hay lista.
        """
        escritos = getattr(self, "_escritos_de_la_llamada", None)
        if escritos is None:
            return None
        return list(escritos)

    def _destinos_de_escritura(self, tc_name: str, tc_args: dict) -> list:
        """Ficheros que toca una escritura: los de `files` en un lote, o el suelto.

        En un lote solo cuenta lo escrito de verdad (`_escritos_del_lote`).
        """
        if tc_name == "write_file" and isinstance(tc_args.get("files"), list):
            escritos = self._escritos_del_lote()
            if escritos is not None:
                return escritos
            destinos = [str(entrada.get("target") or "").strip()
                        for entrada in tc_args["files"] if isinstance(entrada, dict)]
            return [d for d in destinos if d]
        destino = self._get_target_from_args(tc_args)
        return [destino] if destino else []

    def _recordar_ruta_del_ancla(self, target: str) -> None:
        """Guarda la ruta absoluta donde quedó un fichero que el ancla da por creado.

        Se fija al escribir: después, un `cd` la apuntaría a otra carpeta.
        En misiones de la PC no se registra.
        """
        if getattr(self, "remote_node", None) is not None:
            return
        try:
            absoluta = self._resolve_path(target)
        except Exception:
            return
        rutas = getattr(self, "_rutas_del_ancla", None)
        if rutas is None:
            rutas = self._rutas_del_ancla = {}
        rutas[str(target).replace("\\", "/")] = absoluta

    def _ancla_sin(self, ruta: str, destino: str = None, destino_abs: str = None) -> None:
        """Actualiza el ancla tras borrar o mover una ruta (con lo que cuelga).

        Con `destino` la renombra; sin él, la olvida. `ultimos_turnos_archivo` se conserva:
        lo lee la brújula. Las rutas se comparan normalizadas.
        """
        def _norma(nombre):
            return os.path.normpath(str(nombre).replace("\\", "/")).replace("\\", "/")

        anchor = getattr(self, "mission_anchor", None)
        viejo = _norma(ruta) if ruta else ""
        # Ignora la ruta vacía o `.`: nunca se borra ni se mueve la carpeta entera.
        if anchor is None or viejo in ("", "."):
            return
        nuevo = _norma(destino) if destino is not None else None

        def _resto(nombre):
            """Lo que sigue a la ruta en `nombre` ("" si es ella misma), o None si no cuelga de ella."""
            n = _norma(nombre)
            if n == viejo:
                return ""
            return n[len(viejo):] if n.startswith(viejo + "/") else None

        for nombre in [n for n in anchor.archivos_creados if _resto(n) is not None]:
            anchor.archivos_creados.discard(nombre)
            if nuevo is not None:
                anchor.archivos_creados.add(nuevo + _resto(nombre))
        turnos = [getattr(anchor, "turnos_archivo", None)]
        if nuevo is not None:
            turnos.append(getattr(anchor, "ultimos_turnos_archivo", None))
        for d in [d for d in turnos if d is not None]:
            for nombre in [n for n in d if _resto(n) is not None]:
                resto, turno = _resto(nombre), d.pop(nombre)
                if nuevo is not None:
                    d[nuevo + resto] = turno
        rutas = getattr(self, "_rutas_del_ancla", None) or {}
        for nombre in [n for n in rutas if _resto(n) is not None]:
            resto = _resto(nombre)
            rutas.pop(nombre)
            if nuevo is not None and destino_abs:
                rutas[nuevo + resto] = (os.path.join(destino_abs, *resto.strip("/").split("/"))
                                        if resto else destino_abs)

    def _podar_ancla(self) -> None:
        """Quita del ancla lo que el disco ya no tiene.

        Solo actúa sobre rutas registradas en esta máquina. Lo que llegó de un checkpoint sin
        ruta se conserva: no saber no es lo mismo que no existir.
        """
        if getattr(self, "remote_node", None) is not None:
            return
        for nombre, absoluta in list((getattr(self, "_rutas_del_ancla", None) or {}).items()):
            if not os.path.exists(absoluta):
                self._ancla_sin(nombre)

    def _record_mission_fact(self, tc_name: str, tc_args: dict, tool_output: str, tool_failed: bool) -> str:
        """Registra en el ancla lo ocurrido y devuelve el aviso de progreso, o "" si no hay.

        Es progreso un fichero nuevo, un comando que terminó bien o una tarea completada.
        Leer, listar o buscar no cuenta.
        """
        anchor = getattr(self, "mission_anchor", None)
        budget = getattr(self, "turn_budget", None)
        if anchor is None or budget is None or tool_failed:
            return ""

        # Un `write_file` con `[SIN CAMBIOS]` (el contenido ya estaba en disco) no es
        # progreso ni dispara el aviso de reescritura: es la misma llamada repetida.
        if tool_output.startswith("[SIN CAMBIOS]"):
            return ""

        aviso = ""
        try:
            if tc_name == "write_file" and isinstance(tc_args.get("files"), list):
                for target in self._destinos_de_escritura(tc_name, tc_args):
                    clave = str(target).replace("\\", "/")
                    existia = clave in anchor.archivos_creados
                    anchor.record_file(target, creado=True, turno=self._current_turn)
                    self._recordar_ruta_del_ancla(target)
                    if not existia:
                        budget.record_progress(f"archivo creado: {clave}")
                        self._hechos_desde_ancla += 1
            elif tc_name in ("write_file", "append_file"):
                target = self._get_target_from_args(tc_args)
                if target:
                    # `record_file` guarda la clave con `/`. Sin normalizar, `src\app.js` no
                    # encontraría su entrada y cada reescritura contaría como archivo nuevo.
                    clave = str(target).replace("\\", "/")
                    existia = clave in anchor.archivos_creados
                    anchor.record_file(target, creado=True, turno=self._current_turn)
                    self._recordar_ruta_del_ancla(target)
                    if not existia:
                        budget.record_progress(f"archivo creado: {clave}")
                        self._hechos_desde_ancla += 1
                    elif tc_name == "write_file":
                        # Sobrescribir un fichero propio ya registrado avisa en el acto: es la
                        # señal más clara de que el agente perdió el hilo.
                        self._reescrituras_desde_ancla += 1
                        turno_previo = anchor.turnos_archivo.get(clave)
                        cuando = f" en el turno {turno_previo}" if turno_previo else ""
                        aviso = (
                            f"\n\n⚠️ ATENCIÓN: ya habías escrito '{target}'{cuando}. Lo acabas de "
                            f"sobrescribir entero.\n"
                            f"Si era una mejora deliberada, perfecto. Si creías que no existía, "
                            f"has perdido el hilo: revisa el estado de la misión antes de seguir y "
                            f"NO reescribas más archivos ya hechos — consulta la lista y continúa "
                            f"por lo que falta."
                        )

            elif tc_name in ("edit_file_patch", "apply_patch"):
                target = self._get_target_from_args(tc_args)
                # Solo cuenta si el parche se aplicó (`[SUCCESS]`). La huella del contenido
                # distingue dos ediciones distintas del mismo archivo.
                if target and str(tool_output or "").startswith("[SUCCESS]"):
                    import hashlib as _hl
                    huella = _hl.sha1(json.dumps(tc_args, sort_keys=True, ensure_ascii=False, default=str)
                                      .encode("utf-8")).hexdigest()[:10]
                    anchor.record_file(target, creado=False, turno=self._current_turn)
                    budget.record_progress(f"archivo modificado: {target} [{huella}]")
                    self._hechos_desde_ancla += 1

            elif tc_name == "execute_command":
                cmd = tc_args.get("command", "")
                # Un instalador con código 124 no terminó: no cuenta como hecho.
                # Un servidor o juego con 124 sí cuenta como progreso: arrancó.
                codigo = getattr(self, "_last_command_exit", None)
                _frenado = " ".join(str(cmd or "").split()) == getattr(self, "_comando_frenado", None)
                if _frenado:
                    pass  # No corrió: no cuenta como hecho ni progreso.
                elif codigo in (0, None) or (codigo == CODIGO_TIMEOUT and not es_comando_instalador(cmd)):
                    anchor.record_command(cmd)
                    budget.record_progress(f"comando ejecutado: {cmd[:60]}")
                    self._hechos_desde_ancla += 1

            elif tc_name == "todo_write":
                # Guarda cuándo se tocó la lista por última vez, para el recordatorio.
                # Cualquier cambio cuenta, no solo el número de completadas.
                self._turno_ultima_lista = int(getattr(self, "_current_turn", 0) or 0)
                hechas = sum(
                    1 for t in (tc_args.get("todos") or [])
                    if isinstance(t, dict) and t.get("status") == "completed"
                )
                if hechas:
                    # El total de completadas solo crece: cada tarea cerrada es un hito distinto
                    # para `record_progress`, que deduplica por texto.
                    budget.record_progress(f"tareas completadas: {hechas}")

            elif tc_name in ("compile_json_to_docx", "compile_json_to_xlsx", "compile_docx_to_pdf",
                             "compile_html_to_pdf", "compile_yaml_to_pptx", "compile_json_to_project"):
                budget.record_progress(f"entregable compilado con {tc_name}")

            elif tc_name == "editar_documento" and str(tool_output or "").startswith("[SUCCESS]"):
                # Cada versión es un fichero distinto (_v2, _v3...), así que su descripción es
                # nueva.
                version = re.search(r"aplicado\(s\) en '([^']+)'", str(tool_output))
                budget.record_progress(f"documento editado: {version.group(1) if version else tc_args.get('ruta')}")

            elif tc_name in ("inspect_web", "take_web_screenshot"):
                # Auditar cuenta como progreso solo si la página cambia (`record_progress`
                # deduplica). Sin escritura no sube el contador: el turno exige un fichero.
                foco = str(tc_args.get("url") or "").strip()
                seccion = str(tc_args.get("selector") or tc_args.get("click_target") or "").strip()
                if seccion:
                    foco = f"{foco} [{seccion}]"
                ultimo = max(anchor.ultimos_turnos_archivo.values(), default=0)
                tras = f" (tras la escritura del turno {ultimo})" if ultimo else ""
                budget.record_progress(f"página auditada: {foco}{tras}")
        except Exception as e:
            logger.warning(f"No se pudo registrar el hecho de misión para '{tc_name}': {e}")

        # El estado de la lista va en el resultado de la herramienta.
        # Comparte la ventana con el recordatorio de lista: sale uno de los dos.
        if not aviso and self.manifiesto is not None and tc_name in _PROGRESO_DE_LISTA:
            aviso = self._recordatorio_de_lista(int(getattr(self, "_current_turn", 0) or 0))

        return aviso

    def _inject_mission_anchor(self, history: list, turn: int, titulo: str = "⚓ Ancla reinyectada tras compactar") -> list:
        """Reinyecta los hechos verificados tras compactar: archivos, comandos que
        funcionaron y fallos cerrados.

        Los hechos se comprueban en disco y en la salida de los comandos; pueden contradecir el
        resumen.
        """
        try:
            anchor = getattr(self, "mission_anchor", None)
            if anchor is None:
                return history
            # Repasa el disco antes de inyectar: lo borrado por otra vía (`rm` en
            # `execute_command`) deja de figurar como existente. Si falla, sale sin repasar.
            try:
                self._podar_ancla()
            except Exception as e:
                logger.warning(f"[Ancla] No se pudo repasar el disco: {e}")
            if anchor.is_empty:
                return history

            resumen_todo = ""
            try:
                from core.todo_store import TodoStore
                resumen_todo = TodoStore.for_orchestrator(self).pending_summary()
            except Exception:
                pass

            bloque = anchor.render(
                todo_summary=resumen_todo,
                turno=turn,
                limite=self.turn_budget.limit,
            )
            # El ancla es acumulativa: la nueva incluye la anterior. Al sustituirla hay que
            # reprocesar lo que va detrás, así que aquí se barren las brújulas viejas.
            self._barrer_brujulas_tras_el_ancla(history)
            self._retirar_system_viejos(history, "=== ANCLA DE MISIÓN")
            history.append({"role": "system", "content": bloque})

            # Muestra en el panel el ancla inyectada, para ver en el log qué contenido
            # llegó al agente.
            console.print(Panel(
                bloque,
                title=f"[bold purple]{titulo}[/bold purple]",
                border_style="purple",
                expand=False,
            ))
            # Muestra el título del disparador real: el ancla no se reinyecta solo al
            # compactar (ver `_reanchor_if_due`).
            console.print(f"[dim]{titulo}.[/dim]")
        except Exception as e:
            logger.warning(f"No se pudo reinyectar el ancla de misión: {e}")
        return history

    def _close_todo_list(self) -> None:
        """Marca como completadas las tareas abiertas al terminar la misión.

        Solo se llama tras superar los guardianes de sintaxis y compilación en `done`.
        Sin esto, la tarjeta de Tareas queda con una tarea en curso.
        """
        try:
            from core.todo_store import TodoStore, COMPLETED

            store = TodoStore.for_orchestrator(self)
            if not store.items or store.all_completed():
                return

            pendientes = [i.content for i in store.items if i.status != COMPLETED]
            for item in store.items:
                item.status = COMPLETED

            store._save()
            store._emit_to_gui()
            console.print(
                f"[dim]📋 Lista de tareas cerrada al finalizar la misión "
                f"({len(pendientes)} pendiente(s) marcada(s) como completada(s)).[/dim]"
            )
        except Exception as e:
            logger.warning(f"No se pudo cerrar la lista de tareas: {e}")

    def _emit_permission_mode_to_gui(self) -> None:
        """Refleja el modo de permisos activo en el chip de la GUI, si la hay.

        La política vive en `os_agent/permissions.py`; aquí solo se copia el estado.
        """
        try:
            gui = self._gui_real()
            if gui is not None and hasattr(gui, "update_permission_mode_signal"):
                gui.update_permission_mode_signal.emit(
                    self.permissions.mode.value, bool(self.permission_mode_pinned)
                )
        except Exception:
            pass

    def _process_no_tool_calls(self, content_resp: str) -> tuple:
        """Procesa una respuesta sin herramientas; al superar el techo de racha detiene la misión.
        """
        self._text_only_streak += 1
        STALL_LIMIT_TEXT_ONLY = 3
        if self._text_only_streak >= STALL_LIMIT_TEXT_ONLY:
            # Narrar sin actuar y la respuesta vacía son fallos distintos.
            # La vacía la reintenta el cliente de la API (`_generacion_vacia`); aquí llega agotada.
            hubo_texto = bool((content_resp or "").strip()) and not content_resp.startswith("(respuesta vacía")
            if hubo_texto:
                causa = (
                    "el modelo respondió con texto en vez de ejecutar una herramienta, sin "
                    f"completar ningún trabajo real. Última respuesta: {content_resp[:300]}"
                )
            else:
                causa = (
                    "el modelo no devolvió nada — ni texto ni llamada a herramienta. No es un "
                    "problema de instrucciones: el generador falló y los reintentos del cliente "
                    "de la API se agotaron."
                )
            fallo = f"La misión se detuvo tras {STALL_LIMIT_TEXT_ONLY} turnos consecutivos en los que {causa}"
            # Se escapa: `fallo` lleva texto crudo del modelo, y marcas como `[/INST]`
            # rompían el panel.
            self.pintar_sin_tumbar(
                Panel(escape(fallo), title="❌ Misión detenida sin progreso", border_style="red"), fallo)
            # `is_done` es False y el motivo empieza por ❌: una misión sin progreso no cuenta
            # como completada, aunque se haya quedado sin respuestas legibles.
            return False, "❌ " + fallo, True
        return False, None, False

    # Se cuentan hechos nuevos (archivos escritos, comandos ejecutados), no turnos:
    # son ellos los que desplazan lo anterior.
    _HECHOS_ENTRE_RECORDATORIOS = 8

    def _reanchor_if_due(self, history: list, turn: int) -> list:
        """Recuerda lo ya hecho cuando el agente pierde el hilo.

        Se dispara si reescribe un archivo existente o tras _HECHOS_ENTRE_RECORDATORIOS hechos
        nuevos desde el último aviso. Cuenta trabajo, no tiempo.
        """
        anchor = getattr(self, "mission_anchor", None)
        if anchor is None or anchor.is_empty:
            return history

        reescribio = getattr(self, "_reescrituras_desde_ancla", 0) > 0
        acumulados = getattr(self, "_hechos_desde_ancla", 0) >= self._HECHOS_ENTRE_RECORDATORIOS
        if not (reescribio or acumulados):
            return history

        self._hechos_desde_ancla = 0
        self._reescrituras_desde_ancla = 0
        titulo = (
            "⚓ Estado de la misión (acabas de reescribir algo que ya existía)"
            if reescribio
            else "⚓ Recordatorio de lo ya hecho"
        )
        return self._inject_mission_anchor(history, turn, titulo=titulo)

    # Brújula de fase, evidencia y habilidades (ver os_agent/mission_phases.py).

    _TURNOS_ENTRE_BRUJULAS = 6

    @staticmethod
    def _es_fallo_de_transporte(error_msg: str, crudo: str) -> bool:
        """¿El fallo fue del proveedor (red, cuota, 5xx) y no del contenido?"""
        if crudo:
            # Si el modelo devolvió texto, el fallo es de formato y no de transporte.
            return False
        e = (error_msg or "").lower()
        marcas = (
            "timeout", "timed out", "connection", "conexión", "conexion", "429", "500", "502",
            "503", "504", "rate limit", "gateway", "reintentos", "retries", "overloaded",
            "unavailable", "no respondió", "no respondio", "ssl", "reset by peer", "eof",
            "remote disconnected", "temporarily", "dns", "network", "red ",
        )
        return any(m in e for m in marcas)

    def _estado_mision(self, turn: int):
        """Recoge los hechos verificados en el EstadoMision que lee la brújula."""
        from os_agent.mission_phases import EstadoMision, listar_skills_disponibles
        # Import arriba, no dentro de una rama: el nombre se usa en dos sitios
        # y un import en una rama lo hace local en TODA la función.
        from core.mcp_client import id_skill_mcp
        anchor = getattr(self, "mission_anchor", None)
        budget = getattr(self, "turn_budget", None)
        ev = getattr(self, "_evidencia", {}) or {}
        estado = EstadoMision(
            turno=turn,
            limite=budget.limit if budget else 0,
            prorrogas=budget.extensions_granted if budget else 0,
            sin_progreso=budget.turns_since_progress if budget else 0,
            estancada=bool(budget and budget.is_stalled),
            skills_cargadas=set(getattr(self, "_loaded_skill_ids", set()) or set()),
            skills_disponibles=listar_skills_disponibles(os.path.abspath(os.path.join("prompts", "os_developer"))),
            archivos_creados=set(anchor.archivos_creados) if anchor else set(),
            turnos_archivo=dict(anchor.turnos_archivo) if anchor else {},
            ultimos_turnos_archivo=dict(getattr(anchor, "ultimos_turnos_archivo", {}) or {}) if anchor else {},
            comandos_ok=list(anchor.comandos_ok) if anchor else [],
            servidor_ejecutado=bool(ev.get("servidor_ejecutado")),
            pruebas_ok=bool(ev.get("pruebas_ok")),
            pruebas_fallidas=bool(ev.get("pruebas_fallidas")),
            web_auditada_ok=bool(ev.get("web_auditada_ok")),
            web_auditada_fallo=bool(getattr(self, "_unresolved_web_audit", None)),
            captura_tomada=bool(ev.get("captura_tomada")),
            imagenes_generadas=int(ev.get("imagenes_generadas") or 0),
            secciones_web=int((getattr(self, "_indice_dom_web", None) or {}).get("secciones_total") or 0),
            auditoria_hecha=bool(ev.get("auditoria_hecha")),
            sintaxis_rota=bool(self._archivos_con_sintaxis_rota()),
            fallos_pendientes=len(getattr(self, "_unresolved_command_failures", {}) or {}),
            objetivo=anchor.objetivo if anchor else "",
            workspace=self._get_relative_cwd_str() if self.workspace_dir else "",
        )
        # Se asigna tras crear el objeto, no en el constructor: con una mission_phases
        # antigua el TypeError lo traga el except y `done` queda sin puertas.
        estado.revision_hecha = bool(ev.get("revision_hecha"))
        # Página vista en la última auditoría web, para la puerta de lo pedido.
        # Se asigna, no se pasa al constructor.
        estado.pagina_vista = dict(getattr(self, "_indice_dom_web", None) or {})
        estado.documentos_mirados = dict(ev.get("documentos_mirados") or {})
        estado.documentos_sin_fotos = str(ev.get("documentos_sin_fotos") or "")
        _reemplazados = ev.get("documentos_reemplazados") or {}
        estado.documentos_reemplazados = (dict(_reemplazados) if isinstance(_reemplazados, dict)
                                          else set(_reemplazados))
        estado.fotos_fallidas = dict(ev.get("fotos_fallidas") or {})
        # Sin `abrir_documento` en la despensa del agente, la puerta de documentos
        # no le aplica: no se le puede exigir una herramienta que no tiene.
        if not estado.documentos_sin_fotos and self._fuera_de_la_despensa("abrir_documento"):
            estado.documentos_sin_fotos = "este agente no tiene abrir_documento"
        estado.inicio_mision = float(getattr(self, "_inicio_mision", 0) or 0)
        estado.solo_html_de_pdf = self._solo_html_de_pdf()
        # La habilidad del MCP cuyo catálogo ya va en el prompt (ver `_fijar_mcp`)
        # no se propone por las palabras del encargo: cargarla lo duplicaría.
        _catalogo = getattr(self, "_catalogo_mcp_en_el_prompt", None)
        if _catalogo:
            estado.catalogo_mcp_en_el_prompt = id_skill_mcp(_catalogo)
        # MCP asignado a la misión, o vacío si no tiene ninguno. No se propone un
        # `mcp_*` solo porque su nombre salga en el encargo.
        _asignado = getattr(self, "mcp_objetivo", None)
        estado.mcp_asignado = id_skill_mcp(_asignado) if _asignado else ""
        try:
            from core.todo_store import TodoStore
            store = TodoStore.for_orchestrator(self)
            s = store.stats()
            estado.tareas_total = s.get("total", 0)
            estado.tareas_completadas = s.get("completed", 0)
            actual = store.current()
            estado.tarea_en_curso = actual.active_form if actual else ""
            pend = [i.content for i in store.items if i.status == "pending"]
            estado_pendiente = pend[0] if pend else ""
        except Exception:
            estado_pendiente = ""
        return estado, estado_pendiente

    def _brujula_de_fase(self, history: list, turn: int, master_plan_content: str = "") -> list:
        """Deduce la fase y, si toca, recuerda qué habilidad usar y qué verificar.

        Se calcula siempre y se guarda en `_fase_actual`.
        Solo se recuerda al cambiar de fase o cada pocos turnos.
        """
        try:
            from os_agent.mission_phases import (
                brujula, perfil_de_mision, render_brujula, siguiente_paso,
            )
            forma = self._forma_de_la_mision()
            estado, tarea_pendiente = self._estado_mision(turn)
            # Se basa en el encargo (objetivo, plan maestro y tareas), no solo en el disco:
            # un encargo de diseño propone una habilidad de diseño.
            perfil = perfil_de_mision(
                objetivo=estado.objetivo,
                plan=master_plan_content or "",
                tareas=self._titulos_de_tareas(),
                forma=forma,
            )
            b = brujula(forma, estado, perfil,
                        prompts_dir=os.path.abspath(os.path.join("prompts", "os_developer")))
            fase = b["fase"]
            cambio_fase = fase != getattr(self, "_fase_actual", None)
            hace = turn - getattr(self, "_turno_ultima_brujula", 0)
            estancada_nueva = estado.estancada and getattr(self, "_aviso_estancada_en", -1) != estado.sin_progreso
            periodico = hace >= self._TURNOS_ENTRE_BRUJULAS and (b.get("skill_sugerida") or b.get("skills_sobrantes") or b.get("verificaciones"))

            self._fase_actual = fase

            if not (cambio_fase or estancada_nueva or periodico):
                return history

            motivo = ""
            if cambio_fase:
                motivo = "cambió lo que hay en disco y lo que falta por verificar."
            paso = ""
            if estancada_nueva:
                self._aviso_estancada_en = estado.sin_progreso
                paso = siguiente_paso(b, tarea_pendiente, master_plan_content or "")
            bloque = render_brujula(b, motivo=motivo, siguiente_paso=paso)
            # Las brújulas viejas se quedan en el historial: quitarlas cambia el prefijo
            # y el proveedor reprocesa todo lo posterior. La vigente es la última.
            history.append({"role": "system", "content": bloque})
            self._turno_ultima_brujula = turn
            console.print(Panel(bloque, title="[bold cyan]🧭 Brújula de fase[/bold cyan]", border_style="cyan", expand=False))
        except Exception as e:
            logger.warning(f"[Brújula] No se pudo calcular la fase de la misión: {e}")
        return history

    def _titulos_de_tareas(self) -> list:
        """Los textos de la lista de tareas, para leer la intención del encargo."""
        try:
            from core.todo_store import TodoStore
            return [i.content for i in TodoStore.for_orchestrator(self).items]
        except Exception:
            return []

    def _anotar_evidencia(self, tc_name: str, tc_args: dict, tool_output: str, tool_failed: bool) -> None:
        """Evidencia física de cada herramienta, leída de la salida real.

        Servidor: PID de execute_command, o vivo hasta el timeout.
        Prueba: código 0 de un comando de pruebas. Web: inspect_web sin anomalías.
        """
        self._anotar_fuentes_y_cambios(tc_name, tc_args or {}, tool_output, tool_failed)
        ev = getattr(self, "_evidencia", None)
        if ev is None:
            return
        try:
            # `_EXT_FRONTEND` y `_EXT_DISENO` se importan de mission_phases en vez de
            # copiarse: una lista escrita dos veces se desincroniza.
            from os_agent.mission_phases import (es_comando_servidor, es_comando_pruebas,
                                                 _EXT_FRONTEND, _EXT_DISENO)
            if tc_name == "execute_command":
                cmd = str(tc_args.get("command") or "")
                codigo = getattr(self, "_last_command_exit", None)
                bg = bool(tc_args.get("run_in_background"))
                if bg and not tool_failed and "PID" in (tool_output or ""):
                    ev["servidor_ejecutado"] = True
                elif es_comando_servidor(cmd) and codigo in (0, CODIGO_TIMEOUT):
                    ev["servidor_ejecutado"] = True
                if es_comando_pruebas(cmd) and not bg:
                    if codigo == 0:
                        ev["pruebas_ok"] = True
                        ev["pruebas_fallidas"] = False
                    elif codigo not in (None, CODIGO_TIMEOUT):
                        ev["pruebas_fallidas"] = True
                # curl con respuesta también prueba que algo escucha.
                if re.search(r"\bcurl\b|Invoke-WebRequest|Invoke-RestMethod", cmd) and codigo == 0:
                    ev["servidor_ejecutado"] = True
            elif tc_name == "inspect_web":
                # Se cuenta siempre, salga como salga la llamada: no abrir la página no es lo
                # mismo que no mirarla (_tope_de_puerta lo distingue).
                ev["intentos_web"] = int(ev.get("intentos_web") or 0) + 1
                if not tool_failed and not getattr(self, "_unresolved_web_audit", None):
                    ev["web_auditada_ok"] = True
                    ev["captura_tomada"] = True
                    ev["servidor_ejecutado"] = True
                elif getattr(self, "_unresolved_web_audit", None):
                    ev["web_auditada_ok"] = False
            elif tc_name == "take_web_screenshot" and not tool_failed:
                ev["captura_tomada"] = True
            elif tc_name == "generate_image" and not tool_failed:
                # Cuenta las imágenes generadas, que es lo que mira la puerta de activos
                # gráficos de mission_phases.
                ev["imagenes_generadas"] = int(ev.get("imagenes_generadas") or 0) + 1
            elif tc_name in ("write_file", "append_file", "edit_file_patch", "apply_patch") and not tool_failed:
                # Escribir html, htm, jsx, vue o CSS baja `web_auditada_ok`;
                # cada destino de un lote cuenta. .py y .go no: la misión con servidor no acabaría.
                for destino in self._destinos_de_escritura(tc_name, tc_args):
                    if os.path.splitext(destino)[1].lower() not in (_EXT_FRONTEND | _EXT_DISENO):
                        continue
                    if ev.get("web_auditada_ok"):
                        logger.info(f"[Evidencia] {os.path.basename(destino)} cambió después de la "
                                    f"auditoría: la página vuelve a estar sin verificar.")
                    ev["web_auditada_ok"] = False

            # El nombre por defecto lo fija os_agent/tool_registry.py. Si cambia, o la misión
            # corre en otra máquina, no hay fichero y el puente no se tiende.
            fichero_captura = ""
            if tc_name == "take_web_screenshot" and not tool_failed:
                fichero_captura = str(tc_args.get("output_path") or tc_args.get("target")
                                      or "captura_pantalla.png")
            elif tc_name == "inspect_web" and tc_args.get("take_screenshot", True):
                fichero_captura = str(tc_args.get("screenshot_target") or "captura_interfaz.png")
            if fichero_captura and os.path.isfile(self._resolve_path(fichero_captura)):
                ruta_captura = self._resolve_path(fichero_captura)
                marca = os.path.getmtime(ruta_captura)
                # Captura nueva o nada: si la página no abre, el PNG anterior sigue en disco.
                # Se exige una modificación de los últimos 300 s.
                if marca != getattr(self, "_mtime_ultima_captura", None) \
                        and (time.time() - marca) < 300:
                    self._mtime_ultima_captura = marca
                    self._captura_para_el_modelo = {
                        "ruta": ruta_captura,
                        "nombre": os.path.basename(fichero_captura),
                        "url": str(tc_args.get("url") or ""),
                    }
        except Exception as e:
            logger.debug(f"[Evidencia] no se pudo anotar {tc_name}: {e}")

    # Tope del base64 que se antepone al modelo. Una captura mayor se describe
    # con palabras y no se envía.
    _MAX_B64_CAPTURA = 2 * 1024 * 1024

    def _encoger_para_el_modelo(self, ruta: str, plana=None):
        """Devuelve la captura reducida, en JPEG, hasta que quepa en el tope de base64;
        None si no cabe.

        `plana`: imagen ya abierta en RGB, si quien llama la tiene.
        """
        from io import BytesIO
        import base64 as _b64
        try:
            from PIL import Image
        except Exception:
            return None
        try:
            if plana is None:
                with Image.open(ruta) as im:
                    plana = im.convert("RGB")
            # Primero se prueba la escala 1.0: a menudo basta con recodificar, porque
            # un PNG de página completa pesa varias veces lo que su JPEG.
            for escala in (1.0, 0.7, 0.5, 0.35, 0.25, 0.15):
                ancho = max(1, int(plana.width * escala))
                alto = max(1, int(plana.height * escala))
                buf = BytesIO()
                plana.resize((ancho, alto), Image.LANCZOS).save(
                    buf, format="JPEG", quality=78, optimize=True)
                b64 = _b64.b64encode(buf.getvalue()).decode("ascii")
                if len(b64) <= self._MAX_B64_CAPTURA:
                    return b64, "image/jpeg", "%dx%d" % (ancho, alto)
        except Exception as e:
            logger.debug(f"[Evidencia] no se pudo encoger {ruta}: {e}")
        return None

    # Con alto/ancho mayor que _PROPORCION_MIRABLE, el canal de visión reduce la captura
    # y el texto se pierde. Subir la densidad no lo arregla.
    _PROPORCION_MIRABLE = 2.2

    # Ancho de banda. Más de ~1.600 px solo gasta bytes; el canal de visión reescala igual.
    # La captura llega a doble densidad: bajarla aquí se ve mejor.
    _ANCHO_DE_BANDA = 1456

    #: Tope de bandas. Si la pagina necesitara mas, las bandas se hacen mas
    #: altas en vez de multiplicarse: el coste queda acotado.
    _MAX_BANDAS = 8

    #: Presupuesto de base64 para TODAS las bandas juntas.
    _MAX_B64_BANDAS = 4 * 1024 * 1024

    def _trozos_para_el_modelo(self, ruta: str):
        """Trozos de la captura que el modelo puede mirar: [(b64, mime, "AxA"), ...], o [].

        Una pieza si ya tiene proporción de pantalla; si es una página muy alta, bandas de arriba
        abajo.
        """
        from io import BytesIO
        import base64 as _b64
        try:
            from PIL import Image
        except Exception:
            return []
        try:
            with Image.open(ruta) as im:
                plana = im.convert("RGB")
                if plana.height <= plana.width * self._PROPORCION_MIRABLE:
                    unico = self._encoger_para_el_modelo(ruta, plana)
                    return [unico] if unico else []

                # Las bandas se solapan: una línea partida justo en el corte no quedaría
                # entera en ninguna de las dos.
                solape = 48
                for ancho_obj in (self._ANCHO_DE_BANDA, 1200, 1000, 800):
                    escala = min(1.0, ancho_obj / float(plana.width))
                    ancho = max(1, int(plana.width * escala))
                    alto = max(1, int(plana.height * escala))
                    lienzo = plana.resize((ancho, alto), Image.LANCZOS)
                    cuantas = min(self._MAX_BANDAS,
                                  max(1, -(-alto // int(ancho * 1.3))))
                    paso = -(-alto // cuantas)
                    trozos, total = [], 0
                    for i in range(cuantas):
                        arriba = max(0, i * paso - (solape if i else 0))
                        abajo = min(alto, (i + 1) * paso)
                        if abajo <= arriba:
                            continue
                        buf = BytesIO()
                        lienzo.crop((0, arriba, ancho, abajo)).save(
                            buf, format="JPEG", quality=80, optimize=True)
                        b64 = _b64.b64encode(buf.getvalue()).decode("ascii")
                        total += len(b64)
                        trozos.append((b64, "image/jpeg",
                                       "%dx%d" % (ancho, abajo - arriba)))
                    if total <= self._MAX_B64_BANDAS and trozos:
                        return trozos
        except Exception as e:
            logger.debug(f"[Evidencia] no se pudo trocear {ruta}: {e}")
        unico = self._encoger_para_el_modelo(ruta)
        return [unico] if unico else []

    @staticmethod
    def _sin_imagenes(history: list, salvo=()) -> list:
        """Historial con los `image_url` cambiados por su texto.

        Así no llegan imágenes al compactador, al checkpoint ni a la sesión guardada.
        Haber mirado una foto se guarda en `MissionAnchor.record_photo`.
        """
        limpio = []
        _ultima_respuesta = max((k for k, m in enumerate(history or [])
                                 if isinstance(m, dict) and m.get("role") == "assistant"), default=-1)
        for i, msg in enumerate(history or []):      # `salvo`: los mensajes que conservan su foto
            partes = msg.get("content") if isinstance(msg, dict) else None
            if i in salvo or not isinstance(partes, list) or not any(
                    isinstance(p, dict) and p.get("type") == "image_url" for p in partes):
                limpio.append(msg)
                continue
            texto = " ".join(str(p.get("text") or "") for p in partes
                             if isinstance(p, dict) and p.get("type") == "text").strip()
            # Solo se conserva la ficha (primera línea). El resto es una orden de mirar ya
            # cumplida.
            ficha = texto.split("\n", 1)[0].strip()
            copia = dict(msg)
            if i > _ultima_respuesta:
                copia["content"] = (
                    (ficha + "\n" if ficha else "")
                    + "[NO LLEGASTE A VER esta captura: el trabajo se interrumpió antes de tu turno. Si la "
                      "necesitas, vuelve a abrir el documento o a tomarla.]")
                limpio.append(copia)
                continue
            copia["content"] = (
                (ficha + "\n" if ficha else "")
                + "[YA MIRASTE esta captura. La imagen se retiró del historial porque pesa megas "
                  "y arrastrarla rompe la compactación; lo que anotaste al mirarla sigue en tu "
                  "respuesta de ese turno. No vuelvas a fotografiar lo mismo si no has cambiado "
                  "el fichero.]"
            )
            limpio.append(copia)
        return limpio

    # Los mensajes con foto no se editan: invalidarían la caché del proveedor.
    # Por eso la foto nace con un texto válido (`_NOTA_FOTO_VIEJA`).
    _MAX_FOTOS_EN_HISTORIAL = 6
    _MAX_B64_EN_HISTORIAL = 8 * 1024 * 1024
    _AVISO_COMPARA = ("\nMás arriba sigue la foto de la versión anterior: COMPÁRALA con esta antes de cambiar "
                      "nada. Si esta no quedó mejor, vuelve a la anterior y deja de mover.")
    _NOTA_FOTO_VIEJA = ("[Si este mensaje ya quedó atrás en tu historial (hay respuestas tuyas después de él), lo que "
                        "trae YA LO MIRASTE en ese turno y lo que viste está en tu respuesta de entonces. Sigue aquí "
                        "para que compares esa versión con la siguiente: no es una tarea pendiente ni hay que volver "
                        "a fotografiar nada.]")

    @staticmethod
    def _firma_de_fichero(ruta: str) -> str:
        """Huella del contenido de un fichero, o "" si no se puede leer."""
        try:
            import hashlib
            with open(ruta, "rb") as f:
                return hashlib.sha1(f.read()).hexdigest()
        except Exception:
            return ""

    @staticmethod
    def _peso_de_fotos(msg) -> int:
        """Los caracteres de base64 que lleva un mensaje en sus imágenes; 0 si no lleva ninguna."""
        partes = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(partes, list):
            return 0
        return sum(len(str((p.get("image_url") or {}).get("url") or "")) for p in partes
                   if isinstance(p, dict) and p.get("type") == "image_url")

    def _con_fotos_recientes(self, history: list, entrante: int = 0) -> list:
        """Devuelve el historial con las fotos que caben; `entrante` son los bytes de la
        foto que entra.

        No edita mensajes con foto: invalidaría la caché del proveedor.
        Al retirar, se quitan todas menos la última.
        """
        pesos = {}
        for i, m in enumerate(history or []):
            w = self._peso_de_fotos(m)
            if w:
                pesos[i] = w
        if not pesos:
            return list(history or [])
        if not self._modelo_del_agente_ve():
            return self._sin_imagenes(history)
        guardar = set(pesos)
        if (len(pesos) + (1 if entrante else 0) > self._MAX_FOTOS_EN_HISTORIAL
                or sum(pesos.values()) + entrante > self._MAX_B64_EN_HISTORIAL):
            ultima = max(pesos)
            guardar = {ultima} if pesos[ultima] + entrante <= self._MAX_B64_EN_HISTORIAL else set()
        if guardar == set(pesos):
            return list(history)
        return self._sin_imagenes(history, salvo=guardar)

    def aviso_de_vaiven(self, target: str) -> str:
        """Devuelve un aviso si el fichero ha vuelto a quedar igual que en un turno
        anterior de la misión; si no, "".

        Las huellas se comparan tras cada escritura.
        En la PC no se ve el disco y no se juzga.
        """
        try:
            if getattr(self, "remote_node", None) is not None:
                return ""
            import hashlib
            ruta = self._resolve_path(target)
            with open(ruta, "rb") as f:
                huella = hashlib.sha256(f.read()).hexdigest()
        except Exception:
            return ""
        estados = self.__dict__.setdefault("_estados_de_fichero", {}).setdefault(os.path.normcase(ruta), [])
        if estados and estados[-1][1] == huella:
            return ""
        previo = next((t for t, h in estados if h == huella), None)
        veces = sum(1 for _, h in estados if h == huella)
        estados.append((int(getattr(self, "_current_turn", 0) or 0), huella))
        del estados[:-12]
        # Revertir un cambio no avisa en código; solo se avisa si se repite. En la fuente de un
        # documento se avisa a la primera.
        de_documento = os.path.splitext(ruta)[1].lower() in (self._EXT_DE_FUENTE_DE_DOCUMENTO - {".py"})
        if veces < (1 if de_documento else 2):
            return ""
        return (f"\n⚠️ VAIVÉN: `{os.path.basename(ruta)}` ha vuelto a quedar EXACTAMENTE como estaba en el turno "
                f"{previo}" + (f" (es la {veces + 1}.ª vez que queda así)" if veces > 1 else "")
                + ". Si es una vuelta atrás deliberada, sigue; si estás probando otra vez lo mismo, quédate con una "
                  "de las dos versiones y no vuelvas a aplicar el cambio que acabas de deshacer.")

    _TIPOS_DE_PAGINACION = frozenset({"page_break", "section_break"})
    _CLAVES_DE_PAGINACION = frozenset({"new_page", "pagina_nueva", "page_break_before", "keep_with_next",
                                       "space_before", "space_after", "antes", "despues",
                                       "spacing_before", "spacing_after"})

    def _aviso_de_recompilar_igual(self, abs_docx: str, json_path: str = "") -> str:
        """Avisa si es la tercera compilación seguida sin más cambio que saltos de página
        y espaciado.

        Compara el JSON entero (texto, organigrama, gráficos, encabezado y estilo).
        Si no se puede leer, no avisa.
        """
        try:
            import hashlib
            with open(self._resolve_path(json_path), encoding="utf-8") as f:
                datos = json.load(f)

            def sin_paginacion(x):
                if isinstance(x, dict):
                    return {k: sin_paginacion(v) for k, v in x.items() if k not in self._CLAVES_DE_PAGINACION}
                if isinstance(x, list):
                    return [sin_paginacion(v) for v in x
                            if not (isinstance(v, dict) and str(v.get("type") or "").lower() in self._TIPOS_DE_PAGINACION)]
                return x
            huella = hashlib.sha256(json.dumps(sin_paginacion(datos), sort_keys=True, ensure_ascii=False)
                                    .encode("utf-8", "ignore")).hexdigest()
        except Exception:
            return ""
        registro = self.__dict__.setdefault("_compilados_iguales", {})
        clave = (os.path.basename(abs_docx).lower() if getattr(self, "remote_node", None) is not None
                 else os.path.normcase(abs_docx))
        previa, veces = registro.get(clave, ("", 0))
        veces = veces + 1 if previa == huella else 1
        registro[clave] = (huella, veces)
        if veces < 3:
            return ""
        return (f"\n⚠️ Es la {veces}.ª compilación de «{os.path.basename(abs_docx)}» con el mismo contenido: en las "
                f"últimas {veces - 1} la especificación solo cambió en saltos de página o espaciado (si cambiaste una "
                "imagen o la plantilla que cita, ignora este aviso). Si lo que ves ya no tiene un defecto que puedas "
                "nombrar, da el Word por bueno y sigue: un hueco al final de una sección no es un defecto.")

    def _modelo_del_agente_ve(self) -> bool:
        """Indica si el modelo del Agente OS acepta imágenes.

        El catálogo no marca visión: vale si es el de `conversational` o `navigate`.
        Si no, no se envía; un `image_url` a solo texto falla el turno.
        """
        try:
            from core.config import get_model_for_role
            mio = str(getattr(self.api, "model", "") or get_model_for_role("os_agent") or "").strip().lower()
            if not mio:
                return False
            con_ojos = {
                str(get_model_for_role("conversational") or "").strip().lower(),
                str(get_model_for_role("navigate") or "").strip().lower(),
            }
            from core.models import modelo_no_ve_imagenes
            if modelo_no_ve_imagenes(mio):
                return False  # Solo texto con certeza; igualar otro rol no cambia eso.
            if mio in (con_ojos - {""}):
                return True
            # Se decide por familia (`modelo_ve_imagenes`, core/models.py): comparar nombres
            # exactos deja fuera modelos que sí miran imágenes.
            from core.models import modelo_ve_imagenes
            return bool(modelo_ve_imagenes(mio))
        except Exception:
            return False

    def _puente_de_la_vista(self, history: list, turn: int) -> list:
        """Pone delante del modelo la captura recién tomada para el turno siguiente.

        Ninguna imagen llega al compactador, al checkpoint ni a la sesión (`_sin_imagenes`).
        Se retira al dejar de caber o al compactar.
        """
        historial = self._con_fotos_recientes(history)
        pendiente = getattr(self, "_captura_para_el_modelo", None)
        self._captura_para_el_modelo = None
        if not pendiente or not self._modelo_del_agente_ve():
            return historial
        try:
            from core.documentos import IMAGENES, MAXIMO_MB, preparar_para_el_modelo
            ruta = pendiente["ruta"]

            # Se trocea una vez, antes de `preparar_para_el_modelo`, si la imagen es aceptable
            # (extensión de imagen, no vacía, bajo su tope). Si no, va la normal.
            try:
                _tamano = os.path.getsize(ruta)
            except OSError:
                _tamano = 0
            trozos = []
            documento = pendiente.get("documento") or ""
            if pendiente.get("rutas"):
                # Las fotos de un documento (`_fotos_para_el_modelo`) ya tienen proporción de
                # pantalla: cada una va de una pieza, sin trocear.
                trozos = [t for t in (self._encoger_para_el_modelo(r) for r in pendiente["rutas"]
                                      if os.path.isfile(r)) if t]
                if not trozos:
                    return historial
            elif (os.path.splitext(ruta)[1].lower() in IMAGENES
                    and 0 < _tamano <= MAXIMO_MB * 1024 * 1024):
                trozos = self._trozos_para_el_modelo(ruta)
            if not trozos:
                doc = preparar_para_el_modelo(ruta)
                if doc.get("clase") != "imagen" or not doc.get("imagenes"):
                    return historial
                img = doc["imagenes"][0]
                b64 = img.get("b64") or ""
                if len(b64) > self._MAX_B64_CAPTURA:
                    console.print(
                        f"[dim]👁️ La captura {pendiente['nombre']} pesa {len(b64) // 1024} KB en base64, no cabe "
                        f"(tope {self._MAX_B64_CAPTURA // 1024} KB) y no se pudo preparar.[/dim]")
                    return historial
                trozos = [(b64, img.get("mime") or "image/png", "%s" % (img.get("medida") or "original"))]

            kb = sum(len(t[0]) for t in trozos) // 1024
            # Hace sitio para la foto que entra. Si la versión anterior de lo mismo sigue
            # en el historial, se le pide al modelo que compare.
            historial = self._con_fotos_recientes(historial, entrante=kb * 1024)
            # La versión anterior se busca por firma de contenido, no por nombre: un zoom o
            # la captura de otra página pueden llamarse igual.
            _firmas = {k: v for k, v in (pendiente.get("firmas") or {}).items() if v}
            _fotografiadas = self.__dict__.setdefault("_version_fotografiada", {})
            if documento:
                _busca = next((n_ for n_, f_ in _firmas.items() if _fotografiadas.get(n_) not in (None, f_)), "")
            else:
                _busca = f"`{pendiente['nombre']}` de {pendiente['url']} — turno" if pendiente.get("url") else ""
            _previa = ""
            if _busca and any(self._peso_de_fotos(m) and _busca in str(m["content"][0].get("text") or "")
                              for m in historial):
                _previa = self._AVISO_COMPARA
            if len(trozos) > 1 and not documento:
                aviso = (f"\nVa en {len(trozos)} trozos, de arriba abajo, porque la página es "
                         f"{len(trozos)} veces más alta que ancha y entera no se leería. "
                         f"Son la MISMA captura: míralos todos antes de opinar.")
            else:
                aviso = ""

            texto_foto = ""
            if documento:
                # Un .docx ya revisado en la misión (`_docx_revisado`) no repasa sus páginas.
                # Uno abierto con abrir_documento se mira entero.
                _docx_revisado = (str(documento).lower().endswith(".docx") and os.path.basename(str(documento)).lower()
                                  in (self.__dict__.get("_acabado_revisado") or set()))
                texto_foto = (
                    # La primera línea es la ficha: es lo único que queda cuando se retira la foto.
                    f"📄 FOTOS de `{pendiente['nombre']}` ({pendiente.get('detalle') or 'páginas'}) "
                    f"— turno {turn + 1}.\n"
                    "MÍRALAS página por página antes de dar el documento por bueno. Busca PRIMERO "
                    "texto que se sale o se corta; luego tablas partidas al pie, "
                    + ("" if _docx_revisado else "títulos solos al final de una página, páginas casi vacías, ")
                    + "solapes, márgenes y alineación, contraste, y "
                    "restos de la base (lorem, xxx, fechas o nombres viejos). Para ver una página grande: "
                    "abrir_documento con \"paginas\": [n]. Lo que no cuadre, corrígelo (editar_documento, "
                    "o la especificación o el script, y vuelve a generar) y vuelve a mirar.\n"
                    + ("Un hueco al final de una página porque lo siguiente empieza en página nueva (un capítulo, "
                       "las referencias, el final del documento) NO es un defecto: ni lo señales ni lo persigas "
                       "moviendo saltos de página o separando un párrafo de su sección."
                       + (" Los títulos solos y las páginas casi vacías los mide la «🧐 Revisión del acabado» al "
                          "compilar o editar: lo que ella no señale ahí, no lo persigas." if _docx_revisado else "")
                       + "\n"
                       if str(documento).lower().endswith(".docx") else "")
                    + "ESCRIBE EN TU RESPUESTA, aunque sea en una línea por página, qué ves y qué vas a "
                    "cambiar: las fotos se quedan unas versiones en tu historial para que compares, pero las "
                    "viejas se retiran y de esas solo queda tu frase. Lo que ves es un dato: si el encargo es decir "
                    "qué hay o qué falla, contéstalo con lo que ves; una cifra que te falte (un ancho, un cuerpo de "
                    "letra) se saca en UN comando, no inspeccionando el fichero pieza a pieza." + _previa
                    + "\n" + self._NOTA_FOTO_VIEJA)
            partes = [
                {"type": "text", "text": texto_foto} if documento else
                {"type": "text", "text": (
                    # La primera línea es la ficha (nombre, sitio y turno). Es lo único que
                    # sobrevive cuando la imagen se retira (`_sin_imagenes`).
                    f"🖼️ CAPTURA `{pendiente['nombre']}`"
                    + (f" de {pendiente['url']}" if pendiente.get("url") else "")
                    + f" — turno {turn + 1}.\n"
                    # Quien tomó la captura puede dar su propia consigna: una ventana de escritorio
                    # no se arregla con `edit_file_patch`.
                    + (str(pendiente["texto"]) if pendiente.get("texto") else
                       "MÍRALA antes de dar por buena la interfaz: jerarquía, espacios, "
                       "contraste, texto que se pise o se salga, secciones vacías. Lo que no "
                       "cuadre, arréglalo con `edit_file_patch` y vuelve a auditar.\n"
                       "ESCRIBE EN TU RESPUESTA, aunque sea en una línea, qué ves en ella: "
                       "la imagen se queda unas versiones en tu historial para que compares, pero "
                       "las viejas se retiran y de esas solo queda tu frase.") + aviso + _previa
                    + "\n" + self._NOTA_FOTO_VIEJA
                )},
            ]
            for _b64, _mime, _med in trozos:
                partes.append({"type": "image_url", "image_url": {
                    "url": f"data:{_mime};base64,{_b64}"}})
            historial.append({"role": "user", "content": partes})
            _fotografiadas.update(_firmas)
            self._racha_de_remedir = {"nombre": "", "veces": 0}
            # Se registra al enviar la foto, no al capturarla.
            # Una foto que no llegó a viajar no cuenta como mirada.
            ancla = getattr(self, "mission_anchor", None)
            if ancla is not None:
                ancla.record_photo(pendiente["nombre"], pendiente.get("url") or "", turn + 1)
            if documento:
                # La puerta de documentos de `done` comprueba qué versión de cada documento
                # se ha mirado (su mtime en ese momento).
                ev = getattr(self, "_evidencia", None)
                if ev is not None:
                    # Si la evidencia trae la lista de documentos, manda aunque esté vacía (no
                    # marca ninguno). Sin esa clave se usa el documento único con su mtime.
                    _lista_docs = pendiente.get("documentos")
                    for _doc, _mtime in (_lista_docs if _lista_docs is not None
                                         else [(documento, pendiente.get("mtime") or 0)]):
                        ev.setdefault("documentos_mirados", {})[_doc] = _mtime
            console.print(
                f"[dim]👁️ {pendiente['nombre']} puesta delante del modelo para el turno "
                f"{turn + 1}: {len(trozos)} trozo(s) de {trozos[0][2]}, {kb} KB en base64.[/dim]")
        except Exception as e:
            logger.warning(f"[Puente de la vista] No se pudo adjuntar la captura: {e}")
        return historial

    _MAX_BLOQUEOS_POR_PUERTA = 2

    def _tope_de_puerta(self, puerta: str) -> Optional[int]:
        """Veces que una puerta bloquea el `done`; None si no tiene tope.

        Solo `web` no tiene tope, mientras no se llame a `inspect_web`.
        Si se llamó y falta la auditoría, la misión sale incompleta.
        """
        # Solo aplica si el agente puede llamar a `inspect_web`.
        # El manifiesto puede quitarle esa herramienta (`_fuera_de_la_despensa`).
        if (puerta == "web" and not (getattr(self, "_evidencia", {}) or {}).get("intentos_web")
                and not self._fuera_de_la_despensa("inspect_web")):
            return None
        # Si el último intento lo paró un permiso (el modo, un «no» del usuario o nadie que lo dé),
        # la compilación tiene tope 1: repetir no lo arregla.
        if puerta == "compilacion" and self._compilacion_sin_permiso():
            return 1
        return self._MAX_BLOQUEOS_POR_PUERTA

    def _evidencia_faltante_para_done(self, summary: str) -> list:
        """Puertas de `done` por forma del proyecto que siguen sin cerrarse (y aún bloquean)."""
        try:
            from os_agent import mission_phases as _fases
            from os_agent.mission_phases import evidencia_faltante, resumen_declara_auditoria
            # Los símbolos nuevos se piden con getattr y no con import: un import que falle
            # vaciaría la lista y `done` se quedaría sin ninguna puerta.
            resumen_declara_revision = getattr(_fases, "resumen_declara_revision", None)
            forma = self._forma_de_la_mision()
            estado, _ = self._estado_mision(self._current_turn)
            # La auditoría cuenta si la habilidad se cargó y el resumen trae el bloque.
            if forma.requiere_auditoria and not estado.auditoria_hecha:
                cargada = "security_audit" in (getattr(self, "_loaded_skill_ids", set()) or set()) \
                    or "security_audit" in (getattr(self, "_skills_usadas", []) or [])
                if cargada and resumen_declara_auditoria(summary):
                    self._evidencia["auditoria_hecha"] = True
                    estado.auditoria_hecha = True
            # La revisión de entrega cuenta igual: habilidad cargada y bloque en el resumen. Solo
            # el bloque es una frase; solo la habilidad, no leerla.
            if (resumen_declara_revision is not None
                    and getattr(forma, "requiere_revision_entrega", False)
                    and not getattr(estado, "revision_hecha", False)):
                cargada_rev = "security_web_audit" in (getattr(self, "_loaded_skill_ids", set()) or set()) \
                    or "security_web_audit" in (getattr(self, "_skills_usadas", []) or [])
                if cargada_rev and resumen_declara_revision(summary):
                    self._evidencia["revision_hecha"] = True
                    estado.revision_hecha = True
            self._anotar_referencias(forma, estado, summary)
            faltan = evidencia_faltante(forma, estado, summary)
            if self._es_encargo_de_instalar():
                # Instalar o descargar no cuenta como construir.
                # Lo bajado (paquetes, .html, PDF o servidor del fabricante)
                # no es web ni documento de la misión.
                faltan = [(p, m) for p, m in faltan
                          if p not in ("ejecucion", "pruebas", "web", "pedido", "imagenes", "documento", "auditoria",
                                       "revision", "referencias")]
            bloqueos = getattr(self, "_bloqueos_done", {}) or {}
            siguen = []
            for p, m in faltan:
                tope = self._tope_de_puerta(p)
                if tope is None or bloqueos.get(p, 0) < tope:
                    siguen.append((p, m))
            self._puertas_sin_evaluar = ""
            return siguen
        except Exception as e:
            logger.warning(f"[Puertas de done] No se pudo evaluar la evidencia: {e}")
            # No bloquea, pero deja constancia en `_puertas_sin_evaluar`, que lee
            # `_puertas_saltadas`. Devolver [] abriría todas las puertas sin rastro.
            self._puertas_sin_evaluar = f"{type(e).__name__}: {e}"
            return []

    def _tareas_pendientes_para_done(self) -> list:
        """Comprueba si quedan tareas pendientes en todo_store antes de permitir done."""
        if (getattr(self, "_bloqueos_done", {}) or {}).get("tareas_pendientes", 0) >= 1:
            return []
        try:
            from core.todo_store import TodoStore, PENDING, IN_PROGRESS
            store = TodoStore.for_orchestrator(self)
            if not store.items:
                return []
            return [i.content for i in store.items if i.status in (PENDING, IN_PROGRESS)]
        except Exception:
            return []

    # Compiladores de ofimática cuyo resultado queda en el historial del diálogo.
    _COMPILADORES = frozenset({
        "COMPILE_JSON_TO_DOCX", "COMPILE_HTML_TO_PDF",
        "COMPILE_JSON_TO_XLSX", "COMPILE_YAML_TO_PPTX", "COMPILE_DOCX_TO_PDF",
    })

    def _compilacion_sin_documento(self) -> str:
        """Devuelve el último fallo de compilación si ninguna compilación de la misión salió bien;
        '' si no.

        Cubre los cuatro compiladores de ofimática.
        """
        errores = []
        # El último intento de sacar un PDF manda: si la conversión del Word falló,
        # el PDF no existe aunque el Word compilara antes.
        for hist_entry in reversed(getattr(self, "_last_dialogue_history", []) or []):
            if hist_entry.get("comando") in ("COMPILE_DOCX_TO_PDF", "COMPILE_HTML_TO_PDF"):
                inicio_pdf = str(hist_entry.get("resultado", "") or "").lstrip()
                if hist_entry.get("comando") == "COMPILE_DOCX_TO_PDF" and inicio_pdf.startswith("[ERROR"):
                    return str(hist_entry.get("resultado", ""))
                if inicio_pdf.startswith(("[SUCCESS]", "[ERROR")):
                    break
        for hist_entry in reversed(getattr(self, "_last_dialogue_history", []) or []):
            cmd = hist_entry.get("comando", "")
            res = str(hist_entry.get("resultado", "") or "")
            if cmd in self._COMPILADORES:
                # Se compara por prefijo: una ruta puede contener «FALLOS» y daría un fallo falso.
                # Sin `[SUCCESS]` ni `[ERROR` no decide.
                inicio = res.lstrip()
                if inicio.startswith("[SUCCESS]"):
                    return ""
                if inicio.startswith("[ERROR"):
                    errores.append(res)
        return errores[0] if errores else ""

    def _compilacion_sin_permiso(self) -> str:
        """Devuelve quién impidió el último intento de compilar («modo», «usuario» o «aparcada»); ''
        si no fue por un permiso.

        Un permiso no se corrige cambiando la especificación.
        """
        for hist_entry in reversed(getattr(self, "_last_dialogue_history", []) or []):
            if hist_entry.get("comando", "") in self._COMPILADORES:
                return hist_entry.get("sin_permiso", "") or ""
        return ""

    def _falta_declarar_entregable(self, tc_args: dict) -> bool:
        """`done` sin `entregable`, con ficheros escritos, y todavía sin preguntar."""
        if "entregable" in (tc_args or {}):
            return False
        if (getattr(self, "_bloqueos_done", {}) or {}).get("entregable", 0) >= 1:
            return False
        return self._archivos_escritos() > 0

    # Extensiones que cuentan como paquete: lo que se sube o se manda, no lo que solo se usa.
    _EXT_DE_PAQUETE = (".tar", ".zip", ".tgz", ".gz", ".bz2", ".xz", ".7z", ".rar")
    # Se busca sin tildes y en minúsculas.
    _RE_ENCARGO_DE_SUBIR = re.compile(
        r"(?<![a-z])(?:scp|rsync|sftp|sub(?:e|ir|irlo|elo|ida)|despleg\w*|desplieg\w*|sincroniz\w*"
        r"|transfier\w*|transferir\w*|deploy\w*)(?![a-z])")
    _RE_PIDE_RECIBIRLO = re.compile(
        r"(?<![a-z])(?:(?:mand|envi|entreg|pas)a(?:me|le|selo|melo|rlo|rselo)|dame|descarg\w*|enlace|link)(?![a-z])")

    # Encargos de hacer algo en una máquina (instalar, descargar), no de construir.
    _RE_ENCARGO_DE_INSTALAR = re.compile(
        r"(?<![a-z])(?:instal\w*|desinstal\w*|descarg\w*)(?![a-z])")
    # Verbos de construir en imperativo o infinitivo. Las formas descriptivas
    # («creado», «generando») no cuentan.
    _VERBOS_DE_CREAR = (
        r"crea|crear|creame|crealo|creala|creen|haz|hazme|hacer|hacerme|desarroll\w*|construy\w*|construir\w*"
        r"|programar|programame|programalo|genera|generar|generame|generalo|escribe|escribir|escribeme|escribelo"
        r"|redact\w*|arregl\w*|corrig\w*|modific\w*|implement\w*|anad\w*|agreg\w*|incorpor\w*")
    # Obras que solo se construyen. Son palabras completas: «funciona» no es «función»,
    # pero «funcionalidad» sí.
    _OBRAS_SIEMPRE = r"codigo|funcion(?:es|al\w*)?|endpoint\w*|componente\w*"
    # Obras que se instalan o se construyen. Solo cuentan como construcción detrás de un verbo
    # de crear: «instala la app» es instalar; «haz una app», crear.
    _OBRAS_CON_VERBO = (r"script\w*|documento\w*|informe\w*|pagina\w*|web\w*|aplicacion\w*|app|apps|programa\w*"
                        r"|presentacion\w*|word|excel|pdf")
    _RE_ENCARGO_DE_CREAR = re.compile(
        r"(?<![a-z])(?:" + _VERBOS_DE_CREAR + r"|" + _OBRAS_SIEMPRE + r")(?![a-z])")
    _RE_CREAR_OBRA = re.compile(
        r"(?<![a-z])(?:" + _VERBOS_DE_CREAR + r")\s+(?:[a-z0-9]+\s+){0,3}(?:" + _OBRAS_CON_VERBO + r")(?![a-z])")
    # La cláusula de prueba («… y comprueba que funciona») no pide construir nada.
    # Termina en un signo o donde empieza otro encargo.
    _RE_CLAUSULA_DE_PRUEBA = re.compile(
        r"(?<![a-z])(?:comprueb\w*|comprobar\w*|verific\w*|asegur\w*|confirm\w*|prueba|probar\w*)"
        r"(?:\s+(?:de|si|que|bien))*\s+")
    _RE_FIN_DE_CLAUSULA = re.compile(
        r"[.;,:]|\s(?:y|e|luego|despues|tambien)\s+(?=(?:" + _VERBOS_DE_CREAR + r")(?![a-z]))")

    @classmethod
    def _sin_clausulas_de_prueba(cls, encargo: str) -> str:
        """Devuelve el encargo sin sus cláusulas de prueba («y comprueba que funciona»)."""
        partes, i = [], 0
        while True:
            m = cls._RE_CLAUSULA_DE_PRUEBA.search(encargo, i)
            if not m:
                partes.append(encargo[i:])
                return " ".join(partes)
            partes.append(encargo[i:m.start()])
            fin = cls._RE_FIN_DE_CLAUSULA.search(encargo, m.end())
            if not fin:
                return " ".join(partes)
            i = fin.start()

    def _es_encargo_de_instalar(self) -> bool:
        """Pide instalar o descargar; no construir."""
        encargo = _sin_tildes(getattr(getattr(self, "mission_anchor", None), "objetivo", "") or "").lower()
        if not self._RE_ENCARGO_DE_INSTALAR.search(encargo):
            return False
        pedido = self._sin_clausulas_de_prueba(encargo)
        return not (self._RE_ENCARGO_DE_CREAR.search(pedido) or self._RE_CREAR_OBRA.search(pedido))

    def _entregable_de_transporte(self, tc_args: dict) -> str:
        """Devuelve el paquete entregable de un encargo de subir, o "".

        Solo para paquetes (.tar, .zip…) cuya entrega aún no se ha preguntado al usuario. Lo
        entregable lo dice `core/entrega.py`.
        """
        if (getattr(self, "_bloqueos_done", {}) or {}).get("entregable_transporte", 0) >= 1:
            return ""
        declarado = str((tc_args or {}).get("entregable") or "").strip()
        encargo = _sin_tildes(getattr(getattr(self, "mission_anchor", None), "objetivo", "") or "")
        if self._es_encargo_de_instalar() and declarado and not self._RE_PIDE_RECIBIRLO.search(
                re.sub(r"(?<![a-z])descarg\w*", "", encargo.lower())):
            # Instalar no lleva entregable: se pregunta una vez y decide el usuario.
            return declarado.split(",")[0].strip()
        paquetes = [p.strip() for p in declarado.split(",")
                    if p.strip().lower().endswith(self._EXT_DE_PAQUETE)]
        if not paquetes:
            return ""
        if not self._RE_ENCARGO_DE_SUBIR.search(encargo) or self._RE_PIDE_RECIBIRLO.search(encargo):
            return ""
        return paquetes[0]

    def _archivos_escritos(self, total: bool = False) -> int:
        """Cuenta los ficheros que escribió esta misión; con `total`, los del proceso.

        `files_written` es compartido: se resta `_escritos_al_empezar`.
        Lo escrito por otro agente con el mismo cliente cuenta.
        """
        try:
            _tracker = getattr(self, "tracker", None) or getattr(getattr(self, "api", None), "tracker", None)
            escritos = int(getattr(_tracker, "files_written", 0) or 0)
        except Exception:
            return 0
        if total:
            return escritos
        return max(0, escritos - int(getattr(self, "_escritos_al_empezar", 0) or 0))

    def _lineas_de_workspace(self) -> tuple:
        """Devuelve las líneas de workspace del parte: ` - Workspace: ...` y
        ` - Workspace remoto/Nodo remoto: ...`.

        Formato fijo: lo lee `conversational_loop._reenviar_archivos_si_corresponde`.
        """
        linea_workspace = f" - Workspace: {os.path.basename(self.workspace_dir)}\n"
        if self.manifiesto is not None:
            # Ruta relativa a la raíz del proyecto; el nombre base del directorio no sirve.
            try:
                linea_workspace = " - Workspace: " + os.path.relpath(
                    self.workspace_dir, self.project_root).replace("\\", "/") + "\n"
            except ValueError:
                pass
        linea_remota = ""
        _nodo_r = getattr(self, "remote_node", None)
        if _nodo_r is not None:
            try:
                from core.node_manager import bajo_el_workspace
                _sub = (getattr(self, "_remote_subdir", "") or "").strip().strip("/\\")
                _ws_r = bajo_el_workspace(_nodo_r, "", "~/.atlas/workspace")
                _ruta_r = bajo_el_workspace(_nodo_r, _sub, "~/.atlas/workspace")
                # No usar os.path.basename: en el VPS (posixpath) no separa rutas de Windows.
                _ultimo = re.split(r"[\\\\/]", _ws_r)[-1] or "proyecto"
                linea_workspace = f" - Workspace: {_sub or _ultimo}\n"
                linea_remota = (f" - Workspace remoto: {_ruta_r}\n"
                                f" - Nodo remoto: {_nodo_r.node_id}\n")
            except Exception:
                pass
        return linea_workspace, linea_remota

    def _entregable_sin_resolver(self) -> str:
        """Devuelve por qué no se puede empaquetar lo declarado en `done(entregable=...)`, o "".

        Usa las reglas de `core/entrega.que_entregar`. Una misión en la PC la resuelve el
        Sentinel.
        """
        declarado = (getattr(self, "entregable_declarado", None) or "").strip()
        if not declarado or getattr(self, "remote_node", None) is not None:
            return ""
        try:
            from core import entrega
            pedido = entrega.entregable_del_parte(self._linea_de_entregable() + self._lineas_de_workspace()[0])
            if not pedido:
                return ""
            resuelto = entrega.que_entregar(pedido)
        except Exception as e:
            logger.warning(f"[Entregable] No se pudo comprobar lo declarado en done: {e}")
            return ""
        if resuelto["motivo"]:
            return resuelto["motivo"]
        if resuelto["faltan"]:
            return "nombra cosas que no encuentro en el disco: " + ", ".join(resuelto["faltan"])
        return ""

    def _linea_de_entregable(self) -> str:
        """Línea ` - Entregable: ...` del resumen, que lee `core/entrega`; sin ella no hay entrega.

        Sin `done(entregable=...)`, el entregable son los documentos compilados.
        """
        declarado = (getattr(self, "entregable_declarado", None) or "").strip()
        if declarado:
            return f" - Entregable: {declarado}\n"
        if getattr(self, "entregable_declarado", None) == "":
            return ""      # dijo expresamente que no hay nada que entregar
        docs = self._documentos_para_entregar()
        if docs:
            return " - Entregable: " + ", ".join(os.path.basename(d) for d in docs) + "\n"
        return ""

    def _documentos_para_entregar(self) -> list:
        """Documentos que van al usuario, uno por cadena de versiones: solo el último.

        Incluye compilados, editados y los que deja un script de la misión.
        """
        docs = [os.path.abspath(d) for d in (getattr(self, "documentos_generados", None) or [])
                if os.path.isfile(d)]
        try:
            if not self._sin_carpeta_que_mirar():
                from os_agent import mission_phases as _fases
                de_la_mision = getattr(_fases, "documentos_de_la_mision", None)
                if de_la_mision is not None:
                    estado, _ = self._estado_mision(self._current_turn)
                    for ruta in de_la_mision(self._forma_de_la_mision(), estado):
                        if os.path.abspath(ruta) not in docs:
                            docs.append(os.path.abspath(ruta))
        except Exception as e:
            logger.debug(f"[Entregable] no se pudieron mirar los documentos de la carpeta: {e}")
        # Una ruta sustituida vuelve a contar si su fichero cambió después de la sustitución:
        # la versión nueva puede haber recibido el nombre del original.
        from os_agent.mission_phases import versiones_sustituidas, sigue_sustituida
        sustituidas = versiones_sustituidas((getattr(self, "_evidencia", {}) or {}).get("documentos_reemplazados"))
        return [d for d in docs if not sigue_sustituida(d, os.path.getmtime(d), sustituidas)]

    def _aviso_de_disco_en_la_pc(self) -> str:
        """Aviso para una misión en la PC que escribió ficheros; "" si no escribió nada.

        Esa misión no pasa por las puertas que leen el proyecto (`_sin_carpeta_que_mirar`). No
        cuenta como puerta saltada.
        """
        try:
            if getattr(self, "remote_node", None) is not None and self._archivos_escritos() > 0:
                return ("Nota: no se evaluaron las puertas que leen el proyecto (ejecución, pruebas, web, "
                        "imágenes, auditoría): la misión corrió en la PC y su disco no se ve desde aquí")
        except Exception:
            pass
        return ""

    def _busquedas_cortadas_por_salida(self) -> tuple:
        """Devuelve (cortadas sin resultados, cortadas con resultados) por comando.

        La marca `con_resultados` la pone `tool_registry._anotar_busqueda_cortada`; sin ella
        cuenta como sin resultados. Nunca lanza.
        """
        sin_nada, con_algo = [], []
        try:
            cortadas = getattr(self, "_busquedas_cortadas", {}) or {}
            for cmd, info in (cortadas.items() if isinstance(cortadas, dict) else []):
                (con_algo if isinstance(info, dict) and info.get("con_resultados") is True else sin_nada).append(cmd)
        except Exception:
            pass
        return sin_nada, con_algo

    def _tope_de_la_busqueda(self) -> int:
        """Veces que `done` frena por búsquedas cortadas: el tope normal si alguna no sacó nada; una
        si todas sacaron algo (no pendiente, salvo que el agente diga que es todo); 0 si no queda
        ninguna.
        """
        sin_nada, con_algo = self._busquedas_cortadas_por_salida()
        if sin_nada:
            return self._MAX_BLOQUEOS_POR_PUERTA
        return 1 if con_algo else 0

    def _puertas_saltadas(self) -> list:
        """Las puertas que bloquearon el máximo de veces y se dejaron pasar."""
        saltadas = []
        try:
            bloqueos = getattr(self, "_bloqueos_done", {}) or {}
            # Las puertas de forma leen disco y brújula y pueden fallar.
            # Las de abajo no: si cayeran, la misión se cerraría sin avisar.
            try:
                from os_agent.mission_phases import evidencia_faltante
                forma = self._forma_de_la_mision()
                estado, _ = self._estado_mision(self._current_turn)
                # Mismo tope que el guardián; sin tope, una puerta nunca se salta.
                # Usa el resumen del `done`: sin él, saldría «SIN VERIFICAR».
                self._anotar_referencias(forma, estado, getattr(self, "_ultimo_resumen_de_done", "") or "")
                for p, m in evidencia_faltante(forma, estado, getattr(self, "_ultimo_resumen_de_done", "") or ""):
                    tope = self._tope_de_puerta(p)
                    if tope is not None and bloqueos.get(p, 0) >= tope:
                        _primera = re.split(r'\.(?:\s|$)', m, maxsplit=1)[0]  # No corta a mitad de una ruta.
                        saltadas.append(f"{p}: {_primera}")
                fallo_de_forma = getattr(self, "_puertas_sin_evaluar", "") or ""
            except Exception as e:
                logger.warning(f"[Puertas de done] No se pudieron repasar las puertas de forma: {e}")
                fallo_de_forma = f"{type(e).__name__}: {e}"
            if fallo_de_forma:
                # Una puerta que no se puede evaluar no se cierra: llega al resumen («SIN
                # VERIFICAR») y a `ultima_mision_incompleta`.
                saltadas.append("puertas de forma: no se pudieron evaluar ("
                                + " ".join(fallo_de_forma.split())[:160] + ")")
            if bloqueos.get("web_anomalias", 0) >= self._MAX_BLOQUEOS_POR_PUERTA:
                saltadas.append("web: la auditoría encontró fallos que no se llegaron a corregir")
            if bloqueos.get("encargo", 0) >= self._MAX_BLOQUEOS_POR_PUERTA:
                # Un rechazo del encargo bloquea dos veces; a la tercera pasa y la entrega avisa de
                # lo que falta.
                _motivo = (getattr(self, "_ultimo_rechazo_encargo", "") or "").strip()
                saltadas.append("encargo: lo entregado no cubre todo lo que se pidió"
                                + (f" ({_motivo[:200]})" if _motivo else ""))
            _fallos = getattr(self, "_unresolved_command_failures", {}) or {}
            if _fallos and bloqueos.get("comandos", 0) >= self._MAX_BLOQUEOS_POR_PUERTA:
                saltadas.append("comandos con fallo no re-ejecutados en verde: "
                                + "; ".join(list(_fallos.keys())[:3]))
            # Solo cuentan las cortadas sin resultados; con resultados frenan una vez.
            # Sin el campo no se llama al método: cortaría las puertas siguientes.
            _sin_nada = (self._busquedas_cortadas_por_salida()[0]
                         if (getattr(self, "_busquedas_cortadas", None) or {}) else [])
            if _sin_nada and bloqueos.get("busqueda", 0) >= self._MAX_BLOQUEOS_POR_PUERTA:
                saltadas.append("búsqueda cortada por el plazo, no se miró todo: "
                                + "; ".join(str(c)[:120] for c in _sin_nada[:3]))
            if bloqueos.get("acabado_pptx", 0) >= self._MAX_BLOQUEOS_POR_PUERTA:
                _acabado = self._acabado_que_frena()
                if _acabado:
                    _es_word = str(_acabado[0]).split(" ")[0].lower().endswith(".docx")
                    saltadas.append(("documento: se entrega con fallos de acabado (" if _es_word else
                                     "presentación: se entrega con fallos de acabado (") + "; ".join(_acabado[:3])[:200] + ")")
            if bloqueos.get("entregable_roto", 0) >= self._MAX_BLOQUEOS_POR_PUERTA:
                _motivo_entrega = self._entregable_sin_resolver()
                if _motivo_entrega:
                    saltadas.append("entregable: lo declarado no se puede empaquetar ("
                                    + " ".join(_motivo_entrega.split())[:160] + ")")
            if bloqueos.get("compilacion", 0) >= self._tope_de_puerta("compilacion"):
                _sin_documento = self._compilacion_sin_documento()
                if _sin_documento:
                    if self._compilacion_sin_permiso() == "aparcada":
                        _sin_documento = "el último intento quedó aparcado, pendiente de que el usuario lo autorice"
                    saltadas.append("compilación: el documento no se llegó a generar ("
                                    + " ".join(_sin_documento.split())[:160] + ")")
            return saltadas
        except Exception:
            return saltadas

    def _indice_de_lo_entregado(self) -> str:
        """Evidencia de la misión: el árbol de ficheros en disco y lo que muestra el navegador.

        Devuelve "" si no hay nada que mirar (la puerta se salta). Sin texto del agente: solo
        disco y pantalla.
        """
        from os_agent.mission_phases import _DIRS_IGNORADOS, _MAX_PROFUNDIDAD
        raiz = self.workspace_dir
        if self._sin_carpeta_que_mirar() or not os.path.isdir(raiz):
            return ""

        _TOPE = 400
        ficheros, total = [], 0
        for actual, dirs, files in os.walk(raiz):
            rel_dir = os.path.relpath(actual, raiz)
            prof = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
            dirs[:] = [d for d in dirs if d not in _DIRS_IGNORADOS and not d.startswith(".")]
            if prof >= _MAX_PROFUNDIDAD:
                dirs[:] = []
            for nombre in files:
                if nombre.startswith("."):
                    continue
                try:
                    tam = os.path.getsize(os.path.join(actual, nombre))
                except OSError:
                    continue
                total += tam
                rel = os.path.join(rel_dir, nombre) if rel_dir != "." else nombre
                ficheros.append((rel.replace("\\", "/"), tam))
            if len(ficheros) > _TOPE:
                break
        if not ficheros:
            return ""

        ficheros.sort()
        partes = [
            f"ÁRBOL DE FICHEROS DEL PROYECTO «{os.path.basename(os.path.abspath(raiz))}» "
            f"(leído del disco): {len(ficheros)} fichero(s), {total // 1024} KB en total."
        ]
        # Lista los 60 primeros ficheros por ruta; si hay más, añade los 8 mayores, que suelen
        # indicar dónde está el trabajo real.
        for rel, tam in ficheros[:60]:
            partes.append(f"  - {rel} ({tam} bytes)")
        if len(ficheros) > 60:
            gordos = sorted(ficheros, key=lambda p: -p[1])[:8]
            partes.append(f"  ... y {len(ficheros) - 60} fichero(s) más. Los mayores: "
                          + ", ".join(f"{r} ({t} bytes)" for r, t in gordos))

        dom = getattr(self, "_indice_dom_web", None)
        if isinstance(dom, dict):
            partes.append("")
            partes.append("LA PÁGINA, TAL COMO LA PINTÓ EL NAVEGADOR EN LA ÚLTIMA AUDITORÍA "
                          "(esto es lo que se VE, con el JavaScript ya ejecutado):")
            partes.append(f"  - URL: {dom.get('url') or 'desconocida'}")
            partes.append(f"  - Texto visible de verdad: {dom.get('caracteres_texto', 0)} caracteres"
                          + ("  ⚠️ CUERPO VACÍO" if dom.get("cuerpo_vacio") else ""))
            partes.append(f"  - Encabezados ({len(dom.get('encabezados') or [])}): "
                          + (", ".join(dom.get("encabezados") or []) or "ninguno"))
            partes.append(f"  - Botones y acciones ({len(dom.get('botones') or [])}): "
                          + (", ".join(dom.get("botones") or []) or "ninguno"))
            partes.append(f"  - Secciones con contenido ({len(dom.get('secciones') or [])}): "
                          + (", ".join(dom.get("secciones") or []) or "ninguna"))
            partes.append(f"  - Formularios: {dom.get('formularios', 0)} | inputs: {dom.get('inputs', 0)}"
                          f" | tablas: {dom.get('tablas', 0)} | imágenes: {dom.get('imagenes', 0)}"
                          f" | enlaces: {dom.get('enlaces', 0)}")
            probadas = dom.get("secciones_probadas") or []
            if probadas:
                partes.append("  - Secciones que se pulsaron de verdad: " + "; ".join(
                    f"{s.get('label')} {'se abrió' if s.get('visible') else 'NO se abrió'}"
                    f" ({s.get('chars', 0)} caracteres)" for s in probadas))
                # Avisa si varias secciones pulsadas dejan la pantalla con exactamente el mismo
                # texto:
                # la navegación no cambia nada.
                _medidas = {s.get("chars", 0) for s in probadas}
                if len(probadas) >= 2 and len(_medidas) == 1:
                    partes.append(
                        f"  - ⚠️ CONTRADICCIÓN MEDIDA: se pulsaron {len(probadas)} secciones y las "
                        f"{len(probadas)} dejan la pantalla EXACTAMENTE con el mismo texto "
                        f"({probadas[0].get('chars', 0)} caracteres). Navegar entre ellas no cambia "
                        f"nada de lo que se ve: lo que haya escrito en los ficheros de esos módulos "
                        f"NO llega a la pantalla.")
        else:
            partes.append("")
            partes.append("LA PÁGINA, SEGÚN EL NAVEGADOR: no se auditó ninguna página en esta "
                          "misión. (De que se auditara o no se ocupa OTRA puerta, no esta: "
                          "no lo cuentes como algo que falte.)")

        ev = getattr(self, "_evidencia", {}) or {}
        otras = []
        if ev.get("pruebas_ok"):
            otras.append("una tanda de pruebas terminó en verde")
        if ev.get("pruebas_fallidas"):
            otras.append("la última tanda de pruebas terminó en rojo")
        if ev.get("servidor_ejecutado"):
            otras.append("un servidor llegó a arrancar")
        if int(ev.get("imagenes_generadas") or 0):
            otras.append(f"{int(ev['imagenes_generadas'])} imagen(es) generadas con generate_image")
        # Indica por cada documento si su última versión llegó a verse (sus imágenes se enviaron al
        # modelo). El juez solo ve si alguien lo miró.
        mirados = ev.get("documentos_mirados") or {}
        docs = []
        for d in self._documentos_para_entregar()[:6]:
            visto = mirados.get(os.path.abspath(d))
            docs.append(os.path.basename(d) + (" (mirado)" if visto is not None
                                               and float(visto) >= os.path.getmtime(d) - 1 else " (sin mirar)"))
        if docs:
            otras.append("documentos entregados: " + ", ".join(docs))
        if otras:
            partes.append("")
            partes.append("OTRAS SEÑALES DURAS (anotadas del resultado de las herramientas, "
                          "no de lo que el agente dijo): " + "; ".join(otras) + ".")
        return "\n".join(partes)

    async def _no_responde_al_encargo(self, task: str, summary: str) -> bool:
        """Cuarta pregunta de `done`: ¿es esto lo que se pidió? Va la última: cuesta una llamada al
        modelo.

        Si el juez no responde, aprueba; una caída no debe perder la misión.
        """
        self._motivo_rechazo_encargo = ""
        bloqueos = getattr(self, "_bloqueos_done", {}) or {}
        if bloqueos.get("encargo", 0) >= self._MAX_BLOQUEOS_POR_PUERTA:
            return False
        if not str(task or "").strip():
            return False
        try:
            evidencia = self._indice_de_lo_entregado()
            if not evidencia:
                return False
            from core.prompt_manager import PromptManager
            mensajes = [
                PromptManager.get_encargo_gate_prompt(),
                PromptManager.build_encargo_gate_user_prompt(
                    task=self._encargo_con_palabras_del_usuario(task)[:6000],
                    evidencia=evidencia[:12000],
                    summary=str(summary or "")[:2000],
                ),
            ]
            res = await self.api.chat_completion(
                mensajes,
                parse_json=True,
                temperature=0.1,
                # Usa el modelo de chat del rol de Agente OS, no el razonador: este da falsos
                # éxitos y aprueba entregas que no se hicieron.
                agent_source="os_agent",
            )
            if not res.get("success") or not isinstance(res.get("data"), dict):
                logger.info("[Puerta del encargo] el juez no contestó nada utilizable: se aprueba.")
                return False
            datos = res["data"]
            if bool(datos.get("aprobado", True)):
                return False
            detalles = str(datos.get("detalles") or "").strip()
            if not detalles:
                # Un rechazo sin motivo no se aplica: el agente no sabría qué corregir.
                logger.info("[Puerta del encargo] rechazo sin motivo escrito: se aprueba.")
                return False
        except Exception as e:
            logger.warning(f"[Puerta del encargo] no se pudo consultar ({e}): se aprueba.")
            return False

        self._bloqueos_done["encargo"] = bloqueos.get("encargo", 0) + 1
        self._ultimo_rechazo_encargo = detalles
        self._motivo_rechazo_encargo = (
            "[NO ES LO QUE SE PIDIÓ — BLOQUEANTE]: lo que hay en disco no responde al "
            "encargo. Comparando el encargo original con los ficheros y con lo que el "
            "navegador pinta:\n"
            f"• {detalles}\n\n"
            "👉 DEBES HACER LO SIGUIENTE:\n"
            "1. Vuelve a leer el encargo y haz lo que falta; no hace falta rehacer lo "
            "que ya está bien.\n"
            "2. Si es una interfaz, vuelve a auditarla con `inspect_web` después de "
            "arreglarla: esta comprobación mira lo que se VE, no el código.\n"
            "3. Si de verdad está completo y esto se equivoca, explica en el `summary` "
            "por qué lo dado cumple el encargo y vuelve a llamar a 'done'."
        )
        return True

    def _archivos_con_sintaxis_rota(self) -> list:
        """Devuelve los ficheros de la misión con errores de sintaxis (lenguajes con comprobador).

        Cacheado por (mtime_ns, tamaño), también el resultado correcto (None): se llama en cada
        turno.
        """
        from os_agent.validator import revisar_sintaxis
        vistos = getattr(self, "_sintaxis_vista", None)
        if vistos is None:
            vistos = self._sintaxis_vista = {}
        rotos = []
        for ruta in sorted(getattr(self, "_recently_written", set()) or []):
            if not os.path.isfile(ruta):
                continue
            try:
                st = os.stat(ruta)
                firma = (st.st_mtime_ns, st.st_size)
            except OSError:
                firma = None
            visto = vistos.get(ruta)
            if firma is not None and visto is not None and visto[0] == firma:
                fallo = visto[1]
            else:
                try:
                    fallo = revisar_sintaxis(ruta)
                except Exception:
                    fallo = None
                if firma is not None:
                    vistos[ruta] = (firma, fallo)
            if fallo:
                rotos.append((ruta, fallo))
        return rotos

    # Habilidades: carga y descarga por separado.

    def _recomponer_skills_context(self) -> None:
        base = getattr(self, "_skills_context_base", "") or ""
        bloques = getattr(self, "_skill_bloques", {}) or {}
        partes = [base.strip()] if base.strip() else []
        partes.extend(b for _, b in bloques.items())
        self.skills_context = ("\n\n" + "\n\n".join(partes)) if partes else ""

    def _datos_del_entorno(self) -> tuple:
        """(directorio de trabajo, fecha del usuario): lo que cambia del entorno."""
        try:
            from core.entorno import ahora_del_usuario
            hoy = ahora_del_usuario().strftime("%Y-%m-%d")
        except Exception:
            hoy = time.strftime("%Y-%m-%d")
        try:
            carpeta = str(self._remote_working_dir() or "")
        except Exception:
            carpeta = str(getattr(self, "workspace_dir", "") or "")
        return carpeta, hoy

    def _anunciar_entorno(self, history: list) -> bool:
        """Añade al final del historial una nota cuando cambian el directorio o el día. Devuelve
        `True` si la añadió.

        No toca el prompt del sistema: cambiarlo obligaría a reprocesar la misión.
        """
        ahora = getattr(self, "_datos_actual", None) or self._datos_del_entorno()
        del_system = getattr(self, "_entorno_del_system", None) or ahora
        # Compara contra lo último que se le dijo al agente, no contra el prompt: volver a la
        # carpeta del prompt tras una nota también debe anunciarse.
        dicho = getattr(self, "_entorno_anunciado", None) or del_system
        if ahora == dicho:
            return False
        cambios = []
        if ahora[0] != dicho[0]:
            if ahora[0] == del_system[0]:
                cambios.append(f"tu directorio de trabajo vuelve a ser `{ahora[0]}`, el del prompt del sistema")
            else:
                cambios.append(f"tu directorio de trabajo es ahora `{ahora[0]}` (donde el prompt del "
                               f"sistema dice `{del_system[0]}`, vale este)")
        if ahora[1] != dicho[1]:
            cambios.append(f"la fecha de hoy es {ahora[1]}")
        self._entorno_anunciado = None if ahora == del_system else ahora
        history.append({"role": "system", "content": (
            f"{self._NOTA_DE_ENTORNO}: " + "; ".join(cambios) + ". El resto del entorno no cambia.")})
        return True

    def _system_al_dia(self, history: list) -> int:
        """Pone el prompt del sistema al día: habilidades cargadas y entorno. Solo al compactar o
        retomar, donde la caché se rompe. Acorta a cabecera los cuerpos de habilidad del
        historial; devuelve cuántos. No lanza.
        """
        self._skills_en_el_system = getattr(self, "skills_context", "") or ""
        if getattr(self, "_env_actual", None):
            # Texto y datos del inicio del turno: recalcularlos tras las herramientas dejaría el
            # prompt con una carpeta vieja.
            self._env_en_el_system = self._env_actual
            self._entorno_del_system = getattr(self, "_datos_actual", None) or getattr(
                self, "_entorno_del_system", None)
            self._entorno_anunciado = None
        # Las notas de entorno ya van en el prompt. Si quedaran en el historial,
        # una vieja podría contradecir la fecha o carpeta actuales.
        history[:] = [m for i, m in enumerate(history) if i == 0 or not (
            isinstance(m, dict) and m.get("role") == "system"
            and str(m.get("content") or "").startswith(self._NOTA_DE_ENTORNO))]
        acortados = 0
        for i, m in enumerate(history):
            c = m.get("content") if isinstance(m, dict) and m.get("role") == "tool" else None
            if isinstance(c, str) and c.startswith("🧠 [HABILIDAD CARGADA:") and "\n" in c:
                history[i] = dict(m, content=c.split("\n", 1)[0]
                                  + " Sus directivas, mientras siga cargada, van en el prompt del sistema.")
                acortados += 1
        return acortados

    def cargar_skill(self, skill_id: str, motivo: str = "", silencioso: bool = False) -> str:
        """Registra una habilidad como cargada y devuelve su bloque, o un [ERROR].

        Al arrancar o retomar va al prompt del sistema; durante una misión lo devuelve la
        herramienta `skill`.
        """
        # Si `_fijar_mcp` ya puso el catálogo en el prompt, cargarlo lo duplicaría.
        # El prompt no se toca: rompería la caché.
        catalogo = getattr(self, "_catalogo_mcp_en_el_prompt", None)
        if catalogo:
            from core.mcp_client import id_skill_mcp
            if skill_id == id_skill_mcp(catalogo):
                return (f"[ERROR] No hace falta cargar '{skill_id}': es el catálogo del MCP asignado a "
                        f"esta misión ('{catalogo}') y ya lo tienes entero en el prompt del sistema, en "
                        f"el bloque «🔌 HERRAMIENTAS DEL MCP '{catalogo}'». Cargarla lo mandaría dos "
                        f"veces en cada turno. Llama a sus herramientas con `mcp_call`.")
        from os_agent.validator import leer_frontmatter
        skills_dir = os.path.abspath(os.path.join("prompts", "os_developer", "skills"))
        ruta = os.path.join(skills_dir, f"{skill_id}.md")
        if not os.path.isfile(ruta):
            return f"[ERROR] No existe la habilidad '{skill_id}'."
        # Lee el fichero una sola vez con `leer_frontmatter`. Partir la cabecera
        # por `---` cortaba los campos que contienen ese separador.
        meta, cuerpo = leer_frontmatter(ruta)
        if not meta and not cuerpo:
            return f"[ERROR] No se pudo leer la habilidad '{skill_id}'."
        nombre = meta.get("name", skill_id)
        desc = meta.get("description", "Sin descripción.")
        bloque = (
            f"🧠 [HABILIDAD CARGADA: {nombre}]\n"
            f"Propósito: {desc}\n\n"
            f"Aplica estas directivas al trabajo en curso:\n\n{cuerpo.strip()}"
        )
        if not hasattr(self, "_skill_bloques") or self._skill_bloques is None:
            self._skill_bloques = {}
        self._skill_bloques[skill_id] = bloque
        # Guarda nombre, descripción y cuerpo para que `tool_registry._h_skill`
        # pinte la tarjeta sin volver a abrir el fichero.
        if getattr(self, "_skill_fichas", None) is None:
            self._skill_fichas = {}
        self._skill_fichas[skill_id] = (nombre, desc, cuerpo)
        if not hasattr(self, "_loaded_skill_ids") or self._loaded_skill_ids is None:
            self._loaded_skill_ids = set()
        self._loaded_skill_ids.add(skill_id)
        ancla = getattr(self, "mission_anchor", None)
        if ancla is not None and skill_id not in ancla.habilidades:
            ancla.habilidades.append(skill_id)
        self._recomponer_skills_context()
        if not silencioso:
            console.print(f"[bold green]🧠 Habilidad cargada:[/bold green] {skill_id}" + (f" ({motivo})" if motivo else ""))
        return bloque

    def descargar_skill(self, skill_id: str) -> str:
        """Da por soltada una habilidad: deja de aplicarse ya y sale del contexto en la próxima
        compactación.

        No se retira del historial en el acto: reprocesaría la misión.
        """
        bloques = getattr(self, "_skill_bloques", {}) or {}
        cargadas = getattr(self, "_loaded_skill_ids", set()) or set()
        objetivo = getattr(self, "mcp_objetivo", None)
        if objetivo:
            from core.mcp_client import id_skill_mcp
            if skill_id == id_skill_mcp(objetivo):
                return (f"[ERROR] '{skill_id}' es el catálogo del MCP asignado a esta misión "
                        f"('{objetivo}'): sin ella no sabrías qué herramientas tiene. Se queda cargada.")
        if skill_id not in cargadas and skill_id not in bloques:
            return f"[ERROR] La habilidad '{skill_id}' no está cargada. Cargadas: {', '.join(sorted(cargadas)) or 'ninguna'}."
        bloques.pop(skill_id, None)
        cargadas.discard(skill_id)
        ancla = getattr(self, "mission_anchor", None)
        if ancla is not None and skill_id in ancla.habilidades:
            ancla.habilidades.remove(skill_id)
        if not hasattr(self, "_skills_usadas"):
            self._skills_usadas = []
        if skill_id not in self._skills_usadas:
            self._skills_usadas.append(skill_id)
        self._recomponer_skills_context()
        console.print(f"[bold yellow]🧠 Habilidad descargada:[/bold yellow] {skill_id}")
        return (
            f"✅ Habilidad '{skill_id}' descargada: sus directivas dejan de aplicarse desde ya. Su "
            f"texto sigue en tu contexto hasta la próxima compactación --sacarlo ahora haría "
            f"reprocesar toda la misión--: ignóralo. Lo que construiste con ella sigue en disco; "
            f"si vuelves a esa capa, cárgala otra vez con skill(name=\"{skill_id}\")."
        )

    # Mensajes de sistema de los que solo vale el último; poner un ancla nueva retira la anterior.
    _NOTA_DE_ENTORNO = "📂 ENTORNO ACTUALIZADO"
    _SYSTEM_DE_UNA_VEZ = ("\U0001F9ED BRÚJULA DE FASE", "=== ANCLA DE MISIÓN")

    @classmethod
    def _barrer_brujulas_tras_el_ancla(cls, history: list) -> int:
        """Quita en el sitio las brújulas viejas detrás del ancla actual; conserva la última.

        Llamar justo antes de mover el ancla: lo que va detrás se reprocesa igual. Devuelve
        cuántas quitó.
        """
        brujula, ancla = cls._SYSTEM_DE_UNA_VEZ

        def es(m, prefijo):
            return (isinstance(m, dict) and m.get("role") == "system"
                    and isinstance(m.get("content"), str) and m["content"].startswith(prefijo))

        desde = next((i for i, m in enumerate(history) if i and es(m, ancla)), None)
        if desde is None:
            return 0
        ultima = max((i for i, m in enumerate(history) if es(m, brujula)), default=-1)
        antes = len(history)
        history[:] = [m for i, m in enumerate(history)
                      if not (i > desde and i != ultima and es(m, brujula))]
        return antes - len(history)

    # Texto que devuelve un `done` aceptado. Es la misma cadena que se escribe
    # al aceptarlo; una sola fuente para que escritura y búsqueda no se separen.
    _PREFIJO_DONE_ACEPTADO = "Misión finalizada. Resumen: "

    _CABECERA_PLEGADAS = "\U0001F4DA MISIONES ANTERIORES YA ENTREGADAS"

    def _plegar_misiones_entregadas(self, history: list) -> int:
        """Pliega en un solo mensaje las misiones entregadas, menos la última; modifica la lista en
        el sitio.

        La última no se pliega: sus ajustes la necesitan. Devuelve cuántos mensajes plegó.
        """
        llamada_de = {}
        for m in history:
            for tc in (m.get("tool_calls") or []) if isinstance(m, dict) else []:
                if isinstance(tc, dict):
                    llamada_de[tc.get("id")] = (tc.get("function") or {}).get("name")
        aceptados = [
            i for i, m in enumerate(history)
            if isinstance(m, dict) and m.get("role") == "tool"
            and llamada_de.get(m.get("tool_call_id")) == "done"
            and str(m.get("content") or "").startswith(self._PREFIJO_DONE_ACEPTADO)
        ]
        if len(aceptados) < 2:
            return 0
        corte = aceptados[-2]
        # Pueden seguir al `done` respuestas de llamadas no ejecutadas (`run_os_developer_mode`).
        # Se pliegan con su turno, o quedarían huérfanas.
        while (corte + 1 < len(history) and isinstance(history[corte + 1], dict)
               and history[corte + 1].get("role") == "tool"):
            corte += 1
        tramo = history[1:corte + 1]

        resumenes = []
        for i in aceptados[:-1]:
            texto = str(history[i].get("content") or "")[len(self._PREFIJO_DONE_ACEPTADO):]
            texto = " ".join(texto.split())
            resumenes.append(texto[:600] + ("…" if len(texto) > 600 else ""))
        cuerpo = (
            f"{self._CABECERA_PLEGADAS} ({len(resumenes)})\n"
            "Su detalle turno a turno ya no viaja en el historial: lo que escribieron está "
            "en disco (lo lista el ancla) y se puede leer. Lo que se entregó en cada una:\n"
            + "\n".join(f" {n}. {r}" for n, r in enumerate(resumenes, 1))
        )
        # La brújula y el ancla vigentes se rescatan si cayeron dentro del tramo
        # plegado: son el estado actual.
        rescatadas = [
            m for m in tramo
            if isinstance(m, dict) and m.get("role") == "system"
            and any(str(m.get("content") or "").startswith(p) for p in self._SYSTEM_DE_UNA_VEZ)
        ]
        history[:] = ([history[0], {"role": "system", "content": cuerpo}]
                      + rescatadas + history[corte + 1:])
        return len(tramo)

    @classmethod
    def _retirar_system_viejos(cls, history: list, prefijo: str = None) -> int:
        """Quita en el sitio las brújulas y anclas anteriores.
        Con `prefijo`, solo esa clase; sin él, todas menos la última de cada una.

        Nunca toca `history[0]`. Devuelve cuántos mensajes quitó.
        """
        clases = (prefijo,) if prefijo else cls._SYSTEM_DE_UNA_VEZ

        def clase(m):
            if not isinstance(m, dict) or m.get("role") != "system":
                return None
            c = m.get("content")
            if not isinstance(c, str):
                return None
            for p in clases:
                if c.startswith(p):
                    return p
            return None

        # Con `prefijo` se quitan todas las de esa clase; sin él, se conserva la
        # última de cada una.
        ultimo = {}
        if not prefijo:
            for i, m in enumerate(history):
                k = clase(m)
                if k:
                    ultimo[k] = i
        antes = len(history)
        history[:] = [m for i, m in enumerate(history)
                      if i == 0 or not clase(m) or ultimo.get(clase(m)) == i]
        return antes - len(history)

    async def _compact_history_if_needed(self, history: list, res: dict, task: str, model_limit: int, turn: int) -> list:
        """Compacta al llegar al 97 % del contexto del Agente OS.

        Antes de resumir con el modelo, poda lo que no cuesta llamadas.
        Sin `usage` se estima por caracteres; si no, nunca saltaría.
        """
        total_tokens = res.get("usage", {}).get("total_tokens", 0) if (res and res.get("usage")) else 0
        if not total_tokens:
            try:
                total_tokens = self.compactor.estimar_tokens(history)
            except Exception:
                total_tokens = 0
        if total_tokens <= 0 or not self.is_context_overflow(total_tokens, model_limit):
            return history

        # Las imágenes antiguas no entran al aligerado ni al resumen: son base64
        # pesado. Se conserva la del último mensaje, que el compactador no toca.
        _con_foto = [i for i, m in enumerate(history) if self._peso_de_fotos(m)]
        if _con_foto:
            _nueva = _con_foto[-1] if _con_foto[-1] == len(history) - 1 else None
            history = self._sin_imagenes(history, salvo=() if _nueva is None else {_nueva})
            if _nueva is not None:
                _m = dict(history[_nueva])
                _m["content"] = [dict(p, text=str(p.get("text") or "").replace(self._AVISO_COMPARA, ""))
                                 if isinstance(p, dict) and p.get("type") == "text" else p for p in _m["content"]]
                history[_nueva] = _m
        console.print(f"[bold purple]🔄 [Atlas OS] Contexto al 97 % del modelo (~{total_tokens:,} tokens): "
                      f"aligerando antes de resumir...[/bold purple]")
        try:
            quitados = self._retirar_system_viejos(history)
            plegados = self._plegar_misiones_entregadas(history)
            history, liberados = self.compactor.podar_salidas_antiguas(history, conservar_ultimos=3)
            estimado = self.compactor.estimar_tokens(history)
            if not self.is_context_overflow(estimado, model_limit):
                console.print(
                    f"[green]✂️ Bastó sin resumir: ~{estimado:,} tokens ({quitados} brújulas/anclas "
                    f"repetidas, {plegados} mensajes de misiones entregadas plegados, "
                    f"~{liberados // 4:,} tokens de salidas y argumentos viejos).[/green]")
                self.read_cache.clear()
                self._system_al_dia(history)
                return self._inject_mission_anchor(history, turn, titulo="⚓ Estado tras aligerar el historial")
        except Exception as e:
            logger.warning(f"[Compactación] El aligerado previo falló: {e}")

        console.print("[bold purple]🔄 [Atlas OS] Disparando compactación con resumen...[/bold purple]")
        history = await self.compact_history(history, task, model_limit)
        self.read_cache.clear()
        self._system_al_dia(history)
        history = self._inject_mission_anchor(history, turn)
        return history

    # No pasa por el modo: escribe la lista de tareas en el estado interno de Atlas
    # (`TodoStore.filepath`), no en el disco del usuario.
    _MUTAN_SIN_MODO = frozenset({"todo_write"})

    def _pasa_por_el_modo(self, tc_name: str) -> bool:
        """Indica si la llamada se somete al modo del usuario.

        Lo decide el registro: entra lo que marca `mutates_disk`; una herramienta nueva que
        escribe sin rama propia cuenta como escritura del perímetro.
        """
        from os_agent.tool_registry import get_spec
        spec = get_spec(tc_name)
        return spec is not None and spec.mutates_disk and tc_name not in self._MUTAN_SIN_MODO

    def _situacion_de_permisos(self) -> tuple:
        """Situación de permisos (modo, auto-aprobado y `question` contestadas) que decide si una
        denegación se repite.

        La usa el anti-bucle: un «siempre» del usuario también la cambia.
        """
        politica = getattr(self, "permissions", None)
        return (getattr(politica, "mode", None), bool(getattr(politica, "session_auto_approve", False)),
                getattr(self, "_preguntas_respondidas", 0),
                frozenset(getattr(politica, "concesiones", None) or ()))

    async def _execute_single_tool(
        self,
        tc: dict,
        turn: int,
        task: str,
        plan_filepath: str,
        current_phase: str,
        validator_engine: HardValidator,
        stream_index: int = -1,
    ) -> tuple:
        """Ejecuta una herramienta y devuelve (tool_output, is_done, last_action_result,
        is_blocked).
        """
        tc_id = tc["id"]
        tc_name = tc["name"]
        tc_args = tc["data"]
        # Lo que escribe esta llamada (ver `_anotar_escrito`). Es None hasta que se
        # despacha: una llamada aparcada o denegada no escribe nada.
        self._escritos_de_la_llamada = None

        # Se desenvuelve aquí, no en `tc`: el historial conserva la llamada del modelo y los
        # controles siguientes reciben el comando real.
        if tc_name == COMANDO_GENERICO or tc_name in COMANDOS_DIFERIDOS:
            aviso, tc_name, tc_args = self._desenvolver_comando(tc_name, tc_args)
            if aviso is not None:
                crudos = tc["data"] if isinstance(tc["data"], dict) else {}
                self._print_tool_call(COMANDO_GENERICO, crudos)
                console.print()
                self._print_tool_outcome(COMANDO_GENERICO, crudos, aviso)
                # Una compilación sin lanzar cuenta como fallida, o `done` deja cerrar sin
                # documento. Un rechazo de fase o despensa no: no hay nada que arreglar.
                if (aviso.startswith("[ERROR]") and str(tc_name).startswith("compile_")
                        and not (self._rechazo_de_fase(tc_name) or self._fuera_de_la_despensa(tc_name))):
                    getattr(self, "_last_dialogue_history", []).append({
                        "turn": turn, "comando": str(tc_name).upper(), "target": None,
                        "resultado": aviso[:1000]})
                return aviso, False, None, True

        # La lista blanca del manifiesto se comprueba aquí, no solo al armar los
        # schemas: el modelo puede llamar a una herramienta que no le ofrecieron.
        fuera = self._fuera_de_la_despensa(tc_name)
        if fuera:
            self._print_tool_call(tc_name, tc_args)
            console.print()
            self._print_tool_outcome(tc_name, tc_args, fuera)
            return fuera, False, None, True

        # Un lote de `write_file` puede llegar en `target` en vez de `files`. Se normaliza antes
        # del perímetro, que trataría `target` como ruta.
        if tc_name == "write_file" and not tc_args.get("files"):
            # Se busca el objetivo con `_get_target_from_args`, que conoce todas las
            # claves posibles (`filepath`, `file`, `path`…), no solo `target`.
            crudo = self._get_target_from_args(tc_args)
            if isinstance(crudo, str) and crudo.lstrip().startswith("[{"):
                rescatado = _normalizar_lote(crudo)
                if rescatado:
                    # Se sustituyen los argumentos por completo: un lote solo necesita `files`,
                    # y así no queda rastro de la clave por la que llegó.
                    tc_args = {"files": rescatado}
        is_done = False
        last_action_result = None

        # Anti-bucle de llamadas.
        try:
            tc_sig = f"{tc_name}:{json.dumps(tc_args, sort_keys=True)}"
        except Exception:
            tc_sig = f"{tc_name}:{str(tc_args)}"

        if not hasattr(self, "_failed_tool_history"):
            self._failed_tool_history = {}

        # Una denegación se olvida si cambió la situación (modo o `question` contestada): la
        # llamada vuelve a la puerta de permisos. No es un bucle.
        previo = self._failed_tool_history.get(tc_sig)
        if previo is not None and previo[2] is not None and previo[2] != self._situacion_de_permisos():
            del self._failed_tool_history[tc_sig]
            previo = None

        if previo is not None:
            prev_turn, prev_err, situacion_previa = previo
            self._print_tool_call(tc_name, tc_args)
            console.print()
            if situacion_previa is not None:
                # Si falta un permiso, releer o reescribir no sirve: la llamada se denegaría
                # igual. Preguntar solo tiene sentido si hay alguien al otro lado.
                seguir = "sigue con lo demás y di en el resumen lo que quedó sin hacer."
                if not getattr(self, "headless", False) and not self._fuera_de_la_despensa("question"):
                    que_hacer = (
                        "👉 Si es imprescindible, pregunta al usuario con `question` qué autorización "
                        f"necesitas y para qué: con su respuesta podrás volver a intentarla. Si no, {seguir}"
                    )
                else:
                    que_hacer = f"👉 {seguir[0].upper()}{seguir[1:]}"
                tool_output = (
                    f"[ERROR DE BUCLE REPETIDO BLOQUEADO]: Intentaste repetir exactamente la misma llamada a "
                    f"'{tc_name}' que en el Turno {prev_turn} se denegó por falta de permiso, y desde entonces "
                    f"no ha cambiado nada: el modo sigue siendo '{self.permissions.mode.label}' y el usuario "
                    f"no ha contestado ninguna pregunta. Se denegaría igual.\n\n"
                    f"👉 No la repitas tal cual: no falla la llamada, falta el permiso.\n"
                    f"{que_hacer}"
                )
            else:
                tool_output = (
                    f"[ERROR DE BUCLE REPETIDO BLOQUEADO]: Intentaste ejecutar exactamente la misma llamada a '{tc_name}' "
                    f"con los mismos argumentos que FALLARON en el Turno {prev_turn}.\n\n"
                    f"🚨 REGLA ANTI-BUCLE ACTIVADA: Queda ESTRICTAMENTE PROHIBIDO repetir llamadas a herramientas fallidas con los mismos parámetros.\n\n"
                    f"👉 CAMBIO DE ESTRATEGIA OBLIGATORIO:\n"
                    f"1. Si usaste 'edit_file_patch' y el texto no coincidió, LEE primero el archivo con 'read_file' para verificar las líneas exactas.\n"
                    f"2. Si estás modificando estilos o código complejo, reemplaza la función completa con 'edit_file_patch' en vez de otro parche pequeño; un script tuyo entero, con 'write_file' de forma limpia.\n"
                    f"3. Ajusta los parámetros de tu llamada antes de reintentar."
                )
            self._print_tool_outcome(tc_name, tc_args, tool_output)
            return tool_output, False, None, True

        self._print_tool_call(tc_name, tc_args)
        console.print()

        # Punto del log de fondo desde el que la validación mira lo que escribe la acción.
        log_offset_previo = self._background_log_size()
        # Limpia el código de salida: si la acción no es un comando, no hereda el de
        # la anterior.
        self._last_command_exit = None

        tool_output = ""
        is_allowed = True
        # Se define fuera del `if` porque se lee en todas las ramas, más abajo.
        aparcada = False
        # Indica quién impidió la ejecución por permiso: «modo», «usuario» o «aparcada». El
        # perímetro no cuenta: ahí hay que cambiar la ruta.
        sin_permiso = ""
        # Guarda la situación de permisos al decidir, no al preguntar: si el modo
        # cambia mientras la pregunta espera, un «no» tardío es del modo anterior.
        situacion_al_decidir = None
        if self._pasa_por_el_modo(tc_name):
            req = self._assess_permission_request(tc_name, tc_args)
            situacion_al_decidir = self._situacion_de_permisos()
            # Las reglas del proyecto se pasan a la política antes de decidir, porque
            # ella no lee el disco.
            try:
                self.permissions.reglas_del_proyecto = self._reglas_del_proyecto()
            except Exception:
                pass
            verdict = self.permissions.evaluate(req)
            action_desc = req.description

            fuera_de_perimetro = req.zone is not Zone.DENTRO

            if verdict.decision is Decision.ALLOW:
                is_allowed = True
            elif verdict.decision is Decision.DENY:
                is_allowed = False
                sin_permiso = "" if fuera_de_perimetro else "modo"
                tool_output = (
                    self._perimeter_denial_message(req)
                    if fuera_de_perimetro
                    else f"[ERROR] Acción bloqueada por el modo de permisos activo "
                         f"('{self.permissions.mode.label}'): {verdict.reason}."
                )
            else:
                critica = req.risk >= RiskLevel.CRITICAL
                sufijo = ""
                if critica:
                    sufijo = " (Acción crítica: requiere aprobación obligatoria)"
                # Alcance de un «siempre» (vacío si es crítica). Va por `_permiso_en_curso`: la
                # firma de `ask_user_permission` no cambia, sus dobles usan un argumento.
                alcance = "" if critica else alcance_de_la_peticion(req)
                motivo = tc_args.get("description") if tc_name == "execute_command" else tc_args.get("motivo")
                # Aparcada sin nadie al otro lado (sin supervisión, o quien estaba callado), se
                # responde al momento. Si ahora hay alguien, se le pregunta.
                if self.review_queue.aparcada(tc_name, action_desc) and (
                        self._sin_supervision or self._sigue_sin_contestar()):
                    permission_status = "park"
                else:
                    self._permiso_en_curso = {"alcance": alcance, "critico": critica,
                                              "motivo": str(motivo or "").strip()}
                    try:
                        permission_status = await self.ask_user_permission(action_desc + sufijo)
                        alcance = (getattr(self, "_permiso_en_curso", None) or {}).get("alcance", alcance)
                    finally:
                        self._permiso_en_curso = None
                if permission_status in ("auto", "proyecto"):
                    # Los prefijos «siempre» y «siempre en este proyecto» conceden solo su
                    # alcance, no toda la misión. Lo crítico se autoriza solo esta vez.
                    if not critica and alcance:
                        self._conceder_alcance(alcance, en_el_proyecto=permission_status == "proyecto")
                    is_allowed = True
                elif permission_status == "park":
                    # Aparcar es no ejecutar: `is_allowed` debe quedar en False, o la acción
                    # llegaría al despacho.
                    aparcada = True
                    is_allowed = False
                    sin_permiso = "aparcada"
                    # Con alguien presente que no contestó, el mensaje no debe decir que no hay
                    # nadie: puede volver y autorizarla.
                    tool_output = self.review_queue.park(self._current_turn, tc_name, action_desc,
                                                         sin_respuesta=not self._sin_supervision)
                    # Si después el modo la permite, se avisa al agente para repetirla
                    # (`_aviso_de_lo_aparcado_que_ya_se_permite`).
                    self._recordar_aparcada(tc_name, tc_args, action_desc, situacion_al_decidir)
                else:
                    is_allowed = permission_status == "allow"
                    # Un «no» por ruta fuera del perímetro no cuenta: con una ruta dentro, sí.
                    if not is_allowed and not fuera_de_perimetro:
                        sin_permiso = "usuario"

            # La racha cuenta solo los «no» del usuario: detecta que el agente insiste por otras
            # vías. El perímetro y lo aparcado no cuentan.
            if not fuera_de_perimetro and not aparcada:
                self._permission_denial_streak = 0 if is_allowed else self._permission_denial_streak + 1

            # Si la acción estaba aparcada y ahora se autoriza, se retira de la cola:
            # el informe final no debe listarla como no ejecutada.
            if is_allowed:
                self.review_queue.retirar(tc_name, action_desc)
                self._olvidar_aparcada(tc_name, action_desc)

        # La línea de una herramienta que muestra una imagen mientras corre se abre
        # antes de ejecutarla; ver el despacho.
        bloque_con_imagen = None
        if not is_allowed:
            if not tool_output:
                tool_output = f"[ERROR] Permiso denegado por el usuario para realizar la acción: {tc_name}"
            # Aparcar no cuenta como denegación: el aviso de racha pediría preguntar a
            # alguien que no está.
            if self._permission_denial_streak >= 2 and not aparcada:
                tool_output += (
                    "\n\n🚨 RACHA DE PERMISOS DENEGADOS: van 2 o más denegaciones seguidas en esta "
                    "misión. Probar otra herramienta para lograr lo mismo (ej. execute_command tras "
                    "un write_file denegado) NO es una vía alterna — vuelve a pasar por el mismo "
                    "control y se negará igual. Deja de reintentar: usa la herramienta `question` "
                    "para hacer UNA sola pregunta clara y concreta sobre qué autorización necesitas, "
                    "y espera la respuesta antes de seguir."
                )
        elif tc_name == "done":
            summary = tc_args.get("summary", "Misión finalizada.")
            # Guarda el resumen del `done` para el parte de `_finalize_os_mission`, que
            # repasa las puertas. Siempre es texto, aunque venga vacío.
            self._ultimo_resumen_de_done = str(summary or "")
            # El entregable lo declara quien hizo el trabajo. Si no lo dijo (`None`), se
            # pregunta una vez; una cadena vacía (nada que entregar) se respeta.
            if "entregable" in tc_args:
                self.entregable_declarado = str(tc_args.get("entregable") or "").strip()

            # Comprueba la sintaxis de todos los lenguajes con comprobador, y de lo
            # escrito en la misión, aunque luego se lea.
            syntax_errors = [
                f"• '{os.path.relpath(ruta, self.workspace_dir) if self.workspace_dir else os.path.basename(ruta)}': {fallo}"
                for ruta, fallo in self._archivos_con_sintaxis_rota()
            ]

            # Guardián de compilación: ver `_compilacion_sin_documento`.
            fallo_de_compilacion = self._compilacion_sin_documento()

            # Bloquea `done` si el `index.html` pide archivos que no existen: la página abriría en
            # blanco. Se mira mientras quedan turnos para arreglarlo.
            web_rota = self._entregable_roto()

            if web_rota:
                tool_output = (
                    "[ENTREGABLE WEB INCOMPLETO — BLOQUEANTE]: Está estrictamente prohibido "
                    "llamar a 'done'. El `index.html` pide archivos que NO existen en el disco, "
                    "así que la página abre en blanco:\n"
                    + "\n".join(f"• {p}" for p in web_rota) + "\n\n"
                    "👉 DEBES HACER LO SIGUIENTE:\n"
                    "1. Escribe los archivos que faltan con `write_file` (puedes mandar varios "
                    "en la misma llamada, con `files`).\n"
                    "2. Si alguno ya no hace falta, quita su etiqueta del `index.html` con "
                    "`edit_file_patch` — pero no dejes una referencia colgando.\n"
                    "3. Solo cuando no falte ninguno podrás llamar a 'done'."
                )
            elif syntax_errors:
                tool_output = (
                    f"[ERROR DE SINTAXIS BLOQUEANTE]: Está estrictamente prohibido llamar a 'done' porque hay archivos del proyecto que no son válidos:\n"
                    + "\n".join(syntax_errors) + "\n\n"
                    f"👉 DEBES HACER LO SIGUIENTE:\n"
                    f"1. Lee las líneas con error usando read_file(start_line=..., end_line=...).\n"
                    f"2. Corrige el error con edit_file_patch; el sistema vuelve a comprobar la sintaxis al escribir.\n"
                    f"3. Cuando la escritura devuelva '✅ Sintaxis verificada', vuelve a llamar a 'done'."
                )
            elif current_phase != "PLAN" and fallo_de_compilacion and \
                    (getattr(self, "_bloqueos_done", {}) or {}).get("compilacion", 0) < self._tope_de_puerta("compilacion"):
                # Frena dos veces como mucho y a la tercera deja cerrar, anotando lo que falta. Por
                # permiso frena una sola vez. No aplica en PLAN.
                self._bloqueos_done["compilacion"] = self._bloqueos_done.get("compilacion", 0) + 1
                last_err = fallo_de_compilacion[:400]
                causa = self._compilacion_sin_permiso()
                if causa:
                    por_que = {
                        "modo": "el modo de permisos que eligió el usuario no lo permite",
                        "usuario": "el usuario no lo autorizó",
                        "aparcada": ("necesitaba una autorización y no había nadie para darla: quedó "
                                     "aparcada para que el usuario la revise al volver"),
                    }.get(causa, "no tenía permiso")
                    # Preguntar solo sirve si hay alguien al otro lado y el agente tiene
                    # `question`. Si no, lo honesto es cerrar diciéndolo.
                    puede_preguntar = (causa != "aparcada" and not getattr(self, "headless", False)
                                       and not self._fuera_de_la_despensa("question"))
                    cerrar = ("vuelve a llamar a 'done' diciendo claramente en el resumen que el documento "
                              "NO se generó y por qué. Esta puerta no volverá a frenarte.")
                    if puede_preguntar:
                        pregunta = ("si cambia de modo para dejarte compilarlo" if causa == "modo"
                                    else "si te deja compilarlo, explicando para qué hace falta")
                        que_hacer = (
                            "👉 HAZ UNA DE ESTAS DOS COSAS:\n"
                            f"1. Si el documento es imprescindible, pregunta al usuario con `question` {pregunta}, "
                            "y espera su respuesta.\n"
                            f"2. Si no, {cerrar}"
                        )
                    else:
                        que_hacer = f"👉 DEBES HACER LO SIGUIENTE: {cerrar[0].upper()}{cerrar[1:]}"
                    detalles = f"Detalles: {last_err}\n" if causa != "aparcada" else ""
                    tool_output = (
                        f"[ERROR DE COMPILACIÓN BLOQUEANTE]: No cierres como si estuviera hecho: el documento "
                        f"final NO existe, porque la compilación no llegó a ejecutarse: {por_que}.\n"
                        f"{detalles}"
                        f"👉 NO la repitas, ni con esta herramienta ni con otra: no falla la especificación, "
                        f"falta el permiso, y volvería a pasar lo mismo.\n"
                        f"{que_hacer}"
                    )
                else:
                    tool_output = (
                        f"[ERROR DE COMPILACIÓN BLOQUEANTE]: Está estrictamente prohibido llamar a 'done' porque la "
                        f"compilación anterior falló y el documento final aún NO existe físicamente en el disco.\n"
                        f"Detalles del fallo previo: {last_err}\n"
                        f"👉 DEBES HACER LO SIGUIENTE:\n"
                        f"1. Corrige la especificación usando write_file / edit_file_patch eliminando tipos prohibidos o arreglando la sintaxis JSON.\n"
                        f"2. Vuelve a ejecutar la MISMA herramienta de compilación que falló, con `comando` (compile_json_to_docx, compile_json_to_xlsx, compile_html_to_pdf o compile_yaml_to_pptx).\n"
                        f"3. Solo después de que la compilación devuelva ÉXITO podrás llamar a 'done'."
                    )
            elif getattr(self, "_unresolved_command_failures", {}) and \
                    (getattr(self, "_bloqueos_done", {}) or {}).get("comandos", 0) < self._MAX_BLOQUEOS_POR_PUERTA:
                # Frena dos veces como mucho: sin tope, un comando de diagnóstico con código 1 por
                # una rareza del shell dejaría al agente sin salida.
                self._bloqueos_done["comandos"] = self._bloqueos_done.get("comandos", 0) + 1
                unresolved_cmds = self._unresolved_command_failures
                cmds_desc = []
                for c_cmd, c_info in list(unresolved_cmds.items())[:5]:
                    c_turn = c_info.get("turn", "?")
                    c_code = c_info.get("exit_code", "?")
                    c_err = str(c_info.get("error", ""))[:120].replace("\n", " ")
                    cmds_desc.append(f"• [Turno {c_turn}] `{c_cmd}` (código {c_code}): {c_err}")
                tool_output = (
                    f"[ERROR DE EJECUCIÓN PENDIENTE]: Todavía no llames a 'done' "
                    f"porque ejecutaste {len(unresolved_cmds)} prueba(s) o comando(s) que fallaron y aún NO has "
                    f"verificado su funcionamiento exitoso tras tus modificaciones:\n"
                    + "\n".join(cmds_desc) + "\n\n"
                    f"👉 DEBES HACER LO SIGUIENTE:\n"
                    f"1. Corrige los archivos necesarios usando edit_file_patch o write_file.\n"
                    f"2. Vuelve a ejecutar las pruebas/comandos con execute_command para comprobar que ahora terminen con código 0 y sin excepciones.\n"
                    f"3. Solo cuando todas las ejecuciones críticas se hayan completado con éxito podrás llamar a 'done'.\n"
                    f"Si repetirlo tendría efectos (un reinicio, teclas en otra máquina) o ya no aplica, NO lo repitas ni "
                    f"reescribas la prueba para que pase: vuelve a llamar a 'done' y quedará escrito como SIN VERIFICAR."
                )
            elif (getattr(self, "_busquedas_cortadas", {}) or {}) and \
                    (getattr(self, "_bloqueos_done", {}) or {}).get("busqueda", 0) < self._tope_de_la_busqueda():
                # Búsqueda cortada por plazo (124) no es «no existe»; la anota
                # `tool_registry._anotar_busqueda_cortada`. Frena dos veces; una si ya encontró
                # algo.
                _bloqueos_b = getattr(self, "_bloqueos_done", None)
                if not isinstance(_bloqueos_b, dict):
                    _bloqueos_b = self._bloqueos_done = {}
                _bloqueos_b["busqueda"] = _bloqueos_b.get("busqueda", 0) + 1
                _sin_nada, _con_algo = self._busquedas_cortadas_por_salida()
                tool_output = "\n".join(
                    [f"[BÚSQUEDA INCOMPLETA]: la búsqueda `{c}` se cortó por el plazo: no digas que algo no existe. "
                     "Repite ESA búsqueda con más `timeout`; si no vas a repetirla (o la partiste en carpetas más "
                     "pequeñas), vuelve a llamar a 'done' diciendo qué no se miró y quedará escrito como SIN VERIFICAR."
                     for c in _sin_nada[:3]]
                    + [f"[BÚSQUEDA INCOMPLETA]: la búsqueda `{c}` se cortó por el plazo, pero ya salió algo: si es lo "
                       "que buscabas, no la repitas; no digas que es todo lo que hay y vuelve a llamar a 'done'."
                       for c in _con_algo[:3]])
            elif getattr(self, "_unresolved_web_audit", None) and (
                self._unresolved_web_audit.get("anomalias") or self._unresolved_web_audit.get("errores_consola")
            ) and (getattr(self, "_bloqueos_done", {}) or {}).get("web_anomalias", 0) < self._MAX_BLOQUEOS_POR_PUERTA:
                # Frena dos veces; lo que quede sin arreglar se entrega anotado
                # (`_puertas_saltadas`), sin agotar turnos por enlaces `#` o errores de librerías.
                self._bloqueos_done["web_anomalias"] = self._bloqueos_done.get("web_anomalias", 0) + 1
                unresolved_web = self._unresolved_web_audit
                web_errs = []
                for anom in unresolved_web.get("anomalias", []):
                    web_errs.append(f"• {anom}")
                for cerr in unresolved_web.get("errores_consola", [])[:3]:
                    web_errs.append(f"  - Excepción JS: {cerr}")
                tool_output = (
                    f"[AUDITORÍA WEB CRÍTICA PENDIENTE — BLOQUEANTE]: Está estrictamente prohibido llamar a 'done' "
                    f"porque la última inspección gráfica en '{unresolved_web.get('url', '')}' detectó anomalías pendientes de autocuración:\n"
                    + "\n".join(web_errs) + "\n\n"
                    f"👉 DEBES HACER LO SIGUIENTE:\n"
                    f"1. Aplica las correcciones en el código frontend (HTML/CSS/JS) usando edit_file_patch.\n"
                    f"2. Vuelve a llamar a inspect_web para auditar la página y verificar que la consola esté limpia y el renderizado sea correcto.\n"
                    f"3. Una vez que la auditoría reporte veredicto limpio, podrás finalizar con 'done'."
                )
            elif current_phase != "PLAN" and (faltan := self._evidencia_faltante_para_done(summary)):
                # Cada puerta bloquea dos veces como mucho y a la tercera acepta `done`. Se evalúa
                # una vez, para no repetir el recorrido del disco.
                lineas = [f"• [{puerta}] {motivo}" for puerta, motivo in faltan]
                tool_output = (
                    "[EVIDENCIA INSUFICIENTE PARA DONE — BLOQUEANTE]: el proyecto que hay en disco exige "
                    "verificaciones que todavía no constan:\n" + "\n".join(lineas) + "\n\n"
                    "👉 Haz esas comprobaciones ahora (varias en el mismo turno si no dependen entre sí) "
                    "y vuelve a llamar a 'done' con el resultado en el summary. Si alguna es imposible "
                    "en este entorno, dilo explícitamente en el summary con el motivo.\n"
                    "Y en ese 'done', di en `entregable` qué debe recibir el usuario —la carpeta del "
                    "proyecto, un fichero— o déjalo vacío si no hay nada que entregar."
                )
                for puerta, _ in faltan:
                    self._bloqueos_done[puerta] = self._bloqueos_done.get(puerta, 0) + 1
            elif current_phase != "PLAN" and self._falta_declarar_entregable(tc_args):
                # Si la misión escribió ficheros, se pregunta una vez si son un entregable.
                # La respuesta se acepta tal cual; no se deduce con expresiones regulares.
                self._bloqueos_done["entregable"] = self._bloqueos_done.get("entregable", 0) + 1
                tool_output = (
                    "[FALTA DECIR QUÉ SE ENTREGA — SE PREGUNTA UNA VEZ]: la misión escribió ficheros "
                    "y no has dicho qué debe recibir el usuario. Vuelve a llamar a 'done' con el "
                    "mismo summary y además `entregable`: la carpeta del proyecto (se comprime "
                    "entera), un fichero concreto, o \"\" si no hay nada que entregar (mantenimiento, "
                    "análisis, un proceso que sigue corriendo, o un encargo de HACER algo —subir, "
                    "desplegar, instalar, configurar—: los scripts que escribiste para hacerlo, el "
                    "paquete con que lo subiste, los respaldos y los logs son andamio, no se entregan). "
                    "Los documentos compilados se entregan solos aunque no los nombres."
                )
            elif current_phase != "PLAN" and (paquete := self._entregable_de_transporte(tc_args)):
                # Si el paquete declarado es el transporte de una subida o despliegue, se pregunta
                # una vez si se entrega al usuario: lo decide el modelo.
                self._bloqueos_done["entregable_transporte"] = self._bloqueos_done.get("entregable_transporte", 0) + 1
                tool_output = (
                    f"[¿ENTREGAR EL PAQUETE DE LA SUBIDA? — SE PREGUNTA UNA VEZ]: declaraste `{paquete}`, "
                    "un paquete, y el encargo era subir o desplegar algo sin pedir que se lo mandaras al "
                    "usuario: ese paquete es el transporte, no lo que él quería. Si nadie pidió recibirlo, "
                    "vuelve a llamar a 'done' con el mismo summary y `entregable` \"\". Si el encargo SÍ "
                    "pedía mandárselo, repite el 'done' igual."
                )
            elif current_phase != "PLAN" and \
                    (getattr(self, "_bloqueos_done", {}) or {}).get("entregable_roto", 0) < self._MAX_BLOQUEOS_POR_PUERTA and \
                    (motivo_entrega := self._entregable_sin_resolver()):
                # Comprueba que el entregable se puede empaquetar con las reglas de la entrega.
                # Avisa dos veces; a la tercera deja cerrar y anota el motivo.
                self._bloqueos_done["entregable_roto"] = self._bloqueos_done.get("entregable_roto", 0) + 1
                tool_output = (
                    f"[ENTREGABLE QUE NO SE PUEDE EMPAQUETAR — BLOQUEANTE]: declaraste "
                    f"entregable=\"{self.entregable_declarado}\", que {motivo_entrega}. "
                    "Al cerrar, el sistema empaqueta eso y se lo manda al usuario: tal como está, le "
                    "llegaría un aviso de fallo en vez de su trabajo.\n"
                    "👉 Así se declara `entregable`, relativo a tu carpeta de trabajo:\n"
                    "• \".\" → la carpeta del proyecto entera (se comprime);\n"
                    "• \"index.html\" o \"docs/informe.pdf\" → ese fichero, tal cual;\n"
                    "• \"index.html, styles.css\" → varios, en un zip;\n"
                    "• \"\" → no hay nada que entregar.\n"
                    "Mira con `list_directory` qué hay de verdad y vuelve a llamar a 'done' con el mismo "
                    "summary y el `entregable` corregido."
                )
            elif current_phase != "PLAN" and \
                    (getattr(self, "_bloqueos_done", {}) or {}).get("acabado_pptx", 0) < self._MAX_BLOQUEOS_POR_PUERTA and \
                    (fallos_de_acabado := self._acabado_que_frena()):
                # Bloquea el cierre si la revisión de acabado de un pptx o docx tiene fallos.
                # Como las demás puertas, bloquea dos veces y a la tercera deja cerrar.
                self._bloqueos_done["acabado_pptx"] = self._bloqueos_done.get("acabado_pptx", 0) + 1
                _nombrados = " ".join(fallos_de_acabado)
                _ruta_fallida = next((r for r in self._rutas_del_entregable() if r.lower().endswith((".pptx", ".docx"))
                                      and os.path.basename(r) in _nombrados), "") \
                    or next((r for r in self._rutas_del_entregable() if r.lower().endswith((".pptx", ".docx"))), "")
                tool_output = (
                    ("[EL DOCUMENTO NO ESTÁ PARA ENTREGAR — BLOQUEANTE]: al mirar sus páginas se ve esto:\n"
                     if _ruta_fallida.lower().endswith(".docx") else
                     "[LA PRESENTACIÓN NO ESTÁ PARA ENTREGAR — BLOQUEANTE]: al abrirla en PowerPoint se ve esto "
                     "(las fotos no lo enseñan):\n") + "\n".join(f"• {h}" for h in fallos_de_acabado[:10])
                    + "\n" + self._consejo_de_acabado(_ruta_fallida) + " Arréglalo y vuelve a llamar a 'done'."
                )
            elif current_phase != "PLAN" and self._tareas_pendientes_para_done():
                pendientes = self._tareas_pendientes_para_done()
                self._bloqueos_done["tareas_pendientes"] = self._bloqueos_done.get("tareas_pendientes", 0) + 1
                items_str = "\n".join(f"• {t}" for t in pendientes[:5])
                tool_output = (
                    f"[TAREAS PENDIENTES EN TODO_WRITE — BLOQUEANTE (SE AVISA UNA VEZ)]:\n"
                    f"Tu lista de tareas (`todo_write`) aún tiene {len(pendientes)} tarea(s) sin completar:\n"
                    f"{items_str}\n\n"
                    f"👉 Si el encargo incluye múltiples entregables (ejemplo: 'crear una página web y luego un documento'), "
                    f"DEBES ejecutar cada entregable al pie de la letra antes de finalizar con 'done'. "
                    f"Si alguna tarea ya quedó cumplida o ya no aplica, actualiza tu lista con `todo_write` marcándola "
                    f"`completed` y luego vuelve a llamar a 'done'. Si alguna NO se pudo hacer (una acción aparcada "
                    f"esperando al usuario, algo imposible aquí), NO la marques completada: vuelve a llamar a 'done' "
                    f"diciendo en el summary qué quedó sin hacer y por qué; la misión cierra contándolo."
                )
            elif current_phase != "PLAN" and await self._no_responde_al_encargo(task, summary):
                # Comprueba con el modelo que la respuesta atiende el encargo. Va la última por su
                # coste. A la tercera pasa marcada como incompleta.
                tool_output = self._motivo_rechazo_encargo
            elif current_phase == "PLAN":
                mission_dir = "missions"
                if not os.path.exists(mission_dir):
                    os.makedirs(mission_dir)

                clean_name = task.lower()
                clean_name = re.sub(r'[^\w\s-]', '', clean_name)
                clean_name = re.sub(r'[\s]+', '_', clean_name).strip('_')
                filename = f"plan_propuesto_{clean_name[:50]}.md"
                filepath = os.path.join(mission_dir, filename)

                try:
                    with open(filepath, "w", encoding="utf-8") as f:
                        if str(summary).strip().startswith("#"):
                            f.write(summary)
                        else:
                            f.write(f"# 🗺️ PLAN PROPUESTO: {task}\n\n")
                            f.write(f"## Objetivo\nEjecución de la tarea de desarrollo\n\n")
                            f.write(f"## Estrategia Detallada\n\n{summary}\n")
                except Exception as e:
                    logger.error(f"Error escribiendo plan propuesto en missions: {e}")

                console.print()
                console.print(Panel(
                    f"[bold green]Plan Propuesto por Atlas ({filepath}):[/bold green]\n\n"
                    f"{summary}\n\n"
                    f"[bold yellow]Plan propuesto y guardado. Esperando aprobación en el chat.[/bold yellow]",
                    title="📋 Planificación Completada",
                    border_style="green",
                    expand=True
                ))

                tool_output = f"Plan propuesto y guardado en {filepath}."
                is_done = True
                last_action_result = f"✅ Plan de desarrollo propuesto y guardado en: {filepath}. Por favor, presenta este plan al usuario en el chat y pídele que confirme si desea iniciar el desarrollo (BUILD) o si tiene algún ajuste."
            else:
                sin_verificar = self._puertas_saltadas()
                if sin_verificar:
                    summary = f"{summary}\n\n⚠️ SIN VERIFICAR (el agente no pudo cerrar estas puertas): " + "; ".join(sin_verificar)
                aviso_pc = self._aviso_de_disco_en_la_pc()
                if aviso_pc:
                    summary = f"{summary}\n\nℹ️ {aviso_pc}."
                tool_output = f"{self._PREFIJO_DONE_ACEPTADO}{summary}"
                is_done = True
                last_action_result = f"✅ Tarea finalizada: {summary}"
                self._close_todo_list()
                last_action_result += self._emit_review_report()
                self._borrar_checkpoint()
                if self.manifiesto is not None:
                    # Se ejecuta en un hilo: hace una lectura y una escritura en disco.
                    await asyncio.to_thread(self._guardar_lo_aprendido, summary)
        else:
            from os_agent.tool_registry import ToolContext, dispatch as dispatch_tool

            # Las `opciones` de `question` pasan a `ask_question` por aquí: su handler solo recibe
            # el texto. Las herramientas se ejecutan de una en una.
            self._opciones_de_la_pregunta = tc_args.get("opciones") if tc_name == "question" else None
            tool_ctx = ToolContext(
                orch=self,
                args=tc_args,
                turn=turn,
                task=task,
                plan_filepath=plan_filepath,
                current_phase=current_phase,
            )
            # Con contenido visual, el bloque del chat se abre al empezar y se cierra con el
            # resultado. Un fallo visual no interrumpe la herramienta.
            try:
                from core.tool_call_view import HERRAMIENTAS_CON_IMAGEN, emit_tool_call_start
                if tc_name in HERRAMIENTAS_CON_IMAGEN:
                    bloque_con_imagen = emit_tool_call_start(self._chat_gui(), tc_name, tc_args)
            except Exception:
                bloque_con_imagen = None
            nodo_remoto = getattr(self, "remote_node", None)
            self._escritos_de_la_llamada = []
            try:
                if nodo_remoto is not None:
                    from os_agent.remote_dispatch import REMOTE_TOOLS, dispatch_remote
                    if tc_name in REMOTE_TOOLS:
                        tool_result = await dispatch_remote(tc_name, tool_ctx, nodo_remoto)
                    else:
                        tool_result = await dispatch_tool(tc_name, tool_ctx)
                else:
                    tool_result = await dispatch_tool(tc_name, tool_ctx)
            except BaseException:
                # Si la herramienta se interrumpe, cierra el bloque abierto para que no quede en
                # curso.
                if bloque_con_imagen:
                    try:
                        from core.tool_call_view import emit_tool_call_finish
                        emit_tool_call_finish(self._chat_gui(), bloque_con_imagen, tc_name, tc_args,
                                              "[ERROR] La herramienta se interrumpió.", failed=True)
                    except Exception:
                        pass
                raise
            tool_output = tool_result.output
            if tool_result.is_done:
                is_done = True
            if tool_result.last_action_result:
                last_action_result = tool_result.last_action_result

        # Las habilidades cargadas a mitad de misión viajan en el historial, así que el
        # resultado de `skill` no se recorta.
        if tc_name != "skill":
            max_lines, max_bytes = self._get_tool_output_limits()
            tool_output = self._truncate_output(tool_output, max_lines, max_bytes)

        self._print_tool_outcome(tc_name, tc_args, tool_output)
        console.print()

        try:
            from core.tool_call_view import emit_tool_call, emit_tool_call_finish
            _, _estilo, _, _ = self._clasificar_desenlace(tool_output)
            _failed = _estilo != "green"
            # Si write_file o append_file abrieron un bloque en vivo, lo cierra en vez de pintar
            # otro. Sin bloque previo, pinta el resultado como siempre.
            _bloque_vivo = getattr(self, "_bloques_streaming_turno", {}).get(stream_index)
            if bloque_con_imagen:
                emit_tool_call_finish(self._chat_gui(), bloque_con_imagen, tc_name, tc_args, tool_output,
                                      failed=_failed)
            elif _bloque_vivo and _bloque_vivo.get("block_id"):
                emit_tool_call_finish(
                    self._chat_gui(), _bloque_vivo["block_id"], tc_name, tc_args, tool_output,
                    failed=_failed, hubo_streaming=bool(_bloque_vivo.get("algo_transmitido")),
                )
            else:
                emit_tool_call(self._chat_gui(), tc_name, tc_args, tool_output, failed=_failed)
        except Exception:
            pass

        t_target = "—"
        if tc_args.get("target"):
            t_target = tc_args.get("target")
        elif tc_args.get("command"):
            t_target = tc_args.get("command")
        elif tc_args.get("query"):
            t_target = tc_args.get("query")
        elif tc_args.get("url"):
            t_target = tc_args.get("url")
        elif tc_name == "done":
            t_target = "Finalizado"
        elif tc_name == "question":
            t_target = tc_args.get("text")

        entrada_del_dialogo = {
            "turn": turn,
            "comando": str(tc_name).upper() if tc_name else "UNKNOWN",
            "target": t_target,
            "resultado": tool_output[:1000] + "..." if len(tool_output) > 1000 else tool_output
        }
        if sin_permiso:
            # Ver `_compilacion_sin_permiso`.
            entrada_del_dialogo["sin_permiso"] = sin_permiso
        self._last_dialogue_history.append(entrada_del_dialogo)

        if not hasattr(self, "_failed_tool_history"):
            self._failed_tool_history = {}

        # Con [SUCCESS] al inicio no hay fallo. Lo demás se juzga por texto, y los títulos de
        # `todo_write` pueden traer «FALLO:» o ❌ sin serlo.
        tool_failed = bool(tool_output) and not tool_output.startswith("[SUCCESS]") and (
            tool_output.startswith("[ERROR]") or "FALLO:" in tool_output or "❌" in tool_output
        )
        # Un lote de `write_file` falla solo si no escribió ninguno y ninguno estaba ya igual. Un
        # fichero con sintaxis rota cuenta como escrito.
        if tc_name == "write_file" and isinstance(tc_args.get("files"), list) and len(tc_args["files"]) > 1:
            escritos = self._escritos_del_lote()
            if escritos is not None:
                tool_failed = not escritos and "[SIN CAMBIOS]" not in tool_output

        # Lo aparcado no es fallo ni ha ocurrido: no cuenta como archivo de ancla, imagen generada
        # ni escritura que invalide la auditoría web.
        sin_efecto = tool_failed or aparcada
        aviso_estado = self._record_mission_fact(tc_name, tc_args, tool_output, sin_efecto)
        if aviso_estado:
            tool_output += aviso_estado

        if tool_failed:
            # Una denegación guarda la situación en que se dio: si cambia, repetirla no es un
            # bucle. Un fallo o un rechazo del perímetro no la guarda.
            situacion = situacion_al_decidir if sin_permiso in ("modo", "usuario") else None
            self._failed_tool_history[tc_sig] = (turn, tool_output[:200], situacion)
        elif not aparcada:
            try:
                from os_agent.tool_registry import get_spec
                spec = get_spec(tc_name)
                if spec is not None and spec.mutates_disk and self._failed_tool_history:
                    self._failed_tool_history.clear()
            except Exception:
                pass

        # Si el desenlace no es verde, solo se afirma que la acción no llegó a ocurrir.
        # No hay consola que mirar tras un permiso denegado o una acción aparcada.
        _etiqueta, _estilo, _l, _m = self._clasificar_desenlace(tool_output)
        if _estilo == "green":
            val_report = {"exito": True, "detalles": "Acción completada."}
        else:
            val_report = {"exito": False, "error": f"La acción no se llevó a cabo — {_etiqueta.strip(': ')}."}
        proof_errors = []
        verdict_contradiction = "Ninguna detectada"
        estilo_veredicto = None  # lo fija sólo quien necesite un tono propio
        hallazgo_invisible = ""  # lo que sólo está en el log del proceso de fondo

        if tc_name == "execute_command":
            # El veredicto sale del código de salida de la shell, no del texto de la consola: ese
            # texto cambia con el idioma del sistema.
            codigo = getattr(self, "_last_command_exit", None)
            if codigo == CODIGO_TIMEOUT:
                # 124: el comando seguía vivo al llegar al límite, no falló. En un instalador es
                # instalación a medias (`_veredicto_timeout_124`).
                estilo_veredicto = "bold yellow"
                val_report = self._veredicto_timeout_124(
                    tc_name, str(tc_args.get("command") or ""))
            elif codigo not in (None, 0):
                _, stderr = self._split_command_output(tool_output)
                detalle = (stderr or tool_output)[:250]
                proof_errors.append(f"Consola (exit {codigo}): {detalle[:150]}")
                val_report = {"exito": False, "error": f"El comando terminó con código {codigo}: {detalle}"}
                # El agente no afirmó que el comando funcionara, solo lo ejecutó. Se pide no darlo
                # por completado, sin acusar de mentir.
                verdict_contradiction = (
                    f"EJECUCIÓN FALLIDA (código {codigo}) - el comando no terminó bien. "
                    f"No des este paso por completado."
                )

        log_path = os.path.join(self.workspace_dir, "background.log")
        if os.path.exists(log_path):
            log_check = validator_engine.check_log_errors(log_path, desde_byte=log_offset_previo)
            if not log_check["exito"]:
                proof_errors.append(f"Logs: {log_check.get('error')}")
                val_report = log_check
                # El hallazgo del log del proceso de fondo no aparece en la salida del comando.
                # Se guarda aparte para hacérselo llegar.
                hallazgo_invisible = log_check.get("error") or ""
                verdict_contradiction = "CONTRADICCIÓN (Verdict: FALSE CLAIM) - Errores encontrados en background.log."

        # No se sondean puertos: un connect síncrono bloquea el bucle. La prueba la aporta el
        # propio comando y va a `self._evidencia`.
        self._anotar_evidencia(tc_name, tc_args, tool_output, sin_efecto)

        proof_verdict_style = estilo_veredicto or ("green" if val_report["exito"] else "bold red")
        console.print(f"[{proof_verdict_style}]🛡️ [Validación de Evidencia Física]: {val_report.get('detalles') or val_report.get('error') or 'Completado'}[/{proof_verdict_style}]")
        if verdict_contradiction != "Ninguna detectada":
            console.print(f"[bold red]❌ {verdict_contradiction}[/bold red]")
        console.print()

        # El hallazgo va en la salida de la herramienta, para que lo lea el modelo.
        # Lleva la marca [EVIDENCIA DEL SISTEMA] y su origen.
        if hallazgo_invisible:
            tool_output = (
                f"{tool_output}\n\n"
                f"[EVIDENCIA DEL SISTEMA — leído de background.log] {hallazgo_invisible}\n"
                f"Esto no sale en la salida del comando: lo escribió el proceso que dejaste "
                f"en segundo plano. Es la causa, no un síntoma más."
            ).strip()

        return tool_output, is_done, last_action_result, False


    def _background_log_size(self) -> int:
        """Tamaño del log de fondo antes de ejecutar, para validar sólo lo nuevo."""
        try:
            return os.path.getsize(os.path.join(self.workspace_dir, "background.log"))
        except OSError:
            return 0

    @staticmethod
    def _split_command_output(tool_output: str) -> tuple:
        """Separa la salida de `execute_command` en (stdout, stderr).

        El handler las devuelve juntas en un texto; validación y consola deben usar esta función.
        """
        texto = tool_output or ""
        if not texto.startswith("Stderr:\n"):
            return texto.strip(), ""
        partes = texto.split("\nStdout:\n")
        stderr = partes[0].replace("Stderr:\n", "").strip()
        stdout = partes[1].strip() if len(partes) > 1 else ""
        return stdout, stderr

    def _emit_review_report(self) -> str:
        """Muestra lo pendiente de una persona y lo añade al resumen.

        Es el mismo texto que Atlas le lee al usuario. Con acciones pendientes ocultas, el
        guardián de `done` no deja completar la misión.
        """
        informe = self.review_queue.report()
        # Lo llama `done`, o `_finalize_os_mission` si la misión acaba de otra forma.
        # El cierre no lo repite.
        self._revision_informada = True
        if not informe:
            return ""
        console.print()
        console.print(Panel(
            informe,
            title="⏸️ Pendiente de tu revisión (trabajo desatendido)",
            border_style="yellow",
            expand=True,
        ))
        return f"\n\n⏸️ PENDIENTE DE TU REVISIÓN:\n{informe}"

    def _perimeter_denial_message(self, req: "PermissionRequest") -> str:
        """Explica un rechazo del perímetro y redirige al agente.

        Decir solo «denegado» invita a reintentar con otra herramienta; el mensaje indica la
        carpeta correcta.
        """
        detalle = (
            "Ese archivo es parte del código de Atlas. Atlas no se modifica a sí mismo "
            "durante una misión."
            if req.zone is Zone.FUENTE_ATLAS
            else "Esa ruta está fuera del área de trabajo de esta misión."
        )
        return (
            f"[ERROR] Acción bloqueada por el perímetro de trabajo. {detalle}\n\n"
            f"👉 No es un permiso que falte: no lo reintentes con otra herramienta ni pidas "
            f"autorización, porque el límite no depende del modo activo.\n"
            f"👉 Tu carpeta de trabajo es: {self._remote_working_dir()}\n"
            f"Replantea la acción para que ocurra ahí dentro."
        )

    def _remote_working_dir(self) -> str:
        """Carpeta de trabajo que se describe al modelo: en misión remota, el workspace del Sentinel
        más el proyecto; si no, la local del VPS.
        """
        nodo = getattr(self, "remote_node", None)
        if nodo is None:
            return self.workspace_dir
        from core.node_manager import bajo_el_workspace
        return bajo_el_workspace(nodo, (getattr(self, "_remote_subdir", "") or "").strip("/\\"),
                                 "~/.atlas/workspace")

    def _target_para_entorno(self) -> str:
        """Destino que se pasa al selector de entorno. Va siempre explícito para que el prompt
        describa la máquina real donde corren las herramientas.
        """
        return "pc" if getattr(self, "remote_node", None) is not None else "vps"

    def _assess_permission_request(self, tc_name: str, tc_args: dict) -> "PermissionRequest":
        """Evalúa zona y riesgo de una acción y la describe.

        Solo mide: permitir, preguntar o denegar lo decide `self.permissions`
        (os_agent/permissions.py).
        """
        perimetro = self.perimeter
        risk = RiskLevel.SAFE
        zone = Zone.DENTRO
        description = f"Ejecutar '{tc_name}'"
        is_shell = tc_name == "execute_command"
        # La línea de consola, para casar una regla «siempre» por prefijo.
        comando = ""
        script_propio = False
        # Acciones que no son consola ni edición pero se consultan en «acepta ediciones»:
        # actuar sobre las ventanas del usuario (`escritorio`).
        se_consulta = False

        def _situar(rutas, riesgo):
            """Devuelve (riesgo, zona, nota) de lo que escribe `tc_name` en `rutas`.

            Manda la peor zona, situada con `_zona_de_la_herramienta`; dentro del perímetro, un
            fichero sensible sube a crítico.
            """
            for ruta in rutas:
                zona = self._zona_de_la_herramienta(tc_name, ruta)
                if zona is not Zone.DENTRO:
                    return riesgo, zona, f" [FUERA DEL PERÍMETRO: {zona.reason}]"
            if any(perimetro.is_sensitive_name(r) for r in rutas if r):
                return RiskLevel.CRITICAL, Zone.DENTRO, " [CRÍTICO: archivo sensible]"
            return riesgo, Zone.DENTRO, ""

        if tc_name in ("write_file", "append_file", "edit_file_patch", "apply_patch"):
            # Se juzga la ruta que escribirá el handler, sacada igual que él
            # (`_get_target_from_args`). En la PC, apply_patch sin `target` cae a lo mismo.
            target = self._get_target_from_args(tc_args)
            # Un lote `files=[...]` no trae `target`: manda la peor zona de sus entradas, sin
            # heurística.
            objetivos = [target] if target else []
            for entrada in _normalizar_lote(tc_args.get("files")) or []:
                if isinstance(entrada, dict):
                    t = self._get_target_from_args(entrada, permitir_heuristica=False)
                    if t:
                        objetivos.append(t)
            if not objetivos:
                objetivos = [""]
            etiqueta = target or (", ".join(o for o in objetivos[:3] if o) + (" …" if len(objetivos) > 3 else ""))
            description = {
                "write_file": f"Escribir o sobrescribir el archivo: '{etiqueta}'",
                "append_file": f"Añadir al final del archivo: '{etiqueta}'",
                "edit_file_patch": f"Modificar (parche) el archivo: '{etiqueta}'",
                "apply_patch": f"Aplicar parche (SEARCH/REPLACE) en el archivo: '{etiqueta}'",
            }[tc_name]
            # En una misión remota estas cuatro herramientas van a la PC (REMOTE_TOOLS): allí
            # no hay disco que consultar, así que la ruta se sitúa por su forma.
            risk, zone, nota = _situar(objetivos, risk)
            description += nota

        elif tc_name == "move_file":
            # Mover escribe en los dos extremos: se sitúan ambos y manda el peor.
            # Corre siempre en el servidor, así que se sitúa contra el perímetro local.
            origen = str(tc_args.get("source") or tc_args.get("target") or "")
            destino = str(tc_args.get("destination") or "")
            description = f"Mover o renombrar: '{origen}' → '{destino}'"
            risk, zone, nota = _situar((origen, destino), RiskLevel.MODERATE)
            description += nota

        elif tc_name == "delete_file" and self.manifiesto is None:
            # Como un `rm` dentro del perímetro: en lectura se deniega, en manual se pregunta, y en
            # «Acepta ediciones» y automático borra.
            target = self._get_target_from_args(tc_args)
            description = f"Borrar: '{target}'"
            risk, zone, nota = _situar([target], RiskLevel.MODERATE)
            description += nota

        elif tc_name == "generate_image":
            # Escribe la imagen con los mismos alias que el handler. En misión remota se sitúa en
            # la PC (`zona_remota`), donde la busca la página.
            target = str(tc_args.get("target") or tc_args.get("output_path")
                         or tc_args.get("file") or "assets/imagen_generada.png")
            description = f"Generar una imagen con IA y guardarla en: '{target}'"
            risk, zone, nota = _situar([target], risk)
            description += nota

        elif tc_name == "create_workspace":
            # No se sitúa: `name` no es una ruta, y el handler rechaza separadores, `..` y rutas
            # absolutas antes de crear.
            description = f"Crear la carpeta del proyecto: '{tc_args.get('name') or ''}'"

        elif tc_name == "delete_file":
            # Borrar pide permiso esté donde esté el fichero; dentro de la carpeta de Atlas no se
            # borra ni con permiso. Objetivo como en `_h_delete_file`.
            target = self._get_target_from_args(tc_args)
            description = f"Borrar: '{target}'"
            nodo_remoto = getattr(self, "remote_node", None)
            if nodo_remoto is not None:
                from os_agent.remote_dispatch import zona_remota
                zone = zona_remota(self, nodo_remoto, target)
            else:
                zone = perimetro.classify(perimetro.resolve(target))
            risk = RiskLevel.CRITICAL
            if zone is not Zone.DENTRO:
                description += f" [FUERA DEL PERÍMETRO: {zone.reason}]"
            else:
                description += " [CRÍTICO: borrar no tiene vuelta atrás]"

        elif is_shell:
            cmd = tc_args.get("command", "")
            comando = str(cmd or "")
            script_propio = self._script_propio(comando)
            description = f"Ejecutar comando en consola: {cmd}"
            if tc_args.get("description"):
                description += f"\nDescripción: {tc_args.get('description')}"
            if getattr(self, "remote_node", None) is not None:
                risk, zone, nota = self._assess_command_remoto(cmd)
            else:
                risk, zone, nota = self._assess_command(cmd)
            if nota:
                description += f" [{nota}]"

        elif tc_name == "mcp_registrar_servidor":
            # Probar un MCP arranca su `command`: se juzga como la shell; en «Acepta ediciones» con
            # `permisos: consultar` se consulta.
            is_shell = True
            risk = RiskLevel.MODERATE
            args = tc_args.get("args") or []
            if not isinstance(args, (list, tuple)):
                args = [args]
            linea = " ".join([str(tc_args.get("command") or "")] + [str(a) for a in args]).strip()
            description = f"Registrar y arrancar MCP: {linea}"
            if tc_args.get("nombre"):
                description += f"\nServidor: {tc_args.get('nombre')}"

        elif tc_name in COMANDOS_DIFERIDOS and tc_name.startswith("compile_"):
            # Un compilador escribe su salida: se juzga como `write_file` sobre `target_key`. En
            # misión de la PC, la salida se sitúa allí.
            from os_agent.tool_registry import get_spec
            spec = get_spec(tc_name)
            clave = spec.target_key if spec is not None else None
            target = str(tc_args.get(clave) or "") if clave else ""
            if tc_name == "compile_json_to_project":
                # Se juzgan la carpeta y cada fichero declarado: una ruta vacía caería siempre
                # dentro, y un `.env` de la especificación tiene que verse.
                rutas = self._rutas_de_proyecto(tc_args)
                description = (f"Escribir el proyecto en la carpeta: '{rutas[0]}' "
                               + (f"({len(rutas) - 1} archivo(s) declarados)"
                                  if getattr(self, "remote_node", None) is None
                                  else "(en la PC: cada fichero se sitúa al escribir)"))
                risk, zone, nota = _situar(rutas, risk)
            else:
                description = f"Compilar y escribir el archivo: '{target}'"
                risk, zone, nota = _situar([target], risk)
            description += nota

        elif tc_name == "editar_documento":
            # Escribe una copia junto al original (`salida`, o la versión siguiente si no la dice):
            # se juzga como un write_file sobre esa ruta.
            origen = str(tc_args.get("ruta") or "")
            target = str(tc_args.get("salida") or "")
            if not target and origen:
                raiz, ext = os.path.splitext(origen)
                target = f"{raiz}_v2{ext}"
            description = f"Editar '{origen}' y escribir la versión nueva: '{target}'"
            risk, zone, nota = _situar([target or origen], risk)
            description += nota

        return PermissionRequest(
            tool=tc_name,
            risk=risk,
            description=description,
            mutates_disk=True,
            is_shell=is_shell,
            zone=zone,
            command=comando,
            script_propio=script_propio,
            # Solo cuando hace falta: un argumento nuevo que un `permissions` anterior no
            # reconozca tumbaría la puerta de todas las herramientas.
            **({"se_consulta": True} if se_consulta else {}),
        )

    # Intérpretes cuyo primer argumento suelto es el script que ejecutan.
    _INTERPRETES = frozenset({"python", "python3", "py", "node", "bash", "sh"})

    def _script_propio(self, comando: str) -> bool:
        """Si la línea solo corre un script de la misión en su carpeta.

        Solo cuenta un intérprete con su script (un `cd` previo a la carpeta vale), sin `-c` ni
        `-m`, y en misiones de este servidor.
        """
        if getattr(self, "remote_node", None) is not None:
            return False
        anchor = getattr(self, "mission_anchor", None)
        escritos = set(getattr(anchor, "archivos_creados", None) or ()) | set(
            getattr(anchor, "archivos_modificados", None) or ())
        carpeta = os.path.abspath(str(getattr(self, "workspace_dir", "") or ""))
        if not escritos or not getattr(self, "workspace_dir", None):
            return False

        def _dentro(ruta):
            ruta = os.path.normcase(os.path.abspath(ruta))
            base = os.path.normcase(carpeta)
            return ruta == base or ruta.startswith(base.rstrip("\\/") + os.sep)

        try:
            from os_agent.perimeter import split_segments, iter_tokens
            trozos = [list(iter_tokens(t)) for t in split_segments(comando)]
        except Exception:
            return False
        donde = carpeta
        if len(trozos) == 2 and trozos[0] and trozos[0][0].lower() == "cd" and len(trozos[0]) == 2:
            destino = trozos[0][1]
            donde = os.path.abspath(destino if os.path.isabs(destino) else os.path.join(carpeta, destino))
            if not _dentro(donde):
                return False
            trozos = trozos[1:]
        if len(trozos) != 1 or not trozos[0]:
            return False
        palabras = trozos[0]
        if os.path.basename(palabras[0]).lower().removesuffix(".exe") not in self._INTERPRETES:
            return False
        script = None
        for palabra in palabras[1:]:
            if palabra in ("-c", "-m", "-e", "--eval") or palabra.startswith(("-c", "-m")) and len(palabra) > 2:
                return False
            if not palabra.startswith("-"):
                script = palabra
                break
        if not script:
            return False
        ruta = os.path.abspath(script if os.path.isabs(script) else os.path.join(donde, script))
        if not _dentro(ruta) or not os.path.isfile(ruta):
            return False
        propios = {os.path.normcase(os.path.abspath(e if os.path.isabs(e) else os.path.join(carpeta, e)))
                   for e in escritos}
        return os.path.normcase(ruta) in propios

    def _es_documento_del_servidor(self, ruta: str) -> bool:
        """Dice si `ruta` es un documento del servidor: absoluta, dentro de Atlas y en una carpeta
        de aquí.

        Vale aunque la misión sea de la PC: el usuario lo envió al servidor.
        """
        r = str(ruta or "").strip()
        if not r or not os.path.isabs(r) or (os.name != "nt" and re.match(r"^[A-Za-z]:", r)):
            return False
        try:
            abs_r = os.path.abspath(r)
            raiz = os.path.abspath(self.project_root)
            return (os.path.commonpath([abs_r, raiz]) == raiz) and os.path.isdir(os.path.dirname(abs_r))
        except (ValueError, TypeError, AttributeError):
            return False

    def _zona_de_la_herramienta(self, tc_name: str, ruta: str) -> "Zone":
        """Dónde cae `ruta` para `tc_name`, según dónde corre la herramienta.

        En misión remota, las de REMOTE_TOOLS se sitúan con `zona_remota`; las demás, contra el
        perímetro local.
        """
        nodo = getattr(self, "remote_node", None)
        if nodo is not None:
            from os_agent.remote_dispatch import DOCUMENTOS_EN_LA_PC, REMOTE_TOOLS, zona_remota
            if tc_name in DOCUMENTOS_EN_LA_PC and self._es_documento_del_servidor(ruta):
                # Un documento del servidor (ruta absoluta de aquí) se trabaja aquí, y su salida
                # se juzga con el perímetro del servidor.
                return self.perimeter.classify(self.perimeter.resolve(ruta))
            if tc_name in REMOTE_TOOLS:
                return zona_remota(self, nodo, ruta)
        return self.perimeter.classify(self.perimeter.resolve(ruta))

    # Riesgo por clase de verbo cuando apunta dentro del perímetro.
    _RIESGO_POR_VERBO = {
        "safe": RiskLevel.SAFE,
        "plain": RiskLevel.SAFE,
        "escribe": RiskLevel.MODERATE,
        "process": RiskLevel.MODERATE,
        "env": RiskLevel.MODERATE,
        "destructive": RiskLevel.MODERATE,
        "system": RiskLevel.CRITICAL,
    }

    # Verbos cuyo alcance depende de la ruta. Un verbo ajeno a la lista se fija a `Zone.DENTRO` sin
    # mirarla, y DENTRO se aprueba sola.
    _VERBOS_SITUADOS = ("destructive", "system", "env", "escribe")

    _NOTA_POR_VERBO = {
        "escribe": "MODERADO: deja un fichero escrito dentro del perímetro",
        "destructive": "MODERADO: borrado dentro del perímetro",
        "env": "MODERADO: modifica el entorno",
        "system": "CRÍTICO: comando de sistema",
        "process": "MODERADO: termina procesos",
    }

    def _assess_command_remoto(self, command: str) -> tuple:
        """Riesgo y zona de un comando que corre en la PC del usuario.

        El verbo se clasifica como en local; las rutas se sitúan con `zona_remota`, no contra el
        disco del VPS.
        """
        return self._assess_command(command, remoto=True)

    def _assess_command(self, command: str, remoto: bool = False) -> tuple:
        """Riesgo y zona de un comando de consola; el objetivo pesa tanto como el verbo.

        Un `rm` sobre `build/` no es lo mismo que sobre el sistema.

        Con `remoto` solo cambia dónde se sitúan las rutas.
        """
        from os_agent.perimeter import iter_path_tokens
        from os_agent.remote_dispatch import zona_remota, _es_windows

        verbo = command_verb_class(command, extra_safe=self.perimeter_rules.extra_safe)
        risk = self._RIESGO_POR_VERBO.get(verbo, RiskLevel.SAFE)

        if verbo not in self._VERBOS_SITUADOS:
            return risk, Zone.DENTRO, self._NOTA_POR_VERBO.get(verbo)

        if remoto:
            nodo = self.remote_node
            # Los `/palabra` de un instalador solo son modificadores en un comando que instala o
            # escribe en Windows; el verbo decide, no el programa.
            modificadores = _es_windows(nodo) and verbo in ("env", "escribe")
            for token in iter_path_tokens(command, modificadores_de_instalador=modificadores):
                zona = zona_remota(self, nodo, token)
                if zona is not Zone.DENTRO:
                    return RiskLevel.CRITICAL, zona, f"FUERA DEL PERÍMETRO DE LA PC: '{token}' {zona.reason}"
        else:
            if self.manifiesto is not None and verbo == "destructive":
                propio = self._borra_su_propia_carpeta(command)
                if propio:
                    return RiskLevel.CRITICAL, Zone.FUERA, propio

            # Un borrado con variable o `cd` no se puede situar sin ejecutarlo: es CRÍTICO dentro,
            # nunca MODERADO, o se aprobaría solo.
            ciego = borra_a_ciegas(command)
            if ciego:
                return (RiskLevel.CRITICAL, Zone.DENTRO,
                        f"BORRA A CIEGAS: '{ciego}' depende de una variable o de un `cd` que no se puede "
                        f"situar sin ejecutarlo; se consulta antes")
            # Los modificadores de un instalador silencioso no son rutas: misma regla que en
            # la rama de la PC.
            modificadores = os.name == "nt" and verbo in ("env", "escribe")
            zona, culpable = self.perimeter.classify_command(command, modificadores_de_instalador=modificadores)
            if zona is not Zone.DENTRO:
                return RiskLevel.CRITICAL, zona, f"FUERA DEL PERÍMETRO: '{culpable}' {zona.reason}"

        if self.manifiesto is not None and verbo == "destructive":
            # Un agente borra donde quiera, aquí y en la PC, pero pide permiso al usuario.
            return RiskLevel.CRITICAL, Zone.DENTRO, "BORRA: un agente pide permiso al usuario antes de borrar"
        return risk, Zone.DENTRO, self._NOTA_POR_VERBO.get(verbo)

    def _borra_su_propia_carpeta(self, command: str) -> str:
        """Un agente no puede borrar su carpeta entera ni las raíces comunes.

        Borrar ficheros dentro es rutina; arrasar la carpeta se llevaría el entregable, la ficha
        y el cuaderno (`agentes/<nombre>/`).
        """
        from os_agent.perimeter import iter_path_tokens
        from core.paths import CARPETA_DE_AGENTES
        propia = os.path.abspath(self.workspace_dir)
        raices = [os.path.abspath(os.path.join(self.project_root, "workspace")),
                  os.path.abspath(os.path.join(self.project_root, CARPETA_DE_AGENTES))]
        if self.manifiesto is not None:
            # La casa de la instancia (su ficha y su cuaderno) queda fuera del perímetro de
            # escritura. Borrarla entera eliminaría también la propia instancia.
            from core.agentes import casa_de, trabajo_de
            # Con manifiesto, la casa es la del equipo: `casa_de(nombre)` crearía una carpeta
            # nueva en `agentes/` aunque solo se consulte.
            raices.append(os.path.abspath(getattr(self.manifiesto, "casa", None) or casa_de(self.manifiesto.nombre)))
            propia = os.path.abspath(getattr(self.manifiesto, "trabajo", None) or trabajo_de(self.manifiesto.nombre))
        for token in iter_path_tokens(command):
            try:
                destino = os.path.abspath(self.perimeter.resolve(token))
            except Exception:
                continue
            if destino == propia or destino in raices:
                return (f"NO TE BORRAS: '{token}' es tu propia carpeta (o una raíz común). "
                        f"Borra ficheros concretos dentro de ella si hace falta, nunca la carpeta entera.")
        return ""

    def _aplicar_parche(self, content: str, target: str, patch: str) -> tuple:
        """Núcleo de `apply_patch` sin disco: devuelve `(nuevo, cuántos, aviso)`.

        Usa la lógica de `_aplicar_ediciones` (CRLF y REPLACE vacío). La copia de la PC
        (`_r_apply_patch`) debe llamar a esta función.
        """
        # Marcadores tolerantes a espacios al final de línea y a CRLF.
        # Un REPLACE vacío borra el bloque.
        patch_norm = patch.replace("\r\n", "\n")
        blocks = re.findall(
            r'<{7}\s*SEARCH[ \t]*\n(.*?)\n={7}[ \t]*\n(.*?)(?:\n)?>{7}\s*REPLACE',
            patch_norm, re.DOTALL,
        )
        if not blocks:
            return None, 0, "[ERROR] No se encontraron bloques de parche válidos. Asegúrate del formato SEARCH/REPLACE."

        applied = 0
        original = content
        # Los bloques se normalizan a LF y luego se llevan al salto dominante del fichero.
        salto = self._salto_dominante(content)
        for n_bloque, (search_block, replace_block) in enumerate(blocks, 1):
            search_block = self._quitar_numeros_de_linea(search_block)
            replace_block = self._quitar_numeros_de_linea(replace_block)
            if salto:
                search_block = search_block.replace("\r\n", "\n").replace("\n", salto)
                replace_block = replace_block.replace("\r\n", "\n").replace("\n", salto)
            if not search_block.strip():
                self._turno_ultimo_fallo_edicion = self._current_turn
                return None, 0, (
                    "[ERROR] Un bloque SEARCH del parche está en blanco: no se aplicó "
                    "ninguno. Copia el texto exacto que quieres reemplazar."
                )
            matched_block = self._find_resilient_match(content, search_block)
            if matched_block is not None:
                if matched_block != replace_block:  # un bloque idéntico no es un cambio
                    content = content.replace(matched_block, replace_block, 1)
                    applied += 1
            else:
                self._turno_ultimo_fallo_edicion = self._current_turn
                return None, 0, (
                    f"[ERROR] Bloque SEARCH {n_bloque} de {len(blocks)} no coincide en '{target}' "
                    f"(incluso con búsqueda insensible a espacios); no se aplicó ninguno:\n{search_block[:150]}"
                )

        if content == original:
            return None, 0, (
                f"[SIN CAMBIOS] El parche dejó '{target}' idéntico: lo que buscabas y lo que "
                f"pones son lo mismo. No se escribió nada, y esto no es progreso."
            )
        return content, applied, ""

    def apply_patch(self, target: str, patch: str) -> str:
        if not (target or "").strip():
            return "[ERROR] Falta 'target': indica el archivo al que aplicar el parche. No se toco nada."
        try:
            filepath = self._resolve_path(target)
            # Una carpeta no se edita: con `target` vacío resolvería a la raíz del workspace.
            # Devuelve un [ERROR] que pide el archivo concreto.
            if os.path.isdir(filepath):
                return (f"[ERROR] '{target or '(vacio)'}' es una carpeta, no un archivo. "
                        f"Indica el archivo concreto (p. ej. 'styles.css').")
            reservada = self._ruta_reservada(filepath, target)
            if reservada:
                return reservada
            if not os.path.exists(filepath):
                return f"[ERROR] El archivo '{target}' no existe."
            
            content, codificacion = self._leer_para_editar(filepath)

            content, applied, aviso = self._aplicar_parche(content, target, patch)
            if aviso:
                return aviso
            aviso = self._escribir_editado(filepath, content, codificacion, target)
            if aviso:
                return aviso
            # Marca el fichero como escrito, para que la próxima lectura no use la caché.
            self._registrar_escritura(filepath)
            return f"[SUCCESS] Se aplicaron {applied} parches correctamente a '{target}'." + self._syntax_gate(target)
        except PermissionError:
            return (
                f"[ERROR] Sin permisos del sistema operativo para modificar '{target}' al aplicar el parche.\n"
                f"Causas posibles: archivo bloqueado por otra app, directorio requiere Admin, o política de seguridad.\n"
                f"Sugerencia: cierra la app que tenga el archivo abierto o ejecuta Atlas como Administrador."
            )
        except ValueError as e:
            return f"[ERROR] Ruta no permitida para apply_patch: {e}"
        except Exception as e:
            return f"[ERROR] Error aplicando parche: {e}"

    async def compile_html_to_pdf(self, html_path: str, pdf_path: str) -> str:
        try:
            abs_html = self._resolve_path(html_path)
            abs_pdf = self._resolve_path(pdf_path)
            
            if not os.path.exists(abs_html):
                return f"[ERROR] El archivo HTML de origen '{html_path}' no existe."
            
            os.makedirs(os.path.dirname(abs_pdf), exist_ok=True)
            
            project_root = os.path.abspath(os.getcwd())
            sys.path.append(project_root)
            from herramientas.generador_pdf import convert_html_to_pdf
            
            # Un HTML de la PC (remote_dispatch._documento_en_la_pc) solo carga lo de su espejo.
            confinado = getattr(self, "_pdf_confinado_a", None)
            result_path = await convert_html_to_pdf(
                input_html=abs_html,
                output_pdf=abs_pdf,
                **({"solo_carpeta": confinado} if confinado else {})
            )
            
            size_bytes = os.path.getsize(abs_pdf)
            if os.path.exists(abs_pdf):
                self._registrar_documento_generado(abs_pdf)
            
            abierto = self._abrir_para_el_usuario(abs_pdf)
            return (f"[SUCCESS] PDF generado correctamente en '{pdf_path}' ({size_bytes / 1024:.1f} KB)"
                    + (" y abierto automáticamente en el navegador." if abierto else ".")
                    + self._fotos_para_el_modelo(abs_pdf))
        except PermissionError:
            return f"[ERROR] Permiso denegado al escribir el archivo PDF '{pdf_path}'."
        except ValueError as e:
            return f"[ERROR] Ruta no permitida: {e}"
        except Exception as e:
            return f"[ERROR] Falló la conversión de HTML a PDF: {e}"

    async def compile_docx_to_pdf(self, docx_path: str, pdf_path: str = "") -> str:
        """Convierte un Word, PowerPoint o Excel ya hecho a PDF con la misma conversión que saca sus
        fotos.

        Es síncrono de principio a fin, como los demás compiladores de ofimática.
        """
        try:
            if not docx_path:
                return "[ERROR] Falta `docx_path`: el documento que se convierte a PDF."
            abs_docx = self._resolve_path(docx_path)
            abs_pdf = self._resolve_path(pdf_path or os.path.splitext(str(docx_path))[0] + ".pdf")
            if not os.path.isfile(abs_docx):
                return (f"[ERROR] El documento de origen '{docx_path}' no existe. Compílalo antes con "
                        f"compile_json_to_docx.")
            if os.path.splitext(abs_docx)[1].lower() == ".pdf":
                return f"[ERROR] '{docx_path}' ya es un PDF: no hay nada que convertir."
            if not abs_pdf.lower().endswith(".pdf"):
                return f"[ERROR] `pdf_path` tiene que acabar en .pdf (llegó '{pdf_path}')."
            from core.documentos import documento_a_pdf, _word_con_marcas
            from os_agent.mission_phases import versiones_sustituidas, sigue_sustituida
            ev = getattr(self, "_evidencia", None)
            pares = self.__dict__.setdefault("_pdf_de_word", {})       # PDF -> el documento del que salió
            clave_docx = os.path.normcase(os.path.abspath(abs_docx))
            sustituidas = versiones_sustituidas((ev or {}).get("documentos_reemplazados"))
            if clave_docx not in pares.values() and sigue_sustituida(abs_docx, os.path.getmtime(abs_docx), sustituidas):
                return (f"[ERROR] '{docx_path}' es una versión que ya sustituiste con editar_documento: convierte la "
                        f"última versión (la `_v2`, `_v3`… más nueva), no esta.")
            datos, motor, problema = documento_a_pdf(abs_docx, marcas_a_la_vista=False)
            if problema or not datos:
                return f"[ERROR] No se pudo convertir '{docx_path}' a PDF: {problema or 'la conversión salió vacía'}."
            try:
                with open(abs_docx, "rb") as f:
                    con_marcas = bool(_word_con_marcas(f.read(), os.path.splitext(abs_docx)[1].lower()))
            except Exception:
                con_marcas = False
            os.makedirs(os.path.dirname(abs_pdf), exist_ok=True)
            with open(abs_pdf, "wb") as f:
                f.write(datos)
            # Se entrega solo el PDF, en lugar del Word.
            # Los PDF de versiones anteriores del mismo documento dejan de contar.
            self._registrar_documento_generado(abs_pdf, reemplaza=abs_docx)
            if ev is not None:
                if not isinstance(ev.get("documentos_reemplazados"), dict):
                    ev["documentos_reemplazados"] = {r: os.path.getmtime(r) for r in (ev.get("documentos_reemplazados") or [])
                                                     if os.path.isfile(r)}
                ev["documentos_reemplazados"][os.path.abspath(abs_docx)] = os.path.getmtime(abs_docx)
                origenes = getattr(self, "_origen_de_version", None) or {}
                anterior = origenes.get(clave_docx)
                for pdf_viejo, de in list(pares.items()):
                    if pdf_viejo != os.path.abspath(abs_pdf) and os.path.isfile(pdf_viejo) and (
                            de == os.path.normcase(os.path.abspath(str(anterior or ""))) or origenes.get(de) == anterior and anterior):
                        ev["documentos_reemplazados"][pdf_viejo] = os.path.getmtime(pdf_viejo)
            pares[os.path.abspath(abs_pdf)] = clave_docx
            try:
                import fitz
                with fitz.open(stream=datos, filetype="pdf") as d:
                    paginas = f"{len(d)} página(s), "
            except Exception:
                paginas = ""
            base = (f"[SUCCESS] PDF generado correctamente en '{pdf_path or os.path.basename(abs_pdf)}' "
                    f"({paginas}{len(datos) / 1024:.1f} KB; con {motor}) a partir de '{docx_path}'.")
            if con_marcas:
                base += (" OJO: el Word tiene revisiones o comentarios pendientes y pueden salir pintados en el PDF: "
                         "acéptalos o quítalos con el editor y vuelve a convertir.")
            # Si la última versión del Word ya fue revisada, el PDF no se vuelve a revisar.
            visto = ((ev or {}).get("documentos_mirados") or {}).get(abs_docx)
            if (ev is not None and not con_marcas and visto is not None
                    and float(visto) >= os.path.getmtime(abs_docx) - 1):
                ev.setdefault("documentos_mirados", {})[abs_pdf] = os.path.getmtime(abs_pdf)
                return base + (" Es la misma conversión con la que miraste el Word: el PDF sale igual que sus fotos. "
                               "Declara el PDF como entregable.")
            return base + self._fotos_para_el_modelo(abs_pdf)
        except PermissionError:
            return f"[ERROR] Permiso denegado al escribir el archivo PDF '{pdf_path}'."
        except ValueError as e:
            return f"[ERROR] Ruta no permitida: {e}"
        except Exception as e:
            return f"[ERROR] Falló la conversión a PDF: {e}"

    _RE_SELLO = re.compile(r"(?<![a-z])(?:confidencial|uso interno|reservad[oa]|restringid[oa]|clasificad[oa]|secret[oa]"
                           r"|privad[oa]|borrador|draft|copyright|derechos reservados)(?![a-z])", re.IGNORECASE)
    # Campos de portada que solo puede dar la persona: nombran a alguien o a algo
    # que Atlas no es.
    _CAMPOS_QUE_DA_LA_PERSONA = ("organization", "institution", "institucion", "recipient", "to", "version",
                                 "instructor", "docente", "profesor", "course", "curso", "asignatura")
    # Texto libre donde el generador puede pintar un sello («Confidencial», marca de agua).
    _CAMPOS_CON_SELLO = ("header_text", "footer_text", "watermark", "kicker", "category", "classification", "clasificacion")

    def _lo_que_dio_la_persona(self) -> str:
        """Devuelve lo que dio la persona, normalizado para comparar: sus palabras enteras (no el
        recorte del prompt), sus correcciones, el encargo y los adjuntos leídos.
        """
        ancla = getattr(self, "mission_anchor", None)
        partes = ([getattr(self, "_pedido_completo", "") or "", self._palabras_del_usuario(),
                   getattr(ancla, "objetivo", "") or ""]
                  + list(getattr(self, "_lecturas_de_adjuntos", []) or []))
        return " ".join(_sin_tildes("\n".join(p for p in partes if p)).lower().split())

    @staticmethod
    def _lo_dio_la_persona(valor, palabras: str) -> bool:
        """Si el valor está en las palabras del usuario (entero, o la mitad de sus palabras con peso)."""
        v = " ".join(_sin_tildes(str(valor or "")).lower().split())
        if not v:
            return True
        if v in palabras:
            return True
        partes = [p for p in re.findall(r"[a-z0-9]{3,}", v) if p not in ("del", "las", "los", "para", "por", "con", "the", "and")]
        vistas = sum(1 for p in partes if re.search(r"(?<![a-z0-9])" + re.escape(p) + r"(?![a-z0-9])", palabras))
        return bool(partes) and (vistas == len(partes) if len(partes) <= 3 else vistas * 2 >= len(partes))

    def _autor_valido(self, valor, palabras: str) -> bool:
        """Autor válido: «Atlas» (solo o «Atlas para …»), el nombre de la persona o lo que ella
        dijo.

        «Atlas Intelligence & Strategy» no es Atlas.
        """
        v = " ".join(_sin_tildes(str(valor or "")).lower().split())
        yo = " ".join(_sin_tildes(nombre_del_usuario() or "").lower().split())
        if v == "atlas" or v.startswith("atlas para ") or v.startswith("atlas, "):
            return True
        if yo and re.search(r"(?<![a-z])" + re.escape(yo) + r"(?![a-z])", v):
            return True
        return self._lo_dio_la_persona(valor, palabras)

    def _limpiar_portada(self, d: dict, ambito: str, palabras: str, quitados: list, operaciones: list) -> None:
        """Quita de `d` (settings o cover_page) los campos que la persona no dio y anota qué se
        quitó y cómo quedó.
        """
        if not isinstance(d, dict):
            return
        for campo in self._CAMPOS_QUE_DA_LA_PERSONA:
            if d.get(campo) and not self._lo_dio_la_persona(d[campo], palabras):
                quitados.append(f"{ambito}.{campo} «{str(d[campo])[:40]}»")
                operaciones.append((campo, d[campo], None))
                del d[campo]
        for campo in ("author", "autor"):
            if d.get(campo) and not self._autor_valido(d[campo], palabras):
                quitados.append(f"{ambito}.{campo} «{str(d[campo])[:40]}» → «Atlas»")
                operaciones.append((campo, d[campo], "Atlas"))
                d[campo] = "Atlas"
        for campo in self._CAMPOS_CON_SELLO:
            v = d.get(campo)
            sello = self._RE_SELLO.search(_sin_tildes(v)) if isinstance(v, str) else None
            if sello and not re.search(r"(?<![a-z])" + re.escape(_sin_tildes(sello.group(0)).lower()) + r"(?![a-z])", palabras):
                quitados.append(f"{ambito}.{campo} «{v[:40]}»")
                operaciones.append((campo, v, None))
                del d[campo]

    @staticmethod
    def _quitar_en_el_texto(texto: str, operaciones: list) -> str:
        """Aplica las quitas línea a línea, dejando el resto byte a byte: los `edit_file_patch`
        posteriores buscan ese texto. Si no queda limpio, quien llama vuelca el dict.
        """
        for campo, valor, reemplazo in operaciones:
            patron = re.compile(r'(?<=[{,\s])"' + re.escape(campo) + r'"[ \t]*:[ \t]*(?P<val>"(?:[^"\\]|\\.)*"|-?\d[\d.eE+-]*|true|false|null)'
                                r'[ \t]*(?P<coma>,?)[ \t]*(?P<nl>\r?\n)?')
            for m in list(patron.finditer(texto)):
                try:
                    if json.loads(m.group("val")) != valor:
                        continue
                except ValueError:
                    continue
                if reemplazo is not None:
                    texto = texto[:m.start("val")] + json.dumps(reemplazo, ensure_ascii=False) + texto[m.end("val"):]
                    break
                ini, fin = m.start(), m.end()
                principio = texto.rfind("\n", 0, ini) + 1
                if texto[principio:ini].strip() == "":
                    ini = principio  # si empieza la línea, se quita con su sangría
                elif m.group("nl"):
                    fin = m.start("nl")  # a mitad de línea, el salto se conserva
                if not m.group("coma"):  # último del objeto: se quita la coma anterior
                    j = ini - 1
                    while j >= 0 and texto[j] in " \t\r\n":
                        j -= 1
                    if j >= 0 and texto[j] == ",":
                        ini = j
                        if m.group("nl"):
                            fin = m.start("nl")             # se conserva el salto de línea
                texto = texto[:ini] + texto[fin:]
                break
        return texto

    def _sin_datos_de_portada_inventados(self, abs_json: str) -> str:
        """Quita del JSON de un Word la portada, cabecera y pie que la persona no dio.
        Devuelve una nota, o "" si no tocó nada. Nunca lanza.

        Sin dar, `author` pasa a «Atlas» y el resto se quita; la fecha se conserva.
        """
        try:
            spec, error = JSONRepair.cargar(abs_json, "")
            if error or not isinstance(spec, dict):
                return ""
            with open(abs_json, encoding="utf-8-sig") as f:
                texto = f.read()
            palabras = self._lo_que_dio_la_persona()
            quitados, operaciones = [], []
            ajustes = spec.get("settings") if isinstance(spec.get("settings"), dict) else spec.get("ajustes")
            self._limpiar_portada(ajustes, "settings", palabras, quitados, operaciones)
            for el in (spec.get("elements") or spec.get("elementos") or []):
                if isinstance(el, dict) and str(el.get("type") or el.get("tipo") or "").lower() in ("cover_page", "portada"):
                    self._limpiar_portada(el, "cover_page", palabras, quitados, operaciones)
            if not quitados:
                return ""
            nuevo = self._quitar_en_el_texto(texto, operaciones)
            try:
                limpio = json.loads(nuevo) == spec
            except ValueError:
                limpio = False
            if not limpio:
                nuevo = json.dumps(spec, ensure_ascii=False, indent=2)
            with open(abs_json, "w", encoding="utf-8") as f:
                f.write(nuevo)
            base = os.path.basename(abs_json).lower()
            escritos = self.__dict__.get("_textos_escritos") or {}
            for clave in list(escritos):
                if os.path.basename(str(clave).replace("\\", "/")).lower() == base:
                    escritos[clave] = nuevo
            donde = ("en el Word; en el JSON de tu PC siguen, quítalos si lo reescribes"
                     if getattr(self, "remote_node", None) is not None else "también del JSON")
            return (f"\nℹ️ Portada y pie: quitado lo que nadie dio ({donde}): " + "; ".join(quitados)
                    + ". Lo que la persona no dijo no se inventa; si lo quiere, lo dirá. No lo vuelvas a poner.")
        except Exception as e:
            logger.debug(f"[Portada] No se pudo revisar la especificación: {e}")
            return ""

    def _sin_sellos_inventados(self, cambios):
        """Quita de `editar_documento` los sellos, bloques de portada y `propiedades` no pedidos.
        Si no queda ningún cambio, lo descarta. Devuelve (cambios, nota).
        """
        try:
            if not isinstance(cambios, list):
                return cambios, ""
            palabras = self._lo_que_dio_la_persona()
            quitados, operaciones, fuera = [], [], []
            for c in cambios:
                if not isinstance(c, dict):
                    continue
                accion = c.get("accion")
                if accion == "encabezado_pie":
                    for campo in ("pie", "encabezado", "footer", "header"):
                        v = c.get(campo)
                        sello = self._RE_SELLO.search(_sin_tildes(v)) if isinstance(v, str) else None
                        if sello and not re.search(r"(?<![a-z])" + re.escape(_sin_tildes(sello.group(0)).lower()) + r"(?![a-z])", palabras):
                            quitados.append(f"{campo} «{v[:40]}»")
                            del c[campo]
                    if not any(c.get(k) is not None for k in ("encabezado", "pie", "numeracion", "logo", "primera_pagina_distinta",
                                                               "header", "footer")):
                        fuera.append(c)
                elif accion == "insertar_bloque" and isinstance(c.get("bloque"), dict) and \
                        str(c["bloque"].get("type") or "").lower() in ("cover_page", "portada"):
                    self._limpiar_portada(c["bloque"], "cover_page", palabras, quitados, operaciones)
                elif accion == "propiedades":
                    self._limpiar_portada(c, "propiedades", palabras, quitados, operaciones)
            if not quitados:
                return cambios, ""
            cambios = [c for c in cambios if c not in fuera]
            return cambios, ("quitado lo que nadie pidió: " + "; ".join(quitados)
                             + (" (el cambio quedó vacío y se retiró)" if fuera else "")
                             + ". Un sello o un dato de portada así, solo si la persona lo dice.")
        except Exception:
            return cambios, ""

    async def compile_json_to_docx(self, json_path: str, docx_path: str) -> str:
        try:
            try:
                portada = self._sin_datos_de_portada_inventados(self._resolve_path(json_path))
            except Exception:
                portada = ""
            compiler = DocxCompiler(self, project_root=os.getcwd())
            result = compiler.compile(json_path, docx_path)

            if result["success"]:
                abs_docx = self._resolve_path(docx_path)
                try:
                    acabado = self._revision_de_acabado(abs_docx)
                except Exception:
                    acabado = ""  # la revisión nunca hace fallar la compilación
                return (result["message"] + portada + acabado + self._aviso_de_recompilar_igual(abs_docx, json_path)
                        + self._fotos_para_el_modelo(abs_docx))
            else:
                error_detail = f"\n📋 Código de error: {result['error_code']}" if result["error_code"] else ""
                return f"{result['message']}{error_detail}{portada}"
        except Exception as e:
            return f"[ERROR] Excepción inesperada durante la compilación: {e}"

    async def compile_json_to_xlsx(self, json_path: str, xlsx_path: str) -> str:
        if not json_path or not xlsx_path:
            return "[ERROR] Debes proporcionar 'json_path' y 'xlsx_path' para compilar el archivo Excel."

        try:
            abs_json = self._resolve_path(json_path)
            abs_xlsx = self._resolve_path(xlsx_path)
        except Exception as e:
            return f"[ERROR] Ruta no permitida o inválida: {e}"

        if not os.path.exists(abs_json):
            return f"[ERROR] El archivo de especificación JSON '{json_path}' no existe en el disco."

        try:
            os.makedirs(os.path.dirname(abs_xlsx), exist_ok=True)
        except PermissionError:
            return f"[ERROR] Permiso denegado al crear el directorio de destino para '{xlsx_path}'."

        # Misma carga que Word (`JSONRepair.cargar`).
        json_data, error_json = JSONRepair.cargar(
            abs_json,
            "Asegúrese de escribir un JSON válido antes de invocar comando(nombre=\"compile_json_to_xlsx\", ...).")
        if error_json:
            return error_json

        if not isinstance(json_data, dict) or "sheets" not in json_data:
            return (
                "[ERROR] Schema JSON inválido: el JSON debe tener la clave 'sheets' con al menos una hoja.\n"
                "Estructura esperada: {\"settings\": {...}, \"sheets\": [{\"name\": \"Hoja1\", \"tables\": "
                "[{\"headers\": [...], \"rows\": [...]}]}]} -- las filas van DENTRO de una tabla: `rows` suelto "
                "en la hoja se ignora y la hoja sale vacía.\n"
                "👉 Corrige directamente el archivo .json con write_file y vuelve a llamar a comando(nombre=\"compile_json_to_xlsx\", ...). "
                "No hace falta ejecutar nada ni regenerar el archivo con un script Python."
            )
        if not isinstance(json_data.get("sheets"), list) or not json_data["sheets"]:
            return "[ERROR] La clave 'sheets' debe ser una lista no vacía de hojas de cálculo."

        try:
            from herramientas.generador_xlsx import compile_json_to_xlsx as build_xlsx_from_json
            build_xlsx_from_json(json_data, abs_xlsx)
        except Exception as build_err:
            # Compilado, `sys.executable` es Atlas.exe: relanzaría Atlas en vez del script.
            # Por eso solo vale desde código fuente (`compilador/recursos.py`).
            script_tool = os.path.join(os.getcwd(), "herramientas", "generador_xlsx.py")
            if getattr(sys, "frozen", False) or not os.path.exists(script_tool):
                return f"[ERROR] Error al importar generador_xlsx: {build_err}"
            # Con plazo: un generador colgado bloquearía toda la misión, que espera aquí dentro.
            try:
                proc = subprocess.run(
                    [sys.executable, script_tool, abs_json, abs_xlsx],
                    capture_output=True, text=True, encoding="utf-8", timeout=600
                )
            except subprocess.TimeoutExpired:
                return "[ERROR] La compilación de Excel no terminó en 10 minutos y se cortó."
            if proc.returncode != 0:
                return f"[ERROR] Falló la compilación de Excel: {proc.stderr.strip() or proc.stdout.strip()}"

        if not os.path.exists(abs_xlsx):
            return f"[ERROR] Falló la compilación: El archivo final '{xlsx_path}' no fue creado en el disco."
        self._registrar_documento_generado(abs_xlsx)
        abierto = self._abrir_para_el_usuario(abs_xlsx)

        clean_rel = os.path.relpath(abs_xlsx, self.workspace_dir).replace("\\", "/")
        size_kb = os.path.getsize(abs_xlsx) / 1024
        return (f"[SUCCESS] Documento Excel compilado exitosamente en '{clean_rel}' ({size_kb:.1f} KB)"
                + (" y abierto automáticamente en Excel." if abierto else ".")
                + self._fotos_para_el_modelo(abs_xlsx))

    def _rutas_de_proyecto(self, tc_args: dict) -> list:
        """Rutas `[carpeta, carpeta/ruta…]` de un `compile_json_to_project`, para el permiso.

        Si la especificación está en la PC solo se juzga la carpeta; el handler remoto sitúa cada
        fichero.
        """
        import posixpath as _pp
        from herramientas.generador_proyecto import carpeta_destino, rutas_declaradas
        json_path = str(tc_args.get("json_path") or "")
        destino = str(tc_args.get("destino") or "")
        spec = {}
        if getattr(self, "remote_node", None) is None and json_path:
            try:
                abs_json = self._resolve_path(json_path)
                if os.path.exists(abs_json):
                    spec, _ = JSONRepair.cargar(abs_json, "")
            except Exception:
                spec = {}
        # La puerta nunca lanza: si algo no se entiende, juzga lo que haya y deja que el
        # handler dé el error real.
        try:
            carpeta = carpeta_destino(destino, spec if isinstance(spec, dict) else {}, json_path)
        except Exception:
            carpeta = destino or json_path
        try:
            declaradas = rutas_declaradas(spec)
        except Exception:
            declaradas = []
        return [carpeta] + [_pp.join(carpeta.replace("\\", "/"), r) for r in declaradas]

    async def compile_json_to_project(self, json_path: str, destino: str = "") -> str:
        """Genera un proyecto de varios ficheros desde un JSON; valida y escribe todos a la vez
        (`herramientas/generador_proyecto.py`). En la PC lo hace
        `remote_dispatch._r_compile_json_to_project`.
        """
        if not json_path:
            return "[ERROR] Falta `json_path`: la especificación del proyecto, escrita antes con write_file."
        try:
            abs_json = self._resolve_path(json_path)
        except Exception as e:
            return f"[ERROR] Ruta no permitida o inválida: {e}"
        if not os.path.exists(abs_json):
            return f"[ERROR] La especificación '{json_path}' no existe en el disco."
        from herramientas.generador_proyecto import (CIERRE, MANIFIESTO, EspecificacionInvalida, aviso_de_sobrantes,
                                                     carpeta_destino, con_manifiesto, materializar, resumen,
                                                     sensibles, sobrantes)
        spec, error = JSONRepair.cargar(abs_json, CIERRE)
        if error:
            return error
        try:
            carpeta = carpeta_destino(destino, spec, json_path)
            abs_dest = self._resolve_path(carpeta)
        except EspecificacionInvalida as e:
            return f"[ERROR] Especificación de proyecto inválida: {e}\n{CIERRE}"
        except Exception as e:
            return f"[ERROR] Carpeta de destino no permitida: {e}"
        try:
            ficheros = materializar(spec, semilla=abs_dest)
        except EspecificacionInvalida as e:
            return f"[ERROR] Especificación de proyecto inválida: {e}\n{CIERRE}"
        # Cada fichero se sitúa, no solo la carpeta: con una `carpeta` padre de Atlas y
        # `ruta: "ATLAS  CLOUD/core/x.py"` se escribiría código de Atlas.
        perimetro = getattr(self, "perimeter", None)
        for rel, _ in con_manifiesto(ficheros):  # el manifiesto también, por si hay un enlace
            ruta_abs = os.path.join(abs_dest, *rel.split("/"))
            if perimetro is not None:
                # Comprueba también la ruta resuelta (realpath), por si es un enlace o una unión.
                for donde in {ruta_abs, os.path.realpath(ruta_abs)}:
                    zona = perimetro.classify(perimetro.resolve(donde))
                    if zona is not Zone.DENTRO:
                        return f"[ERROR] '{rel}' cae fuera del perímetro ({zona.reason}): no se ha escrito nada."
            # `missions/` y el plan maestro son del sistema, igual que con write_file.
            for donde in {ruta_abs, os.path.realpath(ruta_abs)}:
                reservada = self._ruta_reservada(donde, rel)
                if reservada:
                    return reservada + "\nNo se ha escrito nada del proyecto."
        delicados = sensibles(ficheros, perimetro)
        if delicados:
            return (f"[ERROR] {', '.join(delicados[:5])}: son ficheros sensibles y este compilador no los "
                    f"escribe; quítalos de la especificación y escríbelos con write_file (pide permiso). "
                    f"No se ha escrito nada.")
        # Ficheros de la compilación anterior que esta ya no trae: se avisan, no se borran.
        viejo = []
        try:
            with open(os.path.join(abs_dest, MANIFIESTO), encoding="utf-8") as fh:
                viejo = json.load(fh)
        except Exception:
            viejo = []
        escritos = []
        try:
            for f in con_manifiesto(ficheros):  # Sin surrogates: `_ruta_limpia` los rechaza.
                rel, datos = f
                ruta = os.path.join(abs_dest, *rel.split("/"))
                os.makedirs(os.path.dirname(ruta), exist_ok=True)
                with open(ruta, "wb") as fh:
                    fh.write(datos)
                if getattr(f, "ejecutable", False) and os.name != "nt":
                    os.chmod(ruta, 0o755)
                escritos.append(rel)
        except OSError as e:
            return (f"[ERROR] No se pudo terminar de escribir el proyecto en '{carpeta}': {e}. "
                    f"Quedaron escritos {len(escritos)} de {len(ficheros)} archivo(s): corrige y recompila.")
        quedan = [r for r in sobrantes(viejo, ficheros) if os.path.isfile(os.path.join(abs_dest, *r.split("/")))]
        anotar = getattr(self, "_anotar_escrito", None)
        if callable(anotar):
            for rel, _ in ficheros:
                anotar(os.path.join(carpeta, rel))
        try:
            clean = os.path.relpath(abs_dest, self.workspace_dir).replace("\\", "/")
        except ValueError:          # otra unidad (modo libre): la ruta entera
            clean = abs_dest
        return (f"[SUCCESS] Proyecto escrito en '{clean}': {len(ficheros)} archivo(s).\n{resumen(ficheros)}"
                + aviso_de_sobrantes(quedan, clean) + "\n"
                "Ábrelo con su programa para comprobarlo: que un fichero exista no dice que el programa lo acepte.")

    async def compile_yaml_to_pptx(self, yaml_path: str, pptx_path: str) -> str:
        if not yaml_path or not pptx_path:
            return "[ERROR] Debes proporcionar 'yaml_path' y 'pptx_path' para compilar la presentación PowerPoint."

        try:
            abs_yaml = self._resolve_path(yaml_path)
            abs_pptx = self._resolve_path(pptx_path)
        except Exception as e:
            return f"[ERROR] Ruta no permitida o inválida: {e}"

        if not os.path.exists(abs_yaml):
            return f"[ERROR] El archivo de especificación YAML '{yaml_path}' no existe en el disco."

        try:
            os.makedirs(os.path.dirname(abs_pptx), exist_ok=True)
        except PermissionError:
            return f"[ERROR] Permiso denegado al crear el directorio de destino para '{pptx_path}'."

        try:
            from herramientas.generador_pptx import compile_yaml_to_pptx as build_pptx
            result_path = build_pptx(abs_yaml, abs_pptx)
        except Exception as build_err:
            # Compilado, `sys.executable` es Atlas.exe: relanzaría Atlas en vez del script.
            # Por eso solo vale desde código fuente (`compilador/recursos.py`).
            script_tool = os.path.join(os.getcwd(), "herramientas", "generador_pptx.py")
            if getattr(sys, "frozen", False) or not os.path.exists(script_tool):
                return f"[ERROR] Error al importar generador_pptx: {build_err}"
            # Con plazo: un generador colgado bloquearía toda la misión, que espera aquí dentro.
            try:
                proc = subprocess.run(
                    [sys.executable, script_tool, abs_yaml, abs_pptx],
                    capture_output=True, text=True, encoding="utf-8", timeout=600
                )
            except subprocess.TimeoutExpired:
                return "[ERROR] La compilación de PowerPoint no terminó en 10 minutos y se cortó."
            if proc.returncode != 0:
                return f"[ERROR] Falló la compilación de PowerPoint: {proc.stderr.strip() or proc.stdout.strip()}"

        if not os.path.exists(abs_pptx):
            return f"[ERROR] Falló la compilación: El archivo final '{pptx_path}' no fue creado en el disco."
        self._registrar_documento_generado(abs_pptx)
        abierto = self._abrir_para_el_usuario(abs_pptx)

        clean_rel = os.path.relpath(abs_pptx, self.workspace_dir).replace("\\", "/")
        size_kb = os.path.getsize(abs_pptx) / 1024
        return (f"[SUCCESS] Presentación PowerPoint compilada exitosamente en '{clean_rel}' ({size_kb:.1f} KB)"
                + (" y abierta automáticamente en PowerPoint." if abierto else ".")
                + self._fotos_para_el_modelo(abs_pptx))

    # Cada párrafo, tabla o forma recibe un id. Los editores `herramientas/generador_*.py`
    # corren en el servidor, fuera del bucle, sobre una copia.

    @staticmethod
    def _lista_de(valor, nombre: str):
        """Una lista que puede llegar como lista o como texto JSON. (lista, error)."""
        if valor is None or valor == "":
            return [], ""
        if isinstance(valor, str):
            try:
                valor = json.loads(valor)
            except Exception as e:
                return None, f"'{nombre}' no es una lista JSON válida ({e})"
        if isinstance(valor, dict):
            valor = [valor]
        if not isinstance(valor, list):
            return None, f"'{nombre}' debe ser una lista"
        return valor, ""

    async def abrir_documento(self, ruta: str, desde=0, paginas=None) -> str:
        if not ruta:
            return "[ERROR] Falta 'ruta': el documento a abrir (ej: 'informe.docx')."
        try:
            abs_doc = self._resolve_path(ruta)
        except Exception as e:
            return f"[ERROR] Ruta no permitida: {e}"
        if not os.path.isfile(abs_doc):
            return f"[ERROR] '{ruta}' no existe en el disco del servidor."
        paginas, error = self._lista_de(paginas, "paginas")
        if error:
            return f"[ERROR] {error}. Ej: \"paginas\": [3, 4]."
        try:
            desde = max(0, int(desde or 0))
        except (TypeError, ValueError):
            desde = 0
        from core.documentos import EDITABLES, CON_FOTOS, IMAGENES, acciones_de, inspeccionar, leer, nombre_del_tipo
        ext = os.path.splitext(abs_doc)[1].lower()
        if ext in IMAGENES:
            # Una foto o un escaneo se pasa al modelo tal cual, sin Chromium.
            # Cuenta como documento visto. Varias en un turno viajan juntas (hasta 8).
            return (f"[Imagen: {os.path.basename(abs_doc)}] La ves en el turno siguiente. Si es un documento "
                    f"fotografiado o escaneado, transcríbelo fiel (títulos, párrafos, tablas, listas, en su orden) y "
                    f"escríbelo con compile_json_to_docx; lo que no se lea, «[ilegible]»."
                    + self._fotos_para_el_modelo(abs_doc))
        if ext not in EDITABLES and ext not in CON_FOTOS:
            return (f"[ERROR] '{ruta}' no es un documento de Office ni un PDF; para un fichero de texto "
                    f"usa read_file.")
        # Versión de cada documento cuya estructura ya se enseñó en la misión.
        ev = getattr(self, "_evidencia", None)
        vistas = ev.setdefault("estructuras_vistas", {}) if isinstance(ev, dict) else \
            self.__dict__.setdefault("_estructuras_vistas", {})
        # La versión es el hash del contenido: con ruta y mtime, la clave cambiaría en cada
        # llamada (en la PC el fichero se copia a un espejo nuevo).
        clave = os.path.abspath(abs_doc)
        try:
            import hashlib as _hl
            with open(abs_doc, "rb") as _fh:
                version = _hl.sha1(_fh.read()).hexdigest()
            clave = "sha:" + version
        except OSError:
            version = 0.0
        visto = vistas.get(clave)
        turno_visto = visto[1] if isinstance(visto, (list, tuple)) else None
        if isinstance(visto, (list, tuple)):
            visto = visto[0]
        if (not paginas and desde == 0 and visto == version and turno_visto is not None
                and int(getattr(self, "_current_turn", 0) or 0) - int(turno_visto) < 8):
            # Si la estructura de esta versión ya se enseñó hace menos de 8 turnos, no se repite:
            # ahorra contexto.
            return (f"[{nombre_del_tipo(abs_doc)}: {os.path.basename(abs_doc)}] Ya tienes su estructura (turno "
                    f"{turno_visto}) y no ha cambiado: no la repito. Para la parte siguiente, `desde`; para ver "
                    f"páginas en grande, `paginas` (4 por llamada). Si lo cambias, es otra versión y te la enseño."
                    + (self._fotos_para_el_modelo(abs_doc) if ext in CON_FOTOS else ""))
        if paginas and visto == version:
            # Estructura ya vista: solo el zoom de las páginas.
            return f"[{nombre_del_tipo(abs_doc)}: {os.path.basename(abs_doc)}]" + \
                self._fotos_para_el_modelo(abs_doc, paginas)
        if ext in EDITABLES:
            estructura = inspeccionar(abs_doc, desde)
        else:
            doc = leer(abs_doc)
            estructura = (f"[{doc['tipo']}: {doc['nombre']} — formato antiguo: se lee y se mira, pero no se "
                          f"edita; para editarlo guárdalo como formato moderno]\n\n"
                          + (doc["texto"] or doc["problema"])[:11000])
        if estructura.startswith("[ERROR]"):
            # Con `paginas` se devuelven las fotos pedidas aunque falle la estructura.
            return estructura + (self._fotos_para_el_modelo(abs_doc, paginas) if paginas else "")
        acciones = acciones_de(abs_doc) if desde == 0 else {}
        if acciones:
            estructura += ("\n\nAcciones de editar_documento para este formato:\n"
                           + "\n".join(f"- {n}: {d}" for n, d in acciones.items()))
        if desde == 0:
            vistas[clave] = [version, int(getattr(self, "_current_turn", 0) or 0)]
        if paginas:
            # Con `paginas`, solo las páginas pedidas en grande; si no, miniaturas de todas.
            return estructura + self._fotos_para_el_modelo(abs_doc, paginas)
        fotos = self._fotos_para_el_modelo(abs_doc) if desde == 0 and ext in CON_FOTOS else ""
        return estructura + fotos

    async def editar_documento(self, ruta: str, cambios=None, salida: str = "", cambios_archivo: str = "") -> str:
        if not ruta:
            return "[ERROR] Falta 'ruta': el documento a editar (ej: 'informe.docx')."
        try:
            abs_origen = self._resolve_path(ruta)
        except Exception as e:
            return f"[ERROR] Ruta no permitida: {e}"
        if not os.path.isfile(abs_origen):
            return f"[ERROR] '{ruta}' no existe en el disco del servidor."
        from core.documentos import EDITABLES, PLANTILLAS, acciones_de, editar
        ext = os.path.splitext(abs_origen)[1].lower()
        if ext not in EDITABLES:
            return f"[ERROR] No sé editar '{ruta}'. Se editan Word, PowerPoint, Excel (y sus plantillas) y PDF."
        # Los cambios pueden venir en un .json (`cambios_archivo`), para listas largas.
        tope = 80
        if not cambios and cambios_archivo:
            try:
                abs_cambios = self._resolve_path(cambios_archivo)
                with open(abs_cambios, encoding="utf-8-sig") as f:
                    cambios = json.load(f)
            except Exception as e:
                return (f"[ERROR] No pude leer la lista de cambios de '{cambios_archivo}': {e}. Tiene que ser "
                        f"un .json con la lista de cambios, cada uno con su 'accion'.")
            if isinstance(cambios, dict) and isinstance(cambios.get("cambios"), list):
                cambios = cambios["cambios"]
            tope = 300
        cambios, error = self._lista_de(cambios, "cambios")
        acciones = acciones_de(abs_origen)
        lista_acciones = "\n".join(f"- {n}: {d}" for n, d in acciones.items())
        if error or not cambios:
            return (f"[ERROR] {error or 'Falta cambios'}: una lista de objetos con 'accion' y sus campos "
                    f"(o 'cambios_archivo' con un .json que la tenga).\nAcciones para este formato:\n"
                    f"{lista_acciones}")
        if len(cambios) > tope:
            return (f"[ERROR] Son más de {tope} cambios en una llamada: pártelos en varias"
                    + (" o pásalos en un .json con 'cambios_archivo'." if tope == 80 else "."))
        cambios, nota_sellos = getattr(self, "_sin_sellos_inventados", lambda c: (c, ""))(cambios)
        ext_salida = PLANTILLAS.get(ext, ext)
        try:
            abs_salida = self._resolve_path(salida) if salida else self._siguiente_version(abs_origen, ext_salida)
        except Exception as e:
            return f"[ERROR] Ruta de salida no permitida: {e}"
        if os.path.splitext(abs_salida)[1].lower() != ext_salida:
            return f"[ERROR] La salida tiene que ser un {ext_salida} (pediste '{salida}')."
        from core.documentos import mismo_fichero
        nota_en_sitio = ""
        if mismo_fichero(abs_salida, abs_origen):
            # No se edita en sitio: el original se conserva y la salida va a la versión siguiente.
            # Se avisa en la respuesta.
            abs_salida = self._siguiente_version(abs_origen, ext_salida)
            nota_en_sitio = (f" (pediste escribir sobre el original; eso no se hace, así que quedó en "
                             f"'{os.path.basename(abs_salida)}': trabaja sobre esa)")
        try:
            os.makedirs(os.path.dirname(abs_salida), exist_ok=True)
        except OSError as e:
            return f"[ERROR] No se pudo crear la carpeta de la salida: {e}"
        informe = editar(abs_origen, abs_salida, cambios)
        aplicados, fallidos = informe.get("aplicados") or [], informe.get("fallidos") or []
        lineas = ([f"  ✓ {a}" for a in aplicados] + [f"  ✗ {f}" for f in fallidos]
                  + ([f"  ↳ {informe['nuevas']}"] if informe.get("nuevas") else [])
                  + ([f"  ℹ️ {nota_sellos}"] if nota_sellos else []))
        a_mano = sum(1 for c in (cambios if isinstance(cambios, list) else [])
                     if isinstance(c, dict) and (c.get("accion") == "mover_forma" or (
                         c.get("accion") in ("poner_imagen", "poner_texto") and c.get("x") is not None)))
        if a_mano >= 3 and abs_salida.lower().endswith(".pptx"):
            # Con tres o más cambios con x/y a mano se avisa. poner_imagen y poner_texto sin x/y
            # se colocan solos; mover_forma, solo si la persona pidió un sitio.
            lineas.append(f"  💡 {a_mano} cambios con medidas a mano: no midas. poner_imagen y poner_texto SIN x/y "
                          "colocan solos y apartan lo que pisen; mover_forma, solo si la persona pidió un sitio.")
        if not (informe.get("guardado") and os.path.isfile(abs_salida)):
            return ("[ERROR] No se aplicó ningún cambio y no se escribió nada.\n" + "\n".join(lineas)
                    + (f"\nAcciones para este formato:\n{lista_acciones}" if lista_acciones else ""))
        previos = [os.path.abspath(d) for d in (getattr(self, "documentos_generados", None) or [])]
        self._registrar_documento_generado(
            abs_salida, reemplaza=abs_origen if os.path.abspath(abs_origen) in previos else "")
        ev = getattr(self, "_evidencia", None)
        if ev is not None:
            # Guarda la fecha del original: si otra versión toma su nombre, ya no es la sustituida.
            # Ver `mission_phases.sigue_sustituida`.
            sustituidas = ev.get("documentos_reemplazados")
            if not isinstance(sustituidas, dict):
                sustituidas = ev["documentos_reemplazados"] = {
                    r: os.path.getmtime(r) for r in (sustituidas or []) if os.path.isfile(r)}
            sustituidas[os.path.abspath(abs_origen)] = os.path.getmtime(abs_origen)
        rel = os.path.relpath(abs_salida, self.workspace_dir).replace("\\", "/")
        acabado = ""
        if abs_salida.lower().endswith((".pptx", ".docx")):
            # Registra el original del que sale cada versión (PowerPoint y Word), para que la
            # revisión del acabado no repita lo que ya traía.
            if not isinstance(getattr(self, "_origen_de_version", None), dict):
                self._origen_de_version = {}
            clave_salida = os.path.normcase(os.path.abspath(abs_salida))
            origenes = self._origen_de_version
            # Una cadena de versiones (_v2 → _v3) apunta siempre al original de la persona,
            # no a una copia guardada.
            recordar = getattr(self, "_recordar_original", None)
            heredado = origenes.get(os.path.normcase(os.path.abspath(abs_origen)))
            if abs_salida.lower().endswith(".docx") and not heredado and os.path.abspath(abs_origen) in previos:
                # Un Word compilado por el propio agente no es el original de la persona:
                # sus defectos siguen contando en la versión editada.
                origenes[clave_salida] = None
            else:
                origenes[clave_salida] = heredado or (recordar(abs_origen) if recordar else abs_origen)
        if abs_salida.lower().endswith(".docx"):
            try:
                acabado = self._revision_de_acabado(abs_salida, original=origenes[clave_salida])
            except Exception:
                acabado = ""          # la revisión nunca tumba la edición
        if abs_salida.lower().endswith(".pptx"):
            # Qué diapositivas de esta versión son trabajo de la misión (las demás son de la persona).
            if not isinstance(getattr(self, "_nuevas_por_documento", None), dict):
                self._nuevas_por_documento = {}
            self._nuevas_por_documento[clave_salida] = list(informe.get("numeros_nuevas") or [])
            # La revisión mira las diapositivas nuevas si la versión las tiene; si no, todas menos
            # las que ya traía.
            if informe.get("estilos_pedidos"):
                # Letra o tamaño pedidos con `estilo_texto` no se revisan como error, en la
                # revisión ni en la puerta, durante toda la misión.
                if not isinstance(getattr(self, "_estilos_pedidos", None), set):
                    self._estilos_pedidos = set()
                self._estilos_pedidos |= {tuple(x) for x in informe["estilos_pedidos"]}
            try:
                acabado = self._revision_de_acabado(abs_salida, informe.get("numeros_nuevas") or None,
                                                    original=origenes[clave_salida])
            except Exception:
                acabado = ""          # la revisión nunca tumba la edición
        return (f"[SUCCESS] {len(aplicados)} cambio(s) aplicado(s) en '{rel}'; el original '{ruta}' no se tocó.{nota_en_sitio}"
                + (f" {len(fallidos)} no se pudieron aplicar: corrígelos con otra llamada a editar_documento "
                   f"sobre '{rel}', con los ids de abajo (sin pasarte a un script: el editor ya baja la letra, te da "
                   f"los ids y encadena la versión que se entrega)."
                   if fallidos else "")
                + "\n" + "\n".join(lineas)
                + acabado
                + self._fotos_para_el_modelo(abs_salida))



    def _print_tool_call(self, tc_name: str, tc_args: dict):
        title = ""
        border_style = ""
        panel_content = None
        msg_parts = []
        
        if tc_name == "write_file":
            border_style = "green"
            lote = tc_args.get("files")
            if isinstance(lote, list) and lote:
                # Cada archivo del lote se muestra resaltado. El título lleva el número de
                # archivos, no un `target`.
                title = f"📝 [bold green]ESCRIBIR {len(lote)} ARCHIVOS[/bold green]"
                bloques = []
                for e in lote:
                    if not isinstance(e, dict):
                        continue
                    ruta = e.get("target", "?")
                    cuerpo = e.get("content") or ""
                    ext = ruta.split(".")[-1] if "." in ruta else ""
                    if bloques:
                        bloques.append("")
                    bloques.append(
                        f"[bold cyan]── {escape(str(ruta))}[/bold cyan] "
                        f"[dim]({cuerpo.count(chr(10)) + 1} líneas)[/dim]"
                    )
                    bloques.append(
                        Syntax(cuerpo, ext, line_numbers=True, theme="monokai", word_wrap=True)
                    )
                panel_content = Group(*bloques) if bloques else "(lote vacío)"
            else:
                target = tc_args.get("target", "")
                title = f"📝 [bold green]ESCRIBIR ARCHIVO: {target}[/bold green]"
                content = tc_args.get("content", "")
                ext = target.split(".")[-1] if "." in target else ""
                panel_content = Syntax(content, ext, line_numbers=True, theme="monokai", word_wrap=True)


        elif tc_name == "append_file":
            target = tc_args.get("target", "")
            title = f"📝 [bold green]ANEXAR A ARCHIVO: {target}[/bold green]"
            border_style = "green"
            content = tc_args.get("content", "")
            ext = target.split(".")[-1] if "." in target else ""
            panel_content = Syntax(content, ext, line_numbers=True, theme="monokai", word_wrap=True)

        elif tc_name == "edit_file_patch":
            from core.tool_call_view import pares_de_edicion
            target = str(tc_args.get("target") or self._get_target_from_args(tc_args, permitir_heuristica=False) or "")
            title = f"🛠️ [bold cyan]EDITAR ARCHIVO (PATCH): {escape(target)}[/bold cyan]"
            border_style = "cyan"
            ext = target.split(".")[-1] if "." in target else ""
            pares = pares_de_edicion(tc_args)
            bloques = []
            for i, (find_content, replace_content) in enumerate(pares, 1):
                cual = f" — {i} de {len(pares)}" if len(pares) > 1 else ""
                bloques += [f"[bold red]BUSCAR (FIND){cual}:[/bold red]",
                            Syntax(find_content, ext, line_numbers=False, theme="monokai", word_wrap=True),
                            "[bold green]REEMPLAZAR POR (REPLACE):[/bold green]",
                            Syntax(replace_content, ext, line_numbers=False, theme="monokai", word_wrap=True)]
            panel_content = Group(*bloques) if bloques else "[dim](sin texto que buscar)[/dim]"
            
        elif tc_name == "apply_patch":
            target = str(tc_args.get("target") or self._get_target_from_args(tc_args, permitir_heuristica=False) or "")
            title = f"🛠️ [bold cyan]APLICAR PARCHE (PATCH): {escape(target)}[/bold cyan]"
            border_style = "cyan"
            patch = tc_args.get("patch", "")
            panel_content = Syntax(patch, "diff", line_numbers=True, theme="monokai", word_wrap=True)
            
        elif tc_name == "read_file":
            title = "📖 [bold blue]LEER ARCHIVO[/bold blue]"
            border_style = "blue"
            target = tc_args.get("target", "")
            start = tc_args.get("start_line")
            end = tc_args.get("end_line")
            range_str = f"Líneas {start} a {end}" if (start or end) else "Completo"
            msg_parts.append(f"[bold white]Archivo:[/] [cyan]{target}[/]")
            msg_parts.append(f"[bold white]Rango:[/] [magenta]{range_str}[/]")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "move_file":
            origen = tc_args.get("source") or tc_args.get("target", "")
            destino = tc_args.get("destination", "")
            title = f"🔀 [bold cyan]MOVER O RENOMBRAR: {origen}[/bold cyan]"
            border_style = "cyan"
            msg_parts.append(f"[bold white]Origen:[/] [cyan]{origen}[/]")
            msg_parts.append(f"[bold white]Destino:[/] [magenta]{destino}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "delete_file":
            objetivo = tc_args.get("target", "")
            title = f"🗑️ [bold red]BORRAR: {objetivo}[/bold red]"
            border_style = "red"
            msg_parts.append(f"[bold white]Ruta:[/] [red]{objetivo}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "list_directory":
            title = "📂 [bold yellow]LISTAR DIRECTORIO[/bold yellow]"
            border_style = "yellow"
            target = tc_args.get("target", "") or "."
            msg_parts.append(f"[bold white]Directorio:[/] [cyan]{target}[/]")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "execute_command":
            title = "🐚 [bold magenta]EJECUTAR COMANDO (SHELL)[/bold magenta]"
            border_style = "magenta"
            cmd = tc_args.get("command", "")
            rel_cwd_str = self._get_relative_cwd_str()
            msg_parts.append(f"[bold white]Comando:[/] [magenta]{cmd}[/]")
            msg_parts.append(f"[bold white]Ubicación:[/] [cyan]{rel_cwd_str}[/]")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "grep":
            title = "🔍 [bold cyan]BUSCAR CON GREP[/bold cyan]"
            border_style = "cyan"
            pattern = tc_args.get("pattern", "")
            path = tc_args.get("path") or "."
            include = tc_args.get("include") or "*"
            msg_parts.append(f"[bold white]Patrón (Regex):[/] [cyan]'{pattern}'[/]")
            msg_parts.append(f"[bold white]Ruta:[/] [cyan]{path}[/]")
            msg_parts.append(f"[bold white]Filtro:[/] [magenta]{include}[/]")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "glob":
            title = "🔍 [bold cyan]BUSCAR CON GLOB[/bold cyan]"
            border_style = "cyan"
            pattern = tc_args.get("pattern", "")
            path = tc_args.get("path") or "."
            msg_parts.append(f"[bold white]Patrón (Glob):[/] [cyan]'{pattern}'[/]")
            msg_parts.append(f"[bold white]Ruta:[/] [cyan]{path}[/]")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "webfetch":
            title = "🌐 [bold blue]DESCARGAR WEB (WEBFETCH)[/bold blue]"
            border_style = "blue"
            url = tc_args.get("url", "")
            fmt = tc_args.get("format", "markdown")
            msg_parts.append(f"[bold white]URL:[/] [cyan]{url}[/]")
            msg_parts.append(f"[bold white]Formato:[/] [magenta]{fmt}[/]")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "websearch":
            title = "🔎 [bold cyan]BÚSQUEDA WEB (WEBSEARCH)[/bold cyan]"
            border_style = "cyan"
            query = tc_args.get("query", "")
            msg_parts.append(f"[bold white]Consulta:[/] [cyan]'{query}'[/]")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "reportar":
            nivel = str(tc_args.get("nivel") or "avance")
            title = f"📣 [bold magenta]PARTE A ATLAS ({nivel})[/bold magenta]"
            border_style = "magenta"
            msg_parts.append(f"[bold white]Parte:[/] [cyan]{escape(str(tc_args.get('texto') or ''))}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "question":
            title = "❓ [bold yellow]PREGUNTA ACLARATORIA[/bold yellow]"
            border_style = "yellow"
            text = tc_args.get("text", "")
            msg_parts.append(f"[bold white]Pregunta:[/] [cyan]{text}[/]")
            for i, opcion in enumerate(_opciones_validas(tc_args.get("opciones")), 1):
                msg_parts.append(f"  [bold white]{i}.[/] {escape(opcion)}")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "todo_write":
            todos = tc_args.get("todos") or []
            hechas = sum(1 for t in todos if isinstance(t, dict) and t.get("status") == "completed")
            title = f"📋 [bold cyan]LISTA DE TAREAS ({hechas}/{len(todos)})[/bold cyan]"
            border_style = "cyan"
            for t in todos:
                if not isinstance(t, dict):
                    continue
                estado = t.get("status", "pending")
                if estado == "completed":
                    icono, color = "[x]", "green"
                    etiqueta = t.get("content", "")
                elif estado == "in_progress":
                    icono, color = "[~]", "bold yellow"
                    etiqueta = t.get("active_form") or t.get("content", "")
                else:
                    icono, color = "[ ]", "dim"
                    etiqueta = t.get("content", "")
                msg_parts.append(f"[{color}]{icono.replace('[', chr(92) + '[')} {etiqueta}[/{color}]")
            panel_content = "\n".join(msg_parts) if msg_parts else "[dim]Lista vacía[/dim]"


        elif tc_name == "compile_html_to_pdf":
            title = "📕 [bold green]COMPILAR HTML A PDF[/bold green]"
            border_style = "green"
            html_path = tc_args.get("html_path", "")
            pdf_path = tc_args.get("pdf_path", "")
            msg_parts.append(f"[bold white]HTML Origen:[/] [cyan]{html_path}[/]")
            msg_parts.append(f"[bold white]PDF Destino:[/] [magenta]{pdf_path}[/]")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "compile_docx_to_pdf":
            title = "📕 [bold green]CONVERTIR DOCUMENTO A PDF[/bold green]"
            border_style = "green"
            msg_parts.append(f"[bold white]Documento:[/] [cyan]{tc_args.get('docx_path', '')}[/]")
            msg_parts.append(f"[bold white]PDF Destino:[/] [magenta]{tc_args.get('pdf_path', '')}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "compile_json_to_docx":
            title = "📘 [bold green]COMPILAR JSON A WORD[/bold green]"
            border_style = "green"
            json_path = tc_args.get("json_path", "")
            docx_path = tc_args.get("docx_path", "")
            msg_parts.append(f"[bold white]JSON Origen:[/] [cyan]{json_path}[/]")
            msg_parts.append(f"[bold white]Word Destino:[/] [magenta]{docx_path}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "compile_json_to_project":
            title = "🧩 [bold green]COMPILAR JSON A PROYECTO[/bold green]"
            border_style = "green"
            msg_parts.append(f"[bold white]JSON Origen:[/] [cyan]{tc_args.get('json_path', '')}[/]")
            msg_parts.append(f"[bold white]Carpeta Destino:[/] [magenta]{tc_args.get('destino', '') or '(la de la especificación)'}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "compile_json_to_xlsx":
            title = "📊 [bold green]COMPILAR JSON A EXCEL[/bold green]"
            border_style = "green"
            json_path = tc_args.get("json_path", "")
            xlsx_path = tc_args.get("xlsx_path", "")
            msg_parts.append(f"[bold white]JSON Origen:[/] [cyan]{json_path}[/]")
            msg_parts.append(f"[bold white]Excel Destino:[/] [magenta]{xlsx_path}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "abrir_documento":
            title = "📂 [bold cyan]ABRIR DOCUMENTO[/bold cyan]"
            border_style = "cyan"
            msg_parts.append(f"[bold white]Documento:[/] [cyan]{tc_args.get('ruta', '')}[/]")
            if tc_args.get("paginas"):
                msg_parts.append(f"[bold white]Páginas:[/] [magenta]{tc_args.get('paginas')}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "editar_documento":
            title = "✏️ [bold green]EDITAR DOCUMENTO SIN PERDER SU DISEÑO[/bold green]"
            border_style = "green"
            cambios_vistos = tc_args.get("cambios")
            n_cambios = len(cambios_vistos) if isinstance(cambios_vistos, list) else "?"
            msg_parts.append(f"[bold white]Original:[/] [cyan]{tc_args.get('ruta', '')}[/]")
            msg_parts.append(f"[bold white]Versión nueva:[/] [magenta]{tc_args.get('salida') or '(siguiente _vN)'}[/]")
            msg_parts.append(f"[bold white]Cambios:[/] {n_cambios}")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "compile_yaml_to_pptx":
            title = "📈 [bold green]COMPILAR PRESENTACIÓN A POWERPOINT[/bold green]"
            border_style = "green"
            yaml_path = tc_args.get("yaml_path", "")
            pptx_path = tc_args.get("pptx_path", "")
            msg_parts.append(f"[bold white]YAML Origen:[/] [cyan]{yaml_path}[/]")
            msg_parts.append(f"[bold white]PowerPoint Destino:[/] [magenta]{pptx_path}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "generate_image":
            title = "🎨 [bold magenta]GENERAR IMAGEN CON IA[/bold magenta]"
            border_style = "magenta"
            prompt_img = tc_args.get("prompt") or tc_args.get("description") or ""
            target_img = tc_args.get("target") or tc_args.get("output_path") or "assets/imagen_generada.png"
            msg_parts.append(f"[bold white]Destino:[/] [cyan]{target_img}[/]")
            msg_parts.append(f"[bold white]Prompt:[/] [italic white]{prompt_img[:100]}...[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "take_web_screenshot":
            title = "📸 [bold cyan]CAPTURA WEB SILENCIOSA (HEADLESS)[/bold cyan]"
            border_style = "cyan"
            url_cap = tc_args.get("url", "")
            out_cap = tc_args.get("output_path") or tc_args.get("target") or "captura.png"
            sel_cap = tc_args.get("selector") or "(página completa)"
            msg_parts.append(f"[bold white]URL:[/] [cyan]{url_cap}[/]")
            msg_parts.append(f"[bold white]Destino:[/] [magenta]{out_cap}[/]")
            msg_parts.append(f"[bold white]Sección/Selector:[/] [yellow]{sel_cap}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "inspect_web":
            title = "🌐 [bold cyan]AUDITORÍA WEB EN NAVEGADOR (PLAYWRIGHT)[/bold cyan]"
            border_style = "cyan"
            url_web = tc_args.get("url", "")
            goal_web = tc_args.get("goal") or "Inspección visual y consola"
            msg_parts.append(f"[bold white]URL:[/] [cyan]{url_web}[/]")
            msg_parts.append(f"[bold white]Objetivo:[/] [white]{goal_web}[/]")
            panel_content = "\n".join(msg_parts)
            
        elif tc_name == "skill":
            title = "🧠 [bold green]HABILIDAD CARGADA (SKILL)[/bold green]"
            border_style = "green"
            nombre = tc_args.get("name") or "(catálogo)"
            msg_parts.append(f"[bold white]Habilidad:[/] [bold green]{nombre}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "mcp_call":
            title = "🔌 [bold cyan]LLAMAR HERRAMIENTA MCP[/bold cyan]"
            border_style = "cyan"
            servidor = tc_args.get("servidor") or "(el asignado a la misión)"
            msg_parts.append(f"[bold white]Servidor:[/] [cyan]{servidor}[/]")
            msg_parts.append(f"[bold white]Herramienta:[/] [magenta]{tc_args.get('herramienta', '')}[/]")
            argumentos = tc_args.get("argumentos")
            if argumentos:
                msg_parts.append(f"[bold white]Argumentos:[/] {argumentos}")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "mcp_registrar_servidor":
            title = "🔌 [bold green]REGISTRAR SERVIDOR MCP[/bold green]"
            border_style = "green"
            msg_parts.append(f"[bold white]Nombre:[/] [cyan]{tc_args.get('nombre', '')}[/]")
            msg_parts.append(f"[bold white]Comando:[/] [magenta]{tc_args.get('command', '')}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "create_workspace":
            title = "📂 [bold cyan]CARPETA DEL PROYECTO[/bold cyan]"
            border_style = "cyan"
            msg_parts.append(f"[bold white]Nombre:[/] [cyan]{tc_args.get('name', '')}[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == COMANDO_GENERICO:
            title = f"📘 [bold cyan]COMANDO: {escape(str(tc_args.get('nombre', '')))}[/bold cyan]"
            border_style = "cyan"
            msg_parts.append("[bold white]Pide el esquema de un comando diferido (o no se pudo usar).[/]")
            panel_content = "\n".join(msg_parts)

        elif tc_name == "done":
            # `done` solo pide cerrar la misión: las comprobaciones finales pueden rechazarla.
            # El cierre real se anuncia aparte, como MISIÓN COMPLETADA.
            title = "📨 [bold cyan]PIDE CERRAR LA MISIÓN[/bold cyan]"
            border_style = "cyan"
            msg_parts.append("[bold white]Las comprobaciones finales deciden si se cierra...[/]")
            summary = tc_args.get("summary", "")
            if summary:
                msg_parts.append(f"[bold white]Resumen:[/] [cyan]{summary}[/]")
            panel_content = "\n".join(msg_parts)
            
        else:
            title = f"⚙️ [bold red]HERRAMIENTA DESCONOCIDA: {tc_name}[/bold red]"
            border_style = "red"
            msg_parts.append(f"[bold white]Argumentos:[/] {json.dumps(tc_args)}")
            panel_content = "\n".join(msg_parts)
            
        # Anuncia la acción en curso en la línea de estado, antes de ejecutarla.
        # Nunca propaga errores: fallar al anunciar no afecta a la ejecución.
        try:
            from core.tool_call_view import estado_en_curso
            gui = getattr(self, "gui", None) or getattr(getattr(self, "controller", None), "gui", None)
            señal = getattr(gui, "update_status_signal", None)
            if señal is not None:
                frase = estado_en_curso(tc_name, tc_args)
                if frase:
                    señal.emit(frase)
        except Exception:
            pass

        # Sin contenido en ninguna rama se muestran los argumentos crudos: Rich fallaría con
        # NotRenderableError.
        if panel_content is None:
            panel_content = f"[bold white]Argumentos:[/] {json.dumps(tc_args, ensure_ascii=False)}"

        try:
            console.print(Panel(
                panel_content,
                title=title,
                border_style=border_style or "white",
                box=box.ROUNDED,
                padding=(1, 2)
            ))
        except Exception as e_panel:
            logger.debug(f"No se pudo pintar el panel de '{tc_name}': {e_panel}")
            console.print(f"⚙️ {tc_name}")

    # Un guardián que salta es un aviso: no es un fallo ni un éxito.
    _DESENLACES = (
        ("[ERROR DE BUCLE REPETIDO BLOQUEADO]", "⚠️ BLOQUEADO POR EL ANTI-BUCLE:", "yellow", 700),
        ("[APARCADO]", "⏸️ APARCADO PARA TU REVISIÓN:", "yellow", 700),
        ("[SIN RESPUESTA]", "⏸️ SIN RESPUESTA:", "yellow", 700),
        ("[TIMEOUT]", "⏱️ TIEMPO AGOTADO:", "yellow", 700),
        ("[SIN CAMBIOS]", "⚪ SIN CAMBIOS:", "yellow", 500),
        ("[ERROR", "❌ FALLO:", "red", 700),
    )

    @classmethod
    def _clasificar_desenlace(cls, tool_output: str) -> tuple:
        """Etiqueta, color y límite del panel según el desenlace de la herramienta.

        Un bloqueo anti-bucle (`[ERROR DE BUCLE...`) no se pinta como éxito.
        """
        texto = (tool_output or "").lstrip()
        for marcador, etiqueta, estilo, limite in cls._DESENLACES:
            if texto.startswith(marcador):
                return etiqueta, estilo, limite, marcador
        return "✅ ÉXITO:", "green", 300, ""

    @staticmethod
    def _recortar_en_linea(texto: str, limite: int) -> str:
        """Recorta en el último salto de línea anterior al límite, sin cortar palabras a mitad."""
        if len(texto) <= limite:
            return texto
        corte = texto.rfind("\n", 0, limite)
        if corte < limite // 2:
            corte = limite
        return texto[:corte].rstrip() + "\n... (resultado truncado para visualización)"

    @staticmethod
    def _veredicto_timeout_124(tc_name: str, cmd: str) -> dict:
        """Veredicto para el código 124 (tiempo agotado).

        Un servidor o juego ya arrancó: AVISO_TIMEOUT. Un instalador no: su 124 es una
        instalación a medias; se pide repetir con más plazo (`AVISO_INSTALADOR_TIMEOUT`).
        """
        if tc_name == "execute_command" and es_comando_instalador(cmd):
            return {"exito": False, "error": AVISO_INSTALADOR_TIMEOUT}
        return {"exito": True, "detalles": AVISO_TIMEOUT}

    def pintar_sin_tumbar(self, renderable, texto_plano: str = "") -> None:
        """Pinta en consola; si falla, imprime `texto_plano` en lugar de interrumpir la misión.

        Rich interpreta `[algo]` como markup: el texto variable se escapa antes; esto es solo una
        red.
        """
        try:
            console.print(renderable)
        except Exception as e_pintar:
            logger.debug(f"No se pudo pintar el panel: {e_pintar}")
            if texto_plano:
                try:
                    print(texto_plano)
                except Exception:
                    pass

    def _print_tool_outcome(self, tc_name: str, tc_args: dict, tool_output: str):
        if tc_name == "done":
            return

        # Un desenlace que no es éxito se pinta igual para cualquier herramienta, nunca
        # en verde: una escritura aparcada no escribió nada.
        etiqueta, estilo, limite, marcador = self._clasificar_desenlace(tool_output)
        if estilo != "green":
            cuerpo = tool_output.lstrip()
            if marcador:
                # `[ERROR` es solo un prefijo (también de `[ERROR DE ...]`): por eso se recortan
                # también los `]` y `:` que siguen.
                cuerpo = cuerpo[len(marcador):].lstrip("]: ").strip()
            # Cuerpo de texto variable: se escapa para que Rich no lea markup (`[/subdirs]`) y
            # lance MarkupError. `etiqueta` y `estilo` son fijos.
            cuerpo_seguro = escape(self._recortar_en_linea(cuerpo, limite))
            self.pintar_sin_tumbar(Panel(
                f"[bold {estilo}]{etiqueta}[/bold {estilo}] {cuerpo_seguro}",
                border_style=estilo,
                box=box.ROUNDED,
                padding=(0, 2)
            ), f"{etiqueta} {cuerpo}")
            return

        if tc_name == "execute_command":
            panel_content = []
            stdout_part, stderr_part = self._split_command_output(tool_output)

            # Stdout, stderr y el cwd son texto variable: se escapan porque Rich los leería
            # como markup.
            if stdout_part and stdout_part != "✅ Comando ejecutado exitosamente sin salida.":
                panel_content.append(f"[bold white]Salida (Stdout):[/]\n{escape(stdout_part)}")
            if stderr_part:
                panel_content.append(f"[bold red]Errores (Stderr):[/]\n{escape(stderr_part)}")

            rel_cwd_str = self._get_relative_cwd_str()
            panel_content.append(f"[bold dim white]Ubicación actual: {escape(rel_cwd_str)}[/]")

            content_to_print = "\n\n".join(panel_content) if panel_content else "Comando ejecutado con éxito sin salida."

            outcome_panel = Panel(
                content_to_print,
                title="[bold green]✅ RESULTADO DE EJECUCIÓN (SHELL)[/bold green]",
                border_style="green",
                box=box.ROUNDED,
                padding=(1, 2)
            )
            self.pintar_sin_tumbar(outcome_panel, tool_output)

        elif tc_name == "read_file":
            target = tc_args.get("target", "")
            content_body = ""
            lines = tool_output.splitlines()
            if len(lines) > 1 and lines[0].startswith("--- Contenido de"):
                content_body = "\n".join(lines[1:])
            else:
                content_body = tool_output
            
            ext = target.split(".")[-1] if "." in target else ""
            # `Syntax` no interpreta markup, así que su cuerpo no necesita escape. El título
            # sí lo interpreta, y por eso `target` se escapa.
            syntax_code = Syntax(content_body, ext, line_numbers=True, theme="monokai", word_wrap=True)
            outcome_panel = Panel(
                syntax_code,
                title=f"[bold green]✅ LEÍDO: {escape(target)}[/bold green]",
                border_style="green",
                box=box.ROUNDED,
                padding=(1, 2)
            )
            self.pintar_sin_tumbar(outcome_panel, content_body)
            # Se imprime en consola, fuera del panel, para que el modelo no lo lea como una
            # línea más del fuente. En `list_directory` sí va en el resultado.
            console.print(f"[dim]{PISTA_LECTURA_AGRUPADA}[/dim]")

        else:
            # Cada archivo de un lote tiene su veredicto y cualquiera puede ser un fallo: el
            # límite crece 220 caracteres por archivo para no ocultar ninguno.
            lote_escrito = tc_args.get("files")
            if isinstance(lote_escrito, list) and len(lote_escrito) > 1:
                limite = max(limite, 220 * len(lote_escrito))
            cuerpo_crudo = self._recortar_en_linea(tool_output.replace("[SUCCESS]", "").strip(), limite)
            outcome_panel = Panel(
                f"[bold green]✅ ÉXITO:[/bold green] {escape(cuerpo_crudo)}",
                border_style="green",
                box=box.ROUNDED,
                padding=(0, 2)
            )
            self.pintar_sin_tumbar(outcome_panel, cuerpo_crudo)

    def _get_model_context_limit(self) -> int:
        return self.compactor.get_model_limit(self.api.model)

    def is_context_overflow(self, total_tokens: int, limit: int) -> bool:
        return self.compactor.is_context_overflow(total_tokens, limit)

    async def compact_history(self, history: list, task: str, limit_max_tokens: int) -> list:
        return await self.compactor.compact_message_list(history, task, self.api.model, context_type="OS_DEVELOPER")

    def _get_tool_output_limits(self) -> tuple:
        """Retorna (max_lines, max_bytes) delegando al compactador universal."""
        return self.compactor.get_tool_output_limits()

    def _truncate_output(self, text: str, max_lines: int, max_bytes: int) -> str:
        """Trunca la salida delegando al compactador universal."""
        return self.compactor.truncate_tool_output(text, max_lines, max_bytes, workspace_dir=self.workspace_dir)

    @staticmethod
    def veredicto_de_mision(result_summary: str, problemas: list, desenlace: str = None) -> tuple:
        """Devuelve (fracasó, veredicto); el veredicto va arriba del resumen.

        Va arriba porque un modelo puede quedarse con lo de abajo.
        """
        texto = str(result_summary or "").strip()
        # El bucle fija el desenlace: "completada" (done aceptado), "plan" o "fallida" (corte).
        # Sin él se deduce del texto; un entregable roto manda siempre.
        if desenlace == "fallida":
            fracaso = True
        elif desenlace in ("completada", "plan"):
            fracaso = bool(problemas)
        else:
            fracaso = bool(problemas) or texto.startswith("❌") or \
                "no se completó" in texto.lower() or "no se completo" in texto.lower()

        if not fracaso:
            return False, "✅ MISIÓN COMPLETADA."

        lineas = [
            "⛔ ESTA MISIÓN NO SE COMPLETÓ.",
            "",
            "NO digas que está lista, ni que puede usarse, ni que se abrió para "
            "verla. Cuenta qué se alcanzó a hacer y qué FALTA. Lo de abajo son "
            "los pasos que sí salieron; no son el resultado.",
        ]
        if problemas:
            lineas.append("")
            lineas.append("Lo que está roto ahora mismo:")
            lineas += [f"  · {p}" for p in problemas]
        return True, "\n".join(lineas)

    def _rutas_del_entregable(self) -> list:
        """Ficheros de este disco que se entregan: los que declaró `done` (sin «.», la carpeta)
        o, si no declaró ninguno, los documentos generados.
        """
        declarado = getattr(self, "entregable_declarado", None)
        if declarado is None:
            return list(self._documentos_para_entregar())
        rutas = []
        for pieza in str(declarado or "").split(","):
            pieza = pieza.strip()
            if not pieza or pieza in (".", "./"):
                continue
            ruta = pieza if os.path.isabs(pieza) else os.path.join(self.workspace_dir, pieza)
            if os.path.isfile(ruta):
                rutas.append(ruta)
        return rutas

    def _pulir_presentaciones(self) -> int:
        """Quita los marcadores vacíos de las presentaciones que se entregan y devuelve cuántos.

        Solo toca las que cambió la misión actual; un fichero reenviado no se modifica.
        """
        if getattr(self, "remote_node", None) is not None or self._sin_carpeta_que_mirar():
            return 0
        inicio = float(getattr(self, "_inicio_mision", 0) or 0)
        quitados = 0
        for ruta in self._rutas_del_entregable():
            if ruta.lower().endswith(".pptx") and (not inicio or os.path.getmtime(ruta) >= inicio):
                from herramientas.generador_pptx import quitar_marcadores_vacios
                quitados += quitar_marcadores_vacios(ruta)
        return quitados

    def _acabado_que_frena(self) -> list:
        """Problemas de acabado que frenan la entrega; lista vacía si no hay.

        No cuentan estimaciones («probablemente…») ni marcadores vacíos. En una presentación de
        la persona, solo lo que su original no traía.
        """
        if getattr(self, "remote_node", None) is not None or self._sin_carpeta_que_mirar():
            return []
        inicio = float(getattr(self, "_inicio_mision", 0) or 0)
        nuevas = getattr(self, "_nuevas_por_documento", None) or {}
        fallos = []
        try:
            from herramientas.generador_pptx import revisar_acabado_pptx
            try:
                from herramientas.generador_docx import revisar_acabado_docx
            except Exception:
                revisar_acabado_docx = None  # Import aparte: si falla, no se pierde la de PowerPoint.
            pares_pdf = getattr(self, "_pdf_de_word", None) or {}
            for ruta in self._rutas_del_entregable():
                # Un PDF generado desde un Word se juzga por ese Word; si no, declarar el PDF se
                # saltaría la revisión.
                de_word = pares_pdf.get(os.path.abspath(ruta))
                if de_word and os.path.isfile(de_word):
                    ruta = de_word
                if not ruta.lower().endswith((".pptx", ".docx")) or (inicio and os.path.getmtime(ruta) < inicio):
                    continue
                if ruta.lower().endswith(".docx"):
                    if revisar_acabado_docx is not None:
                        try:
                            fallos += [f"{os.path.basename(ruta)} {h}"
                                       for h in revisar_acabado_docx(ruta, original=self._original_de(ruta))
                                       if "probablemente" not in h]
                        except Exception:
                            pass
                    continue
                clave = os.path.normcase(os.path.abspath(ruta))
                solo = set(nuevas[clave]) if clave in nuevas else None
                original = self._original_de(ruta)
                if solo is not None and not solo:
                    if not original:
                        continue
                    solo = None
                fallos += [f"{os.path.basename(ruta)} {h}"
                           for h in revisar_acabado_pptx(ruta, solo, original=original,
                                                         pedidos=getattr(self, "_estilos_pedidos", None))
                           if "probablemente" not in h and not h.endswith("encima de lo demás")
                           and not h.startswith("y ")]
        except Exception:
            return []
        return fallos

    def _recordar_original(self, ruta: str) -> str:
        """Guarda una copia de un documento de la persona antes de sobrescribirlo.
        Devuelve su ruta, o la original si no se pudo copiar.
        """
        import shutil
        import tempfile
        copias = getattr(self, "_copias_de_originales", None)
        if not isinstance(copias, dict):
            copias = self._copias_de_originales = {}
        clave = os.path.normcase(os.path.abspath(ruta))
        if clave in copias and os.path.isfile(copias[clave]):
            return copias[clave]
        try:
            carpeta = os.path.join(tempfile.gettempdir(), "atlas_originales")
            os.makedirs(carpeta, exist_ok=True)
            destino = os.path.join(carpeta, f"{len(copias) + 1:02d}_{os.path.basename(ruta)}")
            shutil.copy2(ruta, destino)
            copias[clave] = destino
            return destino
        except Exception:
            return ruta

    def _original_de(self, ruta: str):
        """Presentación de la persona de origen de `ruta`, o None.

        Se toma de `_origen_de_version`. Si un script la escribió, vale un recibido de igual nº
        de diapositivas (`_documentos_recibidos`). Nunca otro .pptx.
        """
        try:
            clave = os.path.normcase(os.path.abspath(ruta))
            conocido = (getattr(self, "_origen_de_version", None) or {}).get(clave)
            if conocido and os.path.isfile(conocido):
                return conocido
            # Originales que la misión ha tocado: las copias guardadas y los documentos
            # recibidos.
            recibidos = set(getattr(self, "_documentos_recibidos", None) or ())
            recibidos |= set((getattr(self, "_origen_de_version", None) or {}).values())
            recibidos |= set((getattr(self, "_copias_de_originales", None) or {}).values())
            candidatos = [r for r in recibidos if str(r).lower().endswith(".pptx")
                          and os.path.normcase(os.path.abspath(r)) != clave and os.path.isfile(r)]
            if not candidatos:
                return None
            from pptx import Presentation
            cuantas = len(Presentation(ruta).slides)
            for otra in sorted(candidatos):
                if len(Presentation(otra).slides) == cuantas:
                    return otra
        except Exception:
            pass
        return None

    # Texto que delata un script de python-pptx en un comando.
    _RASTRO_PPTX = ("from pptx", "import pptx", "python-pptx")
    # Ruta .pptx o .potx escrita en un comando o un script.
    _RE_RUTA_PPTX = re.compile(r"""['"]([^'"\n]{1,300}?\.(?:pptx|potx))['"]""", re.I)

    def _bases_que_abre(self, textos) -> list:
        """Presentaciones que ya existen y que la misión no escribió, citadas en esos textos.

        Si un script de python-pptx las abre, trabaja sobre una base: eso es del editor.
        """
        carpeta = os.path.abspath(str(getattr(self, "workspace_dir", "") or "."))
        anchor = getattr(self, "mission_anchor", None)
        escritos = set(getattr(anchor, "archivos_creados", None) or ()) | set(
            getattr(anchor, "archivos_modificados", None) or ())
        propios = {os.path.normcase(os.path.abspath(e if os.path.isabs(e) else os.path.join(carpeta, e)))
                   for e in escritos}
        bases = []
        for texto in textos:
            for ruta in self._RE_RUTA_PPTX.findall(str(texto or "")):
                absoluta = os.path.abspath(ruta if os.path.isabs(ruta) else os.path.join(carpeta, ruta))
                clave = os.path.normcase(absoluta)
                if os.path.isfile(absoluta) and clave not in propios and clave not in bases:
                    bases.append(clave)
        return bases

    def _script_pptx_sobre_base(self, cmd: str) -> str:
        """Frena un script de python-pptx si hay una base que el editor ya maneja.
        Devuelve el aviso, o "" si puede correr.
        Una vez por misión, con el editor ya usado, un script corto sí corre.
        """
        try:
            if getattr(self, "remote_node", None) is not None:
                return ""
            texto = str(cmd or "")
            textos = [texto]
            es_pptx = any(r in texto for r in self._RASTRO_PPTX)
            from os_agent.perimeter import split_segments, iter_tokens
            carpeta = str(getattr(self, "workspace_dir", "") or "")
            for tramo in split_segments(texto):
                palabras = list(iter_tokens(tramo))
                if not palabras or os.path.basename(palabras[0]).lower().removesuffix(".exe") not in self._INTERPRETES:
                    continue
                script = next((p for p in palabras[1:] if not p.startswith("-")), "")
                ruta = script if os.path.isabs(script) else os.path.join(carpeta, script)
                if script.lower().endswith(".py") and os.path.isfile(ruta):
                    with open(ruta, encoding="utf-8", errors="ignore") as f:
                        cuerpo = f.read(20000)
                    textos.append(cuerpo)
                    es_pptx = es_pptx or any(r in cuerpo for r in self._RASTRO_PPTX)
            if not es_pptx:
                return ""
            # Base: lo que el editor ya tocó, lo recibido o una presentación existente que el
            # comando abre por su ruta.
            bases = set((getattr(self, "_origen_de_version", None) or {}).keys()) | {
                os.path.normcase(os.path.abspath(r)) for r in (getattr(self, "_documentos_recibidos", None) or ())}
            bases = {b for b in bases if str(b).lower().endswith(".pptx")} | set(self._bases_que_abre(textos))
            if not bases:
                return ""
            bloqueos = getattr(self, "_bloqueos_done", None)
            if not isinstance(bloqueos, dict):
                bloqueos = self._bloqueos_done = {}
            editor_usado = bool(getattr(self, "_origen_de_version", None))
            # Con el editor usado, un script corto (textos de menos de 4.000 caracteres, sin
            # `python -c`) pasa una vez por misión. Sin el editor se frena siempre.
            es_script_corto = len(textos) > 1 and all(len(t) < 4000 for t in textos[1:]) and " -c " not in texto
            if editor_usado and es_script_corto and not bloqueos.get("script_pptx_pasado"):
                bloqueos["script_pptx_pasado"] = 1
                return ""
            bloqueos["script_pptx"] = bloqueos.get("script_pptx", 0) + 1
            que_hacer = (
                "En UNA llamada a `editar_documento` sobre la base, con los ids de `abrir_documento`: "
                "`aplicar_diseno_de` si hay que ponerle la plantilla, `poner_imagen` (diapositiva, ruta, x, y, "
                "ancho|alto en cm) para las imágenes, `mover_forma` para hacerles sitio, `cambiar_texto` para "
                "acortar, `borrar_forma` para lo que sobra; y para mirar, `abrir_documento`, nunca `python -c`."
            )
            if editor_usado:
                return ("[ESTO LO HACE EL EDITOR — NO SE EJECUTA]: la base ya pasó por `editar_documento`; un "
                        "script de python-pptx encima es lo que acaba con la letra a 10 pt, las cajas movidas y el "
                        f"original pisado. {que_hacer} Solo pasa, y una vez en toda la misión, un script CORTO "
                        "(menos de 4.000 caracteres) para lo que el editor no hace: una tabla o un SmartArt; "
                        "nunca `python -c`.")
            return ("[ESTO LO HACE EL EDITOR — NO SE EJECUTA]: abres una presentación que ya existe (la de la "
                    "persona o la plantilla) con python-pptx sin haber pasado por `editar_documento`. Así es como "
                    f"sale con la letra a 10 pt, el título fuera de su sitio y el original pisado. {que_hacer} "
                    "Este comando no va a correr mientras el editor no haya hecho su parte; después, un script "
                    "corto (una tabla, un SmartArt) sobre lo que dio el editor sí pasa.")
        except Exception:
            return ""

    def _consejo_de_acabado(self, ruta: str, solo=None) -> str:
        """Consejo para arreglar lo que señala la revisión, según cómo esté hecha la presentación.

        En formas sueltas (Canva, Gamma o tras aplicar_diseno_de) no hay marcadores: «rehaz con
        nueva_diapositiva» no sirve.
        """
        if str(ruta or "").lower().endswith(".docx"):
            return ("👉 Se arregla sobre ESTA versión con editar_documento, en una llamada: una página casi vacía o un "
                    "título solo al final de la página suelen venir de un salto de página manual, que es un párrafo "
                    "(casi) vacío justo antes del título siguiente (abrir_documento lo enseña: bórralo con borrar_parrafo; "
                    "si lo que sigue va en página nueva a propósito —referencias, un capítulo—, déjalo), "
                    "o se achica la pieza (insertar_grafico / insertar_imagen con menos ancho_cm) o se mueve (antes_de otro "
                    "párrafo); una tabla partida, ponla donde quepa o quita filas; asteriscos y marcadores, con reemplazar. "
                    "Si el documento salió de un JSON, corrige el JSON y recompila. Nada de scripts de python-docx.")
        try:
            from herramientas.generador_pptx import presentacion_sin_marcadores
            sueltas = presentacion_sin_marcadores(ruta, set(solo) if solo else None)
        except Exception:
            sueltas = False
        if sueltas:
            return ("👉 Esta presentación va en formas sueltas (sin marcadores): se arregla con el editor sobre esta "
                    "versión, en UNA llamada: `cambiar_texto` (acorta lo que no cabe), `mover_forma` (sitio y tamaño "
                    "de una caja o una tabla), `poner_imagen` / `cambiar_imagen` (las imágenes) y `borrar_forma`. "
                    "Nada de scripts que muevan cajas o bajen la letra: la letra no baja de 14.")
        return ("👉 Antes de entregar: lo que no cabe, acórtalo con cambiar_texto. El título fuera de su marcador y "
                "la letra pequeña o ajena salen de cuadros de texto propios: rehaz esas diapositivas con "
                "nueva_diapositiva sobre los diseños de la base (título y cuerpo en SUS marcadores; `imagen` y "
                "`grafico` en la misma llamada) y borrar_diapositiva de las que fallan. Los marcadores vacíos se "
                "quitan solos al entregar.")

    def _revision_de_acabado(self, ruta: str, solo=None, original=None) -> str:
        """Revisión de acabado de una presentación del agente, o "".

        Marca `_acabado_revisado`; las fotos solo remiten a la revisión si ha corrido.
        `solo`: diapositivas a mirar. `original`: no cuenta lo que ya traía.
        """
        try:
            self.__dict__.setdefault("_acabado_revisado", set()).add(os.path.basename(str(ruta)).lower())
        except Exception:
            pass
        if str(ruta or "").lower().endswith(".docx"):
            # Word se revisa sobre sus páginas renderizadas (el PDF de las fotos, con la misma
            # caché).
            try:
                from herramientas.generador_docx import revisar_acabado_docx
                hallazgos = revisar_acabado_docx(ruta, original=original or self._original_de(ruta))
            except Exception:
                return ""
            if not hallazgos:
                return ""
            return (f"\n🧐 Revisión del acabado de «{os.path.basename(ruta)}» (mirando sus páginas, como las verá "
                    f"la persona):\n" + "\n".join(f"  • {h}" for h in hallazgos)
                    + "\n" + self._consejo_de_acabado(ruta))
        if not str(ruta or "").lower().endswith(".pptx"):
            return ""
        try:
            from herramientas.generador_pptx import revisar_acabado_pptx
            hallazgos = revisar_acabado_pptx(ruta, set(solo) if solo else None,
                                             original=original or self._original_de(ruta),
                                             pedidos=getattr(self, "_estilos_pedidos", None))
        except Exception:
            return ""
        if not hallazgos:
            return ""
        return (f"\n🧐 Revisión del acabado de «{os.path.basename(ruta)}» (lo que las fotos no enseñan y al "
                f"abrirla en PowerPoint sí se ve):\n" + "\n".join(f"  • {h}" for h in hallazgos)
                + "\n" + self._consejo_de_acabado(ruta, solo))

    def _fotos_tras_script(self, ruta: str, revision: str) -> str:
        """Fotos de un documento recién escrito, sin repetirlas en balde.

        Se envían la primera vez y cuando la revisión sale limpia; con fallos pendientes no se
        repiten. Una página se pide con `abrir_documento`.
        """
        vistos = getattr(self, "_fotografiados_con_fallos", None)
        if not isinstance(vistos, set):
            vistos = self._fotografiados_con_fallos = set()
        clave = os.path.normcase(os.path.abspath(ruta))
        if not revision:
            vistos.discard(clave)
            return self._fotos_para_el_modelo(ruta)
        if clave in vistos:
            return (f"\n📸 Las fotos de «{os.path.basename(ruta)}» no se repiten mientras la revisión del acabado "
                    "siga con fallos: arréglalos y llegarán solas; una página concreta, con abrir_documento y "
                    "\"paginas\": [n].")
        vistos.add(clave)
        return self._fotos_para_el_modelo(ruta)

    def _entregable_sin_rehacer(self) -> list:
        """Entregables que no cambiaron porque lo que los produce quedó aparcado. Lista vacía: nada.

        Solo se mira si hay algo aparcado y todo entregable es anterior al arranque. No aplica en
        la PC: su disco no está aquí.
        """
        aparcadas = list(getattr(getattr(self, "review_queue", None), "parked", None) or [])
        inicio = float(getattr(self, "_inicio_mision", 0) or 0)
        if not aparcadas or not inicio or self._sin_carpeta_que_mirar():
            return []
        rutas = self._rutas_del_entregable()
        if not rutas or any(os.path.getmtime(r) >= inicio for r in rutas):
            return []
        que = "; ".join(f"{a.tool}: {a.description}" for a in aparcadas[:3])
        return [f"no se entrega «{', '.join(os.path.basename(r) for r in rutas)}»: no cambió en esta misión, "
                f"porque lo que iba a hacerlo quedó aparcado esperando la autorización del usuario ({que}). "
                f"Pídesela nombrando esa acción; si dice que sí, retoma la misión con mode \"fast\"."]

    def _entregable_roto(self) -> list:
        """Ficheros que el `index.html` pide y no están en el disco. Lista vacía: va bien.

        Solo se comprueban rutas locales; un CDN o una fuente externa no se miran aquí.
        """
        # Sin carpeta de trabajo propia no se mira: la raíz común puede ser de otra misión.
        # En una misión de la PC el `index.html` no está en este disco.
        if self._sin_carpeta_que_mirar():
            return []
        try:
            index_html = os.path.join(self.workspace_dir, "index.html")
            if not os.path.isfile(index_html):
                return []
            with open(index_html, "r", encoding="utf-8", errors="ignore") as f:
                html = f.read()
        except Exception:
            return []

        html = re.sub(r"(?is)<!--.*?-->", "", html)
        html = re.sub(r"(?is)(<(script|style)\b[^>]*>).*?</\2\s*>", r"\1", html)
        faltan = []
        for etiqueta, atributos in re.findall(r"<([a-zA-Z][\w-]*)\b([^<>]*)>", html):
            # `(?<!\S)` exige que el atributo vaya precedido de espacio: `data-src` lo
            # carga un script, y `:src` (Vue, Alpine) es una expresión.
            for atributo, ruta in re.findall(r'(?<!\S)(src|href)\s*=\s*["\']([^"\']+)["\']', atributos):
                if atributo == "href" and etiqueta.lower() != "link":
                    continue
                r = ruta.strip()
                if (not r or r.startswith(("/", "#")) or re.match(r"[a-zA-Z][a-zA-Z0-9+.\-]*:", r)
                        or any(marca in r for marca in ("{{", "${", "<%", "{%"))):
                    continue
                limpio = r.split("?", 1)[0].split("#", 1)[0]
                if not limpio:
                    continue
                # Se decodifica con `unquote` y se normaliza con `normpath`.
                # `lstrip("./")` no sirve: quita caracteres, no un prefijo, y deja `../`.
                destino = os.path.normpath(os.path.join(
                    self.workspace_dir, urllib.parse.unquote(limpio).replace("/", os.sep)))
                if not os.path.exists(destino):
                    faltan.append(f"`index.html` carga `{limpio}` y ese fichero no existe")
        return faltan

    async def _finalize_os_mission(self, task, last_action_result, start_time, turn, max_turns, initial_tokens, history=None,
                                   desenlace=None):
        """Sintetiza los resultados de la misión de OS y muestra telemetría/memoria unificada."""
        # Import al inicio de la función y no dentro de la rama que lo usa (la vista
        # previa en la PC).
        from os_agent import remote_dispatch as _rd
        # Mientras `_cerrando_mision` esté activo, un «para» no cancela el cierre.
        # Se apaga al devolver el parte o, si falla el cierre, al empezar otra misión.
        self._cerrando_mision = True
        # Preservar la sesión activa para memoria continua y reanudación
        if history:
            # Como el checkpoint (`_estado_de_sesion`), para que «continúa» retome.
            # Si se agotó la jornada, `turn` va un paso por delante: se usa `turn - 1`.
            _presupuesto = getattr(self, "turn_budget", None)
            turno_hecho = turn - 1 if _presupuesto is not None and turn > _presupuesto.limit else turn
            self._active_session = {
                **self._estado_de_sesion(turno_hecho, task),
                # Como en el checkpoint, la historia va sin imágenes: la captura del último
                # turno entraría como historia vieja.
                "history": self._sin_imagenes(history),
            }
            # El presupuesto no se guarda: al retomar se concede una jornada nueva según la
            # complejidad de la tarea (ver `run_os_developer_mode`).
            self._active_session.pop("budget", None)

        # Pone a cero el indicador de contexto de la GUI al terminar.
        # La GUI se busca como en `run_os_developer_mode`: `self.api.gui` sola puede ser otra.
        try:
            active_gui = getattr(self, "gui", None) or getattr(self.api, "gui", None) or self._chat_gui()
            if active_gui and hasattr(active_gui, "update_os_context_signal"):
                active_gui.update_os_context_signal.emit(0, 0)
        except Exception:
            pass

        await self.controller.clear_thought()
        total_time = time.time() - start_time
        
        final_tokens = self.api.tracker.get_stats().get("total_tokens", 0)
        total_tokens = max(0, final_tokens - initial_tokens)
        # La caché de la misión: la entrada que el proveedor no volvió a procesar.
        _entrada_mision = max(0, self.api.tracker.get_stats().get("total_prompt", 0)
                              - getattr(self, "_entrada_al_empezar", 0))
        _cache_mision = max(0, self.api.tracker.get_stats().get("total_cached", 0)
                            - getattr(self, "_cache_al_empezar", 0))
        _linea_cache = (f"\n💾 [bold]De la entrada, desde caché:[/bold] {_cache_mision:,} de "
                        f"{_entrada_mision:,} ({100 * _cache_mision // _entrada_mision} %)"
                        if _entrada_mision else "")
        
        stat_panel = Panel(
            f"⏳ [bold]Tiempo Total:[/bold] {total_time:.2f} segundos\n"
            f"🔄 [bold]Turnos Usados:[/bold] {turn if turn <= max_turns else max_turns}/{max_turns}\n"
            f"🪙 [bold]Tokens{' de la misión' if self.manifiesto is not None else ' Totales (Sesión OS)'}:[/bold] {total_tokens:,}"
            + _linea_cache,
            title=("[bold magenta]📊 Estadísticas de la Misión[/bold magenta]"
                   if self.manifiesto is None else
                   f"[bold magenta]📊 Misión de «{self.manifiesto.nombre}» ({self.manifiesto.rol})[/bold magenta]"),
            border_style="magenta",
            expand=False
        )
        console.print(stat_panel)
        
        steps_lines = []
        dialogue_history = getattr(self, "_last_dialogue_history", [])
        for item in dialogue_history:
            t      = item.get("turn", "?")
            cmd    = item.get("comando", "?")
            target = item.get("target") or "—"
            result = str(item.get("resultado", "Pendiente")).replace("\n", " ").strip()
            if len(result) > 120:
                result = result[:117] + "..."
            
            target_link = target if target else "—"
                
            steps_lines.append(f"- Turno {t}: {cmd} → {target_link} → {result}")
        steps_str = "\n".join(steps_lines) if steps_lines else "- Sin pasos registrados."

        result_summary = str(last_action_result).strip() if last_action_result else "Sin resultado."

        # El veredicto de la misión va primero y solo, en un formato que no admita
        # dos lecturas: no debe deducirse de un resumen si algo salió bien.
        problemas_del_entregable = self._entregable_roto()
        # Los cambios que iban a rehacer el entregable y quedaron aparcados sin permiso
        # no cuentan como cumplido. Lo anterior no se entrega como nuevo.
        try:
            sin_rehacer = self._entregable_sin_rehacer()
        except Exception:
            sin_rehacer = []
        if sin_rehacer:
            problemas_del_entregable = list(problemas_del_entregable) + sin_rehacer
            self.entregable_declarado = ""
        fracaso, texto_del_veredicto = self.veredicto_de_mision(
            result_summary, problemas_del_entregable, desenlace)
        # Añade el parte de lo aparcado y lo supuesto aunque no cerrara con `done`.
        # Va tras el veredicto, una sola vez: si `done` ya lo incluyó, no se repite.
        if not getattr(self, "_revision_informada", False):
            try:
                result_summary += self._emit_review_report()
            except Exception:
                pass

        # Guarda en `ultima_mision_incompleta` lo que quedó sin hacer; la capa
        # conversacional decide si se continúa.
        self.ultima_mision_incompleta = None
        pendientes = []
        try:
            pendientes = self._puertas_saltadas()
        except Exception:
            pass
        if getattr(self, "_unresolved_web_audit", None):
            anomalias = (self._unresolved_web_audit or {}).get("anomalias") or []
            if anomalias:
                pendientes.append("la última auditoría web dejó hallazgos abiertos: "
                                  + "; ".join(str(a) for a in anomalias[:3]))

        if fracaso or pendientes:
            faltan = []
            try:
                faltan = [f"{puerta}: {motivo}" for puerta, motivo in
                          self._evidencia_faltante_para_done(
                              getattr(self, "_ultimo_resumen_de_done", "") or "")]
            except Exception:
                pass
            faltan.extend(pendientes)
            self.ultima_mision_incompleta = {
                "estado": "fallida" if fracaso else "con_pendientes",
                "task": task,
                "motivo": texto_del_veredicto,
                "resultado": str(result_summary or "")[:800],
                "problemas": list(problemas_del_entregable or []),
                "falta_verificar": faltan[:6],
                "turnos": f"{turn if turn <= max_turns else max_turns}/{max_turns}",
                "workspace": self._get_relative_cwd_str() if self.workspace_dir else "",
                "se_puede_continuar": bool(history),
            }

        clean_title = task[:65] + "..." if len(task) > 65 else task
        # Las habilidades aplicadas forman parte del registro: sin ellas, la memoria de
        # la misión no explica por qué se tomaron ciertas decisiones de diseño.
        habilidades = sorted(getattr(self, "_loaded_skill_ids", set()) or [])
        linea_habilidades = (
            f" - Habilidades aplicadas: {', '.join(habilidades)}\n" if habilidades else ""
        )

        linea_documentos = ""
        if getattr(self, "documentos_generados", None):
            docs_existentes = [d for d in self.documentos_generados if os.path.isfile(d)]
            if docs_existentes:
                linea_documentos = f" - Documentos generados: {', '.join(os.path.basename(d) for d in docs_existentes)}\n"
        # Si la misión falla, no se entrega lo declarado en `done` (`entregable_declarado`).
        # Los documentos compilados sin declaración no cambian.
        if fracaso and (getattr(self, "entregable_declarado", None) or "").strip():
            linea_entregable = ""
        else:
            try:
                self._pulir_presentaciones()
            except Exception:
                pass
            linea_entregable = self._linea_de_entregable()
        linea_agente = ""
        if self.manifiesto is not None:
            from core.agentes import actualizar_tarjeta
            _hechas, _totales = self._avance_del_agente()
            actualizar_tarjeta(
                self._chat_gui(), self.manifiesto.nombre,
                turno=min(turn, max_turns), turnos=max_turns,
                segundos=time.perf_counter() - getattr(self, "_arranque_del_agente", time.perf_counter()),
                tokens=getattr(self, "_tokens_del_agente", 0),
                estado="terminado", hechas=_hechas, totales=_totales,
            )
            linea_agente = (f" - Agente: {self.manifiesto.nombre} ({self.manifiesto.rol}); "
                            f"partes: {len(self._partes)} (sin enviar: {len(self._partes_en_espera)})\n")
            for p in self._partes_en_espera:
                linea_agente += f"   · parte sin enviar (turno {p['turno']}, {p['nivel']}): {p['texto']}\n"

        # Abre al terminar un proyecto web con `index.html` en la raíz del workspace.
        # No se abre si la misión falló: una página rota daría un éxito falso.
        linea_navegador = ""
        if fracaso:
            linea_navegador = (" - NO se abrió la vista previa: el entregable no "
                               "está terminado.\n")
        try:
            index_html = os.path.join(self.workspace_dir, "index.html")
            _nodo_r = getattr(self, "remote_node", None)
            if not fracaso and _nodo_r is not None:
                # En la PC se abre allí con un solo comando si existe `index.html`.
                # Si no responde no se sabe si existe: no se abre. Se espera con `await`.
                try:
                    if await _rd._existe_remoto(_nodo_r, self, "index.html"):
                        _idx_r = _rd._ruta_visible(self, _nodo_r, "index.html")
                        _cmd = (f"Start-Process -FilePath {_rd._ps_quote(_idx_r)}" if _rd._es_windows(_nodo_r)
                                else f"xdg-open {_rd._sh_quote(_idx_r)}")
                        _res = await _rd._llamar(_nodo_r, "cmd_exec",
                                                 {"command": _cmd, "workdir": "", "timeout": 20}, timeout=30)
                        if _res.get("exit_code") == 0:
                            linea_navegador = f" - Vista previa abierta en el navegador de la PC del usuario ({_idx_r}).\n"
                        else:
                            linea_navegador = f" - Pagina lista en la PC del usuario: {_idx_r}\n"
                except Exception as _e_r:
                    logger.warning(f"No se pudo abrir la vista previa en la PC: {_e_r}")
            elif not fracaso:
                abierto = False
                _hay_pantalla = (platform.system() in ("Windows", "Darwin")
                                 or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
                if os.path.isfile(index_html) and not _hay_pantalla:
                    linea_navegador = f" - Pagina lista en el servidor: {index_html} (abrela desde el panel o por su URL).\n"
                elif os.path.isfile(index_html):
                    abierto = self._abrir_para_el_usuario(index_html)
                    if abierto:
                        linea_navegador = " - Vista previa abierta automáticamente en el navegador predeterminado.\n"
                elif _hay_pantalla and getattr(self, "documentos_generados", None):
                    # Sin escritorio no se abre nada.
                    # Los ficheros ya abiertos al compilar no se reabren.
                    _ya_abiertos = getattr(self, "_abiertos_para_el_usuario", None) or set()
                    for doc_f in self.documentos_generados:
                        if os.path.abspath(doc_f) not in _ya_abiertos:
                            self._abrir_para_el_usuario(doc_f)
        except Exception as e:
            logger.warning(f"Error al abrir entregable automáticamente: {e}")

        # El veredicto va al principio, antes que el historial, para que no se pierda al resumir.
        linea_workspace, linea_remota = self._lineas_de_workspace()

        # Lo cuenta el tracker, no el modelo; cubre todo el proceso (ver `_archivos_escritos`).
        linea_escritos = f" - Archivos escritos: {self._archivos_escritos()}\n"
        _cambios_parte = self.cambios_para_el_parte()
        linea_escritos += f" - Cambios en el equipo: {_cambios_parte}\n" if _cambios_parte else ""
        self._guardar_ultima_mision(task, str(last_action_result or ""))

        resumen_final = (
            texto_del_veredicto + "\n"
            f"{'─' * 60}\n"
            + (f"MEMORIA DE DESARROLLO OS: {clean_title}\n"
               if self.manifiesto is None else
               f"MEMORIA DE «{self.manifiesto.nombre.upper()}» ({self.manifiesto.rol}): {clean_title}\n")
            +
            f"{'─' * 60}\n"

            f"OBJETIVO: {task}\n"
            f"RESULTADO FINAL:\n"
            f" - {result_summary}\n"
            f"{linea_workspace}"
            f"{linea_escritos}"
            f"{linea_remota}"
            f"{linea_documentos}"
            f"{linea_entregable}"
            f"{linea_agente}"
            f"{linea_navegador}"
            f"{linea_habilidades}"
            f"HISTORIAL TÉCNICO (Pasos por Turno):\n"
            f"{steps_str}"
        )

        try:
            from rich.markdown import Markdown
            titulo_memoria = ("Memoria de Operación" if self.manifiesto is None
                              else f"Memoria de «{self.manifiesto.nombre}»")
            console.print(Panel(Markdown(resumen_final), title=titulo_memoria, border_style="green"))
        except Exception:
            try:
                sys.stdout.write(f"\n============================================================\n{resumen_final}\n============================================================\n")
            except Exception:
                pass

        bot_text = result_summary
        # Usa la raíz común, no None: `workspace_dir` lo leen /init y /heal con os.path.exists.
        # `resolve_workspace_dir` la trata como «sin carpeta».
        self.workspace_dir = os.path.abspath(os.path.join(self.project_root, "workspace"))
        # Los decide la siguiente misión al arrancar; «continúa» los recupera de `_active_session`.
        # El resumen los lee antes, para `core/entrega.py`.
        self.execution_target = None
        self.remote_node = None
        self._remote_subdir = ""
        # Marca el punto de control como contado: si sigue en disco (misión fallida, sin turnos
        # o plan), al arrancar no se cuenta como «a medias».
        self._marcar_checkpoint_contado()
        self._cerrando_mision = False
        return resumen_final, bot_text
