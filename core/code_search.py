"""Localizador de archivos y símbolos del proyecto, sin llamadas al LLM."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import List, Optional

# Directorios que nunca aportan señal y sí mucho ruido.
IGNORED_DIRS = {
    "__pycache__", ".git", ".idea", ".vscode", "node_modules", "venv", ".venv",
    "env", "atlas_cache", "dist", "build", ".pytest_cache", ".mypy_cache",
    "site-packages", ".next", "downloads", "browser_profile",
}

# Extensiones donde tiene sentido buscar declaraciones y referencias.
CODE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs", ".rb", ".php",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".sh", ".ps1", ".sql", ".html", ".css",
    ".json", ".yaml", ".yml", ".toml", ".md",
}

MAX_FILE_BYTES = 2_000_000
MAX_RESULTS_PER_SECTION = 40


@dataclass
class Hit:
    """Una coincidencia concreta en un archivo."""
    path: str          # ruta relativa a la raíz del proyecto
    line: int
    text: str
    kind: str = ""     # 'class', 'def', 'import', 'ref'...

    @property
    def location(self) -> str:
        return f"{self.path}:{self.line}"


@dataclass
class SearchResult:
    query: str
    project_root: str
    files: List[str] = field(default_factory=list)        # archivos cuyo nombre coincide
    declarations: List[Hit] = field(default_factory=list)  # dónde se define
    references: List[Hit] = field(default_factory=list)    # dónde se usa
    truncated: bool = False
    error: str = ""

    @property
    def total(self) -> int:
        return len(self.files) + len(self.declarations) + len(self.references)

    @property
    def is_empty(self) -> bool:
        return self.total == 0

    # Render a consola (Rich).

    def to_console(self) -> str:
        if self.error:
            return f"[bold red]✗ {self.error}[/bold red]"

        if self.is_empty:
            return (
                f"[yellow]Sin coincidencias para[/yellow] [bold]{self.query}[/bold]\n"
                f"[dim]Probé por nombre de archivo, declaración y referencia bajo "
                f"{self._short_root()}[/dim]"
            )

        out = [f"[bold cyan]🔎 Resultados para[/bold cyan] [bold]{self.query}[/bold]"]

        if self.files:
            out.append(f"\n[bold green]📁 Archivos ({len(self.files)})[/bold green]")
            for p in self.files:
                size = self._size_of(p)
                out.append(f"   [green]{p}[/green][dim]{size}[/dim]")

        if self.declarations:
            out.append(f"\n[bold magenta]📌 Declarado en ({len(self.declarations)})[/bold magenta]")
            for h in self.declarations:
                out.append(f"   [magenta]{h.location}[/magenta]  [dim]{self._clip(h.text)}[/dim]")

        if self.references:
            out.append(f"\n[bold blue]🔗 Referenciado en ({len(self.references)})[/bold blue]")
            for h in self.references:
                out.append(f"   [blue]{h.location}[/blue]  [dim]{self._clip(h.text)}[/dim]")

        if self.truncated:
            out.append("\n[dim]… resultados recortados. Afina la búsqueda para ver el resto.[/dim]")

        return "\n".join(out)

    # Render a la GUI.

    def to_html(self) -> str:
        import html as _html

        def esc(t):
            return _html.escape(str(t))

        if self.error:
            return (
                f'<div style="background:rgba(239,68,68,.06);border:1px solid rgba(239,68,68,.25);'
                f'border-radius:8px;padding:10px;font-family:sans-serif;font-size:12px;color:#ef4444;">'
                f'✗ {esc(self.error)}</div>'
            )

        if self.is_empty:
            return (
                f'<div style="background:rgba(234,179,8,.06);border:1px solid rgba(234,179,8,.25);'
                f'border-radius:8px;padding:10px;font-family:sans-serif;font-size:12px;">'
                f'<b>Sin coincidencias para «{esc(self.query)}»</b>'
                f'<div style="opacity:.7;margin-top:4px;">Se buscó por nombre de archivo, '
                f'declaración y referencia.</div></div>'
            )

        def seccion(titulo, color, items, render):
            if not items:
                return ""
            filas = "".join(render(i) for i in items)
            return (
                f'<div style="margin-top:8px;"><div style="font-weight:600;color:{color};'
                f'margin-bottom:4px;">{titulo} ({len(items)})</div>{filas}</div>'
            )

        mono = "font-family:ui-monospace,SFMono-Regular,Consolas,monospace;"

        html_files = seccion("📁 Archivos", "#22c55e", self.files, lambda p:
            f'<div style="{mono}padding:1px 0;">{esc(p)}'
            f'<span style="opacity:.55;">{esc(self._size_of(p))}</span></div>')

        def fila_hit(h):
            return (
                f'<div style="{mono}padding:1px 0;display:flex;gap:8px;">'
                f'<span style="flex-shrink:0;">{esc(h.location)}</span>'
                f'<span style="opacity:.6;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">'
                f'{esc(self._clip(h.text))}</span></div>'
            )

        html_decl = seccion("📌 Declarado en", "#a855f7", self.declarations, fila_hit)
        html_refs = seccion("🔗 Referenciado en", "#3b82f6", self.references, fila_hit)

        aviso = ('<div style="opacity:.6;margin-top:6px;">… resultados recortados.</div>'
                 if self.truncated else "")

        return (
            f'<div style="background:rgba(99,102,241,.05);border:1px solid rgba(99,102,241,.2);'
            f'border-radius:8px;padding:10px;margin:6px 0;font-family:sans-serif;font-size:11.5px;">'
            f'<div style="font-weight:600;color:#6366f1;">🔎 {esc(self.query)}</div>'
            f'{html_files}{html_decl}{html_refs}{aviso}</div>'
        )

    # Auxiliares.

    def _short_root(self) -> str:
        return os.path.basename(self.project_root.rstrip(os.sep)) or self.project_root

    def _size_of(self, rel_path: str) -> str:
        try:
            b = os.path.getsize(os.path.join(self.project_root, rel_path))
        except OSError:
            return ""
        if b < 1024:
            return f"  ({b} B)"
        if b < 1024 * 1024:
            return f"  ({b / 1024:.1f} KB)"
        return f"  ({b / (1024 * 1024):.1f} MB)"

    @staticmethod
    def _clip(text: str, width: int = 90) -> str:
        t = " ".join(str(text).split())
        return t if len(t) <= width else t[: width - 1] + "…"


class CodeSearch:
    """Busca archivos, declaraciones y referencias por el árbol del proyecto."""

    def __init__(self, project_root: str, ignored_dirs: Optional[set] = None):
        self.project_root = os.path.abspath(project_root)
        self.ignored = ignored_dirs if ignored_dirs is not None else IGNORED_DIRS

    # API pública.

    def search(self, query: str) -> SearchResult:
        query = (query or "").strip()
        result = SearchResult(query=query, project_root=self.project_root)

        if not query:
            result.error = "Indica qué buscar. Ejemplo: /search main.py"
            return result
        if not os.path.isdir(self.project_root):
            result.error = f"La raíz del proyecto no existe: {self.project_root}"
            return result

        looks_like_file = bool(re.search(r"\.\w{1,6}$", query)) or "/" in query or "\\" in query

        archivos = self._walk()

        result.files = self._match_filenames(archivos, query)

        # Para un nombre de archivo no hay declaración: se buscan quienes lo importan o
        # lo mencionan. Para un símbolo se buscan su def/class.
        if looks_like_file:
            base = os.path.basename(query)
            stem = os.path.splitext(base)[0]
            result.references = self._grep(archivos, self._filename_pattern(base, stem),
                                           exclude=set(result.files))
        else:
            result.declarations = self._grep(archivos, self._declaration_pattern(query), kind="decl")
            declaradas = {h.location for h in result.declarations}
            result.references = [
                h for h in self._grep(archivos, self._reference_pattern(query))
                if h.location not in declaradas
            ]

        result.truncated = any([
            len(result.files) >= MAX_RESULTS_PER_SECTION,
            len(result.declarations) >= MAX_RESULTS_PER_SECTION,
            len(result.references) >= MAX_RESULTS_PER_SECTION,
        ])
        return result

    # Interno.

    def _walk(self) -> List[str]:
        encontrados = []
        for root, dirs, files in os.walk(self.project_root):
            dirs[:] = [d for d in dirs if d not in self.ignored and not d.startswith(".")]
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext and ext not in CODE_EXTENSIONS:
                    continue
                full = os.path.join(root, f)
                try:
                    if os.path.getsize(full) > MAX_FILE_BYTES:
                        continue
                except OSError:
                    continue
                encontrados.append(os.path.relpath(full, self.project_root).replace("\\", "/"))
        return encontrados

    def _match_filenames(self, archivos: List[str], query: str) -> List[str]:
        q = query.replace("\\", "/").lower()
        base_q = os.path.basename(q)

        exactos, parciales = [], []
        for rel in archivos:
            low = rel.lower()
            base = os.path.basename(low)
            if base == base_q or low == q or low.endswith("/" + q):
                exactos.append(rel)
            elif base_q in base:
                parciales.append(rel)

        # Los exactos primero; dentro de cada grupo, los menos anidados arriba.
        exactos.sort(key=lambda p: (p.count("/"), p))
        parciales.sort(key=lambda p: (p.count("/"), p))
        return (exactos + parciales)[:MAX_RESULTS_PER_SECTION]

    @staticmethod
    def _declaration_pattern(sym: str) -> re.Pattern:
        s = re.escape(sym)
        return re.compile(
            rf"^\s*(?:class|def|async\s+def|function|const|let|var|type|interface|struct|fn|public|private)\s+{s}\b"
            rf"|^\s*{s}\s*[:=]\s*(?:function|lambda|\()",
            re.IGNORECASE,
        )

    @staticmethod
    def _reference_pattern(sym: str) -> re.Pattern:
        return re.compile(rf"\b{re.escape(sym)}\b")

    @staticmethod
    def _filename_pattern(base: str, stem: str) -> re.Pattern:
        """Referencias reales a un archivo: el nombre completo con extensión, o el radical solo en
        un import o una ruta.

        El radical a secas casa con `--bg-main` o con el selector `main`.
        """
        b, s = re.escape(base), re.escape(stem)
        return re.compile(
            rf"{b}"                                    # main.py literal
            rf"|(?:^|\s)(?:from|import)\s+{s}\b"       # import main / from main
            rf"|\bimport\s+.*\b{s}\b"                  # from x import main
            rf"|(?:require|include|source)\s*\(?\s*['\"][^'\"]*{s}"  # require('./main')
            rf"|['\"][^'\"]*/{s}\.",                   # rutas tipo "src/main."
            re.MULTILINE,
        )

    def _grep(self, archivos: List[str], pattern: re.Pattern,
              kind: str = "ref", exclude: Optional[set] = None) -> List[Hit]:
        exclude = exclude or set()
        hits: List[Hit] = []
        for rel in archivos:
            if len(hits) >= MAX_RESULTS_PER_SECTION:
                break
            if rel in exclude:
                continue
            full = os.path.join(self.project_root, rel)
            try:
                with open(full, "r", encoding="utf-8", errors="ignore") as f:
                    for n, linea in enumerate(f, 1):
                        if pattern.search(linea):
                            hits.append(Hit(path=rel, line=n, text=linea.rstrip(), kind=kind))
                            if len(hits) >= MAX_RESULTS_PER_SECTION:
                                break
            except OSError:
                continue
        return hits
