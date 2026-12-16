"""Modos de permiso del Agente OS y la política que decide con ellos.

Lo crítico nunca se auto-aprueba, en ningún modo: se pregunta o se deniega.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Any, Dict, List, Optional

from os_agent.perimeter import (Zone, _SUBCOMANDO, _lecturas, command_verb_class,
                                destinos_de_escritura, iter_tokens, split_segments)


# Vocabulario

# Distingue «no se pasó `default`» de «se pasó None»: ver `PermissionMode.parse`.
_SIN_DEFECTO = object()


class PermissionMode(str, Enum):
    """Cuánta autonomía tiene el agente sobre el sistema del usuario."""

    PLAN = "plan"
    """Solo lectura. Toda mutación se deniega. Para diagnosticar y planificar
    sin tocar nada."""

    MANUAL = "manual"
    """Pregunta antes de cualquier mutación. El usuario aprueba paso a paso."""

    ACCEPT_EDITS = "accept_edits"
    """Auto-aprueba ediciones de archivos, pero sigue preguntando antes de
    ejecutar comandos de shell. El punto medio útil: escribir código es barato
    de revertir, lanzar comandos no."""

    AUTO = "auto"
    """Auto-aprueba todo lo que no sea crítico. Para misiones largas y
    desatendidas."""

    @classmethod
    def parse(cls, value: Any, default: Any = _SIN_DEFECTO) -> Optional["PermissionMode"]:
        """Convierte texto libre en un modo, tolerando alias y mayúsculas.

        Lo no reconocido devuelve `default`, o MANUAL si no se pasa. Con `default=None`
        devuelve None, para distinguir un texto no reconocido.
        """
        if isinstance(value, cls):
            return value
        fallback = cls.MANUAL if default is _SIN_DEFECTO else default
        if not value:
            return fallback
        texto = str(value).strip().lower().replace("-", "_").replace(" ", "_")
        alias = {
            "plan": cls.PLAN,
            "readonly": cls.PLAN,
            "solo_lectura": cls.PLAN,
            "manual": cls.MANUAL,
            "ask": cls.MANUAL,
            "preguntar": cls.MANUAL,
            "accept_edits": cls.ACCEPT_EDITS,
            "acceptedits": cls.ACCEPT_EDITS,
            "edits": cls.ACCEPT_EDITS,
            "ediciones": cls.ACCEPT_EDITS,
            "auto": cls.AUTO,
            "automatico": cls.AUTO,
            "automático": cls.AUTO,
            "bypass": cls.AUTO,
            "yolo": cls.AUTO,
        }
        return alias.get(texto, fallback)

    @property
    def label(self) -> str:
        return {
            PermissionMode.PLAN: "Solo lectura",
            PermissionMode.MANUAL: "Manual (pregunta todo)",
            PermissionMode.ACCEPT_EDITS: "Acepta ediciones",
            PermissionMode.AUTO: "Automático",
        }[self]

    @property
    def description(self) -> str:
        return {
            PermissionMode.PLAN: "No se modifica nada en el disco. Solo lectura, búsqueda y diagnóstico.",
            PermissionMode.MANUAL: "Se pide autorización antes de cada escritura y cada comando.",
            PermissionMode.ACCEPT_EDITS: ("Las ediciones de archivos se aplican solas, y también correr un script que "
                                          "escribió en su carpeta; los demás comandos de shell se consultan."),
            PermissionMode.AUTO: "Trabaja solo dentro de su perímetro. Lo crítico queda anotado para tu revisión.",
        }[self]


class RiskLevel(IntEnum):
    """Riesgo de una acción concreta, evaluado por el orquestador."""
    SAFE = 1
    """Lecturas y escrituras ordinarias dentro del workspace."""
    MODERATE = 2
    """Instalar paquetes, mover archivos, comandos que modifican el entorno."""
    CRITICAL = 3
    """Comandos destructivos o archivos sensibles del sistema y de Atlas."""


class Decision(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass
class PermissionRequest:
    """Lo que se somete a decisión."""
    tool: str
    risk: RiskLevel = RiskLevel.SAFE
    description: str = ""
    mutates_disk: bool = True
    is_shell: bool = False
    zone: Zone = Zone.DENTRO
    """Dónde cae la acción respecto al perímetro de trabajo (os_agent/perimeter.py).
    Por defecto dentro: quien no sepa situarla no debería verse penalizado por
    ello, y el riesgo sigue evaluándose igual."""
    command: str = ""
    """La línea de consola, si es un `execute_command`: con ella se mira si cae
    en un prefijo que el usuario dejó autorizado."""
    script_propio: bool = False
    """La línea solo corre un script que esta misión escribió en su carpeta
    (`_script_propio` del orquestador). En «acepta ediciones» es la otra mitad
    de esa edición y no se consulta."""
    se_consulta: bool = False
    """No es la consola ni una edición de archivo, pero en «acepta ediciones» se
    consulta como la consola: una acción sobre las ventanas del usuario
    (`escritorio`). Su «siempre» vale por el grupo de la herramienta,
    no por un prefijo."""


# «Siempre»: qué se deja autorizado

# Con subcomando: el «siempre» guarda el subcomando entero (`npm run build`,
# no `npm`, que abarcaría `npm publish`).
_CON_SUBCOMANDO = frozenset({
    "npm", "pnpm", "yarn", "bun", "deno", "npx", "pnpx", "uvx",
    "go", "cargo", "rustup", "dotnet", "git", "gh", "docker", "docker-compose", "podman",
    "kubectl", "helm", "terraform",
    "pip", "pip3", "uv", "poetry", "pipenv", "conda", "mamba", "pdm", "hatch",
    "gem", "bundle", "composer", "mvn", "gradle", "flutter", "dart",
    "winget", "choco", "scoop", "brew", "apt", "apt-get", "dnf", "yum", "pacman", "snap",
    "pm2", "ng", "nx", "turbo", "vercel", "netlify", "firebase", "prisma", "django-admin", "rails",
})

# Programas con un segundo nivel de subcomando: `npm run build`, `docker compose up`.
_SEGUNDO_NIVEL = {
    "npm": {"run", "run-script", "exec"},
    "pnpm": {"run", "exec", "dlx"},
    "yarn": {"run", "dlx"},
    "bun": {"run", "x"},
    "docker": {"compose", "container", "image", "network", "volume"},
    "podman": {"compose"},
    "uv": {"run", "pip", "tool"},
    "poetry": {"run"},
    "pipenv": {"run"},
    "dotnet": {"ef", "tool"},
    "go": {"run", "mod", "tool"},
    "git": {"remote", "stash", "submodule", "worktree"},
    "gh": {"pr", "issue", "repo", "run"},
}

# Envoltorios que ejecutan lo que se les pase. Solos no son un prefijo válido:
# «siempre python» valdría para cualquier `python -c`.
_ENVOLTORIOS = frozenset({
    "cmd", "powershell", "pwsh", "bash", "sh", "zsh", "fish", "wsl",
    "python", "python3", "py", "pythonw", "node", "deno", "bun", "ruby", "perl", "php",
    "npx", "pnpx", "uvx", "env", "start", "start-process", "iex", "invoke-expression",
    "call", "xargs", "nohup", "sudo", "su", "runas",
})

_INTERPRETES_CON_MODULO = frozenset({"python", "python3", "py", "pythonw"})

# Cambios de carpeta que pueden ir delante del comando sin cambiar lo que es;
# el perímetro juzga el comando entero.
_SOLO_CAMBIAN_DE_CARPETA = frozenset({"cd", "chdir", "set-location", "sl", "pushd", "push-location"})

_EXTENSIONES_DE_EJECUTABLE = (".exe", ".cmd", ".bat", ".com", ".ps1")

# Prefijo que marca una concesión de herramienta (no de comando) en las listas.
PREFIJO_DE_HERRAMIENTA = "herramienta:"

# Grupos de escritura: un «siempre» a `write_file` vale para `edit_file_patch`.
# `delete_file` no está: borrar no se autoriza para siempre.
_GRUPO_DE_HERRAMIENTA = {
    "write_file": "archivos", "append_file": "archivos",
    "edit_file_patch": "archivos", "apply_patch": "archivos",
    "move_file": "mover", "generate_image": "imagenes",
    "create_workspace": "carpeta", "editar_documento": "documentos",
}
_ETIQUETA_DE_GRUPO = {
    "archivos": "escribir y editar archivos",
    "mover": "mover o renombrar archivos",
    "imagenes": "generar imágenes",
    "carpeta": "crear la carpeta del proyecto",
    "documentos": "editar documentos",
    "compilar": "compilar documentos",
    "escritorio": "manejar las ventanas del escritorio",
}

_METACARACTERES = re.compile(r"[;&|<>`$]")


def _es_modificador(token: str) -> bool:
    """`-x`, `--algo` o un modificador de Windows (`/c`, `/S`)."""
    return token.startswith("-") or bool(re.fullmatch(r"/[A-Za-z?]{1,3}", token))


def _tokens_normalizados(segmento: str) -> List[str]:
    """Tokens del comando para comparar: ejecutable sin carpeta ni extensión
    (`npm.cmd` es `npm`), sin `&` de PowerShell, en minúsculas.
    """
    tokens = [t for t in iter_tokens(segmento or "")]
    if tokens and tokens[0] == "&":
        tokens = tokens[1:]
    if not tokens:
        return []
    exe = re.split(r"[\\/]", tokens[0].lstrip("&"))[-1].lower()
    for ext in _EXTENSIONES_DE_EJECUTABLE:
        if exe.endswith(ext):
            exe = exe[: -len(ext)]
            break
    return [exe] + [t.lower() for t in tokens[1:]]


def _comando_suelto(command: str) -> Optional[str]:
    """El único comando de la línea, o None si hay otros encadenados, una redirección,
    `$(...)` o una línea que continúa. Los `cd` de delante se admiten.

    Un «siempre» solo casa con un comando suelto.
    """
    texto = (command or "").strip()
    if not texto or any(m in texto for m in _SUBCOMANDO):
        return None
    if len(_lecturas(texto)) > 1:
        return None
    segmentos = split_segments(texto)
    if not segmentos:
        return None
    for previo in segmentos[:-1]:
        cabeza = next(iter(_tokens_normalizados(previo)), "")
        if cabeza not in _SOLO_CAMBIAN_DE_CARPETA:
            return None
    ultimo = segmentos[-1]
    if destinos_de_escritura(ultimo):
        return None
    return ultimo


def prefijo_de_comando(command: str) -> str:
    """Prefijo que se propone para «siempre», o cadena vacía (`go vet ./...` → `go vet`).

    No se propone para lo encadenado o redirigido, lo que borra o toca el sistema,
    ni un envoltorio solo.
    """
    suelto = _comando_suelto(command)
    if suelto is None:
        return ""
    if command_verb_class(suelto) in ("destructive", "system"):
        return ""
    t = _tokens_normalizados(suelto)
    if not t:
        return ""
    exe, resto = t[0], t[1:]
    prefijo = [exe]
    if exe in _INTERPRETES_CON_MODULO and len(resto) >= 2 and resto[0] == "-m":
        prefijo += ["-m", resto[1]]
        exe, resto = resto[1], resto[2:]
    if exe in _CON_SUBCOMANDO:
        if not resto or _es_modificador(resto[0]):
            return ""
        prefijo.append(resto[0])
        if resto[0] in _SEGUNDO_NIVEL.get(exe, ()) and len(resto) > 1 and not _es_modificador(resto[1]):
            prefijo.append(resto[1])
    elif len(prefijo) == 1:
        if resto:
            if _es_modificador(resto[0]):
                return ""
            prefijo.append(resto[0])
    if len(prefijo) == 1 and prefijo[0] in _ENVOLTORIOS:
        return ""
    return " ".join(prefijo)


def comando_cabe_en_prefijo(command: str, prefijo: str) -> bool:
    """Indica si `command` es un comando suelto que empieza, palabra a palabra, por `prefijo`.

    `npm run build --prod` cabe en `npm run build`; `npm run test` no, y
    `npm run build && rm -rf x` tampoco.
    """
    if not prefijo or str(prefijo).startswith(PREFIJO_DE_HERRAMIENTA):
        return False
    suelto = _comando_suelto(command)
    if suelto is None:
        return False
    palabras = _tokens_normalizados(suelto)
    buscado = _tokens_normalizados(str(prefijo))
    return bool(buscado) and palabras[:len(buscado)] == buscado


def prefijo_dicho(texto: str, command: str) -> str:
    """Prefijo que el usuario dijo tras «siempre», si vale para `command`;
    cadena vacía si no.

    No vale con más de seis palabras, metacaracteres de consola, un envoltorio solo
    ni algo que no cubra el comando.
    """
    texto = (texto or "").strip().strip("\"'`«»“”").strip()
    if not texto or _METACARACTERES.search(texto):
        return ""
    palabras = _tokens_normalizados(texto)
    if not palabras or len(palabras) > 6:
        return ""
    if len(palabras) == 1 and palabras[0] in _ENVOLTORIOS:
        return ""
    prefijo = " ".join(palabras)
    return prefijo if comando_cabe_en_prefijo(command, prefijo) else ""


def alcance_de_herramienta(tool: str) -> str:
    """La concesión que cubre una herramienta que no es la consola, o ""."""
    tool = str(tool or "")
    if not tool or tool == "delete_file":
        return ""
    grupo = _GRUPO_DE_HERRAMIENTA.get(tool) or ("compilar" if tool.startswith("compile_") else tool)
    return PREFIJO_DE_HERRAMIENTA + grupo


def alcance_de_la_peticion(req: "PermissionRequest") -> str:
    """Lo que dejaría autorizado un «siempre» a esta petición, o cadena vacía.

    Lo crítico nunca se propone ni se aprueba, aunque esté en una lista:
    la política mira el riesgo antes.
    """
    if req.risk >= RiskLevel.CRITICAL:
        return ""
    if req.is_shell:
        return prefijo_de_comando(req.command) if req.command else ""
    return alcance_de_herramienta(req.tool)


def etiqueta_de_alcance(alcance: str) -> str:
    """Cómo se le enseña al usuario: el prefijo tal cual, o el grupo en palabras."""
    alcance = str(alcance or "")
    if alcance.startswith(PREFIJO_DE_HERRAMIENTA):
        grupo = alcance[len(PREFIJO_DE_HERRAMIENTA):]
        return _ETIQUETA_DE_GRUPO.get(grupo, grupo)
    return alcance


@dataclass
class PermissionVerdict:
    decision: Decision
    reason: str = ""

    @property
    def allowed(self) -> bool:
        return self.decision is Decision.ALLOW

    @property
    def must_ask(self) -> bool:
        return self.decision is Decision.ASK


# Política: único punto de decisión

class PermissionPolicy:
    """Decide qué hacer con una acción según el modo activo.

    Es pura: no lee el disco, no pregunta ni imprime. Recibe un `PermissionRequest`
    ya evaluado.
    """

    def __init__(self, mode: PermissionMode = PermissionMode.MANUAL):
        self.mode = PermissionMode.parse(mode)
        self.session_auto_approve = False
        """Aprueba TODO lo moderado durante el resto de la misión, pero **nunca**
        lo crítico. Un «siempre» del usuario no lo enciende: deja autorizado solo
        un prefijo (`concesiones`)."""
        self.concesiones: set = set()
        """Lo que el usuario dejó autorizado con «siempre» en ESTA misión: prefijos
        de comando ("npm run build") o grupos de herramientas
        ("herramienta:archivos"). Ver `alcance_de_la_peticion`."""
        self.reglas_del_proyecto: tuple = ()
        """Lo mismo, guardado con «siempre en este proyecto». La política no lee el
        disco: se lo pasa el orquestador antes de cada decisión."""

    # Ciclo de vida

    def set_mode(self, mode: Any) -> PermissionMode:
        self.mode = PermissionMode.parse(mode, default=self.mode)
        return self.mode

    def grant_session_auto_approve(self) -> None:
        self.session_auto_approve = True

    def conceder(self, alcance: str) -> None:
        """Deja autorizado `alcance` hasta el final de la misión."""
        alcance = " ".join(str(alcance or "").split())
        if alcance:
            self.concesiones.add(alcance)

    def reset(self, mode: Any = None) -> None:
        """Reinicia el estado al empezar una misión nueva.

        Las concesiones no pasan a la siguiente misión: el consentimiento es para un
        trabajo concreto. Los «siempre» del proyecto los recarga el orquestador.
        """
        self.session_auto_approve = False
        self.concesiones = set()
        self.reglas_del_proyecto = ()
        if mode is not None:
            self.set_mode(mode)

    def _concedido(self, req: PermissionRequest) -> str:
        """Motivo por el que un «siempre» autoriza la petición; cadena vacía si ninguno.

        Consola: casa por prefijo (`comando_cabe_en_prefijo`). Otra herramienta: por grupo.
        Registrar un MCP no casa con nada.
        """
        for origen, lista in (("en esta misión", self.concesiones),
                              ("en este proyecto", self.reglas_del_proyecto or ())):
            for alcance in lista:
                alcance = str(alcance or "").strip()
                if not alcance:
                    continue
                if req.is_shell:
                    if req.command and comando_cabe_en_prefijo(req.command, alcance):
                        return f"autorizado por el usuario {origen}: «{alcance}»"
                elif alcance == alcance_de_herramienta(req.tool):
                    return f"autorizado por el usuario {origen}: «{etiqueta_de_alcance(alcance)}»"
        return ""

    # Decisión

    def evaluate(self, req: PermissionRequest) -> PermissionVerdict:
        if not req.mutates_disk:
            return PermissionVerdict(Decision.ALLOW, "acción de solo lectura")

        # El perímetro va antes que el riesgo: fuera de él se deniega, o se consulta por
        # consola en manual. Solo la consola respeta el «sí».
        if req.zone is not Zone.DENTRO:
            if self.mode is PermissionMode.MANUAL and req.is_shell:
                return PermissionVerdict(Decision.ASK, f"{req.zone.reason}: requiere aprobación explícita")
            return PermissionVerdict(Decision.DENY, f"bloqueado por el perímetro de trabajo — {req.zone.reason}")

        # Lo crítico nunca se auto-aprueba.
        if req.risk >= RiskLevel.CRITICAL:
            if self.mode is PermissionMode.PLAN:
                return PermissionVerdict(Decision.DENY, "acción crítica bloqueada en modo solo lectura")
            return PermissionVerdict(Decision.ASK, "acción crítica: requiere aprobación explícita")

        if self.mode is PermissionMode.PLAN:
            return PermissionVerdict(Decision.DENY, "el modo solo lectura no permite modificar el disco")

        if self.mode is PermissionMode.AUTO:
            return PermissionVerdict(Decision.ALLOW, "modo automático")

        # Los «siempre» del usuario no aplican a lo crítico ni al perímetro, estén en la
        # misión o en el fichero del proyecto.
        concedido = self._concedido(req)
        if concedido:
            return PermissionVerdict(Decision.ALLOW, concedido)

        if self.session_auto_approve:
            return PermissionVerdict(Decision.ALLOW, "auto-aprobado por el usuario en esta misión")

        if self.mode is PermissionMode.ACCEPT_EDITS:
            if req.is_shell and req.script_propio:
                return PermissionVerdict(Decision.ALLOW, "corre un script que esta misión escribió en su carpeta")
            if req.is_shell:
                return PermissionVerdict(Decision.ASK, "los comandos de shell se consultan en este modo")
            if req.se_consulta:
                return PermissionVerdict(Decision.ASK, "manejar sus ventanas se consulta en este modo")
            return PermissionVerdict(Decision.ALLOW, "edición de archivo auto-aprobada")

        return PermissionVerdict(Decision.ASK, "el modo manual consulta cada mutación")

    # Presentación

    def status_line(self) -> str:
        extra = " · auto-aprobado activo" if self.session_auto_approve else ""
        if self.concesiones:
            extra += " · siempre: " + ", ".join(sorted(etiqueta_de_alcance(a) for a in self.concesiones))
        return f"{self.mode.label}{extra}"


# Mapeo desde los modos de ejecución de Atlas

_EXECUTION_MODE_TO_PERMISSION: Dict[str, PermissionMode] = {
    "PLAN": PermissionMode.PLAN,
    "FAST": PermissionMode.AUTO,
    "BUILD": PermissionMode.ACCEPT_EDITS,
    "BUILD_WITH_PLAN": PermissionMode.MANUAL,
    "PLAN_AND_BUILD": PermissionMode.MANUAL,
    "NORMAL": PermissionMode.MANUAL,
}


def mode_for_execution(execution_mode: Optional[str]) -> PermissionMode:
    """Traduce el modo de ejecución de la misión al de permisos.

    FAST→AUTO (lo crítico sigue preguntando), BUILD→ACCEPT_EDITS,
    BUILD_WITH_PLAN→MANUAL (un plan aprobado no es un cheque en blanco), PLAN→PLAN.
    """
    if not execution_mode:
        return PermissionMode.MANUAL
    return _EXECUTION_MODE_TO_PERMISSION.get(str(execution_mode).strip().upper(), PermissionMode.MANUAL)
