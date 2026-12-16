"""Dónde puede trabajar el Agente OS y con qué comandos.

Fuera del perímetro se deniega; en modo manual, los comandos de consola preguntan.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Iterable, List, Optional, Sequence, Set, Tuple

from core.paths import CARPETA_DE_AGENTES

logger = logging.getLogger("atlas")


# Zonas

class Zone(str, Enum):
    DENTRO = "dentro"
    FUENTE_ATLAS = "fuente_atlas"
    FUERA = "fuera"
    # La carpeta entera de Atlas, para un agente creado por ella: lo único
    # que no toca en todo el equipo.
    ATLAS = "atlas"

    @property
    def is_allowed(self) -> bool:
        return self is Zone.DENTRO

    @property
    def reason(self) -> str:
        return {
            Zone.DENTRO: "dentro del perímetro de trabajo",
            Zone.FUENTE_ATLAS: "es código fuente de Atlas, no del proyecto en curso",
            Zone.FUERA: "está fuera del perímetro de trabajo",
            Zone.ATLAS: "es la carpeta de Atlas: intocable",
        }[self]


# Carpetas y archivos de Atlas. Viven dentro del repositorio: comprobar que están
# bajo la raíz no basta para excluirlos.
_ATLAS_DIRS = (
    "core", "os_agent", "browser", "prompts", "utils",
    "herramientas", "modulos", ".git", ".github",
)
_ATLAS_FILES = (
    "atlas.py", "dev_agent.py", "setup_atlas.py", "requirements.txt",
)

# Los límites `(^|[._-])…([._-]|$)` evitan falsos positivos: con `token` suelto,
# `tokenizer.py` pediría confirmación.
_SENSITIVE_RE = re.compile(
    r"(^\.env)"
    r"|((^|[._-])secrets?([._-]|$))"
    r"|((^|[._-])tokens?([._-]|$))"
    r"|((^|[._-])credentials?([._-]|$))"
    r"|((^|[._-])keys?([._-]|$))",
    re.IGNORECASE,
)

# Plantillas: enumeran variables sin valores, así que no son secretos.
# `.env.example` se versiona y puede escribirse al crear un proyecto.
_PLANTILLA_RE = re.compile(r"\.(example|sample|template|dist|tpl)$", re.IGNORECASE)

# Claves privadas (no las .pub), SSH y ficheros de contraseñas y privilegios:
# un agente no los lee, esté donde esté el fichero.
_SECRETOS_RE = re.compile(
    r"(^|/)\.ssh(/|$)"
    r"|(^|/)id_(rsa|dsa|ecdsa|ed25519)$"
    r"|\.(pem|p12|pfx|jks|kdbx)$",
    re.IGNORECASE,
)
_SECRETOS_DEL_SISTEMA = ("/etc/shadow", "/etc/gshadow", "/etc/sudoers", "/etc/ssh/ssh_host_")


def es_secreto(path: str) -> bool:
    """¿Este fichero guarda secretos? Un agente puede leer todo el equipo menos esto."""
    p = str(path or "").replace("\\", "/")
    nombre = os.path.basename(p)
    if _PLANTILLA_RE.search(nombre):
        return False
    if _SENSITIVE_RE.search(nombre) or _SECRETOS_RE.search(p):
        return True
    return any(p.startswith(s) for s in _SECRETOS_DEL_SISTEMA)


def _is_sub(path: str, parent: str) -> bool:
    """Indica si `path` cuelga de `parent`, comparando rutas relativas (relpath).
    `os.path.commonprefix` daría `/workspace_viejo` como hijo de `/workspace`.
    """
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(parent))
    except ValueError:  # unidades distintas en Windows
        return False
    return rel == "." or not rel.startswith("..")


def _es_ruta_absoluta(target: str) -> bool:
    """Indica si la ruta (con `~` ya expandido) no depende de la carpeta actual.

    Cuenta como absoluta `C:\\x`, `C:x`, `/x` y `\\x`. La usan `Perimeter.resolve`
    y `_donde_corre`.
    """
    limpio = str(target).replace("\\", "/")
    return os.path.isabs(target) or (len(limpio) > 1 and limpio[1] == ":") or limpio.startswith("/")


# Perímetro

@dataclass
class Perimeter:
    """Territorio de una misión: no cambia salvo que se añadan raíces explícitamente."""

    project_root: str
    workspace_dir: str
    extra_roots: Sequence[str] = field(default_factory=tuple)
    extra_forbidden: Sequence[str] = field(default_factory=tuple)
    # Modo libre: el agente lee, escribe, mueve y ejecuta por todo el equipo.
    # Solo la carpeta de Atlas queda fuera, salvo `workspace/`.
    libre: bool = False
    # Carpeta de trabajo del agente según su manifiesto, aunque un `cd` la mueva.
    # La ficha y el cuaderno están un nivel más arriba.
    casa: str = ""

    def __post_init__(self) -> None:
        self.project_root = os.path.abspath(self.project_root)
        self.workspace_dir = os.path.abspath(self.workspace_dir)

    # Raíces

    @property
    def roots(self) -> List[str]:
        """Carpetas donde el agente puede trabajar, de más a menos específica."""
        base = [
            self.workspace_dir,
            os.path.join(self.project_root, "workspace"),
            os.path.join(self.project_root, "missions"),
            # Los servidores MCP van aparte de `workspace/`: son infraestructura de Atlas, no
            # entregables. Así, limpiar `workspace/` no borra un MCP en uso.
            os.path.join(self.project_root, "mcp_servers"),
            # Carpeta de documentos y archivos de entrada del usuario / holding
            os.path.join(self.project_root, "archivos"),
        ]
        base.extend(os.path.abspath(r) for r in self.extra_roots)
        vistas, unicas = set(), []
        for r in base:
            r = os.path.abspath(r)
            if r not in vistas:
                vistas.add(r)
                unicas.append(r)
        return unicas

    @property
    def forbidden_roots(self) -> List[str]:
        rutas = [os.path.join(self.project_root, d) for d in _ATLAS_DIRS]
        rutas.extend(os.path.join(self.project_root, f) for f in _ATLAS_FILES)
        rutas.extend(os.path.abspath(p) for p in self.extra_forbidden)
        return [os.path.abspath(p) for p in rutas]

    # Resolución

    def resolve(self, target: str) -> str:
        """Convierte la ruta que escribe el agente en absoluta, sin juzgar si puede tocarla.

        Las herramientas de archivo y de consola usan esta misma resolución.
        """
        if not target:
            return self.workspace_dir

        # Expande `~` antes de situar la ruta: si no, `~/.ssh` acabaría en el workspace.
        target = os.path.expanduser(str(target))

        limpio = str(target).replace("\\", "/")
        if _es_ruta_absoluta(target):
            return os.path.abspath(target)

        # `workspace/` y `missions/` se anclan a la raíz del proyecto, no al directorio activo.
        # Si no, `workspace/app` sería `workspace/app/workspace/app`.
        for prefijo in ("workspace", "missions", "mcp_servers"):
            if limpio == prefijo or limpio.startswith(prefijo + "/"):
                return os.path.abspath(os.path.join(self.project_root, limpio))

        ingenua = os.path.abspath(os.path.join(self.workspace_dir, target))
        if os.path.exists(ingenua):
            return ingenua

        # `agentes/...` se resuelve después de la ruta ingenua: un proyecto puede tener su propia
        # carpeta `agentes/` dentro de `workspace/`.
        if limpio == CARPETA_DE_AGENTES or limpio.startswith(CARPETA_DE_AGENTES + "/"):
            return os.path.abspath(os.path.join(self.project_root, limpio))

        # Si la ruta empieza por el nombre del workspace (`juego_retro_2bit/main.py`),
        # se resuelve dentro de él, pero solo si la ruta literal no existe.
        propio = os.path.basename(self.workspace_dir.rstrip("/\\"))
        if propio and (limpio == propio or limpio.startswith(propio + "/")):
            resto = limpio[len(propio):].lstrip("/")
            return os.path.abspath(os.path.join(self.workspace_dir, resto)) if resto else self.workspace_dir

        return ingenua

    # Clasificación

    def classify(self, path: str) -> Zone:
        """Zona de una ruta. Lo prohibido gana sobre lo permitido.

        El orden importa: `core/` cuelga de la raíz del proyecto, y un `cd` podría hacer de esa
        raíz una raíz de trabajo.
        """
        if not path:
            return Zone.FUERA
        absoluta = os.path.abspath(path)

        if self.libre:
            # En la carpeta de Atlas solo son accesibles `workspace/` y la carpeta de trabajo,
            # no la casa. `extra_forbidden` se comprueba antes que nada.
            for prohibida in self.extra_forbidden:
                if _is_sub(absoluta, os.path.abspath(prohibida)):
                    return Zone.ATLAS
            if self.casa and _is_sub(absoluta, os.path.abspath(self.casa)):
                return Zone.DENTRO
            if _is_sub(absoluta, self.workspace_dir):
                return Zone.DENTRO
            if _is_sub(absoluta, os.path.join(self.project_root, "workspace")):
                return Zone.DENTRO
            if _is_sub(absoluta, self.project_root):
                return Zone.ATLAS
            return Zone.DENTRO

        for prohibida in self.forbidden_roots:
            if _is_sub(absoluta, prohibida):
                return Zone.FUENTE_ATLAS

        for raiz in self.roots:
            if _is_sub(absoluta, raiz):
                return Zone.DENTRO

        return Zone.FUERA

    def is_sensitive_name(self, path: str) -> bool:
        """Archivos que merecen confirmación aun estando dentro del perímetro."""
        nombre = os.path.basename(str(path or "").replace("\\", "/"))
        if _PLANTILLA_RE.search(nombre):
            return False
        return bool(_SENSITIVE_RE.search(nombre))

    def contains(self, path: str) -> bool:
        return self.classify(path) is Zone.DENTRO

    def describe(self) -> str:
        if self.libre:
            return (f"Perímetro del agente: todo el equipo salvo la carpeta de Atlas ({self.project_root}); "
                    f"borrar pide permiso")
        return f"Perímetro: {self.workspace_dir} (+ workspace/, missions/ y mcp_servers/ del proyecto)"

    # Comandos

    def classify_command(self, command: str, modificadores_de_instalador: bool = False) -> Tuple[Zone, Optional[str]]:
        """Clasifica un comando por zona (DENTRO o FUERA) y devuelve el token culpable.

        `borra_a_ciegas`, un borrado que no se puede situar sin ejecutarlo, cuenta como FUERA.
        """
        zona_cwd = self.classify(self.workspace_dir)
        if zona_cwd is not Zone.DENTRO:
            return zona_cwd, self.workspace_dir

        a_ciegas = borra_a_ciegas(command, consola_windows=_CONSOLA_LOCAL_WINDOWS)
        if a_ciegas:
            return Zone.FUERA, a_ciegas

        peor, culpable = Zone.DENTRO, None
        # Cada trozo se sitúa donde corre; un `cd` a mitad lo mueve.
        # Tras un `cd` a variable o relativo, lo relativo es FUERA hasta un `cd` absoluto.
        for segmentos in _lecturas(command):
            for segmento, ciego, pasos in _donde_corre(segmentos, _CONSOLA_LOCAL_WINDOWS):
                desde = self
                for paso in pasos:
                    desde = replace(self, workspace_dir=desde.resolve(paso))
                # La consola es la de esta máquina: `/opt` o `/tmp` solo se apartan como
                # modificadores si es Windows.
                for token in iter_path_tokens(segmento, modificadores_de_instalador=modificadores_de_instalador,
                                              consola_windows=_CONSOLA_LOCAL_WINDOWS):
                    if ciego and not _es_ruta_absoluta(os.path.expanduser(token)):
                        return Zone.FUERA, ciego
                    zona = self.classify(desde.resolve(token))
                    if zona is Zone.FUERA:
                        return Zone.FUERA, token
                    if zona is not Zone.DENTRO and peor is Zone.DENTRO:
                        peor, culpable = zona, token
        return peor, culpable


# Lectura de comandos

# Tokeniza respetando comillas. No se usa `shlex` con posix=True, que se come las
# barras invertidas de las rutas de Windows.
_TOKEN_RE = re.compile(r'''"([^"]*)"|'([^']*)'|(\S+)''')

# Modificadores de la consola de Windows (`/S`, `/Q`, `/F`), que no son rutas
# absolutas de estilo POSIX.
_WIN_FLAG_RE = re.compile(r"^/[A-Za-z]{1,3}$")

# `/etc`, `/tmp`, `/var`... tienen la forma de `/S`: decide `consola_windows`.
# Sin ese dato, las carpetas raíz de Unix siguen siendo rutas.
_RAICES_POSIX_CORTAS = frozenset({
    "etc", "usr", "opt", "tmp", "var", "bin", "lib", "dev", "sys", "run", "mnt", "srv",
})

# Consola de la máquina local: es donde corre lo que sitúa
# `Perimeter.classify_command`, que resuelve contra este disco.
_CONSOLA_LOCAL_WINDOWS = os.name == "nt"


def _es_modificador_de_windows(token: str, consola_windows: Optional[bool]) -> bool:
    """Indica si `/x` es un modificador de la consola de Windows y no una carpeta.

    `consola_windows`: True, todos los cortos lo son; False, ninguno;
    None, solo se sitúan las de `_RAICES_POSIX_CORTAS`.
    """
    if not _WIN_FLAG_RE.match(token):
        return False
    if consola_windows is None:
        return token[1:] not in _RAICES_POSIX_CORTAS
    return bool(consola_windows)


def iter_tokens(command: str) -> Iterable[str]:
    for m in _TOKEN_RE.finditer(command or ""):
        yield next(g for g in m.groups() if g is not None)


# El valor de estos modificadores es una especificación de montaje, no un objetivo
# en disco: el `-v` de docker no se sitúa.
_VALUE_FLAGS = frozenset({
    "-v", "-f", "-o", "-e", "-p", "-w", "-c", "-C", "-d",
    "--file", "--output", "--env", "--volume", "--workdir", "--config",
})

# Es especificación si lleva `=` o un `:` que no sea de unidad.
# `C:\salida` se sitúa; `origen:/destino` y `C:\datos:/datos` se saltan.
_SPEC_RE = re.compile(r"=|(?<!^[A-Za-z]):")


def _looks_like_spec(token: str) -> bool:
    return bool(_SPEC_RE.search(token))


# Lo que un comando deja escrito

# `split_segments` no parte por `>`: la redirección queda en un verbo seguro.
# El comando pasa a `_VERBOS_SITUADOS` y su destino se sitúa.

_REDIR_OP = r"(?:\d?>{1,2}|&>{1,2})"

# Lo que va entre comillas se salta, como en `_SEGMENT_RE`, para que
# `echo \"a > b\"` no se lea como redirección.
_REDIRECCION_RE = re.compile(
    r'"[^"]*"'
    r"|'[^']*'"
    r"|(?P<op>" + _REDIR_OP + r")"
    r"\s*(?P<dup>&\s*\d*)?"
    r"""\s*(?P<destino>"[^"]*"|'[^']*'|[^\s<>|&;]+)?"""
)

# Un token que es solo una redirección (`>`, `2>>`, `2>&1`) no es una ruta.
_SOLO_REDIR_RE = re.compile(_REDIR_OP + r"&?\d*$")

# Guardan un fichero sin operador de consola: `curl -o salida`,
# `Invoke-WebRequest -OutFile salida`.
_FLAGS_QUE_ESCRIBEN = frozenset({"-o", "--output", "--output-dir", "-outfile"})

# `curl -O` no lleva valor: guarda en la carpeta actual con el nombre remoto.
# Cuenta como escritura aunque no haya ruta que situar.
_FLAGS_QUE_ESCRIBEN_SIN_VALOR = frozenset({"-O", "--remote-name"})

# Escriben en sus argumentos de ruta, todos situados, también el origen de `cp`.
# No incluye lo que ejecuta otro programa (`sh -c`).
_ESCRIBEN_SU_ARGUMENTO = frozenset({
    # Escriben a un fichero desde una tubería.
    "tee", "tee-object", "out-file", "set-content", "add-content",
    # Copia y movimiento.
    "cp", "mv", "copy", "move", "copy-item", "move-item", "xcopy", "robocopy",
    "rename-item",
    # Bajo nivel, enlaces y empaquetado.
    "dd", "ln", "new-item", "tar", "zip", "7z",
})


# Escribir en un sumidero descarta la salida; `2>/dev/null` no se sitúa.
# La lista es cerrada: `/dev/sda` no es sumidero.
_SUMIDEROS = frozenset({
    "/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/zero",
    "nul", "con", "$null",
})


def _es_sumidero(ruta: str) -> bool:
    return str(ruta or "").strip().strip("\"'").lower() in _SUMIDEROS


def destinos_de_escritura(command: str) -> List[str]:
    """Devuelve las rutas donde el comando deja algo escrito: redirecciones y
    modificadores que guardan fichero.

    `2>&1` no cuenta: duplica un descriptor sin abrir nada en disco.
    """
    destinos: List[str] = []
    for m in _REDIRECCION_RE.finditer(command or ""):
        if m.group("op") is None:
            continue  # una cadena entre comillas, no un operador
        if m.group("dup"):
            continue  # `2>&1`: no hay fichero
        destino = m.group("destino")
        if destino and not _es_sumidero(destino):
            destinos.append(destino.strip("\"'"))
    anterior = None
    for token in iter_tokens(command):
        previo, anterior = anterior, token
        if previo is None or previo in _FLAGS_QUE_ESCRIBEN_SIN_VALOR:
            continue
        # `-O` y `-o` solo difieren en la mayúscula: se apartan antes los modificadores sin valor.
        # Si no, `-O` se comería la URL siguiente.
        if (previo.lower() in _FLAGS_QUE_ESCRIBEN and not token.startswith("-")
                and not _es_sumidero(token)):
            destinos.append(token.strip("\"'"))
        # `dd of=ruta` lleva `=`, así que `iter_path_tokens` lo aparta: se mira aquí.
        if token.lower().startswith("of=") and not _es_sumidero(token[3:]):
            destinos.append(token[3:].strip("\"'"))
    return destinos


def escribe_en_disco(command: str) -> bool:
    """Indica si el comando deja algo escrito, aunque su verbo parezca inocuo."""
    if destinos_de_escritura(command):
        return True
    if any(t in _FLAGS_QUE_ESCRIBEN_SIN_VALOR for t in iter_tokens(command or "")):
        return True
    # Cada trozo se evalúa por separado: en `echo x | tee fuera` escribe el segundo,
    # no el primero.
    for segmento in split_segments(command or ""):
        cabeza = next(iter_tokens(segmento), "")
        if cabeza.lower().lstrip("&") in _ESCRIBEN_SU_ARGUMENTO:
            return True
    return False


# Modificadores de instaladores de Windows

# Modificadores de instaladores de Windows (`/add-driver`, `/install`), no rutas.
# Lista cerrada; los cortos ya los aparta `_WIN_FLAG_RE`.
_MODIFICADORES_INSTALADOR = frozenset({
    # Controladores (pnputil).
    "add-driver", "delete-driver", "enum-drivers", "export-driver",
    "install", "subdirs", "reboot", "force",
    # msiexec: los cortos con signos (`/l*v`, `/qb!`, `/qn+`).
    "i", "x", "a", "j", "p", "q", "l", "y", "z",
    "quiet", "passive", "norestart", "forcerestart", "promptrestart",
    "package", "uninstall", "update", "log", "qn", "qb", "qr", "qf", "qu",
    "repair", "layout", "help",
    "silent", "verysilent", "suppressmsgboxes", "nocancel", "noicons",
    "closeapplications", "restartapplications", "loadinf", "saveinf",
    "dir", "group", "tasks", "mergetasks", "lang", "components", "type",
    "password", "sp-", "restartexitcode",
    "online", "add-package", "add-capability", "driver", "recurse", "image",
    "get-drivers", "logpath", "forceunsigned",
    "s", "v", "r", "w", "b", "f", "f1", "f2", "clone_wait", "sms",
    "d", "ncrc",
})

# Los separadores de consola pegados a un modificador
# (`/install;`, `/norestart|Out-Null`) no forman parte de él.
_SEPARADOR_CONSOLA_PEGADO = ";|&<>"


def _valor_pegado_modificador(pieza: str):
    """Parte `/algo=valor`, `/algo:valor` o `/algo"valor"` en (`/algo`, valor). El valor puede ser
    una ruta que situar (`/LOG=C:\\x.log`); sin valor devuelve (`/quiet`, None).
    """
    m = re.search("[=:\"']", pieza)
    if not m:
        return pieza, None
    nombre = pieza[:m.start()]
    cola = pieza[m.start():]
    valor = cola.strip("\"'") if cola[0] in "\"'" else cola[1:].strip("\"'")
    return nombre, (valor or None)


def modificador_de_instalador(token: str) -> Optional[List[str]]:
    """Valores-ruta pegados a `token` si es un modificador de instalador silencioso; `None` si no lo
    es. `/LOG=git.log` -> ["git.log"]; `/install`, `/l*v` -> []; `/v"/qn"` -> [].
    """
    token = (token or "").strip()
    if not token or not token.startswith("/"):
        return None
    # Varios modificadores entre comillas (llegan sin ellas): valen solo si todos lo son.
    # Si uno no lo es, el token entero se sitúa como siempre.
    piezas = token.split()
    if len(piezas) > 1:
        valores = []
        for p in piezas:
            sub = modificador_de_instalador(p)
            if sub is None:
                return None
            valores.extend(sub)
        return valores
    corte = next((i for i, ch in enumerate(token) if ch in _SEPARADOR_CONSOLA_PEGADO), None)
    cabeza = token[:corte] if corte is not None else token
    if not cabeza.startswith("/") or len(cabeza) < 2:
        return None
    nombre, valor = _valor_pegado_modificador(cabeza)
    if not nombre.startswith("/") or len(nombre) < 2:
        return None
    # Modificadores de msiexec con signos: `/l*v` -> `l`, `/qn+` -> `qn`.
    base = re.split(r"[*!+]", nombre[1:], maxsplit=1)[0].lower()
    if base not in _MODIFICADORES_INSTALADOR and nombre[1:].lower() not in _MODIFICADORES_INSTALADOR:
        return None
    valores = []
    # Solo se sitúa el valor que es una ruta. Si el valor es otro modificador
    # (`/v"/qn"`), no hay ruta que situar.
    if valor and not valor.startswith("/") and not _es_sumidero(valor):
        valores.append(valor)
    return valores


def iter_path_tokens(command: str, modificadores_de_instalador: bool = False,
                     consola_windows: Optional[bool] = None) -> Iterable[str]:
    """Tokens que denotan una ruta: con barra, unidad (`C:`) o `./`. Un nombre suelto
    (`build`) también: `rm build` borra algo real.
    `consola_windows` decide si `/S` es modificador o carpeta.
    """
    anterior: Optional[str] = None
    vistos: Set[str] = set()
    for i, token in enumerate(iter_tokens(command)):
        previo, anterior = anterior, token
        if i == 0:
            continue  # el ejecutable no es un objetivo
        if modificadores_de_instalador:
            # Un modificador de instalador no es una ruta; su valor pegado sí
            # (`/LOG=C:\\x.log`) y se sitúa.
            valores = modificador_de_instalador(token)
            if valores is not None:
                for v in valores:
                    if v not in vistos and not _es_sumidero(v):
                        vistos.add(v)
                        yield v
                continue
        if token.startswith("-") or _es_modificador_de_windows(token, consola_windows):
            continue
        if token in (";", "|", "&", "&&", "||", "<") or _SOLO_REDIR_RE.match(token):
            continue
        # `$PWD` y `%CD%` equivalen a `.`: lo que cuelga de ellos se sitúa como una ruta relativa.
        token = _sin_carpeta_actual(token)
        if token.startswith("$") or token.startswith("%"):
            continue  # variables: no se pueden situar sin ejecutarlas
        if _es_sumidero(token):
            continue  # `2>/dev/null` no es un objetivo en el disco
        if previo in _VALUE_FLAGS and _looks_like_spec(token):
            continue  # valor de un modificador, no un objetivo en el disco
        vistos.add(token)
        yield token
    # El destino de una redirección puede venir pegado al operador
    # (`echo x>>C:\\arranque\\x.bat`) y también se sitúa.
    for destino in destinos_de_escritura(command):
        destino = _sin_carpeta_actual(destino)
        if destino not in vistos:
            vistos.add(destino)
            yield destino


# Clasificación de comandos por verbo

# Los críticos son críticos aunque apunten a rutas inocuas: tocan la máquina entera
# o sacan trabajo fuera de ella (`git push` publica).
_ALWAYS_CRITICAL = (
    r"\bshutdown\b", r"\breboot\b", r"\bformat(?:\.exe)?(?!\s*-\w+)\s+[a-zA-Z]:", r"\bdiskpart\b",
    r"\breg\b", r"\bregedit\b", r"\bnetsh\b", r"\bsudo\b",
    # `systemctl` con status, is-active, list-units, show o cat solo lee: no es crítico.
    r"\bchmod\b", r"\bchown\b",
    r"\bsystemctl\b(?!\s+(?:--\S+\s+)*(?:status|is-active|is-enabled|is-failed|list-units|list-unit-files|list-timers|show|cat)\b)",
    r"\bmkfs\b", r"\bfdisk\b",
    r"git\s+push",
)

# Destruyen archivos: su riesgo depende por completo de a qué apunten.
_FILE_DESTRUCTIVE = (
    r"\brm\b", r"\brmdir\b", r"\bdel\b", r"\berase\b",
    r"remove-item", r"\brd\b",
    r"git\s+reset", r"git\s+clean",
)

# Terminan procesos sin borrar nada del disco: moderados, no críticos.
# Liberar un puerto ocupado es algo normal en desarrollo.
_PROCESS = (
    r"\bkill\b", r"\btaskkill\b", r"stop-process", r"\bpkill\b", r"\bkillall\b",
)

# Modifican el entorno sin destruir: instalar, contenedores, cambiar de rama.
_ENV_MODIFYING = (
    r"\binstall\b", r"\bpip\b", r"\bnpm\b", r"\byarn\b", r"\bpnpm\b",
    r"\bapt\b", r"\bchoco\b", r"\bwinget\b", r"\bdocker\b", r"\bwmic\b",
    r"git\s+checkout",
)

# Casan por palabra entera: `make` cubre `make test`, no `makefile_gen.py`.
# No van `pip install` ni `npm install` a secas: modifican el entorno.
_ALWAYS_SAFE = (
    # Git de solo lectura o local. Publicar (`git push`) sigue siendo crítico.
    "git status", "git log", "git diff", "git branch", "git fetch", "git show",
    "git add", "git commit", "git stash list", "git remote -v",
    "pip list", "pip show", "pip freeze", "pip check",
    "pip install -r requirements.txt", "pip install -e .",
    "python -m pip install -r requirements.txt",
    "python --version", "python -v", "py --version",
    "python -m py_compile", "python -m pytest", "python -m unittest",
    "python -m ruff",
    "py -m py_compile", "py -m pytest",
    "pytest", "ruff", "mypy", "flake8", "black --check",
    "npm list", "npm --version", "npm version", "node --version", "node --check",
    "npm run", "npm test", "npm ci", "npm start",
    "npx tsc", "npx eslint", "npx vitest", "npx jest", "npx prettier",
    "pnpm test", "pnpm run", "pnpm build",
    "yarn test", "yarn build", "yarn dev",
    "go test", "go build", "go vet",
    "cargo test", "cargo build", "cargo check",
    "make",
    "dotnet build", "dotnet test",
    "echo", "dir", "ls", "pwd", "cat", "type", "where", "which",
    "curl", "invoke-webrequest", "invoke-restmethod",
    "get-content", "get-childitem", "select-string",
    "test-path", "test-netconnection",
    "netstat", "get-process", "tasklist",
    "select-object", "where-object", "format-table", "format-list",
    "format-wide", "format-custom", "sort-object", "measure-object",
    "out-string", "out-null", "write-output", "write-host",
)

# Se parte fuera de comillas: `echo "a && b"` es un solo comando.
# El salto de línea y el `&` suelto también separan; `&&` y `2>&1` no.
_SEGMENT_RE = re.compile(r'''"[^"]*"|'[^']*'|(\|\||&&|;|\||\r?\n|\r|(?<![&<>])&(?![&>]))''')

# Un segmento con `$(...)`, acentos graves o `<(...)` no es inocuo:
# `echo $(rm -rf /home/admin)` ejecuta el `rm`.
_SUBCOMANDO = ("$(", "`", "<(")


def _matches(command: str, patrones: Sequence[str]) -> bool:
    return any(re.search(p, command) for p in patrones)


# Cuerpo de un heredoc: texto, no comandos; se pliega en su línea de apertura.
# Solo con `cat` o `tee` simples y cierre; sus rutas se siguen situando.
_HEREDOC_RE = re.compile(
    r'''"[^"]*"|'[^']*'|(?<![^\s;&|])#[^\n]*'''
    r'''|(?<![^\s;&|])(?:cat|tee)\b[^\n;&|()`$#\\"']*?(?<!<)<<(?!<)-?[ \t]*'''
    r'''(?P<q>["']?)(?P<fin>[A-Za-z_]\w*)(?P=q)[^\n;&|()`$#\\"'<]*?(?=\r?\n)''')


def _pliega_heredocs(texto: str) -> str:
    """El cuerpo de cada heredoc de `_HEREDOC_RE`, en la línea que lo abre."""
    pos = 0
    while True:
        m = _HEREDOC_RE.search(texto, pos)
        if m is None:
            return texto
        pos = m.end()
        if m.group("fin") is None:
            continue  # comillas o comentario
        cierre = re.compile(r"^[ \t]*" + re.escape(m.group("fin")) + r"[ \t]*\r?$",
                            re.MULTILINE).search(texto, m.end())
        if cierre is None:
            continue
        plegado = re.sub(r"\r?\n|\r", " ", texto[m.end():cierre.end()])
        texto = texto[:m.end()] + plegado + texto[cierre.end():]
        pos = m.end() + len(plegado)


def split_segments(command: str) -> List[str]:
    """Trocea `a && b | c ; d` (y cada línea) en sus comandos, ya sin espacios sobrantes."""
    partes, inicio = [], 0
    texto = _pliega_heredocs(command or "")
    for m in _SEGMENT_RE.finditer(texto):
        if m.group(1) is None:
            continue  # una cadena entre comillas, no un separador
        partes.append(texto[inicio:m.start()])
        inicio = m.end()
    partes.append(texto[inicio:])
    return [p.strip() for p in partes if p.strip()]


# Acabar en `\\` (bash), acento grave (PowerShell) o `^` (cmd) continúa abajo.
# Las rutas se juzgan con la peor lectura; el verbo, con la partida.
_CONTINUACION_RE = re.compile(r"[\\`^](?:\r\n|\r|\n)")


def _lecturas(command: str) -> List[List[str]]:
    """Los trozos del comando, más los de la lectura unida si alguna línea continúa
    (`_CONTINUACION_RE`).
    """
    lecturas = [split_segments(command)]
    unido = _CONTINUACION_RE.sub(" ", command or "")
    if unido != (command or ""):
        lecturas.append(split_segments(unido))
    return lecturas


def _starts_with_word(segment: str, prefix: str) -> bool:
    """Si `segment` empieza por `prefix` como palabra entera; ambos llegan en minúsculas.

    `make` casa con `make test`, no con `makefile_gen.py`.
    """
    if not segment.startswith(prefix):
        return False
    resto = segment[len(prefix):]
    return resto == "" or resto[0].isspace()


def _segment_is_safe(segment: str, extra_safe: Sequence[str] = ()) -> bool:
    seg = segment.strip().lower()
    if not seg:
        return True
    # `cd` no hace nada por sí mismo: a dónde lleva lo juzga `classify_command`,
    # que sitúa la ruta.
    if any(marca in seg for marca in _SUBCOMANDO):
        return False
    if seg == "cd" or _starts_with_word(seg, "cd"):
        return True
    if any(_starts_with_word(seg, s) for s in _ALWAYS_SAFE):
        return True
    return any(_starts_with_word(seg, str(s).strip().lower()) for s in extra_safe if str(s).strip())


def is_always_safe(command: str, extra_safe: Sequence[str] = ()) -> bool:
    """Indica si el comando entero es inocuo: solo si lo es cada segmento.
    `npm test && rm -rf /` no lo es.

    `extra_safe`: prefijos declarados en `permission_rules.json`, comparados por palabra entera.
    """
    segmentos = split_segments(command)
    if not segmentos:
        return False
    return all(_segment_is_safe(s, extra_safe) for s in segmentos)


def command_verb_class(command: str, extra_safe: Sequence[str] = ()) -> str:
    """Clase de acción: `safe`, `escribe`, `system`, `destructive`, `env`, `process` o `plain`.

    `escribe` se juzga por su destino (`_VERBOS_SITUADOS`) y gana a `process`, que no se sitúa.
    """
    if not command:
        return "safe"
    cmd = command.strip().lower()
    escribe = escribe_en_disco(command)
    if is_always_safe(cmd):
        return "escribe" if escribe else "safe"
    if _matches(cmd, _ALWAYS_CRITICAL):
        return "system"
    if _matches(cmd, _FILE_DESTRUCTIVE):
        return "destructive"
    # Va tras lo crítico y lo que borra: declarar `rm` no lo vuelve seguro.
    # Solo se declara lo que solo toca el entorno (`docker ps`, `winget list`).
    if extra_safe and is_always_safe(cmd, extra_safe):
        return "escribe" if escribe else "safe"
    if _matches(cmd, _ENV_MODIFYING):
        return "env"
    if escribe:
        return "escribe"
    if _matches(cmd, _PROCESS):
        return "process"
    return "plain"


# Lo que un comando no deja situar sin ejecutarlo

_CAMBIA_DE_CARPETA = frozenset({"cd", "chdir", "set-location", "sl", "pushd", "push-location"})

_VUELVE_DE_CARPETA = frozenset({"popd", "pop-location"})

_APILA_CARPETA = frozenset({"pushd", "push-location"})

# Un `cd` sin destino lleva a la carpeta del usuario (bash, PowerShell 7).
_A_CASA_SIN_DESTINO = frozenset({"cd", "chdir", "set-location", "sl"})

# Constantes de PowerShell y `$_` (elemento de la tubería, ya situado): no son rutas.
_NO_SON_UN_SITIO = frozenset({"$null", "$true", "$false", "$_", "$psitem"})

# La carpeta actual dicha con una variable (`$PWD`, `${PWD}` o `%CD%`), sola o
# delante de una ruta, es `.` (ver `_sin_carpeta_actual`).
_CARPETA_ACTUAL_RE = re.compile(r"^(?:\$\{pwd\}|\$pwd|%cd%)(?=$|[\\/])", re.IGNORECASE)


def _sin_carpeta_actual(token: str) -> str:
    """`$PWD\\build` -> `.\\build`: la carpeta actual no es una variable a ciegas."""
    return _CARPETA_ACTUAL_RE.sub(".", token, count=1)


def _es_variable(token: str) -> bool:
    """¿El token es una variable de la consola (`$HOME/x`, `%TEMP%\\x`, `$env:X`)?"""
    token = _sin_carpeta_actual(token)
    if len(token) < 2 or token[0] not in "$%":
        return False
    return re.split(r"[.\\/:\[]", token.lower(), maxsplit=1)[0] not in _NO_SON_UN_SITIO


def _destino_de_cd(segmento: str, consola_windows: Optional[bool] = None) -> Optional[str]:
    """Adónde lleva un trozo `cd x` (o `Set-Location -Path x`); None si no es un `cd`."""
    palabras = list(iter_tokens(segmento))
    if not palabras or palabras[0].lower() not in _CAMBIA_DE_CARPETA:
        return None
    destino = next((p for p in palabras[1:]
                    if not p.startswith("-") and not _es_modificador_de_windows(p, consola_windows)), None)
    if destino is None and len(palabras) == 1 and palabras[0].lower() in _A_CASA_SIN_DESTINO:
        return "~"
    return _sin_carpeta_actual(destino) if destino else destino


def _donde_corre(segmentos: Sequence[str], consola_windows: Optional[bool] = None
                 ) -> Iterable[Tuple[str, Optional[str], Tuple[str, ...]]]:
    """Devuelve `(trozo, ciego, pasos)`; `pasos`: los `cd` hasta su carpeta.
    `ciego`: variable de un `cd` sin resolver (`cd $HOME`), o None.
    `popd` sin `pushd` no se mueve: cada comando corre en consola nueva.
    """
    ciego, pasos, pila = None, (), []
    for segmento in segmentos:
        yield segmento, ciego, pasos
        verbo = next(iter_tokens(segmento), "").lower()
        if verbo in _VUELVE_DE_CARPETA:
            if pila:
                ciego, pasos = pila.pop()
            continue
        destino = _destino_de_cd(segmento, consola_windows)
        if destino is None:
            continue
        if verbo in _APILA_CARPETA:
            pila.append((ciego, pasos))
        if _es_variable(destino):
            ciego, pasos = destino, ()
        elif _es_ruta_absoluta(os.path.expanduser(destino)):
            ciego, pasos = None, (destino,)
        elif not ciego:
            pasos += (destino,)


def borra_a_ciegas(command: str, consola_windows: Optional[bool] = None) -> Optional[str]:
    """Objetivo de un borrado que no se puede situar sin ejecutarlo, o None.

    Una variable (`rm -rf $HOME/docs`) no se sitúa hasta que la consola la expande.
    Solo importa en el trozo que borra.
    """
    for segmentos in _lecturas(command):
        for segmento, ciego, _pasos in _donde_corre(segmentos, consola_windows):
            minusculas = segmento.lower()
            if (_destino_de_cd(segmento, consola_windows) is not None
                    or not _matches(minusculas, _FILE_DESTRUCTIVE)):
                continue
            # Tras `git reset` va un commit, no una ruta: lo que arrasa es la carpeta donde
            # corre el comando, así que cuenta como `ciego`.
            argumentos = [] if re.match(r"git\s+reset\b", minusculas) else list(iter_tokens(segmento))[1:]
            variable = next((p for p in argumentos if _es_variable(p)), None)
            if variable or ciego:
                return variable or ciego
    return None


# Reglas del usuario

RULES_FILENAME = "permission_rules.json"


@dataclass(frozen=True)
class PerimeterRules:
    """Lo que el usuario añade al perímetro de fábrica: solo suma, nunca quita.

    La lista blanca no puede pisar lo prohibido: un `comandos_seguros_extra` con
    `rm` vaciaría el perímetro de contenido.
    """

    extra_roots: Tuple[str, ...] = ()
    extra_forbidden: Tuple[str, ...] = ()
    extra_safe: Tuple[str, ...] = ()
    source: Optional[str] = None

    @property
    def is_empty(self) -> bool:
        return not (self.extra_roots or self.extra_forbidden or self.extra_safe)

    def describe(self) -> str:
        if self.is_empty:
            return "Perímetro de fábrica (sin reglas propias)"
        partes = []
        if self.extra_roots:
            partes.append(f"{len(self.extra_roots)} carpeta(s) extra")
        if self.extra_forbidden:
            partes.append(f"{len(self.extra_forbidden)} prohibición(es) extra")
        if self.extra_safe:
            partes.append(f"{len(self.extra_safe)} comando(s) declarado(s) seguro(s)")
        return f"Reglas de {os.path.basename(self.source or RULES_FILENAME)}: " + ", ".join(partes)


def load_perimeter_rules(project_root: str) -> PerimeterRules:
    """Lee `permission_rules.json` de la raíz del proyecto; sin archivo o ilegible,
    usa el perímetro de fábrica.
    """
    import json

    ruta = os.path.join(os.path.abspath(project_root), RULES_FILENAME)
    if not os.path.isfile(ruta):
        return PerimeterRules()

    try:
        with open(ruta, "r", encoding="utf-8") as f:
            datos = json.load(f)
        if not isinstance(datos, dict):
            raise ValueError("el archivo debe contener un objeto JSON")
    except Exception as e:
        logger.warning(f"[Perímetro] No se pudo leer {RULES_FILENAME}: {e}. Se usa el perímetro de fábrica.")
        return PerimeterRules()

    def _lista(clave: str) -> Tuple[str, ...]:
        valor = datos.get(clave) or []
        if isinstance(valor, str):
            valor = [valor]
        return tuple(str(v) for v in valor if str(v).strip())

    def _absolutas(clave: str) -> Tuple[str, ...]:
        return tuple(
            v if os.path.isabs(v) else os.path.abspath(os.path.join(project_root, v))
            for v in _lista(clave)
        )

    return PerimeterRules(
        extra_roots=_absolutas("raices_extra"),
        extra_forbidden=_absolutas("prohibido_extra"),
        extra_safe=_lista("comandos_seguros_extra"),
        source=ruta,
    )
