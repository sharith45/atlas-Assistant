# -*- coding: utf-8 -*-
"""Motor del escritorio: ejecuta agent-desktop y el ayudante del foco.

Nada más debe invocar agent-desktop: solo lo llaman `transporte.py` y `ventanas.py`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import re
import shutil
from rich.console import Console

console = Console()
logger = logging.getLogger("AtlasEscritorio")


# Mirar es libre; actuar pasa por el modo (`escritorio_clasificar`).
# Versión fijada en `ESCRITORIO_VERSION`: otra puede cambiar el JSON.

ESCRITORIO_VERSION = "1.3.1"
ESCRITORIO_INSTALAR = "npm install -g agent-desktop@" + ESCRITORIO_VERSION

# Origen y huella del ejecutable nativo por arquitectura: lo que no coincida no se instala.
ESCRITORIO_PAQUETE = "https://registry.npmjs.org/agent-desktop/-/agent-desktop-" + ESCRITORIO_VERSION + ".tgz"
# Por arquitectura: (nombre dentro del paquete, tamaño en bytes, sha256) del ejecutable.
ESCRITORIO_WINDOWS = {
    "x64": ("package/bin/agent-desktop-win32-x64.exe", 4_037_120,
            "a7ef5e539fb97287a35eb9ed49d3803b4d6bd705bc4106eb28617229f9be679e"),
    "arm64": ("package/bin/agent-desktop-win32-arm64.exe", 3_553_280,
              "d3c93ca08a335b1b3bb1854200e17b639f8c914fabb1f721c8df6814a5cce087"),
}


def escritorio_nombre_en_la_pc(arquitectura: str) -> str:
    """Nombre del ejecutable de agent-desktop en `~/.atlas/escritorio/` de una PC, con la versión
    dentro.
    """
    return f"agent-desktop-{ESCRITORIO_VERSION}-win32-{arquitectura}.exe"

# Órdenes que solo miran o recorren (expandir, contraer, desplazar). No cambian datos
# del usuario y pasan en todos los modos, también en solo lectura.
_ESC_LECTURA = frozenset({
    "snapshot", "find", "get", "is", "screenshot", "wait", "list-windows", "list-apps",
    "list-displays", "list-surfaces", "list-notifications", "status", "permissions", "version",
    "expand", "collapse", "scroll", "scroll-to",
})
# Órdenes que cambian algo en pantalla: pasan por el modo de permisos.
_ESC_ACCION = frozenset({
    "click", "double-click", "triple-click", "right-click", "type", "set-value", "clear", "focus",
    "select", "toggle", "check", "uncheck", "press", "hover", "drag", "mouse-move", "mouse-click",
    "mouse-wheel", "launch", "close-app", "focus-window", "resize-window", "move-window",
    "minimize", "maximize", "restore", "open-system-surface", "dismiss-notification",
    "dismiss-all-notifications", "notification-action", "clipboard-get", "clipboard-set",
    "clipboard-clear", "batch", "close-window", "menu",
})
_ESC_NO_SE_USA = {
    "sandbox": "las máquinas de pruebas no son cosa de este comando",
    "mcp": "Atlas ya le habla por línea de órdenes",
    "session": "las sesiones y las trazas no se usan",
    "trace": "las sesiones y las trazas no se usan",
    "cursor-overlay": "esta versión no lo dibuja en Windows",
    "skills": "su guía ya está en el prompt del agente de escritorio",
    "help": "las órdenes y sus banderas ya las conoce el agente de escritorio",
    "key-down": "no entrega nada; usa `press`",
    "key-up": "no entrega nada; usa `press`",
    "mouse-down": "no entrega nada; usa `mouse-click` o `drag`",
    "mouse-up": "no entrega nada; usa `mouse-click` o `drag`",
}
_ESC_BANDERAS_FUERA = {
    "--session": "las sesiones no se usan",
    "--agent-id": "las sesiones no se usan",
    "--trace": "escribiría en disco una traza con lo que hay en pantalla",
    "--trace-strict": "escribiría en disco una traza con lo que hay en pantalla",
    "--screenshots": "escribiría en disco capturas de cada paso",
    "--screenshot": "escribe un HTML con la captura; para ver la ventana usa la orden `screenshot`",
    "--debug": "escribe un HTML con la captura; para ver la ventana usa la orden `screenshot`",
    "--cdp": "abre un puerto de depuración del programa",
    "--stdin": "el texto va en el argumento `texto`, no en la orden",
    "--out": "el destino lo pone Atlas",
    "--image": "no se leen ficheros a su elección",
    "--file-url": "no se leen ficheros a su elección",
    "--env": "no se cambia el entorno del programa que se abre",
}
# Órdenes que llevan texto (va aparte, en el campo `texto`).
_ESC_CON_TEXTO = frozenset({"set-value", "type", "clipboard-set"})
#: Ventanas de consola: no se manejan por aquí (ni se abren).
_ESC_CONSOLAS = frozenset({
    "cmd", "powershell", "pwsh", "powershell_ise", "windowsterminal", "wt", "conhost", "openconsole",
    "bash", "sh", "zsh", "fish", "wsl", "wslhost", "mintty", "git-bash", "alacritty", "wezterm",
    "wezterm-gui", "kitty", "konsole", "gnome-terminal", "gnome-terminal-server", "xterm", "terminal",
    "iterm", "iterm2", "hyper", "tabby", "warp", "tmux",
})
#: Lo que `launch` no abre: consolas, intérpretes y utilidades cuyo argumento es
#: la acción. Eso tiene su herramienta, con su perímetro.
_ESC_NO_SE_LANZA = _ESC_CONSOLAS | frozenset({
    "wscript", "cscript", "mshta", "rundll32", "regsvr32", "msiexec", "reg", "regedit", "regedt32",
    "python", "pythonw", "python3", "py", "node", "deno", "bun", "ruby", "perl", "php", "java", "javaw",
    "schtasks", "sc", "net", "net1", "netsh", "wmic", "bitsadmin", "certutil", "installutil", "msbuild",
    "forfiles", "at", "taskkill", "shutdown", "format", "diskpart", "bcdedit", "runas", "osascript",
    "sudo", "su", "curl", "wget", "ssh", "scp", "ftp",
})
#: Tope de lo que vuelve al modelo de una lectura.
_ESC_MAX_LINEAS = 380
_ESC_MAX_CARACTERES = 15000
#: Tope del texto que viaja como argumento (la línea de un proceso de Windows
#: admite ~32.000 caracteres).
_ESC_MAX_TEXTO = 20000


def _esc_trocear(texto: str) -> list:
    """Parte la orden en palabras, con comillas simples y dobles.
    No es `shlex` (en POSIX la barra invertida escapa y rompe las rutas de Windows).
    Dentro de comillas dobles, solo `\\"` vale por una comilla.
    """
    palabras, actual, comilla, abierta = [], [], "", False
    i = 0
    while i < len(texto):
        c = texto[i]
        if comilla:
            if c == "\\" and comilla == '"' and i + 1 < len(texto) and texto[i + 1] == '"':
                actual.append('"')
                i += 2
                continue
            if c == comilla:
                comilla = ""
            else:
                actual.append(c)
        elif c in "\"'":
            comilla, abierta = c, True
        elif c.isspace():
            if actual or abierta:
                palabras.append("".join(actual))
                actual, abierta = [], False
        else:
            actual.append(c)
        i += 1
    if comilla:
        raise ValueError("hay unas comillas sin cerrar")
    if actual or abierta:
        palabras.append("".join(actual))
    return palabras


def escritorio_argv(orden) -> tuple:
    """Convierte `orden` (texto o lista) en `(argv, error)`; no valida: eso lo hace
    `escritorio_clasificar`. El argv no lleva el nombre del programa ni `-v`.
    """
    if isinstance(orden, (list, tuple)):
        argv = [str(a) for a in orden if a is not None]
    else:
        texto = str(orden or "").strip()
        if not texto:
            return [], ("[ERROR] Falta `orden`: la orden de agent-desktop sin el nombre del programa, "
                        "por ejemplo `list-windows` o `snapshot --app Notepad.exe -i --compact`.")
        try:
            argv = _esc_trocear(texto)
        except ValueError as e:
            return [], f"[ERROR] No pude leer la orden: {e}. Los nombres con espacios van entre comillas dobles."
    while argv and _esc_base(argv[0]) in ("agent-desktop", "npx"):
        argv = argv[1:]
    argv = [a for a in argv if a not in ("-v", "--verbose")]
    if not argv:
        return [], "[ERROR] La orden llegó vacía."
    return argv, None


def _esc_sub(argv: list) -> tuple:
    """`(índice, orden)` de la primera palabra que es una orden conocida, o `(-1, "")`."""
    for i, palabra in enumerate(argv):
        if palabra in _ESC_LECTURA or palabra in _ESC_ACCION or palabra in _ESC_NO_SE_USA:
            return i, palabra
    return -1, ""


def _esc_valor(argv: list, bandera: str) -> str:
    """El valor de `--bandera valor` o `--bandera=valor`, o ""."""
    for i, palabra in enumerate(argv):
        if palabra == bandera and i + 1 < len(argv):
            return argv[i + 1]
        if palabra.startswith(bandera + "="):
            return palabra.split("=", 1)[1]
    return ""


def _esc_base(programa: str) -> str:
    """`C:\\Windows\\notepad.exe` -> `notepad`: el nombre con que se compara un programa."""
    return re.split(r"[\\/]", str(programa or "").strip().strip('"'))[-1].lower().removesuffix(".exe")


# Banderas que llevan un valor detrás. Sirve para separar los argumentos de la orden
# (ref, texto, tecla) de los valores de las banderas.
_ESC_CON_VALOR = frozenset({
    "--app", "--window-id", "--root", "--surface", "--max-depth", "--timeout-ms", "--timeout", "--wait-timeout",
    "--wait-for", "--wait-for-gone", "-w", "--role", "--name", "--value", "--text", "--description", "--native-id",
    "--limit", "--property", "--direction", "--amount", "--from", "--to", "--from-xy", "--to-xy", "--xy", "--x",
    "--y", "--dx", "--dy", "--button", "--modifiers", "--interval-ms", "--format", "--width", "--height",
    "--predicate", "--action", "--event", "--element", "--window", "--screen", "--arg", "--cwd", "--drop-delay",
    "--duration", "--expected-app", "--expected-title", "--wait-for-scope",
})


def _esc_posicionales(argv: list, desde: int) -> list:
    """Posicionales de la orden que empieza en `argv[desde]`, sin banderas ni sus valores. `--count`
    lleva número en unas órdenes y en otras no: solo se salta lo que va detrás si es número.
    """
    fuera, i = [], desde + 1
    while i < len(argv):
        palabra = argv[i]
        if palabra == "--":
            fuera += argv[i + 1:]
            break
        if palabra in _ESC_CON_VALOR or (palabra == "--count" and i + 1 < len(argv) and argv[i + 1].isdigit()):
            i += 2
            continue
        if not palabra.startswith("-"):
            fuera.append(palabra)
        i += 1
    return fuera


def _esc_lanzado(resto: list) -> tuple:
    """`(programa, argumentos)` de un `launch`: lo que se va a abrir y con qué."""
    programa, argumentos, i = "", [], 0
    con_valor = ("--timeout", "--cwd", "--wait-for", "--wait-for-gone", "--wait-timeout", "-w")
    while i < len(resto):
        palabra = resto[i]
        if palabra == "--arg" and i + 1 < len(resto):
            argumentos.append(resto[i + 1])
            i += 2
            continue
        if palabra.startswith("--arg="):
            argumentos.append(palabra.split("=", 1)[1])
        elif palabra in con_valor:
            i += 1
        elif not palabra.startswith("-") and not programa:
            programa = palabra
        i += 1
    return programa, argumentos


def _esc_entradas_de_lote(argv: list, desde: int) -> tuple:
    """`(entradas, error)` del JSON de un `batch`."""
    crudo = next((a for a in argv[desde + 1:] if a.lstrip().startswith("[")), "")
    if not crudo:
        return [], ("[ERROR] `batch` lleva una lista JSON entre comillas simples: "
                    "batch '[{\"command\": \"click\", \"args\": {\"ref_id\": \"@s…:e1\"}}]' --stop-on-error")
    try:
        entradas = json.loads(crudo)
    except Exception as e:
        return [], f"[ERROR] El JSON de `batch` no se pudo leer ({e})."
    if not isinstance(entradas, list) or not entradas or not all(isinstance(e, dict) for e in entradas):
        return [], "[ERROR] El JSON de `batch` tiene que ser una lista de objetos {\"command\", \"args\"}."
    return entradas, None


def escritorio_clasificar(argv: list) -> dict:
    """Clasifica una orden de `escritorio`: devuelve `{sub, clase, error, headed, linea, apps,
    refs}`. `clase` es `lectura`, `accion` (pasa por el modo) o `critica` (pide permiso siempre).
    """
    juicio = {"sub": "", "clase": "", "error": None, "headed": False, "linea": "", "apps": [], "refs": [],
              "foco": False}
    indice, sub = _esc_sub(argv)
    if not sub:
        juicio["error"] = (f"[ERROR] No reconozco la orden «{' '.join(argv)[:80]}». Las de mirar: "
                           f"{', '.join(sorted(_ESC_LECTURA))}. Las de actuar: {', '.join(sorted(_ESC_ACCION))}.")
        return juicio
    juicio["sub"] = sub
    if sub in _ESC_NO_SE_USA:
        juicio["error"] = f"[ERROR] `{sub}` no se usa desde Atlas: {_ESC_NO_SE_USA[sub]}."
        return juicio
    banderas = {a.split("=", 1)[0] for a in argv if a.startswith("--")}
    for bandera in sorted(banderas & set(_ESC_BANDERAS_FUERA)):
        juicio["error"] = f"[ERROR] `{bandera}` no se acepta: {_ESC_BANDERAS_FUERA[bandera]}."
        return juicio
    juicio["headed"] = "--headed" in banderas
    juicio["refs"] = [a for a in argv if a.startswith("@")]
    if _esc_valor(argv, "--app"):
        juicio["apps"].append(_esc_valor(argv, "--app"))
    clase = "lectura" if sub in _ESC_LECTURA else "accion"
    critica = "--force" in banderas

    if sub == "launch":
        programa, argumentos = _esc_lanzado(argv[indice + 1:])
        if not programa:
            juicio["error"] = "[ERROR] `launch` necesita el programa: `launch notepad` o su ruta completa."
            return juicio
        if _esc_base(programa) in _ESC_NO_SE_LANZA:
            juicio["error"] = (f"[ERROR] `{_esc_base(programa)}` no se abre por el escritorio: es una consola o un "
                               f"intérprete. Lo que quieras ejecutar va por `execute_command`.")
            return juicio
        juicio["apps"].append(programa)
        juicio["linea"] = " ".join([programa] + [f'"{a}"' if re.search(r"\s", a) else a for a in argumentos])
    elif sub == "batch":
        entradas, error = _esc_entradas_de_lote(argv, indice)
        if error:
            juicio["error"] = error
            return juicio
        clase = "lectura"
        for entrada in entradas:
            orden = str(entrada.get("command") or "")
            args = entrada.get("args") if isinstance(entrada.get("args"), dict) else {}
            if orden == "batch" or orden in _ESC_NO_SE_USA or not (orden in _ESC_LECTURA or orden in _ESC_ACCION):
                juicio["error"] = f"[ERROR] `batch` no puede llevar la orden «{orden}»."
                return juicio
            prohibidas = sorted(k for k in list(args) + [k for k in entrada if k not in ("command", "args")]
                                if "--" + str(k).replace("_", "-") in _ESC_BANDERAS_FUERA)
            if prohibidas:
                juicio["error"] = f"[ERROR] `batch` no acepta `{prohibidas[0]}` en una entrada."
                return juicio
            if orden == "launch":
                juicio["error"] = "[ERROR] `launch` va solo, no dentro de un `batch`: se juzga aparte."
                return juicio
            if orden in _ESC_ACCION:
                clase = "accion"
            if orden in _ESC_TOMAN_EL_FOCO or args.get("headed"):
                juicio["foco"] = True
            if args.get("force"):
                critica = True
            if args.get("app"):
                juicio["apps"].append(str(args["app"]))
            juicio["refs"] += [str(v) for v in args.values() if isinstance(v, str) and v.startswith("@")]
    elif sub == "screenshot":
        # Sin nombre, la captura solo la ve el modelo y cuenta como mirar; con nombre se guarda en
        # disco y pasa por el modo.
        if _esc_posicionales(argv, indice):
            clase = "accion"
    # Lo que necesita la ventana delante, o el teclado y el ratón reales, pide permiso
    # siempre, en cualquier modo.
    if juicio["headed"] or sub in _ESC_TOMAN_EL_FOCO:
        juicio["foco"] = True
    if sub in ("press", "type") and not (juicio["refs"] or _esc_valor(argv, "--app")
                                         or _esc_valor(argv, "--window-id")):
        juicio["error"] = (f"[ERROR] `{sub}` sin destino cae en la ventana que el usuario tiene delante: di a "
                           f"cuál va, con `--window-id w-…`.")
        return juicio
    if sub == "menu" and not (juicio["refs"] and [a for a in _esc_posicionales(argv, indice)
                                                  if not a.startswith("@")]):
        juicio["error"] = '[ERROR] `menu` necesita el menú y la opción: `menu @ref-del-menú "Guardar como"`.'
        return juicio
    if sub == "close-window" and not _esc_hwnd(_esc_valor(argv, "--window-id")):
        juicio["error"] = "[ERROR] `close-window` necesita la ventana: `close-window --window-id w-…`."
        return juicio
    juicio["clase"] = "critica" if (critica or juicio["foco"]) else clase
    return juicio


def _esc_memoria(orch) -> dict:
    """Memoria de la misión: de qué ventana es cada lectura y qué es cada ref.
    Sirve para nombrar lo que se va a pulsar y para no manejar una consola.
    """
    memoria = getattr(orch, "_escritorio", None)
    if not isinstance(memoria, dict):
        memoria = {"lecturas": {}, "avisado": False}
        try:
            orch._escritorio = memoria
        except Exception:
            pass
    return memoria


def _esc_anotar(memoria: dict, lectura: str, app: str, titulo: str, refs: dict, ventana: str = "") -> None:
    if not lectura or not isinstance(memoria, dict):
        return
    lecturas = memoria.setdefault("lecturas", {})
    previa = lecturas.pop(lectura, None) or {"app": "", "titulo": "", "refs": {}}
    previa["app"] = app or previa["app"]
    previa["titulo"] = titulo or previa["titulo"]
    previa["ventana"] = ventana or previa.get("ventana") or ""
    previa["refs"].update(refs or {})
    lecturas[lectura] = previa
    while len(lecturas) > 24:
        lecturas.pop(next(iter(lecturas)))


def _esc_recordar_ventanas(memoria, ventanas) -> None:
    """Guarda el proceso de cada ventana vista en la misión.
    `find --window-id` no trae el proceso: sin él no se sabe si una ref es de consola o de Excel.
    """
    if not isinstance(memoria, dict):
        return
    mapa = memoria.setdefault("ventanas", {})
    for v in ventanas or []:
        if isinstance(v, dict) and v.get("id"):
            mapa.pop(str(v["id"]), None)
            mapa[str(v["id"])] = str(v.get("app_name") or "")
    while len(mapa) > 120:
        mapa.pop(next(iter(mapa)))


async def _esc_aprender_ventana(memoria, argv: list, correr) -> None:
    """Averigua el programa de una ventana nueva (`find --window-id`) antes de anotarla.
    Solo se pregunta la primera vez que aparece ese id.
    """
    ventana = _esc_valor(argv, "--window-id")
    if (not ventana or _esc_valor(argv, "--app") or not isinstance(memoria, dict)
            or ventana in (memoria.get("ventanas") or {})):
        return
    try:
        _esc_recordar_ventanas(memoria, await _esc_ventanas(correr))
    except Exception:
        pass


def _esc_de_ref(ref: str, memoria) -> tuple:
    """`(app, título, rol, nombre)` de una ref ya leída en esta misión; vacíos si no consta."""
    hallado = re.match(r"^@([^:]+):(e\d+)$", str(ref or "").strip())
    if not hallado or not isinstance(memoria, dict):
        return "", "", "", ""
    lectura = (memoria.get("lecturas") or {}).get(hallado.group(1)) or {}
    rol, nombre = (lectura.get("refs") or {}).get(hallado.group(2)) or ("", "")
    return lectura.get("app") or "", lectura.get("titulo") or "", rol, nombre


def _esc_apps_objetivo(juicio: dict, memoria) -> list:
    """Los programas a los que apunta la orden: los que nombra y los de sus refs."""
    apps = list(juicio.get("apps") or [])
    for ref in juicio.get("refs") or []:
        app = _esc_de_ref(ref, memoria)[0]
        if app:
            apps.append(app)
    return apps


# En Excel, escribir una celda por accesibilidad no llega a la hoja aunque responda «hecho».
# Leer sí funciona; por eso se frena antes de enviar.
_ESC_TITULO_DE_EXCEL = re.compile(r"[-–—]\s*Excel\s*$", re.IGNORECASE)
_ESC_AVISO_CELDA = (
    "[ERROR] En Excel una celda no se escribe por el escritorio: `set-value` contesta «hecho» y la hoja se queda "
    "como estaba (medido contra el propio Excel). LEERLA sí se puede. Para ESCRIBIR usa la automatización de "
    "Excel, que trabaja de fondo sobre el libro que él tiene abierto, con `execute_command`:\n"
    "$xl=[Runtime.InteropServices.Marshal]::GetActiveObject('Excel.Application'); $h=$xl.ActiveSheet; "
    "$h.Range('__CELDA__').Value2='lo que va en la celda'; $h.Range('__CELDA__').Text\n"
    "Lo último devuelve lo que quedó en la celda: esa es tu comprobación. Una fórmula va en `.Formula='=B3*2'`. "
    "No guardes ni cierres su libro si no lo pidió.")


def _esc_celda_de_excel(ref: str, memoria) -> str:
    """Nombre de la celda (`B2`) si la ref es de una hoja de Excel; vacío si no. Un `find` no trae
    el proceso, solo el título de la ventana: se reconoce por cualquiera de los dos.
    """
    app, titulo, rol, nombre = _esc_de_ref(ref, memoria)
    if rol != "cell" or not (_esc_base(app) == "excel" or _ESC_TITULO_DE_EXCEL.search(titulo or "")):
        return ""
    return nombre if re.fullmatch(r"[A-Za-z]{1,3}[0-9]{1,7}", nombre or "") else "B2"


def escritorio_juzgar(orden, memoria=None) -> tuple:
    """Devuelve `(argv, juicio)` de una orden, con lo que la puede rechazar.
    La puerta de permisos la usa para no pedir permiso por una orden que se rechazaría.
    """
    argv, error = escritorio_argv(orden)
    if error:
        return [], {"sub": "", "clase": "", "error": error, "headed": False, "linea": "", "apps": [], "refs": [],
                    "foco": False}
    juicio = escritorio_clasificar(argv)
    if not juicio["error"] and juicio["clase"] != "lectura":
        # La ventana de un `--window-id` también cuenta: su programa sale de `list-windows`.
        duenas = [((memoria or {}).get("ventanas") or {}).get(_esc_valor(argv, "--window-id"), "")] if isinstance(
            memoria, dict) else []
        consola = next((a for a in _esc_apps_objetivo(juicio, memoria) + duenas
                        if a and _esc_base(a) in _ESC_CONSOLAS), "")
        if consola:
            juicio["error"] = (f"[ERROR] `{_esc_base(consola)}` es una consola: no se maneja por el escritorio. Lo "
                               f"que quieras ejecutar va por `execute_command`, que es quien tiene su perímetro y "
                               f"sus permisos.")
    if not juicio["error"] and not juicio.get("foco") and juicio["sub"] in _ESC_ACTIVAN and isinstance(memoria, dict):
        # Traer un programa delante le quita el teclado un instante, aunque el vigía lo devuelva.
        # Por eso se pregunta antes. El mensaje directo no lo trae.
        ventana = _esc_objetivo(argv, juicio, memoria)
        sonda = (memoria.get("sondeos") or {}).get(str(ventana)) or {}
        if ventana and (sonda.get("chromium") or str(ventana) in (memoria.get("se_ponen_delante") or [])):
            rol = _esc_de_ref((juicio.get("refs") or [""])[0], memoria)[2]
            por_mensaje = ((juicio["sub"] in ("set-value", "clear") and sonda.get("campos"))
                           or (juicio["sub"] == "click" and rol == "button" and sonda.get("botones")))
            if not por_mensaje:
                juicio.update({"foco": True, "asoma": True, "clase": "critica"})
    if not juicio["error"] and (juicio["sub"] in ("set-value", "clear")
                                or (juicio["sub"] == "type" and not juicio["headed"])):
        celda = next((c for c in (_esc_celda_de_excel(r, memoria) for r in juicio.get("refs") or []) if c), "")
        if celda:
            juicio["error"] = _ESC_AVISO_CELDA.replace("__CELDA__", celda)
    return argv, juicio


def escritorio_describir(argv: list, texto, memoria=None) -> str:
    """Describe la orden en texto para el usuario, que la lee al pedirle permiso."""
    juicio = escritorio_clasificar(argv)
    sub = juicio.get("sub") or (argv[0] if argv else "")
    ref = (juicio.get("refs") or [""])[0]
    app, titulo, rol, nombre = _esc_de_ref(ref, memoria)
    app = app or (juicio.get("apps") or [""])[0]
    que = (f"{rol} «{nombre}»" if nombre else rol) or (ref or "")
    donde = f" en {titulo or app}" if (titulo or app) else ""
    escrito = " ".join(str(texto or "").split())
    escrito = f": «{escrito[:80]}{'…' if len(escrito) > 80 else ''}»" if escrito else ""
    indice, _ = _esc_sub(argv)
    resto = [a for a in _esc_posicionales(argv, indice) if not a.startswith("@")] if indice >= 0 else []
    if sub == "launch":
        frase = f"abrir el programa: {juicio.get('linea') or (resto[0] if resto else '')}"
    elif sub == "close-app":
        frase = f"cerrar el programa {resto[0] if resto else app}" + (" A LA FUERZA (se pierde lo no guardado)"
                                                                     if "--force" in argv else "")
    elif sub == "menu":
        frase = f"abrir el menú {que}{donde} y pulsar «{' '.join(resto)[:60]}»"
    elif sub == "close-window":
        cual = _esc_valor(argv, "--window-id")
        duena = ((memoria or {}).get("ventanas") or {}).get(cual, "") if isinstance(memoria, dict) else ""
        frase = f"cerrar la ventana {cual}" + (f" de {duena}" if duena else "")
    elif sub in ("set-value", "type"):
        frase = f"escribir en {que}{donde}{escrito or (': «' + ' '.join(resto)[:80] + '»' if resto else '')}"
    elif sub == "press":
        frase = f"pulsar la tecla {resto[0] if resto else ''}{donde}" + (" (atajo protegido, con --force)"
                                                                        if "--force" in argv else "")
    elif sub in ("click", "double-click", "triple-click", "right-click"):
        frase = {"click": "pulsar", "double-click": "doble clic en", "triple-click": "triple clic en",
                 "right-click": "clic derecho en"}[sub] + f" {que}{donde}"
    elif sub in ("check", "uncheck", "toggle", "select", "clear", "focus"):
        frase = {"check": "marcar", "uncheck": "desmarcar", "toggle": "conmutar", "select": "elegir en",
                 "clear": "vaciar", "focus": "poner el foco en"}[sub] + f" {que}{donde}" + (
                     f": «{' '.join(resto)[:60]}»" if sub == "select" and resto else "")
    elif sub == "screenshot":
        frase = (f"guardar una captura de {app or 'la pantalla'} como «{resto[0] if resto else ''}» en la carpeta "
                 f"de la misión")
    elif sub in ("clipboard-set", "clipboard-clear", "clipboard-get"):
        frase = {"clipboard-set": "poner en el portapapeles", "clipboard-clear": "vaciar el portapapeles",
                 "clipboard-get": "leer el portapapeles"}[sub] + escrito
    else:
        frase = " ".join(argv)[:160]
    if memoria is not None and escritorio_juzgar(" ".join(
            a if not re.search(r"\s", a) else '"' + a + '"' for a in argv), memoria)[1].get("asoma"):
        return ("Escritorio · " + frase + " · ⚠️ ese programa se pone DELANTE un instante al manejarlo: lo que "
                "él teclee en ese momento puede caer ahí")
    if sub == "focus-window":
        cual = _esc_valor(argv, "--window-id") or _esc_valor(argv, "--app") or _esc_valor(argv, "--title")
        return f"Escritorio · traer al frente la ventana {cual} · ⚠️ se queda DELANTE de lo que él esté haciendo"
    return "Escritorio · " + frase + (
        " · ⚠️ le QUITA el teclado y el ratón un momento (el foco vuelve a su ventana al acabar)"
        if juicio.get("foco") else "")


# Salida de agent-desktop

def _esc_txt(valor, tope: int = 80) -> str:
    """Texto de pantalla en una línea, sin las marcas de fallo que lee el orquestador.
    Un texto de pantalla no cuenta como una herramienta que falló.
    """
    texto = " ".join(str(valor if valor is not None else "").split())
    texto = texto.replace("❌", "✖").replace("FALLO:", "FALLO :")
    return texto if len(texto) <= tope else texto[:tope - 1] + "…"


_ESC_MARCAS = (("SetValue", "✎"), ("Expand", "▸"), ("Scroll", "↕"))
_ESC_LEYENDA = {"✎": "✎ admite set-value", "▸": "▸ se abre con expand", "↕": "↕ se desplaza con scroll"}
# Envoltorios sin nombre propio: sus hijos suben un nivel.
_ESC_ENVOLTORIOS = frozenset({"group", "generic", "unknown", "pane", "panel", "custom"})


def _esc_arbol(nodo: dict, nivel: int, lineas: list, refs: dict, marcas: set) -> None:
    if not isinstance(nodo, dict):
        return
    rol = str(nodo.get("role") or "?")
    nombre, valor, ref = nodo.get("name"), nodo.get("value"), str(nodo.get("ref_id") or "")
    dentro = nodo.get("children_count")
    hijos = nodo.get("children") or []
    hueco = (rol in _ESC_ENVOLTORIOS and not nombre and not ref and valor in (None, "") and not dentro)
    if not hueco:
        partes = [rol]
        if nombre:
            partes.append(f'"{_esc_txt(nombre, 70)}"')
        if valor not in (None, "") and _esc_txt(valor, 60) != _esc_txt(nombre, 60):
            partes.append(f'= "{_esc_txt(valor, 60)}"')
        estados = [str(e) for e in (nodo.get("states") or [])]
        if estados:
            partes.append("(" + ", ".join(estados) + ")")
        for accion, marca in _ESC_MARCAS:
            if accion in (nodo.get("available_actions") or []):
                partes.append(marca)
                marcas.add(marca)
        if dentro:
            partes.append(f"[{dentro} dentro: ábrelo con snapshot --root]")
        if nodo.get("subtree_truncated"):
            partes.append("[cortado]")
        if ref:
            partes.append(ref)
            corto = ref.split(":")[-1]
            refs[corto] = (rol, _esc_txt(nombre, 60) if nombre else "")
        lineas.append("  " * nivel + " ".join(partes))
        nivel += 1
    for hijo in hijos:
        _esc_arbol(hijo, nivel, lineas, refs, marcas)


def _esc_recortar(lineas: list) -> list:
    fuera, total = [], 0
    for i, linea in enumerate(lineas):
        total += len(linea) + 1
        if i >= _ESC_MAX_LINEAS or total > _ESC_MAX_CARACTERES:
            fuera.append(f"… ({len(lineas) - i} líneas más no caben. Lee por partes: `snapshot --skeleton` y luego "
                         f"`--root` sobre la rama, o busca con `find`.)")
            break
        fuera.append(linea)
    return fuera


def _esc_lectura(datos: dict, memoria) -> str:
    """Un `snapshot` (o lo que traiga `tree`) como texto, y sus refs a la memoria."""
    lectura = str(datos.get("snapshot_id") or "")
    ventana = datos.get("window") if isinstance(datos.get("window"), dict) else {}
    arbol = datos.get("tree") if isinstance(datos.get("tree"), dict) else {}
    app = str(datos.get("app") or ventana.get("app_name") or "")
    titulo = str(ventana.get("title") or (arbol.get("name") if arbol.get("role") == "window" else "") or "")
    lineas, refs, marcas = [], {}, set()
    _esc_arbol(arbol, 0, lineas, refs, marcas)
    _esc_anotar(memoria, lectura, app, titulo, refs, str(ventana.get("id") or ""))
    cabecera = "🪟 " + " · ".join(p for p in (
        f"«{_esc_txt(titulo, 90)}»" if titulo else "", app, str(ventana.get("id") or ""),
        f"lectura {lectura}" if lectura else "", f"{datos.get('ref_count', len(refs))} refs") if p)
    avisos = []
    if datos.get("complete") is False or datos.get("truncated"):
        avisos.append("⚠️ Lectura INCOMPLETA: el programa tardó en contestar. Repite con `--timeout-ms 15000` o abre "
                      "una rama con `--root`.")
    if datos.get("identity_unproven"):
        avisos.append("⚠️ Estas refs no quedaron probadas (no dio tiempo a leer la ventana entera): repite la "
                      "lectura con más `--timeout-ms` antes de actuar.")
    if datos.get("gone"):
        avisos.append("Lo que se esperaba que desapareciera ya no está.")
    if not lineas:
        avisos.append("(Sin elementos. Si el programa es Chromium o Electron, tarda en exponer su árbol: repite con "
                      "`--timeout-ms 30000`. Si está minimizado, `restore --app` y vuelve a leer.)")
    leyenda = " · ".join(_ESC_LEYENDA[m] for m in ("✎", "▸", "↕") if m in marcas)
    return "\n".join([cabecera] + avisos + _esc_recortar(lineas) + ([leyenda] if leyenda else []))


def _esc_hallazgos(datos: dict, memoria, argv: list) -> str:
    """Un `find` como texto."""
    if "count" in datos and "matches" not in datos:
        return f"🔎 {datos.get('count')} coincidencia(s)."
    lectura = str(datos.get("snapshot_id") or "")
    hallados = datos.get("matches") or []
    # Lo que tiene ref va delante. Un `--text` devuelve además cada antepasado cuyo texto
    # lo contiene; de esos, sin ref, bastan unos pocos.
    refs, con_ref, sin_ref = {}, [], []
    for h in hallados[:200]:
        if not isinstance(h, dict):
            continue
        partes = [str(h.get("role") or "?")]
        if h.get("name"):
            partes.append(f'"{_esc_txt(h.get("name"), 70)}"')
        if h.get("value") not in (None, ""):
            partes.append(f'= "{_esc_txt(h.get("value"), 60)}"')
        if h.get("states"):
            partes.append("(" + ", ".join(str(e) for e in h["states"]) + ")")
        ref = str(h.get("ref_id") or "")
        if ref:
            partes.append(ref)
            refs[ref.split(":")[-1]] = (str(h.get("role") or ""), _esc_txt(h.get("name"), 60) if h.get("name") else "")
        else:
            caja = h.get("bounds") if isinstance(h.get("bounds"), dict) else None
            partes.append("(solo texto, sin ref" + (
                f"; en x={int(caja.get('x', 0))}, y={int(caja.get('y', 0))}" if caja else "") + ")")
        camino = [str(p) for p in (h.get("path") or [])][-2:]
        if camino:
            partes.append("— en " + " > ".join(_esc_txt(p, 40) for p in camino))
        (con_ref if ref else sin_ref).append("  " + " ".join(partes))
    lineas = con_ref[:60] + sin_ref[:(3 if con_ref else 12)]
    app = _esc_valor(argv, "--app") or str(((memoria or {}).get("ventanas") or {}).get(
        _esc_valor(argv, "--window-id"), "") if isinstance(memoria, dict) else "")
    primera = next((str(p) for h in hallados if isinstance(h, dict) for p in (h.get("path") or [])[:1]), "")
    titulo = primera.split(":", 1)[1] if primera.startswith("window:") else ""
    _esc_anotar(memoria, lectura, app, titulo, refs, _esc_valor(argv, "--window-id"))
    total = datos.get("total_matches", len(hallados))
    cabecera = f"🔎 {total} coincidencia(s)" + (f" · lectura {lectura}" if lectura else "")
    if datos.get("truncated") or total > len(lineas):
        cabecera += f" (se enseñan {len(lineas)}: afina con --role, --name y --exact)"
    if not hallados and datos.get("roles_present"):
        lineas.append("  Nada con ese filtro. Los roles que hay en esa ventana: "
                      + ", ".join(str(r) for r in datos["roles_present"]) + ".")
    return "\n".join([cabecera] + lineas)


def _esc_ventana(v: dict) -> str:
    marcas = [m for m, si in (("con el foco", v.get("is_focused")), ("MINIMIZADA: `restore` antes de leerla",
                                                                    v.get("minimized")),
                              ("sin accesibilidad", v.get("accessible") is False)) if si]
    return (f"  {v.get('id')} · {v.get('app_name')} · «{_esc_txt(v.get('title'), 90)}»"
            + (f" ({'; '.join(marcas)})" if marcas else ""))


def _esc_plano(valor, nivel: int = 0, tope: int = 40) -> list:
    """Cualquier otro `data`, en líneas `clave: valor` (sin el ruido de tiempos internos)."""
    lineas = []
    sangria = "  " * (nivel + 1)
    if isinstance(valor, dict):
        for clave, v in valor.items():
            if clave in ("auto_wait", "process_instance", "pid", "steps", "activation", "next"):
                continue
            if isinstance(v, (dict, list)) and v and nivel < 2:
                lineas.append(f"{sangria}{clave}:")
                lineas += _esc_plano(v, nivel + 1, tope)
            else:
                lineas.append(f"{sangria}{clave}: {_esc_txt(json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v, 200)}")
    elif isinstance(valor, list):
        for v in valor[:tope]:
            if isinstance(v, (dict, list)) and nivel < 2:
                lineas.append(f"{sangria}-")
                lineas += _esc_plano(v, nivel + 1, tope)
            else:
                lineas.append(f"{sangria}- {_esc_txt(json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v, 200)}")
        if len(valor) > tope:
            lineas.append(f"{sangria}… ({len(valor) - tope} más)")
    else:
        lineas.append(f"{sangria}{_esc_txt(valor, 400)}")
    return lineas


_ESC_ENTREGA = {
    "delivered_verified": "hecho y comprobado",
    "delivered_unverified": "enviado, SIN comprobar: vuelve a leer antes de darlo por hecho",
    "not_delivered": "no hizo falta (ya estaba así) o no se envió nada",
    "delivery_uncertain": "no se sabe si llegó: lee el estado antes de repetir",
}


def _esc_superficies(superficies) -> str:
    vistas, fuera = set(), []
    for s in superficies or []:
        if not isinstance(s, dict):
            continue
        clave = (s.get("id"), s.get("type") if s.get("type") != "focused" else "window")
        if s.get("type") == "focused" or clave in vistas:
            continue
        vistas.add(clave)
        fuera.append(f"{s.get('type')} «{_esc_txt(s.get('title'), 60)}»" + (f" {s.get('id')}" if s.get("id") else "")
                     + (f" ({s.get('item_count')} elementos)" if s.get("item_count") else ""))
    return "; ".join(fuera)


def _esc_hecho(sub: str, datos: dict, memoria, argv: list) -> str:
    """El resultado de una acción: qué se hizo, si quedó comprobado y qué hay abierto ahora."""
    entrega = (datos.get("disposition") or {}).get("delivery") or ""
    ref = next((a for a in argv if a.startswith("@")), "")
    app, titulo, rol, nombre = _esc_de_ref(ref, memoria)
    sobre = (f" sobre {rol} «{nombre}»" if nombre else (f" sobre {rol}" if rol else "")) + (
        f" ({titulo or app})" if (titulo or app) else "")
    lineas = [f"{sub}{sobre} → {_ESC_ENTREGA.get(entrega, entrega or 'hecho')}"]
    despues = datos.get("post_state") if isinstance(datos.get("post_state"), dict) else {}
    if despues:
        trozos = []
        if despues.get("value") not in (None, ""):
            trozos.append(f'valor "{_esc_txt(despues.get("value"), 120)}"')
        if despues.get("states"):
            trozos.append("estados: " + ", ".join(str(e) for e in despues["states"]))
        if trozos:
            lineas.append("  ahora: " + " · ".join(trozos))
    abiertas = _esc_superficies(datos.get("surfaces"))
    if abiertas:
        lineas.append("  ventanas y superficies ahora: " + abiertas
                      + ". Si se abrió algo nuevo (un menú, un diálogo), léelo con `snapshot --window-id <id>` "
                        "o `--surface`.")
    return "\n".join(lineas)


def _esc_fallo(sub: str, error: dict) -> str:
    """Traduce el error de agent-desktop: qué pasó, si puede repetir tal cual
    y por dónde seguir.
    """
    codigo = str(error.get("code") or "ERROR")
    detalles = error.get("details") if isinstance(error.get("details"), dict) else {}
    disposicion = error.get("disposition") if isinstance(error.get("disposition"), dict) else {}
    seguro = disposicion.get("retry") == "safe"
    pistas = {
        "STALE_REF": "La ventana cambió y esa ref ya no vale: vuelve a leer (snapshot o find) y usa la nueva.",
        "SNAPSHOT_NOT_FOUND": "Esa lectura caducó: vuelve a leer y usa las refs nuevas.",
        "AMBIGUOUS_TARGET": ("Hay más de un candidato. Si es una app con varias ventanas, mira `list-windows --app` "
                             "y repite con `--window-id`; si son dos controles idénticos, actúa sobre uno que sea "
                             "único en la ventana."),
        "APP_NOT_FOUND": ("Ese programa no está abierto con ese nombre de proceso. Lo seguro es el `--window-id` de "
                          "`list-windows`, que vale para cualquier programa; si no está abierto, `launch \"Su nombre\"`."),
        "WINDOW_NOT_FOUND": "No hay esa ventana o superficie: mira `list-windows` y `list-surfaces --app`.",
        "POLICY_DENIED": ("Esa orden necesita entrada física (`--headed`), que mueve su ratón o le quita el foco: "
                          "úsala solo si no hay otro camino (para escribir, `set-value` no la necesita)."),
        "PERM_DENIED": ("Windows no deja tocar esa ventana: corre con más privilegios que Atlas (como "
                        "administrador). Se puede leer, no manejar: díselo al usuario."),
        "ACTION_NOT_SUPPORTED": "Ese elemento no admite esa orden: mira sus marcas en la lectura y usa otra.",
        "ELEMENT_NOT_FOUND": "Ese elemento no está: vuelve a leer la ventana.",
        "APP_UNRESPONSIVE": "El programa no contesta: espera con `wait` y vuelve a leer antes de repetir nada.",
        "PLATFORM_NOT_SUPPORTED": "Esta versión no hace eso en este sistema: busca otro camino.",
    }
    # La salida depende de la orden: no hallar un programa al abrirlo no es lo mismo que al leerlo.
    propias = {
        ("APP_NOT_FOUND", "launch"): (
            "No hay un programa con ese nombre ni en el menú Inicio ni en Windows. Mira cómo se llama de verdad con "
            "`execute_command`: `Get-StartApps | Where-Object Name -like '*parte*'`, y repite `launch \"Nombre "
            "exacto\"`; o da la ruta completa de su .exe."),
        ("APP_NOT_FOUND", "press"): (
            "`press --app` no encuentra ese programa (pasa con las apps de la Tienda). Trae su ventana al frente con "
            "`focus-window --window-id w-…` y manda `press` sin `--app`; o mejor, pulsa el control de la ventana que "
            "hace lo mismo."),
        ("ACTION_NOT_SUPPORTED", "set-value"): (
            "Ese elemento no admite escritura directa. Si es el campo correcto, escribe con teclas de verdad: "
            "`--headed type @ref` y el texto en `texto` (le quita el foco un momento); o pégalo: `clipboard-set` con el "
            "texto, `--headed click @ref` y `press ctrl+v`."),
        ("ACTION_NOT_SUPPORTED", "click"): (
            "Ese elemento no se deja pulsar de fondo. Prueba el clic físico, `--headed click @ref` (mueve su ratón un "
            "instante), o busca dentro de él el control que sí se pulsa (`snapshot --root @ref`)."),
        ("POLICY_DENIED", "type"): (
            "`type` son teclas de verdad y necesita `--headed`. Para escribir sin tocar su teclado usa `set-value @ref` "
            "con el texto en `texto`."),
    }
    pista = propias.get((codigo, sub)) or pistas.get(codigo)
    lineas = [f"{codigo} en `{sub}`: {_esc_txt(error.get('message'), 400)}"]
    if pista:
        lineas.append("👉 " + pista)
    elif error.get("suggestion"):
        lineas.append("👉 " + _esc_txt(error.get("suggestion"), 400))
    extras = []
    for clave in ("kind", "predicate", "surface"):
        if detalles.get(clave):
            extras.append(f"{clave}={detalles[clave]}")
    if isinstance(detalles.get("last_observed"), dict) and detalles["last_observed"].get("titles"):
        extras.append("ventanas vistas: " + "; ".join(_esc_txt(t, 60) for t in detalles["last_observed"]["titles"]))
    candidatos = detalles.get("candidates") or detalles.get("windows")
    if isinstance(candidatos, list) and candidatos:
        extras.append("candidatos: " + "; ".join(
            _esc_txt(f"{c.get('id', '')} «{c.get('title', '')}»" if isinstance(c, dict) else c, 80)
            for c in candidatos[:8]))
    if isinstance(detalles.get("post_state"), dict):
        extras.append("estado tras el intento: " + _esc_txt(json.dumps(detalles["post_state"], ensure_ascii=False), 200))
    if error.get("platform_detail"):
        extras.append(_esc_txt(error.get("platform_detail"), 160))
    if extras:
        lineas.append("  " + " · ".join(extras))
    lineas.append("  ¿Repetir tal cual? " + ("Sí, es seguro: no se envió nada." if seguro else
                                             "NO sin mirar antes: pudo llegar. Lee el estado y decide."))
    # Esperar algo que no llegó, o leer un programa ocupado, es un dato, no un fallo. Con `[ERROR]`
    # el anti-bucle bloquearía repetir la espera.
    prefijo = "[TIMEOUT] " if (codigo == "TIMEOUT" and sub in _ESC_LECTURA and seguro) else "[ERROR] "
    return prefijo + "\n".join(lineas)


def escritorio_formatear(sub: str, sobre: dict, memoria, argv: list) -> str:
    """El sobre JSON de agent-desktop como el texto que lee el agente."""
    if isinstance(memoria, dict) and isinstance(memoria.get("sobres"), list):
        # El agente de escritorio no lee este texto: arma su propia lista numerada a partir del
        # JSON.
        memoria["sobres"].append({"sub": sub, "sobre": sobre, "argv": list(argv or [])})
    if not isinstance(sobre, dict):
        return "[ERROR] agent-desktop devolvió algo que no es su sobre JSON."
    if not sobre.get("ok"):
        return _esc_fallo(sub, sobre.get("error") if isinstance(sobre.get("error"), dict) else {})
    datos = sobre.get("data")
    if isinstance(datos, dict) and isinstance(datos.get("tree"), dict):
        return "[SUCCESS] " + _esc_lectura(datos, memoria)
    if sub == "find" and isinstance(datos, dict):
        return "[SUCCESS] " + _esc_hallazgos(datos, memoria, argv)
    if sub == "list-windows" and isinstance(datos, list):
        _esc_recordar_ventanas(memoria, datos)
        return "[SUCCESS] " + "\n".join([f"🪟 {len(datos)} ventana(s):"] + [_esc_ventana(v) for v in datos
                                                                             if isinstance(v, dict)])
    if sub == "list-apps" and isinstance(datos, dict):
        apps = [a for a in (datos.get("apps") or []) if isinstance(a, dict)]
        return "[SUCCESS] " + "\n".join([f"🧩 {len(apps)} programa(s) con ventana:"] + [
            f"  {a.get('name')}" + (f" ({a.get('presentation')})" if a.get("presentation") not in (None, "foreground")
                                    else "") for a in apps])
    if sub == "list-surfaces" and isinstance(datos, dict):
        return "[SUCCESS] Superficies: " + (_esc_superficies(datos.get("surfaces")) or "ninguna")
    if sub in ("get", "is") and isinstance(datos, dict):
        valor = datos.get("result") if sub == "is" else datos.get("value")
        nota = "" if datos.get("applicable", True) else " (no se pudo saber: no es que esté desactivado)"
        if isinstance(valor, (dict, list)):
            valor = json.dumps(valor, ensure_ascii=False)
        return f"[SUCCESS] {datos.get('property')}: {_esc_txt(valor, 4000)}{nota}"
    if sub == "wait" and isinstance(datos, dict):
        if "waited_ms" in datos:
            return f"[SUCCESS] Esperó {datos.get('waited_ms')} ms."
        ventana = datos.get("window") if isinstance(datos.get("window"), dict) else None
        return "[SUCCESS] Se cumplió lo esperado" + (
            f" en {datos.get('elapsed_ms')} ms" if datos.get("elapsed_ms") is not None else "") + (
            ":\n" + _esc_ventana(ventana) if ventana else ".")
    if sub == "launch" and isinstance(datos, dict):
        ventana = datos.get("window") if isinstance(datos.get("window"), dict) else None
        return f"[SUCCESS] Abierto {datos.get('app')}" + (
            ":\n" + _esc_ventana(ventana) if ventana else
            " (aún sin ventana: espérala con `wait --event window-opened --app …` o repite con `--activate`).")
    if sub == "clipboard-get" and isinstance(datos, dict):
        if datos.get("found") is False:
            return "[SUCCESS] El portapapeles no tiene nada de ese tipo."
        return f"[SUCCESS] Portapapeles ({datos.get('type')}): {_esc_txt(datos.get('text') or datos.get('path') or datos.get('urls') or '', 4000)}"
    if sub == "batch" and isinstance(datos, dict):
        return "[SUCCESS] Lote:\n" + "\n".join(_esc_plano(datos))
    if isinstance(datos, dict) and (datos.get("disposition") or datos.get("action")):
        return "[SUCCESS] " + _esc_hecho(sub, datos, memoria, argv)
    return "[SUCCESS] " + sub + ":\n" + "\n".join(_esc_plano(datos))


# Lanzamiento

def escritorio_binario_local() -> str:
    """Ruta del ejecutable nativo de agent-desktop, o "" si no está.
    No el `.cmd` del lanzador de npm, que es más lento y tiene sus propias comillas.
    Se mira primero donde lo deja `npm install -g`.
    """
    forzado = os.environ.get("AGENT_DESKTOP_BIN", "").strip()
    if forzado and os.path.isfile(forzado):
        return forzado
    if os.name == "nt":
        arquitectura = "arm64" if "ARM" in platform.machine().upper() else "x64"
        nombre = f"agent-desktop-win32-{arquitectura}.exe"
        candidatos = [os.path.join(os.environ.get("APPDATA", ""), "npm", "node_modules", "agent-desktop", "bin",
                                   nombre)]
        suelto = shutil.which("agent-desktop.exe")
        if suelto:
            candidatos.append(suelto)
        return next((c for c in candidatos if c and os.path.isfile(c)), "")
    return shutil.which("agent-desktop") or ""


def _esc_no_instalado(donde: str) -> str:
    # A una PC Windows conectada, el servidor instala agent-desktop solo
    # (`transporte.preparar_escritorio`); npm queda para instalarlo a mano.
    return (f"[ERROR] agent-desktop no está instalado en {donde}. A una PC Windows conectada se lo lleva Atlas sola, a su "
            f"carpeta de Atlas; si no llegó, quien quiera instalarlo a mano en esa PC tiene `{ESCRITORIO_INSTALAR}` "
            f"(necesita Node.js; la versión va fijada a propósito). "
            f"Solo sirve en un equipo con escritorio: en el servidor no hay ventanas que manejar.")


async def _esc_correr_local(binario: str, argv: list, texto, plazo: float) -> dict:
    """Lanza agent-desktop en esta máquina. El texto, por stdin (`--stdin`)."""
    import subprocess
    extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    orden = list(argv) + (["--stdin"] if texto is not None else [])
    try:
        proceso = await asyncio.create_subprocess_exec(
            binario, *orden,
            stdin=subprocess.PIPE if texto is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **extra)
    except Exception as e:
        return {"ok": False, "error": f"no se pudo lanzar agent-desktop ({type(e).__name__}: {e})"}
    try:
        salida, errores = await asyncio.wait_for(
            proceso.communicate(str(texto).encode("utf-8") if texto is not None else None), timeout=plazo)
    except asyncio.TimeoutError:
        try:
            proceso.kill()
        except Exception:
            pass
        return {"ok": False, "error": f"agent-desktop no contestó en {int(plazo)} s", "timed_out": True}
    return {"ok": True, "output": salida.decode("utf-8", "replace"), "stderr": errores.decode("utf-8", "replace"),
            "exit_code": proceso.returncode}


def _esc_plazo(argv: list) -> float:
    """Cuánto se espera a la orden: lo que ella misma pide esperar, más margen."""
    pedido = 0.0
    for bandera in ("--timeout", "--timeout-ms", "--wait-timeout"):
        try:
            pedido = max(pedido, float(_esc_valor(argv, bandera) or 0) / 1000.0)
        except ValueError:
            pass
    indice, sub = _esc_sub(argv)
    if sub == "wait":
        suelto = next((a for a in _esc_posicionales(argv, indice) if a.isdigit()), "")
        pedido = max(pedido, float(suelto or 0) / 1000.0)
        if not pedido:
            pedido = 30.0          # el plazo por defecto de `wait`
    return max(45.0, min(300.0, pedido + 20.0))


def _esc_no_se_deja_pulsar(error) -> bool:
    """Con `actionability_timeout` no se envió nada; repetirlo con más plazo no sirve.
    El agente lo pulsa con el ratón (`ventanas.Escritorio._NO_LLEGO_A_HACERSE`).
    """
    return "actionab" in str(error or "").lower()


def _esc_ref_no_unica(error) -> bool:
    """Con `identity_not_unique` la ref no es única y no se escribió ni pulsó nada.
    TYPE escribe entonces en lo que tiene el foco, si es ese campo
    (`ventanas.Escritorio._escribir_en_su_foco`).
    """
    texto = json.dumps(error, ensure_ascii=False) if isinstance(error, dict) else str(error or "")
    return "identity_not_unique" in texto or "not proven unique" in texto.lower()


def _esc_sobre(res: dict) -> tuple:
    """`(sobre, error)` de lo que devolvió el proceso: su última línea JSON."""
    if not res.get("ok"):
        return None, f"[ERROR] {res.get('error') or 'agent-desktop no se pudo lanzar'}."
    salida = str(res.get("output") or "").strip()
    for linea in reversed(salida.splitlines() or [""]):
        linea = linea.strip()
        if linea.startswith("{"):
            try:
                return json.loads(linea), None
            except Exception:
                continue
    resto = (salida or str(res.get("stderr") or "")).strip()
    return None, ("[ERROR] agent-desktop no devolvió su JSON"
                  + (f" (código {res.get('exit_code')})" if res.get("exit_code") not in (None, 0) else "")
                  + (f": {_esc_txt(resto, 600)}" if resto else "."))


# `launch` abre ejecutables y rutas; el resto se busca en el menú Inicio (`Get-StartApps`).
# Coincidencia a medias: solo si `launch` no lo encontró.

# Lo que no se abre desde el menú Inicio se busca por su id y por su nombre.
_ESC_PATRON_CONSOLA = (r"(powershell|pwsh|cmd\.exe|windowsterminal|\bwt\.exe|conhost|bash\.exe|\bwsl|ubuntu|python|"
                       r"wscript|cscript|mshta|regedit|msiexec|s.mbolo del sistema|command prompt)")

_ESC_GUION_DEL_MENU = r'''[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Llano([string]$s) { $b = New-Object System.Text.StringBuilder; foreach ($c in $s.Normalize([System.Text.NormalizationForm]::FormD).ToCharArray()) { if ([System.Globalization.CharUnicodeInfo]::GetUnicodeCategory($c) -ne [System.Globalization.UnicodeCategory]::NonSpacingMark) { [void]$b.Append($c) } }; $b.ToString().ToLowerInvariant().Trim() }
$q = Llano __NOMBRE__
if (-not $q) { 'ATLAS_APP_NO|'; exit }
$todas = @(Get-StartApps | ForEach-Object { [pscustomobject]@{ Name = $_.Name; AppID = $_.AppID; K = (Llano $_.Name) } })
$t = @($todas | Where-Object { $_.K -eq $q })
if ($t.Count -eq 0) { $t = @($todas | Where-Object { $_.K.StartsWith($q + ' ') -or $_.K.EndsWith(' ' + $q) -or $_.K.Contains(' ' + $q + ' ') }) }
if ($t.Count -eq 0 -and __AMPLIO__) { $t = @($todas | Where-Object { $_.K.Contains($q) }) }
if ($t.Count -gt 1) { $u = @($t | Where-Object { $_.AppID -notmatch 'AutoGenerated|\.html?$|\.url$|\.chm$|unins' }); if ($u.Count -ge 1) { $t = $u } }
if ($t.Count -gt 1 -and @($t | ForEach-Object { $_.K } | Select-Object -Unique).Count -eq 1) { $t = @($t[0]) }
if ($t.Count -eq 1) { $a = $t[0]; if (($a.AppID + '|' + $a.Name) -match '__PATRON__') { 'ATLAS_APP_CONSOLA|' + $a.Name } else { __ABRIR__; 'ATLAS_APP_OK|' + $a.Name + '|' + $a.AppID } }
elseif ($t.Count -gt 1) { 'ATLAS_APP_VARIAS|' + (($t | Select-Object -First 10 | ForEach-Object { $_.Name }) -join ';') }
else { 'ATLAS_APP_NO|' }'''


def _esc_llano(texto) -> str:
    """Minúsculas y sin tildes: para comparar nombres de programas y títulos."""
    import unicodedata
    plano = unicodedata.normalize("NFD", str(texto or ""))
    return "".join(c for c in plano if unicodedata.category(c) != "Mn").lower().strip()


def escritorio_guion_del_menu(nombre: str, amplio: bool = False, abrir: bool = True) -> str:
    """Guion de PowerShell: busca `nombre` en el menú Inicio y abre la única coincidencia. Devuelve
    una línea: `ATLAS_APP_OK|nombre`, `ATLAS_APP_VARIAS|a;b;c`, `ATLAS_APP_CONSOLA|nombre` o
    `ATLAS_APP_NO|`.
    """
    limpio = "".join(c for c in str(nombre or "") if c.isprintable())[:80].strip()
    citado = "'" + limpio.replace("'", "''") + "'"
    return (_ESC_GUION_DEL_MENU
            .replace("__PATRON__", _ESC_PATRON_CONSOLA)
            .replace("__AMPLIO__", "$true" if amplio else "$false")
            .replace("__ABRIR__", "Start-Process ('shell:AppsFolder\\' + $a.AppID)" if abrir else "$null = 0")
            .replace("__NOMBRE__", citado))


def _esc_del_menu(salida: str) -> dict:
    """Lo que contestó el guion del menú: `{"estado", "nombre", "candidatos"}`."""
    hallado = re.search(r"ATLAS_APP_(OK|VARIAS|CONSOLA|NO)\|([^\r\n]*)", str(salida or ""))
    if not hallado:
        return {"estado": "ninguna"}
    clase, resto = hallado.group(1), hallado.group(2).strip()
    if clase == "OK":
        nombre, _, appid = resto.partition("|")
        return {"estado": "abierto", "nombre": nombre.strip(), "appid": appid.strip()}
    if clase == "CONSOLA":
        return {"estado": "consola", "nombre": resto}
    if clase == "VARIAS":
        return {"estado": "varias", "candidatos": [c.strip() for c in resto.split(";") if c.strip()]}
    return {"estado": "ninguna"}


async def _esc_menu_local(nombre: str, amplio: bool, abrir: bool = True) -> dict:
    """El menú Inicio de esta máquina (solo Windows)."""
    if os.name != "nt":
        return {"estado": "ninguna"}
    import subprocess
    try:
        proceso = await asyncio.create_subprocess_exec(
            "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
            escritorio_guion_del_menu(nombre, amplio, abrir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        salida, _errores = await asyncio.wait_for(proceso.communicate(), timeout=40.0)
    except Exception:
        return {"estado": "ninguna"}
    return _esc_del_menu(salida.decode("utf-8", "replace"))


# Cada cuánto se vuelve a mirar si ya salió la ventana del programa abierto.
_ESC_PAUSA_DE_VENTANA = 1.2

# La ventana nueva no se activa (ShellExecuteEx, SW_SHOWNOACTIVATE).
# Si sale a tamaño normal en vez de maximizado, apagar `ABRIR_SIN_ACTIVAR` aquí.
ABRIR_SIN_ACTIVAR = True


def escritorio_sin_activar() -> dict:
    """Lo que se añade a la carga de `abrir` para no activar la ventana nueva (vacío con ABRIR_SIN_ACTIVAR apagada)."""
    return {"sin_activar": True} if ABRIR_SIN_ACTIVAR else {}


async def _esc_ventanas(correr):
    """Las ventanas que hay ahora (`list-windows`), o None si no se pudo preguntar."""
    sobre, fallo = _esc_sobre(await correr(["list-windows"], None, 30.0))
    if fallo or not sobre.get("ok") or not isinstance(sobre.get("data"), list):
        return None
    return [v for v in sobre["data"] if isinstance(v, dict)]


async def _esc_abrir_del_menu(nombre: str, correr, menu, amplio: bool, ayuda=None, cuenta=None) -> str:
    """Abre `nombre` desde el menú Inicio; devuelve la ventana nueva, o "" si no lo conoce. Compara
    ventanas antes y después: el proceso que abre un programa no siempre tiene la ventana.
    """
    antes = await _esc_ventanas(correr)
    if antes is None:
        return ""
    # Con el ayudante, el guion solo busca y el ayudante abre el programa: así la ventana nueva no
    # toma el foco desde un proceso de fondo.
    abrio_el_ayudante = False
    try:
        res = await (menu(nombre, amplio, False) if ayuda is not None else menu(nombre, amplio))
        if ayuda is not None and (res or {}).get("estado") == "abierto":
            dicho = {}
            if res.get("appid"):
                dicho = _esc_json_del_ayudante(await ayuda(
                    "abrir", dict({"destino": "shell:AppsFolder\\" + str(res["appid"])}, **escritorio_sin_activar()),
                    45.0))
            if dicho.get("ok"):
                abrio_el_ayudante = True
                if isinstance(cuenta, dict):
                    cuenta.update(dicho.get("foco") or {})
            else:
                res = await menu(nombre, amplio)  # sin ayudante, lo abre el guion
    except Exception:
        return ""
    estado = (res or {}).get("estado")
    if estado == "consola":
        return (f"[ERROR] «{res.get('nombre')}» es una consola o un intérprete: no se abre por el escritorio. Lo que "
                f"quieras ejecutar va por `execute_command`.")
    if estado == "varias":
        return (f"[ERROR] Hay varios programas que encajan con «{nombre}»: " + "; ".join(res.get("candidatos") or [])
                + ". Repite `launch` con el nombre exacto, entre comillas.")
    if estado != "abierto":
        return ""
    abierto = str(res.get("nombre") or nombre)
    clave = _esc_llano(abierto)

    def suyas(ventanas):
        return [v for v in ventanas if clave and clave in _esc_llano(f"{v.get('title')} {v.get('app_name')}")]

    ya = {v.get("id") for v in antes}
    ahora, nuevas = antes, []
    # Si el programa ya tenía una ventana, normalmente solo se trae al frente:
    # no se espera tanto como a uno que arranca de cero.
    for vuelta in range(2 if suyas(antes) else 8):
        if vuelta or not abrio_el_ayudante:        # el ayudante ya esperó a que saliera la ventana
            await asyncio.sleep(_ESC_PAUSA_DE_VENTANA)
        ahora = (await _esc_ventanas(correr)) or ahora
        nuevas = [v for v in ahora if v.get("id") not in ya]
        if nuevas:
            break
    if nuevas:
        return (f"[SUCCESS] Abierto «{abierto}» desde el menú Inicio. Su ventana:\n"
                + "\n".join(_esc_ventana(v) for v in nuevas[:4])
                + f"\n👉 Léela con `snapshot --window-id {nuevas[0].get('id')} -i --compact`.")
    parecidas = suyas(ahora)
    if parecidas:
        return (f"[SUCCESS] «{abierto}» ya estaba abierto (se le pidió al menú Inicio y no salió ninguna ventana "
                f"nueva). Sus ventanas:\n" + "\n".join(_esc_ventana(v) for v in parecidas[:4])
                + f"\n👉 Léela con `snapshot --window-id {parecidas[0].get('id')} -i --compact`.")
    return (f"[SUCCESS] Lanzado «{abierto}» desde el menú Inicio, pero todavía no veo una ventana nueva: espérala "
            f"con `wait --window \"{abierto}\"` o búscala en `list-windows`.")


# Órdenes por mensaje de Windows, o con un vigía que devuelve el foco.
# Las de `_ESC_TOMAN_EL_FOCO` piden permiso y traen la ventana.

# Órdenes que necesitan la ventana delante y el teclado y el ratón reales.
_ESC_TOMAN_EL_FOCO = frozenset({
    "type", "press", "focus", "focus-window", "hover", "drag", "mouse-move", "mouse-click", "mouse-wheel",
    "double-click", "triple-click", "right-click", "menu",
})
# Órdenes que no ponen ninguna ventana delante: se lanzan sin vigía.
_ESC_NO_ROBAN = frozenset({
    "snapshot", "find", "get", "is", "wait", "list-windows", "list-apps", "list-displays", "list-surfaces",
    "list-notifications", "status", "permissions", "version", "screenshot", "clipboard-get", "clipboard-set",
    "clipboard-clear",
})
# Se repite con más plazo si agent-desktop no llegó a enviar nada; un programa pesado agota los 5
# s.
_ESC_REPETIBLES = frozenset({
    "click", "set-value", "clear", "select", "toggle", "check", "uncheck", "expand", "collapse", "scroll",
    "scroll-to",
})
# Con `--headed`, estas dejan la ventana delante hasta la acción siguiente:
# un menú se cierra en cuanto su ventana pierde el foco.
_ESC_RETIENEN = frozenset({"expand", "click", "right-click"})
# Acciones de accesibilidad que hacen que algunos programas pongan su ventana delante.
_ESC_ACTIVAN = frozenset({
    "click", "set-value", "clear", "select", "toggle", "check", "uncheck", "expand", "collapse", "scroll",
    "scroll-to",
})
# Máximo de la línea de órdenes de Windows (32.767), con margen.
_ESC_MAX_CARGA = 24000

_ESC_AYUDANTE_CS = r'''// Ayudante de escritorio de Atlas: lo que agent-desktop no hace SIN quitarle el foco al usuario.
//   orden   lanza una orden de agent-desktop y, si su ventana se pone delante, le devuelve el foco a la del usuario
//   texto   escribe en un campo con ventana propia por mensaje (WM_SETTEXT): no toca el foco; con `modo`, lo lee entero,
//           o añade, inserta en su cursor o cambia un trozo sin borrar lo demás (EM_SETSEL + EM_REPLACESEL)
//   cerrar  cierra UNA ventana (WM_CLOSE)      mostrar  saca una ventana de minimizada sin activarla
//   abrir   abre un programa y devuelve el foco en cuanto su ventana lo toma      foco  quién lo tiene
//   web     maneja un programa de Chromium por su canal de DevTools: lee su página, pulsa y escribe DENTRO
//   canal   de quién es una ventana y si su programa tiene ese canal abierto
//   puntero lleva la flecha de Atlas hasta donde se actúa (no es el ratón del usuario; solo se ve)
//   fisico  el ratón y el teclado de verdad (con su permiso): clic por coordenadas, arrastrar, teclas, pegar
//   existe  si unas rutas existen en esta PC
//   explorador  en qué carpeta está una ventana del Explorador, qué tiene seleccionado y la ruta de un fichero suyo;
//               y por dentro, sin su ratón: selecciona sin abrir, o mueve y copia sus ficheros sin pisar nada
//   guardar deja un fichero que manda Atlas (una imagen que creó) en su carpeta Imágenes\Atlas o en sus temporales
//   despierta  que la PC no se suspenda mientras Atlas trabaja (se apaga solo; nada permanente)
//   agrandar  lleva una ventana a toda la zona útil de su pantalla SIN activarla ni ponerla delante (MAXIMIZE)
// Recibe la acción y su carga (JSON en base64; `-` = por la entrada estándar). Compila con el C# 5 de
// .NET Framework (Add-Type).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Net;
using System.Net.WebSockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

public static class AtlasEscritorio
{
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] static extern bool AttachThreadInput(uint a, uint b, bool unir);
    [DllImport("user32.dll")] static extern bool IsWindow(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsZoomed(IntPtr h);
    [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr h);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr h, int modo);
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr tras, int x, int y, int cx, int cy, uint f);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, string l, uint f, uint ms, out IntPtr r);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "SendMessageTimeoutW")] static extern IntPtr SendMessageTimeoutB(IntPtr h, uint m, IntPtr w, StringBuilder l, uint f, uint ms, out IntPtr r);
    [DllImport("user32.dll", EntryPoint = "SendMessageTimeoutW")] static extern IntPtr SendMessageTimeoutN(IntPtr h, uint m, IntPtr w, IntPtr l, uint f, uint ms, out IntPtr r);
    [DllImport("user32.dll", EntryPoint = "SendMessageTimeoutW")] static extern IntPtr SendMessageTimeoutP(IntPtr h, uint m, ref int w, ref int l, uint f, uint ms, out IntPtr r);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] static extern IntPtr GetParent(IntPtr h);
    [DllImport("user32.dll")] static extern int GetDlgCtrlID(IntPtr h);
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr h, int i);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    delegate bool Enum(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr p, Enum f, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumWindows(Enum f, IntPtr l);
    [StructLayout(LayoutKind.Sequential)] struct RECT { public int L, T, R, B; }
    [StructLayout(LayoutKind.Sequential)] struct POINT { public int X, Y; }
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int vk);
    [DllImport("user32.dll")] static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    static int SinAltHasta;          // el Alt que inyecta `Poner` no es un gesto del usuario
    [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(POINT p);
    [DllImport("user32.dll")] static extern bool GetCursorPos(out POINT p);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint cual);

    static readonly string[] DelSistema = { "explorer", "shellexperiencehost", "startmenuexperiencehost", "searchhost",
        "searchapp", "textinputhost", "lockapp", "logonui", "dwm", "taskmgr", "consent" };

    static uint PidDe(IntPtr h) { uint pid; GetWindowThreadProcessId(h, out pid); return pid; }
    static string Clase(IntPtr h) { var s = new StringBuilder(256); GetClassName(h, s, 256); return s.ToString(); }
    static bool EsDelSistema(uint pid)
    {
        try { return Array.IndexOf(DelSistema, Process.GetProcessById((int)pid).ProcessName.ToLowerInvariant()) >= 0; }
        catch { return true; }
    }
    static HashSet<long> Visibles()
    {
        var v = new HashSet<long>();
        EnumWindows(delegate(IntPtr h, IntPtr l) { if (IsWindowVisible(h)) v.Add(h.ToInt64()); return true; }, IntPtr.Zero);
        return v;
    }
    // TODAS las ventanas de nivel superior, también las escondidas: el «antes» de `NuevasDeOtros`. Con solo las visibles,
    // una ventana que ya existía escondida y se enseña mientras corre la orden (el aviso de Outlook, una llamada de Teams)
    // contaría como nacida con la acción de Atlas.
    static HashSet<long> DeNivelSuperior()
    {
        var v = new HashSet<long>();
        EnumWindows(delegate(IntPtr h, IntPtr l) { v.Add(h.ToInt64()); return true; }, IntPtr.Zero);
        return v;
    }
    // Lo que se abre sin querer: pulsar un fichero por accesibilidad puede ABRIRLO, y su programa queda detrás sin que el
    // modelo lo sepa. Cuenta las ventanas que no existían al empezar la orden (`antes`: todas las de nivel superior, también
    // las escondidas, `DeNivelSuperior`), visibles, con título, sin dueño, sin esconder (DWMWA_CLOAKED: las apps de la
    // Tienda dormidas) y de OTRO programa: ni la de la orden ni un diálogo suyo, ni del sistema (la barra, Inicio, el
    // Explorador), ni de este ayudante. Como mucho 5. Que nazca mientras corre la orden NO prueba que la abriera Atlas:
    // Python lo dice como «parece», y cerrarla siempre se le pregunta.
    static List<object> NuevasDeOtros(HashSet<long> antes, IntPtr propia)
    {
        var lista = new List<object>(); uint suPid = propia == IntPtr.Zero ? 0 : PidDe(propia);
        var yo = Process.GetCurrentProcess();
        foreach (long w in Visibles())
        {
            if (lista.Count >= 5) break;
            IntPtr h = new IntPtr(w);
            if (antes.Contains(w) || GetAncestor(h, 3) != h || (propia != IntPtr.Zero && EsDeElla(h, propia))) continue;
            uint pid = PidDe(h);
            if (pid == 0 || pid == (uint)yo.Id || pid == suPid || EsDelSistema(pid)) continue;
            int oculta; if (DwmGetWindowAttributeInt(h, 14, out oculta, 4) == 0 && oculta != 0) continue;
            var t = new StringBuilder(300); GetWindowText(h, t, 300); string titulo = t.ToString().Trim();
            string programa = "";
            try { programa = Process.GetProcessById((int)pid).ProcessName; } catch { }
            if (titulo.Length == 0 || string.Equals(programa, yo.ProcessName, StringComparison.OrdinalIgnoreCase)) continue;
            var una = new Dictionary<string, object>();
            una["ventana"] = w; una["pid"] = (long)pid; una["programa"] = programa; una["titulo"] = titulo;
            lista.Add(una);
        }
        return lista;
    }
    // Pone una ventana delante. Unirse a la cola de entrada de la que está delante es lo que deja hacerlo
    // desde un proceso de fondo sin inyectar ninguna tecla.
    static bool Poner(IntPtr h)
    {
        if (h == IntPtr.Zero || !IsWindow(h)) return false;
        for (int intento = 0; intento < 3; intento++)
        {
            IntPtr delante = GetForegroundWindow();
            if (delante == h) return true;
            uint pid; uint suHilo = GetWindowThreadProcessId(delante, out pid); uint yo = GetCurrentThreadId();
            bool unido = suHilo != 0 && suHilo != yo && AttachThreadInput(yo, suHilo, true);
            if (intento == 2)
            {   // Último recurso: Windows deja cambiar de ventana a quien acaba de «pulsar» Alt. Esa pulsación la
                // recibe la ventana que se puso delante, no la del usuario.
                SinAltHasta = Environment.TickCount + 300;
                keybd_event(0x12, 0, 0, UIntPtr.Zero); keybd_event(0x12, 0, 2, UIntPtr.Zero);
                // Esa entrada es de Atlas: queda apuntada (`ApuntarFin`) para que no cuente como suya en el aviso siguiente.
                ApuntarFin();
            }
            SetForegroundWindow(h);
            if (unido) AttachThreadInput(yo, suHilo, false);
            for (int i = 0; i < 12; i++) { if (GetForegroundWindow() == h) return true; Thread.Sleep(8); }
        }
        return GetForegroundWindow() == h;
    }

    // ¿Es `fg` la ventana `o`, la raíz de la que cuelga `o` o una que cuelga de cualquiera de las dos (un diálogo suyo)? Por
    // manejador y no por programa: las apps de la Tienda, como la Calculadora, comparten el proceso de su marco
    // (ApplicationFrameHost) con las demás, y otra app de la Tienda delante no es ella.
    static bool EsDeElla(IntPtr fg, IntPtr o)
    {
        if (fg == IntPtr.Zero || o == IntPtr.Zero) return false;
        IntPtr raiz = GetAncestor(o, 2), dueno = GetAncestor(fg, 3);
        return fg == o || fg == raiz || dueno == o || (raiz != IntPtr.Zero && dueno == raiz);
    }

    // Vigila el foco mientras se actúa. Si lo toma la ventana sobre la que se actúa (o una que acaba de nacer),
    // se lo devuelve al usuario; si él mismo cambia de ventana, se le sigue.
    class Vigia
    {
        public IntPtr Suyo, Objetivo; public uint PidSuyo, PidObjetivo; public HashSet<long> Existentes;
        public bool Todo; public int Robos, Devueltos; public bool SeMovio; public long Desde, Ms;
        // Las ventanas del programa que Atlas acaba de abrir sin activar: ver `Abrir` y `Guardia`.
        public HashSet<long> Vigiladas = new HashSet<long>();
        Stopwatch reloj = Stopwatch.StartNew();
        public Vigia(long objetivo, bool todo)
        {
            Suyo = GetForegroundWindow(); PidSuyo = Suyo == IntPtr.Zero ? 0 : PidDe(Suyo);
            Objetivo = objetivo != 0 && IsWindow(new IntPtr(objetivo)) ? new IntPtr(objetivo) : IntPtr.Zero;
            PidObjetivo = Objetivo != IntPtr.Zero ? PidDe(Objetivo) : 0;
            Existentes = Visibles(); Todo = todo; Desde = -1;
        }
        // ¿Cambió él de ventana? Un cambio hecho por el usuario viene de un clic, de Alt o de la tecla Windows.
        // Si no hubo nada de eso justo antes, la ventana se puso delante sola.
        public long Gesto = -100000, UltimoIntento = -100000; public int Intentos;
        static readonly int[] Gestuales = { 0x01, 0x02, 0x04, 0x12, 0x5B, 0x5C };
        public long Ahora { get { return reloj.ElapsedMilliseconds; } }
        public long Raton = -100000;
        void MirarGestos()
        {
            foreach (int vk in Gestuales)
            {
                if (vk == 0x12 && Environment.TickCount - SinAltHasta < 0) continue;
                if ((GetAsyncKeyState(vk) & 0x8000) == 0) continue;
                if (vk <= 0x04) Raton = Ahora; else Gesto = Ahora;
            }
        }
        // Un clic solo cambia de ventana si cae EN ella (o en la barra de tareas, Inicio…). Si él estaba pulsando
        // dentro de su propia ventana y otra se puso delante, no fue por su clic.
        bool FuePorSuClic(IntPtr fg)
        {
            if (Ahora - Raton >= 600) return false;
            POINT p; if (!GetCursorPos(out p)) return false;
            IntPtr bajo = WindowFromPoint(p); if (bajo == IntPtr.Zero) return true;
            IntPtr raiz = GetAncestor(bajo, 2);
            return raiz == fg || EsDelSistema(PidDe(raiz));
        }
        public bool Robado { get { return Desde >= 0; } }
        public bool Culpable(IntPtr fg)
        {
            if (Ahora - Gesto < 600 || FuePorSuClic(fg)) return false;         // lo hizo él (Alt, Windows o un clic en ella)
            uint pid = PidDe(fg); bool nueva = !Existentes.Contains(fg.ToInt64());
            if (Objetivo != IntPtr.Zero && fg == Objetivo) return true;        // la ventana sobre la que se actúa
            if (DeLasVigiladas(fg)) return true;                                // o la de lo abierto sin activar
            if (PidObjetivo != 0 && pid == PidObjetivo && (pid != PidSuyo || nueva)) return true;   // o una suya (un diálogo)
            if (EsDelSistema(pid)) return false;                                // Alt+Tab, Inicio, la barra: es él
            if (nueva) return true;                                             // una ventana nacida durante la orden
            if (pid == PidSuyo) return false;                                   // él, moviéndose por su programa
            return Todo;                                                        // al abrir: un programa que ya estaba
        }
        // ¿Es una de las vigiladas, o una que cuelga de ella (un diálogo suyo)? Por manejador, como `EsDeElla`.
        public bool DeLasVigiladas(IntPtr fg)
        {
            foreach (long h in Vigiladas) if (EsDeElla(fg, new IntPtr(h))) return true;
            return false;
        }
        // `devolver` falso = solo anotar. Mientras la orden corre no se pelea por el foco: el programa lo vuelve
        // a tomar y la orden se atasca (medido: 11 s y fallo). Se devuelve en cuanto termina.
        // `enMarcha` = la orden todavía corre. Entonces se devuelve con tiento: tras 250 ms de robo y, si el
        // programa lo vuelve a tomar, como mucho cada 900 ms y cinco veces. Devolverlo a cada instante atasca la
        // orden (medido: 19 robos, 11 s y fallo); esperar a que termine deja al usuario sin teclado lo que dure
        // (medido en Spotify: un clic de 18 s, 10 s sin foco).
        public void Mirar(bool devolver, bool enMarcha)
        {
            MirarGestos();
            IntPtr fg = GetForegroundWindow();
            if (fg == Suyo && Desde >= 0) { Devueltos++; Ms += Ahora - Desde; Desde = -1; }   // volvió solo
            if (fg == IntPtr.Zero || fg == Suyo || Suyo == IntPtr.Zero) return;
            if (!Culpable(fg)) { Suyo = fg; PidSuyo = PidDe(fg); SeMovio = true; Desde = -1; return; }
            if (Desde < 0) { Desde = Ahora; Robos++; }
            if (!devolver) return;
            if (enMarcha && (Ahora - Desde < 250 || Ahora - UltimoIntento < 900 || Intentos >= 5)) return;
            if (!enMarcha && Ahora - UltimoIntento < 150) return;
            UltimoIntento = Ahora; Intentos++;
            if (Poner(Suyo)) { Devueltos++; Ms += Ahora - Desde; Desde = -1; }
        }
        public void Mirar(bool devolver) { Mirar(devolver, false); }
        // Vigila durante `ms` de reloj (no de vueltas: devolver el foco puede tardar).
        public void Durante(int ms) { long fin = Ahora + ms; while (Ahora < fin) { Mirar(true, false); Thread.Sleep(15); } }
        public Dictionary<string, object> Cuenta()
        {
            var d = new Dictionary<string, object>();
            d["robos"] = Robos; d["devueltos"] = Devueltos; d["se_movio"] = SeMovio; d["ms"] = Ms;
            d["suyo"] = Suyo.ToInt64(); d["delante"] = GetForegroundWindow().ToInt64();
            return d;
        }
    }

    static string S(Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) && v != null ? Convert.ToString(v) : null; }
    static long N(Dictionary<string, object> d, string k, long def)
    {
        object v; if (!d.TryGetValue(k, out v) || v == null) return def;
        try { return (long)Math.Round(Convert.ToDouble(v, System.Globalization.CultureInfo.InvariantCulture)); } catch { return def; }
    }
    static bool B(Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) && v is bool && (bool)v; }
    static JavaScriptSerializer NuevoJson() { var j = new JavaScriptSerializer(); j.MaxJsonLength = int.MaxValue; j.RecursionLimit = 200; return j; }
    static string Json(object o) { return NuevoJson().Serialize(o); }
    static int Decir(Dictionary<string, object> d) { Console.Out.WriteLine(Json(d)); return d.ContainsKey("ok") && (bool)d["ok"] ? 0 : 1; }
    static Dictionary<string, object> Dic(bool ok) { var d = new Dictionary<string, object>(); d["ok"] = ok; return d; }

    // Una lista de argumentos como la línea que Windows vuelve a partir igual (CommandLineToArgvW).
    static string Citar(IEnumerable args)
    {
        var linea = new StringBuilder();
        foreach (object o in args)
        {
            string a = Convert.ToString(o);
            if (linea.Length > 0) linea.Append(' ');
            if (a.Length > 0 && a.IndexOfAny(new[] { ' ', '\t', '\n', '\v', '"' }) < 0) { linea.Append(a); continue; }
            linea.Append('"'); int barras = 0;
            foreach (char c in a)
            {
                if (c == '\\') { barras++; continue; }
                if (c == '"') { linea.Append('\\', barras * 2 + 1); linea.Append('"'); }
                else { linea.Append('\\', barras); linea.Append(c); }
                barras = 0;
            }
            linea.Append('\\', barras * 2); linea.Append('"');
        }
        return linea.ToString();
    }

    // El aviso se cierra siempre y, si se llegó a usar su ratón y su teclado, queda apuntado cuándo acabó (`ApuntarFin`):
    // es lo que separa su entrada de la de Atlas en el aviso siguiente (`EsSuya`).
    static int Orden(Dictionary<string, object> d)
    {
        try { return OrdenTrasElAviso(d); }
        finally { CerrarAviso(); if (Actuo) ApuntarFin(); }
    }
    static int OrdenTrasElAviso(Dictionary<string, object> d)
    {
        string texto = S(d, "texto"); long traer = N(d, "traer", 0); bool prestar = B(d, "prestar"); int cola = (int)N(d, "cola", 450);
        // La ventana que se pone delante sola al pulsarla (la Calculadora, con cada botón): devolverle el foco cada vez son
        // decenas de cambios de ventana. `quedarse`: si se pone delante y él NO está usando la PC (`SuEntradaHace`,
        // mirado antes de actuar y solo si Python dice desde cuándo cuenta como presente), se queda delante; si la está
        // usando, se le devuelve como siempre. `seguir`: Atlas ya la tiene delante (se quedó, o se la prestó él con su aviso
        // para una cadena): Python no manda el aviso y, si lo de delante ya no es ella, él la recuperó y no se le vuelve a
        // quitar: va como `quedarse` (`recuperada`).
        bool seguir = B(d, "seguir"), quedarse = B(d, "quedarse"), recuperada = false, sabe = d.ContainsKey("presente_ms");
        // (Recuperada, tampoco va con `todo`: sin él, ni otro programa cuenta como culpable ni queda una guardia de 25 s.)
        // Una ventana que una orden de Atlas dejó delante sin él (`o_si_delante`: la abrió su acción y el vigía no pudo quitarla)
        // no es que él la recuperara: el préstamo sigue, y al acabar la cadena se le devuelve la suya.
        if (prestar && seguir && traer != 0 && !EsDeElla(GetForegroundWindow(), new IntPtr(traer))
            && !EnLista(GetForegroundWindow(), d, "o_si_delante"))
        { prestar = false; quedarse = true; recuperada = true; d.Remove("todo"); }
        // No le quites el teclado mientras escribe. Con la ventana de la misión delante por Atlas (`pausa.cortar`, en `seguir`)
        // y su entrada de después de la última acción de Atlas, sus teclas caen en ella: no se lanza nada y se le devuelve la
        // suya (`SuyaConElla`). Python corta ahí la cadena.
        if (!recuperada)
        {
            var cortada = Dic(false);
            if (SuyaConElla(d, new IntPtr(traer != 0 ? traer : N(d, "objetivo", 0)), cortada))
            {
                cortada["motivo"] = "volvio_a_usarla"; cortada["hechos"] = 0;
                Console.Out.WriteLine("ATLAS_AVISO " + Json(cortada)); return 1;
            }
        }
        long suyaHace = sabe ? SuEntradaHace() : -1;
        bool presente = suyaHace >= 0 && suyaHace < N(d, "presente_ms", 45000), guardar = quedarse && !prestar && sabe && !presente;
        uint entrada = UltimaEntrada();     // lo que genere esta orden (agent-desktop, el vigía) es de Atlas: ver ATLAS_FOCO
        // Su última entrada ANTES de la orden, para lo que se abra sin querer (ver abajo).
        long suyaAntes = sabe ? suyaHace : SuEntradaHace();
        // La caja de la ventana antes y después: a ella se anclan las posiciones leídas (ver Ancla).
        IntPtr o = new IntPtr(N(d, "objetivo", traer)); RECT r0; bool medida = GetWindowRect(o, out r0); RECT r1 = r0;
        // Su pantalla completa, nunca. `quedarse` no lleva aviso, y el aviso era lo único que la miraba: con él ausente y su
        // vídeo, su presentación o su juego a pantalla completa, la ventana que se pone delante sola se quedaría encima toda
        // la misión. Se mira antes de lanzar agent-desktop y con lo de delante aún siendo lo suyo; lo que retiene Atlas
        // (`de_atlas`) no es suyo. Si es su pantalla completa, se le devuelve como siempre.
        if (guardar) { DeAtlas = new IntPtr(N(d, "de_atlas", 0)); if (SuyaACompleta(o)) guardar = false; }
        // Con `prestar` la ventana se pone delante aquí debajo (`Poner`): que AHORA esté tapada no dice lo que se verá. Sin
        // su `ventana`, `Apuntar` no esconde la flecha que anuncia el menú de una ventana tapada.
        if (prestar && traer != 0)
        {
            object pu; var dp = d.TryGetValue("puntero", out pu) ? pu as Dictionary<string, object> : null;
            if (dp != null) dp.Remove("ventana");
        }
        if (Ancla(d, o)) ApuntarSi(d);
        // El aviso: con `prestar` la ventana se pone delante y agent-desktop usa su ratón y su teclado. Va antes de eso (y
        // antes de mirar qué ventana tiene él, para devolvérsela donde esté al acabar la cuenta); si no se actúa, se dice en
        // una línea propia y agent-desktop NO se lanza.
        string porElAviso = prestar ? AvisarAntes(d, o) : "";
        if (porElAviso.Length > 0)
        {
            var dicho = Dic(false); dicho["motivo"] = porElAviso; dicho["hechos"] = 0; dicho["avisado"] = Avisado; dicho["aviso_ms"] = AvisoMs;
            if (PausaMs > 0) dicho["pausa_ms"] = PausaMs;       // esperó a su pausa con el aviso a la vista
            Console.Out.WriteLine("ATLAS_AVISO " + Json(dicho)); return 1;
        }
        // No le quites el teclado mientras escribe: antes de ponerla delante (o de pulsar la que se pone delante sola), a que
        // él pare (`EsperarSuPausa`). Si no para, no se lanza nada. Con el aviso a la vista la espera va DENTRO de él
        // (`AvisarAntes`), con «Ahora no» aún pulsable; aquí, solo si no se le avisó. Y en `seguir` solo si él la recuperó:
        // si no, ya la tiene delante Atlas y lo que vale es `SuyaConElla`, arriba.
        string porLaPausa = Avisado || (seguir && !recuperada) ? "" : EsperarSuPausa(d, null);
        if (porLaPausa.Length > 0)
        {
            var sinPausa = Dic(false); sinPausa["motivo"] = porLaPausa; sinPausa["hechos"] = 0; sinPausa["avisado"] = Avisado;
            sinPausa["aviso_ms"] = AvisoMs; sinPausa["pausa_ms"] = PausaMs;
            Console.Out.WriteLine("ATLAS_AVISO " + Json(sinPausa)); return 1;
        }
        Actuo = prestar;
        // La guardia de lo recién abierto se retira, como en `Fisico`: Atlas va a poner la ventana delante a propósito
        // (`prestar`) o a dejarla delante si se pone sola con él fuera de la PC (`guardar`). La guardia es otro proceso y no lo
        // sabe: lo tomaría por un robo y se la quitaría a Atlas en mitad de la acción (con su teclado ya dentro).
        if ((prestar && traer != 0) || guardar) RetirarGuardias();
        var antesDeLaOrden = DeNivelSuperior();         // lo que ya existía, también escondido (ver `NuevasDeOtros`)
        var v = new Vigia(N(d, "objetivo", traer), B(d, "todo"));
        if (prestar && traer != 0) { Poner(new IntPtr(traer)); Thread.Sleep(150); }
        uint alLanzar = UltimaEntrada();                // la entrada de mientras corre agent-desktop: ver lo abierto sin querer
        // Una tanda de botones, un viaje: botón a botón, cada uno es una orden y una lectura (unos 3,5 s por botón). Con `lote`
        // (una lista de órdenes de agent-desktop, todas `click` sobre botones de esta misma ventana, que arma Python) van
        // una tras otra AQUÍ, con este mismo vigía y el mismo modo de foco, y se para en la primera que no sale bien. Se para
        // también, sin lanzar la siguiente, si la ventana ya no está o la bloquea un diálogo (`ventana`), si él cambió de
        // ventana mientras tanto (`suya`) o si se pone delante sola y no se la puede quedar (`se_pone_delante`: él está
        // usando la PC o no se sabe; botón a botón se le quitaría cada vez). Lo que se hizo va en `ATLAS_LOTE`, delante de
        // `ATLAS_FOCO`; la última línea JSON es la de la última que se lanzó (la que falló, si falló).
        // Que él cambie de ventana solo para la tanda si la ventana se le queda delante (`prestar`, o `guardar` con él
        // fuera): ahí el clic siguiente se la quitaría. Si el vigía le devuelve el foco, le sigue y los clics van de fondo.
        var pasos = new List<IEnumerable>(); object lote; d.TryGetValue("lote", out lote);
        if (lote is IEnumerable && !(lote is string))
            foreach (object x in (IEnumerable)lote) if (x is IEnumerable && !(x is string)) pasos.Add((IEnumerable)x);
        bool enLote = pasos.Count > 0; if (!enLote) pasos.Add((IEnumerable)d["args"]);
        string salida = "", errores = "", parada = ""; int codigo = 0, hechosDelLote = 0;
        // `retener`: el usuario dio permiso para dejar la ventana delante (un menú se cierra si pierde el foco);
        // se le devuelve tras la acción siguiente, con `devolver`.
        bool retener = prestar && B(d, "retener");
        foreach (IEnumerable args in pasos)
        {
            if (enLote && hechosDelLote > 0)
            {
                if (!IsWindow(o) || !IsWindowEnabled(o)) { parada = "ventana"; break; }
                if (v.SeMovio && (prestar || guardar)) { parada = "suya"; break; }
                if (v.Robos > 0 && !prestar && !guardar) { parada = "se_pone_delante"; break; }
                Thread.Sleep(60);
            }
            var psi = new ProcessStartInfo(S(d, "exe"), Citar(args));
            psi.UseShellExecute = false; psi.CreateNoWindow = true; psi.RedirectStandardOutput = true; psi.RedirectStandardError = true;
            psi.RedirectStandardInput = true; psi.StandardOutputEncoding = Encoding.UTF8; psi.StandardErrorEncoding = Encoding.UTF8;
            var p = Process.Start(psi);
            string sale = "", falla = "";
            var t1 = new Thread(delegate() { sale = p.StandardOutput.ReadToEnd(); });
            var t2 = new Thread(delegate() { falla = p.StandardError.ReadToEnd(); });
            t1.Start(); t2.Start();
            if (texto != null && !enLote) { byte[] b = Encoding.UTF8.GetBytes(texto); p.StandardInput.BaseStream.Write(b, 0, b.Length); p.StandardInput.BaseStream.Flush(); }
            p.StandardInput.Close();
            while (!p.WaitForExit(15)) v.Mirar(!prestar && !guardar, true);
            t1.Join(3000); t2.Join(3000);
            codigo = p.ExitCode; errores += falla;
            if (!enLote) { salida = sale; break; }
            salida += sale.TrimEnd('\r', '\n') + "\n";
            if (codigo != 0 || !SalioBien(sale)) break;
            hechosDelLote++;
        }
        medida = medida && GetWindowRect(o, out r1);
        if (prestar) Thread.Sleep(cola);
        // Solo se retiene si lo de delante es ella. En el préstamo de una cadena y en `seguir` (los que llevan `presente_ms`),
        // si lo que quedó delante es otra ventana (pulsar lista.txt en el Explorador abre el Bloc de notas), no se retiene: va
        // por la devolución de siempre (`Durante`, la insistencia y la guardia), hacia el `Suyo` del vigía; en `seguir` es la
        // ventana retenida, y el préstamo sigue. (Entre una ventana y otra hay un instante sin ninguna: se espera un poco.)
        bool pidioRetener = retener;
        IntPtr alFinal = GetForegroundWindow(); if (alFinal == IntPtr.Zero) { Thread.Sleep(40); alFinal = GetForegroundWindow(); }
        if (retener && sabe && !EsDeElla(alFinal, o)) retener = false;
        bool queda = false;
        if (guardar)
        {   // Sin devolverle nada lo que dura la cola: si la que se puso delante es ella (o una suya), se queda; si fue otra, se le
            // devuelve abajo, como siempre. Si no se puso delante nadie, la cola ya se miró.
            long hasta = v.Ahora + cola;
            while (v.Ahora < hasta) { v.Mirar(false, false); Thread.Sleep(15); }
            queda = v.Robado && EsDeElla(GetForegroundWindow(), o);
            // Quedó delante por Atlas: se apunta. Un clic por accesibilidad no deja entrada en su PC, y sin `fin` en fisico.json
            // una entrada suya de hacía horas contaría como posterior a Atlas (`SuyaConElla`).
            if (queda) ApuntarFin();
        }
        if (!retener && !queda && (!guardar || v.Robado))
        {
            v.Durante(cola);
            // Hay programas que vuelven a ponerse delante un instante después (medido: el buscador de Spotify):
            // se insiste un poco más y, si aun así se queda, un vigía corto sigue intentándolo.
            long tope = v.Ahora + 1500;
            while (v.Robado && v.Ahora < tope) { v.Mirar(true, false); Thread.Sleep(20); }
            if (v.Robado) DejarGuardia(v, 6);
        }
        if (B(d, "todo") && !prestar) DejarGuardia(v, 25);          // un programa recién abierto puede sacar ventanas después
        Console.Out.Write(salida);
        if (errores.Length > 0) Console.Error.Write(errores);
        if (enLote)
        {
            var hecho = new Dictionary<string, object>(); hecho["hechos"] = hechosDelLote; hecho["total"] = pasos.Count;
            if (parada.Length > 0) hecho["parada"] = parada;
            Console.Out.WriteLine(); Console.Out.WriteLine("ATLAS_LOTE " + Json(hecho));
        }
        var c = v.Cuenta();
        // Cuánto hace de SU última entrada, mirado antes de actuar: Python la apunta como en `foco` y sabe así si él tocó
        // la PC desde que una misión anterior le dejó delante una ventana suya (`_suya_de_verdad`).
        if (suyaAntes >= 0) c["suya_ms"] = suyaAntes;
        if (Avisado) { c["avisado"] = true; c["aviso_ms"] = AvisoMs; }
        // La ventana que se pone delante sola: si quedó delante a propósito, si él estaba usando la PC
        // (mirado antes de actuar) y si él la había recuperado.
        c["retenido"] = (pidioRetener || queda) && EsDeElla(GetForegroundWindow(), o);
        if (sabe) c["presente"] = presente;
        if (recuperada) c["recuperada"] = true;
        // Lo que se abrió sin querer (ver `NuevasDeOtros`): las ventanas de otro programa nacidas mientras corría la orden.
        // Si él tocó la PC en los 10 s de ANTES de la orden (`suyaAntes`, mirada antes de actuar), no se dicen: pudo abrirlas
        // él, y Word o Teams tardan en sacar su ventana. Windows no dice de quién es una entrada, y agent-desktop pulsa a veces
        // con el ratón de verdad: si la hubo mientras corría (`alLanzar`; también el Alt con que el vigía, como último recurso,
        // le devuelve el foco), se dicen como dudosas (`de_otros_dudoso`) y Python no las da por abiertas por Atlas. Cerrarlas
        // siempre se le pregunta, así que contarlas de más es seguro; callarlas no.
        if (!(suyaAntes >= 0 && suyaAntes < 10000))
        {
            var otras = NuevasDeOtros(antesDeLaOrden, o);
            if (otras.Count > 0) { c["de_otros"] = otras; if (UltimaEntrada() != alLanzar) c["de_otros_dudoso"] = true; }
        }
        // Lo que generó esta orden es de Atlas: agent-desktop pulsa a veces con el ratón de verdad, y esa entrada contaría
        // como suya y haría salir el aviso de su pantalla sin que él tocara nada.
        if (UltimaEntrada() != entrada) ApuntarFin();
        if (medida)
        {
            c["caja"] = new[] { r1.L, r1.T, r1.R - r1.L, r1.B - r1.T }; c["paginas"] = Paginas(o).Count;
            c["quieta"] = r0.L == r1.L && r0.T == r1.T && r0.R == r1.R && r0.B == r1.B;
        }
        Console.Out.WriteLine(); Console.Out.WriteLine("ATLAS_FOCO " + Json(c));
        return codigo;
    }
    // ¿Salió bien esa orden de agent-desktop? Su última línea JSON dice `ok` (ver `_esc_sobre` en Python).
    static bool SalioBien(string salida)
    {
        string[] lineas = (salida ?? "").Split('\n');
        for (int i = lineas.Length - 1; i >= 0; i--)
        {
            string l = lineas[i].Trim(); if (!l.StartsWith("{")) continue;
            try { var e = NuevoJson().DeserializeObject(l) as Dictionary<string, object>; return e != null && B(e, "ok"); }
            catch { return false; }
        }
        return false;
    }

    static string Leer(IntPtr h)
    {
        IntPtr r; SendMessageTimeout(h, 0x000E, IntPtr.Zero, null, 2, 3000, out r);
        var sb = new StringBuilder(r.ToInt32() + 2);
        SendMessageTimeoutB(h, 0x000D, new IntPtr(sb.Capacity), sb, 2, 3000, out r);
        return sb.ToString();
    }

    static int Texto(Dictionary<string, object> d)
    {
        IntPtr ventana = new IntPtr(N(d, "ventana", 0)); string texto = S(d, "texto") ?? "";
        long x = N(d, "x", 0), y = N(d, "y", 0), w = N(d, "w", 0), a = N(d, "h", 0);
        var res = Dic(false);
        if (!IsWindow(ventana)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        var hallados = new List<IntPtr>();
        EnumChildWindows(ventana, delegate(IntPtr h, IntPtr l)
        {
            string c = Clase(h).ToLowerInvariant(); RECT r;
            if ((c.Contains("edit") || c.Contains("memo") || c.Contains("textbox") || c.Contains("scintilla")) && IsWindowVisible(h) && GetWindowRect(h, out r)
                && Math.Abs(r.L - x) <= 8 && Math.Abs(r.T - y) <= 8 && Math.Abs((r.R - r.L) - w) <= 16 && Math.Abs((r.B - r.T) - a) <= 16) hallados.Add(h);
            return true;
        }, IntPtr.Zero);
        if (hallados.Count != 1) { res["motivo"] = hallados.Count == 0 ? "sin_campo_propio" : "varios_campos"; return Decir(res); }
        IntPtr campo = hallados[0]; int estilo = GetWindowLong(campo, -16);
        string clase = Clase(campo).ToLowerInvariant(); bool rico = clase.Contains("richedit"), scintilla = clase.Contains("scintilla");
        res["clase"] = Clase(campo);
        if ((estilo & 0x0020) != 0) { res["motivo"] = "contrasena"; return Decir(res); }
        // El texto entero y dónde está su cursor: WM_GETTEXT y EM_GETSEL, sin tocar nada. El cursor, en posiciones del
        // TEXTO (en un RichEdit, cada salto cuenta uno para el control y dos en el texto) y solo si se sabe; Scintilla
        // (Notepad++) lo da en bytes, no en letras: no se dice.
        string modo = (S(d, "modo") ?? "").ToLowerInvariant(); IntPtr r2; int s0, s1;
        if (modo == "leer")
        {
            string todo = Leer(campo); res["ok"] = true; res["texto"] = todo; res["letras"] = todo.Length;
            if (!scintilla && Seleccion(campo, out s0, out s1) && s1 <= AlControl(todo, todo.Length, rico))
                res["cursor"] = new long[] { AlTexto(todo, s0, rico), AlTexto(todo, s1, rico) };
            return Decir(res);
        }
        if ((estilo & 0x0800) != 0) { res["motivo"] = "solo_lectura"; return Decir(res); }
        // Scintilla (Notepad++), por accesibilidad: cuenta sus posiciones en bytes del documento (UTF-8) y no en letras, así
        // que con una tilde EM_SETSEL caería en otro sitio; y si no atiende esos mensajes, igual contesta. Sin tocar nada:
        // Python sigue leyéndolo entero y poniéndolo con lo nuevo (`set-value`).
        if (scintilla && (modo == "anadir" || modo == "insertar" || modo == "cambiar")) { res["motivo"] = "scintilla"; return Decir(res); }
        if (Ancla(d, ventana)) ApuntarSi(d);
        var v = new Vigia(ventana.ToInt64(), false);
        string enviado = texto.Replace("\r\n", "\n").Replace("\r", "\n").Replace("\n", "\r\n"), antes = Leer(campo), esperado = enviado;
        IntPtr hecho;
        // Escribir sin borrar: añadir al final, insertar donde está su cursor o cambiar solo un trozo. Se pone la selección
        // (EM_SETSEL 0x00B1) y se sustituye solo esa (EM_REPLACESEL 0x00C2, que se deshace con Ctrl+Z); sin `modo`,
        // WM_SETTEXT como siempre. Lo que quedó se compara con lo esperado (`igual`).
        if (modo == "anadir" || modo == "insertar" || modo == "cambiar")
        {
            int i = antes.Length, j = antes.Length;
            if (modo == "cambiar")
            {
                string b = (S(d, "buscar") ?? "").Replace("\r\n", "\n").Replace("\r", "\n").Replace("\n", "\r\n");
                i = b.Length == 0 ? -1 : antes.IndexOf(b, StringComparison.Ordinal);
                if (i < 0) { res["motivo"] = "no_esta"; res["antes"] = antes.Length; return Decir(res); }
                j = i + b.Length;
            }
            else if (modo == "insertar")
            {
                // Donde está su cursor y, si él tiene algo seleccionado, DETRÁS: insertar no sustituye lo suyo. Si no se sabe dónde
                // está (EM_GETSEL no contestó), no se inserta en ningún sitio a ojo.
                if (!Seleccion(campo, out s0, out s1) || s1 > AlControl(antes, antes.Length, rico))
                { res["motivo"] = "sin_cursor"; res["antes"] = antes.Length; return Decir(res); }
                i = j = AlTexto(antes, s1, rico);
            }
            else if (antes.Length > 0 && enviado.Length > 0 && !char.IsWhiteSpace(antes[antes.Length - 1]) && !char.IsWhiteSpace(enviado[0]))
                enviado = ((estilo & 0x0004) != 0 ? "\r\n" : " ") + enviado;      // añadir: ni pegado a lo de antes
            esperado = antes.Substring(0, i) + enviado + antes.Substring(j);
            SendMessageTimeoutN(campo, 0x00B1, new IntPtr(AlControl(antes, i, rico)), new IntPtr(AlControl(antes, j, rico)), 2, 2000, out r2);
            hecho = SendMessageTimeout(campo, 0x00C2, new IntPtr(1), enviado, 2, 4000, out r2);
        }
        else hecho = SendMessageTimeout(campo, 0x000C, IntPtr.Zero, enviado, 2, 4000, out r2);
        if (hecho == IntPtr.Zero) { res["motivo"] = "no_contesto"; return Decir(res); }
        PostMessage(GetParent(campo), 0x0111, new IntPtr((0x0300 << 16) | (GetDlgCtrlID(campo) & 0xFFFF)), campo);
        v.Durante(300);
        string leido = Leer(campo);
        res["ok"] = true; res["igual"] = leido.Replace("\r", "") == esperado.Replace("\r", ""); res["letras"] = leido.Length;
        res["antes"] = antes.Length; res["foco"] = v.Cuenta();
        return Decir(res);
    }

    // Dónde tiene él el cursor: EM_GETSEL con punteros. Sin ellos devuelve -1 en cuanto una posición pasa de 65.535
    // letras, y `& 0xFFFF` daría 65.535 a las dos. false si no se sabe.
    static bool Seleccion(IntPtr campo, out int i, out int j)
    {
        int a = -1, b = -1; IntPtr r;
        bool hecho = SendMessageTimeoutP(campo, 0x00B0, ref a, ref b, 2, 2000, out r) != IntPtr.Zero;
        i = a; j = b;
        return hecho && a >= 0 && b >= a;
    }
    // En un RichEdit 2.0 o posterior (el Bloc de notas de Windows 11 es RichEditD2DPT) WM_GETTEXT da cada fin de párrafo
    // como "\r\n", pero EM_GETSEL y EM_SETSEL lo cuentan como UNA posición: sin convertir, `cambiar` sustituiría otro
    // trozo. AlControl: del índice en el texto a la posición del control.
    static int AlControl(string t, int i, bool rico)
    {
        if (!rico) return i;
        int n = 0, k = t.IndexOf("\r\n", StringComparison.Ordinal);
        while (k >= 0 && k < i) { n++; k = t.IndexOf("\r\n", k + 2, StringComparison.Ordinal); }
        return i - n;
    }
    // Y al revés: de la posición del control al índice en el texto.
    static int AlTexto(string t, int p, bool rico)
    {
        if (!rico) return Math.Min(Math.Max(p, 0), t.Length);
        int i = 0;
        for (int n = 0; n < p && i < t.Length; n++) i += (t[i] == '\r' && i + 1 < t.Length && t[i + 1] == '\n') ? 2 : 1;
        return i;
    }

    // Un botón clásico (con ventana propia) se pulsa avisando a su padre: no hace falta que esté delante.
    static int Pulsar(Dictionary<string, object> d)
    {
        IntPtr ventana = new IntPtr(N(d, "ventana", 0)); var res = Dic(false);
        long x = N(d, "x", 0), y = N(d, "y", 0), w = N(d, "w", 0), a = N(d, "h", 0);
        if (!IsWindow(ventana)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        var hallados = new List<IntPtr>();
        EnumChildWindows(ventana, delegate(IntPtr h, IntPtr l)
        {
            RECT r; int tipo = GetWindowLong(h, -16) & 0x0F;
            if (Clase(h).ToLowerInvariant() == "button" && tipo <= 1 && IsWindowVisible(h) && IsWindowEnabled(h) && GetWindowRect(h, out r)
                && Math.Abs(r.L - x) <= 6 && Math.Abs(r.T - y) <= 6 && Math.Abs((r.R - r.L) - w) <= 12 && Math.Abs((r.B - r.T) - a) <= 12) hallados.Add(h);
            return true;
        }, IntPtr.Zero);
        if (hallados.Count != 1) { res["motivo"] = hallados.Count == 0 ? "sin_boton_propio" : "varios_botones"; return Decir(res); }
        IntPtr boton = hallados[0]; if (Ancla(d, ventana)) ApuntarSi(d); var v = new Vigia(ventana.ToInt64(), false);
        PostMessage(GetParent(boton), 0x0111, new IntPtr(GetDlgCtrlID(boton) & 0xFFFF), boton);     // WM_COMMAND, BN_CLICKED
        v.Durante(500);
        res["ok"] = true; res["sigue"] = IsWindow(ventana) && IsWindowVisible(ventana); res["foco"] = v.Cuenta();
        return Decir(res);
    }

    static int Cerrar(Dictionary<string, object> d)
    {
        IntPtr h = new IntPtr(N(d, "ventana", 0)); var res = Dic(false);
        if (!IsWindow(h)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        var v = new Vigia(h.ToInt64(), false);
        PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero);
        long hasta = v.Ahora + N(d, "espera", 1800);
        while (v.Ahora < hasta && IsWindow(h) && IsWindowVisible(h)) { v.Mirar(true); Thread.Sleep(15); }
        res["ok"] = true; res["cerrada"] = !(IsWindow(h) && IsWindowVisible(h)); res["foco"] = v.Cuenta();
        return Decir(res);
    }

    static int Mostrar(Dictionary<string, object> d)
    {
        IntPtr h = new IntPtr(N(d, "ventana", 0)); var res = Dic(false);
        if (!IsWindow(h)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        var v = new Vigia(h.ToInt64(), false); bool minimizada = IsIconic(h);
        if (minimizada)
        {
            ShowWindowAsync(h, 4);                                              // SW_SHOWNOACTIVATE
            if (v.Suyo != IntPtr.Zero) SetWindowPos(h, v.Suyo, 0, 0, 0, 0, 0x0013);  // detrás de la suya, sin activar
            v.Durante(500);
        }
        res["ok"] = true; res["estaba_minimizada"] = minimizada; res["sigue_minimizada"] = IsIconic(h); res["foco"] = v.Cuenta();
        return Decir(res);
    }

    // ── LA VENTANA A TODA SU PANTALLA, SIN QUITARLE EL TECLADO: una ventana pequeña en una pantalla grande se usa peor.
    //    `Medida` dice lo que mide lo que SE VE de la ventana (sin el borde invisible de Windows 10/11,
    //    DWMWA_EXTENDED_FRAME_BOUNDS) frente a la zona útil de su monitor (sin la barra de tareas); la pide `canal` al
    //    elegirla y la da `agrandar` antes y después.
    static Dictionary<string, object> Medida(IntPtr h)
    {
        var m = new Dictionary<string, object>(); RECT r, f;
        if (!IsWindow(h) || IsIconic(h) || !GetWindowRect(h, out r)) return m;
        if (DwmGetWindowAttribute(h, 9, out f, 16) != 0) f = r;
        var mi = new MONITORINFO(); mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
        if (!GetMonitorInfo(MonitorFromWindow(h, 2), ref mi)) return m;
        RECT u = mi.rcWork; bool zoom = IsZoomed(h);
        m["ancho"] = f.R - f.L; m["alto"] = f.B - f.T; m["util_ancho"] = u.R - u.L; m["util_alto"] = u.B - u.T;
        m["maximizada"] = zoom; m["completa"] = CubreSuMonitor(h);
        m["ocupa"] = zoom || (f.L <= u.L + 2 && f.T <= u.T + 2 && f.R >= u.R - 2 && f.B >= u.B - 2);
        m["fija"] = (GetWindowLong(h, -16) & 0x00040000) == 0;                  // sin WS_THICKFRAME no cambia de tamaño
        return m;
    }
    // ShowWindow(SW_MAXIMIZE) ACTIVA la ventana: le quitaría el teclado. Aquí se lleva a la zona útil de su monitor con
    // SWP_NOACTIVATE | SWP_NOZORDER | SWP_NOOWNERZORDER (0x0214): ni se pone delante ni le toma el foco, y el borde invisible se
    // suma para que lo que se ve case con esa zona. Nunca sobre su pantalla completa (`SuyaACompleta`), ni en una ventana que no
    // cambia de tamaño (un diálogo). Si ya la ocupa, no se toca (`ya`). Al soltar no se restaura: queda como quedó.
    static int Agrandar(Dictionary<string, object> d)
    {
        IntPtr h = new IntPtr(N(d, "ventana", 0)); var res = Dic(false);
        if (!IsWindow(h)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        if (IsIconic(h)) { res["motivo"] = "minimizada"; return Decir(res); }
        DeAtlas = new IntPtr(N(d, "de_atlas", 0));      // lo que retiene Atlas no es su pantalla completa (ver DeAtlas)
        var antes = Medida(h); res["antes"] = antes;
        if (SuyaACompleta(h)) { res["motivo"] = "pantalla_completa"; return Decir(res); }
        if (antes.ContainsKey("ocupa") && ((bool)antes["ocupa"] || (bool)antes["completa"])) { res["ok"] = true; res["ya"] = true; return Decir(res); }
        if (antes.ContainsKey("fija") && (bool)antes["fija"]) { res["motivo"] = "fija"; return Decir(res); }
        RECT r, f; if (!GetWindowRect(h, out r)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        if (DwmGetWindowAttribute(h, 9, out f, 16) != 0) f = r;
        var mi = new MONITORINFO(); mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
        if (!GetMonitorInfo(MonitorFromWindow(h, 2), ref mi)) { res["motivo"] = "sin_monitor"; return Decir(res); }
        RECT u = mi.rcWork;
        int bl = Math.Max(0, Math.Min(20, f.L - r.L)), bt = Math.Max(0, Math.Min(20, f.T - r.T));
        int br = Math.Max(0, Math.Min(20, r.R - f.R)), bb = Math.Max(0, Math.Min(20, r.B - f.B));
        var v = new Vigia(h.ToInt64(), false);
        bool hecho = SetWindowPos(h, IntPtr.Zero, u.L - bl, u.T - bt, (u.R - u.L) + bl + br, (u.B - u.T) + bt + bb, 0x0214);
        v.Durante(300);
        res["ok"] = hecho; res["agrandada"] = hecho; if (!hecho) res["motivo"] = "no_se_dejo";
        res["despues"] = Medida(h); res["foco"] = v.Cuenta();
        return Decir(res);
    }

    // ABRIR SIN QUITARLE EL TECLADO. `Process.Start` abre con SW_SHOWNORMAL, que ACTIVA la ventana nueva: una tecla suya
    // caería en el programa recién abierto antes de que la guardia le devolviera el foco. .NET no tiene un estilo de
    // ventana que no active: con `sin_activar` se abre por ShellExecuteEx con SW_SHOWNOACTIVATE (4), sin diálogos de error
    // del shell (SEE_MASK_FLAG_NO_UI) y esperando a que el shell termine de lanzarlo (SEE_MASK_NOASYNC), en un hilo STA
    // como hace .NET. Si falla, `Process.Start`. Un programa que se pone delante por su cuenta, o que ignora `nShow` (las
    // apps de la Tienda), sigue con la guardia de siempre. Sin inicializadores en el struct (C# 5): `cbSize` se pone en el código.
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct SHELLEXECUTEINFO
    {
        public int cbSize; public uint fMask; public IntPtr hwnd;
        [MarshalAs(UnmanagedType.LPWStr)] public string lpVerb;
        [MarshalAs(UnmanagedType.LPWStr)] public string lpFile;
        [MarshalAs(UnmanagedType.LPWStr)] public string lpParameters;
        [MarshalAs(UnmanagedType.LPWStr)] public string lpDirectory;
        public int nShow; public IntPtr hInstApp; public IntPtr lpIDList;
        [MarshalAs(UnmanagedType.LPWStr)] public string lpClass;
        public IntPtr hkeyClass; public uint dwHotKey; public IntPtr hIcon; public IntPtr hProcess;
    }
    [DllImport("shell32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool ShellExecuteEx(ref SHELLEXECUTEINFO i);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    static bool AbrirSinActivar(string destino, string argumentos)
    {
        bool hecho = false;
        var hilo = new Thread(delegate()
        {
            try
            {
                var i = new SHELLEXECUTEINFO(); i.cbSize = Marshal.SizeOf(typeof(SHELLEXECUTEINFO));
                i.fMask = 0x00000400 | 0x00000040 | 0x00000100; i.lpVerb = "open"; i.lpFile = destino;
                i.lpParameters = string.IsNullOrEmpty(argumentos) ? null : argumentos; i.nShow = 4;
                hecho = ShellExecuteEx(ref i);
                if (i.hProcess != IntPtr.Zero) CloseHandle(i.hProcess);
            }
            catch { hecho = false; }
        });
        hilo.SetApartmentState(ApartmentState.STA); hilo.Start(); hilo.Join();
        return hecho;
    }

    static int Abrir(Dictionary<string, object> d)
    {
        var res = Dic(false); var v = new Vigia(0, true); var nuevas = new List<long>();
        var psi = new ProcessStartInfo(S(d, "destino")); psi.UseShellExecute = true;
        string argumentos = S(d, "argumentos"); if (!string.IsNullOrEmpty(argumentos)) psi.Arguments = argumentos;
        bool sinActivar = B(d, "sin_activar") && AbrirSinActivar(S(d, "destino"), argumentos);
        if (!sinActivar) { try { Process.Start(psi); } catch (Exception e) { res["error"] = e.Message; return Decir(res); } }
        long espera = N(d, "espera", 7000), desdeLaPrimera = -1, ultimaLista = -1000, inicio = v.Ahora;
        while (v.Ahora - inicio < espera)
        {
            v.Mirar(true); Thread.Sleep(15);
            if (v.Ahora - ultimaLista >= 150)
            {
                ultimaLista = v.Ahora;
                foreach (long h in Visibles())
                    if (!v.Existentes.Contains(h) && !nuevas.Contains(h) && !EsDelSistema(PidDe(new IntPtr(h)))) { nuevas.Add(h); if (desdeLaPrimera < 0) desdeLaPrimera = v.Ahora; }
            }
            if (desdeLaPrimera >= 0 && v.Ahora - desdeLaPrimera > 1600) break;
        }
        // Un programa de Chromium totalmente tapado no llega a construir su interfaz: se asoma sin darle el teclado. SOLO
        // Chromium: subir toda ventana nueva tapada dejaría Excel o Word ENCIMA de su reunión, su vídeo o su juego, y saldría
        // en lo que comparte; `nuevas` recoge además ventanas de otros programas. Y nunca sobre su pantalla completa.
        bool aPantallaCompleta = SuPantallaCompleta();
        foreach (long h in nuevas) { IntPtr w = new IntPtr(h); if (!aPantallaCompleta && EsChromium(w) && Tapada(w)) Subir(w); }
        // La activación tardía de lo que se abrió sin activar: un programa (PowerPoint) puede ponerse delante solo segundos
        // después. La guardia mete en sus `Existentes` todo lo que ve a la vista mientras él está en lo suyo, y una ventana que
        // ya estaba no es culpable: no podría devolverla. Por eso las ventanas nuevas del programa abierto van a la guardia
        // como vigiladas: no entran en `Existentes` y, si una (o lo que cuelga de ella) se pone delante sin un gesto ni un
        // clic suyo, es un robo y se le devuelve la suya. Solo con `sin_activar`, que es lo que la deja detrás de él a la vista.
        if (sinActivar) foreach (long h in DelPrograma(nuevas, S(d, "destino"))) v.Vigiladas.Add(h);
        DejarGuardia(v, 25);
        res["ok"] = true; res["nuevas"] = nuevas; res["foco"] = v.Cuenta(); res["sin_activar"] = sinActivar;
        // `del_programa`: las del programa que se abrió van también en la respuesta, y son lo único que Atlas apunta como de
        // la misión (`nuevas` recoge cualquier ventana nueva que no sea del sistema: una llamada, un recordatorio, un PDF que
        // abra él).
        res["del_programa"] = DelPrograma(nuevas, S(d, "destino"));
        return Decir(res);
    }
    // Las ventanas nuevas que son del programa que se abrió: las de su ejecutable si `destino` lo nombra (powerpnt.exe) y,
    // si no (una app de la Tienda, por su appid), las del proceso de la primera que salió. Otra que salga en esos segundos
    // (una que abrió él) no es del programa: la guardia no la vigila. Una carpeta no trae programa: la abre el Explorador,
    // que es del sistema y nunca está en `nuevas`.
    static List<long> DelPrograma(List<long> nuevas, string destino)
    {
        var suyas = new List<long>(); string exe = "";
        try { if (!string.IsNullOrEmpty(destino) && Directory.Exists(destino)) return suyas; }
        catch { }
        try { if (destino != null && destino.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) exe = Path.GetFileNameWithoutExtension(destino).ToLowerInvariant(); }
        catch { }
        uint primera = nuevas.Count > 0 ? PidDe(new IntPtr(nuevas[0])) : 0;
        foreach (long h in nuevas)
        {
            uint pid = PidDe(new IntPtr(h)); string nombre = "";
            if (exe.Length > 0) { try { nombre = Process.GetProcessById((int)pid).ProcessName.ToLowerInvariant(); } catch { } }
            if (exe.Length > 0 ? nombre == exe : pid != 0 && pid == primera) suyas.Add(h);
        }
        return suyas;
    }

    static bool EsChromium(IntPtr h) { return Clase(h).StartsWith("Chrome_WidgetWin"); }
    // ¿Está la ventana totalmente tapada por otras? Se prueban 25 puntos de su rectángulo.
    static bool Tapada(IntPtr h)
    {
        RECT r; if (!IsWindow(h) || IsIconic(h) || !GetWindowRect(h, out r)) return false;
        int w = r.R - r.L, a = r.B - r.T; if (w < 60 || a < 60) return false;
        for (int i = 1; i <= 5; i++)
            for (int j = 1; j <= 5; j++)
            {
                POINT p; p.X = r.L + w * i / 6; p.Y = r.T + a * j / 6;
                IntPtr tocada = WindowFromPoint(p);
                if (tocada != IntPtr.Zero && (tocada == h || GetAncestor(tocada, 2) == h)) return false;
            }
        return true;
    }
    // ¿Está él a pantalla completa? Su ventana de delante ocupa su monitor entero (una reunión, un vídeo, un juego en
    // ventana), o Windows lo dice (ocupado, Direct3D a pantalla completa o modo presentación: QUNS_BUSY 2,
    // QUNS_RUNNING_D3D_FULL_SCREEN 3, QUNS_PRESENTATION_MODE 4). Ahí no se sube nada encima. El escritorio y la barra de
    // tareas no cuentan.
    [StructLayout(LayoutKind.Sequential)] struct MONITORINFO { public int cbSize; public RECT rcMonitor; public RECT rcWork; public uint dwFlags; }
    [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr h, uint f);
    [DllImport("user32.dll")] static extern bool GetMonitorInfo(IntPtr m, ref MONITORINFO i);
    [DllImport("shell32.dll")] static extern int SHQueryUserNotificationState(out int estado);
    static bool SuPantallaCompleta()
    {
        try { int e; if (SHQueryUserNotificationState(out e) == 0 && (e == 2 || e == 3 || e == 4)) return true; } catch { }
        try
        {
            IntPtr f = GetForegroundWindow(); if (f == IntPtr.Zero || !IsWindow(f) || IsIconic(f)) return false;
            string c = Clase(f); if (c == "Progman" || c == "WorkerW" || c == "Shell_TrayWnd") return false;
            RECT r; if (!GetWindowRect(f, out r)) return false;
            var mi = new MONITORINFO(); mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
            if (!GetMonitorInfo(MonitorFromWindow(f, 2), ref mi)) return false;
            return r.L <= mi.rcMonitor.L && r.T <= mi.rcMonitor.T && r.R >= mi.rcMonitor.R && r.B >= mi.rcMonitor.B;
        }
        catch { return false; }
    }
    // ── SU PANTALLA COMPLETA NO SE LE QUITA NI SE LE TAPA. Lo que dice Windows de su estado (SHQueryUserNotificationState,
    //    `Quns`): 2 ocupado (QUNS_BUSY), 3 Direct3D a pantalla completa, 4 presentación, 7 una app de la Tienda delante
    //    (QUNS_APP). Con 2 o 7 solo cuenta si su ventana de delante cubre su monitor ENTERO: con la Calculadora,
    //    Configuración o WhatsApp de escritorio delante sale 7 y no cubren nada. `Poner` no lo mira nunca: devolverle el
    //    foco a él tiene que funcionar siempre.
    [DllImport("user32.dll")] static extern IntPtr MonitorFromPoint(POINT p, uint f);
    static int Quns() { try { int e; if (SHQueryUserNotificationState(out e) == 0) return e; } catch { } return 0; }
    // ¿Ocupa esa ventana su monitor entero, ni más ni menos? (Una maximizada deja fuera la barra de tareas y se sale unos px.)
    static bool CubreSuMonitor(IntPtr f)
    {
        try
        {
            if (f == IntPtr.Zero || !IsWindow(f) || IsIconic(f)) return false;
            string c = Clase(f); if (c == "Progman" || c == "WorkerW" || c == "Shell_TrayWnd") return false;
            RECT r; if (!GetWindowRect(f, out r)) return false;
            var mi = new MONITORINFO(); mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
            if (!GetMonitorInfo(MonitorFromWindow(f, 2), ref mi)) return false;
            return r.L == mi.rcMonitor.L && r.T == mi.rcMonitor.T && r.R == mi.rcMonitor.R && r.B == mi.rcMonitor.B;
        }
        catch { return false; }
    }
    // Lo que Atlas tiene delante a propósito no es suyo: la ventana que retiene (un juego que se maneja por lo que se ve,
    // hasta `soltar`), que manda Python en `de_atlas` (en el `aviso` de `fisico` y de `orden`, y en la carga de `asomar`).
    // Si no, con ese juego a pantalla completa, actuar en otro programa contestaría `pantalla_completa` aunque él no estuviera.
    static IntPtr DeAtlas;
    // ¿Tiene ÉL delante algo a pantalla completa? No, si lo de delante es del programa de `objetivo` (un juego que maneja Atlas),
    // ni si es lo que retiene Atlas (`DeAtlas`) o de su mismo programa.
    static bool SuyaACompleta(IntPtr objetivo)
    {
        int e = Quns(); IntPtr fg = GetForegroundWindow();
        if (!(e == 3 || e == 4 || ((e == 2 || e == 7) && CubreSuMonitor(fg)))) return false;
        // Las apps de la Tienda, por manejador: todas comparten el proceso de su marco (ApplicationFrameHost), así que otra
        // app de la Tienda a pantalla completa (su vídeo, su juego) contaría como de Atlas. Ahí solo es de Atlas la misma
        // ventana o una que cuelga de ella (`EsDeElla`). Con lo de delante de otro tipo, por programa.
        if (fg != IntPtr.Zero && Clase(fg) == "ApplicationFrameWindow")
            return !(DeAtlas != IntPtr.Zero && EsDeElla(fg, DeAtlas)) && !(objetivo != IntPtr.Zero && EsDeElla(fg, objetivo));
        if (fg != IntPtr.Zero && DeAtlas != IntPtr.Zero && (fg == DeAtlas || (IsWindow(DeAtlas) && PidDe(fg) == PidDe(DeAtlas)))) return false;
        return objetivo == IntPtr.Zero || fg == IntPtr.Zero || PidDe(fg) != PidDe(objetivo);
    }
    // ¿Taparía la flecha su pantalla completa en ese punto? Con Direct3D a pantalla completa (3), siempre; con 2 o 7, si su
    // ventana de delante cubre su monitor y el punto cae en ese monitor.
    static bool TapariaSuPantalla(int x, int y)
    {
        int e = Quns(); if (e == 3) return true;
        if (e != 2 && e != 7) return false;
        IntPtr fg = GetForegroundWindow(); if (!CubreSuMonitor(fg)) return false;
        POINT q; q.X = x; q.Y = y; return MonitorFromPoint(q, 2) == MonitorFromWindow(fg, 2);
    }
    // La pone encima de las demás SIN activarla: el teclado sigue en la ventana del usuario. Nunca encima de su pantalla
    // completa: devuelve si la subió. La llaman `Asomar`, `Abrir` y la guardia de recién abierto.
    static bool Subir(IntPtr h)
    {
        if (SuyaACompleta(h)) return false;
        SetWindowPos(h, new IntPtr(-1), 0, 0, 0, 0, 0x0053);
        SetWindowPos(h, new IntPtr(-2), 0, 0, 0, 0, 0x0053);
        return true;
    }

    static int Sondeo(Dictionary<string, object> d)
    {
        IntPtr h = new IntPtr(N(d, "ventana", 0)); var res = Dic(false);
        if (!IsWindow(h)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        int campos = 0, botones = 0;
        EnumChildWindows(h, delegate(IntPtr c, IntPtr l)
        {
            string cl = Clase(c).ToLowerInvariant();
            if (cl == "button") botones++;
            else if (cl.Contains("edit") || cl.Contains("memo") || cl.Contains("textbox") || cl.Contains("scintilla")) campos++;
            return true;
        }, IntPtr.Zero);
        res["ok"] = true; res["clase"] = Clase(h); res["chromium"] = EsChromium(h); res["tapada"] = Tapada(h);
        res["minimizada"] = IsIconic(h); res["campos"] = campos; res["botones"] = botones; res["paginas"] = Paginas(h).Count;
        return Decir(res);
    }

    static int Asomar(Dictionary<string, object> d)
    {
        IntPtr h = new IntPtr(N(d, "ventana", 0)); var res = Dic(false);
        if (!IsWindow(h)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        DeAtlas = new IntPtr(N(d, "de_atlas", 0));      // lo que retiene Atlas no es su pantalla completa (ver DeAtlas)
        var v = new Vigia(h.ToInt64(), false); bool tapada = Tapada(h);
        // Con él a pantalla completa no se sube, y se dice: quien llama no cuenta que la puso encima.
        if (tapada) { if (Subir(h)) v.Durante(250); else res["no_asomada"] = "pantalla_completa"; }
        res["ok"] = true; res["estaba_tapada"] = tapada; res["sigue_tapada"] = tapada && Tapada(h); res["foco"] = v.Cuenta();
        return Decir(res);
    }

    // Tras abrir un programa, un vigía suelto se queda unos segundos: el actualizador, la pantalla de inicio de
    // sesión o la ventana principal pueden llegar después (medido: el instalador de Spotify se quedó con el foco).
    static void DejarGuardia(Vigia v, int segundos)
    {
        try
        {
            var carga = new Dictionary<string, object>();
            carga["suyo"] = v.Suyo.ToInt64(); carga["segundos"] = segundos; carga["existentes"] = new List<long>(v.Existentes);
            carga["objetivo"] = v.Objetivo.ToInt64();
            if (v.Vigiladas.Count > 0) carga["vigiladas"] = new List<long>(v.Vigiladas);     // ver `Abrir`
            var psi = new ProcessStartInfo(System.Reflection.Assembly.GetExecutingAssembly().Location,
                "guardia " + Convert.ToBase64String(Encoding.UTF8.GetBytes(Json(carga))));
            psi.UseShellExecute = true; psi.WindowStyle = ProcessWindowStyle.Hidden;    // sin heredar la salida de quien espera
            Process.Start(psi);
        }
        catch { }
    }

    // La guardia de un programa recién abierto se retira cuando Atlas va a poner su ventana delante A PROPÓSITO (la
    // orden `fisico`): es otro proceso, no lo sabe, y le devolvería el foco al usuario en mitad de la acción.
    const string FinDeGuardia = "Local\\AtlasFinDeGuardia";
    static void RetirarGuardias()
    {
        try
        {
            EventWaitHandle g;
            if (EventWaitHandle.TryOpenExisting(FinDeGuardia, out g)) { g.Set(); Thread.Sleep(90); g.Reset(); g.Dispose(); }
        }
        catch { }
    }

    static int Guardia(Dictionary<string, object> d)
    {
        var v = new Vigia(N(d, "objetivo", 0), false);
        IntPtr suyo = new IntPtr(N(d, "suyo", 0));
        if (IsWindow(suyo)) { v.Suyo = suyo; v.PidSuyo = PidDe(suyo); }
        object lista;
        if (d.TryGetValue("existentes", out lista) && lista is IEnumerable)
        {
            v.Existentes = new HashSet<long>();
            foreach (object o in (IEnumerable)lista) { try { v.Existentes.Add(Convert.ToInt64(o)); } catch { } }
        }
        // Las del programa recién abierto sin activar (ver `Abrir`): fuera de `Existentes`, y culpables si se ponen
        // delante sin un gesto ni un clic suyo (`Culpable`).
        if (d.TryGetValue("vigiladas", out lista) && lista is IEnumerable)
            foreach (object o in (IEnumerable)lista) { try { long vh = Convert.ToInt64(o); v.Vigiladas.Add(vh); v.Existentes.Remove(vh); } catch { } }
        long fin = N(d, "segundos", 25) * 1000;
        EventWaitHandle retirada = null;
        try { retirada = new EventWaitHandle(false, EventResetMode.ManualReset, FinDeGuardia); } catch { }
        while (v.Ahora < fin)
        {
            if (retirada != null && retirada.WaitOne(0)) break;
            v.Mirar(true); Thread.Sleep(30);
            IntPtr fg = GetForegroundWindow();                       // y si lo que salió es de Chromium y quedó tapado, se asoma
            if (fg == v.Suyo) foreach (long h in Visibles())
                if (!v.Existentes.Contains(h) && !v.Vigiladas.Contains(h)) { IntPtr w = new IntPtr(h); v.Existentes.Add(h); if (!EsDelSistema(PidDe(w)) && EsChromium(w) && Tapada(w)) Subir(w); }
        }
        return 0;
    }

    // ── El canal web: el DevTools de un programa hecho con Chromium (Spotify, Discord, VS Code…).
    //    Con él se lee su página y se le pulsa y escribe DENTRO: su ventana no tiene que estar delante ni
    //    recibe el teclado del usuario. Lo abre el propio programa cuando arranca con --remote-debugging-port.
    class Cdp
    {
        ClientWebSocket ws = new ClientWebSocket(); int n; JavaScriptSerializer js = NuevoJson();
        public Cdp(string url, int plazo)
        {
            var t = ws.ConnectAsync(new Uri(url), CancellationToken.None);
            if (!t.Wait(plazo)) throw new TimeoutException("el canal no contesto al conectar");
        }
        string Recibir(int plazo)
        {
            var ms = new MemoryStream(); var buf = new ArraySegment<byte>(new byte[1 << 16]);
            while (true)
            {
                var t = ws.ReceiveAsync(buf, CancellationToken.None);
                if (!t.Wait(Math.Max(1, plazo))) return null;
                if (t.Result.MessageType == WebSocketMessageType.Close) return null;
                ms.Write(buf.Array, 0, t.Result.Count);
                if (t.Result.EndOfMessage) break;
            }
            return Encoding.UTF8.GetString(ms.ToArray());
        }
        public Dictionary<string, object> Pedir(string metodo, object parametros, int plazo)
        {
            int mio = ++n; var m = new Dictionary<string, object>();
            m["id"] = mio; m["method"] = metodo; m["params"] = parametros ?? new Dictionary<string, object>();
            byte[] b = Encoding.UTF8.GetBytes(js.Serialize(m));
            if (!ws.SendAsync(new ArraySegment<byte>(b), WebSocketMessageType.Text, true, CancellationToken.None).Wait(plazo))
                throw new TimeoutException(metodo + ": no se pudo enviar");
            var reloj = Stopwatch.StartNew();
            while (reloj.ElapsedMilliseconds < plazo)
            {
                string txt = Recibir(plazo - (int)reloj.ElapsedMilliseconds);
                if (txt == null) break;
                var d = js.Deserialize<Dictionary<string, object>>(txt);
                object id; if (!d.TryGetValue("id", out id) || id == null || Convert.ToInt32(id) != mio) continue;
                object err; if (d.TryGetValue("error", out err) && err != null) throw new Exception(metodo + ": " + js.Serialize(err));
                object res; d.TryGetValue("result", out res);
                return res as Dictionary<string, object> ?? new Dictionary<string, object>();
            }
            throw new TimeoutException(metodo + ": sin respuesta en " + plazo + " ms");
        }
        public void Cerrar() { try { ws.Abort(); } catch { } }
    }

    // `$nombre.campo` -> lo que guardó un paso anterior: un clic usa las coordenadas que acaba de dar la página.
    static object Resolver(object v, Dictionary<string, object> vars)
    {
        var txt = v as string;
        if (txt != null)
        {
            if (!txt.StartsWith("$")) return txt;
            object actual = vars;
            foreach (string parte in txt.Substring(1).Split('.'))
            {
                var dic = actual as Dictionary<string, object>;
                if (dic == null || !dic.TryGetValue(parte, out actual)) return null;
            }
            return actual;
        }
        var d = v as Dictionary<string, object>;
        if (d != null) { var o = new Dictionary<string, object>(); foreach (var kv in d) o[kv.Key] = Resolver(kv.Value, vars); return o; }
        var l = v as IList;
        if (l != null) { var o = new ArrayList(); foreach (object x in l) o.Add(Resolver(x, vars)); return o; }
        return v;
    }
    static bool Cierto(object v)
    {
        if (v == null) return false;
        if (v is bool) return (bool)v;
        if (v is string) return ((string)v).Length > 0;
        try { return Convert.ToDouble(v, System.Globalization.CultureInfo.InvariantCulture) != 0; } catch { return true; }
    }
    static double Num(object v) { try { return Convert.ToDouble(v, System.Globalization.CultureInfo.InvariantCulture); } catch { return 0; } }
    static string Bajar(string url)
    {
        using (var c = new WebClient()) { c.Proxy = null; c.Encoding = Encoding.UTF8; return c.DownloadString(url); }
    }

    // La página del programa: la que se titula como su ventana, o la primera que haya.
    static string PaginaDe(int puerto, string titulo)
    {
        string primera = null;
        foreach (object o in (IEnumerable)NuevoJson().DeserializeObject(Bajar("http://127.0.0.1:" + puerto + "/json")))
        {
            var p = o as Dictionary<string, object>; if (p == null || S(p, "type") != "page") continue;
            string url = S(p, "url") ?? "", ws = S(p, "webSocketDebuggerUrl");
            if (ws == null || url.StartsWith("devtools://")) continue;
            if (!string.IsNullOrEmpty(titulo) && string.Equals((S(p, "title") ?? "").Trim(), titulo.Trim(), StringComparison.OrdinalIgnoreCase)) return ws;
            if (primera == null) primera = ws;
        }
        return primera;
    }

    static void Raton(Cdp c, string tipo, double x, double y, string boton, int clics, int plazo)
    {
        var p = new Dictionary<string, object>();
        p["type"] = tipo; p["x"] = x; p["y"] = y; p["button"] = boton; p["clickCount"] = clics;
        p["buttons"] = tipo == "mousePressed" ? (boton == "right" ? 2 : 1) : 0;
        c.Pedir("Input.dispatchMouseEvent", p, plazo);
    }

    // Lo que distingue un estado de la página de otro: barato de calcular y sin temporizadores.
    static string Firma(Cdp c, int plazo)
    {
        var p = new Dictionary<string, object>(); p["returnByValue"] = true;
        p["expression"] = "(() => { const b = document.body; return document.title + '|' + location.href + '|' + document.getElementsByTagName('*').length + '|' + (b ? b.innerText.length : 0); })()";
        var r = c.Pedir("Runtime.evaluate", p, plazo);
        object rr; r.TryGetValue("result", out rr); var dic = rr as Dictionary<string, object>; object valor = null;
        if (dic != null) dic.TryGetValue("value", out valor);
        return Convert.ToString(valor);
    }

    // Una orden = una lista de pasos que se ejecutan aquí, en la PC, sin volver al servidor entre uno y otro.
    static int Web(Dictionary<string, object> d)
    {
        var res = Dic(false); var vars = new Dictionary<string, object>(); res["vars"] = vars;
        int plazo = (int)N(d, "plazo", 15000); var reloj = Stopwatch.StartNew(); Cdp c = null; int i = -1;
        try
        {
            string ws = PaginaDe((int)N(d, "puerto", 0), S(d, "titulo"));
            if (ws == null) { res["error"] = "sin_pagina"; return Decir(res); }
            c = new Cdp(ws, 5000);
            object lista; d.TryGetValue("pasos", out lista);
            foreach (object bruto in (IEnumerable)(lista ?? new ArrayList()))
            {
                i++;
                var paso = bruto as Dictionary<string, object>; if (paso == null) continue;
                if (paso.ContainsKey("si") && !Cierto(Resolver(paso["si"], vars))) continue;
                if (paso.ContainsKey("no") && Cierto(Resolver(paso["no"], vars))) continue;
                int queda = Math.Max(500, plazo - (int)reloj.ElapsedMilliseconds);
                string en = S(paso, "en");
                if (paso.ContainsKey("js"))
                {
                    var p = new Dictionary<string, object>();
                    p["expression"] = Convert.ToString(Resolver(paso["js"], vars)); p["returnByValue"] = true; p["awaitPromise"] = true;
                    p["userGesture"] = true;
                    var r = c.Pedir("Runtime.evaluate", p, queda);
                    object exc; if (r.TryGetValue("exceptionDetails", out exc) && exc != null)
                    { res["error"] = "js: " + Json(exc); res["paso"] = i; return Decir(res); }
                    object rr; r.TryGetValue("result", out rr); var dic = rr as Dictionary<string, object>; object valor = null;
                    if (dic != null) dic.TryGetValue("value", out valor);
                    if (en != null) vars[en] = valor;
                }
                else if (paso.ContainsKey("raton"))
                {
                    string que = S(paso, "raton"); double x = Num(Resolver(paso["x"], vars)), y = Num(Resolver(paso["y"], vars));
                    if (que == "rueda")
                    {
                        var p = new Dictionary<string, object>();
                        p["type"] = "mouseWheel"; p["x"] = x; p["y"] = y; p["deltaX"] = 0; p["deltaY"] = Num(Resolver(paso["dy"], vars));
                        c.Pedir("Input.dispatchMouseEvent", p, queda);
                    }
                    else
                    {
                        string boton = que == "derecho" ? "right" : "left";
                        Raton(c, "mouseMoved", x, y, "none", 0, queda);
                        if (que != "mover")
                        {
                            Raton(c, "mousePressed", x, y, boton, 1, queda); Raton(c, "mouseReleased", x, y, boton, 1, queda);
                            if (que == "doble") { Raton(c, "mousePressed", x, y, boton, 2, queda); Raton(c, "mouseReleased", x, y, boton, 2, queda); }
                        }
                    }
                }
                else if (paso.ContainsKey("texto"))
                {
                    var p = new Dictionary<string, object>(); p["text"] = Convert.ToString(Resolver(paso["texto"], vars));
                    c.Pedir("Input.insertText", p, queda);
                }
                else if (paso.ContainsKey("tecla"))
                {
                    var t = Resolver(paso["tecla"], vars) as Dictionary<string, object>; if (t == null) continue;
                    foreach (string tipo in new[] { "rawKeyDown", "char", "keyUp" })
                    {
                        string letra = S(t, "text") ?? "";
                        if (tipo == "char" && (letra.Length == 0 || (N(t, "mod", 0) & 7) != 0)) continue;
                        var p = new Dictionary<string, object>();
                        p["type"] = tipo; p["key"] = S(t, "key"); p["code"] = S(t, "code") ?? "";
                        p["windowsVirtualKeyCode"] = N(t, "vk", 0); p["nativeVirtualKeyCode"] = N(t, "vk", 0); p["modifiers"] = N(t, "mod", 0);
                        if (tipo == "char") p["text"] = letra;
                        c.Pedir("Input.dispatchKeyEvent", p, queda);
                    }
                }
                else if (paso.ContainsKey("espera")) Thread.Sleep((int)Math.Max(0, Math.Min(10000, Num(Resolver(paso["espera"], vars)))));
                else if (paso.ContainsKey("asentar"))
                {   // Esperar a que la página deje de cambiar. El reloj lo lleva ESTE proceso y no un temporizador de la
                    // página: una ventana tapada o minimizada los frena a uno por segundo (medido: un clic de 7,7 s).
                    var a = paso["asentar"] as Dictionary<string, object> ?? new Dictionary<string, object>();
                    int quieto = (int)N(a, "quieto", 300), tope = (int)N(a, "tope", 2500), cambio = (int)N(a, "cambio", 0);
                    string firma = null; long igualDesde = 0;
                    // `desde`: la firma de ANTES de actuar. Hasta `cambio` ms se espera a que la página deje de ser esa
                    // (medido: tras un Intro, Spotify tarda más en traer los resultados que en «quedarse quieto»).
                    string desde = a.ContainsKey("desde") ? Convert.ToString(Resolver(a["desde"], vars)) : null;
                    var r2 = Stopwatch.StartNew(); Thread.Sleep((int)N(a, "antes", 120));
                    while (r2.ElapsedMilliseconds < tope)
                    {
                        string ahora = Firma(c, queda);
                        if (desde != null && cambio > 0 && ahora == desde && r2.ElapsedMilliseconds < cambio) { Thread.Sleep(90); continue; }
                        if (ahora != firma) { firma = ahora; igualDesde = r2.ElapsedMilliseconds; }
                        else if (r2.ElapsedMilliseconds - igualDesde >= quieto) break;
                        Thread.Sleep(90);
                    }
                    if (en != null) vars[en] = r2.ElapsedMilliseconds;
                    vars["cambio"] = desde == null || firma != desde;
                }
                else if (paso.ContainsKey("firma")) { if (en != null) vars[en] = Firma(c, queda); }
                else if (paso.ContainsKey("captura"))
                {
                    var p = new Dictionary<string, object>(); p["format"] = "png";
                    var r = c.Pedir("Page.captureScreenshot", p, queda);
                    string ruta = Convert.ToString(Resolver(paso["captura"], vars));
                    File.WriteAllBytes(ruta, Convert.FromBase64String(S(r, "data") ?? ""));
                    if (en != null) vars[en] = ruta;
                }
                else if (paso.ContainsKey("cdp"))
                {
                    object pp; paso.TryGetValue("params", out pp);
                    var r = c.Pedir(S(paso, "cdp"), Resolver(pp, vars), queda);
                    if (en != null) vars[en] = r;
                }
            }
            res["ok"] = true;
        }
        catch (Exception e)
        {
            Exception b = e; while (b.InnerException != null) b = b.InnerException;
            res["error"] = b.GetType().Name + ": " + b.Message; res["paso"] = i;
        }
        finally { if (c != null) c.Cerrar(); }
        res["ms"] = reloj.ElapsedMilliseconds;
        return Decir(res);
    }

    static string LineaDe(int pid)
    {
        try
        {
            using (var b = new System.Management.ManagementObjectSearcher("SELECT CommandLine FROM Win32_Process WHERE ProcessId = " + pid))
                foreach (System.Management.ManagementObject o in b.Get()) return Convert.ToString(o["CommandLine"]);
        }
        catch { }
        return "";
    }

    // De quién es una ventana (o un proceso), si es de Chromium y si tiene el canal abierto. Y un puerto libre,
    // por si hay que abrirlo.
    static int Canal(Dictionary<string, object> d)
    {
        var res = Dic(false); long hv = N(d, "ventana", 0); uint pid = (uint)N(d, "pid", 0);
        if (hv != 0)
        {
            IntPtr h = new IntPtr(hv);
            if (!IsWindow(h)) { res["motivo"] = "sin_ventana"; return Decir(res); }
            pid = PidDe(h); res["chromium"] = EsChromium(h); res["clase"] = Clase(h); res["minimizada"] = IsIconic(h); res["tapada"] = Tapada(h);
            res["paginas"] = Paginas(h).Count;
            if (!IsIconic(h)) res["medida"] = Medida(h);        // lo que mide frente a su pantalla (ver `Medida`)
        }
        // `edad`: los segundos que lleva vivo ese proceso (¿ya corría antes de que la misión lo «abriera»?).
        string exe = ""; try { var pr = Process.GetProcessById((int)pid); res["edad"] = (long)(DateTime.Now - pr.StartTime).TotalSeconds; exe = pr.MainModule.FileName; } catch { }
        int puerto = 0;
        var m = System.Text.RegularExpressions.Regex.Match(LineaDe((int)pid) ?? "", @"--remote-debugging-port=(\d+)");
        if (m.Success) int.TryParse(m.Groups[1].Value, out puerto);
        bool vivo = false;
        if (puerto > 0) { try { Bajar("http://127.0.0.1:" + puerto + "/json/version"); vivo = true; } catch { } }
        int libre = 0;
        try { var l = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 0); l.Start(); libre = ((IPEndPoint)l.LocalEndpoint).Port; l.Stop(); } catch { }
        res["ok"] = true; res["pid"] = (long)pid; res["exe"] = exe; res["puerto"] = vivo ? puerto : 0; res["libre"] = libre;
        return Decir(res);
    }

    // ── El puntero visible: una flecha de Atlas que va hasta donde se actúa en una ventana
    //    nativa. No es el ratón del usuario (ese no se mueve), no recibe clics y no toma el foco.
    static string FicheroDelPuntero()
    {
        string d = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Atlas", "escritorio");
        Directory.CreateDirectory(d); return Path.Combine(d, "puntero.json");
    }

    // La flecha a su tamaño. El ayudante es consciente de los ppp (`SetProcessDPIAware`): con su pantalla al 150 % una
    // flecha de 96 px se vería a la mitad, y el rótulo se cortaría (la letra, en puntos, crece y su caja, en píxeles, no).
    // Todo sale de los ppp del sistema al arrancar (`Medir`).
    [DllImport("user32.dll")] static extern IntPtr GetDC(IntPtr h);
    [DllImport("user32.dll")] static extern int ReleaseDC(IntPtr h, IntPtr dc);
    [DllImport("gdi32.dll")] static extern int GetDeviceCaps(IntPtr dc, int cual);

    class Lienzo : Form
    {
        // A 96 ppp (al 100 %); `Medir` los escala. 480 de ancho: el rótulo dice lo que hace («Atlas · Pulsando «Guardar»…»,
        // hasta 54 letras), y a 420 se corta.
        public static int Lado = 96, Ancho = 480, Alto = 96; public static float Escala = 1f;
        // `oculta`: donde iba no se ve, y se espera fuera de la pantalla. `soloRotulo`: solo la caja del rótulo, sin flecha
        // ni onda (el ayudante de Office, cuando lo que cambió no está a la vista).
        double x, y, dx, dy; bool situado, oculta, soloRotulo; long clicHasta = -1; int clics = -1; string texto = ""; long ultima; long marca;
        Stopwatch reloj = Stopwatch.StartNew(); System.Windows.Forms.Timer pulso = new System.Windows.Forms.Timer();
        string fichero = FicheroDelPuntero(); int vida;
        static void Medir()
        {
            try
            {
                IntPtr dc = GetDC(IntPtr.Zero);
                if (dc != IntPtr.Zero)
                {
                    try { int ppp = GetDeviceCaps(dc, 88); if (ppp > 0) Escala = Math.Max(1f, Math.Min(4f, ppp / 96f)); }   // 88: LOGPIXELSX
                    finally { ReleaseDC(IntPtr.Zero, dc); }
                }
            }
            catch { }
            Lado = (int)(96 * Escala); Ancho = (int)(480 * Escala); Alto = (int)(96 * Escala);
        }
        public Lienzo(int segundos)
        {
            Medir();
            vida = segundos * 1000; FormBorderStyle = FormBorderStyle.None; ShowInTaskbar = false; TopMost = true; StartPosition = FormStartPosition.Manual;
            BackColor = Color.FromArgb(1, 2, 3); TransparencyKey = BackColor; Size = new Size(Ancho, Alto); DoubleBuffered = true;
            Location = new Point(-5000, -5000);
            pulso.Interval = 16; pulso.Tick += delegate { Paso(); }; pulso.Start();
        }
        protected override bool ShowWithoutActivation { get { return true; } }
        protected override CreateParams CreateParams
        {   // por capas, deja pasar los clics, sin botón en la barra, no se activa nunca, encima de todo
            get { var p = base.CreateParams; p.ExStyle |= 0x80000 | 0x20 | 0x80 | 0x08000000 | 0x8; return p; }
        }
        void Leer()
        {
            try
            {
                long m = File.GetLastWriteTimeUtc(fichero).Ticks; if (m == marca) return;
                var d = NuevoJson().Deserialize<Dictionary<string, object>>(File.ReadAllText(fichero, Encoding.UTF8));
                marca = m;      // solo si se leyó entero: a medio escribir, se vuelve a leer en el paso siguiente
                // Sin `x` ni `y` (el ayudante de Office, cuando aún no tiene punto) se queda donde estaba; y si nunca tuvo uno,
                // no se sitúa en la esquina de la pantalla.
                bool conPunto = d.ContainsKey("x") && d.ContainsKey("y");
                dx = N(d, "x", (long)dx); dy = N(d, "y", (long)dy); texto = S(d, "texto") ?? "";
                oculta = B(d, "oculta"); soloRotulo = B(d, "solo_rotulo");
                int c = (int)N(d, "clic", 0);
                if (!situado && conPunto && !oculta)
                {   // Sale desde donde quedó la última vez; la primera, desde un poco más allá del destino.
                    x = N(d, "de_x", (long)dx + 140); y = N(d, "de_y", (long)dy + 90); situado = true; clics = c - (int)N(d, "pulsa", 0);
                }
                if (situado && c != clics) { clics = c; clicHasta = -2; }      // -2: en cuanto llegue
                ultima = reloj.ElapsedMilliseconds;
            }
            catch { }
        }
        void Paso()
        {
            Leer();
            if (!situado) { if (reloj.ElapsedMilliseconds > 3000) Close(); return; }
            if (oculta)
            {   // Donde iba no se ve: fuera de la pantalla hasta la próxima escritura sin `oculta`.
                SetWindowPos(Handle, new IntPtr(-1), -32000, -32000, Ancho, Alto, 0x0010 | 0x0040);
                if (reloj.ElapsedMilliseconds - ultima > vida) Close();
                return;
            }
            double fx = dx - x, fy = dy - y, dist = Math.Sqrt(fx * fx + fy * fy);
            if (dist > 1.5) { double k = Math.Min(1.0, 0.24 + 6.0 / Math.Max(dist, 1)); x += fx * k; y += fy * k; }
            else { x = dx; y = dy; if (clicHasta == -2) clicHasta = reloj.ElapsedMilliseconds + 420; }
            SetWindowPos(Handle, new IntPtr(-1), (int)x - Lado / 2, (int)y - Lado / 2, Ancho, Alto, 0x0010 | 0x0040);
            Invalidate();
            if (reloj.ElapsedMilliseconds - ultima > vida) Close();
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics; g.SmoothingMode = SmoothingMode.AntiAlias; int c = Lado / 2; float k = Escala;
            long ahora = reloj.ElapsedMilliseconds;
            if (!soloRotulo)
            {
                if (clicHasta > 0 && ahora < clicHasta)
                {
                    float t = 1f - (clicHasta - ahora) / 420f; int r = (int)((8 + 30 * t) * k);
                    using (var p = new Pen(Color.FromArgb(56, 189, 248), (3f * (1f - t) + 1f) * k)) g.DrawEllipse(p, c - r, c - r, 2 * r, 2 * r);
                    using (var b = new SolidBrush(Color.FromArgb(56, 189, 248))) g.FillEllipse(b, c - 5 * k, c - 5 * k, 10 * k, 10 * k);
                }
                var flecha = new[] { new PointF(c, c), new PointF(c, c + 22 * k), new PointF(c + 6 * k, c + 17 * k), new PointF(c + 10 * k, c + 26 * k),
                                     new PointF(c + 14 * k, c + 24 * k), new PointF(c + 10 * k, c + 15 * k), new PointF(c + 17 * k, c + 15 * k) };
                using (var b = new SolidBrush(Color.FromArgb(14, 165, 233))) g.FillPolygon(b, flecha);
                using (var p = new Pen(Color.White, 1.6f * k)) g.DrawPolygon(p, flecha);
            }
            // Lo que hace, con «Atlas · » delante si no lo trae.
            string rotulo = string.IsNullOrEmpty(texto) ? "Atlas" : texto.StartsWith("Atlas", StringComparison.Ordinal) ? texto : "Atlas · " + texto;
            // La letra, en píxeles (12 a 96 ppp: los 9 puntos de antes) y escalada como lo demás.
            using (var f = new Font("Segoe UI", 12f * k, FontStyle.Bold, GraphicsUnit.Pixel))
            {
                var m = g.MeasureString(rotulo, f); var caja = new RectangleF(c + 20 * k, c + 18 * k, Math.Min(m.Width + 12 * k, Ancho - c - 24 * k), m.Height + 4 * k);
                using (var b = new SolidBrush(Color.FromArgb(15, 23, 42))) g.FillRectangle(b, caja);
                using (var b = new SolidBrush(Color.FromArgb(224, 242, 254))) g.DrawString(rotulo, f, b, new RectangleF(caja.X + 6 * k, caja.Y + 2 * k, caja.Width - 8 * k, caja.Height));
            }
        }
    }

    // Dice a dónde va la flecha (y si pulsa) y espera a que llegue. La dibuja un proceso aparte que se queda
    // unos segundos: entre una acción y la siguiente no desaparece.
    // Solo donde se ve: con `ventana` (la que maneja Atlas), si en ese punto no está ella (otra ventana encima, la suya) la
    // flecha se esconde (`oculta`) en vez de pintarse sobre lo suyo, sin apuntar un clic que no se ve; y si el Lienzo no
    // estaba vivo, no se lanza. Con `SeVeEnElla`, no con `EnElla`: otra ventana principal del mismo programa (otro
    // documento de Word, otro libro, otra ventana de Chrome) también tapa.
    static bool Apuntar(Dictionary<string, object> d)
    {
        string fichero = FicheroDelPuntero(); var estado = new Dictionary<string, object>(); long clic = 0;
        try
        {
            var previo = NuevoJson().Deserialize<Dictionary<string, object>>(File.ReadAllText(fichero, Encoding.UTF8));
            clic = N(previo, "clic", 0);
            // Sale de donde estaba; si lo último no tenía punto (escondida, o el ayudante de Office sin él), de lo de siempre.
            if (previo.ContainsKey("x") && previo.ContainsKey("y")) { estado["de_x"] = N(previo, "x", 0); estado["de_y"] = N(previo, "y", 0); }
        }
        catch { }
        int pulsa = (B(d, "pulsa") || N(d, "pulsa", 0) != 0) ? 1 : 0;
        IntPtr h = new IntPtr(N(d, "ventana", 0));
        bool oculta = h != IntPtr.Zero && !SeVeEnElla(h, (int)(N(d, "x", 0) + AX), (int)(N(d, "y", 0) + AY));
        // Ni encima de su pantalla completa: un juego, un vídeo o una presentación.
        if (!oculta && TapariaSuPantalla((int)(N(d, "x", 0) + AX), (int)(N(d, "y", 0) + AY))) oculta = true;
        estado["texto"] = S(d, "texto") ?? "";
        if (oculta) { estado["oculta"] = true; estado["clic"] = clic; }
        else { estado["x"] = N(d, "x", 0) + AX; estado["y"] = N(d, "y", 0) + AY; estado["clic"] = clic + pulsa; estado["pulsa"] = pulsa; }
        File.WriteAllText(fichero, Json(estado), new UTF8Encoding(false));
        bool creado; var m = new Mutex(false, "AtlasPunteroDeEscritorio", out creado); m.Close();
        if (creado && !oculta)
        {
            var psi = new ProcessStartInfo(System.Reflection.Assembly.GetExecutingAssembly().Location, "puntero_vivo");
            psi.UseShellExecute = true; psi.WindowStyle = ProcessWindowStyle.Hidden; Process.Start(psi);
        }
        if (!oculta) Thread.Sleep((int)N(d, "espera", creado ? 620 : 330));
        return creado && !oculta;
    }
    static void ApuntarSi(Dictionary<string, object> d)
    {
        object p; if (!d.TryGetValue("puntero", out p)) return;
        var dic = p as Dictionary<string, object>; if (dic == null) return;
        try { Apuntar(dic); } catch { }
    }
    static int PunteroVivo()
    {
        bool creado; var m = new Mutex(true, "AtlasPunteroDeEscritorio", out creado);
        if (!creado) return 0;
        try { Application.Run(new Lienzo(6)); } finally { try { m.ReleaseMutex(); } catch { } }
        return 0;
    }

    // ── LA PC NO SE SUSPENDE MIENTRAS ATLAS TRABAJA: una misión larga moriría si su PC se suspendiera a
    //    mitad. `despierta` escribe despierta.json (su fecha de escritura es el latido: Python lo manda cada 2 min mientras
    //    piensa el modelo) y, si no está vivo, lanza `despierta_vivo`, que pide a Windows que no se suspenda
    //    (SetThreadExecutionState: ES_CONTINUOUS | ES_SYSTEM_REQUIRED, y ES_DISPLAY_REQUIRED solo con `pantalla`) y se apaga
    //    solo: con `fin`, con un latido de más de `segundos` o a los `tope_min` pase lo que pase. NADA PERMANENTE: ni powercfg
    //    ni el registro; al salir lo devuelve como estaba. Sin `pantalla`, la pantalla se apaga y se bloquea como siempre.
    //    EL CONTRATO DE despierta.json NO CAMBIA: {segundos, pantalla, tope_min, fin}. Un `despierta_vivo` viejo sobrevive a
    //    una reinstalación del ayudante y tiene que seguir entendiéndolo.
    [DllImport("kernel32.dll")] static extern uint SetThreadExecutionState(uint f);
    static string FicheroDe(string nombre)
    {
        string d = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Atlas", "escritorio");
        Directory.CreateDirectory(d); return Path.Combine(d, nombre);
    }
    static int Despierta(Dictionary<string, object> d)
    {
        var res = Dic(true); bool fin = B(d, "fin"); var e = new Dictionary<string, object>();
        e["segundos"] = N(d, "segundos", 300); e["pantalla"] = B(d, "pantalla"); e["tope_min"] = N(d, "tope_min", 75); e["fin"] = fin;
        File.WriteAllText(FicheroDe("despierta.json"), Json(e), new UTF8Encoding(false));
        bool nuevo = false;
        if (!fin)
        {
            bool creado; var m = new Mutex(false, "AtlasDespiertaDeEscritorio", out creado); m.Close();
            if (creado)
            {
                var psi = new ProcessStartInfo(System.Reflection.Assembly.GetExecutingAssembly().Location, "despierta_vivo");
                psi.UseShellExecute = true; psi.WindowStyle = ProcessWindowStyle.Hidden; Process.Start(psi); nuevo = true;
            }
        }
        res["nuevo"] = nuevo; return Decir(res);
    }
    static int DespiertaVivo()
    {
        bool creado; var m = new Mutex(true, "AtlasDespiertaDeEscritorio", out creado);
        if (!creado) return 0;
        try
        {
            string f = FicheroDe("despierta.json"); var reloj = Stopwatch.StartNew(); uint puesto = 0; int fallos = 0;
            while (true)
            {
                Dictionary<string, object> e = null;
                try { e = NuevoJson().Deserialize<Dictionary<string, object>>(File.ReadAllText(f, Encoding.UTF8)); } catch { e = null; }
                // A medio escribir se vuelve a leer en la vuelta siguiente; si el fichero ya no está, o tres veces seguidas, se sale.
                if (e == null) { if (!File.Exists(f) || ++fallos >= 3) break; Thread.Sleep(2000); continue; }
                fallos = 0;
                if (B(e, "fin")) break;
                long segundos = Math.Max(30, N(e, "segundos", 300)), tope = Math.Max(1, Math.Min(240, N(e, "tope_min", 75)));
                if ((DateTime.UtcNow - File.GetLastWriteTimeUtc(f)).TotalSeconds > segundos) break;
                if (reloj.ElapsedMilliseconds > tope * 60000L) break;
                uint pide = 0x80000000u | 0x1u | (B(e, "pantalla") ? 0x2u : 0u);
                if (pide != puesto) { SetThreadExecutionState(pide); puesto = pide; }
                Thread.Sleep(2000);
            }
        }
        finally { try { SetThreadExecutionState(0x80000000u); } catch { } try { m.ReleaseMutex(); } catch { } }
        return 0;
    }

    // ── La ventana se MUEVE entre leerla y actuar, y el clic saldría donde ya no está. Lo leído viaja con
    //    su caja de entonces (`leido`: x, y, ancho, alto); AX, AY es cuánto se ha movido. Falso: cambió de tamaño.
    static int AX, AY;
    static bool Ancla(Dictionary<string, object> d, IntPtr h)
    {
        AX = AY = 0; object o; RECT r; var l = d.TryGetValue("leido", out o) ? o as IList : null;
        if (l == null || l.Count < 4 || !GetWindowRect(h, out r)) return true;
        AX = r.L - Convert.ToInt32(l[0]); AY = r.T - Convert.ToInt32(l[1]);
        return Math.Abs(r.R - r.L - Convert.ToInt32(l[2])) < 3 && Math.Abs(r.B - r.T - Convert.ToInt32(l[3])) < 3;
    }
    // ¿Cae ese punto EN esa ventana (o en otra de su programa: un menú; o en el marco que la lleva dentro)?
    static bool EnElla(IntPtr h, uint pid, int x, int y)
    {
        POINT q; q.X = x; q.Y = y; IntPtr b = WindowFromPoint(q); if (b == IntPtr.Zero) return false;
        IntPtr r = GetAncestor(b, 2); return r == h || PidDe(r) == pid || GetAncestor(h, 2) == r;
    }
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr h, uint cual);
    // ¿CUELGA `fg` DE `h`? De su MISMO programa y con `h` como dueño, en cadena: un diálogo suyo («Guardar como», un aviso
    // de ese diálogo). Al poner delante una ventana con su diálogo abierto, Windows pasa el foco al diálogo, y eso no es
    // haberse ido («perdio_el_foco»). Otra ventana principal suya (sin dueño: otra carpeta del Explorador, su barra de
    // tareas, otro documento de Word) no cuelga de ella, y una de otro programa tampoco, aunque cuelgue: ahí sí es irse.
    // Y solo con `h` DESHABILITADA, como la deja un diálogo modal: entonces ella no recibe nada y todo va a su diálogo. Uno
    // que no la bloquea (el «Buscar» del Bloc de notas) sigue siendo irse si él pasa a él a mitad.
    static bool CuelgaDe(IntPtr fg, IntPtr h)
    {
        if (fg == IntPtr.Zero || h == IntPtr.Zero || IsWindowEnabled(h) || PidDe(fg) != PidDe(h)) return false;
        IntPtr dueno = GetWindow(fg, 4);           // GW_OWNER
        for (int n = 0; dueno != IntPtr.Zero && n < 16; n++, dueno = GetWindow(dueno, 4))
            if (dueno == h) return true;
        return false;
    }
    // ¿TAPA SU DIÁLOGO ESE PUNTO? Con un diálogo modal suyo abierto, ella queda DESHABILITADA: un clic en ella no hace nada y
    // lo que va detrás (el texto, el Intro) cae en el diálogo (un nombre de fichero que no es, un «Guardar» sin querer). Un
    // punto solo vale si cae en una ventana que cuelga de ella (`CuelgaDe`: su diálogo); si no, no se hace. No basta con
    // mirarlo con el diálogo DELANTE: `Poner` puede dejar delante la ventana bloqueada, y el diálogo solo pasa delante tras
    // el clic.
    static bool TapadoPorSuDialogo(IntPtr h, int x, int y)
    {
        if (IsWindowEnabled(h)) return false;
        POINT q; q.X = x; q.Y = y; IntPtr b = WindowFromPoint(q);
        return b == IntPtr.Zero || !CuelgaDe(GetAncestor(b, 2), h);
    }
    // ¿ESE PUNTO ES EL CAMPO DE SU DIÁLOGO QUE DICE LA LISTA? Solo para la orden
    // dirigida a su diálogo (`al_dialogo`: el Intro tras escribir en «Nombre:» del «Guardar como», el paso `campo`). El
    // diálogo sale centrado sobre su ventana, así que el centro de algo grande de ella (su página) cae dentro de él y
    // `TapadoPorSuDialogo` lo da por bueno: el clic iría a lo que el diálogo tenga ahí (su lista de ficheros) y las teclas
    // detrás también. Tiene que ser un campo (un Edit o un ComboBox) cuya caja casa con la del elemento leído (`caja`,
    // desplazada como los puntos: `Ancla`). El Edit va dentro de su ComboBox: vale él o uno de los dos que lo llevan dentro.
    static bool EnUnCampoDeSuDialogo(IntPtr h, int x, int y, Dictionary<string, object> p)
    {
        if (TapadoPorSuDialogo(h, x, y)) return false;
        object o; var caja = p.TryGetValue("caja", out o) ? o as IList : null;
        if (caja == null || caja.Count < 4) return false;
        int cl = Convert.ToInt32(caja[0]) + AX, ct = Convert.ToInt32(caja[1]) + AY;
        int cr = cl + Convert.ToInt32(caja[2]), cb = ct + Convert.ToInt32(caja[3]);
        POINT q; q.X = x; q.Y = y; IntPtr c = WindowFromPoint(q);
        string clase = c == IntPtr.Zero ? "" : Clase(c).ToLowerInvariant();
        if (clase.IndexOf("edit") < 0 && clase.IndexOf("combobox") < 0) return false;
        for (int n = 0; c != IntPtr.Zero && n < 3; n++, c = GetParent(c))
        {
            RECT r;
            if (GetWindowRect(c, out r) && Math.Abs(r.L - cl) <= 8 && Math.Abs(r.T - ct) <= 8 && Math.Abs(r.R - cr) <= 8
                && Math.Abs(r.B - cb) <= 8) return true;
        }
        return false;
    }
    // ── EL CAMPO QUE TIENE EL FOCO. Antes de escribir con el teclado en lo que tiene el foco (paso
    //    `campo`), que eso sea de verdad un campo de texto (un Edit o un RichEdit, o el control que lleva el cursor de texto)
    //    y que esté en el punto del campo de la lista. Hay cuadros (el de renombrar «Nueva carpeta» del Explorador) que no
    //    se dejan escribir por accesibilidad. Con el foco en otra cosa (la lista de ficheros) unas letras seleccionarían
    //    ficheros, y un Ctrl+A con Supr los borraría: si no es ese campo, no se teclea nada.
    [StructLayout(LayoutKind.Sequential)] struct GUITHREADINFO
    {
        public int cbSize, flags;
        public IntPtr hwndActive, hwndFocus, hwndCapture, hwndMenuOwner, hwndMoveSize, hwndCaret;
        public RECT rcCaret;
    }
    [DllImport("user32.dll")] static extern bool GetGUIThreadInfo(uint hilo, ref GUITHREADINFO g);
    static bool CampoConFoco(int x, int y)
    {
        IntPtr fg = GetForegroundWindow(); uint pid; uint hilo = fg == IntPtr.Zero ? 0 : GetWindowThreadProcessId(fg, out pid);
        var g = new GUITHREADINFO(); g.cbSize = Marshal.SizeOf(typeof(GUITHREADINFO));
        if (hilo == 0 || !GetGUIThreadInfo(hilo, ref g) || g.hwndFocus == IntPtr.Zero) return false;
        if (Clase(g.hwndFocus).ToLowerInvariant().IndexOf("edit") < 0 && g.hwndCaret != g.hwndFocus) return false;
        RECT r; return GetWindowRect(g.hwndFocus, out r) && x >= r.L && x < r.R && y >= r.T && y < r.B;
    }
    // ¿SE PUEDE TECLEAR EN LO QUE TIENE EL FOCO? El paso `campo` SIN punto, el de TYPE sin `target`. El cuadro de
    // renombrar del Explorador se cierra con facilidad, y sin él las letras van a la lista de ficheros (selecciona por lo
    // tecleado) y el Intro abre el fichero delante de él. No vale una lista o un árbol (SysListView32, SysTreeView32 y la
    // vista del Explorador, DirectUIHWND) ni un botón. Lo demás sí: un programa moderno (WinUI) no siempre lleva el cursor
    // de texto de Windows, y exigirlo rompería su TYPE.
    static bool FocoEscribible()
    {
        IntPtr fg = GetForegroundWindow(); uint pid; uint hilo = fg == IntPtr.Zero ? 0 : GetWindowThreadProcessId(fg, out pid);
        var g = new GUITHREADINFO(); g.cbSize = Marshal.SizeOf(typeof(GUITHREADINFO));
        if (hilo == 0 || !GetGUIThreadInfo(hilo, ref g) || g.hwndFocus == IntPtr.Zero || g.hwndCaret == g.hwndFocus) return true;
        string c = Clase(g.hwndFocus);
        return c != "SysListView32" && c != "SysTreeView32" && c != "DirectUIHWND" && c != "Button";
    }
    // ¿SE VE ESE PUNTO DE `h`? Para la flecha (`Apuntar`). `EnElla` da por buena cualquier ventana de su programa, y Word
    // y Excel abren cada documento como otra ventana principal del MISMO proceso (igual que Chrome sus ventanas): la
    // flecha y su rótulo saldrían encima de otro documento suyo. Aquí vale ella, el marco que la lleva dentro o lo que
    // cuelga de ella (su dueño, en cadena, es ella); de su programa, solo un emergente: un menú, o algo sin barra de título
    // y con dueño. Otra ventana principal suya (sin dueño), no. `EnElla` no cambia: la usa `Fisico` para la seguridad del
    // clic, donde un menú suyo es legítimo.
    static bool SeVeEnElla(IntPtr h, int x, int y)
    {
        POINT q; q.X = x; q.Y = y; IntPtr b = WindowFromPoint(q); if (b == IntPtr.Zero) return false;
        IntPtr raiz = GetAncestor(b, 2), suya = GetAncestor(h, 2);
        if (raiz == h || raiz == suya) return true;
        IntPtr dueno = GetWindow(raiz, 4);         // GW_OWNER
        for (int n = 0; dueno != IntPtr.Zero && n < 16; n++, dueno = GetWindow(dueno, 4))
            if (dueno == h || dueno == suya) return true;
        if (PidDe(raiz) != PidDe(h)) return false;
        if (Clase(raiz) == "#32768") return true;   // un menú suyo
        return (GetWindowLong(raiz, -16) & 0x00C00000) != 0x00C00000 && GetWindow(raiz, 4) != IntPtr.Zero;   // WS_CAPTION
    }

    // ── Por MENSAJES. Un programa que lleva una página de Chromium dentro (un navegador, Claude, una app
    //    con WebView) recibe el clic, las letras y las teclas como mensajes a la ventana de esa página: no se pone
    //    delante ni se mueve el puntero del usuario. Medido con la ventana tapada: clic, 40 letras e Intro, 0 ms
    //    delante. No vale para atajos con Ctrl/Alt/Mayús (un mensaje no cambia el estado del teclado) ni arrastrar.
    [DllImport("user32.dll")] static extern bool ScreenToClient(IntPtr h, ref POINT p);
    static List<IntPtr> Paginas(IntPtr h)
    {
        var l = new List<IntPtr>();
        EnumChildWindows(h, delegate(IntPtr c, IntPtr x) { if (Clase(c) == "Chrome_RenderWidgetHostHWND" && IsWindowVisible(c)) l.Add(c); return true; }, IntPtr.Zero);
        return l;
    }
    // La página que cae bajo ese punto de la pantalla (una ventana puede llevar varias); sin punto, la mayor.
    static IntPtr Pagina(IntPtr h, int x, int y, bool conPunto)
    {
        IntPtr mejor = IntPtr.Zero; long area = 0;
        foreach (IntPtr c in Paginas(h))
        {
            RECT r; if (!GetWindowRect(c, out r)) continue; long a = (long)(r.R - r.L) * (r.B - r.T);
            bool dentro = x >= r.L && x < r.R && y >= r.T && y < r.B;
            if (conPunto ? (dentro && (mejor == IntPtr.Zero || a < area)) : a > area) { mejor = c; area = a; }
        }
        return mejor;
    }
    static int Mensajes(Dictionary<string, object> d)
    {
        var res = Dic(false); IntPtr h = new IntPtr(N(d, "ventana", 0)); int hechos = 0;
        if (!IsWindow(h)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        if (Ancla(d, h)) ApuntarSi(d);
        IntPtr w = IntPtr.Zero; object lista; d.TryGetValue("pasos", out lista);
        foreach (object bruto in (IEnumerable)(lista ?? new ArrayList()))
        {
            var p = bruto as Dictionary<string, object>; if (p == null) continue;
            // Donde esté la ventana en ESE instante: puede estar arrastrándola.
            bool conPunto = p.ContainsKey("x"); if (conPunto && !Ancla(d, h)) { res["motivo"] = "cambio_de_tamano"; break; }
            RECT m = Marco(h, N(d, "lienzo_w", 0), N(d, "lienzo_h", 0)); int x = PX(p, "x", m, true), y = PX(p, "y", m, false);
            if (conPunto || w == IntPtr.Zero) w = Pagina(h, x, y, conPunto);
            if (w == IntPtr.Zero) { res["motivo"] = "sin_pagina"; break; }
            POINT c; c.X = x; c.Y = y; ScreenToClient(w, ref c); IntPtr l = new IntPtr((c.Y << 16) | (c.X & 0xFFFF));
            switch (S(p, "que"))
            {
                case "clic":
                {
                    // `pulsado`: lo que se mantiene el botón (40 ms si no viene); con `mods`, el wParam lleva MK_CONTROL (0x8) o
                    // MK_SHIFT (0x4). Python todavía no manda `mods` por aquí: que Chromium haga caso de esas banderas en un mensaje
                    // no está medido (`ventanas.MODS_POR_MENSAJES`).
                    bool der = S(p, "boton") == "der"; uint ab = der ? 0x0204u : 0x0201u; int mk = 0;
                    foreach (int vk in Mods(p)) { if (vk == 0x11) mk |= 0x8; else if (vk == 0x10) mk |= 0x4; }
                    int pulsado = (int)Math.Max(10, Math.Min(10000, N(p, "pulsado", 40)));
                    PostMessage(w, 0x0200, new IntPtr(mk), l); Thread.Sleep(30);
                    for (long k = 0; k < Math.Max(1, N(p, "veces", 1)); k++)
                    { PostMessage(w, ab, new IntPtr((der ? 2 : 1) | mk), l); Thread.Sleep(pulsado); PostMessage(w, ab + 1, new IntPtr(mk), l); Thread.Sleep(60); }
                    break;
                }
                case "texto":
                    foreach (char ch in S(p, "texto") ?? "") { PostMessage(w, 0x0102, new IntPtr(ch), new IntPtr(1)); Thread.Sleep(4); }
                    break;
                case "tecla":
                {
                    uint vk = (uint)N(p, "vk", 0), sc = (MapVirtualKey(vk, 0) << 16) | (Array.IndexOf(Extendidas, (int)vk) >= 0 ? 1u << 24 : 0u);
                    PostMessage(w, 0x0100, new IntPtr(vk), new IntPtr((int)(1u | sc))); Thread.Sleep(40);
                    PostMessage(w, 0x0101, new IntPtr(vk), new IntPtr(unchecked((int)(0xC0000001u | sc))));
                    break;
                }
                case "rueda":
                {
                    long n = N(p, "dy", 3);
                    for (long k = 0; k < Math.Abs(n); k++) { PostMessage(w, 0x020A, new IntPtr((n > 0 ? -120 : 120) << 16), new IntPtr((y << 16) | (x & 0xFFFF))); Thread.Sleep(25); }
                    break;
                }
                case "espera": Thread.Sleep((int)Math.Max(0, Math.Min(5000, N(p, "ms", 150)))); break;
            }
            hechos++;
        }
        res["ok"] = !res.ContainsKey("motivo"); res["hechos"] = hechos; if (AX != 0 || AY != 0) res["movida"] = new[] { AX, AY };
        return Decir(res);
    }

    // ── La entrada física: el ratón y el teclado DE VERDAD, para lo que ningún otro camino alcanza
    //    (un lienzo, un juego, un programa sin accesibilidad, arrastrar, soltar un fichero). Pone la ventana
    //    delante, actúa y devuelve el foco y el ratón a donde estaban. Siempre con permiso del usuario: mientras
    //    dura, lo que él teclee cae en esa ventana.
    [StructLayout(LayoutKind.Sequential)] struct MOUSEINPUT { public int dx, dy; public uint mouseData, dwFlags, time; public IntPtr extra; }
    [StructLayout(LayoutKind.Sequential)] struct KEYBDINPUT { public ushort wVk, wScan; public uint dwFlags, time; public IntPtr extra; }
    [StructLayout(LayoutKind.Explicit)] struct UNION { [FieldOffset(0)] public MOUSEINPUT mi; [FieldOffset(0)] public KEYBDINPUT ki; }
    [StructLayout(LayoutKind.Sequential)] struct INPUT { public uint type; public UNION u; }
    [StructLayout(LayoutKind.Sequential)] struct LASTINPUTINFO { public uint cb, t; }
    [DllImport("user32.dll")] static extern uint SendInput(uint n, INPUT[] e, int tam);
    [DllImport("user32.dll")] static extern int GetSystemMetrics(int i);
    [DllImport("user32.dll")] static extern uint MapVirtualKey(uint c, uint t);
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUTINFO l);
    [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr h, int a, out RECT r, int n);
    [DllImport("dwmapi.dll", EntryPoint = "DwmGetWindowAttribute")] static extern int DwmGetWindowAttributeInt(IntPtr h, int a, out int v, int n);
    [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] static extern bool ClientToScreen(IntPtr h, ref POINT p);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);

    [DllImport("user32.dll")] static extern bool SetCursorPos(int x, int y);
    static void Enviar(INPUT e) { SendInput(1, new[] { e }, Marshal.SizeOf(typeof(INPUT))); }
    // El salto absoluto cae a veces un píxel corto (con varios monitores, un clic a (162, 72) caía en (160, 70), y el
    // ratón del usuario volvía un píxel más allá tras cada acción): se remata donde es.
    static void Rematar(int x, int y) { POINT q; GetCursorPos(out q); if (q.X != x || q.Y != y) SetCursorPos(x, y); }
    static void MoverA(int x, int y)
    {
        var e = new INPUT(); e.type = 0; e.u.mi.dwFlags = 0x0001 | 0x8000 | 0x4000;        // mover, absoluto, todo el escritorio
        e.u.mi.dx = (int)Math.Round((x - GetSystemMetrics(76)) * 65535.0 / Math.Max(1, GetSystemMetrics(78) - 1));
        e.u.mi.dy = (int)Math.Round((y - GetSystemMetrics(77)) * 65535.0 / Math.Max(1, GetSystemMetrics(79) - 1));
        Enviar(e);
    }
    static void Boton(uint f, int datos) { var e = new INPUT(); e.type = 0; e.u.mi.dwFlags = f; e.u.mi.mouseData = (uint)datos; Enviar(e); }
    // De donde está el ratón hasta (x, y) en unos pasos: un salto seco no lo ven todos los programas, y así se ve.
    static void Ir(int x, int y, int ms)
    {
        POINT p; GetCursorPos(out p); int n = Math.Max(2, ms / 12);
        for (int k = 1; k <= n; k++) { MoverA(p.X + (x - p.X) * k / n, p.Y + (y - p.Y) * k / n); Thread.Sleep(12); }
        Rematar(x, y);
    }
    // Movimiento RELATIVO («tanto hacia allá», no «a ese punto»): lo único que lee un juego que se queda con el ratón.
    static void Empujar(int dx, int dy, int ms)
    {
        int n = Math.Max(2, ms / 12), hx = 0, hy = 0;
        for (int k = 1; k <= n; k++)
        {
            int tx = dx * k / n, ty = dy * k / n; var e = new INPUT(); e.type = 0; e.u.mi.dwFlags = 0x0001;
            e.u.mi.dx = tx - hx; e.u.mi.dy = ty - hy; Enviar(e); hx = tx; hy = ty; Thread.Sleep(12);
        }
    }
    static readonly int[] Extendidas = { 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x6F, 0x90 };
    static void Tecla(int vk, bool abajo)
    {
        var e = new INPUT(); e.type = 1; e.u.ki.wVk = (ushort)vk; e.u.ki.wScan = (ushort)MapVirtualKey((uint)vk, 0);
        e.u.ki.dwFlags = (abajo ? 0u : 2u) | (Array.IndexOf(Extendidas, vk) >= 0 ? 1u : 0u); Enviar(e);
    }
    static void Letra(char c, bool abajo) { var e = new INPUT(); e.type = 1; e.u.ki.wScan = c; e.u.ki.dwFlags = 4u | (abajo ? 0u : 2u); Enviar(e); }
    // CTRL, MAYÚS O ALT DURANTE UN CLIC O UN ARRASTRE. Las de `mods` de un paso: solo esas tres (nunca la de Windows),
    // sin repetir y en el orden en que se pulsan.
    static List<int> Mods(Dictionary<string, object> p)
    {
        var l = new List<int>(); object o;
        if (p.TryGetValue("mods", out o) && o is IEnumerable && !(o is string))
            foreach (object x in (IEnumerable)o)
            {
                int vk; try { vk = Convert.ToInt32(x); } catch { continue; }
                if ((vk == 0x11 || vk == 0x10 || vk == 0x12) && !l.Contains(vk)) l.Add(vk);
            }
        return l;
    }
    static void Pulsar(List<int> mods) { foreach (int vk in mods) { Tecla(vk, true); Thread.Sleep(12); } }
    // Se sueltan SIEMPRE (quien llama lo hace en un finally) y en orden inverso: es SU teclado, y una tecla que se quedara
    // pulsada haría que todo lo que él teclee después salga con Ctrl. Antes de soltar la primera, una tecla que no hace
    // nada (0xE8, sin asignar), como hace el enmascarado de siempre: Alt soltada sola abre la barra de menús del programa,
    // y Ctrl+Mayús o Alt+Mayús soltadas sin otra tecla en medio cambian la distribución de SU teclado si él tiene ese
    // atajo.
    static void Soltar(List<int> mods)
    {
        if (mods.Count > 0) { Tecla(0xE8, true); Tecla(0xE8, false); }
        for (int k = mods.Count - 1; k >= 0; k--) { Tecla(mods[k], false); Thread.Sleep(12); }
    }
    // EL PUNTERO VUELVE A SU SITIO ANTES DE SOLTAR. Si se alejó más de 3 px de donde
    // bajó el botón (`p0`), se le vuelve ahí, y devuelve que hizo falta. Lo que se suelta cae donde esté el puntero: así
    // cae sobre sí mismo, que no hace nada, y no en otra carpeta, en la Papelera o a mitad de camino.
    static bool Volver(POINT p0)
    {
        POINT p; GetCursorPos(out p);
        if (Math.Abs(p.X - p0.X) <= 3 && Math.Abs(p.Y - p0.Y) <= 3) return false;
        MoverA(p0.X, p0.Y); Thread.Sleep(15); Rematar(p0.X, p0.Y); return true;
    }
    // UN TRAYECTO LARGO SE VIGILA. Con `seconds`, un arrastre dura hasta 10 s con el botón (y Ctrl) abajo, y mover la
    // vista otro tanto: se hacen a tramos de unos 100 ms (`tramo(k, n)`, el k-ésimo de n) y antes de cada uno se mira si
    // su ventana sigue delante (`fuera`): un Alt+Tab a mitad de un arrastre dejaría caer lo arrastrado en otra ventana.
    // Devuelve si se cortó.
    static bool PorTramos(int ms, Func<bool> fuera, Action<int, int> tramo)
    {
        int n = Math.Max(1, ms / 100);
        for (int k = 1; k <= n; k++) { if (fuera()) return true; tramo(k, n); }
        return false;
    }
    // Mantener el botón `ms` milisegundos. Más de 300 ms se vigila como una tecla mantenida: si su ventana deja de estar
    // delante (él cambió a otra), se suelta ya, para no seguir pulsando en la que haya ahora. Devuelve si se cortó.
    // También si él MUEVE el ratón: con el botón abajo, moverlo es empezar a arrastrar lo que haya debajo (un fichero del
    // Explorador), y durante ese arrastre la ventana de delante no cambia: `fuera` no lo ve. Al cortar, el puntero vuelve adonde
    // bajó el botón.
    static bool Mantener(int ms, Func<bool> fuera)
    {
        if (ms <= 300) { Thread.Sleep(Math.Max(0, ms)); return false; }
        POINT p0; GetCursorPos(out p0); int t0 = Environment.TickCount, va;
        while ((va = Environment.TickCount - t0) < ms)
        {
            if (Volver(p0)) return true;
            if (fuera()) { Volver(p0); return true; }
            Thread.Sleep(Math.Min(50, ms - va));
        }
        return false;
    }
    static object EnSta(Func<object> f)
    {
        object r = null; Exception mal = null;
        var t = new Thread(delegate() { try { r = f(); } catch (Exception e) { mal = e; } });
        t.SetApartmentState(ApartmentState.STA); t.Start(); t.Join();
        if (mal != null) throw mal;
        return r;
    }
    // Lo mismo con plazo: Shell.Application habla con el proceso del Explorador, y uno colgado no
    // puede dejar colgado al ayudante (la orden volvería por el túnel sin respuesta). El hilo es de fondo: si no acaba a
    // tiempo, el proceso termina igual al contestar.
    static object EnSta(Func<object> f, int ms)
    {
        object r = null; Exception mal = null;
        var t = new Thread(delegate() { try { r = f(); } catch (Exception e) { mal = e; } });
        t.IsBackground = true; t.SetApartmentState(ApartmentState.STA); t.Start();
        if (!t.Join(ms)) throw new TimeoutException("el Explorador no contestó en " + ms + " ms");
        if (mal != null) throw mal;
        return r;
    }
    // Pega un texto o unos ficheros: van al portapapeles, Ctrl+V, y lo que él tuviera copiado vuelve a su sitio.
    // Se guarda TODO lo que había, formato por formato (un texto, una imagen, unos ficheros): no solo el texto.
    static void Pegar(Dictionary<string, object> p)
    {
        object previo = EnSta(delegate()
        {
            try
            {
                var hay = Clipboard.GetDataObject(); if (hay == null) return null;
                var copia = new DataObject(); int guardados = 0; string[] formatos = hay.GetFormats(false);
                foreach (string f in formatos)
                {
                    try { object dato = hay.GetData(f, false); if (dato != null) { copia.SetData(f, false, dato); guardados++; } } catch { }
                }
                if (guardados == 0 && formatos.Length > 0) Portapapeles = "perdido";
                return guardados > 0 ? copia : null;
            }
            catch { return null; }
        });
        EnSta(delegate()
        {
            object fs; string texto = S(p, "texto") ?? "";
            if (p.TryGetValue("ficheros", out fs) && fs is IEnumerable && !(fs is string))
            {
                var col = new System.Collections.Specialized.StringCollection();
                foreach (object o in (IEnumerable)fs) col.Add(Convert.ToString(o));
                Clipboard.SetFileDropList(col);
            }
            else if (texto.Length > 0) Clipboard.SetText(texto, TextDataFormat.UnicodeText);
            return null;
        });
        Thread.Sleep(70); Tecla(0x11, true); Tecla(0x56, true); Thread.Sleep(35); Tecla(0x56, false); Tecla(0x11, false);
        Thread.Sleep((int)N(p, "ms", 450));
        if (previo != null) EnSta(delegate() { try { Clipboard.SetDataObject(previo, true); } catch { Portapapeles = "perdido"; } return null; });
    }
    static string Portapapeles = "";     // "perdido": lo que él tenía copiado no se pudo guardar o reponer
    // El rectángulo de la ventana que corresponde a su captura (`lw` x `lh`): con marco, sin él, o solo lo de dentro.
    static RECT Marco(IntPtr h, long lw, long lh)
    {
        RECT v, f, c; GetWindowRect(h, out v);
        if (DwmGetWindowAttribute(h, 9, out f, 16) != 0) f = v;
        GetClientRect(h, out c); POINT o; o.X = 0; o.Y = 0; ClientToScreen(h, ref o); c.R += o.X; c.B += o.Y; c.L = o.X; c.T = o.Y;
        if (lw <= 0 || lh <= 0) return f;
        // agent-desktop captura la ventana recortando su borde invisible (medido: una maximizada de 1382x736 da
        // una captura de 1366x720): también se prueba ese rectángulo.
        var candidatos = new List<RECT> { f, v, c };
        foreach (int b in new[] { 7, 8 }) { RECT r2 = v; r2.L += b; r2.T += b; r2.R -= b; r2.B -= b; candidatos.Add(r2); }
        RECT mejor = f; long menos = long.MaxValue;
        foreach (RECT r in candidatos)
        {
            long dif = Math.Abs((r.R - r.L) - lw) + Math.Abs((r.B - r.T) - lh);
            if (dif < menos) { menos = dif; mejor = r; }
        }
        return mejor;
    }
    // Una coordenada de un paso: en píxeles de pantalla o, con `rel`, en milésimas de la ventana (0-1000).
    static int PX(Dictionary<string, object> p, string k, RECT m, bool horizontal)
    {
        long v = N(p, k, 0); if (!B(p, "rel")) return (int)v + (horizontal ? AX : AY);
        // Al píxel más cercano (truncando, cada punto caía hasta un píxel corto) y sin salirse por el borde.
        int a = horizontal ? m.L : m.T, b = horizontal ? m.R : m.B;
        return Math.Min(b - 1, a + (int)Math.Round(v * (b - a) / 1000.0));
    }
    // Las ventanas de ese programa que no son un rótulo flotante ni una sombra: un menú, un diálogo, un desplegable.
    static List<long> DeEsePrograma(uint pid)
    {
        var l = new List<long>();
        foreach (long w in Visibles())
        {
            IntPtr h = new IntPtr(w); RECT r; if (PidDe(h) != pid || !GetWindowRect(h, out r) || r.R - r.L < 40 || r.B - r.T < 18) continue;
            string c = Clase(h).ToLowerInvariant(); if (c.Contains("tooltip") || c.Contains("shadow") || c.Contains("ime")) continue;
            l.Add(w);
        }
        return l;
    }

    // ── EL AVISO ANTES DE USAR SU RATÓN Y SU TECLADO. Si él está usando la PC (su última entrada es de
    //    hace menos de `presente_ms`: la última que marca Windows, si es SUYA, o la suya apuntada, si llegó DESPUÉS del último
    //    aviso que se le dio: ver `SuyaTrasElAviso`), antes de poner una ventana delante sale arriba de su pantalla «Atlas va a
    //    usar tu ratón y tu teclado en Paint», con una cuenta atrás de 3 s y «Ahora no». Informa y deja parar; NO FRENA: sin
    //    `bloquear` (BLOQUEAR_SI_LA_USA en Python, apagado: lo que se quiere es que interactúe sin pedir autorización),
    //    al acabar la cuenta se actúa. «Ahora no» lo decide él y vale para la misión (lo apunta Python). No
    //    toma el foco nunca: sin Activate, Focus ni SetForegroundWindow, y su clic en él no lo activa (WM_MOUSEACTIVATE). Ni
    //    se dibuja ni se actúa sobre su pantalla completa (`SuyaACompleta`). SU ENTRADA FRENTE A LA DE ATLAS, sin viaje:
    //    fisico.json guarda cuándo acabó la última acción física de Atlas (`ApuntarFin`, al final de `Fisico` y de `Orden`).
    static void ApuntarFin()
    {
        try
        {
            var e = new Dictionary<string, object>(); e["fin"] = (long)unchecked((uint)Environment.TickCount);
            File.WriteAllText(FicheroDe("fisico.json"), Json(e), new UTF8Encoding(false));
        }
        catch { }
    }
    // Cuántos ms hace que acabó la última acción de Atlas con su ratón o su teclado (el `fin` de fisico.json), con el reloj
    // de su PC; -1 si no se sabe. Lo usa `devolver` con `de_la_mision`, sin el retraso
    // del túnel. En uint, como `EsSuya`: TickCount da la vuelta a los 49,7 días.
    static long MiFinHace()
    {
        try
        {
            var e = NuevoJson().Deserialize<Dictionary<string, object>>(File.ReadAllText(FicheroDe("fisico.json"), Encoding.UTF8));
            long fin = e != null && e.ContainsKey("fin") ? N(e, "fin", -1) : -1;
            if (fin < 0) return -1;
            return (long)unchecked((uint)Environment.TickCount - (uint)fin);
        }
        catch { return -1; }
    }
    // ¿Es SUYA la última entrada? `suya`: cuántos ms hace de ella. Lo es si llegó más de 300 ms después de que acabara la
    // última acción física de Atlas, o si no hay una de los últimos 15 min. En uint: TickCount da la vuelta a los 49,7 días.
    static bool EsSuya(out long suya)
    {
        suya = long.MaxValue; var li = new LASTINPUTINFO(); li.cb = 8;
        if (!GetLastInputInfo(ref li)) return false;
        uint ahora = unchecked((uint)Environment.TickCount); long fin = -1;
        suya = unchecked(ahora - li.t);
        try
        {
            var e = NuevoJson().Deserialize<Dictionary<string, object>>(File.ReadAllText(FicheroDe("fisico.json"), Encoding.UTF8));
            if (e != null && e.ContainsKey("fin")) fin = N(e, "fin", -1);
        }
        catch { }
        if (fin < 0) return true;
        long mia = unchecked(ahora - (uint)fin);
        return mia > 15 * 60000L || suya + 300 < mia;
    }
    // ── SU ÚLTIMA ENTRADA, APUNTADA. Windows solo dice cuál fue la ÚLTIMA entrada. Con la de Atlas
    //    apuntada en cada orden que la genera (`Poner`, `Orden`), una tecla suya seguida de un clic de Atlas dejaría de verse:
    //    él tecleando y, para el aviso y para `quedarse`, «no está usando la PC». Antes de actuar (`Main`, en las órdenes que
    //    van una tras otra con lo que hace Atlas; nunca en las que corren a la vez, como el latido o la guardia), si la última
    //    entrada es suya, se apunta cuándo fue, en hora de reloj (suya.json, `ms_utc`): sobrevive a la vuelta de TickCount.
    static uint UltimaEntrada() { var li = new LASTINPUTINFO(); li.cb = 8; return GetLastInputInfo(ref li) ? li.t : 0u; }
    static long MsUtc() { return DateTime.UtcNow.Ticks / 10000L; }
    static long SuyaApuntada() { return Apuntado("suya.json"); }
    static long Apuntado(string nombre)         // el `ms_utc` de ese fichero, o -1
    {
        try
        {
            var e = NuevoJson().Deserialize<Dictionary<string, object>>(File.ReadAllText(FicheroDe(nombre), Encoding.UTF8));
            return e != null ? N(e, "ms_utc", -1) : -1;
        }
        catch { return -1; }
    }
    static void ApuntarSuya()
    {
        try
        {
            long hace; if (!EsSuya(out hace)) return;          // la última es de Atlas (o Windows no lo dice)
            long cuando = MsUtc() - hace;
            if (SuyaApuntada() >= cuando - 100) return;         // ya estaba apuntada
            var e = new Dictionary<string, object>(); e["ms_utc"] = cuando;
            File.WriteAllText(FicheroDe("suya.json"), Json(e), new UTF8Encoding(false));
        }
        catch { }
    }
    // Cuántos ms hace de SU última entrada: la última, si es suya; si no, la apuntada. -1 si no se sabe (lo último fue de
    // Atlas y de él no hay nada apuntado): para el aviso y para `quedarse`, eso no es estar usándola.
    static long SuEntradaHace()
    {
        long suya; if (EsSuya(out suya)) return suya;
        long cuando = SuyaApuntada(), hace = MsUtc() - cuando;
        return cuando > 0 && hace >= 0 ? hace : -1;
    }
    // ── NO LE QUITES EL TECLADO MIENTRAS ESCRIBE: con él escribiendo, la ventana de la misión no se le pone delante. Lo
    //    pide Python en `pausa` (`Escritorio._su_pausa`). Nunca se bloquea su teclado ni su ratón: solo se espera, o se
    //    deja de actuar.
    //    `esperar`: la orden va a poner delante una ventana de la misión. Si él está usando la PC (su entrada, no la de Atlas:
    //    `SuEntradaHace`, de hace menos de `presente_ms`), se espera a que lleve `ms` sin tocar nada, como mucho `tope_ms`. ""
    //    si se puede actuar; "sigue_usandola" si no paró. Lo que se esperó queda en `PausaMs`.
    //    Con el aviso a la vista la espera va DENTRO de él (`AvisarAntes`, con `aviso`), antes de pasar a «Actuando»: el
    //    aviso sigue diciendo «va a usar… suelta las manos» con «Ahora no» pulsable, y si lo pulsa, "aviso_cancelado".
    //    Detrás, diría que Atlas ya usa su ratón mientras sus clics lo atraviesan. Sin aviso (`aviso` null), aquí.
    static long PausaMs;
    static string EsperarSuPausa(Dictionary<string, object> d, Aviso aviso)
    {
        object o; var p = d.TryGetValue("pausa", out o) ? o as Dictionary<string, object> : null;
        if (p == null || !B(p, "esperar")) return "";
        long quieto = Math.Max(200, N(p, "ms", 1500)), tope = Math.Max(quieto, N(p, "tope_ms", 20000));
        long hace = SuEntradaHace();
        if (hace < 0 || hace >= N(p, "presente_ms", 45000)) return "";       // no está usando la PC
        var reloj = Stopwatch.StartNew();
        try
        {
            while (true)
            {
                if (aviso != null && aviso.Cancelado) return "aviso_cancelado";
                hace = SuEntradaHace();
                if (hace < 0 || hace >= quieto) return "";
                if (reloj.ElapsedMilliseconds >= tope) return "sigue_usandola";
                Thread.Sleep(50);
            }
        }
        finally { PausaMs = reloj.ElapsedMilliseconds; }
    }
    //    `cortar`: Atlas dejó delante la ventana `h` de la misión. Si lo de delante sigue siendo ella y la última entrada es SUYA
    //    (llegó después de la última acción de Atlas, con el `fin` de fisico.json) y RECIENTE (de hace menos de `reciente_ms`:
    //    está tecleando ahora), sus teclas están cayendo en ella: se le devuelve su ventana (`devolver_a`) en el acto y la
    //    orden no se hace. Sin una acción de Atlas apuntada no se sabe de quién es: no se corta.
    //    No vale `EsSuya`, que da por suya cualquier entrada si la última acción de Atlas es de hace más de 15 min, o una
    //    de hace horas si es posterior a ella: la orden se cortaría con la PC intacta. Tiene que ser posterior de verdad y
    //    reciente; y el `fin` se apunta al quedarse (`queda`).
    static bool SuyaConElla(Dictionary<string, object> d, IntPtr h, Dictionary<string, object> res)
    {
        object o; var p = d.TryGetValue("pausa", out o) ? o as Dictionary<string, object> : null;
        if (p == null || !B(p, "cortar") || h == IntPtr.Zero || !EsDeElla(GetForegroundWindow(), h)) return false;
        long mia = MiFinHace(), suya;
        if (mia < 0 || !EsSuya(out suya) || suya + 300 >= mia || suya >= N(p, "reciente_ms", 3000)) return false;
        IntPtr volver = new IntPtr(N(p, "devolver_a", 0));
        if (volver != IntPtr.Zero && IsWindow(volver) && !EsDeElla(volver, h)) { res["devuelto"] = Poner(volver); ApuntarFin(); }
        return true;
    }
    // ── EL AVISO NO SE REPITE SI ÉL NO VUELVE A TOCAR NADA. Tras un aviso Atlas actúa
    //    (`ApuntarFin`) y la última entrada deja de ser suya; la suya apuntada (suya.json) sigue siendo la de antes del aviso,
    //    y el aviso saldría otra vez, con sus 3 s, en CADA acción hasta cumplir 45 s desde que él tocó la PC. Es lo normal
    //    al mandar un encargo desde el panel en la misma PC. Se apunta cuándo se le avisó (aviso.json, hora de reloj) y, para
    //    el aviso, su entrada apuntada solo vale si es POSTERIOR. Si él teclea, llega una `orden` de Atlas y luego un
    //    `fisico`, el aviso sí sale. `foco` y `quedarse` siguen con `SuEntradaHace`: estar usando la PC no depende de si se
    //    le avisó.
    static long AvisoApuntado() { return Apuntado("aviso.json"); }
    static void ApuntarAviso()
    {
        try
        {
            var e = new Dictionary<string, object>(); e["ms_utc"] = MsUtc();
            File.WriteAllText(FicheroDe("aviso.json"), Json(e), new UTF8Encoding(false));
        }
        catch { }
    }
    static long SuyaTrasElAviso()
    {
        long cuando = SuyaApuntada(), hace = MsUtc() - cuando;
        return cuando > 0 && hace >= 0 && cuando > AvisoApuntado() ? hace : -1;
    }
    // ¿Está `fg` en la lista `k` de la carga? (`o_si_delante`: las ventanas que una orden de Atlas dejó delante sin él.)
    static bool EnLista(IntPtr fg, Dictionary<string, object> d, string k)
    {
        object l; if (fg == IntPtr.Zero || !d.TryGetValue(k, out l) || !(l is IEnumerable) || l is string) return false;
        foreach (object x in (IEnumerable)l) { try { if (Convert.ToInt64(x) == fg.ToInt64()) return true; } catch { } }
        return false;
    }
    // Dónde va a actuar (los puntos de sus pasos, o la flecha de una orden): el aviso no se pone encima de eso.
    static List<Point> PuntosDe(Dictionary<string, object> d, IntPtr h)
    {
        var l = new List<Point>(); object lista, pu;
        try
        {
            RECT m = Marco(h, N(d, "lienzo_w", 0), N(d, "lienzo_h", 0));
            if (d.TryGetValue("pasos", out lista) && lista is IEnumerable)
                foreach (object o in (IEnumerable)lista)
                {
                    var p = o as Dictionary<string, object>; if (p == null) continue;
                    if (p.ContainsKey("x")) l.Add(new Point(PX(p, "x", m, true), PX(p, "y", m, false)));
                    if (p.ContainsKey("a_x")) l.Add(new Point(PX(p, "a_x", m, true), PX(p, "a_y", m, false)));
                }
            var dp = d.TryGetValue("puntero", out pu) ? pu as Dictionary<string, object> : null;
            if (dp != null && dp.ContainsKey("x")) l.Add(new Point((int)N(dp, "x", 0) + AX, (int)N(dp, "y", 0) + AY));
        }
        catch { }
        return l;
    }
    // Los ppp de su pantalla, como el Lienzo: el aviso mide 460 × 104 a 96 ppp.
    static float EscalaDeSuPantalla()
    {
        float k = 1f;
        try
        {
            IntPtr dc = GetDC(IntPtr.Zero);
            if (dc != IntPtr.Zero)
            {
                try { int ppp = GetDeviceCaps(dc, 88); if (ppp > 0) k = Math.Max(1f, Math.Min(4f, ppp / 96f)); }
                finally { ReleaseDC(IntPtr.Zero, dc); }
            }
        }
        catch { }
        return k;
    }
    static GraphicsPath Redondeado(RectangleF r, float radio)
    {
        var p = new GraphicsPath(); float d = Math.Max(2f, radio * 2);
        p.AddArc(r.Left, r.Top, d, d, 180, 90); p.AddArc(r.Right - d, r.Top, d, d, 270, 90);
        p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90); p.AddArc(r.Left, r.Bottom - d, d, d, 90, 90);
        p.CloseFigure(); return p;
    }
    [DllImport("user32.dll")] static extern int SetWindowLong(IntPtr h, int i, int v);
    // El aviso, DIBUJADO: sin controles hijos (un botón de verdad puede tomar el foco) y con su «Ahora no» pintado. Vive en su
    // propio hilo STA; el principal solo cambia `Cancelado`, `Actuando` y `Cerrando`, y el aviso los mira en su reloj cada
    // 50 ms: ningún hilo toca la ventana del otro. `Cancelado` y `Actuando` se deciden bajo `Cerrojo`:
    // o él pulsó «Ahora no» antes, o ya se actúa; nunca las dos cosas.
    class Aviso : Form
    {
        public volatile bool Cancelado, Actuando, Cerrando;
        public readonly object Cerrojo = new object();
        string programa, que; int ms; float k; bool pasa, encima; Rectangle boton;
        Stopwatch reloj = Stopwatch.StartNew(); System.Windows.Forms.Timer pulso = new System.Windows.Forms.Timer();
        public Aviso(string programa, string que, int ms, Rectangle zona, bool abajo)
        {
            this.programa = string.IsNullOrEmpty(programa) ? "ese programa" : programa; this.que = que ?? ""; this.ms = ms;
            k = EscalaDeSuPantalla(); int ancho = (int)(460 * k), alto = (int)(104 * k), margen = (int)(14 * k);
            FormBorderStyle = FormBorderStyle.None; ShowInTaskbar = false; TopMost = true; StartPosition = FormStartPosition.Manual;
            BackColor = Color.FromArgb(15, 23, 42); Opacity = 0.94; DoubleBuffered = true; Size = new Size(ancho, alto);
            Location = new Point(zona.Left + (zona.Width - ancho) / 2, abajo ? zona.Bottom - alto - margen : zona.Top + margen);
            boton = new Rectangle((int)(340 * k), (int)(32 * k), (int)(104 * k), (int)(40 * k));
            using (var forma = Redondeado(new RectangleF(0, 0, ancho, alto), 10 * k)) Region = new Region(forma);
            pulso.Interval = 50; pulso.Tick += delegate { Paso(); }; pulso.Start();
        }
        protected override bool ShowWithoutActivation { get { return true; } }
        protected override CreateParams CreateParams
        {   // encima de todo, sin botón en la barra, no se activa nunca, por capas; mientras cuenta, SIN 0x20: recibe su clic
            get { var p = base.CreateParams; p.ExStyle |= 0x8 | 0x80 | 0x08000000 | 0x80000; return p; }
        }
        protected override void WndProc(ref Message m)
        {
            if (m.Msg == 0x21) { m.Result = new IntPtr(3); return; }      // WM_MOUSEACTIVATE → MA_NOACTIVATE: su clic no lo activa
            base.WndProc(ref m);
        }
        void Paso()
        {
            if (Cerrando) { pulso.Stop(); Close(); return; }
            if (Actuando && !pasa)
            {   // Ya actúa: sin botón, y los clics pasan a través (0x20).
                pasa = true; encima = false; Cursor = Cursors.Default;
                SetWindowLong(Handle, -20, GetWindowLong(Handle, -20) | 0x20);
            }
            Invalidate();
        }
        protected override void OnMouseMove(MouseEventArgs e)
        {
            bool sobre = !Actuando && boton.Contains(e.Location);
            if (sobre != encima) { encima = sobre; Cursor = sobre ? Cursors.Hand : Cursors.Default; Invalidate(); }
            base.OnMouseMove(e);
        }
        protected override void OnMouseLeave(EventArgs e) { encima = false; Cursor = Cursors.Default; Invalidate(); base.OnMouseLeave(e); }
        // «AHORA NO» VALE AL BAJAR EL BOTÓN: si se marcara al soltarlo, bajarlo antes de acabar la cuenta y soltarlo
        // después perdería el clic y se actuaría igual, sin que el parte lo dijera.
        protected override void OnMouseDown(MouseEventArgs e)
        {
            if (e.Button == MouseButtons.Left && boton.Contains(e.Location)) lock (Cerrojo) { if (!Actuando) Cancelado = true; }
            Invalidate(); base.OnMouseDown(e);
        }
        protected override void OnMouseUp(MouseEventArgs e) { Invalidate(); base.OnMouseUp(e); }
        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics; g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.AntiAliasGridFit;
            Color azul = Color.FromArgb(56, 189, 248), claro = Color.FromArgb(224, 242, 254), gris = Color.FromArgb(148, 163, 184);
            using (var p = new Pen(azul, Math.Max(1f, k)))
            using (var borde = Redondeado(new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f), 10 * k)) g.DrawPath(p, borde);
            // El número con su anillo (lo que queda de la cuenta); al actuar, un punto fijo en su sitio.
            float cx = 50 * k, cy = Height / 2f, r = 30 * k;
            using (var p = new Pen(Color.FromArgb(51, 65, 85), 3f * k)) g.DrawEllipse(p, cx - r, cy - r, 2 * r, 2 * r);
            if (!Actuando)
            {
                long quedan = Math.Max(0, ms - reloj.ElapsedMilliseconds);
                using (var p = new Pen(azul, 3f * k)) g.DrawArc(p, cx - r, cy - r, 2 * r, 2 * r, -90, 360f * quedan / Math.Max(1, ms));
                using (var f = new Font("Segoe UI", 28f * 96f / 72f * k, FontStyle.Bold, GraphicsUnit.Pixel))
                using (var b = new SolidBrush(azul))
                using (var centrado = new StringFormat())
                {
                    centrado.Alignment = StringAlignment.Center; centrado.LineAlignment = StringAlignment.Center;
                    g.DrawString(Math.Max(1, (quedan + 999) / 1000).ToString(), f, b, new RectangleF(cx - r, cy - r, 2 * r, 2 * r), centrado);
                }
            }
            else using (var b = new SolidBrush(azul)) g.FillEllipse(b, cx - 8 * k, cy - 8 * k, 16 * k, 16 * k);
            float x0 = 96 * k, ancho = (Actuando ? Width - 14 * k : boton.Left - 10 * k) - x0;
            string uno = (Actuando ? "Atlas está usando tu ratón y tu teclado en " : "Atlas va a usar tu ratón y tu teclado en ") + programa;
            string dos = Actuando ? que : que.Length > 0 ? que + " · suelta las manos un momento" : "Suelta las manos un momento";
            using (var formato = new StringFormat())
            {
                formato.Trimming = StringTrimming.EllipsisWord;
                using (var f = new Font("Segoe UI", 11f * 96f / 72f * k, FontStyle.Bold, GraphicsUnit.Pixel))
                using (var b = new SolidBrush(claro)) g.DrawString(uno, f, b, new RectangleF(x0, 16 * k, ancho, 42 * k), formato);
                using (var f = new Font("Segoe UI", 10f * 96f / 72f * k, FontStyle.Regular, GraphicsUnit.Pixel))
                using (var b = new SolidBrush(gris)) g.DrawString(dos, f, b, new RectangleF(x0, 60 * k, ancho, 38 * k), formato);
            }
            if (Actuando) return;
            using (var forma = Redondeado(boton, 8 * k))
            {
                using (var b = new SolidBrush(encima ? Color.FromArgb(51, 65, 85) : Color.FromArgb(30, 41, 59))) g.FillPath(b, forma);
                using (var p = new Pen(azul, Math.Max(1f, k))) g.DrawPath(p, forma);
            }
            using (var f = new Font("Segoe UI", 10.5f * 96f / 72f * k, FontStyle.Bold, GraphicsUnit.Pixel))
            using (var b = new SolidBrush(claro))
            using (var centrado = new StringFormat())
            {
                centrado.Alignment = StringAlignment.Center; centrado.LineAlignment = StringAlignment.Center;
                g.DrawString("Ahora no", f, b, boton, centrado);
            }
        }
    }
    static Aviso ElAviso; static Thread HiloDelAviso; static bool Avisado, Actuo; static long AvisoMs;
    // Lo que dice el aviso antes de actuar: "" = se actúa (no hacía falta, o acabó su cuenta); si no, por qué no se hizo.
    static string AvisarAntes(Dictionary<string, object> d, IntPtr h)
    {
        object o; var a = d.TryGetValue("aviso", out o) ? o as Dictionary<string, object> : null;
        if (a == null) return "";                                       // sin `aviso`, se actúa sin avisar
        DeAtlas = new IntPtr(N(a, "de_atlas", 0));                      // lo que tiene delante Atlas no es suyo (ver DeAtlas)
        int e = Quns();
        if (e == 4 || SuyaACompleta(h)) return "pantalla_completa";    // presentando, siempre; lo suyo a pantalla completa, nunca
        if (e == 3 || CubreSuMonitor(h)) return "";                     // el juego que maneja Atlas: nada encima
        // Su entrada aunque detrás haya llegado una de Atlas, pero solo si llegó DESPUÉS del último aviso que se le dio:
        // ver `SuyaTrasElAviso`.
        long suya; if (!EsSuya(out suya)) suya = SuyaTrasElAviso();
        if (suya < 0 || suya >= N(a, "presente_ms", 45000)) return "";   // no está usando la PC
        int ms = (int)Math.Max(1000, Math.Min(10000, N(a, "ms", 3000)));
        Rectangle zona = Screen.FromPoint(Cursor.Position).WorkingArea; int franja = zona.Top + (int)(132 * EscalaDeSuPantalla());
        bool abajo = false;    // arriba y centrado; abajo si lo que va a pulsar cae en esa franja
        foreach (Point p in PuntosDe(d, h)) if (p.Y >= zona.Top && p.Y <= franja && p.X >= zona.Left && p.X < zona.Right) abajo = true;
        string programa = S(a, "programa") ?? "", que = S(a, "que") ?? "";
        var listo = new ManualResetEvent(false);
        HiloDelAviso = new Thread(delegate()
        {
            try { ElAviso = new Aviso(programa, que, ms, zona, abajo); listo.Set(); Application.Run(ElAviso); }
            catch { listo.Set(); }
        });
        HiloDelAviso.IsBackground = true; HiloDelAviso.SetApartmentState(ApartmentState.STA); HiloDelAviso.Start();
        listo.WaitOne(3000);
        var aviso = ElAviso; if (aviso == null) return "";             // no se pudo dibujar: como sin aviso
        Avisado = true; var reloj = Stopwatch.StartNew();
        try
        {
            while (reloj.ElapsedMilliseconds < ms) { if (aviso.Cancelado) return "aviso_cancelado"; Thread.Sleep(50); }
            // Solo con `bloquear` (apagado de fábrica): tras la cuenta, que lleve `quieto_ms` sin tocar nada, hasta `max_ms` en total.
            long quieto = N(a, "quieto_ms", 1200), tope = Math.Max(ms, N(a, "max_ms", 8000)), ya;
            while (B(a, "bloquear") && EsSuya(out ya) && ya < quieto)
            {
                if (aviso.Cancelado) return "aviso_cancelado";
                if (reloj.ElapsedMilliseconds >= tope) return "esta_usandola";
                Thread.Sleep(50);
            }
            // No le quites el teclado mientras escribe: a su pausa, AQUÍ, con el aviso aún diciendo «va a usar… suelta las
            // manos» y «Ahora no» pulsable (`EsperarSuPausa` mira `Cancelado`). Si no para, "sigue_usandola" (con `PausaMs`),
            // y el aviso no ha dicho nunca que Atlas ya estuviera usando su ratón.
            string porLaPausa = EsperarSuPausa(d, aviso);
            if (porLaPausa.Length > 0) return porLaPausa;
            // Bajo su cerrojo: un «Ahora no» que llega justo al acabar la cuenta no se pierde.
            lock (aviso.Cerrojo) { if (aviso.Cancelado) return "aviso_cancelado"; aviso.Actuando = true; }
            ApuntarAviso();         // se le avisó y se actúa: lo suyo de antes ya no vuelve a avisar (`SuyaTrasElAviso`)
            return "";
        }
        finally { AvisoMs = reloj.ElapsedMilliseconds; }
    }
    static void CerrarAviso()
    {
        var aviso = ElAviso; ElAviso = null; if (aviso == null) return;
        aviso.Cerrando = true;
        try { if (HiloDelAviso != null) HiloDelAviso.Join(400); } catch { }
    }

    static int Fisico(Dictionary<string, object> d)
    {
        try { return FisicoTrasElAviso(d); }
        finally { CerrarAviso(); if (Actuo) ApuntarFin(); }
    }
    static int FisicoTrasElAviso(Dictionary<string, object> d)
    {
        var res = Dic(false); IntPtr h = new IntPtr(N(d, "ventana", 0));
        if (!IsWindow(h)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        // Cambió de tamaño desde que se leyó: ni se pone delante (ver Ancla).
        if (!IsIconic(h) && !Ancla(d, h)) { res["motivo"] = "cambio_de_tamano"; return Decir(res); }
        long suyaAntes = SuEntradaHace();       // su última entrada antes de actuar: ver lo que se abrió sin querer, abajo
        // No le quites el teclado mientras escribe: ver `OrdenTrasElAviso`.
        if (SuyaConElla(d, h, res)) { res["motivo"] = "volvio_a_usarla"; res["hechos"] = 0; return Decir(res); }
        // EL AVISO: antes de ponerla delante (`ShowWindowAsync`, `RetirarGuardias`, `Poner`) y de mirar qué
        // ventana tiene él y dónde está su ratón, para devolvérselos donde estén al acabar la cuenta.
        string porElAviso = AvisarAntes(d, h); res["avisado"] = Avisado; res["aviso_ms"] = AvisoMs;
        if (porElAviso.Length > 0)
        {
            res["motivo"] = porElAviso; res["hechos"] = 0;
            // Su «Ahora no» le devuelve el foco. Si una acción anterior dejó el foco retenido en este programa (un menú
            // abierto: `devolver_a`) y lo de delante sigue siendo de él, se le devuelve ya: su ventana no puede seguir
            // detrás justo cuando él acaba de decir que no. Con su pantalla completa delante no se toca nada. `Poner` puede
            // pulsar Alt: queda apuntado como entrada de Atlas.
            IntPtr volver = new IntPtr(N(d, "devolver_a", 0));
            if (porElAviso != "pantalla_completa" && volver != IntPtr.Zero && IsWindow(volver) && PidDe(volver) != PidDe(h)
                && PidDe(GetForegroundWindow()) == PidDe(h))
            { res["devuelto"] = Poner(volver); ApuntarFin(); }
            if (PausaMs > 0) res["pausa_ms"] = PausaMs;         // esperó a su pausa con el aviso a la vista
            return Decir(res);
        }
        // A que él pare antes de ponerla delante (`EsperarSuPausa`): si no para, no se toca nada. Con el aviso a la vista ya
        // se esperó dentro de él: aquí, solo si no se le avisó.
        string porLaPausa = Avisado ? "" : EsperarSuPausa(d, null);
        if (porLaPausa.Length > 0) { res["motivo"] = porLaPausa; res["hechos"] = 0; res["pausa_ms"] = PausaMs; return Decir(res); }
        Actuo = true;
        IntPtr suyo = GetForegroundWindow(); long devolverA = N(d, "devolver_a", 0); POINT raton; GetCursorPos(out raton);
        // Lo físico sigue el modo de las órdenes: si cada acción devolviera el foco, la ventana iría y vendría sin que él
        // tocara nada. Con `quedarse` (y `presente_ms`), como `Orden`: si él NO está usando la PC (su entrada, mirada antes de
        // actuar), la ventana se queda delante (`quedado`) y Python se la devuelve al acabar la misión; si la está usando, todo
        // como siempre. `seguir`: Atlas ya la tenía delante; si lo de delante ya no es ella, él la recuperó (`recuperada`) y
        // se le devuelve donde esté ahora.
        bool quedarse = B(d, "quedarse"), presente = Avisado || (suyaAntes >= 0 && suyaAntes < N(d, "presente_ms", 45000));
        bool recuperada = B(d, "seguir") && suyo != IntPtr.Zero && !EsDeElla(suyo, h) && !EnLista(suyo, d, "o_si_delante");
        if (recuperada) devolverA = 0;
        bool guardar = quedarse && !presente;
        uint pid = PidDe(h); var antes = DeEsePrograma(pid); int hechos = 0; var antesDeActuar = DeNivelSuperior();
        // ¿Va dirigida a un diálogo suyo? Lo marca Python (`al_dialogo`): el Intro tras escribir en un campo (`_intro_en`, un
        // `KEY enter` sobre ese campo) y el paso `campo` de `_escribir_en_su_foco`.
        // `enSuCampo`: un punto de esta orden ya cayó en el campo de su diálogo (`EnUnCampoDeSuDialogo`).
        bool alDialogo = B(d, "al_dialogo"), enSuCampo = false;
        if (IsIconic(h)) { ShowWindowAsync(h, 9); Thread.Sleep(350); }
        RetirarGuardias();
        if (!Poner(h))
        {
            // Con un diálogo modal suyo abierto («Guardar como»), Windows le pasa a él la activación: no es que Windows no
            // deje ponerla delante (ver `CuelgaDe`). Si la orden no va a ese diálogo, se para abajo.
            if (!CuelgaDe(GetForegroundWindow(), h)) { res["motivo"] = "no_se_puso_delante"; return Decir(res); }
        }
        Thread.Sleep((int)N(d, "asiento", 160));
        RECT m = Marco(h, N(d, "lienzo_w", 0), N(d, "lienzo_h", 0));
        // BLOQUEADA POR SU DIÁLOGO. Con un diálogo modal suyo abierto, ella está
        // deshabilitada y todo lo que se teclee va al diálogo: un KEY o un TYPE sin `target` caerían en el control con foco del
        // diálogo (una letra suelta pulsa el botón que la lleva subrayada, la N de «No guardar»; un Intro, el botón por
        // defecto) y el resultado diría «Hecho». Una orden que no va a ese diálogo no hace nada: `dialogo_delante`.
        if (!alDialogo && !IsWindowEnabled(h)) res["motivo"] = "dialogo_delante";
        // ¿Se fue de la ventana? De ese mismo programa solo vale lo que ha abierto esta acción (un menú, un diálogo):
        // otra ventana suya que ya estaba (en el Explorador, la barra de tareas o el escritorio) también es haberse ido.
        // Salvo un diálogo modal que cuelga de ELLA en una orden dirigida a él (`CuelgaDe`,
        // `al_dialogo`): su «Guardar como» abierto antes de la orden es donde va su Intro. De otro programa, nunca.
        Func<bool> fuera = delegate()
        {
            IntPtr fg = GetForegroundWindow();
            // Entre una ventana y otra (un menú que se abre, un diálogo que se cierra) hay un instante sin ninguna.
            if (fg == IntPtr.Zero) { Thread.Sleep(40); fg = GetForegroundWindow(); }
            return fg != h && (PidDe(fg) != pid || antes.Contains(fg.ToInt64())) && !(alDialogo && CuelgaDe(fg, h));
        };
        try
        {
            object lista; d.TryGetValue("pasos", out lista);
            if (res.ContainsKey("motivo")) lista = null;          // bloqueada por su diálogo: ni un paso
            foreach (object bruto in (IEnumerable)(lista ?? new ArrayList()))
            {
                var p = bruto as Dictionary<string, object>; if (p == null) continue;
                // Si él cambió de ventana (u otro programa se puso delante), se para: lo siguiente caería donde no es.
                if (fuera()) { res["motivo"] = "perdio_el_foco"; break; }
                bool conPunto = p.ContainsKey("x"); string q = S(p, "que");
                if (conPunto) { if (!Ancla(d, h)) { res["motivo"] = "cambio_de_tamano"; break; } m = Marco(h, N(d, "lienzo_w", 0), N(d, "lienzo_h", 0)); }
                int x = PX(p, "x", m, true), y = PX(p, "y", m, false);
                // El ratón de verdad solo actúa si el punto cae EN esa ventana: si no, el clic lo recibiría otra.
                if (conPunto && q != "girar" && !EnElla(h, pid, x, y)) { res["motivo"] = "fuera_de_la_ventana"; break; }
                if (conPunto && q != "girar" && TapadoPorSuDialogo(h, x, y)) { res["motivo"] = "dialogo_delante"; break; }
                // En la orden dirigida a su diálogo, con ella bloqueada: cada punto, en el campo de la lista
                // (`EnUnCampoDeSuDialogo`), y las teclas, solo detrás de un punto así.
                if (alDialogo && q != "espera" && !IsWindowEnabled(h))
                {
                    if (conPunto ? !EnUnCampoDeSuDialogo(h, x, y, p) : !enSuCampo) { res["motivo"] = "dialogo_delante"; break; }
                    if (conPunto) enSuCampo = true;
                }
                // `campo` no hace nada: comprueba que lo que tiene el foco es el campo de ese punto (`CampoConFoco`)
                // antes de las teclas que van detrás. Si no lo es, se para aquí, y no cuenta como hecho. Sin punto (TYPE sin
                // `target`), que lo que tiene el foco no sea una lista ni un botón (`FocoEscribible`).
                if (q == "campo") { if (conPunto ? !CampoConFoco(x, y) : !FocoEscribible()) { res["motivo"] = "sin_campo_con_foco"; break; } continue; }
                switch (q)
                {
                    case "clic":
                    {
                        // Con `mods`, Ctrl, Mayús o Alt mantenidas durante el clic (se pulsan
                        // tras llegar al punto y se sueltan en el finally, pase lo que pase), y `pulsado`, lo que se
                        // mantiene el botón (35 ms si no viene; de 35 a 10.000). Sin ellos, el clic de siempre.
                        string b = S(p, "boton") ?? ""; uint abajo = b == "der" ? 0x0008u : b == "med" ? 0x0020u : 0x0002u;
                        List<int> mods = Mods(p); int pulsado = (int)Math.Max(35, Math.Min(10000, N(p, "pulsado", 35)));
                        Ir(x, y, 110);
                        try
                        {
                            Pulsar(mods); Thread.Sleep(40);
                            for (long k = 0; k < Math.Max(1, N(p, "veces", 1)); k++)
                            {
                                Boton(abajo, 0); bool cortado;
                                try { cortado = Mantener(pulsado, fuera); } finally { Boton(abajo << 1, 0); }
                                if (cortado) { res["boton_cortado"] = true; break; }
                                Thread.Sleep(70);
                            }
                        }
                        finally { Soltar(mods); }
                        break;
                    }
                    case "mover": Ir(x, y, (int)N(p, "ms", 150)); break;
                    case "arrastrar":
                    {   // Con `boton` "der", el derecho. Con `suelto`, el camino va en relativo (la cámara de un juego);
                        // si el puntero sí se movió no era un juego que se lo quede, y se afina hasta el punto exacto.
                        // Con `mods`, pulsadas antes de bajar el botón y soltadas después de
                        // subirlo, en un finally (Ctrl+arrastrar copia en vez de mover); `ms`, lo que dura el trayecto.
                        // El trayecto va a tramos (`PorTramos`) y, si él cambia de ventana a mitad
                        // (Alt+Tab funciona en medio de un arrastre), el puntero vuelve al punto de partida y el botón se
                        // suelta AHÍ (`Volver`): nada cae en la ventana que tenga delante ni a mitad de camino.
                        uint pulsa = S(p, "boton") == "der" ? 0x0008u : 0x0002u; List<int> mods = Mods(p);
                        int ax = PX(p, "a_x", m, true), ay = PX(p, "a_y", m, false), ms = (int)Math.Max(60, Math.Min(10000, N(p, "ms", 600)));
                        Ir(x, y, 110); Thread.Sleep(60);
                        POINT p0; GetCursorPos(out p0); bool cortado = false;
                        try
                        {
                            Pulsar(mods); Boton(pulsa, 0);
                            try
                            {
                                Thread.Sleep(140);
                                if (B(p, "suelto"))
                                {
                                    int hx = 0, hy = 0; POINT p1;
                                    cortado = PorTramos(ms, fuera, delegate(int i, int tramos)
                                    { int tx = (ax - x) * i / tramos, ty = (ay - y) * i / tramos; Empujar(tx - hx, ty - hy, ms / tramos); hx = tx; hy = ty; });
                                    GetCursorPos(out p1);
                                    if (!cortado && Math.Abs(p1.X - p0.X) + Math.Abs(p1.Y - p0.Y) > 3) Ir(ax, ay, 60);
                                }
                                else cortado = PorTramos(ms, fuera, delegate(int i, int tramos)
                                    { Ir(p0.X + (ax - p0.X) * i / tramos, p0.Y + (ay - p0.Y) * i / tramos, ms / tramos); });
                                if (cortado) Volver(p0); else Thread.Sleep(140);
                            }
                            finally { Boton(pulsa << 1, 0); }
                        }
                        finally { Soltar(mods); }
                        if (cortado) { res["arrastre_cortado"] = true; res["motivo"] = "perdio_el_foco"; }
                        break;
                    }
                    case "girar":
                    {   // Con `ms` (el `seconds` de un DRAG con look) dura hasta 10 s, y va a tramos
                        // como un arrastre: si su ventana deja de estar delante, se para (mover la vista no pulsa nada).
                        int gx = PX(p, "a_x", m, true) - x, gy = PX(p, "a_y", m, false) - y, gms = (int)Math.Max(60, Math.Min(10000, N(p, "ms", 350))), hx = 0, hy = 0;
                        if (PorTramos(gms, fuera, delegate(int i, int tramos)
                            { int tx = gx * i / tramos, ty = gy * i / tramos; Empujar(tx - hx, ty - hy, gms / tramos); hx = tx; hy = ty; }))
                            res["motivo"] = "perdio_el_foco";
                        break;
                    }
                    case "rueda":
                    {
                        long n = N(p, "dy", 3); Ir(x, y, 80);
                        for (long k = 0; k < Math.Abs(n); k++) { Boton(0x0800, n > 0 ? -120 : 120); Thread.Sleep(25); }
                        break;
                    }
                    case "texto":
                        foreach (char c in (S(p, "texto") ?? "").Replace("\r\n", "\n"))
                        {
                            // Letra a letra: si él cambia de ventana a mitad, el resto del texto no cae en la suya.
                            if (fuera()) { res["motivo"] = "perdio_el_foco"; break; }
                            if (c == '\n') { Tecla(0x0D, true); Tecla(0x0D, false); }
                            else if (c == '\t') { Tecla(0x09, true); Tecla(0x09, false); }
                            else { Letra(c, true); Letra(c, false); }
                            Thread.Sleep(6);
                        }
                        break;
                    case "tecla":
                    {
                        var vks = new List<int>(); object l;
                        if (p.TryGetValue("vks", out l) && l is IEnumerable) foreach (object o in (IEnumerable)l) vks.Add(Convert.ToInt32(o));
                        foreach (int vk in vks) { Tecla(vk, true); Thread.Sleep(12); }
                        // Mantenida, la última tecla se REPITE como en un teclado de verdad (a los 500 ms, y luego unas
                        // 30 veces por segundo): con una sola pulsación, lo que avanza un paso por pulsación (una lista, un
                        // menú, muchos juegos sencillos) se movería una vez.
                        int dura = (int)Math.Max(30, Math.Min(15000, N(p, "ms", 30))), t0 = Environment.TickCount, toca = 500, va;
                        while ((va = Environment.TickCount - t0) < dura)
                        {
                            if (va >= toca && vks.Count > 0)
                            {   // Si su ventana ya no está delante (él cambió a otra, o la propia tecla la cerró), ni se
                                // repite ni se sigue manteniendo: caería en la que haya ahora.
                                if (fuera()) { res["cortada"] = true; break; }
                                Tecla(vks[vks.Count - 1], true); toca += 33;
                            }
                            Thread.Sleep(Math.Min(10, dura - va));
                        }
                        for (int k = vks.Count - 1; k >= 0; k--) { Tecla(vks[k], false); Thread.Sleep(12); }
                        break;
                    }
                    case "pegar": Pegar(p); break;
                    case "espera": Thread.Sleep((int)Math.Max(0, Math.Min(10000, N(p, "ms", 200)))); break;
                }
                hechos++;
            }
            Thread.Sleep((int)N(d, "cola", 300));
        }
        catch (Exception e) { res["motivo"] = "fallo"; res["error"] = e.GetType().Name + ": " + e.Message; }
        // ¿Dejó algo abierto (un menú, un diálogo de ese programa)? Entonces el foco se queda ahí: devolverlo lo
        // cerraría. Se devuelve tras la acción siguiente (`devolver_a`) o al terminar la misión (`soltar`).
        var nuevas = new List<long>(); var rotulos = new List<string>();
        foreach (long w in DeEsePrograma(pid)) if (!antes.Contains(w))
        {
            var s = new StringBuilder(200); GetWindowText(new IntPtr(w), s, 200); nuevas.Add(w);
            rotulos.Add(s.Length > 0 ? s.ToString() : (Clase(new IntPtr(w)) == "#32768" ? "menú" : ""));
        }
        res["rotulos"] = rotulos;
        IntPtr destino = devolverA != 0 && IsWindow(new IntPtr(devolverA)) ? new IntPtr(devolverA) : suyo;
        // Con él fuera (`guardar`), se queda solo si la acción salió y lo de delante es ella (o un diálogo suyo); si no, como
        // siempre.
        bool quedado = guardar && !res.ContainsKey("motivo") && EsDeElla(GetForegroundWindow(), h) && !B(d, "soltar");
        // `retener`: la ventana se maneja por lo que se ve (un juego) y se queda delante hasta el final de la misión.
        bool retener = (nuevas.Count > 0 || B(d, "retener") || quedado) && !B(d, "soltar"), devuelto = false;
        if (!retener && destino != IntPtr.Zero && destino != h && PidDe(destino) != pid) { devuelto = Poner(destino); MoverA(raton.X, raton.Y); Thread.Sleep(15); Rematar(raton.X, raton.Y); }
        res["ok"] = !res.ContainsKey("motivo"); res["hechos"] = hechos; res["nuevas"] = nuevas; res["retenido"] = retener;
        res["suyo"] = destino.ToInt64(); res["devuelto"] = devuelto; res["delante"] = GetForegroundWindow().ToInt64();
        if (quedarse) { res["presente"] = presente; res["quedado"] = quedado; }
        if (recuperada) res["recuperada"] = true;
        if (suyaAntes >= 0) res["suya_ms"] = suyaAntes;
        // Lo que se abrió sin querer (ver `NuevasDeOtros`): solo si la orden acabó sin que él cambiara de ventana
        // y si él no tocó la PC en los 10 s de antes de actuar (pudo abrirlo él; ver `Orden`). La
        // entrada de mientras es la de Atlas: su ratón y su teclado, por esta orden.
        if (!res.ContainsKey("motivo") && !(suyaAntes >= 0 && suyaAntes < 10000))
        { var otras = NuevasDeOtros(antesDeActuar, h); if (otras.Count > 0) res["de_otros"] = otras; }
        if (Portapapeles.Length > 0) res["portapapeles"] = Portapapeles;
        return Decir(res);
    }

    // La pantalla tal como la ve el usuario: todos sus monitores en una imagen (`monitor` 0) o solo uno (1, 2…).
    static int Pantalla(Dictionary<string, object> d)
    {
        var res = Dic(false); Screen[] todas = Screen.AllScreens; long cual = N(d, "monitor", 0); var lista = new List<object>();
        for (int k = 0; k < todas.Length; k++)
        {
            var m = new Dictionary<string, object>(); Rectangle b = todas[k].Bounds;
            m["n"] = k + 1; m["x"] = b.X; m["y"] = b.Y; m["w"] = b.Width; m["h"] = b.Height; m["principal"] = todas[k].Primary; lista.Add(m);
        }
        res["monitores"] = lista;
        if (cual < 0 || cual > todas.Length) { res["motivo"] = "sin_monitor"; return Decir(res); }
        Rectangle r = cual >= 1 ? todas[cual - 1].Bounds : SystemInformation.VirtualScreen;
        using (var bmp = new Bitmap(r.Width, r.Height))
        {
            using (Graphics g = Graphics.FromImage(bmp)) g.CopyFromScreen(r.X, r.Y, 0, 0, r.Size);
            bmp.Save(S(d, "ruta"), System.Drawing.Imaging.ImageFormat.Png);
        }
        res["ok"] = true; res["ancho"] = r.Width; res["alto"] = r.Height;
        return Decir(res);
    }

    static int Existe(Dictionary<string, object> d)
    {
        var res = Dic(true); var hay = new List<object>(); object l;
        if (d.TryGetValue("rutas", out l) && l is IEnumerable && !(l is string)) foreach (object o in (IEnumerable)l)
        {
            string r = Environment.ExpandEnvironmentVariables((Convert.ToString(o) ?? "").Trim().Trim('"'));
            if (r.StartsWith("~")) r = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile) + r.Substring(1);
            var uno = new Dictionary<string, object>(); uno["ruta"] = r; uno["fichero"] = File.Exists(r); uno["carpeta"] = Directory.Exists(r);
            hay.Add(uno);
        }
        res["rutas"] = hay; return Decir(res);
    }

    // EL EXPLORADOR, POR DENTRO. Sin esto, usar la foto que él tiene abierta en el Explorador obligaría a preguntarle la
    // ruta (CONSULTAR) o a arrastrarla con SU ratón de una ventana a otra. La ventana del
    // Explorador sabe en qué carpeta está y qué tiene seleccionado: se le pregunta por Shell.Application, en un hilo STA, con
    // plazo y con enlace tardío (`InvokeMember`; nada de `dynamic`, que pediría Microsoft.CSharp en este ayudante).
    // ANTES de nada, su clase: la barra de tareas (Shell_TrayWnd) y el escritorio (Progman, WorkerW) también son de
    // explorer.exe y no son una carpeta: contestan `no_es_explorador` sin tocar Shell.Application. Con las pestañas de
    // Windows 11 varias carpetas comparten la ventana: vale la de `LocationName` igual a su título o, si no, la más larga
    // con la que empieza («Descargas y 2 pestañas más»); si dos casan y son carpetas distintas, no se elige ninguna
    // (`pestanas_iguales`): Atlas pregunta la ruta. Contesta {ok, carpeta (Folder.Self.Path), nombre, de_disco,
    // seleccionados, seleccion (como mucho 50 rutas), titulo} y, con `nombres`, `rutas`: [{nombre, rutas (como mucho 5)}],
    // lo de esa carpeta que se llama así: por ParseName (su nombre de fichero) y, además, recorriendo Folder.Items() (como
    // mucho 5.000) por su nombre a la vista (sin la extensión, si él la tiene oculta) o por el del fichero, con o sin
    // extensión: dos que se llaman igual salen los dos. Todo objeto COM se libera
    // (`Marshal.ReleaseComObject`).
    static int Explorador(Dictionary<string, object> d)
    {
        var res = Dic(false); IntPtr h = new IntPtr(N(d, "ventana", 0));
        if (!IsWindow(h)) { res["motivo"] = "sin_ventana"; return Decir(res); }
        string clase = Clase(h);
        if (clase != "CabinetWClass") { res["no_es_explorador"] = true; res["clase"] = clase; return Decir(res); }
        var t = new StringBuilder(300); GetWindowText(h, t, 300); string titulo = t.ToString();
        var nombres = new List<string>(); object l;
        if (d.TryGetValue("nombres", out l) && l is IEnumerable && !(l is string))
            foreach (object o in (IEnumerable)l)
            {
                string n = (Convert.ToString(o) ?? "").Trim();
                if (n.Length > 0 && nombres.Count < 20) nombres.Add(n);
            }
        long hv = h.ToInt64();
        try
        {
            var dicho = (Dictionary<string, object>)EnSta(delegate() { return CarpetaDelExplorador(hv, titulo, nombres, d); }, 15000);
            foreach (KeyValuePair<string, object> kv in dicho) res[kv.Key] = kv.Value;
        }
        catch (Exception e) { res["ok"] = false; res["error"] = e.GetType().Name + ": " + e.Message; }
        // Mover o copiar, ya comprobado en `QueMover`: aquí, fuera del hilo con plazo (una copia grande tarda).
        if (B(res, "ok") && res.ContainsKey("pares")) MoverYa(res);
        res["titulo"] = titulo;
        return Decir(res);
    }
    static Dictionary<string, object> CarpetaDelExplorador(long hwnd, string titulo, List<string> nombres, Dictionary<string, object> pide)
    {
        var res = new Dictionary<string, object>(); var vivos = new List<object>();
        res["ok"] = false;
        try
        {
            Type tipo = Type.GetTypeFromProgID("Shell.Application");
            if (tipo == null) { res["error"] = "sin_shell"; return res; }
            object shell = Activator.CreateInstance(tipo); vivos.Add(shell);
            object ventanas = ComLlamar(shell, "Windows"); vivos.Add(ventanas);
            int total = ventanas == null ? 0 : Convert.ToInt32(ComProp(ventanas, "Count"));
            var suyas = new List<object>(); var lugares = new List<string>();
            for (int i = 0; i < total && i < 200; i++)
            {
                object w = null;
                try { w = ComLlamar(ventanas, "Item", i); } catch { }
                if (w == null) continue;
                vivos.Add(w);
                long suyo = 0;
                try { suyo = Convert.ToInt64(ComProp(w, "HWND")); } catch { }
                if (suyo != hwnd) continue;
                suyas.Add(w); lugares.Add(ComTexto(w, "LocationName"));
            }
            res["pestanas"] = suyas.Count;
            if (suyas.Count == 0) { res["error"] = "no_la_encuentro"; return res; }
            var candidatas = new List<int>();
            if (suyas.Count == 1) candidatas.Add(0);
            for (int i = 0; suyas.Count > 1 && i < lugares.Count; i++)
                if (lugares[i].Length > 0 && string.Equals(lugares[i], titulo, StringComparison.OrdinalIgnoreCase)) candidatas.Add(i);
            if (candidatas.Count == 0)
            {
                int largo = 0;
                for (int i = 0; i < lugares.Count; i++)
                {
                    string lugar = lugares[i];
                    if (lugar.Length == 0 || lugar.Length < largo || !titulo.StartsWith(lugar + " ", StringComparison.OrdinalIgnoreCase)) continue;
                    if (lugar.Length > largo) { largo = lugar.Length; candidatas.Clear(); }
                    candidatas.Add(i);
                }
            }
            if (candidatas.Count == 0) { res["error"] = "no_se_que_pestana"; return res; }
            object doc = null, carpeta = null; string ruta = null;
            foreach (int i in candidatas)
            {
                object d1 = ComProp(suyas[i], "Document"); vivos.Add(d1);
                object c1 = d1 == null ? null : ComProp(d1, "Folder"); vivos.Add(c1);
                object yo = c1 == null ? null : ComProp(c1, "Self"); vivos.Add(yo);
                string r1 = yo == null ? "" : ComTexto(yo, "Path");
                if (ruta == null) { ruta = r1; doc = d1; carpeta = c1; }
                else if (!string.Equals(ruta, r1, StringComparison.OrdinalIgnoreCase)) { res["error"] = "pestanas_iguales"; return res; }
            }
            if (doc == null || carpeta == null) { res["error"] = "sin_carpeta"; return res; }
            res["carpeta"] = ruta ?? ""; res["nombre"] = ComTexto(carpeta, "Title");
            bool deDisco = false;
            try { deDisco = !string.IsNullOrEmpty(ruta) && Directory.Exists(ruta); } catch { }
            res["de_disco"] = deDisco;
            // LO QUE PIDE ATLAS EN ESTA CARPETA: seleccionar sin abrir (`seleccionar`) o mover y copiar
            // (`mover`). Antes, que sea la carpeta que leyó el modelo (`carpeta`): si él la cambió mientras, no se toca nada.
            string leida = SinBarra(S(pide, "carpeta"));
            if ((pide.ContainsKey("seleccionar") || pide.ContainsKey("mover")) && leida.Length > 0
                && !string.Equals(leida, SinBarra(ruta), StringComparison.OrdinalIgnoreCase))
            { res["error"] = "otra_carpeta"; return res; }
            // SIN SU CARPETA, SU TÍTULO. Inicio, Este equipo, una búsqueda o una lectura
            // que el ayudante no contestó no dejan carpeta leída, y `SelectItem` se haría en la que haya AHORA (quitándole su
            // selección) antes de que Python viera el título cambiado. Se compara el título que
            // leyó el modelo (`titulo_leido`) con el de ahora, ANTES de seleccionar; sin título leído no se puede comprobar, y
            // no se toca nada.
            if (pide.ContainsKey("seleccionar") && leida.Length == 0)
            {
                string visto = (S(pide, "titulo_leido") ?? "").Trim();
                if (visto.Length == 0) { res["error"] = "sin_comprobar"; return res; }
                if (!string.Equals(visto, (titulo ?? "").Trim(), StringComparison.OrdinalIgnoreCase)) { res["error"] = "otra_carpeta"; return res; }
            }
            if (pide.ContainsKey("seleccionar") && !Seleccionar(doc, carpeta, S(pide, "seleccionar") ?? "", B(pide, "anadir"), res, vivos)) return res;
            if (pide.ContainsKey("mover") && !QueMover(doc, carpeta, deDisco, pide["mover"] as Dictionary<string, object>, res, vivos)) return res;
            // Lo que se acaba de seleccionar se busca en TODO lo seleccionado (`seleccionado_ok`), sin el tope de 50 de la
            // lista: con Ctrl, uno que quedara detrás de los 50 primeros se daría por «no seleccionado» estándolo. Lo de
            // detrás de los 50 se libera de uno en uno.
            var seleccion = new List<object>(); string buscado = S(res, "seleccionado") ?? ""; bool hallado = false;
            object marcados = ComLlamar(doc, "SelectedItems"); vivos.Add(marcados);
            int n = marcados == null ? 0 : Convert.ToInt32(ComProp(marcados, "Count"));
            for (int i = 0; i < n && (seleccion.Count < 50 || (buscado.Length > 0 && !hallado)); i++)
            {
                object it = null;
                try { it = ComLlamar(marcados, "Item", i); } catch { }
                if (it == null) continue;
                string p = ComTexto(it, "Path");
                if (buscado.Length > 0 && !hallado && string.Equals(SinBarra(p), buscado, StringComparison.OrdinalIgnoreCase)) hallado = true;
                if (seleccion.Count < 50) { vivos.Add(it); if (p.Length > 0) seleccion.Add(p); }
                else { try { Marshal.ReleaseComObject(it); } catch { } }
            }
            res["seleccionados"] = n; res["seleccion"] = seleccion;
            if (buscado.Length > 0) res["seleccionado_ok"] = hallado;
            if (nombres.Count > 0)
            {
                var halladas = new List<object>(); object items = null; int cuantos = 0;
                foreach (string nombre in nombres)
                {
                    // Un acierto de ParseName no se salta los repetidos: busca por el
                    // nombre real del fichero, y con las extensiones ocultas «Fotos» es la carpeta y también «Fotos.zip» (lo
                    // que deja «Extraer todo»), o «LEEME» y «LEEME.txt». Por eso se
                    // recorre Items() igual (mismo tope) y se añade lo demás que case por MismoNombre, sin repetir el suyo.
                    var rutas = new List<object>(); object directo = null; string exacta = "";
                    try { directo = ComLlamar(carpeta, "ParseName", nombre); } catch { }
                    if (directo != null) { vivos.Add(directo); exacta = ComTexto(directo, "Path"); if (exacta.Length > 0) rutas.Add(exacta); }
                    if (items == null)
                    {
                        items = ComLlamar(carpeta, "Items"); vivos.Add(items);
                        cuantos = items == null ? 0 : Convert.ToInt32(ComProp(items, "Count"));
                    }
                    for (int i = 0; i < cuantos && i < 5000 && rutas.Count < 5; i++)
                    {
                        object it = null;
                        try { it = ComLlamar(items, "Item", i); } catch { }
                        if (it == null) continue;
                        string visto = ComTexto(it, "Name"), camino = ComTexto(it, "Path");
                        try { Marshal.ReleaseComObject(it); } catch { }     // de uno en uno: una carpeta puede tener miles
                        if (camino.Length > 0 && MismoNombre(visto, camino, nombre)
                            && !string.Equals(camino, exacta, StringComparison.OrdinalIgnoreCase)) rutas.Add(camino);
                    }
                    var una = new Dictionary<string, object>(); una["nombre"] = nombre; una["rutas"] = rutas; halladas.Add(una);
                }
                res["rutas"] = halladas;
                if (cuantos > 5000) res["sin_mirar_todo"] = cuantos;
            }
            res["ok"] = true;
            return res;
        }
        finally { LiberarCom(vivos); }
    }
    static object ComProp(object o, string nombre)
    {
        return o.GetType().InvokeMember(nombre, System.Reflection.BindingFlags.GetProperty, null, o, null);
    }
    static object ComLlamar(object o, string nombre, params object[] args)
    {
        return o.GetType().InvokeMember(nombre, System.Reflection.BindingFlags.InvokeMethod, null, o, args);
    }
    static string ComTexto(object o, string nombre)
    {
        try { object v = ComProp(o, nombre); return v == null ? "" : (Convert.ToString(v) ?? ""); } catch { return ""; }
    }
    static void LiberarCom(List<object> vivos)
    {
        for (int i = vivos.Count - 1; i >= 0; i--)
        {
            try { if (vivos[i] != null && Marshal.IsComObject(vivos[i])) Marshal.ReleaseComObject(vivos[i]); } catch { }
        }
        vivos.Clear();
    }
    // ¿Se llama así? Por su nombre a la vista («foto», con la extensión oculta) o por el de su fichero, con o sin extensión.
    static bool MismoNombre(string visto, string camino, string nombre)
    {
        if (string.Equals(visto, nombre, StringComparison.OrdinalIgnoreCase)) return true;
        try
        {
            string f = Path.GetFileName(camino);
            return string.Equals(f, nombre, StringComparison.OrdinalIgnoreCase)
                || string.Equals(Path.GetFileNameWithoutExtension(f), nombre, StringComparison.OrdinalIgnoreCase);
        }
        catch { return false; }
    }

    // ── SELECCIONAR SIN ABRIR Y MOVER POR DENTRO. En el Explorador, pulsar un fichero por accesibilidad lo ABRE, y
    //    cortar y pegar usaría SU teclado. Un clic en un fichero de la lista lo SELECCIONA (`SelectItem` de
    //    Shell.Application: sin ratón y sin activar la ventana), y arrastrarlo a una carpeta lo mueve por System.IO: sin
    //    ventanas de confirmación, sin pisar NUNCA uno que ya esté (todo se comprueba antes de mover nada) y mirando después el
    //    origen y el destino. «C:\» sigue siendo «C:\» (`SinBarra`): sin su barra, Path.Combine lo haría relativo.
    static string SinBarra(string p) { p = (p ?? "").Trim(); return p.Length > 3 ? p.TrimEnd('\\') : p; }
    // Lo de la carpeta que se llama `nombre` (`MismoNombre`), vivo en `vivos`; como mucho 5. Si casan varios y solo uno se
    // llama exactamente así a la vista (con las extensiones a la vista: «foto.png» y «foto.jpg»), ese.
    static List<object> LosQueSeLlaman(object carpeta, string nombre, List<object> vivos, bool soloCarpetas)
    {
        var hallados = new List<object>(); object items = ComLlamar(carpeta, "Items"); vivos.Add(items);
        int n = items == null ? 0 : Convert.ToInt32(ComProp(items, "Count"));
        for (int i = 0; i < n && i < 5000 && hallados.Count < 5; i++)
        {
            object it = null;
            try { it = ComLlamar(items, "Item", i); } catch { }
            if (it == null) continue;
            string visto = ComTexto(it, "Name"), camino = ComTexto(it, "Path");
            if (camino.Length > 0 && MismoNombre(visto, camino, nombre) && (!soloCarpetas || Directory.Exists(camino))) { vivos.Add(it); hallados.Add(it); }
            else { try { Marshal.ReleaseComObject(it); } catch { } }
        }
        if (hallados.Count > 1)
        {
            var exactos = new List<object>();
            foreach (object it in hallados) if (string.Equals(ComTexto(it, "Name"), nombre, StringComparison.OrdinalIgnoreCase)) exactos.Add(it);
            if (exactos.Count == 1) return exactos;
        }
        return hallados;
    }
    static List<object> NombresDe(List<object> items)
    {
        var l = new List<object>();
        foreach (object it in items) { string p = SinBarra(ComTexto(it, "Path")); l.Add(p.Length > 0 ? Path.GetFileName(p) : ComTexto(it, "Name")); }
        return l;
    }
    // SelectItem (los SVSI_ de IShellView): 1 seleccionar · 4 quitar la selección de lo demás · 8 que se vea · 16 que sea el
    // elemento con el foco DENTRO de la lista (SVSI_FOCUSED: su recuadro, no el foco del teclado) · 0x40000000 sin tomar el
    // foco (SVSI_NOTAKEFOCUS, desde Windows 7). Con `anadir` (Ctrl), sin el 4: se suma a lo que ya estaba seleccionado. Uno
    // que no está o varios que se llaman igual, no se eligen a ciegas. Lo que evita que la vista se lleve el teclado es
    // SVSI_NOTAKEFOCUS, no el 16: SelectItem corre en el hilo del propio Explorador, y si esa ventana es la que él está
    // usando (su cuadro de búsqueda, la barra de direcciones, un nombre a medias), el teclado podría saltar a la lista.
    const int SinTomarElFoco = 0x40000000;
    static bool Seleccionar(object doc, object carpeta, string nombre, bool anadir, Dictionary<string, object> res, List<object> vivos)
    {
        var hallados = LosQueSeLlaman(carpeta, nombre, vivos, false);
        if (hallados.Count != 1)
        {
            res["error"] = hallados.Count == 0 ? "no_esta" : "varios"; res["fichero"] = nombre;
            if (hallados.Count > 1) res["varios"] = NombresDe(hallados);
            return false;
        }
        ComLlamar(doc, "SelectItem", hallados[0], anadir ? 1 | 8 | 16 | SinTomarElFoco : 1 | 4 | 8 | 16 | SinTomarElFoco);
        res["seleccionado"] = SinBarra(ComTexto(hallados[0], "Path"));
        return true;
    }
    // Qué se mueve y adónde, todo comprobado ANTES de mover nada: los de `nombres` (o lo seleccionado, con `seleccion`) a la
    // carpeta `a_nombre` de esta misma lista (una carpeta, no un fichero) o a `a_ruta` (la de otra ventana del Explorador). No
    // se hace nada si alguno no está, si ya está en esa carpeta, si es la de destino o la contiene, o si allí ya hay uno que se
    // llama igual (`ya_existe`): nunca se pisa. Deja `pares` [{de, a}] para `MoverYa`.
    // MÁS DE `TopeDeMover` SELECCIONADOS, NADA: cortar sin decirlo daría por movido lo que sigue en el origen.
    // Se dice cuántos hay.
    const int TopeDeMover = 50;
    static bool QueMover(object doc, object carpeta, bool deDisco, Dictionary<string, object> m, Dictionary<string, object> res, List<object> vivos)
    {
        if (m == null || !deDisco) { res["error"] = "sin_carpeta_de_disco"; return false; }
        var de = new List<string>(); object l;
        if (B(m, "seleccion"))
        {
            object marcados = ComLlamar(doc, "SelectedItems"); vivos.Add(marcados);
            int n = marcados == null ? 0 : Convert.ToInt32(ComProp(marcados, "Count"));
            if (n > TopeDeMover) { res["error"] = "demasiados"; res["seleccionados"] = n; res["tope"] = TopeDeMover; return false; }
            for (int i = 0; i < n; i++)
            {
                object it = null;
                try { it = ComLlamar(marcados, "Item", i); } catch { }
                if (it == null) continue;
                vivos.Add(it); string p = ComTexto(it, "Path");
                if (p.Length > 0) de.Add(p);
            }
            if (de.Count == 0) { res["error"] = "nada_seleccionado"; return false; }
        }
        else if (m.TryGetValue("nombres", out l) && l is IEnumerable && !(l is string))
            foreach (object o in (IEnumerable)l)
            {
                string nombre = (Convert.ToString(o) ?? "").Trim(); var h = LosQueSeLlaman(carpeta, nombre, vivos, false);
                if (h.Count != 1) { res["error"] = h.Count == 0 ? "no_esta" : "varios"; res["fichero"] = nombre; if (h.Count > 1) res["varios"] = NombresDe(h); return false; }
                de.Add(ComTexto(h[0], "Path"));
            }
        if (de.Count == 0) { res["error"] = "no_esta"; return false; }
        string a = SinBarra(S(m, "a_ruta"));
        if (a.Length == 0)
        {
            string nombreA = (S(m, "a_nombre") ?? "").Trim(); var h = LosQueSeLlaman(carpeta, nombreA, vivos, true);
            res["fichero"] = nombreA;
            if (h.Count != 1)
            {
                res["error"] = h.Count > 1 ? "varios" : LosQueSeLlaman(carpeta, nombreA, vivos, false).Count > 0 ? "destino_no_es_carpeta" : "no_esta";
                if (h.Count > 1) res["varios"] = NombresDe(h);
                return false;
            }
            a = SinBarra(ComTexto(h[0], "Path"));
        }
        res["destino"] = a;
        if (!Directory.Exists(a)) { res["error"] = "destino_no_es_carpeta"; return false; }
        var pares = new List<object>();
        foreach (string bruto in de)
        {
            string p = SinBarra(bruto), suyo = Path.GetFileName(p); bool esCarpeta = Directory.Exists(p);
            res["fichero"] = suyo;
            if (!esCarpeta && !File.Exists(p)) { res["error"] = "no_esta"; return false; }
            if (string.Equals(SinBarra(Path.GetDirectoryName(p)), a, StringComparison.OrdinalIgnoreCase)) { res["error"] = "ya_esta_ahi"; return false; }
            if (esCarpeta && (string.Equals(p, a, StringComparison.OrdinalIgnoreCase) || a.StartsWith(p + "\\", StringComparison.OrdinalIgnoreCase)))
            { res["error"] = "dentro_de_si"; return false; }
            string destino = Path.Combine(a, suyo);
            if (File.Exists(destino) || Directory.Exists(destino)) { res["error"] = "ya_existe"; return false; }
            var par = new Dictionary<string, object>(); par["de"] = p; par["a"] = destino; pares.Add(par);
        }
        res.Remove("fichero"); res["pares"] = pares; res["copiar"] = B(m, "copiar");
        return true;
    }
    // Mueve (o copia, con `copiar`) lo que dejó `QueMover`: File.Move y Directory.Move, o File.Copy sin pisar (`false`). Justo
    // antes, otra vez: si ya hay uno con ese nombre, no se toca. Después mira los dos sitios (`llego`, `sigue_en_origen`). Si
    // uno falla, se para ahí y se dice cuáles ya se hicieron (`movidos`).
    // LO QUE QUEDA A MEDIAS SE DICE. Si al fallar ya hay algo en su destino, lo dejó
    // esta orden (justo antes no estaba): una copia que se cortó en un fichero bloqueado o en una ruta demasiado larga. Se
    // apunta (`a_medias`) y no se borra; si no, al repetir, `QueMover` contestaría
    // `ya_existe` sin que nadie mencionara la copia a medias. Lo que no se copió por ser una unión (`saltados`), también.
    static void MoverYa(Dictionary<string, object> res)
    {
        bool copiar = B(res, "copiar"); var hechos = new List<object>(); object l; res.TryGetValue("pares", out l);
        foreach (object o in (IEnumerable)(l ?? new ArrayList()))
        {
            var par = o as Dictionary<string, object>; if (par == null) continue;
            string de = S(par, "de") ?? "", a = S(par, "a") ?? "";
            var saltados = new List<object>(); bool empezado = false;
            try
            {
                if (File.Exists(a) || Directory.Exists(a)) throw new IOException("ya hay uno que se llama así");
                bool esCarpeta = Directory.Exists(de); empezado = true;
                if (copiar) { if (esCarpeta) CopiarCarpeta(de, a, saltados); else File.Copy(de, a, false); }
                else if (esCarpeta) Directory.Move(de, a); else File.Move(de, a);
            }
            catch (Exception e)
            {
                res["ok"] = false; res["error"] = "fallo"; res["fichero"] = Path.GetFileName(de); res["detalle"] = e.GetType().Name + ": " + e.Message;
                if (empezado && (File.Exists(a) || Directory.Exists(a))) res["a_medias"] = a;
                break;
            }
            var uno = new Dictionary<string, object>(); uno["de"] = de; uno["a"] = a;
            uno["llego"] = File.Exists(a) || Directory.Exists(a); uno["sigue_en_origen"] = File.Exists(de) || Directory.Exists(de);
            if (saltados.Count > 0) uno["saltados"] = saltados;
            hechos.Add(uno);
        }
        res.Remove("pares"); res["movidos"] = hechos;
    }
    // COPIAR UNA CARPETA SIN DEJARLA A MEDIAS. Copiar fichero a fichero no basta:
    // «Documentos» tiene las uniones ocultas «Mi música», «Mis imágenes» y «Mis vídeos», que niegan el
    // listado (UnauthorizedAccessException), y la copia fallaría SIEMPRE a mitad, con media carpeta en el destino. Se
    // recorre el origen ENTERO antes de crear nada, sin entrar en los puntos de reanálisis (las uniones y los enlaces, que
    // además pueden dar vueltas: quedan en `saltados`, por su ruta dentro de la carpeta), y se mira que ninguna ruta del
    // destino pase del límite de Windows (248 una carpeta, 260 un fichero). Si algo de eso falla, no se ha creado nada. Lo
    // que falle después (un fichero bloqueado) deja la copia a medias, y `MoverYa` lo dice.
    static void CopiarCarpeta(string de, string a, List<object> saltados)
    {
        string raiz = SinBarra(de); var carpetas = new List<string>(); var ficheros = new List<string>();
        var pendientes = new Stack<string>(); pendientes.Push(raiz);
        while (pendientes.Count > 0)
        {
            string c = pendientes.Pop(); carpetas.Add(c);
            foreach (string f in Directory.GetFiles(c)) ficheros.Add(f);
            foreach (string s in Directory.GetDirectories(c))
            {
                if ((File.GetAttributes(s) & FileAttributes.ReparsePoint) != 0) { saltados.Add(Dentro("", raiz, s)); continue; }
                pendientes.Push(s);
            }
        }
        foreach (string c in carpetas)
            if (Dentro(a, raiz, c).Length >= 248) throw new PathTooLongException("la carpeta de destino «" + Dentro(a, raiz, c) + "» tendría una ruta demasiado larga para Windows");
        foreach (string f in ficheros)
            if (Dentro(a, raiz, f).Length >= 260) throw new PathTooLongException("el fichero de destino «" + Dentro(a, raiz, f) + "» tendría una ruta demasiado larga para Windows");
        foreach (string c in carpetas) Directory.CreateDirectory(Dentro(a, raiz, c));
        foreach (string f in ficheros) File.Copy(f, Dentro(a, raiz, f), false);
    }
    // `ruta` (que está dentro de `raiz`) llevada a `a`; con `a` vacío, su ruta dentro de `raiz`.
    static string Dentro(string a, string raiz, string ruta)
    {
        string resto = ruta.Length > raiz.Length ? ruta.Substring(raiz.Length).TrimStart('\\') : "";
        return resto.Length == 0 ? a : (a.Length == 0 ? resto : Path.Combine(a, resto));
    }

    // GUARDAR UN FICHERO QUE MANDA ATLAS: una imagen que creó para su documento, o una foto que él
    // mandó. Solo dentro de su carpeta Imágenes\Atlas (GetFolderPath(MyPictures), que respeta OneDrive) o de sus
    // temporales: cualquier otra ruta se rechaza. Nunca pisa nada suyo (si el nombre ya está, «nombre (2)») y comprueba
    // que llegó entero (sha256). Contesta {ok, ruta, bytes, sha256} o {ok: false, error}.
    // Sin carpeta Imágenes (GetFolderPath da "" si no existe) no hay esa raíz: un «Atlas» suelto se resolvería contra
    // la carpeta del proceso, y `Dentro` lo daría por bueno. Por eso una ruta sin carpeta se
    // rechaza («no_hay_carpeta_imagenes») y solo quedan sus temporales. Si ya está con ese nombre y es IDÉNTICO, es el
    // que se mandó antes (una orden que no contestó a tiempo por el túnel y se repite): se devuelve ese, sin otra copia.
    static int Guardar(Dictionary<string, object> d)
    {
        var res = Dic(false); string ruta, huella; byte[] datos;
        string fotos = Environment.GetFolderPath(Environment.SpecialFolder.MyPictures) ?? "", pedida = (S(d, "ruta") ?? "").Trim().Trim('"');
        string imagenes = (fotos.Length > 0 && Path.IsPathRooted(fotos)) ? Path.Combine(fotos, "Atlas") : "";
        if (imagenes.Length > 0) res["imagenes"] = imagenes;
        if (!Path.IsPathRooted(pedida) && imagenes.Length == 0) { res["error"] = "no_hay_carpeta_imagenes"; return Decir(res); }
        try { ruta = Path.GetFullPath(Path.IsPathRooted(pedida) ? pedida : Path.Combine(imagenes, pedida)); }
        catch (Exception e) { res["error"] = "ruta no válida: " + e.Message; return Decir(res); }
        string carpeta = Path.GetDirectoryName(ruta) ?? "", nombre = Path.GetFileNameWithoutExtension(ruta), ext = Path.GetExtension(ruta);
        bool enImagenes = imagenes.Length > 0 && Dentro(carpeta, imagenes);
        if (nombre.Length == 0 || (!enImagenes && !Dentro(carpeta, Path.GetTempPath()))) { res["error"] = "fuera_de_su_carpeta"; return Decir(res); }
        try { datos = Convert.FromBase64String(S(d, "datos") ?? ""); } catch { res["error"] = "los datos no llegaron bien"; return Decir(res); }
        using (var sha = System.Security.Cryptography.SHA256.Create()) huella = BitConverter.ToString(sha.ComputeHash(datos)).Replace("-", "").ToLowerInvariant();
        if (!string.Equals(S(d, "sha256") ?? huella, huella, StringComparison.OrdinalIgnoreCase)) { res["error"] = "llegó incompleto"; return Decir(res); }
        Directory.CreateDirectory(carpeta);
        for (int n = 2; File.Exists(ruta) && n < 500; n++)
        {
            if (MismoFichero(ruta, datos.Length, huella)) { res["ok"] = true; res["ruta"] = ruta; res["bytes"] = datos.Length; res["sha256"] = huella; res["ya_estaba"] = true; return Decir(res); }
            ruta = Path.Combine(carpeta, nombre + " (" + n + ")" + ext);
        }
        using (var fs = new FileStream(ruta, FileMode.CreateNew)) fs.Write(datos, 0, datos.Length);
        res["ok"] = true; res["ruta"] = ruta; res["bytes"] = datos.Length; res["sha256"] = huella;
        return Decir(res);
    }
    static bool MismoFichero(string ruta, long bytes, string huella)
    {
        try
        {
            if (new FileInfo(ruta).Length != bytes) return false;
            using (var sha = System.Security.Cryptography.SHA256.Create())
            using (var f = File.OpenRead(ruta))
                return BitConverter.ToString(sha.ComputeHash(f)).Replace("-", "").ToLowerInvariant() == huella;
        }
        catch { return false; }
    }
    static bool Dentro(string carpeta, string raiz)
    {
        return (Path.GetFullPath(carpeta).TrimEnd('\\') + "\\").StartsWith(Path.GetFullPath(raiz).TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase);
    }

    // Las órdenes que van una tras otra con lo que hace Atlas: antes de ellas se apunta su entrada (`ApuntarSuya`).
    static readonly string[] AntesDeActuar = { "orden", "fisico", "foco", "texto", "pulsar", "cerrar", "mostrar", "abrir",
        "asomar", "devolver", "mensajes", "sondeo", "canal", "agrandar" };
    public static int Main(string[] a)
    {
        try { SetProcessDPIAware(); } catch { }
        try { Console.OutputEncoding = new UTF8Encoding(false); } catch { }
        var d = new Dictionary<string, object>();
        try
        {
            if (a.Length > 1)
            {   // `-`: la carga no cabía en la línea de órdenes y llega por la entrada estándar (también en base64).
                string b64 = a[1];
                if (b64 == "-") { using (var r = new StreamReader(Console.OpenStandardInput(), Encoding.ASCII)) b64 = r.ReadToEnd().Trim(); }
                d = NuevoJson().Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(Convert.FromBase64String(b64)));
            }
            // Su entrada, apuntada antes de que Atlas genere la suya (ver `ApuntarSuya`).
            if (Array.IndexOf(AntesDeActuar, a.Length > 0 ? a[0] : "") >= 0) ApuntarSuya();
            switch (a.Length > 0 ? a[0] : "")
            {
                case "orden": return Orden(d);
                case "texto": return Texto(d);
                case "devolver":
                {   // Devuelve el foco. Con `si_cerradas`, solo si ninguna de esas ventanas (un menú, un diálogo) sigue a la vista.
                    var r = Dic(true); int quedan = 0; object l;
                    if (d.TryGetValue("si_cerradas", out l) && l is IEnumerable && !(l is string)) foreach (object o in (IEnumerable)l)
                    { IntPtr w = new IntPtr(Convert.ToInt64(o)); if (IsWindow(w) && IsWindowVisible(w)) quedan++; }
                    // `si_delante`: solo si lo de delante sigue siendo la ventana que Atlas dejó ahí (la
                    // que se pone delante sola). Si él ya se fue a otra, se le quitaría la suya para darle una de antes.
                    IntPtr dejada = new IntPtr(N(d, "si_delante", 0));
                    bool sigue = dejada == IntPtr.Zero || EsDeElla(GetForegroundWindow(), dejada);
                    // `o_si_delante`: o si lo de delante es una ventana que una orden de
                    // Atlas dejó ahí sin él (la abrió su acción y el vigía no pudo quitarla): se le devuelve igual la suya.
                    if (!sigue && EnLista(GetForegroundWindow(), d, "o_si_delante")) sigue = true;
                    // `de_la_mision`: o si lo de delante es OTRA ventana de la misión (la que abrió
                    // OPEN_LINK, un diálogo, otra que manejó) y él no ha tocado la PC desde la última acción de Atlas (sin
                    // saberlo, como `si_delante`). Lo que él puso delante (otra) no se toca. Además, él NO tiene que estar usando la PC
                    // (su entrada es de hace `presente_ms` o más): solo lo manda Atlas con la ventana retenida para toda la misión.
                    // «Desde la última acción de Atlas» se mide aquí, con el reloj de su PC (`MiFinHace`, el `fin` de fisico.json):
                    // contado por Atlas desde que LLEGÓ la respuesta, una entrada suya de hasta un viaje de ida y vuelta por el túnel
                    // después contaría como de antes. `sin_el_ms` (que ya trae ese margen) queda para cuando aquí no hay `fin`.
                    if (!sigue && EnLista(GetForegroundWindow(), d, "de_la_mision"))
                    {
                        long suyaHace = SuEntradaHace(), finHace = MiFinHace();
                        sigue = suyaHace < 0 || (suyaHace >= N(d, "presente_ms", 45000)
                                                 && suyaHace >= (finHace >= 0 ? finHace : N(d, "sin_el_ms", 0)));
                    }
                    // `si_nada_suyo_desde`: la hora (UTC, en ms) en que acabó el vigía del ayudante de
                    // Office. Si él tocó la PC después (un clic en esa ventana de Office mientras iba y volvía la petición, otra
                    // ventana), lo de delante ya es cosa suya: no se le quita, y `Poner` no pulsa Alt sobre lo que está usando.
                    long sinElDesde = N(d, "si_nada_suyo_desde", 0);
                    if (sigue && sinElDesde > 0) { long suyaHace = SuEntradaHace(); if (suyaHace >= 0 && MsUtc() - suyaHace > sinElDesde) sigue = false; }
                    if (!sigue) r["ya_no_estaba"] = true;
                    r["quedan"] = quedan; r["devuelto"] = quedan == 0 && sigue && Poner(new IntPtr(N(d, "ventana", 0)));
                    return Decir(r);
                }
                case "sondeo": return Sondeo(d);
                case "asomar": return Asomar(d);
                case "guardia": return Guardia(d);
                case "pulsar": return Pulsar(d);
                case "cerrar": return Cerrar(d);
                case "mostrar": return Mostrar(d);
                case "agrandar": return Agrandar(d);
                case "abrir": return Abrir(d);
                case "web": return Web(d);
                case "canal": return Canal(d);
                case "puntero": { var r = Dic(true); r["nuevo"] = Apuntar(d); return Decir(r); }
                case "puntero_vivo": return PunteroVivo();
                case "despierta": return Despierta(d);
                case "despierta_vivo": return DespiertaVivo();
                case "fisico": return Fisico(d);
                case "mensajes": return Mensajes(d);
                case "existe": return Existe(d);
                case "explorador": return Explorador(d);
                case "guardar": return Guardar(d);
                case "pantalla": return Pantalla(d);
                case "foco":
                {   // Quién tiene el foco, y cuánto lleva el usuario sin tocar el teclado ni el ratón.
                    var r = Dic(true); IntPtr fg = GetForegroundWindow(); r["ventana"] = fg.ToInt64(); r["pid"] = (long)PidDe(fg);
                    var li = new LASTINPUTINFO(); li.cb = 8;
                    r["inactivo_ms"] = GetLastInputInfo(ref li) ? (long)unchecked((uint)Environment.TickCount - li.t) : -1L;
                    // Y cuánto hace de la SUYA, sin la de Atlas: es lo que mira `_ausente` en Python.
                    long suyaMs = SuEntradaHace(); if (suyaMs >= 0) r["suya_ms"] = suyaMs;
                    return Decir(r);
                }
            }
            var mal = Dic(false); mal["error"] = "accion desconocida"; return Decir(mal);
        }
        catch (Exception e) { var mal = Dic(false); mal["error"] = e.GetType().Name + ": " + e.Message; Decir(mal); return 3; }
    }
}
'''


_ESC_REFERENCIAS = ("System.Web.Extensions", "System.Windows.Forms", "System.Drawing", "System.Management")


def _esc_fuente_del_ayudante(cual: str = "ayudante") -> tuple:
    """Devuelve `(código C#, ensamblados)` del ayudante `cual` («ayudante» u «oficina»).
    Solo C# 5 (.NET Framework 4.x): sin interpolación, `?.`, `nameof`, `=>` ni `out var`.
    """
    if cual == "oficina":
        from escritorio import oficina
        return oficina.FUENTE_CS, oficina.REFERENCIAS
    return _ESC_AYUDANTE_CS, _ESC_REFERENCIAS


def escritorio_cual_ayudante(accion: str) -> str:
    """Qué ayudante atiende esa acción."""
    return "oficina" if accion == "oficina" else "ayudante"


def escritorio_nombre_del_ayudante(cual: str) -> str:
    """Nombre del ayudante `cual` para el registro de Atlas."""
    return "el ayudante de Office" if cual == "oficina" else "el ayudante del escritorio (el vigía del foco)"


def escritorio_huella_del_ayudante(cual: str = "ayudante") -> str:
    """Huella de `cual`: cambia con su código; cada versión se compila una vez."""
    import hashlib
    return hashlib.sha256(_esc_fuente_del_ayudante(cual)[0].encode("utf-8")).hexdigest()[:10]


# Guion de una línea con el código entero en gzip+base64: respaldo de
# `escritorio_instalacion_del_ayudante`, solo mientras quepa.
_ESC_GUION_DEL_AYUDANTE = (
    "$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
    "$d = Join-Path $env:LOCALAPPDATA 'Atlas\\escritorio'; $e = Join-Path $d '__CUAL_____HUELLA__.exe'; "
    "if (-not (Test-Path -LiteralPath $e -PathType Leaf)) { try { "
    "New-Item -ItemType Directory -Force -Path $d | Out-Null; "
    "$m = New-Object System.IO.MemoryStream(,[Convert]::FromBase64String('__FUENTE__')); "
    "$z = New-Object System.IO.Compression.GZipStream($m, [System.IO.Compression.CompressionMode]::Decompress); "
    "$s = (New-Object System.IO.StreamReader($z, [System.Text.Encoding]::UTF8)).ReadToEnd(); "
    "Add-Type -TypeDefinition $s -OutputAssembly $e -OutputType ConsoleApplication "
    "-ReferencedAssemblies __REFERENCIAS__; "
    "Get-ChildItem -LiteralPath $d -Filter '__CUAL___*.exe' | Where-Object { $_.FullName -ne $e } | "
    "Remove-Item -Force -ErrorAction SilentlyContinue "
    "} catch { 'ATLAS_AYUDANTE_NO|' + (([string]$_.Exception.Message) -replace '\\s+', ' '); exit } }; "
    "if (Test-Path -LiteralPath $e -PathType Leaf) { 'ATLAS_AYUDANTE|' + $e } "
    "else { 'ATLAS_AYUDANTE_NO|no quedo el fichero' }"
)


def escritorio_guion_del_ayudante(cual: str = "ayudante") -> str:
    """Guion de una línea que deja compilado el ayudante `cual` y dice dónde está.
    Es el respaldo de `escritorio_instalacion_del_ayudante`.
    """
    import base64
    import gzip
    codigo, referencias = _esc_fuente_del_ayudante(cual)
    # Sin la hora dentro del gzip: el mismo código da siempre el mismo guion.
    fuente = base64.b64encode(gzip.compress(codigo.encode("utf-8"), 9, mtime=0)).decode("ascii")
    return (_ESC_GUION_DEL_AYUDANTE.replace("__CUAL__", cual)
            .replace("__HUELLA__", escritorio_huella_del_ayudante(cual))
            .replace("__REFERENCIAS__", ",".join("'" + r + "'" for r in referencias))
            .replace("__FUENTE__", fuente))


# Se lee toda la entrada, o quien escribe espera.
# Huella antes de compilar: lo cortado no da error.
# Solo comillas simples: la doble llega escapada.
_ESC_ARRANQUE_DEL_AYUDANTE = (
    "$f = [Console]::In.ReadToEnd().Trim(); "
    "$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
    "$d = Join-Path $env:LOCALAPPDATA 'Atlas\\escritorio'; $e = Join-Path $d '__CUAL_____HUELLA__.exe'; "
    "if (-not (Test-Path -LiteralPath $e -PathType Leaf)) { try { "
    "if (-not $f) { throw 'no llego el codigo por la entrada estandar' }; "
    "New-Item -ItemType Directory -Force -Path $d | Out-Null; "
    "$m = New-Object System.IO.MemoryStream(,[Convert]::FromBase64String($f)); "
    "$z = New-Object System.IO.Compression.GZipStream($m, [System.IO.Compression.CompressionMode]::Decompress); "
    "$s = (New-Object System.IO.StreamReader($z, [System.Text.Encoding]::UTF8)).ReadToEnd(); "
    "$h = [BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash("
    "[System.Text.Encoding]::UTF8.GetBytes($s))).Replace('-', '').ToLowerInvariant(); "
    "if (-not $h.StartsWith('__HUELLA__')) { throw 'el codigo llego incompleto o cambiado por el camino' }; "
    "Add-Type -TypeDefinition $s -OutputAssembly $e -OutputType ConsoleApplication "
    "-ReferencedAssemblies __REFERENCIAS__; "
    "Get-ChildItem -LiteralPath $d -Filter '__CUAL___*.exe' | Where-Object { $_.FullName -ne $e } | "
    "Remove-Item -Force -ErrorAction SilentlyContinue "
    "} catch { 'ATLAS_AYUDANTE_NO|' + (([string]$_.Exception.Message) -replace '\\s+', ' '); exit } }; "
    "if (Test-Path -LiteralPath $e -PathType Leaf) { 'ATLAS_AYUDANTE|' + $e } "
    "else { 'ATLAS_AYUDANTE_NO|no quedo el fichero' }"
)

# Largo máximo del guion de una línea. Windows admite 32.767 caracteres; el Sentinel añade el
# arranque de `powershell.exe` y las comillas.
_ESC_CABE_EN_UNA_LINEA = 32000


def escritorio_instalacion_del_ayudante(cual: str = "ayudante") -> tuple:
    """`(argumentos de powershell.exe, entrada)` que dejan el ayudante `cual` compilado en la
    máquina. La entrada es el código en gzip+base64; sin fecha, así que el mismo código da la
    misma entrada.
    """
    import base64
    import gzip
    codigo, referencias = _esc_fuente_del_ayudante(cual)
    arranque = (_ESC_ARRANQUE_DEL_AYUDANTE.replace("__CUAL__", cual)
                .replace("__HUELLA__", escritorio_huella_del_ayudante(cual))
                .replace("__REFERENCIAS__", ",".join("'" + r + "'" for r in referencias)))
    entrada = base64.b64encode(gzip.compress(codigo.encode("utf-8"), 9, mtime=0)).decode("ascii")
    return ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", arranque], entrada


def escritorio_ruta_del_ayudante(salida) -> str:
    """La ruta que contestó el guion, o "" si no se pudo dejar compilado."""
    hallado = re.search(r"ATLAS_AYUDANTE\|([^\r\n]+)", str(salida or ""))
    return hallado.group(1).strip() if hallado else ""


def _esc_por_que_no_se_instalo(salida, fallo) -> str:
    """Motivo por el que no quedó compilado: lo que dijo el guion (`ATLAS_AYUDANTE_NO|…`), lo que
    escribió o el fallo del viaje.
    """
    texto = str(salida or "")
    hallado = re.search(r"ATLAS_AYUDANTE_NO\|([^\r\n]*)", texto)
    motivo = hallado.group(1) if hallado else (texto if texto.strip() else str(fallo or ""))
    return " ".join(motivo.split())[:220] or "no contestó nada"


async def escritorio_instalar_ayudante(cual: str, por_la_entrada, por_la_linea) -> tuple:
    """`(ruta, por qué no)`: deja el ayudante `cual` compilado allí. Prueba `por_la_entrada` y, si
    no contesta con la ruta, `por_la_linea` mientras quepa. Ambos devuelven `(lo que escribió,
    fallo del viaje)`.
    """
    argumentos, entrada = escritorio_instalacion_del_ayudante(cual)
    salida, fallo = await por_la_entrada(argumentos, entrada)
    ruta = escritorio_ruta_del_ayudante(salida)
    if ruta:
        return ruta, ""
    motivo = _esc_por_que_no_se_instalo(salida, fallo)
    guion = escritorio_guion_del_ayudante(cual)
    if len(guion) >= _ESC_CABE_EN_UNA_LINEA:
        return "", f"no se pudo compilar: {motivo} (y es demasiado grande para intentarlo de la otra forma)"
    salida, fallo = await por_la_linea(guion)
    ruta = escritorio_ruta_del_ayudante(salida)
    if ruta:
        return ruta, ""
    otro = _esc_por_que_no_se_instalo(salida, fallo)
    return "", f"no se pudo compilar: {motivo}" + ("" if otro == motivo else f" (de la otra forma: {otro})")


def escritorio_orden_del_ayudante(accion: str, carga: dict) -> list:
    """Argumentos para lanzar el ayudante: la acción y su carga en JSON base64. Lista vacía si la
    carga no cabe en una línea de órdenes.
    """
    import base64
    b64 = base64.b64encode(json.dumps(carga, ensure_ascii=False).encode("utf-8")).decode("ascii")
    return [accion, b64] if len(b64) <= _ESC_MAX_CARGA else []


def escritorio_entrada_del_ayudante(accion: str, carga: dict) -> tuple:
    """`(argumentos, entrada)` para lanzar el ayudante. Las órdenes del canal web, las de Office y
    lo que no quepa van por la entrada estándar: los argumentos dicen `-` y `entrada` es la carga
    en base64.
    """
    import base64
    b64 = base64.b64encode(json.dumps(carga, ensure_ascii=False).encode("utf-8")).decode("ascii")
    return (([accion, "-"], b64) if (accion in ("web", "oficina") or len(b64) > _ESC_MAX_CARGA)
            else ([accion, b64], ""))


def _esc_hwnd(ventana) -> int:
    """Id de agent-desktop (`w-…`) a manejador: `w-1771536` -> 1771536."""
    hallado = re.fullmatch(r"w-(\d+)", str(ventana or "").strip())
    return int(hallado.group(1)) if hallado else 0


def _esc_ventana_de_ref(ref: str, memoria) -> str:
    """El id (`w-…`) de la ventana de la que salió esa ref; vacío si no consta."""
    hallado = re.match(r"^@([^:]+):(e\d+)$", str(ref or "").strip())
    if not hallado or not isinstance(memoria, dict):
        return ""
    return str(((memoria.get("lecturas") or {}).get(hallado.group(1)) or {}).get("ventana") or "")


def _esc_objetivo(argv: list, juicio: dict, memoria) -> int:
    """El manejador de la ventana sobre la que actúa la orden (0 si no se sabe)."""
    directo = _esc_hwnd(_esc_valor(argv, "--window-id"))
    if directo:
        return directo
    for ref in juicio.get("refs") or []:
        suyo = _esc_hwnd(_esc_ventana_de_ref(ref, memoria))
        if suyo:
            return suyo
    return 0


def _esc_separar_foco(salida) -> tuple:
    """`(lo que escribió agent-desktop, la cuenta del vigía)` de la salida del ayudante."""
    texto = str(salida or "")
    corte = texto.rfind("ATLAS_FOCO ")
    if corte < 0:
        return texto, {}
    try:
        cuenta = json.loads(texto[corte + len("ATLAS_FOCO "):].strip().splitlines()[0])
    except Exception:
        cuenta = {}
    return texto[:corte], cuenta if isinstance(cuenta, dict) else {}


def _esc_json_del_ayudante(res) -> dict:
    """La línea JSON con que contesta el ayudante a `texto`, `pulsar`, `cerrar`, `mostrar` y `abrir`."""
    if not isinstance(res, dict) or not res.get("ok"):
        return {}
    for linea in reversed(str(res.get("output") or "").strip().splitlines() or [""]):
        if linea.strip().startswith("{"):
            try:
                dicho = json.loads(linea)
                return dicho if isinstance(dicho, dict) else {}
            except Exception:
                return {}
    return {}


async def _esc_hay_ayudante(ayuda, memoria) -> bool:
    """Pregunta si hay ayudante en la máquina, una vez por misión. Un «no» se guarda en
    `memoria["por_que_no_ayudante"]`; un corte no se guarda y anota el motivo en
    `memoria["ayudante_por_el_camino"]`.
    """
    if ayuda is None:
        return False
    if isinstance(memoria, dict) and "ayudante" in memoria:
        return bool(memoria["ayudante"])
    motivo = ""
    try:
        res = await ayuda("foco", {}, 60.0)
        if isinstance(res, dict) and (res.get("por_el_camino") or res.get("timed_out")):
            if isinstance(memoria, dict):
                memoria["ayudante_por_el_camino"] = (" ".join(str(res.get("error") or "").split())[:300]
                                                     or "la PC no contestó")
                memoria["ayudante_cortado"] = bool(res.get("por_el_camino"))
            return False
        dicho = _esc_json_del_ayudante(res)
        hay = bool(dicho.get("ok"))
        if not hay:
            motivo = str((res.get("error") if isinstance(res, dict) else "") or dicho.get("error") or "")
    except Exception as e:
        hay, motivo = False, str(e)
    if isinstance(memoria, dict):
        memoria["ayudante"] = hay
        motivo = " ".join(motivo.split())[:300]
        if motivo:
            memoria["por_que_no_ayudante"] = motivo
    return hay


# Motivos por los que el aviso impide usar el ratón y el teclado del usuario. `esta_usandola` solo
# frena con `ventanas.BLOQUEAR_SI_LA_USA` activo.
_ESC_POR_EL_AVISO = {
    "aviso_cancelado": ("él pulsó «Ahora no» en el aviso de su pantalla: no quiere que use su ratón y su teclado ahora. No "
                        "lo repitas en esta misión: sigue por otro camino (por dentro, por mensajes) o déjalo pendiente en "
                        "el DONE"),
    "esta_usandola": ("él siguió usando su ratón o su teclado durante el aviso de su pantalla, y no se tocó nada para no "
                      "pisarle"),
    "pantalla_completa": ("tiene un programa a pantalla completa (un juego, un vídeo o una presentación): no se le quita la "
                          "pantalla. Sigue con lo que va por dentro y deja esto pendiente en el DONE"),
    # No quitar el teclado mientras el usuario escribe: `EsperarSuPausa` y `SuyaConElla` en el
    # ayudante.
    "sigue_usandola": ("él está usando la PC: esperé a que dejara de escribir y de mover el ratón, y no paró, así que no se "
                       "tocó nada para no quitarle el teclado. Sigue cuando pare: un WAIT de unos segundos y repítelo"),
    "volvio_a_usarla": ("él volvió a usar su teclado o su ratón con una ventana de la misión delante: paré aquí para no "
                        "quitarle el teclado, y esto no se hizo. Sigue cuando pare: un WAIT de unos segundos y repítelo"),
}


def _esc_aviso_de(salida) -> dict:
    """Lo que dijo el aviso de su pantalla en la salida de `orden` (la línea `ATLAS_AVISO {…}`), o {} si no la hay."""
    texto = str(salida or "")
    corte = texto.rfind("ATLAS_AVISO ")
    if corte < 0:
        return {}
    try:
        dicho = json.loads(texto[corte + len("ATLAS_AVISO "):].strip().splitlines()[0])
    except Exception:
        dicho = {}
    return dicho if isinstance(dicho, dict) else {}


async def _esc_orden_vigilada(correr, ayuda, argv: list, texto, plazo: float, objetivo: int = 0,
                              prestar: bool = False, todo: bool = False, cola: int = 450,
                              retener: bool = False, quedarse: bool = False, seguir: bool = False,
                              presente_ms: int = 0, lote=None) -> dict:
    """Lanza una orden con vigía del foco, nunca dos veces; devuelve lo de `correr` más `foco`. Con
    `prestar` y el aviso sin dejar actuar: `{ok: False, aviso, error}`. `lote` vuelve como
    {hechos, total, parada}.
    """
    if ayuda is None:
        return await correr(argv, texto, plazo)
    carga = {"args": list(argv) + (["--stdin"] if texto is not None else []), "objetivo": int(objetivo or 0),
             "cola": int(cola)}
    if texto is not None:
        carga["texto"] = str(texto)
    if todo:
        carga["todo"] = True
    if prestar:
        carga.update({"prestar": True, "traer": int(objetivo or 0), "todo": True, "retener": bool(retener)})
    if quedarse:
        carga["quedarse"] = True
    if seguir:
        carga["seguir"] = True
    if presente_ms:
        # Desde cuándo cuenta él como presente: con él, el ayudante mira su entrada antes de actuar (`presente`).
        carga["presente_ms"] = int(presente_ms)
    if lote:
        carga["lote"] = [list(x) for x in lote]
        if not escritorio_orden_del_ayudante("orden", dict(carga, exe="C:\\" + "x" * 120)):
            carga.pop("lote")
    if not escritorio_orden_del_ayudante("orden", dict(carga, exe="C:\\" + "x" * 120)):
        return await correr(argv, texto, plazo)
    res = await ayuda("orden", carga, plazo + 10)
    if not isinstance(res, dict) or res.get("no_hay"):
        return await correr(argv, texto, plazo)
    if not res.get("ok"):
        # Con `con_lote`: si se perdió la respuesta de una tanda de botones, se perdió la de todos,
        # no solo la del primero (ver `escritorio_ejecutar`).
        return dict(res, con_lote=True) if "lote" in carga else res
    avisado = _esc_aviso_de(res.get("output"))
    if avisado.get("motivo"):
        motivo = str(avisado["motivo"])
        return {"ok": False, "aviso": motivo, "aviso_ms": int(avisado.get("aviso_ms") or 0),
                "devuelto": bool(avisado.get("devuelto")),  # su ventana, ya devuelta
                "error": "No se hizo: " + _ESC_POR_EL_AVISO.get(
                    motivo, "el aviso de su pantalla no dejó usar su ratón y su teclado")}
    salida, cuenta = _esc_separar_foco(res.get("output"))
    if "lote" in carga:
        salida, hecho = _esc_separar_lote(salida)
        return dict(res, output=salida, foco=cuenta, lote=hecho)
    return dict(res, output=salida, foco=cuenta)


def _esc_separar_lote(salida) -> tuple:
    """Separa la salida de una orden con `lote` en `(lo que escribió agent-desktop, lo hecho de la
    tanda)`. Quita la línea `ATLAS_LOTE`; `{}` si no está.
    """
    texto = str(salida or "")
    corte = texto.rfind("ATLAS_LOTE ")
    if corte < 0:
        return texto, {}
    try:
        hecho = json.loads(texto[corte + len("ATLAS_LOTE "):].strip().splitlines()[0])
    except Exception:
        hecho = {}
    resto = texto[corte + len("ATLAS_LOTE "):].split("\n", 1)
    return texto[:corte] + (resto[1] if len(resto) > 1 else ""), hecho if isinstance(hecho, dict) else {}


def _esc_apuntar_aviso(memoria, res) -> None:
    """Anota en la memoria el aviso de la pantalla: `aviso_fisico` (por qué no se hizo, o "dado") y
    `aviso_ms`. Solo usa lo que contestó el ayudante.
    """
    if not isinstance(memoria, dict) or not isinstance(res, dict):
        return
    cuenta = res.get("foco") if isinstance(res.get("foco"), dict) else {}
    if res.get("aviso"):
        memoria["aviso_fisico"], memoria["aviso_ms"] = str(res["aviso"]), int(res.get("aviso_ms") or 0)
        if res.get("devuelto"):
            memoria["aviso_devuelto"] = True
    elif cuenta.get("avisado"):
        memoria["aviso_fisico"], memoria["aviso_ms"] = "dado", int(cuenta.get("aviso_ms") or 0)


def _esc_nota_del_foco(cuenta, sub: str = "") -> str:
    """Lo que pasó con el foco del usuario, dicho en el resultado (vacío si no pasó nada)."""
    if not isinstance(cuenta, dict) or not cuenta.get("robos"):
        return ""
    if int(cuenta.get("devueltos") or 0) < int(cuenta.get("robos") or 0):
        return ("\n  ⚠️ Esa ventana se quedó DELANTE y no pude devolverle el foco al usuario: lo que teclee ahora cae "
                "en ella. No sigas actuando ahí sin decírselo.")
    nota = (f"\n  (esa ventana se puso delante {int(cuenta.get('ms') or 0)} ms; el foco ya está otra vez en la del "
            f"usuario)")
    if sub == "expand":
        nota += (" Si era un menú, al devolverle el foco se habrá cerrado: en este programa los menús solo se "
                 "sostienen con la ventana delante (usa `menu @ref \"Opción\"`, que pide permiso).")
    return nota


async def _esc_sondeo(ayuda, memoria, ventana: int) -> dict:
    """Describe la ventana como `{"chromium", "campos", "botones"}`; vacío si no se pudo saber.

    Sin controles con ventana propia no se intenta el mensaje directo.
    """
    if ayuda is None or not ventana or not isinstance(memoria, dict):
        return {}
    sondeos = memoria.setdefault("sondeos", {})
    clave = str(ventana)
    if clave not in sondeos:
        dicho = _esc_json_del_ayudante(await ayuda("sondeo", {"ventana": ventana}, 20.0))
        sondeos[clave] = ({"chromium": bool(dicho.get("chromium")), "campos": int(dicho.get("campos") or 0),
                           "botones": int(dicho.get("botones") or 0)}
                          if dicho.get("ok") and "campos" in dicho else {})
        while len(sondeos) > 60:
            sondeos.pop(next(iter(sondeos)))
    return sondeos[clave]


async def _esc_caja(correr, ref: str):
    """Dónde está en pantalla el elemento de esa ref (`{x, y, w, h}`), o None."""
    sobre, fallo = _esc_sobre(await correr(["get", ref, "--property", "bounds"], None, 30.0))
    caja = ((sobre or {}).get("data") or {}).get("value") if (not fallo and sobre.get("ok")) else None
    if not isinstance(caja, dict) or caja.get("width") in (None, 0):
        return None
    return {"x": caja.get("x"), "y": caja.get("y"), "w": caja.get("width"), "h": caja.get("height")}


async def _esc_por_mensaje(correr, ayuda, memoria, accion: str, ref: str, ventana: int, texto=None,
                           extra: dict = None) -> dict:
    """Escribe o pulsa el elemento por mensaje de Windows. Devuelve `{}` si no se intentó o no tiene
    ventana propia, y lo recuerda para no reintentar en esa ventana. `extra` se añade a la carga.
    """
    sin = memoria.setdefault("sin_mensajes", []) if isinstance(memoria, dict) else []
    if not ventana or f"{accion}:{ventana}" in sin:
        return {}
    sonda = await _esc_sondeo(ayuda, memoria, ventana)
    if sonda and not sonda.get("campos" if accion == "texto" else "botones"):
        return {}                    # ahí no hay controles con ventana propia: ni se intenta
    carga = dict(extra or {}, ventana=ventana)
    if accion == "texto":
        carga["texto"] = str(texto or "")
        if not escritorio_orden_del_ayudante(accion, dict(carga, x=0, y=0, w=0, h=0)):
            return {}
    caja = await _esc_caja(correr, ref)
    if not caja:
        return {}
    res = await ayuda(accion, dict(carga, **caja), 30.0)
    if isinstance(res, dict) and res.get("por_el_camino"):
        # Si la orden se perdió por el túnel, pudo ejecutarse allí.
        # No se devuelve como `{}`: quien llama la relanzaría y un «Enviar» se pulsaría dos veces.
        return {"ok": False, "motivo": "por_el_camino", "error": str(res.get("error") or "")}
    dicho = _esc_json_del_ayudante(res)
    if dicho.get("motivo") in ("sin_campo_propio", "sin_boton_propio"):
        sin.append(f"{accion}:{ventana}")
    return dicho


async def _esc_con_lectura(correr, ayuda, memoria, texto: str) -> str:
    """Añade la ventana ya leída al resultado de abrir un programa; si no se pudo leer, el texto
    vuelve tal cual y dice cómo leerla.
    """
    hallada = re.search(r"\n  (w-\d+) · ", str(texto or ""))
    if not str(texto or "").startswith("[SUCCESS]") or not hallada:
        return texto
    if isinstance(memoria, dict) and memoria.get("sin_lectura"):
        return texto  # El agente de escritorio lee la ventana por su cuenta.
    ventana = hallada.group(1)
    argv = ["snapshot", "--window-id", ventana, "-i", "--compact"]
    try:
        sonda = await _esc_sondeo(ayuda, memoria, _esc_hwnd(ventana))
        if sonda.get("chromium"):
            argv += ["--timeout-ms", "20000"]
        sobre, fallo = _esc_sobre(await correr(argv, None, _esc_plazo(argv)))
    except Exception:
        return texto
    datos = sobre.get("data") if (not fallo and sobre.get("ok") and isinstance(sobre.get("data"), dict)) else {}
    if not isinstance(datos.get("tree"), dict):
        return texto
    lineas = escritorio_formatear("snapshot", sobre, memoria, argv)[len("[SUCCESS] "):].split("\n")
    if len(lineas) > 70:
        lineas = lineas[:70] + [f"… (hay más: `snapshot --window-id {ventana} -i --compact`, o `find` para ir directo)"]
    aviso = ("\n(Su interfaz tarda hasta 20 s en salir tras abrirse: si ves pocas refs, vuelve a leer.)"
             if sonda.get("chromium") else "")
    return (re.sub(r"\n👉 Léela con[^\n]*", "", texto) + "\nYa leída (no hace falta pedir su `snapshot`):\n"
            + "\n".join(lineas) + aviso)


def _esc_puede_que_se_hiciera(que: str) -> str:
    """Una orden por mensaje perdida por el túnel pudo hacerse allí igualmente: no se relanza por
    otro camino y conviene mirar antes de repetirla.
    """
    return (f"[ERROR] {que} → la orden no llegó a su PC o su respuesta no volvió: puede que se hiciera. No se repitió por "
            f"otro camino, para no hacerlo dos veces: mira la ventana (léela otra vez) antes de repetir nada.")


async def _esc_sin_foco(correr, ayuda, memoria, sub: str, argv: list, objetivo: int, texto) -> str:
    """Ejecuta por mensaje de Windows lo que se pueda, sin poner ventanas delante. Devuelve el
    resultado redactado, o "" si la orden sigue el camino normal, con el vigía.
    """
    ref = next((a for a in argv if a.startswith("@")), "")
    app, titulo, rol, nombre = _esc_de_ref(ref, memoria)
    sobre_que = (f" sobre {rol} «{nombre}»" if nombre else (f" sobre {rol}" if rol else "")) + (
        f" ({titulo or app})" if (titulo or app) else "")
    if sub in ("set-value", "clear") and ref:
        indice, _ = _esc_sub(argv)
        sueltos = [a for a in _esc_posicionales(argv, indice) if not a.startswith("@")]
        valor = "" if sub == "clear" else (texto if texto is not None else (sueltos[0] if sueltos else None))
        if valor is None:
            return ""
        dicho = await _esc_por_mensaje(correr, ayuda, memoria, "texto", ref, objetivo, valor)
        if dicho.get("motivo") == "contrasena":
            return "[ERROR] Ese campo es de contraseña: no se escribe desde Atlas. Dile al usuario que la ponga él."
        if dicho.get("motivo") == "por_el_camino":
            return _esc_puede_que_se_hiciera(sub + sobre_que)
        if not dicho.get("ok"):
            return ""
        nota = _esc_nota_del_foco(dicho.get("foco"))
        if not dicho.get("igual"):
            return (f"[SUCCESS] {sub}{sobre_que} → enviado sin tocar su foco, pero el campo quedó con otro texto "
                    f"({dicho.get('letras')} caracteres): léelo con `get {ref} --property value` antes de seguir."
                    + nota)
        return (f"[SUCCESS] {sub}{sobre_que} → hecho y comprobado, sin tocar el foco del usuario (mensaje directo "
                f"al campo)." + nota)
    if sub == "click" and ref and rol == "button":
        dicho = await _esc_por_mensaje(correr, ayuda, memoria, "pulsar", ref, objetivo)
        if dicho.get("motivo") == "por_el_camino":
            return _esc_puede_que_se_hiciera("click" + sobre_que)
        if not dicho.get("ok"):
            return ""
        return (f"[SUCCESS] click{sobre_que} → pulsado sin tocar el foco del usuario (mensaje directo al botón). No "
                f"se sabe qué hizo: vuelve a leer"
                + ("" if dicho.get("sigue") else " (su ventana ya no está: mira `list-windows`)") + "."
                + _esc_nota_del_foco(dicho.get("foco")))
    if sub == "restore" and objetivo and _esc_valor(argv, "--window-id"):
        dicho = _esc_json_del_ayudante(await ayuda("mostrar", {"ventana": objetivo}, 30.0))
        if not dicho.get("ok") or not dicho.get("estaba_minimizada"):
            return ""  # No estaba minimizada; lo decide agent-desktop.
        return ("[SUCCESS] restore → la ventana ya no está minimizada (queda detrás de la del usuario, sin ponerse "
                "delante): ya se puede leer." + _esc_nota_del_foco(dicho.get("foco")))
    return ""


async def _esc_elegir_en_menu(correr, ayuda, memoria, argv: list, objetivo: int) -> str:
    """`menu @ref-del-menú "Opción"`: abre el menú y pulsa la opción en una sola orden, porque el
    menú solo se mantiene con su ventana delante. El foco lo devuelve quien llama (`soltar`).
    """
    indice, _ = _esc_sub(argv)
    sueltos = _esc_posicionales(argv, indice)
    ref = next((a for a in sueltos if a.startswith("@")), "")
    opcion = next((a for a in sueltos if not a.startswith("@")), "")
    if ayuda is None:
        return ("[ERROR] En esta máquina no puedo sostener un menú abierto en una sola orden. Hazlo en dos: "
                f"`--headed expand {ref}`, y `click` en la opción de la ventana que aparezca.")

    def con_ref(sobre_, fallo_):
        datos = sobre_.get("data") if (not fallo_ and sobre_.get("ok") and isinstance(sobre_.get("data"), dict)) else {}
        return [m for m in datos.get("matches") or [] if isinstance(m, dict) and m.get("ref_id")]

    # Dos intentos: si el usuario hace clic o teclea justo entonces, el menú se cierra antes
    # de pulsar. No significa que la opción no exista.
    for _intento in range(2):
        res = await _esc_orden_vigilada(correr, ayuda, ["expand", ref], None, 45.0, objetivo, prestar=True,
                                        retener=True)
        _esc_apuntar_aviso(memoria, res)  # «Ahora no» sale como fallo legible, sin segundo intento.
        suyo = int(((res.get("foco") or {}).get("suyo")) or 0) if isinstance(res, dict) else 0
        if suyo and isinstance(memoria, dict):
            memoria.setdefault("foco_prestado", suyo)
        sobre, fallo = _esc_sobre(res)
        if fallo or not sobre.get("ok"):
            return fallo or escritorio_formatear("expand", sobre, memoria, ["expand", ref])
        superficies = (sobre.get("data") or {}).get("surfaces") if isinstance(sobre.get("data"), dict) else []
        emergentes = [str(s.get("id")) for s in superficies or [] if isinstance(s, dict) and s.get("type") == "window"
                      and _esc_hwnd(s.get("id")) and _esc_hwnd(s.get("id")) != objetivo]
        if not emergentes:
            continue
        candidatos = con_ref(*_esc_sobre(await correr(
            ["find", "--window-id", emergentes[0], "--name", opcion, "--exact"], None, 45.0)))
        if len(candidatos) != 1:
            todas = con_ref(*_esc_sobre(await correr(
                ["find", "--window-id", emergentes[0], "--role", "menuitem"], None, 45.0)))
            nombres = [str(m.get("name")) for m in todas if m.get("name")]
            if not nombres:
                continue  # El menú ya no estaba abierto.
            return (f"[ERROR] En ese menú no hay UNA opción que se llame exactamente «{opcion}»: las que hay son "
                    + "; ".join(nombres[:25]) + ". Repite `menu` con el nombre tal cual.")
        pulsado, fallo = _esc_sobre(await _esc_orden_vigilada(
            correr, ayuda, ["click", str(candidatos[0]["ref_id"])], None, 45.0, _esc_hwnd(emergentes[0])))
        if fallo or not pulsado.get("ok"):
            return fallo or escritorio_formatear("click", pulsado, memoria, ["click", str(candidatos[0]["ref_id"])])
        return (f"[SUCCESS] menu → abierto el menú y pulsada «{opcion}». No se sabe qué hizo: mira `list-windows` (un "
                f"diálogo sale ahí como ventana) y lee antes de seguir.")
    return (f"[ERROR] El menú de {ref} se cerró antes de poder pulsar «{opcion}» (dos intentos). Pasa cuando el "
            f"usuario hace clic o teclea justo en ese momento, o si esa ref no es un menú: vuelve a leer la ventana "
            f"y, si lo es, repite `menu` cuando no esté usando el ratón.")


async def _esc_cerrar_ventana(ayuda, argv: list, objetivo: int) -> str:
    """`close-window --window-id w-…`: cierra ESA ventana (no el programa entero), sin ponerla delante."""
    cual = _esc_valor(argv, "--window-id")
    if ayuda is None:
        return ("[ERROR] En esta máquina no puedo cerrar una ventana suelta. Pulsa su botón de cerrar (búscalo con "
                "`find --window-id … --role button --name \"Cerrar\"`) o cierra el programa entero con `close-app`.")
    dicho = _esc_json_del_ayudante(await ayuda("cerrar", {"ventana": objetivo}, 30.0))
    if not dicho.get("ok"):
        return f"[ERROR] No hay una ventana {cual}: mira `list-windows`."
    nota = _esc_nota_del_foco(dicho.get("foco"))
    if dicho.get("cerrada"):
        return f"[SUCCESS] Ventana {cual} cerrada (solo esa: el resto del programa sigue)." + nota
    return (f"[SUCCESS] Se le pidió cerrarse a {cual} y sigue abierta: lo normal es que pregunte si guardar. Mira "
            f"`list-windows` y lee su diálogo; qué contestar lo decide el usuario si no lo dijo." + nota)


# Rutas de los ayudantes de esta máquina; "" si no se pudo dejar compilado.
_ESC_AYUDANTE_LOCAL = {"huella": "", "ruta": ""}
_ESC_OFICINA_LOCAL = {"huella": "", "ruta": ""}
_ESC_EN_WINDOWS = os.name == "nt"


async def _esc_ayudante_local(cual: str = "ayudante") -> str:
    """Deja el ayudante `cual` compilado en esta máquina (solo Windows) y devuelve su ruta. Va por
    la entrada de PowerShell; si no sale, por el guion de una línea
    (`escritorio_instalar_ayudante`), mientras quepa.
    """
    if not _ESC_EN_WINDOWS:
        return ""
    recordado = _ESC_OFICINA_LOCAL if cual == "oficina" else _ESC_AYUDANTE_LOCAL
    huella = escritorio_huella_del_ayudante(cual)
    if recordado["huella"] == huella:
        return recordado["ruta"]
    import subprocess

    async def powershell(argumentos, entrada, plazo):
        try:
            proceso = await asyncio.create_subprocess_exec(
                "powershell.exe", *argumentos, stdin=subprocess.PIPE if entrada is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            return "", f"no se pudo lanzar PowerShell ({e})"
        try:
            salida, errores = await asyncio.wait_for(proceso.communicate(entrada), timeout=plazo)
        except asyncio.TimeoutError:
            try:
                proceso.kill()
            except Exception:
                pass
            return "", f"no terminó en {int(plazo)} s"
        except Exception as e:
            return "", str(e)
        return salida.decode("utf-8", "replace"), errores.decode("utf-8", "replace")

    async def por_la_entrada(argumentos, entrada):
        return await powershell(argumentos, entrada.encode("ascii") + b"\n", 120.0)

    async def por_la_linea(guion):
        return await powershell(["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", guion],
                                None, 90.0)

    try:
        ruta, motivo = await escritorio_instalar_ayudante(cual, por_la_entrada, por_la_linea)
    except Exception as e:
        ruta, motivo = "", f"no se pudo compilar: {e}"
    if ruta:
        recordado.pop("por_que_no", None)
    else:
        recordado["por_que_no"] = motivo
        # Avisa en el log, una vez por versión, de por qué no se pudo preparar el ayudante.
        # Sin él el escritorio no puede actuar.
        logger.warning(f"[Escritorio] En esta máquina no se pudo preparar {escritorio_nombre_del_ayudante(cual)}: "
                       f"{motivo}")
    recordado.update({"huella": huella, "ruta": ruta})
    return ruta


def _esc_ayuda_local(binario: str):
    """El `ayuda(accion, carga, plazo)` de esta máquina."""
    async def ayuda(accion, carga, plazo):
        cual = escritorio_cual_ayudante(accion)
        ruta = await _esc_ayudante_local(cual)
        if not ruta or (accion == "orden" and not binario):
            return {"ok": False, "no_hay": True,
                    "error": (_ESC_OFICINA_LOCAL if cual == "oficina" else _ESC_AYUDANTE_LOCAL).get("por_que_no", "")}
        orden, entrada = escritorio_entrada_del_ayudante(
            accion, dict(carga, exe=binario) if accion == "orden" else carga)
        import subprocess
        try:
            proceso = await asyncio.create_subprocess_exec(
                ruta, *orden, stdin=subprocess.PIPE if entrada else subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            (_ESC_OFICINA_LOCAL if cual == "oficina" else _ESC_AYUDANTE_LOCAL).update({"huella": "", "ruta": ""})
            return {"ok": False, "no_hay": True}
        try:
            salida, errores = await asyncio.wait_for(
                proceso.communicate(entrada.encode("ascii") if entrada else None), timeout=plazo)
        except asyncio.TimeoutError:
            try:
                proceso.kill()
            except Exception:
                pass
            return {"ok": False, "error": f"la orden no contestó en {int(plazo)} s", "timed_out": True}
        return {"ok": True, "output": salida.decode("utf-8", "replace"), "stderr": errores.decode("utf-8", "replace"),
                "exit_code": proceso.returncode}
    return ayuda


async def escritorio_ejecutar(ctx, correr, capturar, donde: str, menu=None,
                              ayuda=None) -> str:
    """Ejecuta. `correr(argv, texto, plazo)` da `{ok, output, stderr, exit_code}` o `{ok: False,
    error}`; `capturar(argv, nombre)` da `(ruta_local, sobre, error)`; `menu(nombre, amplio)`
    abre del Inicio.
    """
    orch = ctx.orch
    memoria = _esc_memoria(orch)
    memoria.pop("cuenta", None)  # Lo medido en la orden anterior ya no vale.
    memoria.pop("aviso_fisico", None)
    memoria.pop("aviso_ms", None)
    memoria.pop("aviso_devuelto", None)
    # Retención de la ventana que se pone delante sola al pulsar. Vale solo para esta orden; se
    # recoge siempre, se use o no.
    al_pulsar = memoria.pop("retener_delante", None)
    memoria.pop("retener_sin_respuesta", None)  # Si se perdió su respuesta: ver `lanzar`.
    # Tanda de botones en un viaje (`Escritorio.pulsar_botones`): solo con el vigía.
    # Se recoge siempre; lo hecho vuelve en `lote_hecho`.
    lote = memoria.pop("lote", None)
    memoria.pop("lote_hecho", None)
    argv, juicio = escritorio_juzgar(ctx.arg("orden") or ctx.arg("command") or ctx.arg("comando"), memoria)
    if juicio["error"]:
        return juicio["error"]
    sub = juicio["sub"]

    texto = ctx.arg("texto")
    if texto is not None and sub not in _ESC_CON_TEXTO:
        if str(texto).strip():
            return (f"[ERROR] `texto` solo acompaña a set-value, type y clipboard-set; `{sub}` no lleva texto. "
                    f"Quítalo o cambia la orden.")
        texto = None
    if texto is not None and len(str(texto)) > _ESC_MAX_TEXTO:
        return (f"[ERROR] El texto pasa de {_ESC_MAX_TEXTO} caracteres: escríbelo por partes, o deja el contenido "
                f"en un fichero y ábrelo con el programa.")

    aviso = ""  # Aviso para el resultado: ventana asomada o falta el vigía.
    # El foco es del usuario. Con el ayudante en la máquina, lo posible se hace por mensaje;
    # lo demás se lanza con un vigía que se lo devuelve.
    objetivo = _esc_objetivo(argv, juicio, memoria)
    memoria.pop("ayudante_por_el_camino", None)
    memoria.pop("ayudante_cortado", None)
    vigia = ayuda if ((sub not in _ESC_NO_ROBAN or objetivo)
                      and await _esc_hay_ayudante(ayuda, memoria)) else None
    perdida = memoria.pop("ayudante_por_el_camino", "")
    if vigia is None and perdida:
        # Sin vigía por un corte no se lanza la orden, porque no se sabe quién devuelve el foco. Un
        # `timed_out` sin `por_el_camino` no contestó a tiempo.
        que = ("Se cortó la conexión con la PC" if memoria.pop("ayudante_cortado", True)
               else "El ayudante de la PC no contestó a tiempo")
        return (f"[ERROR] {que} al preparar esta orden ({perdida}): NO se lanzó, para no "
                f"actuar sin el vigía que le devuelve el foco al usuario. Nada cambió por ella: repítela (si vuelve a "
                f"pasar, WAIT unos segundos antes).")
    sonda = await _esc_sondeo(vigia, memoria, objetivo)
    chromium = bool(sonda.get("chromium"))
    # Retención solo para lo que pone delante la misma ventana, con vigía y fuera de Chromium. No
    # con `foco` sin `asoma`, que ya la pone con el teclado.
    if not (isinstance(al_pulsar, dict) and vigia is not None and not chromium and sub in _ESC_ACTIVAN and objetivo
            and _esc_hwnd(al_pulsar.get("ventana")) == int(objetivo)
            and not (juicio.get("foco") and not juicio.get("asoma"))):
        al_pulsar = None
    # La tanda solo vale para `click` con vigía y fuera de Chromium; si no, la orden va sola.
    # `lote_hecho` lo indica, para no dar por pulsadas las demás.
    if not (isinstance(lote, list) and lote and vigia is not None and not chromium and sub == "click"
            and all(isinstance(x, list) and x[:1] == ["click"] for x in lote)):
        lote = None
    # Un clic en botón con `botones` del sondeo va por mensaje (`_esc_sin_foco`). En una tanda la
    # orden va sola; `lote_hecho` vacío: solo va la primera.
    if (lote and sonda.get("botones") and f"pulsar:{objetivo}" not in (memoria.get("sin_mensajes") or [])
            and _esc_de_ref(next((a for a in argv if str(a).startswith("@")), ""), memoria)[2] == "button"):
        lote = None
    lote_pendiente = [lote]
    if chromium:
        # Programa Chromium: no muestra su interfaz tapado, así que se asoma encima sin darle el
        # teclado. Por eso la lectura tiene plazo largo.
        asomo = _esc_json_del_ayudante(await vigia("asomar", {"ventana": objetivo}, 20.0))
        if asomo.get("estaba_tapada") and str(objetivo) not in memoria.setdefault("asomadas", []):
            memoria["asomadas"].append(str(objetivo))
            # Con algo a pantalla completa no se pone encima (`no_asomada`), y no se dice que sí.
            aviso += ("\n  (esa ventana está tapada y él tiene algo a pantalla completa: no se la he puesto encima, y un "
                      "programa de este tipo no enseña nada tapado. Si ves pocas refs, sigue por otro camino o déjalo "
                      "pendiente en el DONE.)" if asomo.get("no_asomada") else
                      "\n  (esa ventana estaba tapada y un programa de este tipo no enseña nada así: la he "
                      "puesto encima SIN darle el teclado. Si acaba de abrirse, su interfaz tarda hasta 20 s "
                      "en salir: si ves pocas refs, espera y vuelve a leer.)")
        if sub in ("snapshot", "find") and not _esc_valor(argv, "--timeout-ms"):
            argv = list(argv) + ["--timeout-ms", "20000"]

    async def soltar(resultado: str) -> str:
        """Tras una acción, el foco que se pidió prestado vuelve a la ventana del usuario."""
        prestado = memoria.pop("foco_prestado", 0) if isinstance(memoria, dict) else 0
        if prestado and vigia is not None:
            try:
                await vigia("devolver", {"ventana": int(prestado)}, 20.0)
                resultado += "\n  (el foco que se le pidió prestado ya está otra vez en su ventana)"
            except Exception:
                pass
        return resultado

    if ayuda is not None and vigia is None and sub not in _ESC_NO_ROBAN and not memoria.get("sin_vigia_avisado"):
        # Sin el ayudante nadie devuelve el foco al usuario: el aviso se da una vez, en el
        # resultado, con el motivo si se conoce.
        memoria["sin_vigia_avisado"] = True
        motivo = " ".join(str(memoria.get("por_que_no_ayudante") or "").split())
        aviso += ("\n\n⚠️ En esta máquina no pude preparar el vigía del foco"
                  + (f" (motivo: {motivo[:200]})" if motivo else "")
                  + ": lo que hagas puede poner esa ventana DELANTE de la que el usuario está usando. Actúa lo justo "
                    "y díselo.")
    if sub == "close-window":
        return await soltar(await _esc_cerrar_ventana(vigia, argv, objetivo)) + aviso
    if sub == "menu":
        return await soltar(await _esc_elegir_en_menu(correr, vigia, memoria, argv, objetivo)) + aviso

    if sub == "screenshot":
        # El único argumento propio de la captura es un nombre de fichero, no una ruta: la carpeta
        # la decide quien captura.
        indice, _ = _esc_sub(argv)
        propios = _esc_posicionales(argv, indice)
        pedido = propios[0] if propios else ""
        nombre = pedido if re.fullmatch(r"[\w\-. ]{1,80}\.png", pedido, flags=re.IGNORECASE) else ""
        if pedido and not nombre:
            return ("[ERROR] A `screenshot` solo se le puede dar un NOMBRE de fichero acabado en .png (sin carpetas): "
                    "se guarda en tu carpeta de trabajo. Sin nombre, la captura solo se te enseña a ti.")
        sobrantes = set(propios)
        ruta, sobre, fallo = await capturar(
            argv[:indice + 1] + [a for a in argv[indice + 1:] if a not in sobrantes], nombre)
        if fallo:
            return fallo + aviso
        if not ruta:
            return escritorio_formatear(sub, sobre, memoria, argv) + aviso
        guardada = (f" Quedó guardada como `{nombre}` en tu carpeta de trabajo: para mandársela al usuario, nómbrala "
                    f"en el `entregable` de `done`, y en el `summary` di QUÉ SE VE en ella (qué programa y qué "
                    f"ventana): Atlas no la ha visto y se lo contará al usuario con tus palabras." if nombre else "")
        datos = (sobre or {}).get("data") if isinstance(sobre, dict) else {}
        medida = f"{datos.get('width')}x{datos.get('height')} px" if isinstance(datos, dict) and datos.get("width") else ""
        de_que = _esc_valor(argv, "--app") or _esc_valor(argv, "--window-id") or "la pantalla"
        ve = getattr(orch, "_modelo_del_agente_ve", None)
        if callable(ve) and not ve():
            return (f"[SUCCESS] Captura de {de_que} tomada ({medida}), pero tu modelo no mira imágenes: lee la "
                    f"ventana con `snapshot`.{guardada}" + aviso)
        try:
            orch._captura_para_el_modelo = {
                "ruta": ruta, "nombre": f"escritorio: {de_que}", "url": "",
                "texto": ("Es lo que hay AHORA en su pantalla. Sirve para VER lo que el árbol de accesibilidad no "
                          "dice (colores, gráficos, disposición, un aviso dibujado). Para actuar siguen valiendo "
                          "las refs de `snapshot` y `find`, no las coordenadas.\nESCRIBE EN TU RESPUESTA, en una "
                          "línea, qué ves: la imagen se retira más adelante y de ella solo queda tu frase."),
            }
        except Exception:
            pass
        return (f"[SUCCESS] 📸 Captura de {de_que} ({medida}): la tienes delante en el turno siguiente. Es para "
                f"mirar; para actuar, las refs de `snapshot`.{guardada}" + aviso)

    # Sin argumentos ni ruta, `launch` abre el programa instalado
    # por su nombre del menú Inicio.
    por_nombre = ""
    if sub == "launch" and menu is not None:
        indice, _ = _esc_sub(argv)
        programa, argumentos = _esc_lanzado(argv[indice + 1:])
        if (programa and not argumentos and not re.search(r"[\\/:]", programa)
                and not ({"--cwd", "--no-attach"} & set(argv))):
            por_nombre = programa
            cuenta = {}
            abierto = await _esc_abrir_del_menu(por_nombre, correr, menu, amplio=False, ayuda=vigia,
                                                cuenta=cuenta)
            if abierto:
                return (await _esc_con_lectura(correr, vigia, memoria, abierto)
                        + _esc_nota_del_foco(cuenta) + aviso)

    escrito = texto if sub in _ESC_CON_TEXTO else None
    if vigia is not None and not juicio.get("foco") and not lote:
        directo = await _esc_sin_foco(correr, vigia, memoria, sub, argv, objetivo, escrito)
        if directo:
            return await soltar(directo) + aviso

    async def lanzar(orden):
        # `focus-window` no lleva vigía: lo pide el usuario.
        # En Chromium, hasta leer puede poner la ventana delante: ahí todo va vigilado.
        if vigia is None or sub == "focus-window" or (sub in _ESC_NO_ROBAN and not chromium):
            return await correr(orden, escrito, _esc_plazo(orden))
        # La tanda se pulsa solo en el primer intento: un reintento no vuelve a pulsar lo ya
        # pulsado.
        tanda, lote_pendiente[0] = lote_pendiente[0], None
        plazo = min(300.0, _esc_plazo(orden) + 10.0 * (len(tanda) - 1)) if tanda else _esc_plazo(orden)
        if al_pulsar:
            # Con `prestar` o `seguir` la ventana se retiene delante. Con `quedarse` no se pone
            # delante; solo no se le devuelve el foco si el usuario no está.
            delante = bool(al_pulsar.get("prestar") or al_pulsar.get("seguir"))
            hecho = await _esc_orden_vigilada(correr, vigia, orden, escrito, plazo, objetivo,
                                              prestar=delante, retener=delante, cola=450,
                                              quedarse=bool(al_pulsar.get("quedarse")),
                                              seguir=bool(al_pulsar.get("seguir")),
                                              presente_ms=int(al_pulsar.get("presente_ms") or 45000), lote=tanda)
            if isinstance(hecho, dict) and not hecho.get("ok") and (hecho.get("por_el_camino") or hecho.get("timed_out")):
                # Si se pierde la respuesta, la ventana pudo quedar delante a propósito. Se anota
                # en `retener_sin_respuesta`, o la ventana del usuario no volvería.
                memoria["retener_sin_respuesta"] = True
            return hecho
        return await _esc_orden_vigilada(correr, vigia, orden, escrito, plazo, objetivo,
                                         prestar=bool(juicio.get("foco")) and not juicio.get("asoma"),
                                         todo=(sub == "launch"),
                                         cola=2500 if sub == "launch" else (150 if sub in _ESC_NO_ROBAN else 450),
                                         retener=(bool(juicio.get("foco")) and not juicio.get("asoma")
                                                  and sub in _ESC_RETIENEN), lote=tanda)

    medida = True  # La respuesta válida es de la orden que midió el ayudante.
    res = await lanzar(argv)
    if lote:
        # Resultado de la tanda (`ATLAS_LOTE`); vacío si no fue en tanda, y entonces solo se lanzó
        # la primera.
        hecho_del_lote = (res.get("lote") if isinstance(res, dict) else None) or {}
        if (not hecho_del_lote and isinstance(res, dict) and res.get("con_lote") and not res.get("ok")
                and (res.get("por_el_camino") or res.get("timed_out"))):
            # Si se pierde la respuesta de la tanda, no se sabe cuántos botones se pulsaron. Se
            # marca `sin_respuesta`, y `pulsar_botones` no da cifras.
            hecho_del_lote = {"sin_respuesta": True}
        memoria["lote_hecho"] = hecho_del_lote
    # Si no dejó actuar, `_esc_sobre` devuelve un fallo legible, sin relanzar la orden.
    _esc_apuntar_aviso(memoria, res)
    if res.get("no_instalado"):
        return _esc_no_instalado(donde)
    sobre, fallo = _esc_sobre(res)
    if fallo:
        return fallo + aviso
    error = sobre.get("error") if isinstance(sobre.get("error"), dict) else {}
    if por_nombre and not sobre.get("ok") and error.get("code") == "APP_NOT_FOUND":
        # Windows no tiene ejecutable con ese nombre: se admite una coincidencia parcial en el menú
        # («calc» → Calculadora).
        cuenta = {}
        abierto = await _esc_abrir_del_menu(por_nombre, correr, menu, amplio=True, ayuda=vigia, cuenta=cuenta)
        if abierto:
            return await _esc_con_lectura(correr, vigia, memoria, abierto) + _esc_nota_del_foco(cuenta) + aviso
    if sub in ("snapshot", "find") and not _esc_valor(argv, "--timeout-ms"):
        # Si la lectura sale a medias o agota el plazo (programas lentos como Chromium u Office),
        # se repite una vez con más plazo antes de devolverla al modelo.
        datos = sobre.get("data") if isinstance(sobre.get("data"), dict) else {}
        a_medias = bool(sobre.get("ok")) and (datos.get("complete") is False or bool(datos.get("identity_unproven")))
        agotado = not sobre.get("ok") and error.get("code") == "TIMEOUT"
        if a_medias or agotado:
            otro, fallo_otro = _esc_sobre(await correr(list(argv) + ["--timeout-ms", "20000"], None, 60.0))
            if not fallo_otro and (otro.get("ok") or not sobre.get("ok")):
                sobre, medida = otro, False
    if sub == "find" and sobre.get("ok"):
        await _esc_aprender_ventana(memoria, argv, correr)
    if (sub in _ESC_REPETIBLES and not sobre.get("ok") and error.get("code") == "TIMEOUT"
            and (error.get("disposition") or {}).get("retry") == "safe" and not _esc_valor(argv, "--timeout-ms")
            and not _esc_no_se_deja_pulsar(error) and not lote):
        # Repite una vez solo si agent-desktop no llegó a enviar nada. Nunca en una tanda
        # (repetiría el primer botón) ni si el elemento no se deja pulsar.
        primera = res.get("foco") if isinstance(res, dict) and isinstance(res.get("foco"), dict) else {}
        if al_pulsar and primera.get("retenido"):
            al_pulsar = {"ventana": al_pulsar.get("ventana"), "presente_ms": al_pulsar.get("presente_ms"), "seguir": True}
        otra = await lanzar(list(argv) + ["--timeout-ms", "20000"])
        _esc_apuntar_aviso(memoria, otra)
        otro, fallo_otro = _esc_sobre(otra)
        if not fallo_otro:
            res, sobre = otra, otro
            if primera.get("retenido") and isinstance(res.get("foco"), dict):
                res["foco"] = dict(res["foco"], suyo=primera.get("suyo"), avisado=bool(
                    primera.get("avisado") or res["foco"].get("avisado")))
    if (sub in ("set-value", "clear") and not sobre.get("ok") and error.get("code") == "ACTION_FAILED"
            and (error.get("details") or {}).get("kind") == "post_action_verification"):
        # En Chromium el valor puede quedar aunque agent-desktop dé fallo antes de reflejarse: por
        # eso se relee. Si es lo pedido, la acción está hecha.
        ref = next((a for a in argv if a.startswith("@")), "")
        pedido = "" if sub == "clear" else escrito
        if ref and pedido is not None:
            relectura = ["get", ref, "--property", "value"]
            leido, fallo_l = _esc_sobre(
                await _esc_orden_vigilada(correr, vigia, relectura, None, 45.0, objetivo, cola=150)
                if (vigia is not None and chromium) else await correr(relectura, None, 45.0))
            valor = ((leido or {}).get("data") or {}).get("value") if (not fallo_l and leido.get("ok")) else None
            if valor is not None and str(valor).replace("\r", "") == str(pedido).replace("\r", ""):
                sobre = {"ok": True, "command": sub, "data": {
                    "action": sub, "disposition": {"delivery": "delivered_verified"}, "post_state": {"value": valor}}}
    cuenta = res.get("foco") if isinstance(res, dict) and isinstance(res.get("foco"), dict) else {}
    # Lo que midió el ayudante al lanzar la orden: posición de la ventana, si se movió y cuántas
    # páginas tiene. Lo usa `Escritorio._anclar`.
    memoria["cuenta"] = cuenta if medida else {}
    dicho = escritorio_formatear(sub, sobre, memoria, argv)
    if sub == "launch" and sobre.get("ok"):
        dicho = await _esc_con_lectura(correr, vigia, memoria, dicho)
    if cuenta.get("robos") and objetivo and isinstance(memoria, dict):
        # Guarda los programas que se ponen delante al manejarlos: desde entonces, actuar en ellos
        # se pregunta antes.
        vistas = memoria.setdefault("se_ponen_delante", [])
        if str(objetivo) not in vistas:
            vistas.append(str(objetivo))
    if (vigia is not None and juicio.get("foco") and not juicio.get("asoma") and sub in _ESC_RETIENEN
            and cuenta.get("suyo")):
        # Con permiso del usuario la ventana queda delante, para no cerrar lo que abra (un menú).
        # El foco vuelve al terminar la acción siguiente.
        if cuenta.get("delante") != cuenta.get("suyo"):
            memoria["foco_prestado"] = int(cuenta["suyo"])
            return (dicho + "\n  (con su permiso, esa ventana queda DELANTE hasta tu siguiente acción: lee lo que "
                    "se abrió y actúa ya; al terminar esa acción el foco vuelve a él)" + aviso)
        return dicho + aviso
    if sub in _ESC_NO_ROBAN and int(cuenta.get("robos") or 0) > int(cuenta.get("devueltos") or 0):
        dicho += _esc_nota_del_foco(cuenta, sub)
    if sub not in _ESC_NO_ROBAN:
        prestado = isinstance(memoria, dict) and bool(memoria.get("foco_prestado"))
        # Si la ventana quedó delante a propósito (`retenido`), no es un fallo al devolver el foco;
        # lo informa el escritorio.
        retenida = bool(al_pulsar) and bool(cuenta.get("retenido"))
        dicho = await soltar(dicho + ("" if (prestado or retenida) else _esc_nota_del_foco(cuenta, sub)))
    return dicho + aviso
