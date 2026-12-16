"""Enrutado de las herramientas del Agente OS a la PC del usuario.

Si la PC cae en plena misión remota, la herramienta falla, sin pasar al VPS.
"""

from __future__ import annotations

import asyncio
import json
import os
import posixpath
import re
import sys
import tempfile
import time
import warnings
from typing import Any, Dict, List, Optional

from rich.console import Console
from rich.markup import escape

# Las comillas de los scripts de la PC están en core/canal_archivos.py. Aquí se
# reexportan con el nombre que usa el banco: `remote_dispatch._ps_quote`.
from core.canal_archivos import _ps_quote, _sh_quote, dejar_por_el_tunel
from os_agent.session import cola_de_lectura_parcial
from os_agent.tool_registry import (
    ToolContext,
    ToolResult,
    _anotar_resultado_de_comando,
    _aplicar_ediciones,
    _aplicar_parche,
    _armar_lote_de_escritura,
    _deshacer_registro_mcp,
    _edits_de,
    _numero,
    _record,
    _texto_de_contenido,
    extraer_timeout_de_bash,
    translate_for_shell,
)
from os_agent.validator import revisar_sintaxis

console = Console()

# Se ejecutan en la PC si la misión es remota; el resto sigue en el VPS.
# `generate_image` se genera en el VPS y se copia a la PC.
REMOTE_TOOLS = frozenset({
    "execute_command",
    "read_file",
    "write_file",
    "append_file",
    "edit_file_patch",
    "apply_patch",
    "list_directory",
    "grep",
    "glob",
    "create_workspace",
    "mcp_call",
    # Registrar un MCP: el registro se guarda en el servidor, pero la prueba de
    # arranque se hace en la PC, donde está instalado el MCP.
    "mcp_registrar_servidor",
    # Se genera en el VPS (claves de API, Pillow) y se copia a la PC en base64,
    # porque el PNG debe estar en la máquina donde se construye la página.
    "generate_image",
    # Renombrar y borrar, con las guardas del servidor.
    "move_file",
    "delete_file",
    # Valida y materializa en el servidor; el zip se expande en la PC.
    # Un .pbip o .csproj se abre donde está el programa, no en el servidor.
    "compile_json_to_project",
    # Las de documentos traen el fichero de la PC a un espejo del servidor; lo escrito vuelve a la
    # PC (`_documento_en_la_pc`).
    "abrir_documento",
    "editar_documento",
    "compile_html_to_pdf",
    "compile_json_to_docx",
    "compile_docx_to_pdf",
    "compile_json_to_xlsx",
    "compile_yaml_to_pptx",
})

_TIMEOUT_FILE_OP = 30.0
_TIMEOUT_MCP = 120.0

_SINONIMOS_PC = {"pc", "local", "windows", "mi_pc", "mipc", "mi-pc", "nodo", "sentinel", "maquina", "máquina", "computadora", "ordenador", "escritorio", "laptop", "portatil", "portátil"}
_SINONIMOS_VPS = {"vps", "cloud", "nube", "servidor", "server", "linux", "aqui", "aquí", "remoto_vps", "atlas"}


def normalizar_target(valor: Any) -> Optional[str]:
    """Normaliza el campo `target` de una delegación a "pc" | "vps" | None (auto)."""
    if valor is None:
        return None
    v = str(valor).strip().lower().replace(" ", "_")
    if not v:
        return None
    if v in _SINONIMOS_PC:
        return "pc"
    if v in _SINONIMOS_VPS:
        return "vps"
    return None


def _en_linea(nodo) -> bool:
    return bool(nodo and nodo.online and nodo.ws is not None and not nodo.esta_expirado)


def nodo_online() -> Optional[Any]:
    """La PC PRINCIPAL si está conectada y vigente; None en cualquier otro caso."""
    try:
        from core.node_manager import node_manager
        nodo = node_manager.obtener_nodo_activo()
    except Exception:
        return None
    return nodo if _en_linea(nodo) else None


def decidir_nodo_remoto(target: Optional[str], dispositivo: Any = None) -> Optional[Any]:
    """Devuelve el equipo donde corre la misión, o None (servidor).
    `dispositivo` manda sobre `target`; si ese equipo no está en línea, da None.
    Con `pc` sin PC en línea, quien llama aborta: no degrada al VPS.
    """
    if dispositivo is not None and dispositivo != "":
        try:
            from core.node_manager import node_manager, NodeSession
            if isinstance(dispositivo, NodeSession):
                nodo = node_manager._nodos.get(dispositivo.node_id)
            else:
                nodo = node_manager._nodos.get(str(dispositivo)) or \
                    node_manager.resolver_dispositivo(str(dispositivo)).get("nodo")
        except Exception:
            return None
        return nodo if _en_linea(nodo) else None
    if target == "pc":
        return nodo_online()
    return None


def _es_windows(nodo) -> bool:
    return "windows" in (getattr(nodo, "os_info", "") or "").lower()


def _es_absoluta(ruta: str) -> bool:
    r = (ruta or "").strip()
    return bool(r) and (r.startswith(("/", "\\")) or (len(r) > 1 and r[1] == ":"))


def _tiene_padre(ruta: str) -> bool:
    partes = re.split(r"[\\/]+", (ruta or "").strip())
    return any(p == ".." for p in partes)


def _subdir_remoto(orch) -> str:
    return (getattr(orch, "_remote_subdir", "") or "").strip().strip("/\\")


def _ruta_remota(orch, target: Optional[str]) -> str:
    """Ruta tal como se envía a la PC: las absolutas se respetan; las relativas cuelgan
    de la subcarpeta de proyecto, si existe, dentro del workspace del Sentinel.
    """
    t = (target or "").strip().replace("\\", "/")
    if not t or t in (".", "./"):
        return _subdir_remoto(orch) or "."
    if _es_absoluta(t):
        return (target or "").strip()
    # Las rutas como `.\\proj\\x.py` o `./x` se normalizan antes de compararlas con la
    # subcarpeta; si no, la subcarpeta se duplicaría (`proj/proj/x.py`).
    t = posixpath.normpath(t)
    if t in (".", ""):
        return _subdir_remoto(orch) or "."
    sub = _subdir_remoto(orch)
    if sub and not t.startswith(sub + "/") and t != sub:
        t = posixpath.join(sub, t)
    return t


def _bajo_el_workspace(nodo, rel: str, respaldo: str = "") -> str:
    """Cuelga `rel` del workspace del Sentinel, con el separador de esa PC.
    La cuenta la hace `core.node_manager.bajo_el_workspace`.
    """
    from core.node_manager import bajo_el_workspace
    return bajo_el_workspace(nodo, rel, respaldo)


def _ruta_visible(orch, nodo, target: str) -> str:
    """Ruta absoluta en la PC, solo para mensajes al usuario."""
    rel = _ruta_remota(orch, target)
    if _es_absoluta(rel):
        return rel
    return _bajo_el_workspace(nodo, rel, "~/.atlas/workspace")


def _caja_del_nodo(nodo, s: str) -> str:
    """`s` en minúsculas si la PC es Windows, que no distingue mayúsculas en rutas.

    Lo decide el sistema del nodo, no el de la máquina donde corre Atlas: desde Linux,
    `c:\\users` quedaría fuera de `C:\\Users`.
    """
    return s.lower() if _es_windows(nodo) else s


def _normalizar_con_unidad(ruta: str, windows: bool = True) -> str:
    """Normaliza la ruta sin que `..` suba por encima de la unidad. Con `posixpath.normpath` la «C:»
    contaba como carpeta y un `..` de más salía dentro del Sentinel; aquí la unidad se aparta.
    """
    m = re.match(r"^([A-Za-z]:)(.*)$", ruta) if windows else None
    if m:
        return m.group(1) + posixpath.normpath("/" + m.group(2).lstrip("/"))
    if ruta.startswith("/"):
        return posixpath.normpath("/" + ruta.lstrip("/"))
    return posixpath.normpath(ruta)


def _zona_remota_libre(orch, nodo, t: str):
    """Perímetro de un agente creado por Atlas: toda la PC menos `.atlas` del Sentinel, salvo su
    `workspace/`. Las rutas relativas se sitúan desde el workspace, con sus `..`.

    En un nodo permanente es la única guarda.
    """
    from os_agent.perimeter import Zone
    ws = (getattr(nodo, "workspace_dir", "") or "").rstrip("/\\").replace("\\", "/")
    if not ws:
        return Zone.DENTRO
    raiz_atlas = posixpath.dirname(ws)
    win = _es_windows(nodo)
    tt = t.replace("\\", "/")
    if win:
        # Rutas que el texto no sitúa (`\\?\`, UNC, `C:sin_barra`, `.atlas::$INDEX_ALLOCATION`):
        # llevan un `:` fuera de la unidad y se rechazan.
        if tt.startswith("//") or re.match(r"^[A-Za-z]:(?!/)", tt) or ":" in re.sub(r"^[A-Za-z]:", "", tt):
            return Zone.FUERA
        es_abs = _es_absoluta(t)
    else:
        # En Linux, `x:/…` no es absoluta: el Sentinel la une al workspace. Solo es absoluta
        # lo que empieza por `/`.
        es_abs = tt.startswith("/")
    absoluta = _normalizar_con_unidad(tt if es_abs else posixpath.join(ws, _subdir_remoto(orch), tt), win)
    if win:
        # Windows ignora los puntos y espacios del final de cada nombre: `.atlas.` es `.atlas`.
        absoluta = "/".join(p.rstrip(" .") or p for p in absoluta.split("/"))
    # En minúsculas en Windows. No se usa `os.path.normcase`: en un host Windows
    # cambiaría las barras y rompería la comparación con "/".
    a, b_ws, b_atlas = (_caja_del_nodo(nodo, s) for s in (absoluta, ws, raiz_atlas))
    if a == b_ws or a.startswith(b_ws + "/"):
        return Zone.DENTRO
    # Fuera del workspace se rechaza un nombre 8.3 (`ATLAS~1`), que el texto no sitúa; dentro se
    # admite (`backup~1.txt` no lleva a `.atlas`).
    if win and any(re.match(r"^[^.~/]{1,6}~\d+(\.[^.]{0,3})?$", p) for p in absoluta.split("/")):
        return Zone.FUERA
    if a == b_atlas or a.startswith(b_atlas + "/"):
        return Zone.ATLAS
    return Zone.DENTRO


def zona_remota(orch, nodo, target: str):
    """Perímetro en la PC por forma de la ruta: relativa sin `..` o absoluta bajo el workspace del
    Sentinel, dentro; lo demás, fuera. Para un agente creado por Atlas, ver `_zona_remota_libre`.
    """
    from os_agent.perimeter import Zone
    t = (target or "").strip()
    if not t:
        return Zone.DENTRO
    if getattr(orch, "manifiesto", None) is not None:
        return _zona_remota_libre(orch, nodo, t)
    if _tiene_padre(t):
        return Zone.FUERA
    if not _es_absoluta(t):
        return Zone.DENTRO
    ws = (getattr(nodo, "workspace_dir", "") or "").rstrip("/\\")
    if ws:
        a = _caja_del_nodo(nodo, t.replace("/", "\\")) if _es_windows(nodo) else t
        b = _caja_del_nodo(nodo, ws.replace("/", "\\")) if _es_windows(nodo) else ws
        if a == b or a.startswith(b + ("\\" if _es_windows(nodo) else "/")):
            return Zone.DENTRO
    return Zone.FUERA


def _clave_lectura(orch, target: str) -> str:
    """Clave de «ya leído» de un fichero de la PC, según la ruta que de verdad se toca: `./app.py` y
    `app.py` dan la misma clave. Las mayúsculas dependen del sistema de la PC.
    """
    nodo = getattr(orch, "remote_node", None)
    ruta = _ruta_remota(orch, target)
    if not _es_absoluta(ruta):
        ruta = _bajo_el_workspace(nodo, ruta)
    return "pc:" + _caja_del_nodo(nodo, ruta.strip().replace("\\", "/"))


def marcar_leido_remoto(orch, target: str) -> None:
    if not target:
        return
    if not hasattr(orch, "_files_read_this_mission"):
        orch._files_read_this_mission = set()
    orch._files_read_this_mission.add(_clave_lectura(orch, target))


def _leido_remoto(orch, target: str) -> bool:
    return _clave_lectura(orch, target) in getattr(orch, "_files_read_this_mission", set())


async def _llamar(nodo, tipo: str, payload: dict, timeout: float) -> dict:
    from core.node_manager import node_manager
    res = await node_manager.despachar_llamada_remota(tipo, payload, timeout=timeout, node_id=nodo.node_id)
    if not isinstance(res, dict):
        return {"ok": False, "error": f"Respuesta inesperada de la PC: {res!r}"}
    return res


def _error_pc(nodo, res: dict, que: str) -> str:
    return f"[ERROR] {que} en la PC '{nodo.name}': {res.get('error') or 'sin detalle'}"


def _fuera_de_perimetro(orch, nodo, target: str) -> Optional[str]:
    """Mensaje de rechazo si `target` sale del perímetro; None si está dentro.

    El gate de permisos solo mira `tc_args['target']`; los lotes `files=[...]` y `append_file` se
    validan aquí.
    """
    from os_agent.perimeter import Zone
    zona = zona_remota(orch, nodo, target)
    if zona is Zone.DENTRO:
        return None
    if zona is Zone.ATLAS:
        return (
            f"[ERROR] Acción bloqueada en la PC '{nodo.name}': '{target}' {zona.reason}. "
            f"Es la carpeta del Sentinel de Atlas; todo lo demás de la PC sí es tuyo."
        )
    return (
        f"[ERROR] Acción bloqueada por el perímetro de trabajo en la PC '{nodo.name}': '{target}' {zona.reason}.\n"
        f"👉 Tu carpeta de trabajo en la PC es: {_ruta_visible(orch, nodo, '.')}\n"
        f"Replantea la acción para que ocurra ahí dentro (rutas relativas)."
    )


def _dir_remoto_absoluto(orch, nodo, workdir_arg: Optional[str]) -> str:
    """Directorio de trabajo para `cmd_exec`: absoluto, porque los .exe antiguos no resuelven rutas
    relativas contra el workspace del Sentinel.
    """
    rel = _ruta_remota(orch, workdir_arg) if workdir_arg else (_subdir_remoto(orch) or "")
    if not rel or rel == ".":
        rel = ""
    if _es_absoluta(rel):
        return rel
    return _bajo_el_workspace(nodo, rel)


# Solo .py y .json tienen comprobador (`validator.ETIQUETAS_DE_SINTAXIS`). Los .js se omiten: `node
# --check` rechaza módulos ES válidos en un temporal.


def _fallo_de_sintaxis(target: str, contenido: str) -> Optional[str]:
    """Veredicto de `validator.revisar_sintaxis` sobre un texto: None si está bien.

    Los comprobadores solo leen rutas: el texto pasa por un temporal que se borra al acabar.
    """
    extension = os.path.splitext(str(target))[1].lower()
    # Un BOM al inicio no es un error: el Sentinel lo devuelve tal cual y PowerShell 5.1 lo escribe
    # en sus ficheros.
    texto = contenido[1:] if contenido[:1] == "\N{BYTE ORDER MARK}" else contenido
    fd, ruta = tempfile.mkstemp(prefix="atlas_sintaxis_", suffix=extension)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace", newline="") as f:
            f.write(texto)
        # Un SyntaxWarning en un .py sano no es un fallo: se silencia para no mostrarlo en la
        # consola.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return revisar_sintaxis(ruta)
    finally:
        try:
            os.remove(ruta)
        except OSError:
            pass


async def _gate_sintaxis_remoto(nodo, orch, target: str, contenido: Optional[str] = None) -> str:
    """Veredicto de sintaxis tras escribir, con el formato de `orchestrator._syntax_gate`.

    Sin `contenido` (p. ej. en `append`) lee el fichero de la PC; si no puede, no hay veredicto.
    Nunca bloquea la escritura.
    """
    from os_agent.validator import ETIQUETAS_DE_SINTAXIS, veredicto_de_sintaxis
    extension = os.path.splitext(str(target))[1].lower()
    if extension not in ETIQUETAS_DE_SINTAXIS:
        return ""
    try:
        if contenido is None:
            res = await _leer_remoto(nodo, orch, target)
            if not res.get("ok"):
                return ""
            contenido = str(res.get("content") or "")
        fallo = await asyncio.to_thread(_fallo_de_sintaxis, target, str(contenido))
    except Exception:
        return ""
    version = ""
    if fallo and extension == ".py":
        # El Python del servidor puede ser más viejo que el de la PC.
        version = (f"\n(Comprobado en el servidor, con Python {sys.version_info.major}."
                   f"{sys.version_info.minor}: si en la PC se ejecuta sin este error, es "
                   f"sintaxis más nueva que ese Python y puedes seguir.)")
    return veredicto_de_sintaxis(target, extension, fallo, version)


def _lanzador_segundo_plano(cmd: str, windows: bool, marca_ms: Optional[int] = None) -> str:
    """Devuelve el comando que lanza `cmd` desprendido por el Sentinel, que bloquea hasta que el
    proceso acaba.

    El comando imprime su PID y el registro `segundo_plano_<ms>.log`, con salida y código.
    """
    import base64
    import time
    ms = int(marca_ms if marca_ms is not None else time.time() * 1000)
    registro = "segundo_plano_%d.log" % ms
    if windows:
        lineas = [
            "$OutputEncoding = [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false",
            "$env:PYTHONIOENCODING = 'utf-8'",
            "$env:PYTHONUTF8 = '1'",
            "$reg = Join-Path (Get-Location) " + _ps_quote(registro),
            "$codigo = 1",
            "try {",
            "    " + cmd + " *>&1 | Tee-Object -FilePath $reg",
            "    if ($null -ne $LASTEXITCODE) { $codigo = $LASTEXITCODE }",
            "    elseif ($Error.Count) { $codigo = 1 } else { $codigo = 0 }",
            "} catch {",
            "    $_ | Out-String | Add-Content -Path $reg",
            "    $codigo = 1",
            "} finally {",
            "    Add-Content -Path $reg -Value ('[codigo de salida] ' + $codigo)",
            "}",
        ]
        b64 = base64.b64encode(("\n".join(lineas) + "\n").encode("utf-16-le")).decode("ascii")
        return (
            # Copia inerte para el Sentinel de un nodo confinado, que revisa el texto.
            "$null = " + _ps_quote(cmd) + "; "
            + "Start-Process -FilePath powershell.exe -WindowStyle Hidden -PassThru "
            "-WorkingDirectory $PWD -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass',"
            "'-EncodedCommand','" + b64 + "') "
            # [REGISTRO] con ruta absoluta: read_file resuelve los relativos contra el workspace.
            # Get-Location no dispara la guarda del nodo confinado.
            + "| ForEach-Object { \"[PID] $($_.Id)\"; \"[REGISTRO] $(Join-Path (Get-Location) "
            + _ps_quote(registro) + ")\" }"
        )
    # En Linux, nohup escribe la salida en el registro, no en /dev/null, para que un proceso que
    # muera deje su causa.
    return (
        "nohup bash -c " + _sh_quote(cmd) + " > " + _sh_quote(registro)
        # Registro con ruta absoluta: read_file resuelve los relativos contra la raíz del
        # workspace.
        + " 2>&1 & echo \"[PID] $!\"; echo \"[REGISTRO] $(pwd)/" + registro + "\""
    )


# Handlers remotos

async def _r_execute_command(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    _record(orch, "record_command_run")

    cmd = str(ctx.arg("command") or "")
    # El registro de fallos que lee la puerta de `done` guarda el comando tal como lo escribió el
    # modelo, no la versión traducida ni el lanzador en base64.
    cmd_clean = cmd.strip()
    bg = bool(ctx.arg("run_in_background", False))
    cmd_timeout = _numero(ctx, "timeout", 120.0) or 120.0
    if hasattr(orch, "_freno_antes_de_cambiar"):
        freno = orch._freno_antes_de_cambiar(cmd_clean)
        if freno:
            return freno

    windows = _es_windows(nodo)
    if windows:
        motivos = []
        prefijo = extraer_timeout_de_bash(cmd)
        if prefijo:
            cmd, cmd_timeout, motivo = prefijo
            motivos.append(motivo)
        cmd, motivos_shell = translate_for_shell(cmd)
        motivos.extend(motivos_shell)
        for motivo in motivos:
            console.print(f"[bold yellow]💡 [Traductor PowerShell]:[/bold yellow] {escape(motivo)}")
        if motivos:
            console.print(f"[bold yellow]⚡ Comando corregido a:[/bold yellow] {escape(cmd)}")

    if ctx.arg("workdir"):
        bloqueo = _fuera_de_perimetro(orch, nodo, str(ctx.arg("workdir")))
        if bloqueo:
            orch._last_command_exit = 1
            return bloqueo
    workdir = _dir_remoto_absoluto(orch, nodo, ctx.arg("workdir"))

    # Se muestra el comando pedido, no el lanzador en base64 del segundo plano.
    cmd_mostrado = cmd
    if bg:
        cmd = _lanzador_segundo_plano(cmd, windows)
        cmd_timeout = min(cmd_timeout, 30.0)

    console.print(f"[bold yellow]⚡ Ejecutando en la PC '{escape(nodo.name)}':[/bold yellow] {escape(cmd_mostrado)}")

    res = await _llamar(
        nodo, "cmd_exec",
        {"command": cmd, "workdir": workdir, "timeout": int(cmd_timeout)},
        timeout=cmd_timeout + 15,
    )

    if "exit_code" not in res and not res.get("ok"):
        orch._last_command_exit = 1
        return _error_pc(nodo, res, "No se pudo ejecutar el comando")

    codigo = res.get("exit_code")
    if codigo is None:
        codigo = 0 if res.get("ok") else 1
    try:
        codigo = int(codigo)
    except (TypeError, ValueError):
        codigo = 1
    if res.get("timed_out"):
        codigo = 124
    orch._last_command_exit = codigo

    out = str(res.get("stdout") or "")
    err = str(res.get("stderr") or "")
    # Se anota el comando original, no el traducido. En Windows el último token es `}`: un éxito
    # posterior no debe borrar un fallo anterior encadenado.
    _anotar_resultado_de_comando(orch, cmd_clean, codigo, out, err, bg, getattr(ctx, "turn", 1))

    cabecera = f"🖥️ [Ejecutado en la PC '{nodo.name}'"
    if workdir:
        cabecera += f", carpeta '{workdir}'"
    cabecera += f", código de salida {codigo}]\n"

    if codigo == 124:
        # Código 124: el plazo venció y el Sentinel cortó el comando.
        # No terminó ni se sabe hasta dónde llegó, así que no cuenta como éxito.
        partes = [cabecera.rstrip("\n")]
        aviso = "⏱️ El comando agotó su plazo de %d s y el Sentinel lo cortó" % int(cmd_timeout)
        if windows:
            aviso += " (y en Windows también los procesos que abrió)"
        aviso += ". NO terminó y no se sabe hasta dónde llegó."
        partes.append(aviso)
        partes.append(
            "Si era un instalador, comprueba en la PC si quedó instalado; si no, "
            "repítelo en modo silencioso o dale más plazo (timeout)."
        )
        if out.strip():
            partes.append("Salida parcial:\n" + out.strip())
        if err.strip():
            partes.append("Stderr:\n" + err.strip())
        return "\n".join(partes)

    if bg:
        return cabecera + (out.strip() or "🚀 Proceso lanzado en segundo plano en la PC.") + (
            f"\nStderr:\n{err}" if err.strip() else ""
        )
    aviso = getattr(orch, "aviso_de_remedir", lambda _c, **_k: "")(cmd_clean, codigo=codigo)
    if err.strip():
        result = f"{cabecera}Stderr:\n{err}"
        if out:
            result += f"\nStdout:\n{out}"
        return result + aviso
    return cabecera + (out if out else "✅ Comando ejecutado exitosamente sin salida.") + aviso


async def _leer_remoto(nodo, orch, target: str, start_line=None, end_line=None) -> dict:
    payload = {"action": "read", "path": _ruta_remota(orch, target)}
    # Un .exe sin soporte de rangos ignora `start_line` y `end_line`: se recorta aquí.
    try:
        if start_line:
            payload["start_line"] = int(start_line)
        if end_line:
            payload["end_line"] = int(end_line)
    except (TypeError, ValueError):
        pass
    return await _llamar(nodo, "file_op", payload, timeout=_TIMEOUT_FILE_OP)


async def _escribir_remoto(nodo, orch, target: str, content: str) -> dict:
    return await _llamar(
        nodo, "file_op",
        {"action": "write", "path": _ruta_remota(orch, target), "content": content if content is not None else ""},
        timeout=_TIMEOUT_FILE_OP,
    )


async def _existe_remoto(nodo, orch, target: str) -> Optional[bool]:
    res = await _llamar(nodo, "file_op", {"action": "exists", "path": _ruta_remota(orch, target)}, timeout=_TIMEOUT_FILE_OP)
    if not res.get("ok"):
        return None
    return bool(res.get("exists"))


def _limite_de_lineas(orch) -> int:
    """Cuántas líneas se enseñan de un fichero leído sin rango, según el modelo."""
    try:
        context_limit = orch.compactor.get_model_limit(orch.api.model)
    except Exception:
        try:
            from core.models import get_model_context_window
            context_limit = get_model_context_window(orch.api.model)
        except Exception:
            context_limit = 128000
    return max(80, min(1000, int(context_limit / 250)))


async def _r_read_file(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    target = orch._get_target_from_args(ctx.args)
    if not target:
        return "[ERROR] Falta 'target': el archivo que quieres leer."
    start_line = ctx.arg("start_line")
    end_line = ctx.arg("end_line")
    # Sin rango se pide solo el tramo a mostrar. El .exe antiguo ignora el límite y manda el
    # fichero entero, así que aquí se recorta.
    sin_rango = start_line is None and end_line is None
    dynamic_limit = _limite_de_lineas(orch) if sin_rango else None
    res = await _leer_remoto(nodo, orch, target, start_line, dynamic_limit if sin_rango else end_line)
    if not res.get("ok"):
        err = str(res.get("error") or "")
        if "cannot find" in err.lower() or "no such file" in err.lower() or "no se puede encontrar" in err.lower():
            return f"[ERROR] El archivo '{target}' no existe en la PC '{nodo.name}'."
        return _error_pc(nodo, res, f"No se pudo leer '{target}'")

    marcar_leido_remoto(orch, target)
    orch._remote_proof_file_exists = True
    contenido = str(res.get("content") or "")
    lines = contenido.splitlines(keepends=True)
    total_remoto = res.get("total_lines")

    # Numera las líneas igual que la lectura local (`orchestrator.read_file`).
    # Sin números, el modelo las cuenta a mano.
    nota = "(los números y la barra `|` son referencia, no forman parte del archivo)"

    def _numerar(subset, desde, ancho=None):
        ancho = ancho or max(4, len(str(desde + len(subset))))
        return "".join(
            f"{desde + i:>{ancho}}| {l if l.endswith(chr(10)) else l + chr(10)}"
            for i, l in enumerate(subset)
        )

    if start_line is not None or end_line is not None:
        if res.get("ranged"):
            # El .exe ya recortó el rango: `contenido` es solo ese trozo.
            total = total_remoto if isinstance(total_remoto, int) else len(lines)
            desde = int(start_line) if start_line else 1
            return (f"--- Contenido de '{target}' (Líneas {desde} a {end_line or total} de {total}) [PC '{nodo.name}'] {nota} ---\n"
                    + _numerar(lines, desde, max(4, len(str(total)))))
        try:
            start = (int(start_line) - 1) if start_line else 0
            end = int(end_line) if end_line else len(lines)
        except (TypeError, ValueError):
            start, end = 0, len(lines)
        trozo = lines[max(0, start):end]
        res_text = (f"--- Contenido de '{target}' (Líneas {start_line or 1} a {min(end, len(lines))} de {len(lines)}) [PC '{nodo.name}'] {nota} ---\n"
                    + _numerar(trozo, max(0, start) + 1, max(4, len(str(len(lines))))))
        if min(end, len(lines)) < len(lines):
            # El texto de cola lo decide `cola_de_lectura_parcial`. Si el fichero lo escribió el
            # agente, indica que es suyo en vez de avisar de que sigue.
            res_text += cola_de_lectura_parcial(
                getattr(orch, "mission_anchor", None), target,
                min(end, len(lines)), len(lines))
        return res_text

    # Si el .exe ya recortó, `lines` es solo el principio y el total lo dice él.
    total = total_remoto if res.get("ranged") and isinstance(total_remoto, int) else len(lines)
    if total > dynamic_limit:
        aviso = (
            f"\n\n🚨 [AVISO DE OPTIMIZACIÓN]: El archivo '{target}' es grande ({total} líneas). "
            f"Se muestran solo las primeras {dynamic_limit} líneas. Usa 'start_line' y 'end_line' "
            f"para leer secciones concretas."
        )
        return (f"--- Contenido de '{target}' (Líneas 1 a {dynamic_limit} de {total}) [PC '{nodo.name}'] {nota} ---\n"
                + _numerar(lines[:dynamic_limit], 1, max(4, len(str(total)))) + aviso)
    return f"--- Contenido de '{target}' ({len(lines)} líneas) [PC '{nodo.name}'] {nota} ---\n" + _numerar(lines, 1)


async def _r_write_file(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    # El lote lo arma `_armar_lote_de_escritura`, como en el servidor. Un contenido que empieza por
    # `{` no es lote por eso: un JSON se escribe como fichero.
    lote, error = _armar_lote_de_escritura(ctx)
    if lote is None:
        return error
    from os_agent.tool_registry import _freno_de_prueba_falseada
    freno_prueba = _freno_de_prueba_falseada(orch, lote)
    if freno_prueba:
        return freno_prueba
    partes: List[str] = []
    fallos = 0
    ok_alguno = False
    for entrada in lote:
        if not isinstance(entrada, dict):
            fallos += 1
            partes.append(f"[ERROR] Entrada inválida en 'files': {entrada!r}")
            continue
        # Las mismas claves de destino que acepta el servidor (y `_parece_lote`).
        destino = str(entrada.get("target") or entrada.get("path") or entrada.get("filepath")
                      or entrada.get("file_path") or entrada.get("file") or "").strip()
        if not destino:
            fallos += 1
            partes.append("[ERROR] Una entrada de 'files' no trae 'target'.")
            continue
        bloqueo = _fuera_de_perimetro(orch, nodo, destino)
        if bloqueo:
            fallos += 1
            partes.append(bloqueo)
            continue
        contenido = _texto_de_contenido(entrada.get("content"))
        res = await _escribir_remoto(nodo, orch, destino, contenido)
        if not res.get("ok"):
            fallos += 1
            partes.append(_error_pc(nodo, res, f"No se pudo escribir '{destino}'"))
            continue
        ok_alguno = True
        # Con `_anotar_escrito`, la llamada en curso sabe qué llegó a la PC.
        anotar = getattr(orch, "_anotar_escrito", None)
        if callable(anotar):
            anotar(destino)
        marcar_leido_remoto(orch, destino)
        lineas = contenido.count("\n") + (1 if contenido and not contenido.endswith("\n") else 0)
        partes.append(
            f"✅ '{destino}' escrito en la PC '{nodo.name}' ({lineas} líneas) → {_ruta_visible(orch, nodo, destino)}"
            + await _gate_sintaxis_remoto(nodo, orch, destino, contenido)
        )
    _record(orch, "record_file_write")
    orch._remote_proof_file_exists = ok_alguno
    if len(lote) == 1:
        return partes[0]
    return f"{len(lote) - fallos}/{len(lote)} archivo(s) escrito(s) en la PC '{nodo.name}'.\n" + "\n".join(partes)


# Línea que ningún fichero alcanza. Pedirla por rango devuelve `total_lines` sin traer contenido.
# Cabe en un `int` de Go de 32 bits.
_LINEA_INALCANZABLE = 2_000_000_000


async def _r_append_file(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    target = orch._get_target_from_args(ctx.args)
    if not target:
        return "[ERROR] Falta 'target' en append_file."
    bloqueo = _fuera_de_perimetro(orch, nodo, target)
    if bloqueo:
        return bloqueo
    content = _texto_de_contenido(ctx.arg("content"))
    # El Sentinel tiene `append` nativo: solo viaja el contenido nuevo, sin sondear antes si el
    # fichero acaba en salto de línea.
    res = None
    completo = None
    sonda = await _leer_remoto(nodo, orch, target, start_line=_LINEA_INALCANZABLE)
    if sonda.get("ok") and sonda.get("ranged"):
        separador = ""
        total = sonda.get("total_lines")
        if content and not content.startswith("\n") and isinstance(total, int) and total > 0:
            ultima = await _leer_remoto(nodo, orch, target, start_line=total, end_line=total)
            if ultima.get("ok") and not str(ultima.get("content") or "").endswith("\n"):
                separador = "\n"
        res = await _llamar(
            nodo, "file_op",
            {"action": "append", "path": _ruta_remota(orch, target), "content": separador + content},
            timeout=_TIMEOUT_FILE_OP,
        )
        if not res.get("ok") and "desconocida" in str(res.get("error") or ""):
            # Un .exe que ya lee por rangos pero aún no conoce `append`.
            res = None
            sonda = await _leer_remoto(nodo, orch, target)
    if res is None:
        # Read + write, para el .exe sin `append`. Solo se empieza de cero si la PC confirma que no
        # existe; si no se pudo preguntar, pisaría el fichero.
        previo = ""
        if sonda.get("ok"):
            previo = str(sonda.get("content") or "")
        elif await _existe_remoto(nodo, orch, target) is not False:
            return _error_pc(nodo, sonda, f"No se pudo leer '{target}' para añadirle contenido")
        if previo and not previo.endswith("\n") and content and not content.startswith("\n"):
            previo += "\n"
        completo = previo + content
        res = await _escribir_remoto(nodo, orch, target, completo)
    if not res.get("ok"):
        return _error_pc(nodo, res, f"No se pudo escribir '{target}'")
    _record(orch, "record_file_write")
    marcar_leido_remoto(orch, target)
    orch._remote_proof_file_exists = True
    return (
        f"✅ Contenido añadido a '{target}' en la PC '{nodo.name}' ({content.count(chr(10)) + 1} líneas nuevas)."
        + await _gate_sintaxis_remoto(nodo, orch, target, completo)
    )


async def _barrera_lectura_remota(ctx: ToolContext, nodo, target: str) -> Optional[str]:
    orch = ctx.orch
    if _leido_remoto(orch, target):
        return None
    existe = await _existe_remoto(nodo, orch, target)
    if existe is False:
        return None
    if existe is None:
        return None
    return (
        f"[ERROR] Debes leer '{target}' antes de parchearlo.\n"
        f"El archivo ya existe en la PC '{nodo.name}' y aún no lo has inspeccionado en esta misión, "
        f"así que no conoces su texto ni su sangría exactos.\n"
        f"👉 Llama primero a read_file(target='{target}') y después reenvía el parche."
    )


async def _r_edit_file_patch(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    target = orch._get_target_from_args(ctx.args)
    if not target:
        return "[ERROR] Falta 'target' en edit_file_patch."
    edits, error = _edits_de(ctx)
    if error:
        return error
    bloqueo = _fuera_de_perimetro(orch, nodo, target)
    if bloqueo:
        return bloqueo
    barrera = await _barrera_lectura_remota(ctx, nodo, target)
    if barrera:
        return barrera
    res_r = await _leer_remoto(nodo, orch, target)
    if not res_r.get("ok"):
        return f"[ERROR] El archivo '{target}' no existe en la PC '{nodo.name}' para ser modificado."
    content = str(res_r.get("content") or "")
    # `orch._aplicar_ediciones` transforma el texto, como en el servidor, y quita los números de
    # línea de `read_file`. Aquí solo se envía el resultado.
    nuevo, cuantas, aviso = _aplicar_ediciones(
        orch, content, target, ctx.arg("find_content"), ctx.arg("replace_content"), edits)
    if nuevo is None:
        return aviso
    res_w = await _escribir_remoto(nodo, orch, target, nuevo)
    if not res_w.get("ok"):
        return _error_pc(nodo, res_w, f"No se pudo guardar '{target}' tras el parche")
    _record(orch, "record_file_write")
    marcar_leido_remoto(orch, target)
    orch._remote_proof_file_exists = True
    cuantos = f" ({cuantas} ediciones)" if cuantas > 1 else ""
    return (f"[SUCCESS] Archivo '{target}' modificado con éxito{cuantos} en la PC '{nodo.name}'."
            + getattr(orch, "_ultimo_resumen_de_edicion", "") + await _gate_sintaxis_remoto(nodo, orch, target, nuevo))


async def _r_apply_patch(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    target = ctx.arg("target") or orch._get_target_from_args(ctx.args)
    if not target:
        return "[ERROR] Falta 'target' en apply_patch."
    bloqueo = _fuera_de_perimetro(orch, nodo, target)
    if bloqueo:
        return bloqueo
    barrera = await _barrera_lectura_remota(ctx, nodo, target)
    if barrera:
        return barrera
    res_r = await _leer_remoto(nodo, orch, target)
    if not res_r.get("ok"):
        return f"[ERROR] El archivo '{target}' no existe en la PC '{nodo.name}'."
    content = str(res_r.get("content") or "")
    # Aplica el parche con la misma lógica que el servidor (`orch._aplicar_parche`):
    # tolera CRLF y REPLACE vacíos, y quita los números de línea.
    nuevo, applied, aviso = _aplicar_parche(orch, content, target, ctx.arg("patch"))
    if nuevo is None:
        return aviso
    res_w = await _escribir_remoto(nodo, orch, target, nuevo)
    if not res_w.get("ok"):
        return _error_pc(nodo, res_w, f"No se pudo guardar '{target}' tras el parche")
    _record(orch, "record_file_write")
    marcar_leido_remoto(orch, target)
    orch._remote_proof_file_exists = True
    return (f"[SUCCESS] Se aplicaron {applied} parches correctamente a '{target}' en la PC '{nodo.name}'."
            + await _gate_sintaxis_remoto(nodo, orch, target, nuevo))


def _tamano_legible(n: Any) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    for unidad in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unidad}" if unidad == "B" else f"{n:.1f} {unidad}"
        n /= 1024.0
    return f"{n:.1f} TB"


async def _r_list_directory(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    target = orch._get_target_from_args(ctx.args) or ""
    ruta = _ruta_remota(orch, target)
    res = await _llamar(nodo, "file_op", {"action": "list", "path": ruta}, timeout=_TIMEOUT_FILE_OP)
    if not res.get("ok"):
        err = str(res.get("error") or "")
        if "cannot find" in err.lower() or "no such file" in err.lower():
            return f"[ERROR] El directorio '{target or '.'}' no existe en la PC '{nodo.name}'."
        return _error_pc(nodo, res, f"No se pudo listar '{target or '.'}'")
    entries = res.get("entries")
    lineas = [f"📁 Contenido de '{target or '.'}' en la PC '{nodo.name}' ({_ruta_visible(orch, nodo, target or '.')}):"]
    if isinstance(entries, list) and entries:
        for e in sorted(entries, key=lambda x: (not x.get("is_dir", False), str(x.get("name", "")).lower())):
            nombre = e.get("name", "")
            if e.get("is_dir"):
                lineas.append(f"  📁 {nombre}/")
            else:
                tam = _tamano_legible(e.get("size"))
                lineas.append(f"  📄 {nombre}" + (f" ({tam})" if tam else ""))
    else:
        files = res.get("files") or []
        if not files:
            lineas.append("  (Directorio vacío)")
        for nombre in sorted(files, key=lambda s: str(s).lower()):
            lineas.append(f"  • {nombre}")
    return "\n".join(lineas)


_EXCLUIR_PS = r"\\(node_modules|\.git|__pycache__|venv|\.venv|dist|build)\\"
_EXCLUIR_SH = "node_modules|.git|__pycache__|venv|.venv|dist|build"


async def _r_grep(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    pattern = str(ctx.arg("pattern") or "")
    if not pattern:
        return "[ERROR] Falta 'pattern' en grep."
    base = _ruta_remota(orch, ctx.arg("path") or "")
    include = ctx.arg("include")
    if _es_windows(nodo):
        filtro = f" | Where-Object {{ $_.Name -like {_ps_quote(include)} }}" if include else ""
        cmd = (
            f"Get-ChildItem -Path {_ps_quote(base)} -Recurse -File -ErrorAction SilentlyContinue"
            f" | Where-Object {{ $_.FullName -notmatch {_ps_quote(_EXCLUIR_PS)} }}{filtro}"
            f" | Select-String -Pattern {_ps_quote(pattern)} -ErrorAction SilentlyContinue"
            f" | Select-Object -First 100"
            f" | ForEach-Object {{ \"$($_.Path):$($_.LineNumber): $($_.Line.Trim())\" }}"
        )
    else:
        inc = f" --include={_sh_quote(include)}" if include else ""
        cmd = f"grep -rn -E{inc} --exclude-dir={{{_EXCLUIR_SH}}} -e {_sh_quote(pattern)} {_sh_quote(base)} 2>/dev/null | head -n 100"
    res = await _llamar(nodo, "cmd_exec", {"command": cmd, "workdir": "", "timeout": 60}, timeout=75)
    if not res.get("ok") and "exit_code" not in res:
        return _error_pc(nodo, res, "No se pudo buscar")
    out = str(res.get("stdout") or "").strip()
    if not out:
        return f"No se encontraron coincidencias de '{pattern}' en '{base}' (PC '{nodo.name}')."
    return f"🔎 Coincidencias de '{pattern}' en la PC '{nodo.name}':\n{out}"


async def _r_glob(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    pattern = str(ctx.arg("pattern") or "").replace("\\", "/")
    if not pattern:
        return "[ERROR] Falta 'pattern' en glob."
    base = _ruta_remota(orch, ctx.arg("path") or "")
    nombre = posixpath.basename(pattern) or "*"
    subdir = posixpath.dirname(pattern).replace("**", "").strip("/")
    if subdir:
        base = posixpath.join(base, subdir) if base not in (".", "") else subdir
    if _es_windows(nodo):
        cmd = (
            f"Get-ChildItem -Path {_ps_quote(base)} -Recurse -File -Filter {_ps_quote(nombre)} -ErrorAction SilentlyContinue"
            f" | Where-Object {{ $_.FullName -notmatch {_ps_quote(_EXCLUIR_PS)} }}"
            f" | Select-Object -First 200"
            f" | ForEach-Object {{ Resolve-Path -Relative $_.FullName }}"
        )
    else:
        cmd = f"find {_sh_quote(base)} -type f -name {_sh_quote(nombre)} 2>/dev/null | grep -v -E '/({_EXCLUIR_SH})/' | head -n 200"
    res = await _llamar(nodo, "cmd_exec", {"command": cmd, "workdir": "", "timeout": 60}, timeout=75)
    if not res.get("ok") and "exit_code" not in res:
        return _error_pc(nodo, res, "No se pudo buscar archivos")
    out = str(res.get("stdout") or "").strip()
    if not out:
        return f"No se encontraron archivos que coincidan con '{pattern}' en la PC '{nodo.name}'."
    return f"📄 Archivos que coinciden con '{pattern}' en la PC '{nodo.name}':\n{out}"


async def _r_create_workspace(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    crudo = str(ctx.arg("name") or "").strip()
    if not crudo:
        return "[ERROR] Falta 'name' en create_workspace."
    if _es_absoluta(crudo) or _tiene_padre(crudo) or "/" in crudo or "\\" in crudo:
        return f"❌ '{crudo}' no es un nombre de carpeta válido: usa un nombre simple, sin rutas."
    try:
        from os_agent.mission_setup import normalizar_nombre_carpeta
        limpio = normalizar_nombre_carpeta(crudo)
    except Exception:
        limpio = re.sub(r"[^\w\-. ]", "_", crudo).strip() or crudo
    # Crea la carpeta con `file_op mkdir`, sin shell ni citas.
    # Si el Sentinel no lo conoce o falla, usa el comando de siempre.
    res = await _llamar(nodo, "file_op", {"action": "mkdir", "path": limpio}, timeout=_TIMEOUT_FILE_OP)
    if not res.get("ok"):
        if _es_windows(nodo):
            cmd = f"New-Item -ItemType Directory -Force -Path {_ps_quote(limpio)} | Out-Null; if (Test-Path {_ps_quote(limpio)}) {{ 'OK' }} else {{ 'FAIL' }}"
        else:
            cmd = f"mkdir -p {_sh_quote(limpio)} && echo OK"
        res = await _llamar(nodo, "cmd_exec", {"command": cmd, "workdir": "", "timeout": 30}, timeout=45)
        if not res.get("ok") and "exit_code" not in res:
            return _error_pc(nodo, res, f"No se pudo crear la carpeta '{limpio}'")
        if "OK" not in str(res.get("stdout") or ""):
            return f"[ERROR] No se pudo crear la carpeta '{limpio}' en la PC '{nodo.name}': {str(res.get('stderr') or res.get('stdout') or '')[:200]}"
    orch._remote_subdir = limpio
    orch._remote_proof_file_exists = True
    return (
        f"✅ Carpeta de proyecto '{limpio}' lista en la PC '{nodo.name}' → {_ruta_visible(orch, nodo, '.')}\n"
        f"A partir de ahora todas las rutas relativas (archivos, workdir) se resuelven dentro de ella."
    )


# Guardas del servidor: perímetro en ambos extremos, nunca el workspace; carpetas de más de
# `_TOPE_BORRADO_CARPETA` ficheros no se borran.

# Una carpeta con más de `_TOPE_BORRADO_CARPETA` ficheros no se borra aquí:
# se hace con `execute_command`, que pide permiso.
_TOPE_BORRADO_CARPETA = 500


def _ruta_para_comando(orch, nodo, target: str) -> str:
    """`target` para un `cmd_exec`: absoluta si se conoce el workspace; si no, relativa al del
    Sentinel. Así la misma ruta vale para `cmd_exec` y `file_op`.
    """
    rel = _ruta_remota(orch, target)
    return rel if _es_absoluta(rel) else _bajo_el_workspace(nodo, rel)


def _ajeno_en_la_pc(orch, nodo, target: str, herramienta: str) -> str:
    """Guarda de `orchestrator._fuera_del_proyecto_en_curso`, en la PC. Dentro del workspace no
    basta: es de la misión lo que cuelga de su carpeta o lo que escribió (el ancla). Un agente de
    Atlas no la usa.
    """
    if getattr(orch, "manifiesto", None) is not None:
        return ""
    clave = _clave_lectura(orch, target)
    if _subdir_remoto(orch) and clave.startswith(_clave_lectura(orch, ".") + "/"):
        return ""
    anchor = getattr(orch, "mission_anchor", None)
    for propio in list(getattr(anchor, "archivos_creados", None) or ()):
        if _clave_lectura(orch, propio) == clave:
            return ""
    verbo = "moverlo" if herramienta == "move_file" else "borrarlo"
    return (
        f"[FUERA DE TU PROYECTO] '{target}' no está en la carpeta de esta misión en la PC "
        f"'{nodo.name}' ni lo has escrito tú: puede ser el trabajo de otra misión o un archivo "
        f"del usuario, y {verbo} no tiene vuelta atrás.\n"
        f"👉 `{herramienta}` trabaja sobre lo que estás construyendo. Si de verdad hay que tocar "
        f"algo de fuera, hazlo con `execute_command`: eso lo autoriza el usuario."
    )


def _es_el_workspace(orch, nodo, target: str) -> bool:
    """Si `target` es el workspace del Sentinel o la carpeta de proyecto de la misión."""
    def _n(r: str) -> str:
        return _caja_del_nodo(nodo, posixpath.normpath(str(r).replace("\\", "/")).rstrip("/") or "/")
    sub = _subdir_remoto(orch)
    ws = (getattr(nodo, "workspace_dir", "") or "").rstrip("/\\")
    protegidas = {".", _n(sub)} if sub else {"."}
    if ws:
        protegidas |= {_n(ws), _n(ws + "/" + sub)}
    return _n(_ruta_remota(orch, target)) in protegidas


async def _r_move_file(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    origen = str(ctx.arg("source") or ctx.arg("target") or "").strip()
    destino = str(ctx.arg("destination") or "").strip()
    if not origen or not destino:
        return "[ERROR] move_file necesita 'source' (lo que se mueve) y 'destination' (adónde)."
    for extremo in (origen, destino):
        bloqueo = _fuera_de_perimetro(orch, nodo, extremo)
        if bloqueo:
            return bloqueo
    ajeno = _ajeno_en_la_pc(orch, nodo, origen, "move_file")
    if ajeno:
        return ajeno
    existe = await _existe_remoto(nodo, orch, origen)
    if existe is None:
        return f"[ERROR] No se pudo comprobar en la PC '{nodo.name}' si '{origen}' existe; no se movió nada."
    if not existe:
        return f"[ERROR] '{origen}' no existe en la PC '{nodo.name}'."
    hay_destino = await _existe_remoto(nodo, orch, destino)
    if hay_destino is None:
        return f"[ERROR] No se pudo comprobar en la PC '{nodo.name}' si '{destino}' ya existe; no se movió nada."
    if hay_destino:
        return f"[ERROR] '{destino}' ya existe en la PC '{nodo.name}'. Bórralo antes o elige otro nombre."
    o, d = _ruta_para_comando(orch, nodo, origen), _ruta_para_comando(orch, nodo, destino)
    if _es_windows(nodo):
        cmd = (f"$ErrorActionPreference='Stop'; $d={_ps_quote(d)}; $p=Split-Path -Parent $d; "
               f"if($p -and -not (Test-Path -LiteralPath $p)){{ New-Item -ItemType Directory -Force -Path $p | Out-Null }}; "
               f"Move-Item -LiteralPath {_ps_quote(o)} -Destination $d; Write-Output 'ok'")
    else:
        cmd = (f"[ ! -e {_sh_quote(d)} ] && mkdir -p \"$(dirname {_sh_quote(d)})\" && "
               f"mv -- {_sh_quote(o)} {_sh_quote(d)} && echo ok")
    res = await _llamar(nodo, "cmd_exec", {"command": cmd, "workdir": "", "timeout": 60}, timeout=75)
    if not res.get("ok") and "exit_code" not in res:
        return _error_pc(nodo, res, f"No se pudo mover '{origen}'")
    if "ok" not in str(res.get("stdout") or "").lower().split():
        err = str(res.get("stderr") or res.get("stdout") or "sin detalle").strip()[:200]
        return f"[ERROR] No se pudo mover '{origen}' en la PC '{nodo.name}': {err}"
    anchor = getattr(orch, "mission_anchor", None)
    creados = getattr(anchor, "archivos_creados", None)
    if isinstance(creados, set) and origen.replace("\\", "/") in creados:
        creados.discard(origen.replace("\\", "/"))
        creados.add(destino.replace("\\", "/"))
    _record(orch, "record_file_write")
    orch._remote_proof_file_exists = True
    return f"[SUCCESS] '{origen}' movido a '{destino}' en la PC '{nodo.name}'."


async def _r_delete_file(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    target = str(orch._get_target_from_args(ctx.args) or "").strip()
    if not target:
        return "[ERROR] Falta 'target' en delete_file."
    bloqueo = _fuera_de_perimetro(orch, nodo, target)
    if bloqueo:
        return bloqueo
    if _es_el_workspace(orch, nodo, target):
        return "[ERROR] No se borra el workspace entero."
    ajeno = _ajeno_en_la_pc(orch, nodo, target, "delete_file")
    if ajeno:
        return ajeno
    ruta = _ruta_remota(orch, target)
    res = await _llamar(nodo, "file_op", {"action": "exists", "path": ruta}, timeout=_TIMEOUT_FILE_OP)
    if not res.get("ok"):
        return _error_pc(nodo, res, f"No se pudo comprobar si '{target}' existe")
    if not res.get("exists"):
        return f"[ERROR] '{target}' no existe en la PC '{nodo.name}'."
    p = _ruta_para_comando(orch, nodo, target)
    es_carpeta = res.get("is_dir") is not False  # Un Sentinel anterior no envía is_dir: se toma como carpeta.
    tipo = "archivo"
    if es_carpeta:
        if _es_windows(nodo):
            contar = (f"(Get-ChildItem -LiteralPath {_ps_quote(p)} -Recurse -File -Force "
                      f"-ErrorAction SilentlyContinue | Measure-Object).Count")
        else:
            contar = f"find {_sh_quote(p)} -type f 2>/dev/null | wc -l"
        c = await _llamar(nodo, "cmd_exec", {"command": contar, "workdir": "", "timeout": 60}, timeout=75)
        cifra = str(c.get("stdout") or "").strip()
        if not cifra.isdigit():
            detalle = str(c.get("stderr") or c.get("error") or cifra or "sin respuesta").strip()[:200]
            return f"[ERROR] No se pudo contar lo que hay en '{target}' en la PC '{nodo.name}'; no se borró nada: {detalle}"
        cuantos = int(cifra)
        if cuantos > _TOPE_BORRADO_CARPETA:
            return (f"[ERROR] '{target}' contiene {cuantos} archivos. Por seguridad, una carpeta tan "
                    f"grande se borra con execute_command (pedirá permiso) y no con delete_file.")
        if res.get("is_dir"):
            tipo = f"carpeta ({cuantos} archivos)"
    b = await _llamar(nodo, "file_op", {"action": "delete", "path": ruta}, timeout=_TIMEOUT_FILE_OP)
    if not b.get("ok") and "desconocida" in str(b.get("error") or ""):
        if _es_windows(nodo):
            cmd = (f"$ErrorActionPreference='Stop'; Remove-Item -LiteralPath {_ps_quote(p)} "
                   f"-Recurse -Force; Write-Output 'ok'")
        else:
            cmd = f"rm -rf -- {_sh_quote(p)} && echo ok"
        b = await _llamar(nodo, "cmd_exec", {"command": cmd, "workdir": "", "timeout": 60}, timeout=75)
        if "ok" in str(b.get("stdout") or "").lower().split():
            b = {"ok": True}
        elif not b.get("error"):
            b = {"ok": False, "error": str(b.get("stderr") or b.get("stdout") or "").strip()[:200]}
    if not b.get("ok"):
        return _error_pc(nodo, b, f"No se pudo borrar '{target}'")
    anchor = getattr(orch, "mission_anchor", None)
    creados = getattr(anchor, "archivos_creados", None)
    if isinstance(creados, set):
        creados.discard(target.replace("\\", "/"))
    _record(orch, "record_file_write")
    return f"[SUCCESS] {tipo.capitalize()} '{target}' borrado en la PC '{nodo.name}'."


def extraer_respuesta_jsonrpc(texto: str, mensaje_id: int) -> Dict[str, Any]:
    """Busca en la salida de un MCP por stdio la respuesta JSON-RPC con `id`. Devuelve un
    diccionario con `found`, `result` y `error`. Las líneas que no son JSON se ignoran.
    """
    salida = {"found": False, "result": None, "error": None, "otros_errores": []}
    for linea in (texto or "").splitlines():
        t = linea.strip()
        if not t:
            continue
        try:
            d = json.loads(t)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("id") == mensaje_id:
            salida["found"] = True
            if "error" in d:
                salida["error"] = d["error"]
            else:
                salida["result"] = d.get("result")
            return salida
        if "error" in d and "id" in d:
            salida["otros_errores"].append(d["error"])
    return salida


async def _r_mcp_call(ctx: ToolContext, nodo) -> str:
    orch = ctx.orch
    servidor = ctx.arg("servidor") or getattr(orch, "mcp_objetivo", None)
    if not servidor:
        return ("[ERROR] No se indicó a qué servidor MCP llamar, y esta misión no "
                "tiene uno asignado. Falta el parámetro 'servidor'.")
    herramienta = ctx.arg("herramienta")
    if not herramienta:
        return "[ERROR] Falta 'herramienta': el nombre de la función del MCP que quieres invocar."
    argumentos = ctx.arg("argumentos") or {}
    if isinstance(argumentos, str):
        try:
            argumentos = json.loads(argumentos)
        except Exception:
            return f"[ERROR] 'argumentos' debía ser un objeto JSON válido; se recibió: {argumentos!r}"

    from core.mcp_client import mcp_manager, _normalizar_timeout
    cfg = (mcp_manager.listar_todos() or {}).get(servidor)
    if not cfg:
        return f"[ERROR] El MCP '{servidor}' no está registrado en Atlas."
    if not cfg.get("command"):
        return f"[ERROR] El MCP '{servidor}' no tiene 'command' configurado."

    # Plazo de cada llamada: el `timeout` del agente, acotado a [5, 600]; 120 s si no pide nada o
    # no es número. Igual que en local (`_h_mcp_call`).
    plazo = _normalizar_timeout(ctx.arg("timeout"))

    lineas = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "atlas", "version": "1.0"}}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": herramienta, "arguments": argumentos or {}}}),
    ]
    payload = {
        "command": cfg["command"],
        "args": list(cfg.get("args") or []),
        "input": "\n".join(lineas),
        "workdir": cfg.get("cwd") or "",
        "env": dict(cfg.get("env") or {}),
        "timeout": int(plazo),
    }
    res = await _llamar(nodo, "mcp_call", payload, timeout=plazo + 15)
    if not res.get("ok") and "output" not in res:
        return _error_pc(nodo, res, f"No se pudo invocar el MCP '{servidor}'")

    salida = str(res.get("output") or "")
    parsed = extraer_respuesta_jsonrpc(salida, 2)
    if parsed["found"]:
        if parsed["error"] is not None:
            return f"[ERROR] Fallo llamando a '{herramienta}' en el MCP '{servidor}' (PC '{nodo.name}'): {parsed['error']}"
        resultado = parsed["result"]
        return json.dumps(resultado, ensure_ascii=False) if resultado is not None else "✅ Ejecutado (sin salida)."
    detalle = ""
    if parsed["otros_errores"]:
        detalle = f" El servidor respondió con error al inicializar: {parsed['otros_errores'][0]}."
    stderr = str(res.get("stderr") or "").strip()
    if stderr:
        detalle += f"\nStderr del MCP:\n{stderr[-800:]}"
    elif salida.strip():
        detalle += f"\nSalida cruda:\n{salida[-800:]}"
    if res.get("timed_out"):
        detalle += f"\n(El proceso superó los {int(plazo)} s y fue terminado.)"
    return f"[ERROR] El MCP '{servidor}' en la PC '{nodo.name}' no devolvió respuesta a '{herramienta}'.{detalle}"


async def _r_mcp_registrar_servidor(ctx: ToolContext, nodo) -> str:
    """Registra en el servidor un MCP de la PC, con el contrato de
    `tool_registry._h_mcp_registrar_servidor`.

    El arranque de prueba corre en la PC; si falla, se deshace el registro, que vive en el
    servidor.
    """
    from core.mcp_client import mcp_manager

    nombre = ctx.arg("nombre")
    command = ctx.arg("command")
    if not nombre or not command:
        return "[ERROR] Hacen falta 'nombre' y 'command' (el ejecutable que arranca el servidor MCP)."

    args = ctx.arg("args") or []
    env = ctx.arg("env") or {}
    if isinstance(env, str):
        try:
            env = json.loads(env) if env.strip() else {}
        except Exception:
            return f"[ERROR] 'env' debia ser un objeto JSON valido; se recibio: {env!r}"
    cwd = ctx.arg("cwd")
    origen_url = ctx.arg("origen_url", "")

    # Sin `cwd` no se sabe dónde quedó instalado el MCP en la PC, y el Sentinel lo
    # lanzaría desde su carpeta por defecto: el registro se rechaza.
    if not cwd:
        return ("[ERROR] En una mision en la PC hace falta 'cwd': la carpeta de la PC donde "
                "quedo instalado el MCP (por ejemplo la que devolvio tu `create_workspace` o "
                "el `git clone`). Sin ella, la PC no sabria desde donde arrancarlo.")

    previa = (mcp_manager.listar_todos() or {}).get(nombre)
    mcp_manager.registrar(nombre, command, args=args, env=env, cwd=cwd, origen_url=origen_url)

    # Prueba de arranque por el túnel: el MCP arranca si responde `tools/list`.
    lineas = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "atlas", "version": "1.0"}}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
    ]
    payload = {
        "command": command,
        "args": list(args or []),
        "input": "\n".join(lineas),
        "workdir": cwd,
        "env": dict(env or {}),
        "timeout": int(_TIMEOUT_MCP),
    }

    def _deshacer(motivo: str) -> str:
        # Si ya había un MCP con ese nombre, al fallar se restaura su entrada anterior
        # en vez de borrarla.
        conservado = _deshacer_registro_mcp(nombre, previa)
        return (f"[ERROR] MCP '{nombre}' NO quedo registrado: no arranco al probarlo en la PC "
                f"'{nodo.name}' ({motivo}). Revisa 'command'/'args'/'cwd' y que las dependencias "
                f"esten instaladas EN LA PC, y vuelve a registrarlo.{conservado}")

    try:
        res = await _llamar(nodo, "mcp_call", payload, timeout=_TIMEOUT_MCP + 15)
    except Exception as e:
        return _deshacer(f"fallo la comunicacion con la PC: {e}")

    if not res.get("ok") and "output" not in res:
        return _deshacer(str(res.get("error") or "sin detalle"))

    parsed = extraer_respuesta_jsonrpc(str(res.get("output") or ""), 2)
    if not parsed["found"] or parsed["error"] is not None:
        detalle = parsed["error"] or "no respondio a tools/list"
        stderr = str(res.get("stderr") or "").strip()
        if stderr:
            detalle = f"{detalle}. Stderr: {stderr[-400:]}"
        if res.get("timed_out"):
            detalle += f" (supero los {int(_TIMEOUT_MCP)} s y fue terminado)"
        return _deshacer(str(detalle))

    resultado = parsed["result"] or {}
    herramientas = resultado.get("tools") if isinstance(resultado, dict) else None
    herramientas = herramientas if isinstance(herramientas, list) else []
    nombres = ", ".join(str(h.get("name", "?")) for h in herramientas) or "ninguna reportada"

    # Crea la skill de catálogo del MCP, como en local: sin ella no aparece en
    # `{available_skills}`.
    aviso_skill = ""
    try:
        from core.mcp_client import escribir_skill
        archivo_skill = escribir_skill(nombre, herramientas)
        aviso_skill = f" Se creo su skill en prompts/os_developer/skills/{archivo_skill}."
    except Exception as e_skill:
        aviso_skill = f" (no se pudo crear su skill de catalogo: {e_skill})"

    return (f"[OK] MCP '{nombre}' registrado y probado EN LA PC '{nodo.name}'. "
            f"Herramientas: {nombres}.{aviso_skill}")


async def _r_generate_image(ctx: ToolContext, nodo) -> str:
    """Genera la imagen en el servidor y la deja también en la PC, para la vista previa del panel.

    Los bytes viajan en base64 a `<ruta>.b64` y un `cmd_exec` los decodifica: `file_op write`
    solo lleva texto.
    """
    from os_agent.tool_registry import dispatch

    local = await dispatch("generate_image", ctx)
    salida = local.output if hasattr(local, "output") else str(local)
    if "[ERROR]" in salida or "IMAGEN GENERADA" not in salida:
        return salida

    orch = ctx.orch
    target = ctx.arg("target") or ctx.arg("output_path") or ctx.arg("file") or "assets/imagen_generada.png"
    try:
        ruta_vps = orch._resolve_path(target)
        with open(ruta_vps, "rb") as f:
            datos = f.read()
    except Exception as e:
        return salida + f"\n⚠️ Generada en el servidor, pero no se pudo leer para copiarla a la PC: {e}"

    abs_pc = _ruta_visible(orch, nodo, target)
    # Escribe y decodifica en la ruta de `_ruta_para_comando`, no en la de `_ruta_visible`: esa es
    # solo para mostrar y una `~` no la expande .NET.
    p = _ruta_para_comando(orch, nodo, target)
    res = await dejar_por_el_tunel(nodo.node_id, datos, p, _es_windows(nodo))
    if not res.get("ok"):
        return salida + "\n⚠️ " + _error_pc(nodo, res, "No se pudo copiar la imagen a la PC (se queda en el servidor)")

    _record(orch, "record_file_write")
    orch._remote_proof_file_exists = True
    return salida + f"\n🖥️ Copiada a la PC '{nodo.name}': {abs_pc}"


async def _r_compile_json_to_project(ctx: ToolContext, nodo) -> str:
    """Compila un proyecto JSON en una misión de la PC. La especificación se lee de la PC; el
    proyecto se genera aquí y llega en un zip que la PC expande.
    """
    from os_agent.orchestrator import JSONRepair
    from herramientas.generador_proyecto import (CIERRE, MANIFIESTO, EspecificacionInvalida, aviso_de_sobrantes,
                                                 carpeta_destino, con_manifiesto, empaquetar_zip, materializar,
                                                 resumen, sensibles, sobrantes)
    orch = ctx.orch
    json_path = str(ctx.arg("json_path") or "").strip()
    if not json_path:
        return "[ERROR] Falta `json_path`: la especificación del proyecto, escrita antes con write_file."
    res = await _leer_remoto(nodo, orch, json_path)
    if not res.get("ok"):
        return _error_pc(nodo, res, f"No se pudo leer la especificación '{json_path}'")
    spec, error = JSONRepair.cargar_texto(str(res.get("content") or ""), CIERRE)
    if error:
        return error
    destino = str(ctx.arg("destino") or "").strip()
    if not destino:
        # En la PC el permiso no puede leer la especificación: se aprueba `destino`, y
        # debe ser exactamente la carpeta que se escribe.
        return ("[ERROR] En una misión de la PC pasa `destino` (la carpeta del proyecto): es lo que se te "
                "pregunta y lo que se escribe. No se ha escrito nada.")
    try:
        carpeta = carpeta_destino(destino, spec, json_path)
        dest = _ruta_para_comando(orch, nodo, carpeta)
        ficheros = materializar(spec, semilla=dest)
        paquete = empaquetar_zip(con_manifiesto(ficheros))
    except EspecificacionInvalida as e:
        return f"[ERROR] Especificación de proyecto inválida: {e}\n{CIERRE}"
    # Perímetro de la carpeta y de cada fichero, ya unidos a ella: una `ruta` como `.atlas/…` sin
    # unir resolvería contra el workspace.
    base = carpeta.replace("\\", "/").rstrip("/")
    for objetivo in [carpeta] + [posixpath.join(base, r) for r, _ in ficheros]:
        bloqueo = _fuera_de_perimetro(orch, nodo, objetivo)
        if bloqueo:
            return bloqueo + "\nNo se ha escrito nada del proyecto."
    delicados = sensibles(ficheros, getattr(orch, "perimeter", None))
    if delicados:
        return (f"[ERROR] {', '.join(delicados[:5])}: son ficheros sensibles y este compilador no los escribe; "
                f"quítalos de la especificación y escríbelos con write_file (pide permiso). No se ha escrito nada.")
    win = _es_windows(nodo)
    # El zip se deja dentro de la carpeta del proyecto. Al lado, con la raíz de una
    # unidad como destino, saldría `C:.atlas_proyecto.zip`.
    sep = "\\" if win else "/"
    zip_pc = dest.rstrip("/\\") + sep + ".atlas_proyecto.zip"
    envio = await dejar_por_el_tunel(nodo.node_id, paquete, zip_pc, win)
    if not envio.get("ok"):
        return _error_pc(nodo, envio, "No se pudo llevar el proyecto a la PC")
    citar = _ps_quote if win else _sh_quote
    z, d = citar(zip_pc), citar(dest)
    m = citar(MANIFIESTO)
    if win:
        # Sin enlaces ni uniones en la carpeta, sus padres o las del zip; si no, la escritura
        # saldría del perímetro. `LinkType` separa esos enlaces de OneDrive.
        cmd = (f"$ErrorActionPreference='Stop'; "
               f"Add-Type -AssemblyName System.IO.Compression.FileSystem; "
               f"$zf=[IO.Compression.ZipFile]::OpenRead({z}); $ent=@($zf.Entries | % {{ $_.FullName }}); $zf.Dispose(); "
               f"$dirs=@{{}}; foreach ($e in $ent) {{ $p=$e; while (($i=$p.LastIndexOf('/')) -gt 0) {{ $p=$p.Substring(0,$i); $dirs[$p]=1 }} }}; "
               f"$c=(Resolve-Path -LiteralPath {d}).Path; while ($c) {{ $it=Get-Item -Force -LiteralPath $c; "
               f"if ($it.LinkType -in 'Junction','SymbolicLink') {{ throw ('ENLACE ' + $c) }}; $c=Split-Path -Parent $c }}; "
               f"foreach ($p in @($dirs.Keys) + $ent) {{ $f=Join-Path {d} $p; if (Test-Path -LiteralPath $f) {{ "
               f"if ((Get-Item -Force -LiteralPath $f).LinkType -in 'Junction','SymbolicLink') {{ throw ('ENLACE ' + $p) }} }} }}; "
               f"$mf=Join-Path {d} {m}; "
               f"if (Test-Path -LiteralPath $mf) {{ Write-Output ('VIEJO|' + [Convert]::ToBase64String([IO.File]::ReadAllBytes($mf))) }}; "
               f"Expand-Archive -Force -LiteralPath {z} -DestinationPath {d}; "
               f"Remove-Item -Force -LiteralPath {z}; Write-Output 'ok'")
    else:
        # En Linux se comprueba cada tramo con `islink`; un padre enlazado legítimo (/home →
        # /var/home) no cuenta. `extractall` pierde el permiso de ejecución.
        cmd = (f"mkdir -p {d} && python3 -c \"import json,os,sys,zipfile\n"
               f"d=sys.argv[2]; mf=os.path.join(d,sys.argv[3]); z=zipfile.ZipFile(sys.argv[1])\n"
               f"if os.path.islink(d): sys.exit('ENLACE '+d)\n"
               f"for i in z.infolist():\n"
               f" p=d\n"
               f" for parte in i.filename.split('/'):\n"
               f"  p=os.path.join(p,parte)\n"
               f"  if os.path.islink(p): sys.exit('ENLACE '+p)\n"
               f"if os.path.isfile(mf): import base64; print('VIEJO|'+base64.b64encode(open(mf,'rb').read()).decode())\n"
               f"for i in z.infolist():\n p=z.extract(i,d); m=(i.external_attr>>16)&0o777\n m and os.chmod(p,m)\" "
               f"{z} {d} {m} && rm -f {z} && echo ok")
    r = await _llamar(nodo, "cmd_exec", {"command": cmd, "workdir": "", "timeout": 120}, timeout=150.0)
    if "ok" not in str(r.get("stdout") or "").lower().split():
        detalle = str(r.get("stderr") or r.get("error") or r.get("stdout") or "sin respuesta").strip()[:300]
        # Borra el zip de la PC con mejor esfuerzo: si falla, no tapa el error real.
        limpiar = (f"Remove-Item -Force -LiteralPath {z} -ErrorAction SilentlyContinue" if win else f"rm -f {z}")
        try:
            await _llamar(nodo, "cmd_exec", {"command": limpiar, "workdir": "", "timeout": 30}, timeout=45.0)
        except Exception:
            pass
        return f"[ERROR] El proyecto llegó a la PC '{nodo.name}' pero no se pudo descomprimir en '{dest}': {detalle}"
    viejo = []
    salida_pc = str(r.get("stdout") or "")
    if "VIEJO|" in salida_pc:
        # Viaja en base64: la página de códigos OEM de la consola estropea los caracteres no ASCII.
        trozo = salida_pc.split("VIEJO|", 1)[1].split()[0] if salida_pc.split("VIEJO|", 1)[1].split() else ""
        try:
            import base64 as _b64
            viejo = json.loads(_b64.b64decode(trozo).decode("utf-8-sig"))
        except Exception:
            viejo = []
    anotar = getattr(orch, "_anotar_escrito", None)
    if callable(anotar):
        for rel, _ in ficheros:
            anotar(posixpath.join(carpeta.replace("\\", "/"), rel))
    _record(orch, "record_file_write")
    orch._remote_proof_file_exists = True
    return (f"[SUCCESS] Proyecto escrito en la PC '{nodo.name}': {len(ficheros)} archivo(s) en "
            f"{_ruta_visible(orch, nodo, carpeta)}\n{resumen(ficheros)}"
            + aviso_de_sobrantes(sobrantes(viejo, ficheros), carpeta) + "\n"
            "Ábrelo con su programa para comprobarlo: que un fichero exista no dice que el programa lo acepte.")


# Los documentos de la PC se trabajan en una copia del espejo; la salida vuelve a la PC.
# DOCUMENTOS_EN_LA_PC: nombre → (entradas, salidas).
DOCUMENTOS_EN_LA_PC = {
    "abrir_documento": (("ruta",), ()),
    "editar_documento": (("ruta", "cambios_archivo"), ("salida",)),
    "compile_html_to_pdf": (("html_path",), ("pdf_path",)),
    "compile_json_to_docx": (("json_path",), ("docx_path",)),
    "compile_docx_to_pdf": (("docx_path",), ("pdf_path",)),
    "compile_json_to_xlsx": (("json_path",), ("xlsx_path",)),
    "compile_yaml_to_pptx": (("yaml_path",), ("pptx_path",)),
}
# Extensiones que una entrada puede citar (imágenes, hojas, plantillas).
_EXT_CITADAS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".ico", ".tif", ".tiff", ".css",
                ".ttf", ".otf", ".woff", ".woff2", ".csv", ".xlsx", ".xls", ".docx", ".dotx", ".pptx", ".potx",
                ".xltx", ".pdf")
_EXT_DE_TEXTO = (".html", ".htm", ".css", ".svg", ".json", ".yaml", ".yml", ".md", ".txt", ".csv")
_TOPE_CITADAS = 80
_TOPE_BYTES_DOCUMENTOS = 100 * 1024 * 1024
_HORAS_DEL_ESPEJO = 24
_RESERVADOS = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def _carpeta_espejo(orch, nodo) -> str:
    """Carpeta espejo de una llamada sobre ficheros de la PC, bajo `workspace/`; las de más de un
    día se borran.
    """
    base = os.path.join(getattr(orch, "project_root", None) or os.getcwd(), "workspace", "documentos_de_la_pc",
                        re.sub(r"[^A-Za-z0-9_-]", "_", str(getattr(nodo, "node_id", "pc")))[:40] or "pc")
    os.makedirs(base, exist_ok=True)
    limite = time.time() - _HORAS_DEL_ESPEJO * 3600
    try:
        import shutil
        for nombre in os.listdir(base):
            p = os.path.join(base, nombre)
            if os.path.isdir(p) and os.path.getmtime(p) < limite:
                shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass
    llamada = os.path.join(base, f"{int(time.time() * 1000)}_{os.getpid()}")
    os.makedirs(llamada, exist_ok=True)
    return llamada


def _al_espejo(espejo: str, ruta_pc: str) -> Optional[str]:
    """Ruta en el espejo de una ruta tal como se manda a la PC (`_ruta_remota`): relativas bajo
    `ws/`, absolutas bajo `abs/<unidad>/`. Devuelve None si no se puede situar.
    """
    r = (ruta_pc or "").strip().replace("\\", "/")
    if not r:
        return None
    m = re.match(r"^([A-Za-z]):/*(.*)$", r)
    if m:
        rel = posixpath.join("abs", m.group(1).upper(), posixpath.normpath("/" + m.group(2)).lstrip("/"))
    elif r.startswith("/"):
        rel = posixpath.join("abs", "_", posixpath.normpath(r).lstrip("/"))
    else:
        n = posixpath.normpath(r)
        if n == ".." or n.startswith("../"):
            return None
        rel = posixpath.join("ws", n)
    partes = [p for p in rel.split("/") if p not in ("", ".")]
    # Se rechazan `..`, los nombres con forma de unidad (`D:`) y los nombres
    # reservados: en un servidor Windows sacarían la ruta del espejo.
    if any(p == ".." or ":" in p or p.split(".")[0].lower() in _RESERVADOS for p in partes):
        return None
    return os.path.join(espejo, *partes)


def _del_espejo(espejo: str, local: str) -> Optional[str]:
    """La inversa de `_al_espejo`: la ruta de la PC (relativa al workspace del Sentinel, o absoluta)."""
    try:
        rel = os.path.relpath(local, espejo).replace("\\", "/")
    except ValueError:
        return None
    partes = rel.split("/")
    if len(partes) < 2 or ".." in partes:
        return None
    if partes[0] == "ws":
        return "/".join(partes[1:])
    if partes[0] == "abs" and len(partes) >= 3:
        return ("/" + "/".join(partes[2:])) if partes[1] == "_" else (partes[1] + ":/" + "/".join(partes[2:]))
    return None


def _como_ruta(ref: str) -> str:
    """Una cita tal cual a ruta: `file:///C:/x%20y.png` → `C:/x y.png`."""
    from urllib.parse import unquote
    r = ref.strip()
    if r.lower().startswith("file://"):
        r = unquote(r[7:])
        if re.match(r"^/[A-Za-z]:", r):
            r = r[1:]
    return r


def _citadas(texto: str, ruta: str) -> List[str]:
    """Las rutas citadas en un texto de entrada (imágenes de un HTML, de una especificación), tal
    como aparecen.
    """
    out: List[str] = []
    ext = os.path.splitext(ruta)[1].lower()
    if ext in (".html", ".htm", ".svg", ".css"):
        for m in re.finditer(r"""(?:src|href)\s*=\s*["']([^"'#?]+)|url\(\s*["']?([^"')?#]+)""", texto, re.I):
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref and not re.match(r"^(?:https?:|data:|//|mailto:|javascript:|#)", ref, re.I) and (
                    ref.lower().startswith("file://") or not re.match(r"^[a-z][a-z0-9+.-]*:(?![/\\])", ref, re.I)):
                if _como_ruta(ref).lower().endswith(_EXT_CITADAS):
                    out.append(ref)
        return out
    valores: List[str] = []
    try:
        def _recorrer(o):
            if isinstance(o, str):
                valores.append(o)
            elif isinstance(o, list):
                for x in o:
                    _recorrer(x)
            elif isinstance(o, dict):
                for x in o.values():
                    _recorrer(x)
        _recorrer(json.loads(texto))
    except Exception:
        valores = [m.group(1) for m in re.finditer(r"""["']?([^"'\s<>|*?]+\.[A-Za-z0-9]{2,5})["']?""", texto)]
    for v in valores:
        v = v.strip()
        if 0 < len(v) < 400 and "\n" not in v and v.lower().endswith(_EXT_CITADAS) and not re.match(r"^(?:https?:|data:)", v, re.I):
            out.append(v)
    return out


async def _tamanos_en_la_pc(nodo, rutas_cmd: List[str]) -> Dict[int, int]:
    """Devuelve {índice: bytes} de las rutas que son ficheros en la PC.

    Consulta por índice: la consola estropea los nombres con tildes. Las tandas caben en una
    línea de comando de Windows.
    """
    out: Dict[int, int] = {}
    win = _es_windows(nodo)
    i = 0
    while i < len(rutas_cmd):
        tanda, largo = [], 0
        while i + len(tanda) < len(rutas_cmd) and largo < 6000:
            r = rutas_cmd[i + len(tanda)]
            tanda.append(r)
            largo += len(r) + 4
        if win:
            lista = ",".join(_ps_quote(r) for r in tanda)
            cmd = (f"$i={i}; foreach ($p in @({lista})) {{ if (Test-Path -LiteralPath $p -PathType Leaf) "
                   f"{{ 'TAM|' + $i + '|' + (Get-Item -Force -LiteralPath $p).Length }}; $i++ }}")
        else:
            lista = " ".join(_sh_quote(r) for r in tanda)
            cmd = f"i={i}; for p in {lista}; do [ -f \"$p\" ] && echo \"TAM|$i|$(stat -c %s \"$p\")\"; i=$((i+1)); done"
        r = await _llamar(nodo, "cmd_exec", {"command": cmd, "workdir": "", "timeout": 60}, timeout=90.0)
        for m in re.finditer(r"TAM\|(\d+)\|(\d+)", str(r.get("stdout") or "")):
            out[int(m.group(1))] = int(m.group(2))
        i += len(tanda)
    return out


def _ctx_con(ctx, args: Dict[str, Any]):
    import copy
    import dataclasses
    try:
        return dataclasses.replace(ctx, args=args)
    except Exception:
        nuevo = copy.copy(ctx)
        nuevo.args = args
        nuevo.arg = lambda k, d=None: (d if args.get(k) is None else args.get(k))
        return nuevo


def _sensible(orch, ruta: str) -> bool:
    try:
        per = getattr(orch, "perimeter", None)
        return bool(per is not None and per.is_sensitive_name(ruta))
    except Exception:
        return False


def _sustituir_citas(texto: str, cambios: Dict[str, str]) -> str:
    """Cambia cada cita (tal cual, y con el escapado de un JSON con y sin ASCII) por su ruta nueva."""
    for ref, nuevo in sorted(cambios.items(), key=lambda kv: -len(kv[0])):
        for a, b in ((json.dumps(ref), json.dumps(nuevo)), (json.dumps(ref, ensure_ascii=False), json.dumps(nuevo, ensure_ascii=False))):
            texto = texto.replace(a, b)
        texto = texto.replace(f'"{ref}"', f'"{nuevo}"').replace(f"'{ref}'", f"'{nuevo}'")
    return texto


async def _documento_en_la_pc(nombre: str, ctx: ToolContext, nodo) -> str:
    """Ejecuta una herramienta de documentos sobre la PC y devuelve la salida.

    Si la entrada no está en la PC, corre en el servidor. Solo vuelve a la PC la salida
    declarada, sin pisar versiones existentes.
    """
    import shutil
    from core.canal_archivos import traer_del_nodo
    from os_agent.tool_registry import dispatch

    orch = ctx.orch
    entradas, salidas = DOCUMENTOS_EN_LA_PC[nombre]

    async def _en_el_servidor() -> str:
        res = await dispatch(nombre, ctx)
        texto = res.output if hasattr(res, "output") else str(res)
        if texto.startswith("[ERROR]") and "no existe" in texto:
            texto += (f" Tampoco está en la PC '{getattr(nodo, 'name', '')}': revisa la ruta (list_directory o glob "
                      f"en la PC) antes de volver a intentarlo.")
        return texto

    principal = str(ctx.arg(entradas[0]) or "").strip()
    if not principal:
        return await _en_el_servidor()
    if nombre == "compile_docx_to_pdf" and not str(ctx.arg("pdf_path") or "").strip() and isinstance(ctx.args, dict):
        ctx.args["pdf_path"] = os.path.splitext(principal)[0] + ".pdf"  # Declara la salida: sin ella el PDF no vuelve a la PC.
    win = _es_windows(nodo)

    def _situar(p: str, espejo: str):
        """(ruta del agente, ruta para la PC, ruta en el espejo) o None."""
        rp = _ruta_remota(orch, p)
        local = _al_espejo(espejo, rp)
        return (p, rp if _es_absoluta(rp) else _bajo_el_workspace(nodo, rp), local) if local else None

    # Si la entrada no está en la PC, es un documento del servidor y se procesa allí.
    sondeo = os.path.join(tempfile.gettempdir(), "atlas_sondeo")
    s0 = _situar(principal, sondeo)
    if not s0:
        return await _en_el_servidor()
    if 0 not in await _tamanos_en_la_pc(nodo, [s0[1]]):
        return await _en_el_servidor()
    from os_agent.perimeter import Zone
    if zona_remota(orch, nodo, principal) is Zone.ATLAS or _sensible(orch, principal):
        return f"[ERROR] '{principal}' es de la carpeta del Sentinel o un fichero sensible: no sale de la PC."

    espejo = _carpeta_espejo(orch, nodo)
    total = 0
    traidas: Dict[str, str] = {}            # ruta en el espejo → ruta del agente

    async def _traer(ruta_cmd: str, local: str, n: int) -> Optional[str]:
        nonlocal total
        total += n
        if total > _TOPE_BYTES_DOCUMENTOS:
            return f"los ficheros pasan de {_TOPE_BYTES_DOCUMENTOS // (1024 * 1024)} MB"
        nombre_paso = f"doc_{int(time.time() * 1000)}_{len(traidas)}_{os.path.basename(local)[-60:]}"
        t = await traer_del_nodo(nodo.node_id, ruta_cmd, n, win, nombre_paso, lambda *_a, **_k: None)
        if not t.get("ok"):
            return str(t.get("error") or "no llegó")
        os.makedirs(os.path.dirname(local), exist_ok=True)
        shutil.move(t["ruta"], local)
        return None

    # Entradas declaradas.
    args = dict(ctx.args or {})
    pedidas = []
    for clave in entradas:
        v = str(args.get(clave) or "").strip()
        if v:
            s = _situar(v, espejo)
            if not s:
                return f"[ERROR] No sé situar '{v}' en la PC (`{clave}`)."
            pedidas.append((clave, s))
    tam = await _tamanos_en_la_pc(nodo, [s[1] for _, s in pedidas])
    for i, (clave, (p, rcmd, local)) in enumerate(pedidas):
        if i not in tam:
            if i == 0:
                return await _en_el_servidor()
            return f"[ERROR] '{p}' (`{clave}`) no está en la PC '{nodo.name}'."
        fallo = await _traer(rcmd, local, tam[i])
        if fallo:
            return _error_pc(nodo, {"error": fallo}, f"No se pudo traer '{p}' de la PC")
        traidas[local] = p

    # Solo se traen las rutas citadas dentro del perímetro de la PC, nunca un fichero sensible.
    # Lo que no viaja no se busca en el servidor.
    cambios_arg = args.get("cambios")
    if isinstance(cambios_arg, str):
        try:
            cambios_arg = json.loads(cambios_arg)
        except Exception:
            pass
    textos = []
    for local, p in traidas.items():
        if os.path.splitext(local)[1].lower() in _EXT_DE_TEXTO:
            try:
                textos.append((p, open(local, encoding="utf-8", errors="replace").read(), p))
            except OSError:
                pass
    if nombre == "editar_documento" and cambios_arg is not None:
        textos.append((principal, json.dumps(cambios_arg, ensure_ascii=False), "cambios.json"))
    candidatas: List[tuple] = []
    vistas = set()
    no_viajan: List[str] = []
    for p, texto, tipo in textos:
        base = posixpath.dirname(p.replace("\\", "/"))
        for ref in _citadas(texto, tipo):
            r = _como_ruta(ref).replace("\\", "/")
            opciones = [r] if _es_absoluta(r) else [posixpath.normpath(posixpath.join(base, r)), posixpath.normpath(r)]
            for o in opciones:
                if _fuera_de_perimetro(orch, nodo, o) or _sensible(orch, o):
                    if _es_absoluta(r) and ref not in no_viajan:
                        no_viajan.append(ref)
                    continue
                s = _situar(o, espejo)
                if s and s[2] not in traidas and (ref, s[2]) not in vistas:
                    vistas.add((ref, s[2]))
                    candidatas.append((ref, s))
    candidatas = candidatas[:_TOPE_CITADAS]
    tam_c = await _tamanos_en_la_pc(nodo, [s[1] for _, s in candidatas])
    cita_a_local: Dict[str, str] = {}
    for i, (ref, (p, rcmd, local)) in enumerate(candidatas):
        if ref in cita_a_local or i not in tam_c:
            continue
        if local in traidas or await _traer(rcmd, local, tam_c[i]) is None:
            traidas[local] = p
            cita_a_local[ref] = local.replace("\\", "/")

    # En el espejo, cada cita apunta a su ruta absoluta. Una que no viajó apunta a una ruta
    # inexistente: nada se lee del servidor.
    hueco = os.path.join(espejo, "_no_esta_en_la_pc").replace("\\", "/")
    huecos: Dict[str, str] = {}

    def _hueco_de(ref: str) -> str:
        h = f"{hueco}/{len(huecos)}/{posixpath.basename(_como_ruta(ref).replace(chr(92), '/'))}"
        huecos[h] = ref
        return h
    for local, p in list(traidas.items()):
        if os.path.splitext(local)[1].lower() not in _EXT_DE_TEXTO:
            continue
        try:
            t = open(local, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        if os.path.splitext(local)[1].lower() in (".html", ".htm", ".svg", ".css"):
            # En HTML, las rutas se reescriben relativas a su carpeta, porque se renderiza desde el
            # espejo.
            sustituir = {ref: os.path.relpath(d, os.path.dirname(local)).replace(chr(92), "/")
                         for ref, d in cita_a_local.items()}
        else:
            sustituir = dict(cita_a_local)
        for ref in _citadas(t, p):
            sustituir.setdefault(ref, _hueco_de(ref))
        nuevo = _sustituir_citas(t, sustituir)
        if nuevo != t:
            with open(local, "w", encoding="utf-8") as fh:
                fh.write(nuevo)
    if nombre == "editar_documento" and cambios_arg is not None:
        sustituir = dict(cita_a_local)
        for ref in _citadas(json.dumps(cambios_arg, ensure_ascii=False), "cambios.json"):
            sustituir.setdefault(ref, _hueco_de(ref))
        args["cambios"] = json.loads(_sustituir_citas(json.dumps(cambios_arg, ensure_ascii=False), sustituir))

    # Las rutas, también las relativas, van absolutas al espejo: nada resuelve contra el disco del
    # servidor (`..`, `~`, `workspace/`).
    salidas_locales: List[str] = []
    for clave in entradas + salidas:
        v = str(args.get(clave) or "").strip()
        if not v:
            continue
        s = _situar(v, espejo)
        if not s:
            return f"[ERROR] No sé situar '{v}' en la PC (`{clave}`)."
        if clave in salidas:
            if _fuera_de_perimetro(orch, nodo, v):
                return _fuera_de_perimetro(orch, nodo, v)
            if _sensible(orch, v):
                return f"[ERROR] '{v}' es un fichero sensible: escríbelo con write_file (pide permiso)."
            salidas_locales.append(s[2])
            os.makedirs(os.path.dirname(s[2]), exist_ok=True)
        args[clave] = s[2]
    if nombre == "editar_documento" and not str(ctx.args.get("salida") or "").strip():
        # Se elige mirando la PC, no el espejo (solo tiene lo traído): si no, podría pisar un
        # `_vN`.
        p0, _rcmd0, local0 = pedidas[0][1]
        raiz, ext = posixpath.splitext(p0.replace("\\", "/"))
        m = re.match(r"^(.*)_v(\d+)$", raiz)
        base_v, n0 = (m.group(1), int(m.group(2)) + 1) if m else (raiz, 2)
        opciones = [f"{base_v}_v{n}{ext}" for n in range(n0, n0 + 40)]
        situadas = [_situar(o, espejo) for o in opciones]
        ocupadas = await _tamanos_en_la_pc(nodo, [s[1] for s in situadas if s])
        libre = next((s for i, s in enumerate(situadas) if s and i not in ocupadas), None)
        if not libre:
            return f"[ERROR] No encuentro una versión libre de '{p0}' en la PC: pasa `salida`."
        args["salida"] = libre[2]
        salidas_locales.append(libre[2])

    antes = {p: os.stat(p).st_mtime_ns for p in salidas_locales if os.path.exists(p)}
    orch._pdf_confinado_a = espejo
    try:
        res = await dispatch(nombre, _ctx_con(ctx, args))
    finally:
        orch._pdf_confinado_a = None
    salida = res.output if hasattr(res, "output") else str(res)

    devueltos, fallos = [], []
    for local in salidas_locales:
        if not os.path.isfile(local) or antes.get(local) == os.stat(local).st_mtime_ns:
            continue
        rp = _del_espejo(espejo, local)
        if not rp:
            continue
        rcmd = rp if _es_absoluta(rp) else _bajo_el_workspace(nodo, rp)
        try:
            datos = open(local, "rb").read()
        except OSError as e:
            fallos.append(f"'{rp}': {e}")
            continue
        env = await dejar_por_el_tunel(nodo.node_id, datos, rcmd, win)
        if env.get("ok"):
            devueltos.append(rcmd)
            anotar = getattr(orch, "_anotar_escrito", None)
            if callable(anotar):
                anotar(rp)
        else:
            fallos.append(_error_pc(nodo, env, f"No se pudo dejar '{rp}'"))

    # El texto muestra las rutas de la PC, no las del espejo (absolutas o relativas al workspace).
    pares = []
    for local in list(traidas) + salidas_locales:
        rp = _del_espejo(espejo, local)
        if rp:
            pc = rp if _es_absoluta(rp) else _bajo_el_workspace(nodo, rp)
            pares.append((local, pc))
            try:
                pares.append((os.path.relpath(local, orch.workspace_dir), pc))
            except (ValueError, TypeError):
                pass
    pares += list(huecos.items())         # el error nombra la cita original, no el hueco
    pares.append((espejo, "(espejo)"))
    for local, pc in sorted(pares, key=lambda kv: -len(kv[0])):
        salida = salida.replace(local, pc).replace(local.replace("\\", "/"), pc)
    if devueltos:
        salida += "\n🖥️ En la PC '" + str(nodo.name) + "': " + ", ".join(devueltos)
        _record(orch, "record_file_write")
        orch._remote_proof_file_exists = True
    if fallos:
        salida += "\n⚠️ " + "\n⚠️ ".join(fallos[:5])
    if no_viajan:
        salida += ("\n⚠️ No viajaron (fuera de tu carpeta de trabajo de la PC, o sensibles): "
                   + ", ".join(no_viajan[:6]) + ". Si hacen falta, cópialas a la carpeta del proyecto y cítalas desde ahí.")
    return salida



def _manejador_de_documento(nombre: str):
    async def _h(ctx: ToolContext, nodo) -> str:
        return await _documento_en_la_pc(nombre, ctx, nodo)
    _h.__name__ = f"_r_{nombre}"
    return _h


_HANDLERS = {
    "execute_command": _r_execute_command,
    "read_file": _r_read_file,
    "write_file": _r_write_file,
    "append_file": _r_append_file,
    "edit_file_patch": _r_edit_file_patch,
    "apply_patch": _r_apply_patch,
    "list_directory": _r_list_directory,
    "grep": _r_grep,
    "glob": _r_glob,
    "create_workspace": _r_create_workspace,
    "mcp_call": _r_mcp_call,
    "mcp_registrar_servidor": _r_mcp_registrar_servidor,
    "generate_image": _r_generate_image,
    "compile_json_to_project": _r_compile_json_to_project,
    **{n: _manejador_de_documento(n) for n in DOCUMENTOS_EN_LA_PC},
    "move_file": _r_move_file,
    "delete_file": _r_delete_file,
}


def _nodo_vivo_de_la_mision(nodo) -> Optional[Any]:
    """El equipo en línea que hace ahora de `nodo`, o None si no hay ninguno."""
    # Primero se busca el nodo de la misión por id: cambiar el nodo activo no es una caída.
    # Solo si falta, vale otro con el mismo hostname.
    try:
        from core.node_manager import node_manager
        actual = node_manager._nodos.get(nodo.node_id)
        if _en_linea(actual):
            return actual
    except Exception:
        pass
    # Busca en todos los equipos en línea: la misión puede ser de otro equipo, no del principal.
    try:
        from core.node_manager import node_manager
        en_linea = [n for n in node_manager.obtener_nodos_online() if _en_linea(n)]
    except Exception:
        en_linea = [n for n in [nodo_online()] if n is not None]
    # Misma máquina, según la regla de sustitución del registro.
    # El ejecutable declara el hostname en su saludo: un temporal no se identifica por nombre.
    for candidato in en_linea:
        if (getattr(candidato, "hostname", "")
                and candidato.hostname == getattr(nodo, "hostname", None)
                and getattr(candidato, "tipo", "") == "permanente"
                and getattr(nodo, "tipo", "") == "permanente"
                and float(getattr(candidato, "creado", 0) or 0) >= float(getattr(nodo, "creado", 0) or 0)):
            return candidato
    return None


def _gracia_de_reconexion() -> float:
    """Segundos que la navegación espera a que la PC vuelva tras un corte del túnel.

    Sale de `WebController.GRACIA_RECONEXION_SEG`; si no se puede leer, devuelve 0.
    """
    try:
        from browser.web_controller import WebController
        return float(WebController.GRACIA_RECONEXION_SEG)
    except Exception:
        return 0.0


async def _esperar_a_que_vuelva(nodo) -> Optional[Any]:
    """Si la PC de la misión acaba de caer, espera a que vuelva, como la navegación.

    Cuenta desde `ultima_desconexion`; sin ese dato responde en el acto. Lo que estaba en vuelo
    no se repite: pudo ejecutarse.
    """
    try:
        from core.node_manager import node_manager
        actual = node_manager._nodos.get(nodo.node_id)
    except Exception:
        actual = None
    corte = getattr(actual if actual is not None else nodo, "ultima_desconexion", None)
    if isinstance(corte, bool) or not isinstance(corte, (int, float)):
        return None
    gracia = _gracia_de_reconexion()
    if time.time() - corte >= gracia:
        return None
    console.print(f"[yellow][Agente OS] 🔌 Se cortó la conexión con la PC '{escape(str(nodo.name))}'; "
                  f"espero a que vuelva (como mucho {int(gracia)} s desde el corte).[/yellow]")
    while time.time() - corte < gracia:
        await asyncio.sleep(0.5)
        vivo = _nodo_vivo_de_la_mision(nodo)
        if vivo is not None:
            return vivo
    return None


async def dispatch_remote(name: str, ctx: ToolContext, nodo) -> ToolResult:
    """Ejecuta `name` en la PC `nodo` y devuelve siempre un ToolResult.

    Si la PC no está en línea, devuelve error: no se degrada al VPS. Si se acaba de caer, espera
    antes (`_esperar_a_que_vuelva`).
    """
    handler = _HANDLERS.get(name)
    if handler is None:
        from os_agent.tool_registry import dispatch
        return await dispatch(name, ctx)

    ctx.orch._remote_proof_file_exists = False
    vivo = _nodo_vivo_de_la_mision(nodo)
    if vivo is None:
        vivo = await _esperar_a_que_vuelva(nodo)
    if vivo is None:
        return ToolResult(output=(
            f"[ERROR] La PC '{nodo.name}' no está conectada en este momento, y esta misión debe "
            f"ejecutarse allí. No se ha ejecutado nada en el servidor. Espera a que el Sentinel "
            f"reconecte (o pide al usuario que lo abra) y reintenta; si no vuelve, termina con `done` "
            f"explicando que la PC está desconectada."
        ))
    nodo = vivo

    diagnostico = ctx.arg("__argumentos_ilegibles__")
    if diagnostico:
        from os_agent.tool_registry import dispatch
        return await dispatch(name, ctx)
    truncada = ctx.arg("__llamada_truncada__")
    if truncada:
        from os_agent.tool_registry import dispatch
        return await dispatch(name, ctx)

    try:
        raw = await handler(ctx, nodo)
    except Exception as e:
        return ToolResult(output=f"[ERROR] Fallo ejecutando '{name}' en la PC '{nodo.name}': {type(e).__name__}: {e}")
    if isinstance(raw, ToolResult):
        return raw
    return ToolResult(output=raw if raw is not None else "")
