"""Preparación de una misión del Agente OS antes del bucle de turnos.

No crea carpetas de proyecto: el agente crea la suya con `create_workspace`.
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Optional, Tuple

logger = logging.getLogger("MissionSetup")

# Archivos de reglas que el agente busca de forma ascendente en el árbol.
INSTRUCTION_FILENAMES = ("AGENTS.md", "CLAUDE.md", "CONTEXT.md")

# Longitud máxima del nombre de carpeta; se corta por palabras enteras.
MAX_FOLDER_NAME_LEN = 35


def resolve_master_plan(task: str, project_root: str) -> Tuple[str, Optional[str]]:
    """Busca el plan maestro citado en la directiva (`missions/nombre.md`).
    Devuelve `(contenido, ruta)`; `("", None)` si no hay plan o no existe.

    Sin fallback al `.md` más reciente, que puede ser de otra misión.
    """
    citado = re.search(r'missions[\\/][\w\.-]+\.md', task or "")
    if not citado:
        return "", None

    candidato = citado.group(0)
    target = None
    if os.path.exists(candidato):
        target = candidato
    elif os.path.exists(os.path.join(project_root, candidato)):
        target = os.path.join(project_root, candidato)

    if not target:
        return "", None

    try:
        with open(target, "r", encoding="utf-8") as f:
            contenido = f.read()
        logger.info(f"Cargado plan maestro existente desde {target}")
        return contenido, target
    except Exception as e:
        logger.warning(f"Error cargando el archivo de plan {target}: {e}")
        return "", None


@dataclass
class ExecutionStrategy:
    """Cómo se va a abordar la misión."""
    requires_plan: bool
    mode: Optional[str]
    complexity: Optional[int]
    nivel: Optional[str]
    resolved_from_auto: bool = False


async def decide_execution_strategy(
    planner: Any,
    task: str,
    mode: Optional[str],
    complexity: Optional[int],
    nivel: Optional[str],
    has_master_plan: bool,
) -> ExecutionStrategy:
    """Decide si la misión necesita plan previo y con qué modo.

    Un modo explícito no se sobrescribe. Sin modo consulta al planificador (una llamada al
    LLM); con complejidad Alta y modo sin plan, al clasificador.
    """
    solicitado = mode.upper() if mode else None
    complejidad_alta = complexity == 3 or (isinstance(nivel, str) and nivel.strip().lower() == "alto")

    # Con plan maestro ya cargado, se sigue sin deliberar.
    if has_master_plan:
        return ExecutionStrategy(
            requires_plan=True,
            mode="NORMAL" if mode is None else mode,
            complexity=complexity,
            nivel=nivel,
            resolved_from_auto=(mode is None),
        )

    if solicitado in ("BUILD", "FAST") and not complejidad_alta:
        return ExecutionStrategy(False, mode, complexity, nivel)

    if solicitado in ("BUILD_WITH_PLAN", "PLAN_AND_BUILD", "NORMAL"):
        return ExecutionStrategy(
            requires_plan=True,
            mode=mode,
            complexity=3 if complexity is None else complexity,
            nivel="Alto" if nivel is None else nivel,
        )

    # Sin modo, o modo directo que contradice una complejidad Alta declarada:
    # se consulta al planificador.
    requires_plan, task_level, _motivo = await planner.decide_strategy(task, is_fast_search=False)
    nivel_resuelto = {"Level 1": "Bajo", "Level 2": "Medio"}.get(task_level, "Alto")
    complejidad_resuelta = {"Level 1": 1, "Level 2": 2}.get(task_level, 3)

    return ExecutionStrategy(
        requires_plan=requires_plan,
        mode="NORMAL" if requires_plan else "FAST",
        complexity=complejidad_resuelta,
        nivel=nivel_resuelto,
        resolved_from_auto=True,
    )


def _trim_by_words(nombre: str) -> str:
    """Recorta a la longitud máxima sin partir palabras, nunca por caracteres: un corte
    a secas deja nombres ilegibles como `inventario_tien`.
    """
    partes = nombre.split("_")
    resultado, total = [], 0
    for parte in partes:
        if total + len(parte) + 1 <= MAX_FOLDER_NAME_LEN or not resultado:
            resultado.append(parte)
            total += len(parte) + 1
        else:
            break
    return "_".join(resultado)


def normalizar_nombre_carpeta(nombre: str) -> str:
    """Sanea un nombre para usarlo como carpeta: quita acentos, espacios y signos, y
    recorta por palabras enteras. Devuelve cadena vacía si no queda nada usable.
    """
    sin_acentos = unicodedata.normalize("NFKD", nombre or "").encode("ascii", "ignore").decode("utf-8")
    limpio = sin_acentos.lower().replace(" ", "_").replace("-", "_")
    limpio = re.sub(r"[^a-z0-9_]", "", limpio)
    limpio = re.sub(r"_+", "_", limpio).strip("_")
    return _trim_by_words(limpio) if limpio else ""


def _is_system_root(path: str, project_root: str) -> bool:
    """Indica si la ruta es la raíz de Atlas y no un proyecto del usuario.

    Mira firmas en disco (`atlas.py`, `core/` y `os_agent/`), no cadenas: la ruta puede
    llegar en formas distintas.
    """
    normalizada = os.path.abspath(path)
    if normalizada == os.path.abspath(project_root):
        return True
    if normalizada == os.path.abspath(os.path.join(project_root, "workspace")):
        return True
    if os.path.exists(os.path.join(normalizada, "atlas.py")):
        return True
    return (
        os.path.exists(os.path.join(normalizada, "core"))
        and os.path.exists(os.path.join(normalizada, "os_agent"))
    )


def _directiva_nombra_carpeta(nombre: str, texto: str) -> bool:
    """Indica si la directiva nombra una carpeta de `workspace/`, no una palabra suelta.

    Un fichero (`hola_mundo.docx`) no cuenta; sí `mi-tienda`, `workspace/portal` o lo
    que va tras «carpeta».
    """
    nombre_re = re.escape(nombre)
    sin_extension = r"(?!\.[a-zA-Z0-9]+)\b"
    compuesto = "_" in nombre or "-" in nombre or (
        re.search(r"\d", nombre) is not None and re.search(r"[^\W\d_]", nombre) is not None)
    if compuesto:
        patron = r"\b" + nombre_re + sin_extension
    else:
        patron = (r"workspace[/\\]" + nombre_re + sin_extension
                  + r"|\b(?:carpeta|proyecto)\s+" + nombre_re + sin_extension
                  + r"|[\"'`«“‘]" + nombre_re + r"[\"'`»”’]")
    return bool(re.search(patron, texto, re.IGNORECASE))


def resolve_workspace_dir(
    task: str,
    task_folder: str,
    project_root: str,
    current_dir: Optional[str] = None,
    mision_remota: bool = False,
) -> str:
    """Elige la carpeta de trabajo: gana la nombrada en la directiva, luego el directorio
    activo y por último una carpeta nueva.

    Con `mision_remota=True` no se mira la nombrada: `workspace/` es de este disco.
    """
    base = os.path.abspath(os.path.join(project_root, "workspace"))
    destino = os.path.abspath(os.path.join(base, task_folder))
 
    if current_dir and not _is_system_root(current_dir, project_root):
        destino = current_dir

    # Quita los anexos («[Documentos de trabajo…]») antes de buscar carpetas: sus nombres de
    # fichero no son carpetas.
    clean_task = re.split(r'\[Documentos\s+de\s+trabajo', task or "", flags=re.IGNORECASE)[0].strip()

    if os.path.isdir(base) and not mision_remota:
        nombradas = [
            entrada for entrada in os.scandir(base)
            if entrada.is_dir() and entrada.name.lower() not in ("", "tmp")
            and _directiva_nombra_carpeta(entrada.name, clean_task)
        ]
        if nombradas:
            elegida = max(nombradas, key=lambda e: (len(e.name), e.name))
            logger.info(f"Directiva menciona explícitamente '{elegida.name}': se trabaja en esa carpeta.")
            return os.path.abspath(elegida.path)

    return destino


# Solo cuenta como puerto el número tras «puerto(s)» o «port», o tras una dirección local
# («localhost:8000»).
_TRAS_LA_PALABRA_PUERTO = re.compile(
    r"\b(?:puertos?|ports?)\b\W{0,3}(?:(?:tcp|udp|https?|local|n[uú]mero|number)\W{1,3})?"
    r"((?:\d{2,5}(?:\s*(?:,|/|y|e|o|and|or)\s*(?=\d))?)+)", re.IGNORECASE)
_TRAS_UNA_DIRECCION_LOCAL = re.compile(
    r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0)\s*:\s*(\d{2,5})\b", re.IGNORECASE)


def extract_ports(task: str) -> list:
    """Devuelve los puertos citados como puerto en la directiva, para liberarlos antes de empezar.
    """
    texto = task or ""
    candidatos = _TRAS_UNA_DIRECCION_LOCAL.findall(texto)
    for numeros in _TRAS_LA_PALABRA_PUERTO.findall(texto):
        candidatos += re.findall(r"\d{2,5}", numeros)
    return sorted({int(p) for p in candidatos if 1024 <= int(p) <= 65535})


# Instrucciones locales del proyecto.

def load_instruction_files(workspace_dir: str) -> str:
    """Recoge las reglas locales subiendo por el árbol de directorios.

    La búsqueda es acumulativa: un `AGENTS.md` en la raíz del repositorio aplica a todo lo que
    hay dentro.
    """
    encontradas, vistos = [], set()
    actual = os.path.abspath(workspace_dir)

    while True:
        for nombre in INSTRUCTION_FILENAMES:
            ruta = os.path.join(actual, nombre)
            if ruta in vistos or not os.path.exists(ruta):
                continue
            try:
                with open(ruta, "r", encoding="utf-8", errors="ignore") as f:
                    encontradas.append(f"=== Instrucciones locales encontradas en {ruta} ===\n{f.read()}")
                vistos.add(ruta)
            except Exception:
                pass

        padre = os.path.dirname(actual)
        if padre == actual:
            break
        actual = padre

    return "\n\n".join(encontradas)


