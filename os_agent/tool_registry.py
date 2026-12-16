"""Registro declarativo de herramientas del Agente OS.

Cada herramienta se declara solo aquí; tool_schemas.py y validator.py derivan de este registro.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Optional

from rich.console import Console
from rich.markup import escape

from os_agent.perimeter import iter_tokens

# Clave válida como ruta: con extensión y sin caracteres prohibidos en nombres de fichero.
# La usan el orquestador y core/tool_call_view.py.
_FORMA_DE_RUTA = re.compile(r'^[^\n\r<>|*?"{}]{1,255}\.[A-Za-z0-9]{1,8}$')

# Claves del destino de una escritura, en el orden en que se miran
# (con file y path a la vez gana file). Lo usa core/tool_call_view.py.
CLAVES_DE_DESTINO = (
    "target", "target_file", "filepath", "file_path", "file", "path",
    "filename", "file_name", "destination", "dest", "output",
    "output_path", "target_path",
)

# Claves que bastan para que una entrada de files cuente como entrada de lote.
# Es más estricta que CLAVES_DE_DESTINO a propósito: no se amplía con esas.
CLAVES_DE_LOTE = ("target", "path", "filepath", "file_path", "file")

console = Console()


class PermClass:
    """Alias de permiso que consume `os_agent.validator.Permission`."""
    READ = "read"      # Lecturas e inspección: nunca mutan el disco.
    EDIT = "edit"      # Escrituras y compilaciones: mutan archivos.
    BASH = "bash"      # Ejecución de comandos en la shell anfitriona.
    DONE = "done"      # Control de flujo de la misión (done, todo_write).


@dataclass
class ToolContext:
    """Todo lo que un handler necesita para ejecutarse."""
    orch: Any
    args: Dict[str, Any] = field(default_factory=dict)
    turn: int = 0
    task: str = ""
    plan_filepath: Optional[str] = None
    current_phase: str = "BUILD"

    def arg(self, key: str, default: Any = None) -> Any:
        # Un null del modelo significa «no lo mando»: se aplica el default.
        # Por eso no vale `args.get(key, default)`, que devolvería None.
        valor = self.args.get(key)
        return default if valor is None else valor


def _numero(ctx: Any, key: str, default: Any = None, minimo: Optional[float] = None,
            maximo: Optional[float] = None) -> Any:
    """Argumento numérico acotado, o `default` si no vino o no es un número.

    No es método de ToolContext: también se pasan contextos que solo tienen `arg` (dobles de
    pruebas).
    """
    try:
        valor = float(ctx.arg(key))
    except (TypeError, ValueError):
        return default
    if valor != valor:  # NaN no se acota con mínimo ni máximo.
        return default
    if minimo is not None:
        valor = max(float(minimo), valor)
    if maximo is not None:
        valor = min(float(maximo), valor)
    return valor


@dataclass
class ToolResult:
    """Resultado de un handler.

    `is_done` y `last_action_result` solo los usan las herramientas de control (`done`), que
    cortan el bucle del orquestador.
    """
    output: str
    is_done: bool = False
    last_action_result: Optional[str] = None


@dataclass
class ToolSpec:
    """Definición declarativa de una herramienta."""
    name: str
    handler: Callable[[ToolContext], Awaitable[Any]]
    permission: str
    mutates_disk: bool = False
    requires_prior_read: bool = False
    is_control: bool = False            # Lo resuelve el orquestador, no el registro
    target_key: Optional[str] = None    # Clave de args que identifica el objetivo
    # Si el cuerpo del handler bloquea el hilo en vez de esperar con `await`, se
    # corre fuera del event loop. Ver `_fuera_del_bucle`.
    bloquea: bool = False


# Envuelven métodos del orquestador.

async def _h_create_workspace(ctx: ToolContext) -> str:
    return ctx.orch.create_workspace(ctx.arg("name"))


# Acciones que piden descargar una habilidad; core/tool_call_view.py las comparte.
ACCIONES_DE_DESCARGA = frozenset({"unload", "descargar", "quitar", "soltar"})


def _parece_lote(cand: Any) -> bool:
    """Dice si `cand` es un lote: lista de entradas con destino y contenido, no el contenido de un
    archivo.
    """
    if not isinstance(cand, list) or not cand:
        return False
    for e in cand:
        if not isinstance(e, dict):
            return False
        if not any(isinstance(e.get(k), str) and e.get(k).strip() for k in CLAVES_DE_LOTE):
            return False
        if "content" not in e:
            return False
    return True


def _normalizar_lote(files: Any):
    """Deja `files` como lista de {target, content}; None si no hay forma.

    Acepta texto JSON, mapa {ruta: contenido} u objeto suelto. [] significa que no venía nada, no
    que venga roto.
    """
    if not files:
        return []
    if isinstance(files, str):
        try:
            files = json.loads(files)
        except Exception:
            return None
    if isinstance(files, dict):
        # El orden importa: `{"target": ..., "content": ...}` es un archivo suelto y también cumple
        # «todos son texto». Leído como mapa crearía dos archivos.
        if "target" in files or "content" in files:
            files = [files]
        elif "files" in files and isinstance(files["files"], (list, dict, str)):
            return _normalizar_lote(files["files"])
        elif (files and all(isinstance(v, str) for v in files.values())
              and all(_FORMA_DE_RUTA.match(str(k)) for k in files)):
            # Un dict es un mapa de ficheros solo si todas sus claves son rutas (`{"a.py": ...}`).
            # Si no, es un documento: `{"puerto": "3000"}`.
            return [{"target": k, "content": v} for k, v in files.items()]
        else:
            files = [files]
    if not isinstance(files, list):
        return None
    return files


def _texto_de_contenido(contenido: Any) -> str:
    """Texto que se escribe en disco para el `content` de una escritura.

    Un objeto (p. ej. un .json) se serializa como JSON: `str()` daría el repr de Python.
    """
    if contenido is None:
        return ""
    if isinstance(contenido, str):
        return contenido
    try:
        return json.dumps(contenido, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(contenido)


def _freno_de_prueba_falseada(orch: Any, lote: Any) -> str:
    """Frena una escritura que reescribe una prueba fallida para que pase.

    Devuelve el error a mostrar, o cadena vacía si la escritura puede seguir.
    """
    fallos = getattr(orch, "_unresolved_command_failures", None) or {}
    if not fallos or not isinstance(lote, list):
        return ""
    for entrada in lote:
        if not isinstance(entrada, dict):
            continue
        destino = str(entrada.get("target") or entrada.get("path") or entrada.get("filepath") or "")
        nombre = os.path.basename(destino.replace("\\", "/"))
        contenido = str(entrada.get("content") or "")
        utiles = [l.strip() for l in contenido.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        solo_exito = utiles and len(utiles) <= 3 and all(
            re.match(r"(?i)^(?:import sys|exit(?: 0)?|sys\.exit\(0\)|pass|true|(?:print|echo|write-host|write-output|console\.log)\b)", l)
            for l in utiles) and re.search(r"(?i)\b(?:ok|exit\w*|pass\w*|success\w*|verific\w*|correct\w*|funciona\w*|sin errores)\b|exit", contenido)
        comando_lo_usa = nombre and any(re.search(rf"(?<![\w.-]){re.escape(nombre)}(?![\w.-])", k) for k in fallos)
        if solo_exito and comando_lo_usa:
            return (f"[ERROR] No se escribió `{nombre}`: ese comando falló y dejarlo en {len(utiles)} línea(s) no "
                    "lo arregla, solo lo calla. Corrige la causa; o, si no se puede comprobar o repetirlo tiene "
                    "efectos, déjalo como está, llama a `done` y quedará escrito como SIN VERIFICAR.")
    return ""


def _armar_lote_de_escritura(ctx: ToolContext):
    """Arma el lote `{target, content}` de una llamada a write_file: `(lote, error)`.

    Es el único camino para servidor y PC. Sin forma de saber qué escribir, `lote` es None y
    `error` lo explica.
    """
    orch = ctx.orch
    lote = _normalizar_lote(ctx.arg("files"))
    target_declarado = ctx.args.get("target")
    hay_target = bool(isinstance(target_declarado, str) and target_declarado.strip())
    if not lote and not hay_target:
        # Rescate de lote en JSON solo sin destino explícito: `raw_arguments`, `content` o
        # `target`. Debe pasar `_parece_lote`; un documento JSON no.
        for candid_key in ("raw_arguments", "content", "target", "file", "filepath", "path"):
            crudo = ctx.args.get(candid_key)
            if not crudo:
                continue
            if isinstance(crudo, (list, dict)):
                rescatado = _normalizar_lote(crudo)
                if _parece_lote(rescatado):
                    lote = rescatado
                    break
            elif isinstance(crudo, str):
                c_str = crudo.strip()
                if c_str.startswith(("[{", '{"files"')):
                    try:
                        parsed = json.loads(c_str)
                        rescatado = _normalizar_lote(parsed)
                        if _parece_lote(rescatado):
                            lote = rescatado
                            break
                    except Exception:
                        pass

    if lote:
        return lote, ""

    # Sin lote: un solo archivo con `target` y `content` sueltos.
    # Si `files` es ilegible o falta, solo cambia el mensaje de error.
    target_suelto = (
        orch._get_target_from_args(ctx.args)
        or ctx.args.get("target")
        or ctx.args.get("path")
        or ctx.args.get("filepath")
        or ctx.args.get("file")
    )
    if target_suelto:
        return [{"target": target_suelto, "content": ctx.arg("content")}], ""
    if lote is None:
        return None, (
            "[ERROR] No pude leer 'files'. Espera una lista de objetos, cada uno con "
            "'target' y 'content': [{\"target\": \"a.py\", \"content\": \"...\"}, ...]. "
            "Para un solo archivo puedes usar 'target' y 'content' directamente."
        )
    return None, (
        "[ERROR] La llamada a write_file no incluye 'target' ni 'files'. "
        "Especifica 'target' y 'content' para un archivo, o 'files': [{'target': '...', 'content': '...'}] para varios."
    )


async def _h_write_file(ctx: ToolContext) -> str:
    """Escribe uno o varios archivos.

    Con `files` escribe varios en una llamada, porque el modelo suele mandar una por turno. Un
    elemento equivale a `target` + `content`.
    """
    orch = ctx.orch
    lote, error = _armar_lote_de_escritura(ctx)
    if lote is None:
        return error
    freno_prueba = _freno_de_prueba_falseada(orch, lote)
    if freno_prueba:
        return freno_prueba

    partes, fallos = [], 0
    for entrada in lote:
        if not isinstance(entrada, dict):
            partes.append(f"[ERROR] Entrada inválida en 'files': {entrada!r}")
            fallos += 1
            continue
        destino = (
            orch._get_target_from_args(entrada, permitir_heuristica=False)
            or entrada.get("target")
            or entrada.get("path")
            or entrada.get("filepath")
            or entrada.get("file_path")
            or entrada.get("file")
        )
        if not destino:
            partes.append("[ERROR] Una entrada de 'files' no trae 'target'.")
            fallos += 1
            continue
        contenido = entrada.get("content")
        if not str(contenido or "").strip() and str(ctx.arg("content") or "").strip():
            # Si el contenido de la entrada llega vacío pero el argumento suelto no, devuelve
            # error. Escribir 0 bytes y anunciar éxito engañaría al modelo.
            partes.append(
                "[ERROR] No escribí nada: mandaste contenido pero no pude emparejarlo con un "
                "destino (iba a crear " + repr(destino) + " con 0 bytes). Repite la llamada con "
                "el destino explícito: target con la ruta y content con el texto, o files con "
                "una lista de objetos que lleven target y content. Si de verdad querías un "
                "archivo vacío, manda content vacío junto a su target."
            )
            fallos += 1
            continue
        texto = _texto_de_contenido(contenido)
        resultado = orch.write_file(destino, texto)
        if str(resultado).startswith("[ERROR]"):
            # Una escritura rechazada dentro de write_file (ruta, permiso...) no se escribe
            # y no cuenta en la cabecera «N/M archivo(s) escrito(s)».
            fallos += 1
        _record(orch, "record_file_write")
        _marcar_si_quedo_escrito(orch, destino, resultado)
        if not str(resultado).startswith("[ERROR]"):
            resultado = str(resultado) + getattr(orch, "aviso_de_vaiven", lambda _d: "")(destino)
        # Cada archivo conserva su veredicto; un error de sintaxis no se oculta en la cabecera.
        # Cuenta de líneas por archivo, para comparar con lo previsto.
        lineas = texto.count("\n") + 1
        partes.append(
            resultado if len(lote) == 1
            else f"── {destino} ── ({lineas} líneas)\n{resultado}"
        )

    if len(lote) > 1:
        cabecera = f"{len(lote) - fallos}/{len(lote)} archivo(s) escrito(s)."
        try:
            from core.todo_store import TodoStore
            if not TodoStore.for_orchestrator(orch).items:
                cabecera += (
                    " Acabas de escribir varias piezas y sigues sin lista de tareas: "
                    "mándala con `todo_write` en tu próxima respuesta, junto al trabajo "
                    "que hagas, no en un turno aparte (salvo para recoger en caliente algo nuevo del usuario)."
                )
        except Exception:
            pass
        orch._escrituras_sueltas_seguidas = 0
        # La siguiente escritura empieza de cero, igual que la pista de `read_file`.
        return cabecera + "\n\n" + "\n\n".join(partes) + PISTA_ESCRITURA_AGRUPADA + _aviso_generador(orch, lote)

    return partes[0] + _aviso_de_agrupacion(orch) + _aviso_generador(orch, lote)


def _aviso_generador(orch, lote) -> str:
    for e in lote or []:
        if isinstance(e, dict) and hasattr(orch, "aviso_de_fuentes_al_escribir"):
            aviso = orch.aviso_de_fuentes_al_escribir(orch._get_target_from_args(e, permitir_heuristica=False),
                                                      _texto_de_contenido(e.get("content")))
            if aviso:
                return aviso
    for e in lote or []:
        if isinstance(e, dict):
            aviso = _aviso_generador_de_especificacion(orch._get_target_from_args(e, permitir_heuristica=False),
                                                       _texto_de_contenido(e.get("content")))
            if aviso:
                return aviso
    return ""


# Recordatorio que acompaña a cada escritura suelta: va en la confirmación,
# que es lo que el agente lee al decidir el turno siguiente.
PISTA_ESCRITURA_AGRUPADA = (
    "\n\n💡 Puedes escribir varios archivos en UNA sola llamada: pasa una lista en "
    "`files`, con `target` y `content` por cada uno. No hace falta un turno por archivo."
)


def _aviso_de_agrupacion(orch) -> str:
    """Sugiere agrupar tras dos escrituras sueltas seguidas; con una sola no avisa.

    El aviso llega al decidir el turno siguiente, donde tiene efecto. Se reinicia al disparar.
    """
    seguidas = getattr(orch, "_escrituras_sueltas_seguidas", 0) + 1
    orch._escrituras_sueltas_seguidas = seguidas
    if seguidas < 2:
        return PISTA_ESCRITURA_AGRUPADA

    try:
        from core.todo_store import TodoStore, PENDING
        pendientes = TodoStore.for_orchestrator(orch).stats().get(PENDING, 0)
    except Exception:
        return PISTA_ESCRITURA_AGRUPADA
    if pendientes < 2:
        return PISTA_ESCRITURA_AGRUPADA

    # El aviso largo sustituye al corto, no se suma: dicen lo mismo y apilarlos
    # convierte el recordatorio en ruido de fondo.
    orch._escrituras_sueltas_seguidas = 0
    return (
        f"\n\n💡 Van dos turnos seguidos escribiendo un archivo cada uno, y te quedan "
        f"{pendientes} tareas pendientes. Que el plan tenga un paso por archivo no "
        f"significa un turno por archivo: si las siguientes piezas son independientes, "
        f"mándalas juntas en UNA llamada con `files` y marca sus tareas en esa misma "
        f"respuesta. A este ritmo el presupuesto se acaba antes de llegar a probar nada."
    )


async def _h_append_file(ctx: ToolContext) -> str:
    orch = ctx.orch
    target = orch._get_target_from_args(ctx.args)
    out = orch.append_file(target, _texto_de_contenido(ctx.arg("content")))
    _record(orch, "record_file_write")
    _marcar_si_quedo_escrito(orch, target, out)
    if not str(out).startswith("[ERROR]"):
        out = str(out) + getattr(orch, "aviso_de_vaiven", lambda _d: "")(target)
    return out


def _edits_de(ctx: ToolContext):
    """Devuelve `edits` de edit_file_patch como lista: `(edits, error)`.

    El modelo a veces lo manda como texto JSON. Lo lee igual el handler del servidor y el de la
    PC (`remote_dispatch._r_edit_file_patch`).
    """
    edits = ctx.arg("edits")
    if isinstance(edits, str):
        try:
            edits = json.loads(edits)
        except Exception:
            return None, "[ERROR] 'edits' debía ser una lista JSON de objetos {find_content, replace_content}."
    # Un objeto suelto cuenta como una sola edición: se envuelve en lista aquí,
    # donde lo leen los dos caminos (servidor y PC).
    if isinstance(edits, dict):
        edits = [edits]
    return edits or None, ""


def _aplicar_ediciones(orch: Any, content: str, target: str, find_content: Any,
                       replace_content: Any, edits: Any = None):
    """Aplica `edit_file_patch` a un texto: devuelve `(nuevo, cuantas, aviso)`; `nuevo` es None si
    no hay nada que escribir.

    PC y servidor usan este núcleo (`orch._aplicar_ediciones`).
    """
    # La guarda que en el servidor hace `edit_file_patch` antes de su núcleo.
    if not edits and not str(find_content or "").strip():
        return None, 0, ("[ERROR] 'find_content' esta vacio: pon el texto EXACTO que hay que sustituir "
                         "(o usa `edits` con varios bloques). No se toco nada.")
    nucleo = getattr(orch, "_aplicar_ediciones", None)
    if not callable(nucleo):
        return None, 0, "[ERROR] Este orquestador no trae el núcleo de edición: no se tocó nada."
    return nucleo(content, target, find_content, replace_content, edits)


def _aplicar_parche(orch: Any, content: str, target: str, patch: Any):
    """Aplica `apply_patch` a un texto: devuelve `(nuevo, aplicados, aviso)`.

    Usa el núcleo del orquestador (`orch._aplicar_parche`), igual para servidor y PC.
    """
    nucleo = getattr(orch, "_aplicar_parche", None)
    if not callable(nucleo):
        return None, 0, "[ERROR] Este orquestador no trae el núcleo de parches: no se tocó nada."
    return nucleo(content, target, str(patch or ""))


def _aviso_generador_de_especificacion(target: str, contenido: str) -> str:
    """Avisa al escribir un script que construye la especificación de un documento. No bloquea la
    escritura.
    """
    t = str(target or "").lower()
    c = str(contenido or "")
    if not t.endswith(".py") or "json.dump" not in c:
        return ""
    if not any(m in c for m in ('"elements"', "'elements'", '"cover_page"', "'cover_page'", '"sheets"', "'sheets'",
                                '"slides"', "'slides'")):
        return ""
    return ("\n⚠️ Este script CONSTRUYE la especificación de un documento. La especificación se escribe "
            "directamente como JSON con write_file y se corrige con edit_file_patch: con un generador, cada "
            "cambio cuesta tres turnos (parche, ejecutar, compilar) y un error de comillas lo tumba entero.")


async def _h_edit_file_patch(ctx: ToolContext) -> str:
    orch = ctx.orch
    target = orch._get_target_from_args(ctx.args)
    edits, error = _edits_de(ctx)
    if error:
        return error
    out = orch.edit_file_patch(target, ctx.arg("find_content"), ctx.arg("replace_content"), edits=edits)
    if str(out).startswith("[SUCCESS]"):        # un parche fallido o [SIN CAMBIOS] no es una escritura
        _record(orch, "record_file_write")
    _marcar_si_quedo_escrito(orch, target, out)
    if str(out).startswith("[SUCCESS]"):
        out = str(out) + getattr(orch, "aviso_de_vaiven", lambda _d: "")(target)
    return out


async def _h_move_file(ctx: ToolContext) -> str:
    orch = ctx.orch
    if getattr(orch, "remote_node", None) is not None:
        return "[ERROR] move_file no está disponible en misiones remotas (PC del usuario): usa execute_command con Move-Item."
    out = orch.move_file(ctx.arg("source") or ctx.arg("target") or "", ctx.arg("destination") or "")
    _record(orch, "record_file_write")
    return out


async def _h_delete_file(ctx: ToolContext) -> str:
    orch = ctx.orch
    if getattr(orch, "remote_node", None) is not None:
        return "[ERROR] delete_file no está disponible en misiones remotas (PC del usuario): usa execute_command con Remove-Item."
    out = orch.delete_file(orch._get_target_from_args(ctx.args))
    _record(orch, "record_file_write")
    return out


async def _h_apply_patch(ctx: ToolContext) -> str:
    orch = ctx.orch
    # Acepta los alias de ruta de `edit_file_patch`. Si la puerta de permisos mirara solo `target`,
    # un `path=` sensible pasaría sin marcar.
    target = ctx.arg("target") or orch._get_target_from_args(ctx.args)
    out = orch.apply_patch(target, ctx.arg("patch"))
    if str(out).startswith("[SUCCESS]"):
        _record(orch, "record_file_write")
    _marcar_si_quedo_escrito(orch, target, out)
    if str(out).startswith("[SUCCESS]"):
        out = str(out) + getattr(orch, "aviso_de_vaiven", lambda _d: "")(target)
    return out


async def _h_read_file(ctx: ToolContext) -> str:
    orch = ctx.orch
    target = orch._get_target_from_args(ctx.args)
    out = orch.read_file(target, ctx.arg("start_line"), ctx.arg("end_line"))
    # Marca como leído solo lo que se leyó de verdad: un `[ERROR]` no marca el fichero.
    # Un `[AVISO DE MEMORIA]` sí, porque el contenido ya se leyó.
    if not str(out or "").lstrip().startswith("[ERROR]"):
        mark_file_read(orch, target)
    return out


async def _h_list_directory(ctx: ToolContext) -> str:
    orch = ctx.orch
    return orch.list_directory(orch._get_target_from_args(ctx.args))


async def _h_grep(ctx: ToolContext) -> str:
    return ctx.orch.grep(ctx.arg("pattern"), ctx.arg("path"), ctx.arg("include"))


async def _h_glob(ctx: ToolContext) -> str:
    return ctx.orch.glob_search(ctx.arg("pattern"), ctx.arg("path"))


async def _fuera_del_bucle(spec: "ToolSpec", ctx: "ToolContext"):
    """Ejecuta el handler en un hilo con su propio bucle; solo para handlers síncronos de principio
    a fin.

    El bucle es compartido: un handler que bloquea sin ceder frena a todos. Se marca con
    `bloquea=True`.
    """
    import asyncio

    def _alli():
        return asyncio.run(spec.handler(ctx))

    return await asyncio.to_thread(_alli)


async def _h_webfetch(ctx: ToolContext) -> str:
    # Acota el timeout al rango del esquema (1 a 120 s, por defecto 30).
    # Sin acotar, un `null` dejaría `urlopen` esperando sin límite.
    plazo = int(_numero(ctx, "timeout", 30, minimo=1, maximo=120))
    out = ctx.orch.webfetch(ctx.arg("url"), ctx.arg("format", "markdown"), plazo)
    url = str(ctx.arg("url") or "").strip()
    # Solo cuenta si trajo algo y salió a internet; una URL sin esquema se trata como `http://`.
    # Contar nunca hace fallar la herramienta.
    try:
        from core.executor import _sale_a_internet, es_consulta_a_internet
        texto = str(out or "").lstrip()
        if (not texto.startswith("[ERROR]") and es_consulta_a_internet("SCRAPE", texto)
                and _sale_a_internet(url if "://" in url else "http://" + url)):
            _record(ctx.orch, "record_web_search")
    except Exception:
        pass
    return out


async def _h_websearch(ctx: ToolContext) -> str:
    # Requiere `await`: sin él se devuelve la corrutina sin ejecutar.
    # Ver `orchestrator.websearch`.
    out = await ctx.orch.websearch(ctx.arg("query"))
    # Registra la búsqueda solo si salió bien. Las marcas de fallo son las de
    # `es_consulta_a_internet` más el `[ERROR]` del orquestador.
    try:
        from core.executor import es_consulta_a_internet
        texto = str(out or "").lstrip()
        if not texto.startswith("[ERROR]") and es_consulta_a_internet("WEB_SEARCH", texto):
            _record(ctx.orch, "record_web_search")
    except Exception:
        pass
    return out


async def _h_question(ctx: ToolContext) -> str:
    return await ctx.orch.ask_question(ctx.arg("text"))


async def _h_todo_write(ctx: ToolContext) -> str:
    from core.todo_store import TodoStore

    # Si `todos` llega como texto JSON en vez de array, se decodifica antes de usarlo.
    # Sin eso, `store.write` recorría el string carácter a carácter.
    todos = ctx.arg("todos") or []
    if isinstance(todos, str):
        try:
            todos = json.loads(todos)
        except Exception:
            return (
                "[ERROR] No pude leer 'todos'. Espera una LISTA de objetos, cada uno con "
                "'content', 'status' y 'active_form' — no un texto con la lista dentro."
            )
    if isinstance(todos, dict):
        todos = [todos]

    store = TodoStore.for_orchestrator(ctx.orch)
    return store.write(todos)


async def _h_reportar(ctx: ToolContext) -> str:
    """Envía a Atlas un parte del agente sin detener el trabajo.

    Entra como un turno más, por el canal de `_encolar_evento_del_sistema`. El orquestador lleva
    la cadencia.
    """
    return ctx.orch.reportar_a_atlas(ctx.arg("texto"), ctx.arg("nivel"))


async def _h_skill(ctx: ToolContext) -> str:
    """Lista el catálogo de skills o carga una concreta en el contexto."""
    import os as _os
    from os_agent.validator import leer_frontmatter

    # Normaliza el nombre pedido: quita comillas, espacios, la ruta y la extensión .md.
    # Por aquí pasan todas las formas del nombre.
    nombre = (ctx.arg("name") or "").strip().strip("\"'` ")
    if nombre:
        nombre = _os.path.basename(nombre.replace("\\", "/"))
        if nombre.lower().endswith(".md"):
            nombre = nombre[:-3]
    accion = str(ctx.arg("action") or "load").strip().lower()
    skills_dir = _os.path.abspath(_os.path.join("prompts", "os_developer", "skills"))

    # Descargar libera el contexto que ocupa la skill. Si hace falta más tarde, se vuelve a cargar.
    # Cuándo descargar lo sugiere os_agent/mission_phases.py.
    if accion in ACCIONES_DE_DESCARGA:
        cargadas = sorted(getattr(ctx.orch, "_loaded_skill_ids", set()) or [])
        if not nombre:
            return "[ERROR] Indica qué habilidad descargar en 'name'. Cargadas: " + (", ".join(cargadas) or "ninguna") + "."
        objetivo_unload = next((s for s in cargadas if s.lower() == nombre.lower()), None)
        if objetivo_unload is None:
            norm = nombre.lower().replace("-", "_")
            cand = [s for s in cargadas if norm in s.lower().replace("-", "_")]
            objetivo_unload = cand[0] if len(cand) == 1 else None
        if objetivo_unload is None:
            return f"[ERROR] '{nombre}' no está cargada. Cargadas: {', '.join(cargadas) or 'ninguna'}."
        return ctx.orch.descargar_skill(objetivo_unload)

    if not _os.path.isdir(skills_dir):
        return "[ERROR] No hay directorio de habilidades en prompts/os_developer/skills."

    disponibles = sorted(f[:-3] for f in _os.listdir(skills_dir) if f.endswith(".md"))
    if not disponibles:
        return "No hay habilidades registradas en el sistema."

    if not nombre:
        lineas = ["📚 Habilidades disponibles. Cárgalas con skill(name='<id>'):", ""]
        for skill_id in disponibles:
            meta = _leer_metadatos_skill(_os.path.join(skills_dir, f"{skill_id}.md"))
            estado = "" if meta.get("enabled", True) else "  [desactivada]"
            lineas.append(f"  • {skill_id}{estado} — {meta.get('description', 'Sin descripción.')}")
        return "\n".join(lineas)

    # Coincidencia exacta, normalizada (- vs _) o por metadatos YAML
    objetivo = None
    for skill_id in disponibles:
        if skill_id.lower() == nombre.lower():
            objetivo = skill_id
            break

    if objetivo is None:
        norm_nombre = nombre.lower().replace("-", "_").replace(" ", "_")
        candidatos = []
        for s in disponibles:
            norm_sid = s.lower().replace("-", "_").replace(" ", "_")
            if norm_nombre == norm_sid:
                objetivo = s
                break
            elif norm_nombre in norm_sid or norm_sid in norm_nombre:
                candidatos.append(s)
        if objetivo is None and len(candidatos) == 1:
            objetivo = candidatos[0]

    if objetivo is None:
        for skill_id in disponibles:
            meta = _leer_metadatos_skill(_os.path.join(skills_dir, f"{skill_id}.md"))
            meta_name = str(meta.get("name", "")).strip().lower()
            if meta_name:
                norm_mname = meta_name.replace("-", "_").replace(" ", "_")
                if nombre.lower() == meta_name or norm_nombre == norm_mname:
                    objetivo = skill_id
                    break

    if objetivo is None:
        candidatos = [s for s in disponibles if nombre.lower() in s.lower()]
        if len(candidatos) == 1:
            objetivo = candidatos[0]
        elif candidatos:
            return (
                f"[ERROR] '{nombre}' es ambiguo. Coincide con: {', '.join(candidatos)}. "
                f"Indica el identificador completo."
            )
        else:
            return (
                f"[ERROR] No existe la habilidad '{nombre}'. "
                f"Disponibles: {', '.join(disponibles)}."
            )

    if objetivo in (getattr(ctx.orch, "_loaded_skill_ids", set()) or set()):
        return (
            f"La habilidad '{objetivo}' ya está cargada y sus directivas están en tu contexto "
            f"desde entonces: no hace falta volver a cargarla. Sigue trabajando con ella."
        )

    # Las directivas van al historial, no al prompt del sistema: cambiarlo a mitad de misión obliga
    # a reprocesarla. Al compactar pasan a `_system_al_dia`.
    bloque = ctx.orch.cargar_skill(objetivo, motivo="pedida por el agente", silencioso=True)
    if bloque.startswith("[ERROR]"):
        return bloque
    # La ficha ya la lee `cargar_skill`; esta lectura es respaldo para
    # orquestadores que no la guardan, como los dobles de prueba.
    ficha = (getattr(ctx.orch, "_skill_fichas", None) or {}).get(objetivo)
    if ficha:
        skill_name, skill_desc, cuerpo = ficha
    else:
        meta, cuerpo = leer_frontmatter(_os.path.join(skills_dir, f"{objetivo}.md"))
        skill_name = meta.get("name", objetivo)
        skill_desc = meta.get("description", "Sin descripción.")

    try:
        from rich.panel import Panel
        console.print(Panel(
            f"[bold green]✓ Revisar SKILL.md de {skill_name}[/bold green]\n"
            f"[bold white]Archivo:[/] [cyan]{objetivo}.md[/]\n"
            f"[bold white]Descripción:[/] [dim]{skill_desc}[/]\n"
            f"[bold white]Estado:[/] [bold green]Leído con éxito (Inyectada en ejecución)[/]",
            title="🧠 [bold green]SKILL CARGADA[/bold green]",
            border_style="green"
        ))
    except Exception:
        print(f"\033[92m✓ [SKILL CARGADA] Revisar SKILL.md de {skill_name} ({objetivo}.md)\033[0m")

    # Busca la interfaz de chat o del panel web donde emitir la tarjeta de skill cargada.
    # Puede no haber ninguna.
    gui = (
        (getattr(ctx.orch, "_chat_gui", None)() if hasattr(ctx.orch, "_chat_gui") else None)
        or getattr(ctx.orch, "gui", None)
        or getattr(getattr(ctx.orch, "api", None), "gui", None)
    )
    if gui and hasattr(gui, "append_chat_signal"):
        try:
            from os_agent.validator import render_skill_card_html
            html_matched = render_skill_card_html(
                name=skill_name,
                file=f"{objetivo}.md",
                description=skill_desc,
                body=cuerpo,
                metodo="Cargada por el Agente OS"
            )
            gui.append_chat_signal.emit("system_skill", html_matched)
        except Exception:
            pass

    return bloque


def _leer_metadatos_skill(ruta: str) -> Dict[str, Any]:
    """Frontmatter de una skill. Delegado en el lector compartido de validator.py."""
    from os_agent.validator import read_skill_metadata
    return read_skill_metadata(ruta)


async def _h_compile_html_to_pdf(ctx: ToolContext) -> str:
    return await ctx.orch.compile_html_to_pdf(ctx.arg("html_path"), ctx.arg("pdf_path"))


def _correr_sin_ceder(metodo, *args):
    """Ejecuta `metodo(*args)` de principio a fin, sin `await`.

    Si el método llega a esperar, falla en voz alta en vez de colgarse en un bucle ajeno.
    """
    corrutina = metodo(*args)
    try:
        corrutina.send(None)
    except StopIteration as fin:
        return fin.value
    corrutina.close()
    raise RuntimeError("quiso esperar algo y corre fuera del bucle (`bloquea=True`): no puede")


async def _h_compile_json_to_docx(ctx: ToolContext) -> str:
    return _correr_sin_ceder(ctx.orch.compile_json_to_docx, ctx.arg("json_path"), ctx.arg("docx_path"))


async def _h_compile_docx_to_pdf(ctx: ToolContext) -> str:
    return _correr_sin_ceder(ctx.orch.compile_docx_to_pdf, ctx.arg("docx_path"), ctx.arg("pdf_path") or "")


async def _h_compile_json_to_xlsx(ctx: ToolContext) -> str:
    return _correr_sin_ceder(ctx.orch.compile_json_to_xlsx, ctx.arg("json_path"), ctx.arg("xlsx_path"))


async def _h_compile_json_to_project(ctx: ToolContext) -> str:
    return _correr_sin_ceder(ctx.orch.compile_json_to_project, ctx.arg("json_path"), ctx.arg("destino") or "")


async def _h_compile_yaml_to_pptx(ctx: ToolContext) -> str:
    return _correr_sin_ceder(ctx.orch.compile_yaml_to_pptx, ctx.arg("yaml_path"), ctx.arg("pptx_path"))


async def _h_abrir_documento(ctx: ToolContext) -> str:
    return _correr_sin_ceder(ctx.orch.abrir_documento, ctx.arg("ruta"), ctx.arg("desde"), ctx.arg("paginas"))


async def _h_editar_documento(ctx: ToolContext) -> str:
    return _correr_sin_ceder(ctx.orch.editar_documento, ctx.arg("ruta"), ctx.arg("cambios"), ctx.arg("salida"),
                             ctx.arg("cambios_archivo"))


async def _h_generate_image(ctx: ToolContext) -> str:
    """Genera una imagen en alta resolución con IA y la guarda en el workspace usando el servicio universal."""
    prompt = ctx.arg("prompt") or ctx.arg("description") or ""
    if not prompt or not str(prompt).strip():
        return "[ERROR] Debes proporcionar una descripción visual en el parámetro 'prompt'."

    target = ctx.arg("target") or ctx.arg("output_path") or ctx.arg("file") or "assets/imagen_generada.png"
    ruta_base = ctx.arg("image_base_path") or None

    resolved_path = ctx.orch._resolve_path(target)
    if ruta_base:
        ruta_base = ctx.orch._resolve_path(ruta_base)

    gui = (
        (getattr(ctx.orch, "_chat_gui", None)() if hasattr(ctx.orch, "_chat_gui") else None)
        or getattr(ctx.orch, "gui", None)
        or getattr(getattr(ctx.orch, "api", None), "gui", None)
    )

    try:
        from core.image_service import generar_imagen_universal
        res = await generar_imagen_universal(
            prompt=str(prompt),
            titulo=os.path.basename(target),
            ruta_destino=resolved_path,
            ruta_imagen_base=ruta_base,
            gui=gui,
            origen="os_developer"
        )
        if not res.exito:
            return f"[ERROR] La generación de imagen falló: {res.error}"

        _record(ctx.orch, "record_file_write")
        return (
            f"✅ [IMAGEN GENERADA CON ÉXITO]\n"
            f"Archivo guardado: {target} ({res.kb:.1f} KB)\n"
            f"Ruta: {res.ruta_archivo}\n"
            f"MIME: {res.mime}\n"
            f"Prompt: {res.prompt[:150]}"
        )
    except Exception as e:
        return f"[ERROR] Excepción generando imagen: {e}"


def _nada_ha_cambiado(ctx, url: str, que: str) -> str:
    """Avisa si se vuelve a mirar la misma página sin escribir nada entre medias.

    Se apoya en `ultimos_turnos_archivo` del ancla. Solo lo señala, no lo impide.
    """
    orch = getattr(ctx, "orch", None)
    anchor = getattr(orch, "mission_anchor", None)
    if orch is None or anchor is None:
        return ""
    try:
        escrito = max(anchor.ultimos_turnos_archivo.values(), default=0)
    except Exception:
        return ""
    vistas = getattr(orch, "_ultima_mirada", None)
    if vistas is None:
        vistas = {}
        setattr(orch, "_ultima_mirada", vistas)
    clave = (que, (url or "").strip())
    antes = vistas.get(clave)
    vistas[clave] = escrito
    if antes is None or antes != escrito:
        return ""
    cual = "esta captura" if que == "foto" else "esta auditoría"
    return (
        f"♻️ NADA HA CAMBIADO EN EL DISCO desde la última vez que miraste esta página: "
        f"no has escrito ni un fichero entre una y otra, así que {cual} es idéntica a la "
        f"anterior. Si querías comprobar un arreglo, escríbelo primero; si ya estaba bien, "
        f"sigue adelante en vez de volver a mirar."
    )


def _sin_pisar_en_solo_lectura(orch: Any, target: str, resuelta: str) -> tuple:
    """Devuelve `(target, resuelta)` sin pisar capturas en modo solo lectura.

    Si el fichero ya existe, la captura se guarda al lado como `captura_2.png`.
    """
    try:
        from os_agent.permissions import PermissionMode
        if getattr(getattr(orch, "permissions", None), "mode", None) is not PermissionMode.PLAN:
            return target, resuelta
    except Exception:
        return target, resuelta
    if not os.path.exists(resuelta):
        return target, resuelta
    base, ext = os.path.splitext(resuelta)
    n = 2
    while os.path.exists(f"{base}_{n}{ext}"):
        n += 1
    nueva = f"{base}_{n}{ext}"
    nombre, nombre_nuevo = os.path.basename(resuelta), os.path.basename(nueva)
    t = str(target)
    return (t[:len(t) - len(nombre)] + nombre_nuevo if t.endswith(nombre) else nueva), nueva


async def _h_take_web_screenshot(ctx: ToolContext) -> str:
    """Toma una captura de pantalla ligera en segundo plano ('por debajo', sin abrir navegador)."""
    url = ctx.arg("url") or ""
    if not url:
        return "[ERROR] Debes proporcionar una URL a capturar (ej: 'http://localhost:8001/dashboard')."

    target = ctx.arg("output_path") or ctx.arg("target") or "captura_pantalla.png"
    selector = ctx.arg("selector")
    click_target = ctx.arg("click_target")
    wait_seconds = _numero(ctx, "wait_seconds", 1.5, minimo=0.0)
    full_page = bool(ctx.arg("full_page", True if not selector else False))

    target_resolved = ctx.orch._resolve_path(target)
    target, target_resolved = _sin_pisar_en_solo_lectura(ctx.orch, target, target_resolved)

    from core.web_capture import capturar_pantalla_silenciosa
    res = await capturar_pantalla_silenciosa(
        url=url,
        output_path=target_resolved,
        selector=selector,
        click_target=click_target,
        wait_seconds=wait_seconds,
        full_page=full_page
    )

    if not res.get("exito"):
        return f"❌ [ERROR EN CAPTURA WEB]: {res.get('error', 'Error desconocido')}"

    _record(ctx.orch, "record_file_write")
    gui = (
        (getattr(ctx.orch, "_chat_gui", None)() if hasattr(ctx.orch, "_chat_gui") else None)
        or getattr(ctx.orch, "gui", None)
        or getattr(getattr(ctx.orch, "api", None), "gui", None)
    )
    if gui and hasattr(gui, "append_chat_signal"):
        try:
            gui.append_chat_signal.emit("image", target_resolved)
        except Exception:
            pass

    lineas = [
        f"📸 Captura web tomada con éxito en segundo plano ('por debajo', sin ventana gráfica):",
        f"  • Archivo guardado: {target} ({res.get('kb', 0)} KB)",
        f"  • URL: {url}",
        f"  • Título: {res.get('titulo', 'Sin título')}"
    ]
    _repetida = _nada_ha_cambiado(ctx, url, "foto")
    if _repetida:
        lineas.insert(1, "  " + _repetida)
    if res.get("alerta_pantalla_blanca"):
        lineas.append("  ⚠️ AVISO SISTEMA: Se detectó que el DOM no contenía texto legible. Se aplicó blindaje visual anti-pantalla en blanco.")
    if selector:
        lineas.append(f"  • Sección/Selector: {selector}")
    if click_target:
        lineas.append(f"  • Clic interactivo ejecutado: {click_target}")

    return "\n".join(lineas)


# Anchos de auditoría: uno solo no basta, porque `document.body.scrollWidth`
# oculta el desbordamiento con `body { overflow-x: hidden }`.
_ANCHOS_RESPONSIVE = (360, 768, 1024, 1440)

# Mide el borde derecho real de cada elemento, no `scrollWidth`. No cuenta elementos con
# `pointer-events: none` ni desplazados en X 8 px o más.
_JS_ANCHO = """() => {
    const nombre = (el) => el.tagName.toLowerCase()
        + (el.id ? '#' + el.id : '')
        + (!el.id && typeof el.className === 'string' && el.className.trim()
            ? '.' + el.className.trim().split(' ')[0] : '');
    const desplazamiento = (t) => {
        if (!t || t === 'none') return 0;
        const i = t.indexOf('('), j = t.lastIndexOf(')');
        if (i < 0 || j < 0) return 0;
        const p = t.slice(i + 1, j).split(',').map(x => parseFloat(x));
        if (t.indexOf('matrix3d') === 0) return p.length > 13 ? (p[12] || 0) : 0;
        return p.length > 5 ? (p[4] || 0) : 0;
    };
    const W = window.innerWidth, limite = W + 2;
    let fuera = 0, adornosFuera = 0, cajasCortadas = 0;
    const fueraEjemplos = [], cajasEjemplos = [];
    for (const el of document.querySelectorAll('body *')) {
        const cs = getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden') continue;
        const r = el.getBoundingClientRect();
        if (!(r.width > 0 || r.height > 0)) continue;
        if (r.right > limite && cs.position !== 'fixed') {
            let movido = false;
            for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
                if (Math.abs(desplazamiento(getComputedStyle(n).transform)) >= 8) { movido = true; break; }
            }
            if (!movido) {
                if (cs.pointerEvents === 'none') {
                    adornosFuera++;
                } else {
                    fuera++;
                    if (fueraEjemplos.length < 4) fueraEjemplos.push(nombre(el) + ' (+' + Math.round(r.right - W) + 'px)');
                }
            }
        }
        // Contenido que se sale de su propia caja. Fuera los contenedores que
        // scrollean a proposito (overflow-x auto/scroll) y el patron de 1 px
        // para lectores de pantalla (clip-path).
        if (r.width >= 8 && r.height >= 8 && el.clientWidth > 24 && cs.clipPath === 'none'
                && cs.overflowX !== 'auto' && cs.overflowX !== 'scroll'
                && el.scrollWidth > el.clientWidth + 4) {
            const propio = Array.from(el.childNodes).filter(n => n.nodeType === 3)
                .map(n => n.nodeValue.trim()).join(' ').trim();
            if (propio.length >= 3) {
                cajasCortadas++;
                if (cajasEjemplos.length < 3) cajasEjemplos.push(nombre(el) + ' (' + el.scrollWidth + ' > ' + el.clientWidth + ' px)');
            }
        }
    }
    // El disparador del menu movil. Solo dentro de la cabecera o la navegacion,
    // y solo si es pulsable: sin ese cerco entraban el ojo de la contrasena de
    // soc_threat_monitor y los interruptores de ajustes de MCP-Packet-Tracer.
    const candidatos = Array.from(document.querySelectorAll(
        'header button, header a, nav button, nav a, .navbar button, .header button, [class*="nav"] button'))
        .filter(el => {
            const t = ((el.id || '') + ' '
                + (typeof el.className === 'string' ? el.className : '') + ' '
                + (el.getAttribute('aria-label') || '')).toLowerCase();
            const suena = t.indexOf('toggle') >= 0 || t.indexOf('hamburg') >= 0
                || t.indexOf('burger') >= 0 || t.indexOf('menu') >= 0;
            const ajeno = t.indexOf('password') >= 0 || t.indexOf('visibility') >= 0
                || t.indexOf('theme') >= 0 || t.indexOf('dark') >= 0
                || t.indexOf('sound') >= 0 || t.indexOf('mute') >= 0 || t.indexOf('lang') >= 0;
            return suena && !ajeno;
        });
    const menu = candidatos.map(el => {
        const cs = getComputedStyle(el), r = el.getBoundingClientRect();
        return {
            sel: nombre(el),
            display: cs.display,
            alcanzable: cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0
        };
    }).slice(0, 3);
    return {
        ancho: W,
        fuera, fueraEjemplos, adornosFuera,
        cajasCortadas, cajasEjemplos,
        menuHay: candidatos.length > 0,
        menuAlcanzable: menu.some(m => m.alcanzable),
        menuOculto: menu.filter(m => !m.alcanzable).map(m => m.sel).slice(0, 2)
    };
}"""


# Localiza la sección de cada pestaña. `onclick` y la convención btn-X → sec-X no cubren las
# pestañas ARIA (`aria-controls`).
_JS_PESTANAS = r"""() => {
    // ¿Este elemento se esta pintando de verdad, o cuelga de algo con
    // `display:none`? `getComputedStyle(el).display` NO sirve para saberlo: el
    // estilo calculado de un hijo sigue diciendo `block` aunque su padre este
    // oculto. `checkVisibility()` si mira la cadena entera; donde no exista, se
    // cae a `getClientRects()`, que viene vacio para lo que no se pinta.
    const seRenderiza = (el) => {
        try {
            if (typeof el.checkVisibility === 'function') {
                return el.checkVisibility({ opacityProperty: false, visibilityProperty: false });
            }
        } catch (e) { }
        return el.getClientRects().length > 0 || el.offsetParent !== null;
    };
    const SELECTORES = [
        'nav button', 'nav a', '[role="tab"]', '.nav-link', '.tab-btn',
        'button[onclick*="mostrarSeccion"]', 'button[onclick*="cambiarTab"]',
        'button[onclick*="seccion"]', 'button[id^="btn-"]'
    ];
    // Los selectores que YA dicen "esto es navegación" por sí solos. Desde
    // `button[id^="btn-"]` entra cualquier botón de la página, y por ahí se
    // colaba el interruptor de tema.
    const NAVEGACION = ['nav button', 'nav a', '[role="tab"]', '.nav-link', '.tab-btn'];
    // Un interruptor de tema, de idioma, de sonido o el hamburguesa NO gobiernan
    // una sección. Se mira el id, las clases, el aria-label y el title --NUNCA el
    // texto visible, para no echar a una pestaña que se llame "Modo oscuro".
    const AJENO = /\b(theme|tema|dark|darkmode|oscuro|light|lightmode|claro|lang|idioma|i18n|translate|traducir|sound|sonido|mute|silenciar|volume|volumen|hamburger|burger|print|imprimir|share|compartir|logout)\b/;
    const ABRE_MENU = (t) => /\btoggle\b/.test(t) && /\b(menu|nav|navbar|sidebar|drawer)\b/.test(t);
    // Un id que no existe en el documento no es un destino: es una corazonada.
    const existe = (bruto) => {
        if (!bruto) return '';
        let id = String(bruto).trim();
        if (id.charAt(0) === '#') id = id.slice(1);
        if (!id) return '';
        let el = null;
        try { el = document.getElementById(id); } catch (e) { el = null; }
        return el ? id : '';
    };
    const destino = (el) => {
        // 1. El patrón ARIA, que es el que falta hoy y el que manda la habilidad.
        let t = existe((el.getAttribute('aria-controls') || '').trim().split(/\s+/)[0]);
        if (t) return { id: t, via: 'aria-controls' };
        // 2. Los data-* de los kits (Bootstrap, Tailwind UI) y los hechos a mano.
        const DATOS = ['data-target', 'data-bs-target', 'data-tab', 'data-section',
                       'data-seccion', 'data-panel', 'data-toggle-target'];
        for (const attr of DATOS) {
            t = existe(el.getAttribute(attr) || '');
            if (t) return { id: t, via: attr };
        }
        // 3. Un ancla de toda la vida.
        const href = (el.getAttribute('href') || '').trim();
        if (href.charAt(0) === '#' && href.length > 1) {
            t = existe(href.slice(1));
            if (t) return { id: t, via: 'href' };
        }
        // 4. Y sólo después, los dos caminos de antes.
        const m = (el.getAttribute('onclick') || '').match(/['"]([^'"]+)['"]/);
        if (m) {
            t = existe(m[1]) || existe('sec-' + m[1]) || existe('seccion-' + m[1]);
            if (t) return { id: t, via: 'onclick' };
        }
        const id = el.id || '';
        if (id.indexOf('btn-') === 0) {
            const resto = id.slice(4);
            t = existe('sec-' + resto) || existe('seccion-' + resto) || existe(resto);
            if (t) return { id: t, via: 'btn-*' };
        }
        return { id: '', via: '' };
    };
    const vistos = new Set();
    const items = [];
    for (const sel of SELECTORES) {
        const encontrados = document.querySelectorAll(sel);
        for (let i = 0; i < encontrados.length; i++) {
            const el = encontrados[i];
            if (el.closest('form') && (el.type === 'submit' || el.tagName === 'BUTTON')) continue;
            if (el.id === 'btn-chat-ia-enviar' || el.id === 'btn-login' || el.getAttribute('type') === 'submit') continue;
            const id = el.id || '';
            const texto = (el.innerText || '').trim();
            const clave = id || texto;
            if (!clave || vistos.has(clave)) continue;
            // UN CONTROL QUE NO SE RENDERIZA NO ES UNA PESTANA QUE PROBAR.
            //
            // Vive dentro de algo con `display:none` --el panel del menu movil a
            // ancho de escritorio es el caso tipico-- y pulsarlo solo agota la
            // espera. Medido: los TRES botones duplicados del menu
            // movil se denunciaron como "3 seccion(es) fallaron al interactuar",
            // cada clic agoto su espera, y el agente gasto ocho turnos
            // arreglando algo que no estaba roto. Que el disparador del menu
            // movil sea alcanzable ya lo comprueba la medida responsive a 360 px,
            // que es donde esa pregunta tiene sentido.
            if (!seRenderiza(el)) continue;
            const esTab = el.getAttribute('role') === 'tab';
            const d = destino(el);
            const rasgo = (' ' + id + ' '
                + (typeof el.className === 'string' ? el.className : '') + ' '
                + (el.getAttribute('aria-label') || '') + ' '
                + (el.getAttribute('title') || '') + ' ')
                .toLowerCase().replace(/[^a-z0-9]+/g, ' ');
            // Entra lo que GOBIERNA una sección de verdad, o lo que la propia
            // página declara pestaña con `role="tab"`. Lo demás se queda fuera
            // aunque viva dentro del <nav>: así es como `btn-theme-toggle`
            // acababa contado como pestaña evaluada.
            if (!esTab && !d.id && (AJENO.test(rasgo) || ABRE_MENU(rasgo))) continue;
            if (!esTab && !d.id && NAVEGACION.indexOf(sel) < 0) continue;
            vistos.add(clave);
            items.push({
                selector: id ? '#' + id : sel,
                id: id,
                label: texto || id,
                targetSec: d.id,
                via: d.via,
                // Sin id, el selector era `'nav button'` a secas y `query_selector`
                // devolvía SIEMPRE el primer botón de la barra: todas las pestañas
                // sin id se pulsaban en el mismo sitio. Con la posición dentro de
                // su propio selector se pulsa la que toca.
                origen: sel,
                indice: i
            });
        }
    }
    return items.slice(0, 15);
}"""

# Si no se sabe qué sección gobierna la pestaña, mide el texto visible de la página y su huella; la
# longitud sola no basta.
_JS_MEDIDA_PESTANA = r"""(datos) => {
    const huella = (s) => { let h = 5381; for (let i = 0; i < s.length; i++) h = ((h * 33) ^ s.charCodeAt(i)) >>> 0; return h; };
    const seVe = (el) => {
        if (!el) return false;
        const cs = getComputedStyle(el), r = el.getBoundingClientRect();
        return cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0'
            && !el.hasAttribute('hidden') && !el.classList.contains('hidden')
            && (r.width > 0 || r.height > 0);
    };
    const sec = datos.targetId ? document.getElementById(datos.targetId) : null;
    const cuerpo = document.body ? (document.body.innerText || '').trim() : '';
    let boton = null;
    try {
        if (datos.selBoton) boton = document.querySelector(datos.selBoton);
        if (!boton && datos.origen) boton = document.querySelectorAll(datos.origen)[datos.indice] || null;
    } catch (e) { boton = null; }
    let activo = false;
    if (boton) {
        const clases = (' ' + (typeof boton.className === 'string' ? boton.className : '') + ' ')
            .toLowerCase().replace(/[^a-z0-9]+/g, ' ');
        activo = boton.getAttribute('aria-selected') === 'true'
            || boton.getAttribute('aria-current') === 'true'
            || boton.getAttribute('aria-current') === 'page'
            || / (active|is-active|current|selected|activo|activa) /.test(clases);
    }
    return {
        hay: !!sec,
        visible: sec ? seVe(sec) : false,
        chars: sec ? (sec.innerText || '').trim().length : 0,
        cuerpoChars: cuerpo.length,
        cuerpoHuella: huella(cuerpo),
        activo: activo
    };
}"""

# Borra la preferencia de tema guardada, para medir el tema por defecto. Solo toca claves y valores
# de tema cortos.
_JS_TEMA_HEREDADO = r"""() => {
    const CLAVE = /(tema|theme|dark|oscur|modo|night|noche|appearance|colorscheme|color-scheme|colour-scheme|skin)/;
    const VALOR = /^(dark|light|oscuro|claro|noche|dia|auto|system|true|false|0|1|on|off|si|no|enabled|disabled)$/;
    const borradas = [];
    const almacenes = [];
    try { if (window.localStorage) almacenes.push(['localStorage', window.localStorage]); } catch (e) {}
    try { if (window.sessionStorage) almacenes.push(['sessionStorage', window.sessionStorage]); } catch (e) {}
    for (const par of almacenes) {
        const s = par[1];
        const claves = [];
        try { for (let i = 0; i < s.length; i++) claves.push(s.key(i)); } catch (e) { continue; }
        for (const k of claves) {
            if (!k || !CLAVE.test(String(k).toLowerCase())) continue;
            let v = '';
            try { v = String(s.getItem(k) || '').trim(); } catch (e) { continue; }
            if (!v || v.length > 12 || !VALOR.test(v.toLowerCase())) continue;
            try { s.removeItem(k); borradas.push(par[0] + '.' + k + '=' + v); } catch (e) {}
        }
    }
    return borradas;
}"""

# Id seguro para usar detrás de `#` sin escapar. Los ids que no lo cumplan se pulsan
# por posición, no con un selector.
_ID_SIMPLE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def _pestana_fallida(s: dict) -> bool:
    """Indica si una pestaña está rota: no se pudo pulsar, no abrió su sección, o no cambió nada
    visible sin estar ya activa.

    Sin saber qué sección controla, es un límite de la auditoría, no un fallo.
    """
    if not s.get("clic_ok"):
        return True
    if s.get("seccion_id"):
        return not s.get("visible")
    return not (s.get("cambio") or s.get("ya_activa"))


async def _auto_login_demo(page) -> None:
    """Entra por el acceso rápido si la interfaz presenta el login RBAC de demo."""
    try:
        login_overlay = await page.query_selector("#overlay-login:not(.hidden)")
        if login_overlay:
            btn_admin = await page.query_selector("button[onclick*=\"accesoRapidoRol('admin'\"]")
            if btn_admin:
                await btn_admin.click()
                await asyncio.sleep(0.6)
    except Exception:
        pass


async def _h_inspect_web(ctx: ToolContext) -> str:
    """Abre y audita una aplicación web en el navegador de Atlas (Playwright)."""
    url = ctx.arg("url") or ""
    if not url:
        return "[ERROR] Debes proporcionar una URL a inspeccionar (ej: 'http://localhost:5000')."

    if not url.startswith(("http://", "https://", "file://")):
        url = f"http://{url}"

    goal = ctx.arg("goal") or ""
    take_screenshot = bool(ctx.arg("take_screenshot", True))
    screenshot_target = ctx.arg("screenshot_target") or "captura_interfaz.png"
    wait_seconds = _numero(ctx, "wait_seconds", 2.0, minimo=0.0)
    headless_mode = bool(ctx.arg("headless", True))  # Por defecto silencioso / en background
    # Si está apagado, la auditoría solo mira la primera pantalla: los botones se cuentan pero no
    # se pulsan.
    click_sections = bool(ctx.arg("click_sections", True))

    controller = getattr(ctx.orch, "controller", None)
    if controller is None:
        try:
            from browser.web_controller import WebController
            controller = WebController()
            ctx.orch.controller = controller
        except Exception as e_ctrl:
            return f"[ERROR] No se pudo inicializar WebController: {e_ctrl}"

    try:
        if not controller.page or controller.page.is_closed():
            # Sin `entorno`, el controlador decide solo: una misión del servidor podía abrir Chrome
            # en la PC del usuario. El entorno se toma del nodo de la misión.
            entorno_web = None
            try:
                from core.entorno import entorno_para_navegacion
                nodo_mision = getattr(ctx.orch, "remote_node", None)
                entorno_web = (entorno_para_navegacion(nodo=nodo_mision)[0] if nodo_mision is not None
                               else entorno_para_navegacion("vps")[0])
            except Exception:
                entorno_web = None
            await controller.start(headless=headless_mode, entorno=entorno_web)
    except Exception as e_start:
        return f"[ERROR] No se pudo iniciar el navegador para inspección: {e_start}"

    page = controller.page
    if not page or page.is_closed():
        return "[ERROR] No hay una página activa disponible en el navegador."

    # Limpiar diagnósticos previos para auditar sólo esta carga
    if hasattr(controller, "errores_consola_recientes"):
        controller.errores_consola_recientes.clear()

    modo_str = "en segundo plano (headless)" if getattr(controller, "headless", True) else "gráfico visible"
    console.print(f"[bold cyan]🌐 [Navegador]: Inspeccionando {modo_str} {url}...[/bold cyan]")
    try:
        if page and not page.is_closed() and page.url.split("?")[0] == url.split("?")[0]:
            try:
                await page.reload(wait_until="load", timeout=15000)
            except Exception:
                await page.goto(url, wait_until="load", timeout=20000)
        else:
            await page.goto(url, wait_until="load", timeout=20000)
    except Exception as e_nav:
        if url.lower().startswith("file:"):
            sugerencia = (
                "💡 Sugerencia: `file:///` necesita la ruta ABSOLUTA del archivo "
                "('file:///C:/proyectos/web/index.html', 'file:///home/usuario/web/index.html'). "
                "Comprueba con `list_directory` que el archivo existe y reintenta con la ruta completa."
            )
        else:
            sugerencia = (
                "💡 Sugerencia: si el proyecto tiene servidor, arráncalo en segundo plano con "
                "`execute_command(command='...', run_in_background=True)` y comprueba que escucha en ese puerto. "
                "Si es una página ESTÁTICA (sólo HTML/CSS/JS en disco) NO levantes ningún servidor: audítala "
                "abriendo el archivo directamente, con `inspect_web(url='file:///<ruta absoluta>/index.html')`."
            )
        return (
            f"❌ [FALLO AL ABRIR LA PÁGINA]\n"
            f"No se pudo abrir '{url}': {e_nav}\n\n"
            f"{sugerencia}"
        )

    await _auto_login_demo(page)

    # Preferencias de tema borradas, para el informe. Si no se pueden leer, la lista queda vacía.
    tema_heredado = []
    try:
        tema_heredado = list(await page.evaluate(_JS_TEMA_HEREDADO) or [])
    except Exception:
        tema_heredado = []
    if tema_heredado:
        try:
            await page.reload(wait_until="load", timeout=15000)
            await asyncio.sleep(0.2)
            # La recarga tira el login de demostración: se vuelve a entrar.
            await _auto_login_demo(page)
        except Exception:
            pass


    await asyncio.sleep(max(1.0, min(wait_seconds, 15.0)))

    try:

        titulo = await page.title()
    except Exception:
        titulo = "Sin título"

    todos_los_logs = list(getattr(controller, "errores_consola_recientes", []))
    errores_js_criticos = []
    avisos_red = []

    for err in todos_los_logs:
        err_str = str(err)
        es_red_o_aviso = any(pat in err_str for pat in [
            "net::ERR_NAME_NOT_RESOLVED",
            "net::ERR_CONNECTION_REFUSED",
            "net::ERR_INTERNET_DISCONNECTED",
            "net::ERR_BLOCKED_BY_CLIENT",
            "Failed to load resource",
            "petición fallida",
            "favicon.ico",
            "consola warning"
        ])
        if es_red_o_aviso:
            avisos_red.append(err_str)
        else:
            errores_js_criticos.append(err_str)

    errores_consola = errores_js_criticos

    # Auditoría integral: textos, botones, formularios, responsive (desbordamiento) e imágenes rotas
    info_dom = {
        "h1s": [], "botones": [], "tablas": 0, "formularios": 0, "inputs": 0,
        "bodyVacio": False, "imagenesRotas": [], "secciones": [],
        "seccionesTotal": 0, "seccionesHuecas": []
    }
    try:
        resumen_js = """() => {
            const seRenderiza = (el) => {
                try {
                    if (typeof el.checkVisibility === 'function') {
                        return el.checkVisibility({ opacityProperty: false, visibilityProperty: false });
                    }
                } catch (e) { }
                return el.getClientRects().length > 0 || el.offsetParent !== null;
            };
            const h1s = Array.from(document.querySelectorAll('h1, h2')).map(h => h.innerText.trim()).filter(Boolean);
            const bodyText = document.body ? document.body.innerText.trim() : '';
            const bodyVacio = bodyText.length < 25;

            const botones = Array.from(document.querySelectorAll('button, input[type="submit"], a.btn, [role="button"]'))
                .map(b => b.innerText.trim() || b.value || b.getAttribute('aria-label') || b.id || 'botón')
                .slice(0, 15);
            const tablas = document.querySelectorAll('table').length;
            const formularios = document.querySelectorAll('form').length;
            const inputs = document.querySelectorAll('input, select, textarea').length;

            const imagenes = Array.from(document.querySelectorAll('img'));
            // Rota es la que el navegador INTENTO cargar y no pudo. Sin el
            // `img.complete` tambien se denunciaba a las que todavia no ha
            // intentado: las 3 "imagenes rotas" de landing_page_biblioteca son
            // avatares con `loading="lazy"` debajo del pliegue, y a los 6 s
            // seguian con complete=false y naturalWidth=0 aunque su hueco se
            // pinta a 48 px. Iban a `anomalias`, o sea que BLOQUEABAN `done`
            // por un fallo inexistente, y encima volcaban ~700 caracteres de
            // data-URI en el informe que lee el modelo.
            const imagenesRotas = imagenes.filter(img => {
                const s = img.getAttribute('src') || img.src || '';
                return s && img.complete && (img.naturalWidth === 0 || img.naturalHeight === 0);
            }).map(img => (img.getAttribute('src') || img.src || 'imagen').slice(0, 80));
            // Las diferidas que no han entrado nunca en pantalla no se juzgan;
            // se cuentan para que el informe no las de por buenas en silencio.
            const imagenesDiferidas = imagenes.filter(img => !img.complete).length;

            // Las secciones ya se recorrian; lo que no se hacia era JUZGAR si
            // dentro hay algo. Va en este MISMO evaluate a proposito: cada viaje
            // al navegador cuesta 70 ms de mediana, y esto anade 0,4 ms de
            // mediana (1,1 ms en la mas cargada) medido sobre 18 paginas de
            // `workspace/`, en las que marca UNA seccion: el `<main>` vacio
            // de 1172x765 px de capacitacion_cale.
            const RELLENO = /lorem ipsum|dolor sit amet|consectetur adipis/i;
            const PROMESA = /pr[oó]ximamente|coming soon|en construcci[oó]n|under construction/i;
            const nombreSec = (el) => el.tagName.toLowerCase()
                + (el.id ? '#' + el.id : (el.className ? '.' + String(el.className).trim().split(' ')[0] : ''));
            const secciones = [];
            const vistasSec = new Set();
            const huecasEl = [];
            for (const elSec of document.querySelectorAll('header, nav, main, section, footer, aside, .card, .dashboard, .container')) {
                const nSec = nombreSec(elSec);
                if (vistasSec.has(nSec)) continue;
                vistasSec.add(nSec);
                if (secciones.length < 12) secciones.push(nSec);
                const csSec = getComputedStyle(elSec);
                if (csSec.display === 'none' || csSec.visibility === 'hidden' || csSec.opacity === '0') continue;
                // Lo que se declara decorativo no se juzga como contenido. Medido:
                // `aside.hero__visual` de landing_page_biblioteca es una pila de
                // libros dibujada en CSS pura -- 616x280 px, cero texto, cero
                // imagenes -- y lleva aria-hidden="true". Sin esta linea era una
                // denuncia falsa en una pagina que esta bien.
                if (elSec.getAttribute('aria-hidden') === 'true') continue;
                const rolSec = (elSec.getAttribute('role') || '').toLowerCase();
                if (rolSec === 'presentation' || rolSec === 'none') continue;
                const rSec = elSec.getBoundingClientRect();
                // Si no ocupa sitio en pantalla no hay agujero que ver: un
                // envoltorio colapsado no es una seccion mal acabada.
                if (rSec.width < 40 || rSec.height < 40) continue;
                const txtSec = (elSec.innerText || '').trim();
                const palabrasSec = txtSec ? txtSec.split(/\\s+/).filter(Boolean).length : 0;
                let motivoSec = '';
                if (RELLENO.test(txtSec)) {
                    motivoSec = 'texto de relleno sin escribir (lorem ipsum)';
                } else if (palabrasSec <= 12 && PROMESA.test(txtSec)) {
                    // Solo cuando la promesa ES la seccion entera: una agenda de
                    // verdad puede decir "Proximamente" entre 200 palabras.
                    motivoSec = 'no tiene contenido, solo la promesa de que lo habra';
                } else if (palabrasSec === 0
                        && elSec.querySelectorAll('img, svg, video, canvas, picture, iframe').length === 0
                        && elSec.querySelectorAll('button, input, select, textarea, a[href]').length === 0) {
                    motivoSec = Math.round(rSec.width) + 'x' + Math.round(rSec.height)
                        + ' px sin texto, sin imagen y sin controles';
                }
                // Dos reglas que SE PROBARON Y SE QUITARON, medidas sobre esas
                // paginas: buscar la marca TODO sin distinguir mayusculas caza la
                // palabra española "todo" (4 denuncias falsas de 4: el "Todo el
                // calculo" de cybersecurity_os, el "todo lo que debes saber" del
                // blog), y "solo iconos sin palabras" solo cazaba
                // el nav de red_social_facebook, cuyos botones SI llevan etiqueta
                // en `title`. Una comprobacion que salta cuando no debe se ignora
                // a los dos dias.
                if (motivoSec) huecasEl.push({el: elSec, n: nSec, motivo: motivoSec});
            }
            // Un `main` que contiene una seccion hueca no se denuncia dos veces:
            // se nombra la mas honda, que es la que hay que arreglar.
            const seccionesHuecas = huecasEl
                .filter(h => !huecasEl.some(o => o !== h && h.el.contains(o.el)))
                .map(h => h.n + ' (' + h.motivo + ')')
                .slice(0, 6);
            const seccionesTotal = vistasSec.size;

            // Detección de ausencia de estilos CSS (página cruda, blanca o rota por fallo de CDN)
            let sinEstilosCss = false;
            let motivoSinEstilos = '';
            const styleSheets = Array.from(document.styleSheets);
            const bodyComputed = window.getComputedStyle(document.body);
            const bodyFont = bodyComputed ? (bodyComputed.fontFamily || '') : '';
            const tieneTailwind = typeof window.tailwind !== 'undefined';
            
            let tieneReglasLocales = false;
            for (const s of styleSheets) {
                try {
                    if (s.cssRules && s.cssRules.length > 5) {
                        tieneReglasLocales = true;
                        break;
                    }
                } catch(e) { }
            }

            // Se mira la PRIMERA familia de la pila, no si el texto entero
            // contiene 'serif': `Inter, -apple-system, ..., sans-serif` CONTIENE
            // 'serif', y por eso landing_page_biblioteca --que va vestida-- se
            // denunciaba sola al abrirla por file:///. Y `tieneReglasLocales` no
            // puede desmentirlo: sobre file:/// leer `cssRules` de cualquier hoja
            // externa lanza SecurityError, cargue o no cargue, asi que alli
            // siempre vale false. Lo que de verdad distingue una pagina sin
            // estilos es que el navegador se haya quedado en su fuente por
            // defecto. Medido: con estilos 'inter'; sin hoja o con la hoja rota,
            // '"times new roman"' en los dos casos.
            const primeraFuente = bodyFont.split(',')[0].trim().toLowerCase()
                .split('"').join('').split("'").join('');
            const esFuentePorDefecto = primeraFuente === 'times new roman'
                || primeraFuente === 'times' || primeraFuente === 'serif';
            if (!tieneTailwind && !tieneReglasLocales && styleSheets.length === 0) {
                sinEstilosCss = true;
                motivoSinEstilos = 'Cero hojas de estilo cargadas y sin Tailwind (HTML crudo sin diseño)';
            } else if (!tieneTailwind && !tieneReglasLocales && esFuentePorDefecto) {
                sinEstilosCss = true;
                motivoSinEstilos = 'El cuerpo se sigue viendo con la fuente por defecto del navegador: la hoja CSS no llegó a aplicarse (CDN caído o falta el archivo local)';
            }

            // Comprobar si elementos con clase 'hidden' están visibles en pantalla (falla crítica de CSS)
            const elementosHiddenVisibles = Array.from(document.querySelectorAll('.hidden')).filter(el => {
                const cls = (el.className && typeof el.className === 'string') ? el.className : '';
                // Omitir si usa modificadores responsivos de Tailwind intencionales (ej: lg:flex, md:block, sm:inline)
                if (/(sm|md|lg|xl|2xl):(flex|block|inline|grid)/.test(cls)) return false;
                const comp = window.getComputedStyle(el);
                return comp && comp.display !== 'none';
            }).length;

            // ── Lo que se puede comprobar sin mirar la captura ──────────────
            // El agente es ciego: al modelo solo le llegan el titulo y los KB
            // de la imagen. Todo esto se mide aqui, en el MISMO evaluate, para
            // no pagar otro viaje al navegador (mediana medida: 70 ms).
            const rgba = (c) => {
                const m = String(c).match(/[\\d.]+/g);
                if (!m || m.length < 3) return null;
                return [parseFloat(m[0]), parseFloat(m[1]), parseFloat(m[2]),
                        m.length > 3 ? parseFloat(m[3]) : 1];
            };
            const sobre = (a, b) => [
                a[0] * a[3] + b[0] * (1 - a[3]),
                a[1] * a[3] + b[1] * (1 - a[3]),
                a[2] * a[3] + b[2] * (1 - a[3]), 1];
            const lumRel = (c) => {
                const f = (v) => { v = v / 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
                return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]);
            };
            const nom = (el) => el.tagName.toLowerCase()
                + (el.id ? '#' + el.id : '')
                + (!el.id && typeof el.className === 'string' && el.className.trim()
                    ? '.' + el.className.trim().split(' ')[0] : '');
            // Fondo REAL: apila las capas hasta la primera opaca y las compone.
            // Sin componer el alfa, un `background: rgba(oro, .12)` sobre pagina
            // oscura se leia como oro macizo y el texto dorado encima daba
            // 1.00:1 -- 21 acusaciones falsas en las 6 paginas medidas del
            // workspace, 0 despues. Si por el camino hay imagen o degradado no
            // se puede saber el color: null, y ese elemento no se juzga.
            const fondoDe = (el) => {
                const capas = [];
                for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
                    const cs = getComputedStyle(n);
                    if (cs.backgroundImage && cs.backgroundImage !== 'none') return null;
                    const c = rgba(cs.backgroundColor);
                    if (!c || c[3] < 0.004) continue;
                    capas.push(c);
                    if (c[3] > 0.995) break;
                }
                let base = [255, 255, 255, 1];
                if (!capas.length) return base;
                if (capas[capas.length - 1][3] > 0.995) base = capas.pop();
                for (let i = capas.length - 1; i >= 0; i--) base = sobre(capas[i], base);
                return base;
            };
            const razon = (a, b) => (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);

            let textoInvisible = 0, textoContrasteBajo = 0, textoTapado = 0;
            let textoExaminado = 0, textoNoJuzgado = 0;
            const invisEj = [], bajoEj = [], tapEj = [];
            const anchoV = window.innerWidth, altoV = window.innerHeight;
            for (const el of document.querySelectorAll('body *')) {
                // Solo elementos con texto PROPIO: si no, el mismo parrafo se
                // cuenta una vez por cada contenedor que lo envuelve.
                const propio = Array.from(el.childNodes).filter(n => n.nodeType === 3)
                    .map(n => n.nodeValue.trim()).join(' ').trim();
                if (propio.length < 3) continue;
                const cs = getComputedStyle(el);
                if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) < 0.1) continue;
                const r = el.getBoundingClientRect();
                if (r.width < 4 || r.height < 4) continue;
                textoExaminado++;

                // Texto pintado con un degradado (`background-clip: text`): su
                // `color` es transparente a proposito y no dice nada.
                const relleno = cs.webkitTextFillColor || cs.color;
                const clip = (cs.backgroundClip || cs.webkitBackgroundClip || '');
                const ct = rgba(relleno);
                const fondo = (clip.indexOf('text') >= 0 || !ct || ct[3] < 0.05) ? null : fondoDe(el);
                if (!fondo) {
                    textoNoJuzgado++;
                } else {
                    const cr = razon(lumRel(sobre(ct, fondo)), lumRel(fondo));
                    if (cr < 1.5) {
                        textoInvisible++;
                        if (invisEj.length < 3) invisEj.push(nom(el) + ' (' + cr.toFixed(2) + ':1)');
                    } else if (cr < 3.0 && parseFloat(cs.fontSize) < 24) {
                        textoContrasteBajo++;
                        if (bajoEj.length < 3) bajoEj.push(nom(el) + ' (' + cr.toFixed(1) + ':1)');
                    }
                }

                // Tapado: en el centro del texto manda otro elemento que no es
                // ni el mismo ni pariente suyo. Solo dentro de la ventana.
                const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                if (cx > 1 && cy > 1 && cx < anchoV - 1 && cy < altoV - 1) {
                    const encima = document.elementFromPoint(cx, cy);
                    if (encima && encima !== el && !el.contains(encima) && !encima.contains(el)) {
                        textoTapado++;
                        if (tapEj.length < 3) tapEj.push(nom(el) + ' <- ' + nom(encima));
                    }
                }
            }

            let fuentesFallidas = [];
            try {
                for (const f of document.fonts) if (f.status === 'error') fuentesFallidas.push(f.family);
            } catch (e) { }
            fuentesFallidas = fuentesFallidas.filter((v, i, a) => a.indexOf(v) === i).slice(0, 4);

            // Imagenes que ocupan 0x0 px ESTANDO PUESTAS EN PANTALLA.
            //
            // El filtro miraba `getComputedStyle(i).display !== 'none'` sobre la
            // PROPIA imagen, y eso no sirve: `display:none` no baja al estilo
            // calculado de los hijos. Una imagen dentro de `.hidden` sigue
            // diciendo `display: block` y mide 0x0 porque su padre no se pinta,
            // no porque este rota.
            //
            // Coste medido: la imagen de la pestana del simulador
            // --cerrada al cargar, como debe estar-- se denuncio en tres
            // auditorias seguidas, bloqueo `done` y obligo al agente a SACARLA
            // DE SU SITIO e inventarse una seccion nueva para que se viera. Le
            // deformamos el diseno para contentar a una comprobacion rota.
            const imagenesColapsadas = imagenes.filter(i => {
                if (!seRenderiza(i)) return false;
                const ri = i.getBoundingClientRect();
                return ri.width < 1 || ri.height < 1;
            }).map(i => (i.getAttribute('src') || 'img').slice(-40)).slice(0, 4);

            // Enlaces que no llevan a ninguna parte. La habilidad de diseno los
            // prohibe expresamente (§8) y hasta hoy se recogian sin mirarlos.
            const muertos = Array.from(document.querySelectorAll('a[href]')).filter(a => {
                const h = (a.getAttribute('href') || '').trim();
                return h === '#' || h === '' || h.indexOf('javascript:void') === 0 || h === 'javascript:;';
            });
            const enlacesMuertosEj = muertos.map(a => (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 22))
                .filter(Boolean).slice(0, 5);

            const fondoBody = fondoDe(document.body);

            return {
                h1s,
                bodyVacio,
                caracteresTexto: bodyText.length,
                textoVisible: bodyText.slice(0, 60000),
                botones,
                tablas,
                formularios,
                inputs,
                totalImagenes: imagenes.length,
                imagenesDiferidas,
                imagenesRotas: imagenesRotas.slice(0, 5),
                secciones,
                seccionesTotal,
                seccionesHuecas,
                sinEstilosCss,
                motivoSinEstilos,
                elementosHiddenVisibles,
                textoExaminado, textoNoJuzgado,
                textoInvisible, invisEj,
                textoContrasteBajo, bajoEj,
                textoTapado, tapEj,
                fuentesFallidas,
                imagenesColapsadas,
                enlacesMuertos: muertos.length,
                enlacesMuertosEj,
                totalEnlaces: document.querySelectorAll('a[href]').length,
                luminanciaFondo: fondoBody ? Math.round(lumRel(fondoBody) * 1000) / 1000 : null
            };
        }"""
        info_dom = await page.evaluate(resumen_js)
    except Exception:
        pass

    # Mide el borde derecho real en cada ancho: `scrollWidth` no sirve, porque `overflow-x: hidden`
    # en el body lo anula.
    medidas_ancho = []
    viewport_original = page.viewport_size
    try:
        if viewport_original:
            alto_v = viewport_original.get("height", 900)
            for ancho_px in _ANCHOS_RESPONSIVE:
                await page.set_viewport_size({"width": ancho_px, "height": alto_v})
                # set_viewport_size deja el diseño recalculado antes del siguiente evaluate.
                # Se esperan 20 ms porque asyncio.sleep no baja de 16 ms en Windows.
                await asyncio.sleep(0.02)
                medidas_ancho.append(await page.evaluate(_JS_ANCHO))
        else:
            # Con ventana visible (`no_viewport`) no se cambia el ancho: desligaría la
            # página de la ventana del usuario. Solo se mide el ancho actual.
            medidas_ancho.append(await page.evaluate(_JS_ANCHO))
    except Exception as e_resp:
        console.print(f"[yellow]⚠️ No se pudo auditar el responsive por anchos: {e_resp}[/yellow]")
    finally:
        if viewport_original:
            try:
                await page.set_viewport_size(viewport_original)
                await asyncio.sleep(0.02)
            except Exception:
                pass

    ruta_screenshot_guardada = None
    if take_screenshot:
        try:
            screenshot_path = ctx.orch._resolve_path(screenshot_target)
            screenshot_target, screenshot_path = _sin_pisar_en_solo_lectura(
                ctx.orch, screenshot_target, screenshot_path)
            from browser.watchdogs.screenshot_watchdog import ScreenshotWatchdog
            watchdog = next((w for w in getattr(controller, "watchdogs", []) if isinstance(w, ScreenshotWatchdog)), None)
            if not watchdog:
                watchdog = ScreenshotWatchdog(controller)

            screenshot_bytes = await watchdog.take_screenshot(
                page=page,
                full_page=True,
                with_som=False,
                path=screenshot_path,
                escala=2.0
            )
            if screenshot_bytes:
                ruta_screenshot_guardada = screenshot_target
                _record(ctx.orch, "record_file_write")
                gui = (
                    (getattr(ctx.orch, "_chat_gui", None)() if hasattr(ctx.orch, "_chat_gui") else None)
                    or getattr(ctx.orch, "gui", None)
                    or getattr(getattr(ctx.orch, "api", None), "gui", None)
                )
                if gui and hasattr(gui, "append_chat_signal"):
                    try:
                        gui.append_chat_signal.emit("image", screenshot_path)
                    except Exception:
                        pass
        except Exception as e_ss:
            console.print(f"[yellow]⚠️ No se pudo tomar captura de pantalla: {e_ss}[/yellow]")

    resumen_secciones = []
    if click_sections:
        try:
            tabs_info = await page.evaluate(_JS_PESTANAS)

            if tabs_info:
                from browser.watchdogs.screenshot_watchdog import ScreenshotWatchdog
                watchdog = next((w for w in getattr(controller, "watchdogs", []) if isinstance(w, ScreenshotWatchdog)), None)
                if not watchdog:
                    watchdog = ScreenshotWatchdog(controller)

                # Si no se puede crear la carpeta de capturas, las pestañas se auditan igual, sin
                # fotos.
                dir_secciones = ctx.orch._resolve_path("atlas_cache/auditor_secciones")
                try:
                    os.makedirs(dir_secciones, exist_ok=True)
                except Exception as e_dir:
                    console.print(f"[yellow]⚠️ Sin carpeta para las capturas de sección ({e_dir}); "
                                  f"se auditan las pestañas sin foto.[/yellow]")
                    dir_secciones = ""
                for idx_sec, tab in enumerate(tabs_info, 1):
                    id_tab = tab.get("id") or ""
                    sel_boton = f"#{id_tab}" if id_tab and _ID_SIMPLE.match(id_tab) else ""
                    btn_el = await page.query_selector(sel_boton) if sel_boton else None
                    if btn_el is None and tab.get("origen"):
                        hermanos = await page.query_selector_all(tab["origen"])
                        idx_en_selector = int(tab.get("indice") or 0)
                        if 0 <= idx_en_selector < len(hermanos):
                            btn_el = hermanos[idx_en_selector]
                    if not btn_el:
                        continue
                    datos_med = {
                        "targetId": tab.get("targetSec") or "",
                        "selBoton": sel_boton,
                        "origen": tab.get("origen") or "",
                        "indice": int(tab.get("indice") or 0),
                    }
                    try:
                        antes_clic = await page.evaluate(_JS_MEDIDA_PESTANA, datos_med)
                    except Exception:
                        antes_clic = {}
                    t0_clic = time.perf_counter()
                    try:
                        await btn_el.click()
                        await asyncio.sleep(0.35)
                        lat_ms = round((time.perf_counter() - t0_clic) * 1000, 1)
                        tras_clic = await page.evaluate(_JS_MEDIDA_PESTANA, datos_med)

                        clean_lbl = "".join(c if c.isalnum() else "_" for c in tab['label'])[:20].strip("_")
                        path_sec = (os.path.join(dir_secciones, f"{idx_sec:02d}_{clean_lbl}.png")
                                    if dir_secciones else None)
                        # La captura va en su propio try: si falla, la pestaña sigue contando como
                        # correcta.
                        if path_sec:
                            try:
                                await watchdog.take_screenshot(page=page, path=path_sec, full_page=False, with_som=False, escala=2.0)
                            except Exception:
                                path_sec = None

                        conocida = bool(tras_clic.get("hay"))
                        cambio = bool(
                            antes_clic.get("cuerpoHuella") != tras_clic.get("cuerpoHuella")
                            or antes_clic.get("cuerpoChars") != tras_clic.get("cuerpoChars")
                        )
                        resumen_secciones.append({
                            "label": tab["label"],
                            "clic_ok": True,
                            # `seccion_id` vacío significa que no se sabe qué sección controla la
                            # pestaña. No se rellena con la primera visible: daría lo mismo para
                            # todas.
                            "seccion_id": tab.get("targetSec") or "",
                            "via": tab.get("via") or "",
                            "sel_boton": sel_boton,
                            "origen": tab.get("origen") or "",
                            "indice": int(tab.get("indice") or 0),
                            "visible": bool(tras_clic.get("visible")) if conocida
                                       else bool(cambio or antes_clic.get("activo")),
                            "chars": int((tras_clic.get("chars") if conocida
                                          else tras_clic.get("cuerpoChars")) or 0),
                            "cuerpo_antes": int(antes_clic.get("cuerpoChars") or 0),
                            "cuerpo_chars": int(tras_clic.get("cuerpoChars") or 0),
                            "cambio": cambio,
                            "ya_activa": bool(antes_clic.get("activo")),
                            "ms": lat_ms,
                            "captura": path_sec
                        })
                    except Exception as e_clic:
                        resumen_secciones.append({
                            "label": tab["label"],
                            "clic_ok": False,
                            "seccion_id": tab.get("targetSec") or "",
                            "via": tab.get("via") or "",
                            "sel_boton": sel_boton,
                            "origen": tab.get("origen") or "",
                            "indice": int(tab.get("indice") or 0),
                            "visible": False,
                            "chars": 0,
                            "cuerpo_antes": 0,
                            "cuerpo_chars": 0,
                            "cambio": False,
                            "ya_activa": False,
                            "ms": 0,
                            "error": str(e_clic)
                        })

                # Segunda pasada, solo si alguna pestaña movió la pantalla. Reintenta hasta cuatro
                # pestañas dudosas: una ya abierta no cambia nada aunque funcione.
                if any(s.get("cambio") for s in resumen_secciones):
                    dudosas = [s for s in resumen_secciones
                               if s.get("clic_ok") and not s.get("seccion_id")
                               and not s.get("cambio") and not s.get("ya_activa")][:4]
                    for s_dud in dudosas:
                        try:
                            datos_re = {"targetId": "", "selBoton": s_dud.get("sel_boton") or "",
                                        "origen": s_dud.get("origen") or "",
                                        "indice": int(s_dud.get("indice") or 0)}
                            el_re = (await page.query_selector(datos_re["selBoton"])
                                     if datos_re["selBoton"] else None)
                            if el_re is None and datos_re["origen"]:
                                hermanos_re = await page.query_selector_all(datos_re["origen"])
                                if 0 <= datos_re["indice"] < len(hermanos_re):
                                    el_re = hermanos_re[datos_re["indice"]]
                            if not el_re:
                                continue
                            antes_re = await page.evaluate(_JS_MEDIDA_PESTANA, datos_re)
                            await el_re.click()
                            await asyncio.sleep(0.35)
                            tras_re = await page.evaluate(_JS_MEDIDA_PESTANA, datos_re)
                            if (antes_re.get("cuerpoHuella") != tras_re.get("cuerpoHuella")
                                    or antes_re.get("cuerpoChars") != tras_re.get("cuerpoChars")):
                                s_dud["cambio"] = True
                                s_dud["visible"] = True
                                s_dud["cuerpo_antes"] = int(antes_re.get("cuerpoChars") or 0)
                                s_dud["cuerpo_chars"] = int(tras_re.get("cuerpoChars") or 0)
                                s_dud["chars"] = int(tras_re.get("cuerpoChars") or 0)
                                s_dud["segunda_vuelta"] = True
                        except Exception:
                            continue
        except Exception as e_tabs:
            console.print(f"[yellow]⚠️ Advertencia en auditoría interactiva de secciones: {e_tabs}[/yellow]")

        # Las capturas de cada sección se envían al chat, con un máximo de 8 para no
        # saturarlo.
        try:
            gui_sec = (
                (getattr(ctx.orch, "_chat_gui", None)() if hasattr(ctx.orch, "_chat_gui") else None)
                or getattr(ctx.orch, "gui", None)
                or getattr(getattr(ctx.orch, "api", None), "gui", None)
            )
            if gui_sec and hasattr(gui_sec, "append_chat_signal"):
                for sec in [s for s in resumen_secciones if s.get("captura")][:8]:
                    if os.path.isfile(sec["captura"]):
                        gui_sec.append_chat_signal.emit("image", sec["captura"])
        except Exception:
            pass

    anomalias = []
    if errores_js_criticos:
        anomalias.append(f"{len(errores_js_criticos)} error(es) crítico(s) de JavaScript en la aplicación")
    if info_dom.get("bodyVacio"):
        anomalias.append("Pantalla en blanco o cuerpo vacío (menos de 25 caracteres renderizados)")
    peor_ancho = max(medidas_ancho, key=lambda m: m.get("fuera", 0)) if medidas_ancho else None
    medida_360 = next((m for m in medidas_ancho if m.get("ancho") == 360), None)
    if peor_ancho and peor_ancho.get("fuera"):
        anomalias.append(
            f"Responsive roto: {peor_ancho['fuera']} elemento(s) se salen de la ventana a "
            f"{peor_ancho['ancho']} px -> {', '.join(peor_ancho.get('fueraEjemplos', [])[:3])}. "
            f"Un `overflow-x: hidden` los esconde, no los arregla."
        )
    if medida_360 and medida_360.get("menuHay") and not medida_360.get("menuAlcanzable"):
        anomalias.append(
            f"Menú móvil inalcanzable: {', '.join(medida_360.get('menuOculto') or ['el disparador de navegación'])} "
            f"está oculto a 360 px, así que en móvil no hay forma de abrir la navegación."
        )
    cajas_cortadas = max((m.get("cajasCortadas", 0) for m in medidas_ancho), default=0)
    if cajas_cortadas:
        ej_cajas = next((m.get("cajasEjemplos", []) for m in medidas_ancho
                         if m.get("cajasCortadas") == cajas_cortadas), [])
        anomalias.append(
            f"{cajas_cortadas} elemento(s) con el contenido saliéndose de su propia caja: {', '.join(ej_cajas[:2])}"
        )
    if info_dom.get("textoInvisible"):
        anomalias.append(
            f"{info_dom['textoInvisible']} bloque(s) de texto del mismo color que su fondo, ilegibles: "
            f"{', '.join(info_dom.get('invisEj', [])[:3])}"
        )
    if info_dom.get("textoTapado"):
        anomalias.append(
            f"{info_dom['textoTapado']} bloque(s) de texto tapados por otro elemento encima: "
            f"{', '.join(info_dom.get('tapEj', [])[:3])}"
        )
    if info_dom.get("fuentesFallidas"):
        anomalias.append(
            f"Fuente(s) declaradas que no llegaron a cargar: {', '.join(info_dom['fuentesFallidas'])}. "
            f"La página se está viendo con la tipografía de respaldo."
        )
    if info_dom.get("imagenesColapsadas"):
        anomalias.append(
            f"{len(info_dom['imagenesColapsadas'])} imagen(es) ocupan 0x0 px en pantalla: "
            f"{info_dom['imagenesColapsadas'][:3]}"
        )
    if info_dom.get("enlacesMuertos"):
        anomalias.append(
            f"{info_dom['enlacesMuertos']} de {info_dom.get('totalEnlaces', 0)} enlaces no llevan a ninguna parte "
            f"(href=\"#\"): {', '.join(info_dom.get('enlacesMuertosEj', [])[:4])}"
        )
    if info_dom.get("imagenesRotas"):
        anomalias.append(f"{len(info_dom['imagenesRotas'])} imagen(es) rota(s) que no cargaron físicamente: {info_dom['imagenesRotas'][:3]}")
    if info_dom.get("sinEstilosCss"):
        anomalias.append(f"Página sin diseño o con estilos caídos: {info_dom.get('motivoSinEstilos', 'Faltan estilos CSS')}. Es obligatorio proveer una hoja CSS local.")
    if info_dom.get("elementosHiddenVisibles", 0) > 0:
        anomalias.append(f"Regla '.hidden' rota o inoperante: {info_dom['elementosHiddenVisibles']} elemento(s) oculto(s) se muestran visibles porque falta '.hidden {{ display: none !important; }}'.")
    if info_dom.get("seccionesHuecas"):
        anomalias.append(
            f"{len(info_dom['seccionesHuecas'])} sección(es) están vacías o con relleno: "
            f"{info_dom['seccionesHuecas'][:3]}. Recorrerlas no basta: cada una tiene que "
            f"llevar dentro texto escrito, una imagen o controles que sirvan."
        )
    if resumen_secciones:
        fallidas = [s['label'] for s in resumen_secciones if _pestana_fallida(s)]
        if fallidas:
            anomalias.append(f"{len(fallidas)} sección(es) fallaron al interactuar o quedaron ocultas: {fallidas}")


    # Lo lee la comprobación de `done`.
    anchos_medidos = " / ".join(str(m.get("ancho")) for m in medidas_ancho) or "el ancho actual"
    if anomalias:
        ctx.orch._unresolved_web_audit = {
            "url": url,
            "anomalias": anomalias,
            "errores_consola": errores_js_criticos
        }
    else:
        ctx.orch._unresolved_web_audit = None

    # Guarda siempre `info_dom` en el orquestador. `_indice_de_lo_entregado` lo usa para contrastar
    # el encargo, y el agente auditado no lo redacta.
    ctx.orch._indice_dom_web = {
        "url": url,
        "caracteres_texto": info_dom.get("caracteresTexto", 0),
        # Texto visible de la página: la puerta de lo pedido (mission_phases) compara
        # lo que se ve, no lo que hay en disco.
        "texto": str(info_dom.get("textoVisible") or "")[:60000],
        "encabezados": list(info_dom.get("h1s") or [])[:6],
        "botones": list(info_dom.get("botones") or [])[:8],
        "secciones": list(info_dom.get("secciones") or [])[:8],
        # Recuento total, sin el recorte a 8: lo usa la puerta de imágenes de mission_phases.
        "secciones_total": int(info_dom.get("seccionesTotal") or 0),
        "formularios": info_dom.get("formularios", 0),
        "inputs": info_dom.get("inputs", 0),
        "tablas": info_dom.get("tablas", 0),
        "imagenes": info_dom.get("totalImagenes", 0),
        "enlaces": info_dom.get("totalEnlaces", 0),
        "cuerpo_vacio": bool(info_dom.get("bodyVacio")),
        "secciones_probadas": [
            {"label": s.get("label"), "visible": bool(s.get("visible")), "chars": s.get("chars", 0)}
            for s in (resumen_secciones or [])[:8]
        ],
    }

    if anomalias:
        susurro_msg = (
            f"[SUSURRO DE NAVEGACIÓN GRÁFICA - AUDITORÍA INTEGRAL]\n"
            f"URL: '{url}' | Objetivo: '{goal or 'Auditoría integral'}'\n"
            f"⚠️ FALLOS DETECTADOS PARA AUTOCURACIÓN:\n"
            + "\n".join(f"  • {a}" for a in anomalias)
            + (f"\n  • Excepciones JS: {errores_js_criticos[:2]}" if errores_js_criticos else "")
            + "\n👉 El navegador se mantiene en pausa con la página abierta. Resuelve los fallos de código con `edit_file_patch` y vuelve a auditar."
        )
    else:
        susurro_msg = (
            f"[SUSURRO DE NAVEGACIÓN GRÁFICA - AUDITORÍA INTEGRAL]\n"
            f"URL: '{url}'\n"
            f"✅ TODO EN ORDEN: nada se sale de la ventana a {anchos_medidos} px, el texto es legible,"
            f" los elementos responden y 0 excepciones JS críticas.\n"
            f"El navegador permanece abierto con la página lista."
        )

    try:
        from rich.panel import Panel
        from rich.markup import escape
        borde = "red" if anomalias else "green"
        console.print(Panel(
            escape(susurro_msg),
            title="🗣️ [bold cyan]Susurro de Navegación Gráfica (Auditoría Integral)[/bold cyan]",
            border_style=borde,
        ))
    except Exception:
        pass

    lineas = [
        f"🌐 [INSPECCIÓN WEB EN VIVO - REPORTE CONSOLIDADO]",
        f"URL: {page.url}",
        f"Título: {titulo}",
    ]
    if ruta_screenshot_guardada:
        lineas.append(f"📸 Captura completa guardada: {ruta_screenshot_guardada}")

    if errores_js_criticos:
        lineas.append("\n🚨 EXCEPCIONES JS / ERRORES DE APLICACIÓN DETECTADOS:")
        for err in errores_js_criticos[:5]:
            lineas.append(f"  - {err}")
    else:
        lineas.append("\n✅ Consola JavaScript limpia (0 excepciones no capturadas ni fallos de código).")

    if avisos_red:
        lineas.append("\n🌐 AVISOS DE RED / RECURSOS EXTERNOS (No bloqueantes):")
        for av in avisos_red[:3]:
            lineas.append(f"  ℹ️ {av}")

    anchos_txt = " / ".join(str(a) for a in _ANCHOS_RESPONSIVE)
    lineas.append(f"\n📐 RESPONSIVE MEDIDO A {anchos_txt} px (borde derecho real de cada elemento):")
    if medidas_ancho:
        for m in medidas_ancho:
            if m.get("fuera"):
                lineas.append(
                    f"  ❌ {m['ancho']:>4} px: {m['fuera']} elemento(s) fuera de la ventana"
                    f" -> {', '.join(m.get('fueraEjemplos', [])[:3])}"
                )
            else:
                extra = f" ({m['adornosFuera']} adorno(s) decorativo(s) ignorado(s))" if m.get("adornosFuera") else ""
                lineas.append(f"  ✅ {m['ancho']:>4} px: todo el contenido cabe{extra}")
        if medida_360 and medida_360.get("menuHay"):
            if medida_360.get("menuAlcanzable"):
                lineas.append("  ✅ Menú móvil: el disparador es alcanzable a 360 px")
            else:
                lineas.append(
                    f"  ❌ Menú móvil: {', '.join(medida_360.get('menuOculto') or ['el disparador'])}"
                    f" está en display:none a 360 px"
                )
    else:
        lineas.append("  ⚠️ No se pudo medir (el navegador no dejó cambiar el ancho de la ventana).")

    _dif = info_dom.get("imagenesDiferidas", 0)
    if info_dom.get("imagenesRotas"):
        lineas.append(f"  ❌ Imágenes rotas: {len(info_dom['imagenesRotas'])} -> {', '.join(info_dom['imagenesRotas'])}")
    else:
        lineas.append(f"  ✅ Imágenes: {info_dom.get('totalImagenes', 0) - _dif} verificadas sin fallos de carga")
    # Va fuera del if/else: dentro del else, una imagen con fallo ocultaría este
    # aviso, y las imágenes diferidas se darían por verificadas sin serlo.
    if _dif:
        lineas.append(f"  ℹ️ {_dif} imagen(es) con `loading=\"lazy\"` siguen fuera de pantalla y sin cargar:"
                      f" esta auditoría NO las ha comprobado.")

    lineas.append("\n🏛️ RESUMEN DOM Y ELEMENTOS:")
    if info_dom.get("h1s"):
        lineas.append(f"  - Encabezados: {', '.join(info_dom['h1s'][:4])}")
    if info_dom.get("botones"):
        lineas.append(f"  - Botones / Acciones detectadas: {', '.join(info_dom['botones'][:6])}")
    if info_dom.get("secciones"):
        lineas.append(f"  - Secciones detectadas: {', '.join(info_dom['secciones'][:6])}")
    _huecas = info_dom.get("seccionesHuecas") or []
    _total_sec = info_dom.get("seccionesTotal", 0)
    if _huecas:
        lineas.append(f"  - ❌ Secciones sin contenido de verdad ({len(_huecas)} de {_total_sec}):")
        for _hueca in _huecas:
            lineas.append(f"      • {_hueca}")
    elif _total_sec:
        lineas.append(
            f"  - ✅ Las {_total_sec} secciones llevan algo dentro (texto escrito, imagen o controles)."
        )
    lineas.append(f"  - Formularios: {info_dom.get('formularios', 0)} | Inputs: {info_dom.get('inputs', 0)} | Tablas: {info_dom.get('tablas', 0)}")

    lineas.append("\n👁️ LEGIBILIDAD Y ACABADO (medido en el DOM, no mirando la captura):")
    lineas.append(
        f"  - Texto invisible (color = fondo): {info_dom.get('textoInvisible', 0)}"
        f" | contraste por debajo de 3:1: {info_dom.get('textoContrasteBajo', 0)}"
        f" | tapado por otro elemento: {info_dom.get('textoTapado', 0)}"
    )
    lineas.append(
        f"    (sobre {info_dom.get('textoExaminado', 0)} bloques con texto propio;"
        f" {info_dom.get('textoNoJuzgado', 0)} no juzgables por ir sobre imagen o degradado)"
    )
    if info_dom.get("bajoEj"):
        lineas.append(f"  - Contraste flojo en: {', '.join(info_dom['bajoEj'][:3])}")
    lum_fondo = info_dom.get("luminanciaFondo")
    if lum_fondo is not None:
        if lum_fondo < 0.5:
            lineas.append(
                f"  - Fondo OSCURO (luminancia {lum_fondo}). El prompt pide fondo CLARO por defecto:"
                f" el oscuro hay que justificarlo por el dominio (seguridad, cine, audio, astronomía, juego)"
                f" o porque lo pidió el usuario."
            )
        else:
            lineas.append(f"  - Fondo claro (luminancia {lum_fondo}).")
    if tema_heredado:
        lineas.append(
            f"  - ⚠️ El tema venía GUARDADO de una interacción anterior, no del CSS de la página"
            f" ({', '.join(tema_heredado[:3])}). Se borró antes de medir, así que la luminancia de"
            f" arriba es la del tema POR DEFECTO. Si en una auditoría anterior salió lo contrario,"
            f" fue por un clic del propio auditor, no por tu código."
        )
    if info_dom.get("enlacesMuertos"):
        lineas.append(
            f"  - ❌ Enlaces muertos: {info_dom['enlacesMuertos']} de {info_dom.get('totalEnlaces', 0)}"
            f" apuntan a `#` y no navegan a ninguna parte"
        )
    elif info_dom.get("totalEnlaces"):
        lineas.append(f"  - ✅ Enlaces: {info_dom['totalEnlaces']} y ninguno apunta a `#`")

    if resumen_secciones:
        lineas.append(f"\n⚡ AUDITORÍA INTERACTIVA DE PESTAÑAS Y SECCIONES ({len(resumen_secciones)} evaluadas):")
        for s in resumen_secciones:
            if not s.get("clic_ok"):
                lineas.append(f"  • [❌ NO SE PUDO PULSAR] {s['label']}"
                              f" ({str(s.get('error', 'sin detalle'))[:90]})")
            elif s.get("seccion_id"):
                estado = "✅ ACTIVA" if s.get("visible") else "❌ FALLO/OCULTA"
                lineas.append(
                    f"  • [{estado}] {s['label']} → #{s['seccion_id']} (por {s.get('via') or 'id'})"
                    f" ({s.get('chars', 0)} caracteres de texto | {s.get('ms', 0)} ms)"
                )
            elif s.get("cambio"):
                # Mismo número de caracteres con contenido distinto: la huella lo detecta, y el
                # aviso lo dice así para que no parezca un error de medida.
                if s.get("cuerpo_antes") == s.get("cuerpo_chars"):
                    detalle_cambio = (
                        f"el texto visible cambió de contenido (sigue midiendo"
                        f" {s.get('cuerpo_chars', 0)} caracteres, pero no es el mismo)"
                    )
                else:
                    detalle_cambio = (
                        f"al pulsarla el texto visible pasó de {s.get('cuerpo_antes', 0)}"
                        f" a {s.get('cuerpo_chars', 0)} caracteres"
                    )
                lineas.append(
                    f"  • [✅ CAMBIA LA PANTALLA] {s['label']}: no se pudo determinar la sección"
                    f" que abre, pero {detalle_cambio} | {s.get('ms', 0)} ms"
                    + (" (se vio al volver a pulsarla: la primera vez ya estaba abierta)"
                       if s.get("segunda_vuelta") else "")
                )
            elif s.get("ya_activa"):
                lineas.append(
                    f"  • [➖ YA ESTABA ACTIVA] {s['label']}: no se pudo determinar la sección que"
                    f" abre y ya venía seleccionada, así que no cambiar nada es lo correcto"
                    f" | {s.get('ms', 0)} ms"
                )
            else:
                lineas.append(
                    f"  • [❌ NO CAMBIA NADA] {s['label']}: no se pudo determinar la sección que"
                    f" abre y, al pulsarla, el texto visible sigue en {s.get('cuerpo_chars', 0)}"
                    f" caracteres | {s.get('ms', 0)} ms"
                )
        _sin_seccion = [s for s in resumen_secciones if s.get("clic_ok") and not s.get("seccion_id")]
        if _sin_seccion:
            lineas.append(
                f"    ({len(_sin_seccion)} de {len(resumen_secciones)} no se pudo determinar la sección"
                f" que gobiernan: no declaran `aria-controls`, `data-target`, `href=\"#id\"` ni"
                f" `onclick`. Eso es un límite del auditor, NO un fallo tuyo: de esas se juzga si"
                f" cambian lo que se ve, no cuánto texto tienen.)"
            )

    if anomalias:
        # Las anomalías van al agente: sin ellas recibiría una orden sin objeto.
        lineas.append("\n⚠️ ACCIÓN REQUERIDA (AUTOCURACIÓN):")
        for _a in anomalias:
            lineas.append(f"  • {_a}")
        lineas.append("La página queda abierta en el navegador. Corrige los fallos de arriba con `edit_file_patch`.")
        lineas.append("Una vez corregidos, llama nuevamente a `inspect_web` para confirmar veredicto limpio antes de llamar a `done`.")
    else:
        lineas.append("\n✨ VEREDICTO: Todo en orden. La aplicación web está operativa, visualmente activa y verificada.")

    _repetida = _nada_ha_cambiado(ctx, url, "auditoria")
    if _repetida:
        lineas.insert(0, _repetida + "\n")

    return "\n".join(lineas)


# Traducción de comandos Unix a PowerShell

def _citar(token: str) -> str:
    """Entrecomilla una ruta para PowerShell, aunque no tenga espacios.

    En una tubería, un token desnudo se ejecuta como comando y la ruta se pierde en silencio. Las
    variables no se entrecomillan.
    """
    if token.startswith(("'", '"', "$", "%")):
        return token
    return "'" + token.replace("'", "''") + "'"


def expandir_llaves(texto: str):
    """Expande `a/{b,c}` en `a/b` y `a/c`, con anidamiento.

    Devuelve `None` si las llaves no cierran.
    """
    abre = texto.find("{")
    if abre == -1:
        # Un `}` sin `{` que lo abra es sintaxis rota, no una ruta.
        return None if "}" in texto else [texto]

    profundidad, cierra = 0, -1
    for i in range(abre, len(texto)):
        if texto[i] == "{":
            profundidad += 1
        elif texto[i] == "}":
            profundidad -= 1
            if profundidad == 0:
                cierra = i
                break
    if cierra == -1:
        return None

    prefijo, cuerpo, sufijo = texto[:abre], texto[abre + 1:cierra], texto[cierra + 1:]

    alternativas, actual, profundidad = [], "", 0
    for c in cuerpo:
        if c == "{":
            profundidad += 1
        elif c == "}":
            profundidad -= 1
        if c == "," and profundidad == 0:
            alternativas.append(actual)
            actual = ""
        else:
            actual += c
    alternativas.append(actual)

    resultado = []
    for alt in alternativas:
        expandidas = expandir_llaves(prefijo + alt + sufijo)
        if expandidas is None:
            return None
        resultado.extend(expandidas)
    return resultado


def _rutas_del_comando(argumentos: str):
    """Separa las rutas de `a b c` (Unix), `a, b, c` (PowerShell) o `a/{b,c}` (bash).

    Devuelve `None` si las llaves están mal formadas. Una ruta con coma literal se parte.
    """
    rutas = []
    for token in iter_tokens(argumentos):
        if token.startswith("-"):
            continue
        if "{" in token or "}" in token:
            expandidas = expandir_llaves(token)
            if expandidas is None:
                return None
            rutas.extend(_citar(p) for p in expandidas if p.strip())
            continue
        for parte in token.split(","):
            parte = parte.strip()
            if parte:
                rutas.append(_citar(parte))
    return rutas


_MKDIR_RE = re.compile(r'^\s*mkdir\s+(?:-p\s+)?(?P<args>[^;|&><]+?)\s*$', re.IGNORECASE)
_TOUCH_RE = re.compile(r'^\s*touch\s+(?P<args>[^;|&><]+?)\s*$', re.IGNORECASE)


def _traducir_mkdir(cmd: str):
    """`mkdir -p a b c` → `New-Item -ItemType Directory -Force`: crea los padres y no falla si
    existen.

    El `mkdir` de PowerShell no tiene `-p` y falla si alguna ruta ya existe.
    """
    m = _MKDIR_RE.match(cmd)
    if not m:
        return None
    rutas = _rutas_del_comando(m.group("args"))
    if not rutas:
        return None  # incluye llaves mal formadas: mejor que falle a la vista
    return (
        f"New-Item -ItemType Directory -Force {', '.join(rutas)} | Out-Null",
        "`mkdir -p` no existe en PowerShell y su `mkdir` falla si la carpeta ya existe.",
    )


def _traducir_touch(cmd: str):
    """`touch a.txt` crea el archivo solo si no existe. `New-Item -Force` lo vaciaría si ya tenía
    contenido.
    """
    m = _TOUCH_RE.match(cmd)
    if not m:
        return None
    rutas = _rutas_del_comando(m.group("args"))
    if not rutas:
        return None  # incluye llaves mal formadas: mejor que falle a la vista
    # `-Force` solo se aplica cuando el archivo no existe, así que no puede vaciar
    # nada. Crea los directorios padre que falten.
    return (
        f"{', '.join(rutas)} | ForEach-Object {{ if (-not (Test-Path $_)) "
        f"{{ New-Item -ItemType File -Force $_ | Out-Null }} }}",
        "`touch` no crea carpetas ni debe vaciar archivos ya existentes.",
    )


_CD_RE = re.compile(r'^\s*(?:cd|chdir|sl|Set-Location)\s+(?P<ruta>\S.*?)\s*$', re.IGNORECASE)


def _corregir_cd(cmd: str):
    """`cd C:\\ruta con espacios` → `Set-Location 'C:\\ruta con espacios'`.

    Sin comillas, PowerShell trata cada trozo como un argumento. `cd` admite una sola ruta, así
    que se puede entrecomillar entera.
    """
    m = _CD_RE.match(cmd)
    if not m:
        return None
    ruta = m.group("ruta")
    if " " not in ruta:
        return None  # sin espacios no hay nada que desambiguar
    if ruta.startswith(("-", "/")) or '"' in ruta or "'" in ruta:
        return None  # lleva parámetros o comillas propias: no es una ruta desnuda
    return (
        f"Set-Location {_citar(ruta)}",
        "una ruta con espacios sin comillas se parte en varios argumentos y el `cd` no llega a moverse.",
    )


_NOOP_RE = re.compile(r'^\s*(?:true|:)\s*$')


def _traducir_noop(cmd: str):
    """`true` se traduce a una sentencia que siempre tiene éxito, para el modismo `|| true`."""
    if not _NOOP_RE.match(cmd):
        return None
    return ("$true | Out-Null", "`true` es el no-op de bash; PowerShell no lo tiene.")


# En PowerShell 5.1, `curl` y `wget` son alias de `Invoke-WebRequest`. `curl.exe` salta el alias y
# usa el programa real.
_ALIAS_RE = re.compile(r'^\s*(curl|wget)(?=\s|$)', re.IGNORECASE)


def _escapar_comillas_para_nativo(cmd: str):
    """Escapa las comillas dobles de los argumentos para que PowerShell 5.1 no las quite al llamar a
    un nativo.

    Solo para ejecutables reales (`shutil.which`); en un cmdlet dejaría barras literales.
    """
    programa = cmd.split(None, 1)[0] if cmd.split() else ""
    if not programa or not shutil.which(programa):
        return None

    salida = []
    dentro_de_simples = False
    escapadas = 0
    anterior = ""
    for ch in cmd:
        if ch == "'":
            dentro_de_simples = not dentro_de_simples
        elif ch == '"' and dentro_de_simples and anterior != "\\":
            salida.append("\\")
            escapadas += 1
        salida.append(ch)
        anterior = ch

    if not escapadas:
        return None
    return (
        "".join(salida),
        "PowerShell se come las comillas dobles al pasar un argumento a un programa "
        "nativo; escapadas con `\\\"` para que el JSON llegue entero.",
    )


def _aviso_de_acentos_hacia_nativo(cmd: str):
    """Avisa de que los acentos de un argumento se degradan al pasar a un ejecutable en PowerShell
    5.1.

    Ni `$OutputEncoding` ni `chcp 65001` lo evitan: para JSON, usar `-d '@archivo.json'`.
    """
    if all(ord(ch) < 128 for ch in cmd):
        return None
    programa = cmd.split(None, 1)[0] if cmd.split() else ""
    if not programa or not shutil.which(programa):
        return None  # Un cmdlet recibe la cadena nativa, sin traducir.
    return (
        "El argumento lleva caracteres no ASCII y PowerShell los degrada a la página "
        "de códigos del sistema al pasarlos a un programa nativo: el texto llega "
        "corrompido y la cadena se corta en el primer acento. Escribe el cuerpo en un "
        "archivo UTF-8 y pásalo por referencia — "
        "`[IO.File]::WriteAllText('cuerpo.json', '<json>', (New-Object Text.UTF8Encoding $false))` "
        "y luego `-d '@cuerpo.json'` — o usa "
        "`Invoke-RestMethod -ContentType 'application/json; charset=utf-8'`. "
        "Las dos verificadas; `$OutputEncoding` y `chcp 65001` no sirven."
    )


def _traducir_alias_de_red(cmd: str):
    """`curl …` → `curl.exe …`, para saltar el alias de `Invoke-WebRequest`."""
    m = _ALIAS_RE.match(cmd)
    if not m:
        return None
    nombre = m.group(1).lower()
    # Si `curl.exe` no está instalado, no se traduce: cambiar el nombre empeoraría
    # el mensaje de error.
    if not shutil.which(f"{nombre}.exe"):
        return None
    return (
        cmd[:m.start(1)] + f"{nombre}.exe" + cmd[m.end(1):],
        f"en PowerShell `{nombre}` es un alias de `Invoke-WebRequest` y no acepta sus "
        f"parámetros; `{nombre}.exe` es el programa de verdad.",
    )


# Éxito o fallo de un comando de PowerShell.

# `$?` falla si un nativo escribe en stderr; `$LASTEXITCODE` persiste. Se anula antes del comando:
# si tiene valor manda, si no, manda `$?`.
_PS_LIMPIA_CODIGO = "$global:LASTEXITCODE = $null"
_PS_ESTADO = "$__q = $?; $__e = $LASTEXITCODE; $__ok = if ($null -eq $__e) { $__q } else { $__e -eq 0 }"
_PS_SALIR_SI_FALLO = "if (-not $__ok) { if ($__e) { exit $__e } else { exit 1 } }"


def envolver_con_codigo_de_salida(comando: str, tracker: str) -> str:
    """Envuelve el comando para que la shell devuelva su código de salida.

    El rastreador (`(Get-Location).Path`) va al final; sin envoltorio la shell devolvería 0.
    """
    return (
        f"{_PS_LIMPIA_CODIGO}\n"
        f"{comando}\n"
        f"{_PS_ESTADO}\n"
        f'Write-Output "{tracker}"; (Get-Location).Path\n'
        f"{_PS_SALIR_SI_FALLO}"
    )


# Encadenado con `&&` y `||`.

def _partes_por_punto_y_coma(cmd: str):
    """Parte `a; b; c` en `["a", "b", "c"]`, o `None` si no hay nada que partir.

    Respeta comillas y bloques `{}`. Cada parte se traduce por separado: el `;` no condiciona la
    ejecución.
    """
    partes, actual, comilla, llaves = [], "", None, 0
    for c in cmd:
        if comilla:
            if c == comilla:
                comilla = None
            actual += c
        elif c in "\"'":
            comilla = c
            actual += c
        elif c == "{":
            llaves += 1
            actual += c
        elif c == "}":
            llaves -= 1
            actual += c
        elif c == ";" and llaves == 0:
            partes.append(actual.strip())
            actual = ""
        else:
            actual += c
    if comilla or llaves:
        return None  # comillas o llaves sin cerrar: traducir a ciegas sería peor
    partes.append(actual.strip())
    if len(partes) == 1 or any(not p for p in partes):
        return None
    return partes


def _segmentos_encadenados(cmd: str):
    """Parte `a && b || c` en `[("", "a"), ("&&", "b"), ("||", "c")]`.

    Respeta las comillas. Devuelve `None` si no hay operadores o las comillas no cierran.
    """
    segmentos, actual, operador, comilla, i = [], "", "", None, 0
    while i < len(cmd):
        c = cmd[i]
        if comilla:
            if c == comilla:
                comilla = None
            actual += c
        elif c in "\"'":
            comilla = c
            actual += c
        elif cmd[i:i + 2] in ("&&", "||"):
            segmentos.append((operador, actual.strip()))
            operador, actual = cmd[i:i + 2], ""
            i += 2
            continue
        else:
            actual += c
        i += 1
    if comilla:
        return None  # comillas sin cerrar: traducir a ciegas sería peor
    segmentos.append((operador, actual.strip()))
    if len(segmentos) == 1 or any(not s for _, s in segmentos):
        return None
    return segmentos


def _traducir_encadenado(segmentos, traducir):
    """Traduce `a && b` y `a || c` con la semántica de bash, no con un `;`.

    Usa un acumulador `$__ok` en vez de `if` anidados. Cada segmento se traduce con `traducir`.
    """
    partes, motivos = [], ["PowerShell 5.1 no encadena con `&&` ni `||`, y un `;` ejecutaría lo de la derecha aunque lo de la izquierda falle."]
    for operador, segmento in segmentos:
        traducido, motivo_segmento = traducir(segmento)
        motivos.extend(motivo_segmento)
        eslabon = f"{_PS_LIMPIA_CODIGO}; {traducido}; {_PS_ESTADO}"
        if not operador:
            partes.append(eslabon)
        else:
            guardia = "if ($__ok)" if operador == "&&" else "if (-not $__ok)"
            partes.append(f"{guardia} {{ {eslabon} }}")
    partes.append(_PS_SALIR_SI_FALLO)
    return "; ".join(partes), motivos


_SUSTITUCIONES = (
    (r'\bls\s+-l?a[la]?\b', 'Get-ChildItem -Force', "`ls -la` no existe en PowerShell."),
    (r'\bls\s+-l\b', 'Get-ChildItem', "`ls -l` no existe en PowerShell."),
    (r'\bls\s+-a\b', 'Get-ChildItem -Force', "`ls -a` no existe en PowerShell."),
    (r'\brm\s+-rf\s+', 'Remove-Item -Recurse -Force ', "`rm -rf` no existe en PowerShell."),
    (r'start\s+""', 'Start-Process', "`start` no lanza procesos en PowerShell."),
    (r'\bwhere\s+(?!\.exe)', 'where.exe ', "`where` es un alias de Where-Object; el ejecutable es `where.exe`."),
    # No añadir `2>&1`: en PowerShell marca como fallido un nativo que escribe en stderr, aunque
    # salga con 0.
    (r'\s*2>&1', '', "`2>&1` en PowerShell marca como fallido un ejecutable que escribe en stderr, y aquí sobra: ya recibes stdout y stderr por separado."),
)

# Solo se toca la forma de abrir un fichero (`Start-Process 'ruta'`, con la ruta entre comillas).
# Lanzar un programa no se modifica.
_ABRIR_FICHERO_RE = re.compile(
    r"^\s*(?P<verbo>Start-Process|Invoke-Item|ii)\s+"
    r"(?:-(?:FilePath|LiteralPath|Path)\s+)?"
    r"'(?P<ruta>[^']+\.[A-Za-z0-9]{1,6})'\s*$",
    re.IGNORECASE)


def _abrir_solo_lo_que_existe(cmd: str):
    """Falla con un mensaje si el fichero no existe, en vez de un `exit 1` mudo.

    La comprobación va dentro del comando: si corre en la PC del usuario, esta máquina no ve su
    disco.
    """
    m = _ABRIR_FICHERO_RE.match(cmd or "")
    if not m:
        return None
    ruta = m.group("ruta")
    if "$" in ruta:
        return None  # Variables de la ruta: se resuelven donde corre el comando.
    verbo = m.group("verbo")
    nuevo = (
        "if (Test-Path -LiteralPath '%s') { %s -FilePath '%s' } "
        "else { Write-Error \"No existe '%s': abre el fichero que creaste de verdad, "
        "no uno supuesto. Mira antes que hay en el directorio de trabajo.\" }"
    ) % (ruta, verbo if verbo.lower() == "start-process" else "Start-Process", ruta, ruta)
    return nuevo, ("abrir un fichero que no existe da un fallo mudo; "
                   "ahora se comprueba primero y se dice cual falta")


_REESCRITURAS = (_traducir_mkdir, _traducir_touch, _traducir_noop, _corregir_cd,
                 _abrir_solo_lo_que_existe)

# Redirección a archivo, excluyendo `2>&1` y los descartes (`> $null`, `> nul`).
_REDIRECCION_RE = re.compile(
    r'\s(?P<op>>>?)\s*(?P<destino>(?!&)(?!\$null\b)(?!nul\b)(?!NUL\b)[^\s>|&]+)\s*$'
)


def _corregir_redireccion(cmd: str):
    """Cambia `… > archivo` por `… | Out-File -Encoding utf8 archivo`.

    La redirección de PowerShell 5.1 escribe UTF-16LE con BOM (`FF FE`): `json.load` falla con
    `UnicodeDecodeError`.
    """
    m = _REDIRECCION_RE.search(cmd)
    if not m:
        return None
    origen = cmd[:m.start()].rstrip()
    if not origen:
        return None
    append = " -Append" if m.group("op") == ">>" else ""
    return (
        f"{origen} | Out-File{append} -Encoding utf8 {_citar(m.group('destino'))}",
        "la redirección `>` de PowerShell escribe UTF-16, que rompe a cualquier lector UTF-8.",
    )


_TIMEOUT_GNU_RE = re.compile(
    r'^\s*timeout\s+(?:(?:-k|--kill-after=?)\s*\S+\s+)?'
    r'(?P<seg>\d+(?:\.\d+)?)(?P<unidad>[smhd]?)\s+(?P<resto>\S.*)$',
    re.IGNORECASE,
)
_UNIDAD_EN_SEGUNDOS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}


def extraer_timeout_de_bash(command: str):
    """`timeout 5 python x.py` → `("python x.py", 5.0, motivo)`. El límite pasa al `timeout` de
    `execute_command`: en Windows `timeout` no limita nada.

    Sin comando detrás (`timeout 5`) no coincide.
    """
    m = _TIMEOUT_GNU_RE.match(command or "")
    if not m:
        return None
    segundos = float(m.group("seg")) * _UNIDAD_EN_SEGUNDOS[m.group("unidad").lower()]
    return (
        m.group("resto"),
        segundos,
        f"`timeout` en Windows es el `sleep` de la consola, no un límite; "
        f"usa el parámetro `timeout` de la herramienta (aplicado: {segundos:.0f}s).",
    )


def translate_for_shell(command: str) -> tuple:
    """Adapta un comando Unix a PowerShell. Devuelve `(comando, motivos)`; los motivos se muestran
    en consola para que ninguna corrección pase en silencio.
    """
    cmd = command or ""
    motivos = []

    # El encadenado se traduce primero porque reestructura el comando entero. Cada
    # eslabón se traduce después, por separado, con estas mismas reglas.
    segmentos = _segmentos_encadenados(cmd)
    if segmentos:
        return _traducir_encadenado(segmentos, translate_for_shell)

    # El `;` se traduce después de `&&`/`||`. No condiciona la ejecución: solo reparte el
    # comando, traduce cada parte y vuelve a unirlas.
    partes = _partes_por_punto_y_coma(cmd)
    if partes:
        traducidas, motivos_partes = [], []
        for parte in partes:
            nueva, motivos_parte = translate_for_shell(parte)
            traducidas.append(nueva)
            for m in motivos_parte:
                if m not in motivos_partes:  # evita repetir el mismo aviso por cada parte
                    motivos_partes.append(m)
        return "; ".join(traducidas), motivos_partes

    # Desenmascarar va primero y no corta el resto: solo cambia el programa invocado;
    # las reglas siguientes se aplican igual al mismo comando.
    desenmascarado = _traducir_alias_de_red(cmd)
    if desenmascarado:
        cmd, motivo = desenmascarado
        motivos.append(motivo)

    # Va después de desenmascarar: el nombre del programa ya es el definitivo, y con él
    # se comprueba si es un ejecutable o un cmdlet.
    protegido = _escapar_comillas_para_nativo(cmd)
    if protegido:
        cmd, motivo = protegido
        motivos.append(motivo)

    # Va a continuación: un acento puede romper el argumento que llega a un ejecutable
    # nativo, aunque las comillas ya estén bien.
    aviso_acentos = _aviso_de_acentos_hacia_nativo(cmd)
    if aviso_acentos:
        motivos.append(aviso_acentos)

    for reescribir in _REESCRITURAS:
        resultado = reescribir(cmd)
        if resultado:
            cmd, motivo = resultado
            return cmd, motivos + [motivo]  # reestructura el comando entero: no se aplican más reglas

    for patron, reemplazo, motivo in _SUSTITUCIONES:
        if re.search(patron, cmd):
            cmd = re.sub(patron, reemplazo, cmd)
            motivos.append(motivo)

    # La redirección se corrige al final, sobre el comando ya traducido: el
    # destino es el mismo tras cualquier sustitución previa.
    redirigido = _corregir_redireccion(cmd)
    if redirigido:
        cmd, motivo = redirigido
        motivos.append(motivo)

    return cmd, motivos


async def _h_execute_command(ctx: ToolContext) -> str:
    """Ejecuta un comando de shell aplicando las correcciones proactivas de Atlas."""
    orch = ctx.orch
    _record(orch, "record_command_run")

    cmd = ctx.arg("command")
    # Registra el comando original, no el traducido: en Windows el traducido lleva un preámbulo
    # común, y dos comandos distintos firmarían igual.
    cmd_clean = (cmd or "").strip()
    bg = bool(ctx.arg("run_in_background", False))
    # Un `timeout` nulo (`null` en la llamada) cae al valor por defecto de 120 s.
    cmd_timeout = _numero(ctx, "timeout", 120.0) or 120.0

    if platform.system() == "Windows":
        motivos = []
        # El límite de tiempo se extrae antes de traducir: `timeout N …` es un parámetro, no
        # sintaxis que corregir.
        prefijo = extraer_timeout_de_bash(cmd)
        if prefijo:
            cmd, cmd_timeout, motivo = prefijo
            motivos.append(motivo)
        cmd, motivos_shell = translate_for_shell(cmd)
        motivos.extend(motivos_shell)
        # Motivo, comando y workdir son texto variable: se escapan para que Rich no tome corchetes
        # como etiquetas (`[/subdirs]`) y lance MarkupError.
        for motivo in motivos:
            console.print(f"[bold yellow]💡 [Traductor PowerShell]:[/bold yellow] {escape(motivo)}")
        if motivos:
            console.print(f"[bold yellow]⚡ Comando corregido a:[/bold yellow] {escape(cmd)}")

    console.print(f"[bold yellow]⚡ Ejecutando comando:[/bold yellow] {escape(cmd)}")

    raw_workdir = ctx.arg("workdir")
    resolved_workdir = None
    if raw_workdir:
        try:
            resolved_workdir = orch._resolve_path(raw_workdir)
            if not os.path.isdir(resolved_workdir):
                console.print(f"[bold yellow]⚠️ workdir '{escape(str(raw_workdir))}' no existe, usando workspace_dir[/bold yellow]")
                resolved_workdir = None
        except ValueError:
            console.print(f"[bold yellow]⚠️ workdir '{escape(str(raw_workdir))}' fuera del workspace, ignorado[/bold yellow]")
            resolved_workdir = None

    carpeta_docs = getattr(orch, "workspace_dir", "") or ""
    docs_antes = _documentos_en(carpeta_docs) if carpeta_docs and not bg else None

    # Si el orquestador devuelve un freno para este comando, se devuelve ese aviso en
    # lugar de ejecutarlo.
    if hasattr(orch, "_freno_antes_de_cambiar"):
        freno = orch._freno_antes_de_cambiar(cmd_clean)
        if freno:
            return freno

    # Un script de python-pptx sobre una base que el editor ya maneja se frena antes de
    # ejecutarlo.
    if hasattr(orch, "_script_pptx_sobre_base"):
        freno = orch._script_pptx_sobre_base(cmd_clean)
        if freno:
            return freno

    out, err, codigo = await orch._run_command(cmd, run_in_background=bg, timeout_s=cmd_timeout, workdir=resolved_workdir)
    # El veredicto sale del código de salida, no de palabras de error. Va en
    # `orch._last_command_exit`: el resultado de la herramienta es texto plano.
    orch._last_command_exit = codigo

    # Registra los comandos fallidos para el guardián de `done`.
    _anotar_resultado_de_comando(orch, cmd_clean, codigo, out, err, bg, getattr(ctx, "turn", 1))

    fotos = await _fotos_de_lo_que_escribio(orch, carpeta_docs, docs_antes, cmd_clean) if codigo == 0 else ""
    if not bg:  # si escribió un documento, el aviso de remedir se reinicia
        fotos += getattr(orch, "aviso_de_remedir", lambda _c, **_k: "")(cmd_clean, codigo=codigo,
                                                                         escribio_documento=bool(fotos))
    if err:
        result = f"Stderr:\n{err}"
        if out:
            result += f"\nStdout:\n{out}"
        return result + fotos
    return (out if out else "✅ Comando ejecutado exitosamente sin salida.") + fotos


_SIN_DOCUMENTOS = frozenset({"node_modules", "venv", "__pycache__", "dist", "build", "site-packages"})


def _documentos_en(carpeta: str, tope: int = 400) -> dict:
    """Devuelve `{ruta: mtime}` de los Word, PowerPoint, Excel y PDF de la carpeta y dos niveles por
    debajo, hasta `tope`. Nunca lanza excepciones.
    """
    try:
        from core.documentos import CON_FOTOS
    except Exception:
        return {}
    vistos, pendientes = {}, [(carpeta, 0)]
    while pendientes and len(vistos) < tope:
        actual, nivel = pendientes.pop()
        try:
            entradas = list(os.scandir(actual))
        except OSError:
            continue
        for entrada in entradas:
            try:
                if entrada.is_dir(follow_symlinks=False):
                    if nivel < 2 and entrada.name not in _SIN_DOCUMENTOS and not entrada.name.startswith("."):
                        pendientes.append((entrada.path, nivel + 1))
                elif (os.path.splitext(entrada.name)[1].lower() in CON_FOTOS
                        and not entrada.name.startswith(("~$", ".~"))):
                    vistos[entrada.path] = entrada.stat().st_mtime
            except OSError:
                continue
    return vistos


# Comandos que solo copian o mueven ficheros. Tras ellos no hay nada que revisar.
_SOLO_MUEVEN = frozenset({"cp", "mv", "copy", "move", "rsync", "scp", "ln", "install", "cat", "tee",
                          "copy-item", "move-item", "xcopy", "robocopy"})


def _solo_copia_o_mueve(cmd: str) -> bool:
    """¿Cada tramo de la línea es un copiar/mover (y `mkdir`, `cd` o `ls` de acompañamiento)?"""
    try:
        from os_agent.perimeter import split_segments, iter_tokens
        tramos = [list(iter_tokens(t)) for t in split_segments(cmd or "")]
    except Exception:
        return False
    inocuos = _SOLO_MUEVEN | {"mkdir", "cd", "ls", "dir", "echo", "pwd", "chmod", "touch", "md", "rm", "stat", "du",
                              "wc", "file", "head", "tail", "test", "true"}
    verbos = [os.path.basename(t[0]).lower().removesuffix(".exe") for t in tramos if t]
    return bool(verbos) and all(v in inocuos for v in verbos) and any(v in _SOLO_MUEVEN for v in verbos)


async def _fotos_de_lo_que_escribio(orch, carpeta: str, antes, cmd: str = "") -> str:
    """Fotos de los dos documentos más recientes que escribió el comando, para el turno siguiente.
    La conversión corre en un hilo (tarda segundos con Office) y nunca hace fallar al comando.
    """
    if antes is None or not hasattr(orch, "_fotos_para_el_modelo"):
        return ""
    if _solo_copia_o_mueve(cmd):
        # Un documento que llega por copia se recuerda y se guarda aparte: la revisión no lo carga
        # aunque luego un script lo sobrescriba. No saca fotos.
        try:
            nuevos = [r for r, m in _documentos_en(carpeta).items() if antes.get(r) != m]
            if nuevos and hasattr(orch, "_recordar_original"):
                recibidos = getattr(orch, "_documentos_recibidos", None)
                if not isinstance(recibidos, set):
                    recibidos = orch._documentos_recibidos = set()
                for ruta in nuevos:
                    recibidos.add(os.path.normcase(os.path.abspath(ruta)))
                    orch._recordar_original(ruta)
        except Exception:
            pass
        return ""
    try:
        despues = _documentos_en(carpeta)
        nuevos = sorted(((m, r) for r, m in despues.items() if antes.get(r) != m), reverse=True)[:2]
        lineas = ""
        for _mtime, ruta in nuevos:
            # Las fotos no muestran el marcador vacío ni la letra de un cuadro propio: no salen en
            # la exportación.
            revision = ""
            if hasattr(orch, "_revision_de_acabado"):
                # Si lo escribió un script, la revisión cubre el documento entero, no solo las
                # diapositivas nuevas de una versión del editor.
                nuevas = getattr(orch, "_nuevas_por_documento", None)
                if isinstance(nuevas, dict):
                    nuevas.pop(os.path.normcase(os.path.abspath(ruta)), None)
                revision = await asyncio.to_thread(orch._revision_de_acabado, ruta)
            lineas += revision
            if hasattr(orch, "_fotos_tras_script"):
                lineas += await asyncio.to_thread(orch._fotos_tras_script, ruta, revision)
            else:
                lineas += await asyncio.to_thread(orch._fotos_para_el_modelo, ruta)
        return lineas
    except Exception:
        return ""


_FLAGS_SIN_FIRMA = re.compile(r"^-{1,2}[\w-]+(=.*)?$")


def _tramos_ejecutables(cmd: str) -> list:
    """Los trozos de `a && b; c` que ejecutan cada uno su propio programa. Usa los partidores del
    traductor, que respetan las comillas: el `;` de `python -c "a; b"` no separa.
    """
    segmentos = _segmentos_encadenados(cmd)
    brutos = [s for _, s in segmentos] if segmentos else [cmd]
    tramos = []
    for bruto in brutos:
        tramos.extend(_partes_por_punto_y_coma(bruto) or [bruto])
    return tramos


def _firma_de_un_tramo(tramo: str) -> str:
    """Ejecutable + los dos primeros argumentos no-flag de un tramo suelto."""
    tokens = [t for t in tramo.strip().split() if not _FLAGS_SIN_FIRMA.match(t)]
    # `python -m pytest` queda como `python pytest`: el `-m` se descarta como flag.
    if not tokens:
        return ""
    exe = os.path.basename(tokens[0]).lower()
    resto = [t for t in tokens[1:] if t != "|"][:2]
    return " ".join([exe] + resto)


# Comandos que solo miran: no escriben, no compilan ni arrancan nada.
# Si fallan porque la ruta no existe, no han roto nada.
_SOLO_MIRAN = (
    "ls", "dir", "find", "tree", "stat", "du", "file", "which", "where",
    "get-childitem", "gci", "test-path", "resolve-path", "get-item",
)

# Mensajes con los que cada sistema indica que una ruta no existe.
# Se comparan en minúsculas, como subcadena.
_NO_ESTA = (
    "no such file or directory", "cannot access", "cannot find",
    "not found", "no existe", "does not exist", "no se encuentra",
    "objectnotfound", "pathnotfound", "itemnotfoundexception",
)


def _es_exploracion_fallida(cmd: str, err: str, out: str) -> bool:
    """Un comando que solo mira y falló porque no existía la ruta. Un `pytest tests/` con «No such
    file» sí es fallo; un `ls` sin permiso, no.

    Se mira tramo a tramo: en `cd x && ls y` manda el último.
    """
    tramos = [t for t in _tramos_ejecutables(cmd or "") if t.strip()]
    if not tramos:
        return False
    ultimo = tramos[-1].strip().lstrip("(").strip()
    if not ultimo:
        return False
    ejecutable = ultimo.split()[0].rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
    if ejecutable.endswith(".exe"):
        ejecutable = ejecutable[:-4]
    if ejecutable not in _SOLO_MIRAN:
        return False
    motivo = ((err or "") + " " + (out or "")).lower()
    return any(p in motivo for p in _NO_ESTA)

# Un sondeo: un comando cuyo código distinto de 0 es una respuesta («no está instalado»),
# no un fallo que arreglar.
_RE_SONDEO = re.compile(
    r"^\s*(?:"
    r"python[0-9.]*(?:\.exe)?\s+-c\s+[\"']\s*import\s+[\w., ]+\s*;?\s*(?:print\([^)]*\)\s*)?[\"']"
    r"|py(?:\.exe)?\s+-c\s+[\"']\s*import\s+[\w., ]+[\"']"
    r"|\S+\s+(?:--version|-version|version)\s*$"
    r"|(?:node|npm|npx|yarn|pnpm|go|gcc|g\+\+|php|ruby|perl|dotnet|deno|bun|python[0-9.]*|py)(?:\.exe)?\s+-v\s*$"
    r"|which\b|where(?:\.exe)?\b|whereis\b|command\s+-v\b|type\s+-[ap]\b|get-command\b|gcm\b"
    r"|pip[0-9.]*\s+(?:show|list)\b|python[0-9.]*\s+-m\s+pip\s+(?:show|list)\b|dpkg\s+-[ls]\b"
    r"|rpm\s+-q\b|apt(?:-cache)?\s+(?:policy|show|list)\b|systemctl\s+(?:is-active|is-enabled|status)\b"
    r"|test\s+-[defx]\b|\[\s+-[defx]\b|test-path\b"
    r")", re.IGNORECASE)


def _es_sondeo(cmd: str) -> bool:
    """Indica si todos los tramos son sondeos (o solo `cd`). En `npm install && node --version` el
    código puede ser el de la instalación, así que no lo es.
    """
    tramos = [t.strip().lstrip("(").strip() for t in _tramos_ejecutables(cmd or "") if t.strip()]
    utiles = [t for t in tramos if t.split()[0].lower() not in _SOLO_SITUAN]
    return bool(utiles) and all(_RE_SONDEO.match(t) for t in utiles)


_ABREN = ("start-process", "saps", "start", "invoke-item", "ii", "xdg-open", "open", "explorer")
_SOLO_SITUAN = ("cd", "set-location", "sl", "pushd", "popd", "chdir")
# Carpeta: `.`, `..` o una ruta cuyo último trozo no tiene extensión.
_CARPETA = re.compile(r"^(\.{1,2}|.*[\\/][^\\/.]*[\\/]?)$")
# Se mira la extensión al final de la ruta (`next.js-app/index.html` es una página).
_PARA_VER = re.compile(r"\.(docx?|xlsx?|pptx?|pdf|html?|png|jpe?g|gif|svg|webp|txt|md|csv|od[tsp]|rtf)$",
                       re.IGNORECASE)
# Extensiones que ejecutan código o cambian el sistema, aunque se abran
# (`ajustes.txt.reg`, `acceso.pdf.lnk`).
_EJECUTABLE = re.compile(r"\.(exe|msi|msc|msix|appx|bat|cmd|com|scr|ps1|psm1|sh|py|pyw|js|jar|vbs|hta|lnk|url|reg)$",
                         re.IGNORECASE)
_FICHAS = re.compile(r'"[^"]*"|\'[^\']*\'|\S+')


def _es_abrir_para_el_usuario(cmd: str) -> bool:
    """Entrega, no prueba: abrir al usuario un documento, página o imagen ya hecho.

    Solo vale `cd <ruta>` seguido de abrir esos ficheros, sin tuberías, `&`, esperas, argumentos
    ni ejecutables.
    """
    cmd = (cmd or "").strip().rstrip(";").strip()
    if not cmd:
        return False
    fuera_de_comillas = re.sub(r'"[^"]*"|\'[^\']*\'', '""', cmd)
    if re.search(r"[\r\n|`\"']|\$\(|(?<!&)&(?!&)", fuera_de_comillas.replace('""', "")):
        return False
    tramos = [t.strip() for t in _tramos_ejecutables(cmd) if t.strip()]
    abre = False
    for tramo in tramos:
        if tramo.startswith("(") and tramo.endswith(")"):
            tramo = tramo[1:-1].strip()
        fichas = [f[1:-1] if f[:1] in "\"'" else f for f in _FICHAS.findall(tramo)]
        if not fichas:
            return False
        exe = fichas[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
        if exe.endswith(".exe"):
            exe = exe[:-4]
        args = fichas[1:]
        if exe in _SOLO_SITUAN:
            if (len(args) == 1 or (len(args) == 2 and args[0].lower() in ("/d", "-path", "-literalpath"))
                    or (exe == "popd" and not args)):
                continue
            return False
        if exe == "cmd" and len(args) >= 2 and args[0].lower() == "/c" and args[1].lower() == "start":
            exe, args = "start", args[2:]
        if exe not in _ABREN:
            return False
        if any(re.match(r"[/-](wait|w)$", a, re.IGNORECASE) for a in args):
            return False
        if any(re.match(r"-(argumentlist|args|a)(:|$)", a, re.IGNORECASE) for a in args):
            return False
        verbo = re.search(r"-verb(?:[:\s]+[\"']?(\w+))?", tramo, re.IGNORECASE)
        if verbo and (verbo.group(1) or "").lower() != "open":
            return False  # Print imprime y RunAs eleva: ninguno abre para ver.
        if exe == "open" and any(a in ("-a", "-b") for a in args):
            return False
        if any(_EJECUTABLE.search(a) for a in args):
            return False
        # Una carpeta solo vale con programas que abren carpetas; `explorer` devuelve 1 aunque la
        # abra. Con `start` y Start-Process solo valen `.` y `..`.
        carpetas = ("explorer", "invoke-item", "ii", "xdg-open", "open")
        if not any(_PARA_VER.search(a) or a.lower().startswith(("http://", "https://"))
                   or (a in (".", "..")) or (exe in carpetas and _CARPETA.match(a)) for a in args):
            return False
        abre = True
    return abre


def _firma_de_comando(cmd: str) -> str:
    """Ejecutable y primer argumento sin guion.`python -m pytest -q tests/` y `python -m pytest
    tests/` coinciden; `echo tests/`, no.

    Se firma tramo a tramo: `cd x && npm run build` y `… && npm run test` no coinciden
    """
    if not cmd:
        return ""
    firmas = [f for f in (_firma_de_un_tramo(t) for t in _tramos_ejecutables(cmd)) if f]
    return " && ".join(firmas)


def _alternativas_de(cmd: str) -> list:
    """Alternativas de `A || B || C` cuyo éxito basta, o []; lo anterior al primer `||` va entero.
    Solo vale si tras el primer `||` solo hay `||`, sin `;`: en `A || B && C` el código es el de
    C.
    """
    if _partes_por_punto_y_coma(cmd) is not None:
        return []
    segs = _segmentos_encadenados(cmd) or []
    ops = [op for op, _ in segs]
    if "||" not in ops:
        return []
    i = ops.index("||")
    if not all(op == "||" for op in ops[i:]):
        return []
    bloque = segs[0][1] + "".join(f" {op} {t}" for op, t in segs[1:i])
    return [a.strip() for a in [bloque] + [t for _, t in segs[i:]] if a.strip()]


def _anotar_resultado_de_comando(orch: Any, cmd_clean: str, codigo: Any, out: str, err: str,
                                 bg: bool = False, turno: int = 1) -> None:
    """Alta o baja de un comando en el registro que lee la puerta de `done`. Recibe `cmd_clean` sin
    traducir: firmar el traducido daría `}` en Windows y un éxito borraría fallos ajenos.
    """
    if not hasattr(orch, "_unresolved_command_failures"):
        orch._unresolved_command_failures = {}

    # Abrir un documento existente no es prueba: un fallo de argumentos no frena `done`. Si el
    # fichero falta, sí (ver `_abrir_solo_lo_que_existe`).
    motivo = ((err or "") + " " + (out or "")).lower()
    abrir_sin_mas = _es_abrir_para_el_usuario(cmd_clean) and not any(p in motivo for p in _NO_ESTA)
    if (not bg and codigo not in (None, 0, 124) and not _es_exploracion_fallida(cmd_clean, err, out)
            and not abrir_sin_mas and not _es_sondeo(cmd_clean)):
        # 124 es timeout de procesos/servidores persistentes; errores no controlados se registran
        orch._unresolved_command_failures[cmd_clean] = {
            "turn": turno,
            "cmd": cmd_clean,
            "exit_code": codigo,
            "error": (err or out or f"Código {codigo}")[:200].strip()
        }
    elif codigo == 0:
        # Un éxito resuelve el comando y las pruebas que coinciden por suite (ejecutable y
        # objetivo): `echo tests/` no resuelve `pytest tests/`.
        orch._unresolved_command_failures.pop(cmd_clean, None)
        firma_ok = _firma_de_comando(cmd_clean)
        if firma_ok:
            for k in list(orch._unresolved_command_failures.keys()):
                # En `A || B` el código de salida es el del último. Si después pasa `A` solo, el
                # fallo queda resuelto.
                alternativas = _alternativas_de(k)
                if _firma_de_comando(k) == firma_ok or any(_firma_de_comando(a) == firma_ok for a in alternativas):
                    orch._unresolved_command_failures.pop(k, None)
    _anotar_busqueda_cortada(orch, cmd_clean, codigo, bg, turno, out)


# Búsqueda cortada por el plazo: no es «no existe», solo miró una parte. La puerta de `done` la
# frena hasta `_MAX_BLOQUEOS_POR_PUERTA` veces.
_BUSCAN = (frozenset(_SOLO_MIRAN) - {"ls", "dir", "get-childitem", "gci"}) | {
    "select-string", "sls", "findstr", "grep", "rg", "find"}
# Un listado de carpeta solo busca si baja por las subcarpetas.
_LISTAN = ("ls", "dir", "get-childitem", "gci")
_RECURSIVO = re.compile(r"(?:^|\s)(?:-r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?|/s)(?=\s|:|$)", re.IGNORECASE)


def _sin_timeout_delante(tramo: str) -> str:
    """`timeout 300 grep -r x .` → `grep -r x .`: el plazo escrito en bash no cambia qué se busca."""
    fichas = (tramo or "").strip().lstrip("(").split()
    if not fichas or fichas[0].lower() not in ("timeout", "timeout.exe"):
        return (tramo or "").strip()
    i = 1
    while i < len(fichas) and fichas[i].startswith("-"):
        i += 1
    return " ".join(fichas[i + 1:])


def _programa_de(ficha: str) -> str:
    """`C:\\tools\\rg.exe` → `rg`: el nombre del programa, sin carpeta, comillas ni `.exe`."""
    exe = (ficha or "").strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return exe[:-4] if exe.endswith(".exe") else exe


def _trozos_de_la_tuberia(tramo: str) -> list:
    """`a | b | c` → [`a `, ` b `, ` c`], cortando solo por los `|` que no van entre comillas."""
    trozos, desde, comilla = [], 0, ""
    for i, c in enumerate(tramo or ""):
        if comilla:
            if c == comilla:
                comilla = ""
        elif c in "\"'":
            comilla = c
        elif c == "|":
            trozos.append(tramo[desde:i])
            desde = i + 1
    return trozos + [(tramo or "")[desde:]]


def _es_busqueda(cmd: str) -> bool:
    """Algún trozo de un encadenado busca (ver `_BUSCAN` y `_LISTAN`). Tras el primer `|` solo se
    filtra: `npm run dev 2>&1 | grep -i ready` no busca; `Get-ChildItem … -Recurse | Where-Object
    …` sí.
    """
    for tramo in _tramos_ejecutables(cmd or ""):
        fichas = _FICHAS.findall(_trozos_de_la_tuberia(_sin_timeout_delante(tramo))[0])
        if not fichas:
            continue
        exe = _programa_de(fichas[0])
        if exe in _BUSCAN or (exe in _LISTAN and _RECURSIVO.search(" ".join(fichas[1:]))):
            return True
    return False


# Las opciones de alcance entran en la firma: una variante que mira menos no debe heredar la de la
# búsqueda cortada.
_OPCION_RECURSIVA = re.compile(r"^(?:-{1,2}r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?|--(?:dereference-)?recursive|/s)$",
                               re.IGNORECASE)
# La r puede ir dentro de un racimo de letras (`grep -rn`, `ls -laR`), solo en los programas
# cuya r es recursiva.
_RACIMO_RECURSIVO = re.compile(r"^-[a-zA-Z]*[rR][a-zA-Z]*$")
_OPCION_DE_ALCANCE = re.compile(r"^-{1,2}(max-?depth|min-?depth|depth|d|include|exclude|exclude-dir|filter|glob|"
                                r"iglob|g|name|iname)(?:[=:](.*))?$", re.IGNORECASE)
# Solo se conservan las opciones con `-`. Las de cmd se pierden con la ruta: dos `dir /s /b`
# distintos firmarían igual.
_OPCION_DE_CMD = re.compile(r"^/[a-zA-Z?](?::\S*)?$")
# Un filtro tras la tubería cambia lo que sale: entra en la firma.
# El resto de la cola (`Select-Object`, `sort`, `head`) solo da forma; no cuenta.
_FILTRAN = ("grep", "egrep", "fgrep", "rg", "findstr", "select-string", "sls", "where-object", "where", "?")


def _alcance_de_un_tramo(cabeza: str) -> str:
    """Alcance de un tramo: si baja por subcarpetas y sus opciones de alcance, con su valor."""
    fichas = _FICHAS.findall(cabeza or "")
    if not fichas:
        return ""
    exe = _programa_de(fichas[0])
    marcas, i = set(), 1
    while i < len(fichas):
        ficha = fichas[i]
        opcion = _OPCION_DE_ALCANCE.match(ficha)
        if _OPCION_RECURSIVA.match(ficha) or (exe in ("grep", "egrep", "fgrep", "ls")
                                              and _RACIMO_RECURSIVO.match(ficha)):
            marcas.add("recursiva")
        elif opcion:
            valor = opcion.group(2)
            if valor is None and i + 1 < len(fichas) and not fichas[i + 1].startswith("-"):
                i += 1
                valor = fichas[i]
            marcas.add(opcion.group(1).lower().replace("-", "") + "=" + (valor or "").strip("\"'"))
        i += 1
    return ",".join(sorted(marcas))


def _firma_de_busqueda(cmd: str) -> str:
    """Firma de una búsqueda: el programa de cada tubería (`_firma_de_un_tramo`), sin `timeout N` ni
    opciones de cmd, su alcance (`_alcance_de_un_tramo`) y los filtros de la cola.
    """
    partes = []
    for tramo in _tramos_ejecutables(cmd or ""):
        trozos = _trozos_de_la_tuberia(_sin_timeout_delante(tramo))
        fichas = _FICHAS.findall(trozos[0])
        if fichas and _programa_de(fichas[0]) in ("dir", "findstr", "where", "tree"):
            fichas = [f for f in fichas if not _OPCION_DE_CMD.match(f)]
        firma = _firma_de_un_tramo(" ".join(fichas))
        if not firma:
            continue
        filtros = [" ".join(_FICHAS.findall(t)) for t in trozos[1:]
                   if _FICHAS.findall(t) and _programa_de(_FICHAS.findall(t)[0]) in _FILTRAN]
        partes.append(firma + " [" + _alcance_de_un_tramo(trozos[0]) + "]" + "".join(" | " + f for f in filtros))
    return " && ".join(partes)


# Mensajes de tropiezo de una búsqueda (permisos, rutas, errores de PowerShell):
# no son resultados.
_TROPIEZOS = _NO_ESTA + (
    "permission denied", "permiso denegado", "access is denied", "acceso denegado", "access to the path",
    "unauthorizedaccess", "operation not permitted", "is a directory", "at line:", "en línea:", "categoryinfo",
    "fullyqualifiederrorid")


def _trajo_resultados(salida: str) -> bool:
    """Si la salida parcial de una búsqueda cortada trae alguna línea que no sea un tropiezo (`_TROPIEZOS`)."""
    for linea in (salida or "").splitlines():
        limpia = linea.strip()
        if not limpia or limpia.startswith("+") or not limpia.strip("~ "):
            continue
        if not any(t in limpia.lower() for t in _TROPIEZOS):
            return True
    return False


# Códigos de búsqueda no terminada: 124 (plazo), 137 y 143 (matada), negativo (señal),
# 125 (falló `timeout`), 126 (no ejecutable), 127 (no existe).
_NO_LLEGO_AL_FINAL = frozenset({124, 125, 126, 127, 137, 143})


def _anotar_busqueda_cortada(orch: Any, cmd_clean: str, codigo: Any, bg: bool, turno: int, out: str = "") -> None:
    """Registra una búsqueda cortada por el plazo (124) y la quita cuando la misma llega al final.
    """
    try:
        cortadas = getattr(orch, "_busquedas_cortadas", None)
        if not isinstance(cortadas, dict):
            cortadas = None
        if codigo == 124 and not bg and _es_busqueda(cmd_clean):
            if cortadas is None:
                cortadas = orch._busquedas_cortadas = {}
            # Con salida parcial, «no existe» no es fiable: en la PC el 124 trae «Salida parcial».
            # La puerta de `done` solo avisa, no repite la búsqueda.
            cortadas[cmd_clean] = {"turn": turno, "cmd": cmd_clean, "con_resultados": _trajo_resultados(out)}
        elif (cortadas and not bg and isinstance(codigo, int) and codigo >= 0
              and codigo not in _NO_LLEGO_AL_FINAL and _es_busqueda(cmd_clean)):
            # Se da de baja al llegar al final, no solo con código 0: grep y findstr salen con 1
            # sin resultados. Mismo alcance (`_firma_de_busqueda`).
            cortadas.pop(cmd_clean, None)
            firma = _firma_de_busqueda(cmd_clean)
            if firma:
                for k in list(cortadas.keys()):
                    if _firma_de_busqueda(k) == firma:
                        cortadas.pop(k, None)
    except Exception:
        # Apuntar esto nunca puede romper la ejecución del comando.
        pass


async def _h_mcp_call(ctx: ToolContext) -> str:
    """Llama a una herramienta de un servidor MCP ya instalado y activo. El servidor sale de
    `ctx.orch.mcp_objetivo`; su catálogo, de `ctx.orch.mcp_context`.
    """
    from core.mcp_client import mcp_manager

    servidor = ctx.arg("servidor") or getattr(ctx.orch, "mcp_objetivo", None)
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

    # El plazo por llamada se acota a [5, 600] s. Una herramienta lenta (armar una topología,
    # renderizar, scrapear) puede no caber en 30 s.
    timeout = _numero(ctx, "timeout")

    try:
        resultado = await mcp_manager.llamar_herramienta(servidor, herramienta, argumentos, timeout=timeout)
    except Exception as e:
        return f"[ERROR] Fallo llamando a '{herramienta}' en el MCP '{servidor}': {e}"

    return json.dumps(resultado, ensure_ascii=False) if resultado is not None else "✅ Ejecutado (sin salida)."


async def _h_mcp_registrar_servidor(ctx: ToolContext) -> str:
    """Anota en `datos/mcp_servers.json` un servidor MCP recién instalado. La instalación la hacen
    antes `execute_command` y `write_file`; esta herramienta solo escribe el registro.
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
            return f"[ERROR] 'env' debía ser un objeto JSON válido; se recibió: {env!r}"
    cwd = ctx.arg("cwd")
    origen_url = ctx.arg("origen_url", "")

    previa = (mcp_manager.listar_todos() or {}).get(nombre)
    mcp_manager.registrar(nombre, command, args=args, env=env, cwd=cwd, origen_url=origen_url)
    # Antes de registrar se desconecta el proceso previo con ese nombre: `conectar` reutilizaría
    # uno de un intento fallido.
    try:
        await mcp_manager.desconectar_si_vivo(nombre)
    except Exception:
        pass

    # Al registrar se prueba que el servidor arranca: un comando mal armado
    # (ruta mala, falta un `npm install`) falla aquí y no en la primera misión.
    try:
        herramientas = await mcp_manager.herramientas_de(nombre)
        nombres = ", ".join(h.get("name", "?") for h in herramientas) or "ninguna reportada"

        # Escribe la skill del servidor para `{available_skills}` desde el siguiente turno. Si
        # falla, el registro queda y `mcp_call` sigue sirviendo.
        aviso_skill = ""
        try:
            from core.mcp_client import escribir_skill
            archivo_skill = escribir_skill(nombre, herramientas)
            aviso_skill = f" Se creó su skill en prompts/os_developer/skills/{archivo_skill}."
        except Exception as e_skill:
            aviso_skill = f" (no se pudo crear su skill de catálogo: {e_skill})"

        return f"✅ MCP '{nombre}' registrado y activo. Herramientas: {nombres}.{aviso_skill}"
    except Exception as e:
        # Si la prueba falla, se deshace el registro: `listar_activos` seguiría ofreciendo la
        # entrada rota.
        conservado = _deshacer_registro_mcp(nombre, previa)
        # También se desconecta el proceso del intento fallido, para que `conectar` no lo
        # reutilice.
        try:
            await mcp_manager.desconectar_si_vivo(nombre)
        except Exception:
            pass
        return (f"[ERROR] MCP '{nombre}' NO quedó registrado: no arrancó al probarlo ({e}). "
                f"Revisa 'command'/'args' (y que las dependencias estén instaladas) y vuelve a registrarlo."
                f"{conservado}")


def _deshacer_registro_mcp(nombre: str, previa) -> str:
    """Deshace el registro de un MCP cuya prueba de arranque falló: restaura la entrada previa tal
    cual, o quita la nueva si no había.

    Devuelve el texto que se añade al mensaje de error.
    """
    from core import mcp_client
    try:
        if previa is None:
            mcp_client.mcp_manager.desregistrar(nombre)
            return ""
        registro = mcp_client._cargar_registro()
        registro["mcpServers"][nombre] = previa
        mcp_client._guardar_registro(registro)
        return f" El '{nombre}' que ya estaba registrado se queda como estaba."
    except Exception:
        return ""


def _record(orch: Any, metric: str) -> None:
    """Registra una métrica en el tracker si existe, sin romper si no está."""
    tracker = getattr(orch, "tracker", None) or getattr(getattr(orch, "api", None), "tracker", None)
    if tracker is not None:
        fn = getattr(tracker, metric, None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass


# Barrera de lectura previa a la edición.

def mark_file_read(orch: Any, target: str) -> None:
    """Marca un archivo como leído en este turno de misión."""
    if not target:
        return
    if not hasattr(orch, "_files_read_this_mission"):
        orch._files_read_this_mission = set()
    try:
        orch._files_read_this_mission.add(os.path.normcase(orch._resolve_path(target)))
    except Exception:
        orch._files_read_this_mission.add(os.path.normcase(str(target)))


# Respuestas que dejan el fichero como el agente lo conoce: escrito ([SUCCESS]),
# vacío ([AVISO]) o ya igual ([SIN CAMBIOS]).
_QUEDO_ESCRITO = ("[SUCCESS]", "[SIN CAMBIOS]", "[AVISO]")


def _marcar_si_quedo_escrito(orch: Any, target: str, resultado: Any) -> None:
    """Lo escrito por el agente cuenta como leído: `edit_file_patch` no lo rechaza tras un
    `write_file`. Lo bloqueado o fallido no marca.

    La PC aplica la misma regla (`remote_dispatch.marcar_leido_remoto`).
    """
    if str(resultado or "").lstrip().startswith(_QUEDO_ESCRITO):
        mark_file_read(orch, target)


def check_read_before_edit(orch: Any, target: str) -> Optional[str]:
    """Devuelve error si se parchea un archivo existente sin leerlo (sangría y texto se adivinan).
    Un archivo nuevo no lo necesita.
    """
    if not target:
        return None
    try:
        filepath = orch._resolve_path(target)
    except Exception:
        return None

    if not os.path.exists(filepath):
        return None  # Archivo nuevo: no hay nada que leer.

    already_read = getattr(orch, "_files_read_this_mission", set())
    if os.path.normcase(filepath) in already_read:
        return None

    return (
        f"[ERROR] Debes leer '{target}' antes de parchearlo.\n"
        f"El archivo ya existe en el disco y aún no lo has inspeccionado en esta misión, "
        f"así que no conoces su texto ni su sangría exactos. Parchear a ciegas provoca el "
        f"fallo 'No se encontraron bloques de parche válidos'.\n"
        f"👉 Llama primero a read_file(target='{target}', start_line=X, end_line=Y) sobre el "
        f"rango que vas a modificar y reenvía el parche copiando el texto literal del disco."
    )



# Registro de herramientas: fuente única de verdad.

_SPECS = [
    # Escritura y edición.
    # Crear la carpeta del proyecto modifica el disco y pide el mismo permiso que las escrituras.
    ToolSpec("create_workspace", _h_create_workspace, PermClass.EDIT, mutates_disk=True, target_key="name"),
    ToolSpec("write_file", _h_write_file, PermClass.EDIT, mutates_disk=True, target_key="target"),
    ToolSpec("append_file", _h_append_file, PermClass.EDIT, mutates_disk=True, target_key="target"),
    ToolSpec("edit_file_patch", _h_edit_file_patch, PermClass.EDIT, mutates_disk=True,
             requires_prior_read=True, target_key="target"),
    ToolSpec("apply_patch", _h_apply_patch, PermClass.EDIT, mutates_disk=True,
             requires_prior_read=True, target_key="target"),
    # Mover y borrar dentro del workspace son ediciones, no comandos de shell:
    # no piden permiso humano en modo BUILD.
    ToolSpec("move_file", _h_move_file, PermClass.EDIT, mutates_disk=True, target_key="source"),
    ToolSpec("delete_file", _h_delete_file, PermClass.EDIT, mutates_disk=True, target_key="target"),

    # Lectura e inspección.
    ToolSpec("read_file", _h_read_file, PermClass.READ, target_key="target"),
    ToolSpec("list_directory", _h_list_directory, PermClass.READ, target_key="target"),
    ToolSpec("grep", _h_grep, PermClass.READ, target_key="pattern"),
    ToolSpec("glob", _h_glob, PermClass.READ, target_key="pattern"),
    # `webfetch` va fuera del bucle de eventos: `urlopen` es síncrono, con plazo de 30 s, y
    # bloquearía el audio y los chats. Ver `_fuera_del_bucle`.
    ToolSpec("webfetch", _h_webfetch, PermClass.READ, target_key="url",
             bloquea=True),
    # `websearch` se queda dentro del bucle: al ser async cede el hilo, y su respaldo síncrono
    # corre en un hilo propio. Ver `orchestrator.websearch`.
    ToolSpec("websearch", _h_websearch, PermClass.READ, target_key="query"),
    ToolSpec("question", _h_question, PermClass.READ, target_key="text"),
    ToolSpec("skill", _h_skill, PermClass.READ, target_key="name"),

    # Shell.
    ToolSpec("execute_command", _h_execute_command, PermClass.BASH, mutates_disk=True, target_key="command"),

    # `mcp_call` puede tocar red, archivos o servicios externos, según el servidor: mismo riesgo
    # que `execute_command`.
    ToolSpec("mcp_call", _h_mcp_call, PermClass.BASH, mutates_disk=False, target_key="herramienta"),
    # Registrar un servidor escribe el JSON del registro, pero no ejecuta nada por su cuenta:
    # el riesgo lo tiene el comando que lo instala.
    ToolSpec("mcp_registrar_servidor", _h_mcp_registrar_servidor, PermClass.EDIT, mutates_disk=True, target_key="nombre"),

    # Compiladores de entregables.
    ToolSpec("compile_html_to_pdf", _h_compile_html_to_pdf, PermClass.EDIT, mutates_disk=True, target_key="pdf_path"),
    # Word, Excel y PowerPoint van fuera del bucle: su respaldo bloquearía las llamadas.
    # El PDF no: usa Playwright, que vive en el bucle.
    ToolSpec("compile_json_to_docx", _h_compile_json_to_docx, PermClass.EDIT, mutates_disk=True, target_key="docx_path",
             bloquea=True),
    # Convierte con Office o LibreOffice, que tarda segundos: fuera del bucle, como las fotos.
    ToolSpec("compile_docx_to_pdf", _h_compile_docx_to_pdf, PermClass.EDIT, mutates_disk=True, target_key="pdf_path",
             bloquea=True),
    ToolSpec("compile_json_to_xlsx", _h_compile_json_to_xlsx, PermClass.EDIT, mutates_disk=True, target_key="xlsx_path",
             bloquea=True),
    ToolSpec("compile_yaml_to_pptx", _h_compile_yaml_to_pptx, PermClass.EDIT, mutates_disk=True, target_key="pptx_path",
             bloquea=True),
    # En una misión de la PC no pasa por aquí: está en REMOTE_TOOLS
    # (remote_dispatch._r_compile_json_to_project).
    ToolSpec("compile_json_to_project", _h_compile_json_to_project, PermClass.EDIT, mutates_disk=True,
             target_key="destino", bloquea=True),
    # Abrir solo lee; las fotos van a temporales de Atlas, no al proyecto.
    # Editar escribe una copia nueva, nunca el original.
    ToolSpec("abrir_documento", _h_abrir_documento, PermClass.READ, target_key="ruta", bloquea=True),
    ToolSpec("editar_documento", _h_editar_documento, PermClass.EDIT, mutates_disk=True, target_key="salida",
             bloquea=True),

    # Generación visual y multimedia con IA.
    ToolSpec("generate_image", _h_generate_image, PermClass.EDIT, mutates_disk=True, target_key="target"),

    # Navegación e inspección gráfica en vivo.
    ToolSpec("take_web_screenshot", _h_take_web_screenshot, PermClass.READ, target_key="url"),
    ToolSpec("inspect_web", _h_inspect_web, PermClass.READ, target_key="url"),

    # Planificación y seguimiento.
    ToolSpec("todo_write", _h_todo_write, PermClass.DONE, mutates_disk=True),
    # `reportar` no escribe en el disco ni pide nada al usuario: a efectos de permisos es una
    # lectura, también en solo lectura.
    ToolSpec("reportar", _h_reportar, PermClass.READ, target_key="texto"),

    # Control de flujo: lo resuelve el orquestador.
    ToolSpec("done", None, PermClass.DONE, is_control=True),
    # Es una lectura, para valer también en solo lectura: el permiso que cuenta
    # es el del comando real (`_desenvolver_comando`).
    ToolSpec("comando", None, PermClass.READ, is_control=True, target_key="nombre"),
]

TOOL_REGISTRY: Dict[str, ToolSpec] = {spec.name: spec for spec in _SPECS}


# API pública.

def get_spec(name: str) -> Optional[ToolSpec]:
    return TOOL_REGISTRY.get(name)


def permission_aliases(tool: str) -> list:
    """Alias de permiso de una herramienta, derivados del registro."""
    spec = TOOL_REGISTRY.get(tool)
    if spec is None:
        return [tool]
    return [tool, spec.permission]


def is_registered(name: str) -> bool:
    return name in TOOL_REGISTRY


def mutating_tools() -> list:
    return [s.name for s in _SPECS if s.mutates_disk]


async def dispatch(name: str, ctx: ToolContext) -> ToolResult:
    """Ejecuta una herramienta del registro y devuelve siempre un `ToolResult`.

    `done` no se despacha aquí: el orquestador la resuelve, porque muta el estado del bucle de
    misión.
    """
    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        disponibles = ", ".join(sorted(TOOL_REGISTRY.keys()))
        return ToolResult(
            output=f"[ERROR] Herramienta '{name}' no registrada. Herramientas disponibles: {disponibles}"
        )

    if spec.is_control:
        return ToolResult(output=f"[ERROR] '{name}' es una herramienta de control y no puede despacharse aquí.")

    # Si los argumentos no se pudieron leer, se devuelve el diagnóstico: ejecutar con vacíos daría
    # un error sobre el parámetro equivocado.
    diagnostico = ctx.arg("__argumentos_ilegibles__")
    if diagnostico:
        truncado = bool(diagnostico.get("truncado"))
        motivo = (
            "la respuesta se cortó por longitud antes de terminar"
            if truncado
            else "el JSON llegó mal formado: comillas, saltos de línea o acentos graves sin escapar"
        )
        causa = (
            "el contenido que intentabas enviar no cabe en un solo mensaje"
            if truncado
            else "escribir texto largo con comillas y bloques de código dentro de un JSON "
                 "es frágil, y basta un carácter para invalidarlo entero"
        )
        return ToolResult(output=(
            f"[ERROR] Tus argumentos para '{name}' no se pudieron leer: {motivo}. "
            f"Se recibieron {diagnostico.get('recibido', 0)} caracteres y terminaban en: "
            f"…{diagnostico.get('muestra_final', '')}\n\n"
            f"⚠️ NO es un problema de formato de la herramienta ni de un parámetro que falte: "
            f"{causa}.\n\n"
            f"👉 Divídelo: llama a `write_file` con la PRIMERA parte del contenido y después a "
            f"`append_file` con cada parte siguiente. Trozos de 100-150 líneas.\n"
            f"👉 Si era un documento largo (README, documentación), escríbelo por secciones."
        ))

    # Una llamada cortada no se ejecuta: el reparador de JSON puede devolver un diccionario válido
    # con contenido mutilado.
    truncada = ctx.arg("__llamada_truncada__")
    if truncada:
        objetivo = ctx.arg(spec.target_key) if spec.target_key else ""
        return ToolResult(output=(
            f"[ERROR] Esta llamada a '{name}' llegó cortada"
            f"{f' y NO se escribió {objetivo}' if objetivo else ''}: "
            f"{truncada.get('motivo', 'argumentos incompletos')}, "
            f"{truncada.get('recibido', 0)} caracteres recibidos.\n\n"
            f"⚠️ No se ha ejecutado nada de esta llamada. Lo que hicieras ANTES en este "
            f"mismo turno sí está hecho; comprueba el resultado de esas llamadas y no lo "
            f"repitas.\n\n"
            f"👉 Reenvía SOLO este archivo, en un turno para él solo, sin agrupar con otros. "
            f"Si aun así no cabe, escríbelo por partes: `write_file` con la primera y "
            f"`append_file` con cada una de las siguientes, de 100-150 líneas."
        ))

    # Barrera read-before-edit.
    if spec.requires_prior_read and spec.target_key:
        # Resuelve el objetivo igual que el handler, que conoce los alias.
        # Mirar solo `target` dejaría sin barrera a `edit_file_patch(path=...)`.
        objetivo = ctx.arg(spec.target_key)
        resolver = getattr(ctx.orch, "_get_target_from_args", None)
        if not objetivo and spec.target_key == "target" and callable(resolver):
            objetivo = resolver(ctx.args)
        barrier = check_read_before_edit(ctx.orch, objetivo)
        if barrier:
            return ToolResult(output=barrier)

    try:
        if spec.bloquea:
            raw = await _fuera_del_bucle(spec, ctx)
        else:
            raw = await spec.handler(ctx)
    except Exception as e:
        return ToolResult(output=f"[ERROR] Fallo ejecutando '{name}': {type(e).__name__}: {e}")

    if isinstance(raw, ToolResult):
        return raw
    return ToolResult(output=raw if raw is not None else "")
