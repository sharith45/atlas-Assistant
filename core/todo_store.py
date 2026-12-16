"""Lista de tareas viva de una misión, compartida por todos los modos del agente.

Solo un `in_progress` a la vez. Se persiste en Markdown y se emite a la GUI.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional

from rich.console import Console

console = Console()

PENDING = "pending"
IN_PROGRESS = "in_progress"
COMPLETED = "completed"

VALID_STATES = (PENDING, IN_PROGRESS, COMPLETED)

_STATE_ICON = {
    PENDING: "[ ]",
    IN_PROGRESS: "[~]",
    COMPLETED: "[x]",
}

_STATE_COLOR = {
    PENDING: "dim",
    IN_PROGRESS: "bold yellow",
    COMPLETED: "green",
}


@dataclass
class TodoItem:
    """Una entrada de la lista de tareas.

    `content` va en imperativo y `active_form` en gerundio; este se muestra mientras
    la tarea está en curso.
    """
    content: str
    status: str = PENDING
    active_form: str = ""

    def normalized(self) -> "TodoItem":
        status = (self.status or PENDING).strip().lower()
        if status not in VALID_STATES:
            status = PENDING
        return TodoItem(
            content=(self.content or "").strip(),
            status=status,
            active_form=(self.active_form or "").strip() or (self.content or "").strip(),
        )


class TodoStore:
    """Gestiona la lista de tareas de la misión activa, guardada en `atlas_cache/todos/`,
    fuera del workspace.

    El modelo solo usa `todo_write` y el resumen de `pending_summary()`.
    """

    FILENAME = ".atlas_todo.md"
    STATE_SUBDIR = os.path.join("atlas_cache", "todos")

    def __init__(self, workspace_dir: str, gui: Any = None, project_root: str = None,
                 mission_key: str = None):
        self.workspace_dir = os.path.abspath(workspace_dir)
        self.gui = gui
        self.project_root = os.path.abspath(project_root or os.getcwd())
        # Clave explícita de la lista: la navegación no tiene carpeta de workspace que la deduzca.
        # Sin ella, dos misiones seguidas compartirían lista.
        self._clave_explicita = mission_key
        self.items: List[TodoItem] = []
        self._load()

    @classmethod
    def for_orchestrator(cls, orch: Any) -> "TodoStore":
        # La GUI cuelga de sitios distintos según el arranque; `_chat_gui()` la pide y
        # firma lo que emite un agente, para que su lista quede en su tarjeta.
        buscar = getattr(orch, "_chat_gui", None)
        gui = buscar() if callable(buscar) else (
            getattr(orch, "gui", None)
            or getattr(getattr(orch, "api", None), "gui", None)
            or getattr(getattr(orch, "controller", None), "gui", None)
        )
        carpeta = getattr(orch, "workspace_dir", None) or os.getcwd()
        # Un agente suelto trabaja en `agentes/<nombre>/trabajo`; su clave es el nombre,
        # porque «trabajo» sola no distingue agentes.
        clave = None
        m = getattr(orch, "manifiesto", None)
        nombre = str(getattr(m, "nombre", "") or "") if m is not None else ""
        if nombre and os.path.basename(os.path.abspath(carpeta).rstrip(os.sep)) == "trabajo":
            clave = f"agente_{nombre}"
        return cls(
            carpeta,
            gui=gui,
            project_root=getattr(orch, "project_root", None),
            mission_key=clave,
        )

    @property
    def _mission_key(self) -> str:
        """Nombre estable de la misión: el de su carpeta en `workspace/`. Sin carpeta usa
        `workspace`, que no escribe archivos de proyecto.
        """
        if self._clave_explicita:
            return self._clave_explicita
        return os.path.basename(self.workspace_dir.rstrip(os.sep) or self.workspace_dir) or "root"

    @property
    def filepath(self) -> str:
        return os.path.join(self.project_root, self.STATE_SUBDIR, f"{self._mission_key}.md")

    @property
    def _legacy_filepath(self) -> str:
        """Ruta antigua del archivo, dentro del workspace de la misión."""
        return os.path.join(self.workspace_dir, self.FILENAME)

    def _load(self) -> None:
        """Recupera el estado guardado en el bloque JSON del archivo. Si solo existe la
        ruta antigua, la migra una vez y borra el archivo suelto.
        """
        source = self.filepath
        legacy = False
        if not os.path.exists(source) and os.path.exists(self._legacy_filepath):
            source = self._legacy_filepath
            legacy = True

        if not os.path.exists(source):
            return
        try:
            with open(source, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
        except Exception:
            return

        marker = "<!-- atlas-todo-state:"
        start = content.find(marker)
        if start == -1:
            return
        start += len(marker)
        end = content.find("-->", start)
        if end == -1:
            return
        try:
            raw = json.loads(content[start:end].strip())
            self.items = [TodoItem(**item).normalized() for item in raw]
        except Exception:
            self.items = []
            return

        if legacy:
            self._save()
            try:
                os.remove(self._legacy_filepath)
            except Exception:
                pass

    def _save(self) -> None:
        try:
            # Escribe el archivo entero o nada (`core.paths.escribir_entero`), para que un
            # corte a mitad no deje la lista sin su estado.
            from core.paths import escribir_entero
            escribir_entero(self.filepath, self.to_markdown() + "\n\n<!-- atlas-todo-state: "
                            + json.dumps([asdict(i) for i in self.items], ensure_ascii=False) + " -->\n")
        except Exception as e:
            console.print(f"[bold red]⚠️ [Todo] No se pudo guardar la lista de tareas: {e}[/bold red]")

    def write(self, todos: List[Dict[str, Any]]) -> str:
        """Reemplaza la lista completa, validando el invariante de estados.
        Cada llamada recibe la lista entera, no deltas.
        """
        if not isinstance(todos, list):
            return "[ERROR] 'todos' debe ser una lista de objetos con los campos content, status y active_form."

        parsed: List[TodoItem] = []
        for raw in todos:
            if isinstance(raw, str):
                parsed.append(TodoItem(content=raw).normalized())
                continue
            if not isinstance(raw, dict):
                return f"[ERROR] Entrada de tarea inválida: {raw!r}. Se esperaba un objeto o una cadena."
            parsed.append(TodoItem(
                content=raw.get("content", ""),
                status=raw.get("status", PENDING),
                active_form=raw.get("active_form") or raw.get("activeForm", ""),
            ).normalized())

        parsed = [p for p in parsed if p.content]
        if not parsed:
            return "[ERROR] La lista de tareas está vacía. Envía al menos una tarea con contenido."

        in_progress = [p for p in parsed if p.status == IN_PROGRESS]
        if len(in_progress) > 1:
            nombres = ", ".join(f"'{p.content}'" for p in in_progress)
            return (
                f"[ERROR] Solo puede haber UNA tarea en estado 'in_progress' a la vez, "
                f"y enviaste {len(in_progress)}: {nombres}.\n"
                f"👉 Deja en 'in_progress' únicamente la tarea que estás ejecutando ahora "
                f"y marca el resto como 'pending' o 'completed'."
            )

        self.items = parsed
        self._save()
        self._emit_to_gui()
        self._print()

        return f"[SUCCESS] Lista de tareas actualizada.\n{self.to_markdown()}"

    def reiniciar(self) -> None:
        """Vacía la lista al empezar un encargo nuevo: la clave de un agente de Atlas no
        cambia, así que la heredaría.

        No usa `write([])`, porque una lista vacía es un error.
        """
        self.items = []
        try:
            if os.path.isfile(self.filepath):
                os.remove(self.filepath)
        except Exception as e:
            console.print(f"[yellow]⚠️ No se pudo limpiar la lista anterior: {e}[/yellow]")

    def current(self) -> Optional[TodoItem]:
        for item in self.items:
            if item.status == IN_PROGRESS:
                return item
        return None

    def stats(self) -> Dict[str, int]:
        return {
            "total": len(self.items),
            COMPLETED: sum(1 for i in self.items if i.status == COMPLETED),
            IN_PROGRESS: sum(1 for i in self.items if i.status == IN_PROGRESS),
            PENDING: sum(1 for i in self.items if i.status == PENDING),
        }

    def all_completed(self) -> bool:
        return bool(self.items) and all(i.status == COMPLETED for i in self.items)

    def pending_summary(self) -> str:
        """Resumen compacto para reinyectar al modelo entre turnos."""
        if not self.items:
            return ""
        s = self.stats()
        lines = [f"📋 Lista de tareas: {s[COMPLETED]}/{s['total']} completadas."]
        active = self.current()
        if active:
            lines.append(f"➤ En curso: {active.active_form}")
        pendientes = [i.content for i in self.items if i.status == PENDING]
        if pendientes:
            lines.append("Pendientes: " + "; ".join(pendientes))
        return "\n".join(lines)

    def to_markdown(self) -> str:
        if not self.items:
            return "# 📋 Tareas de la misión\n\n_Sin tareas registradas._"
        s = self.stats()
        lines = [
            "# 📋 Tareas de la misión",
            "",
            f"Progreso: **{s[COMPLETED]}/{s['total']}** completadas.",
            "",
        ]
        for item in self.items:
            label = item.active_form if item.status == IN_PROGRESS else item.content
            lines.append(f"- {_STATE_ICON[item.status]} {label}")
        return "\n".join(lines)

    def _print(self) -> None:
        """Pinta la lista en consola sin tumbar la misión. Una consola cp1252 no codifica
        los emojis y lanza UnicodeEncodeError.
        """
        s = self.stats()
        try:
            console.print(f"[bold cyan]📋 \\[Tareas] {s[COMPLETED]}/{s['total']} completadas[/bold cyan]")
            for item in self.items:
                label = item.active_form if item.status == IN_PROGRESS else item.content
                color = _STATE_COLOR[item.status]
                # Los iconos llevan corchetes escapados para que Rich no los tome por etiquetas
                # de marcado.
                icono = _STATE_ICON[item.status].replace("[", "\\[")
                console.print(f"   [{color}]{icono} {label}[/{color}]")
        except UnicodeEncodeError:
            try:
                print(f"[Tareas] {s[COMPLETED]}/{s['total']} completadas")
                for item in self.items:
                    label = item.active_form if item.status == IN_PROGRESS else item.content
                    print(f"   {_STATE_ICON[item.status]} {label}".encode("ascii", "replace").decode("ascii"))
            except Exception:
                pass
        except Exception:
            pass

    def _emit_to_gui(self) -> None:
        if not self.gui:
            return

        pasos_signal = getattr(self.gui, "update_task_steps_signal", None)
        if pasos_signal is not None:
            try:
                # La tarjeta se toma de la tarea de fondo en curso (`core/tareas.py`). Con
                # varias misiones a la vez, la activa no identifica ninguna.
                from core.tareas import tarea_actual
                pasos_signal.emit([asdict(i) for i in self.items], tarea_actual.get())
            except Exception:
                pass

        signal = getattr(self.gui, "append_chat_signal", None)
        if signal is None:
            return

        s = self.stats()
        rows = []
        for item in self.items:
            label = item.active_form if item.status == IN_PROGRESS else item.content
            if item.status == COMPLETED:
                icon, style = "✓", "color:#22c55e;text-decoration:line-through;opacity:.7"
            elif item.status == IN_PROGRESS:
                icon, style = "◐", "color:#eab308;font-weight:600"
            else:
                icon, style = "○", "color:var(--text-sub);opacity:.8"
            rows.append(
                f'<div style="display:flex;gap:8px;align-items:flex-start;padding:2px 0;{style}">'
                f'<span>{icon}</span><span>{_escape(label)}</span></div>'
            )

        pct = int((s[COMPLETED] / s["total"]) * 100) if s["total"] else 0
        html = f"""<div style="background:rgba(99,102,241,.05);border:1px solid rgba(99,102,241,.2);border-radius:8px;padding:10px;margin:6px 0;font-family:sans-serif;font-size:12px;">
    <div style="font-weight:600;color:#6366f1;margin-bottom:6px;">📋 Tareas de la misión — {s[COMPLETED]}/{s['total']}</div>
    <div style="background:rgba(0,0,0,.15);border-radius:99px;height:4px;margin-bottom:8px;overflow:hidden;">
        <div style="width:{pct}%;height:100%;background:#6366f1;"></div>
    </div>
    {''.join(rows)}
</div>"""
        try:
            signal.emit("system_todo", html.strip())
        except Exception:
            pass


def _escape(text: str) -> str:
    import html as _html
    return _html.escape(str(text))
