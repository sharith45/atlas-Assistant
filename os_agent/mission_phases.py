"""Brújula de fase del Agente OS, deducida del disco y de los hechos verificados.
Impide `done` sin la evidencia de `evidencia_faltante`.
"""

from __future__ import annotations

import colorsys
import html as _html_std
import logging
import os
import pathlib
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import unquote, urlsplit

logger = logging.getLogger("atlas")


# Fases y habilidades

FASES: List[Tuple[str, str]] = [
    ("entender", "Entender"),
    ("planificar", "Planificar"),
    ("backend", "Backend"),
    ("frontend", "Frontend"),
    ("diseno", "Diseño"),
    # Word, presentación, Excel o PDF: no tienen servidor ni página. Va tras
    # `diseno` para no arrastrar una habilidad de backend ya cargada.
    ("documento", "Documento"),
    ("ejecutar", "Ejecutar"),
    ("verificar", "Verificar"),
    ("auditar", "Auditar"),
    ("entregar", "Entregar"),
]
_ORDEN_FASE = {clave: i for i, (clave, _) in enumerate(FASES)}
_LABEL_FASE = dict(FASES)

# Dos ejes independientes: la columna (la capa, según el disco) y la faceta (la clase de trabajo,
# según el objetivo, el plan y las tareas).

# El tope real es de tokens (`TOPE_TOKENS_SKILLS`): cada habilidad cuesta distinto.
TOPE_SKILLS_A_LA_VEZ = 2
TOPE_TOKENS_SKILLS = 7000

SKILLS_POR_FASE: Dict[str, List[str]] = {
    "backend": ["development_backend_architect"],
    "frontend": ["development_frontend_architect"],
    "diseno": ["creative_design_frontend_design"],
    # Habilidades separadas: el tope es de tokens y una web estática no necesita la del servidor.
    # La de entrega, siempre que algo salga.
    "auditar": ["security_audit"],
    "verificar": ["security_web_audit"],
    "entregar": ["security_web_audit"],
}

# El acompañante solo se propone en las fases que lo admiten: el estilo de una web no cambia cómo
# se diseña un endpoint.
SKILLS_POR_FACETA: Dict[str, List[str]] = {
    "diseno": ["creative_design_frontend_design"],
    "componentes": ["development_senior_frontend"],
    "juego": ["game_pygame"],
}

# Plantilla sin scripts: no se propone aunque esté en disco.
# Sigue en `SKILLS_POR_FACETA` para que `_SKILLS_DE_CAPA` la clasifique como frontend.
_SKILLS_SIN_PROPONER = frozenset({"development_senior_frontend"})

# Sin ficheros la fase es `planificar`; el primer HTML la pasa a `frontend`.
# `planificar` admite diseño: el aspecto se decide antes de la página.
_FASES_DE_FACETA: Dict[str, frozenset] = {
    "diseno": frozenset({"planificar", "frontend", "diseno"}),
    "componentes": frozenset({"planificar", "frontend", "diseno"}),
    "juego": frozenset({"backend", "frontend", "diseno", "ejecutar", "verificar"}),
}

# Palabras del encargo que delatan cada faceta, con su peso. Son las que usan el usuario
# y el plan maestro.
_SENALES_FACETA: Dict[str, List[Tuple[str, int]]] = {
    "diseno": [
        ("diseño", 3), ("diseno", 3), ("estética", 3), ("estetica", 3),
        ("bonito", 3), ("atractiv", 3), ("landing", 3), ("maquetac", 2),
        ("moderno", 2), ("moderna", 2), ("elegante", 2), ("paleta", 2),
        ("visual", 2), ("animac", 2), ("tema oscuro", 2), ("dark mode", 2),
        ("glassmorph", 2), ("tipograf", 2), ("estilo facebook", 3),
        ("como facebook", 3), ("estilo instagram", 3), ("responsiv", 1),
        ("ux", 2), ("ui", 2), ("frontend", 3), ("react", 2), ("web", 2),
        ("dashboard", 3), ("portal", 2), ("interfaz", 3), ("spa", 2),
    ],
    "componentes": [
        ("componente", 3), ("react", 3), ("vue", 3), ("svelte", 3),
        ("design system", 3), ("sistema de diseño", 3), ("tokens de diseño", 3),
        ("spa", 2), ("dashboard", 2), ("panel de control", 2), ("ui", 2),
    ],
    "juego": [
        ("pygame", 4), ("videojuego", 4), ("juego", 3), ("sprite", 3),
        ("arcade", 3), ("plataformas", 2), ("jugador", 2), ("enemigo", 2),
        # `puntuaci` pesa 1: sola no llega al umbral. Un juego se delata por `pygame`, `sprite`,
        # `jugador` o `colisi`.
        ("colisi", 2), ("puntuaci", 1), ("fotograma", 2), ("nivel", 1),
    ],
}

# Umbral a partir del cual una faceta se considera pedida. Por debajo no se sugiere
# acompañante.
_UMBRAL_FACETA = 4

# Agujas de dos o tres letras: palabra suelta, sin letra detrás ("ui" no casa en "quiero"). Las
# largas casan como prefijo.
_LARGO_AGUJA_SUELTA = 3


def _patron_suelta(aguja: str):
    """La palabra suelta: límite por delante y ninguna letra detrás."""
    return re.compile(r"\b" + re.escape(aguja) + r"(?![a-záéíóúüñ])", re.IGNORECASE)


_AGUJAS_SUELTAS: Dict[str, Any] = {}
for _senales in _SENALES_FACETA.values():
    for _aguja, _ in _senales:
        if len(_aguja) <= _LARGO_AGUJA_SUELTA and _aguja not in _AGUJAS_SUELTAS:
            _AGUJAS_SUELTAS[_aguja] = _patron_suelta(_aguja)


def _menciona(aguja: str, texto: str, suelta: bool = False) -> bool:
    """Indica si el texto menciona la aguja como palabra, no solo dentro de otra.

    `suelta=True` exige palabra suelta aunque la aguja sea larga: los trozos de nombre de
    `plan_de_skills` no son prefijos.
    """
    patron = _AGUJAS_SUELTAS.get(aguja)
    if patron is None and suelta:
        patron = _patron_suelta(aguja)
    return bool(patron.search(texto)) if patron is not None else aguja in texto


# Texto con el que se explica cada faceta al agente. La clave interna va sin tilde;
# el texto que lee, con ella.
_LABEL_FACETA = {"diseno": "diseño visual", "componentes": "componentes de interfaz",
                 "juego": "un juego"}

# Capa de cada habilidad, derivada de las tablas de arriba y no escrita a mano: una
# lista repetida dos veces se desincroniza.
_SKILLS_DE_CAPA: Dict[str, str] = {}
for _fase, _lista in SKILLS_POR_FASE.items():
    for _s in _lista:
        _SKILLS_DE_CAPA.setdefault(_s, _fase)
for _s in SKILLS_POR_FACETA["diseno"]:
    _SKILLS_DE_CAPA.setdefault(_s, "diseno")
for _s in SKILLS_POR_FACETA["componentes"]:
    _SKILLS_DE_CAPA.setdefault(_s, "frontend")

#: Coste en tokens de cada habilidad, cacheado por fecha de modificación.
_COSTE_SKILL: Dict[str, Tuple[float, int]] = {}


def coste_skill(skill_id: str, prompts_dir: str) -> int:
    """Tokens que cuesta reenviar esta habilidad en cada turno de la misión."""
    ruta = os.path.join(prompts_dir, "skills", skill_id + ".md")
    try:
        mtime = os.path.getmtime(ruta)
    except OSError:
        return 0
    cacheado = _COSTE_SKILL.get(skill_id)
    if cacheado and cacheado[0] == mtime:
        return cacheado[1]
    try:
        # Tokens aproximados: caracteres / 4, no bytes / 4 (las tildes ocupan dos bytes).
        # Caché por fecha de modificación: una lectura por habilidad y proceso.
        with open(ruta, "r", encoding="utf-8", errors="ignore") as f:
            tokens = len(f.read()) // 4
    except OSError:
        return 0
    _COSTE_SKILL[skill_id] = (mtime, tokens)
    return tokens

# Extensiones que delatan cada capa cuando se escriben.
_EXT_BACKEND = {".py", ".go", ".rs", ".java", ".cs", ".php", ".rb", ".sql", ".prisma"}
_EXT_SERVIDOR_JS = {".js", ".ts", ".mjs", ".cjs"}
_EXT_FRONTEND = {".html", ".htm", ".ejs", ".jsx", ".tsx", ".vue", ".svelte", ".hbs", ".pug"}
_EXT_DISENO = {".css", ".scss", ".sass", ".less"}
# Cuentan los ficheros de imagen: un `data:image/svg+xml` incrustado no deja ninguno, y `.ico`
# queda fuera.
_EXT_IMAGEN = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".svg"}
# Documentos que se entregan. La puerta `documento` exige haber mirado sus fotos antes de `done`.
_EXT_OFIMATICA = {".docx", ".pptx", ".xlsx", ".xlsm", ".pdf"}
_SKILL_DE_OFIMATICA = {
    ".docx": "docx_generation", ".dotx": "docx_generation",
    ".pptx": "pptx_generation", ".potx": "pptx_generation",
    ".xlsx": "xlsx_generation", ".xlsm": "xlsx_generation", ".xltx": "xlsx_generation",
    ".pdf": "pdf_generation",
}
# Sin documento en disco, el formato sale del nombre que da el encargo.
# El orden importa: «carta de presentación» es Word, no diapositivas.
_FORMATO_EN_EL_ENCARGO = (
    # Power BI va primero: su guía nombra el Excel de origen; con Excel delante cargaría la
    # habilidad de hojas de cálculo.
    (re.compile(r"\bpower\s?bi\b|\bpbi[xp]\b|\bdax\b|\bpower\s?query\b", re.IGNORECASE), "powerbi_pbip"),
    (re.compile(r"\b(?:word|docx|dotx)\b", re.IGNORECASE), "docx_generation"),
    (re.compile(r"\b(?:power\s?point|pptx|potx|diapositivas?)\b|(?<!carta de )\bpresentaci[oó]n",
                re.IGNORECASE), "pptx_generation"),
    (re.compile(r"\b(?:excel|xlsx|xlsm|xltx)\b|\bhojas? de c[aá]lculo", re.IGNORECASE), "xlsx_generation"),
    # Un texto en PDF se hace en Word y se convierte. No aplica a diseño libre, a editar un PDF
    # existente ni a «tamaño carta».
    (re.compile(r"(?is)^(?!.*\b(?:folletos?|certificados?|diplomas?|invitaci[oó]n(?:es)?|volantes?|afiches?|tarjetas?"
                r"|facturas?|une|unir|junta|juntar|combina\w*|divide|dividir|separa\w*|tacha\w*|edita\w*|rota\w*"
                r"|extrae\w*|comprim\w*|firma\w*)\b)(?!.*\w\.pdf\b)(?!.*tama[nñ]o carta)(?=.*\bpdf\b)"
                r"(?=.*\b(?:informe|trabajo|ensayo|monograf[ií]a|carta|reporte|taller|actividad|apa|referencias"
                r"|hoja de vida|curr[ií]culum|acta|manual|gu[ií]a|propuesta)\b)"),
     "docx_generation"),
    (re.compile(r"\bpdf\b", re.IGNORECASE), "pdf_generation"),
)

_DIRS_IGNORADOS = {
    "node_modules", ".git", "venv", ".venv", "env", "__pycache__", "dist", "build",
    ".next", "target", "atlas_cache", "scratch", ".idea", ".vscode", "downloads",
    "coverage", ".pytest_cache", ".mypy_cache", ".ruff_cache",
}
_NOMBRES_SERVIDOR = {
    "app.py", "server.py", "main.py", "manage.py", "wsgi.py", "asgi.py", "run.py",
    "server.js", "index.js", "app.js", "server.ts", "index.ts", "app.ts", "main.go",
}
_MARCAS_SERVIDOR = (
    "Flask(", "FastAPI(", "express(", "createServer(", "uvicorn", "django",
    "app.listen(", "app.run(", "http.server", "fastify(", "koa(", "gin.Default(",
    "HttpServer", "Sanic(", "Bottle(", "Tornado", "aiohttp.web",
)
_MARCAS_DB = (
    "sqlite3", "sqlalchemy", "SQLAlchemy", "mongoose", "pymongo", "psycopg",
    "mysql", "prisma", "sequelize", "knex", "pg.Pool", "Pool(", "MongoClient",
    "peewee", "tortoise", "create_engine", "better-sqlite3", "TypeORM", "gorm.",
)
_MARCAS_LOGIN = (
    "login", "session", "bcrypt", "jwt", "passport", "werkzeug.security",
    "check_password", "generate_password_hash", "argon2", "scrypt", "authenticate",
    "Authorization", "cookie",
)
#: Carpetas cuyo contenido son pruebas, se llamen como se llamen sus ficheros.
_CARPETAS_DE_TESTS = ("tests", "test", "__tests__", "spec")
_PATRONES_TEST_ARCHIVO = re.compile(r"(^test_.*\.py$|.*_test\.py$|.*\.test\.[jt]sx?$|.*\.spec\.[jt]sx?$|^.*_test\.go$)")

# Solo abre la puerta de evidencia si la invocación va al principio del comando: `pip install
# pytest` no cuenta como correr la suite.
_INICIO_DE_COMANDO = (
    r"(?:^|[\n;&|])\s*"
    r"(?:[A-Za-z_]\w*=\S*\s+)*"
    r"(?:(?:sudo|time|env|nohup|start|call|npx|bunx|pnpm\s+dlx|"
    r"poetry\s+run|pipenv\s+run|uv\s+run|pdm\s+run|rye\s+run)\s+)*"
    r"(?:[.~]?[\w.\-]*[\\/])*"
)
_PATRON_COMANDO_SERVIDOR = re.compile(
    _INICIO_DE_COMANDO + r"(?:"
    r"(?:python3?|py)(?:\.exe)?\s+(?:-\w+\s+)*(?:-m\s+)?[\w./\\-]*"
    r"(?:app|server|main|manage|run|wsgi|asgi|uvicorn|flask|gunicorn|http\.server)"
    r"|uvicorn\b|gunicorn\b|hypercorn\b|waitress-serve\b|daphne\b"
    r"|flask\s+run\b|django-admin\s+runserver\b"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:start|dev|serve)\b"
    r"|node(?:\.exe)?\s+(?:-\S+\s+)*\S*(?:server|app|index|main)"
    r"|nodemon\b|deno\s+run\b|php\s+-S\b|go\s+run\b|cargo\s+run\b|dotnet\s+run\b"
    r"|serve\b|live-server\b|http-server\b"
    r")",
    re.IGNORECASE,
)
_PATRON_COMANDO_PRUEBAS = re.compile(
    _INICIO_DE_COMANDO + r"(?:"
    r"pytest\b|tox\b|nox\b"
    r"|(?:python3?|py)(?:\.exe)?\s+(?:-\w+\s+)*-m\s+(?:pytest|unittest|nose2|tox)\b"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test\b"
    r"|jest\b|vitest\b|mocha\b|jasmine\b|cypress\s+run\b|playwright\s+test\b"
    r"|go\s+test\b|cargo\s+test\b|dotnet\s+test\b|phpunit\b|rspec\b"
    r"|(?:mvn|gradle|gradlew)\b(?:\s+\S+)*?\s+test\b"
    r")",
    re.IGNORECASE,
)

_MAX_ARCHIVOS_ESCANEO = 2500
_MAX_PROFUNDIDAD = 5
_BYTES_CABECERA = 6000


# Forma del proyecto, según lo que hay en disco.

@dataclass
class FormaProyecto:
    servidor: bool = False
    db: bool = False
    web: bool = False
    css: bool = False
    tests: bool = False
    login: bool = False
    puerto: bool = False
    archivos: int = 0
    archivos_servidor: List[str] = field(default_factory=list)
    # Rutas absolutas de las páginas HTML, la mejor primero: URL completa para `inspect_web`.
    paginas: List[str] = field(default_factory=list)
    extensiones: Dict[str, int] = field(default_factory=dict)
    # Ruta absoluta -> mtime. La puerta `documento` mira solo los que cambian en la misión: los que
    # trae el usuario conservan su fecha.
    documentos: Dict[str, float] = field(default_factory=dict)
    #: La carpeta escaneada, para decir las rutas como las escribe el agente.
    raiz: str = ""
    # Pruebas que ya había en la carpeta antes de la misión y que no se han tocado: no
    # cuentan. Ver `forma_del_proyecto(..., antes=)`.
    suite_ajena: bool = False

    @property
    def etiquetas(self) -> List[str]:
        out = []
        if self.servidor:
            out.append("servidor")
        if self.db:
            out.append("db")
        if self.login:
            out.append("login")
        if self.web:
            out.append("web")
        if self.tests:
            out.append("tests")
        return out

    @property
    def imagenes(self) -> int:
        """Número de activos gráficos en disco, del recuento de `extensiones` del mismo escaneo.

        Complementa a `EstadoMision.imagenes_generadas` y cuenta aunque no se anoten las llamadas
        a `generate_image`.
        """
        return sum(n for ext, n in self.extensiones.items() if ext in _EXT_IMAGEN)

    @property
    def requiere_auditoria(self) -> bool:
        """Servidor con persistencia o sesiones: el «sistema expuesto o con datos» del prompt."""
        return self.servidor and (self.db or self.login)

    @property
    def requiere_revision_entrega(self) -> bool:
        """Entrega algo que otra persona va a abrir: un `index.html` suelto o un panel con base de
        datos. Un script de consola no entra.

        No es lo mismo que `requiere_auditoria`, que solo mira el servidor.
        """
        return self.web

    @property
    def vacia(self) -> bool:
        return self.archivos == 0


def url_de_la_pagina(forma: FormaProyecto) -> str:
    """Devuelve la llamada a `inspect_web` para abrir la página del proyecto, o "" si no se sabe.

    Con servidor no inventa puerto: devuelve "" (el aviso explica las dos vías).
    """
    if forma.servidor or not forma.paginas:
        return ""
    try:
        return pathlib.Path(forma.paginas[0]).as_uri()
    except (ValueError, OSError):
        # Usa `as_uri()`: concatenar "file:///" en Linux deja cuatro barras.
        # Ruta relativa o inválida: devuelve cadena vacía.
        return ""


# Tope de ficheros que se fotografían al empezar la misión.
# Por encima no hay foto, y sin foto las puertas juzgan la carpeta entera.
_MAX_ARCHIVOS_FOTO = 5000


def foto_del_disco(workspace_dir: Optional[str]) -> Optional[Dict[str, float]]:
    """Ruta relativa -> fecha de modificación de la carpeta al empezar la misión.

    `None` si falta la carpeta o hay más ficheros que el tope: sin foto no se descarta nada.
    """
    if not workspace_dir or not os.path.isdir(workspace_dir):
        return None
    raiz = os.path.abspath(workspace_dir)
    foto: Dict[str, float] = {}
    for actual, dirs, files in os.walk(raiz):
        dirs[:] = [d for d in dirs if d not in _DIRS_IGNORADOS and not d.startswith(".")]
        for nombre in files:
            ruta = os.path.join(actual, nombre)
            try:
                foto[os.path.relpath(ruta, raiz).replace("\\", "/")] = os.path.getmtime(ruta)
            except OSError:
                continue
            if len(foto) > _MAX_ARCHIVOS_FOTO:
                return None
    return foto


def _cambio_algo_que_ya_estaba(raiz: str, antes: Dict[str, float]) -> bool:
    """Si algún fichero de los que había al empezar la misión se modificó o borró."""
    for rel, fecha in antes.items():
        try:
            if os.path.getmtime(os.path.join(raiz, rel)) != fecha:
                return True
        except OSError:
            return True
    return False


def pruebas_en_la_foto(antes: Optional[Dict[str, float]]) -> List[str]:
    """Pruebas que ya había al empezar la misión (rutas relativas, ordenadas), según
    `foto_del_disco`.

    Son las que `forma_del_proyecto` toma por suite.
    """
    if not antes:
        return []
    de_codigo = _EXT_BACKEND | _EXT_SERVIDOR_JS | {".jsx", ".tsx"}
    halladas = []
    for rel in antes:
        partes = str(rel).split("/")
        nombre = partes[-1].lower()
        en_carpeta = len(partes) > 1 and partes[-2].lower() in _CARPETAS_DE_TESTS
        if _PATRONES_TEST_ARCHIVO.match(nombre) or (en_carpeta and os.path.splitext(nombre)[1] in de_codigo):
            halladas.append(str(rel))
    return sorted(halladas)


def forma_del_proyecto(workspace_dir: Optional[str],
                       antes: Optional[Dict[str, float]] = None) -> FormaProyecto:
    """Devuelve la forma del proyecto leyendo solo las cabeceras de los candidatos a servidor.

    Con `antes` (de `foto_del_disco`), lo que ya estaba no es de la misión mientras no se toque.
    """
    forma = FormaProyecto()
    if not workspace_dir or not os.path.isdir(workspace_dir):
        return forma

    raiz = os.path.abspath(workspace_dir)
    forma.raiz = raiz
    candidatos_servidor: List[str] = []
    vistos = 0
    # Sin tocar lo previo, servidor, web, base de datos y pruebas salen solo de lo nuevo.
    # Si toca algo previo, se juzga el proyecto entero.
    solo_lo_nuevo = antes is not None and not _cambio_algo_que_ya_estaba(raiz, antes)
    habia_tests = False
    for actual, dirs, files in os.walk(raiz):
        rel = os.path.relpath(actual, raiz)
        profundidad = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = [d for d in dirs if d not in _DIRS_IGNORADOS and not d.startswith(".")]
        if profundidad >= _MAX_PROFUNDIDAD:
            dirs[:] = []
        base = os.path.basename(actual).lower()
        carpeta_de_tests = base in _CARPETAS_DE_TESTS
        carpeta_de_web = base in ("templates", "views", "public", "static", "pages", "components")
        if not solo_lo_nuevo:
            # Con solo lo nuevo, una carpeta cuenta por los ficheros nuevos que contiene.
            if carpeta_de_tests:
                forma.tests = True
            if carpeta_de_web:
                forma.web = True
        for nombre in files:
            vistos += 1
            if vistos > _MAX_ARCHIVOS_ESCANEO:
                break
            bajo = nombre.lower()
            ext = os.path.splitext(bajo)[1]
            forma.extensiones[ext] = forma.extensiones.get(ext, 0) + 1
            if ext in _EXT_OFIMATICA and not bajo.startswith("~$"):
                # `~$informe.docx` es el candado que deja Word abierto, no un documento.
                try:
                    forma.documentos[os.path.join(actual, nombre)] = os.path.getmtime(os.path.join(actual, nombre))
                except OSError:
                    pass
            es_de_tests = bool(_PATRONES_TEST_ARCHIVO.match(bajo))
            if solo_lo_nuevo and os.path.relpath(os.path.join(actual, nombre), raiz).replace("\\", "/") in antes:
                # Lo que ya estaba no se anota aquí; documentos y extensiones sí, arriba, y la
                # puerta `documento` compara sus cambios.
                habia_tests = habia_tests or es_de_tests or carpeta_de_tests
                continue
            if ext in _EXT_FRONTEND:
                forma.web = True
                if ext in (".html", ".htm"):
                    forma.paginas.append(os.path.join(actual, nombre))
            if ext in _EXT_DISENO:
                forma.css = True
            if carpeta_de_web:
                forma.web = True
            if ext in (".db", ".sqlite", ".sqlite3") or bajo in ("schema.sql", "schema.prisma", "models.py"):
                forma.db = True
            if es_de_tests or carpeta_de_tests:
                forma.tests = True
            if bajo in _NOMBRES_SERVIDOR or (ext in _EXT_BACKEND | _EXT_SERVIDOR_JS and profundidad <= 2):
                candidatos_servidor.append(os.path.join(actual, nombre))
        if vistos > _MAX_ARCHIVOS_ESCANEO:
            break
    forma.archivos = vistos
    # Orden de las páginas ofrecidas: `index` primero y, a igualdad de nombre, la menos anidada.
    # Así `web/index.html` gana a `docs/ejemplos/otra.html`.
    forma.paginas.sort(key=lambda p: (os.path.basename(p).lower() not in ("index.html", "index.htm"),
                                      p.count(os.sep), len(p)))

    # Se leen las cabeceras de como mucho veinte candidatos, los de nombre clásico primero.
    candidatos_servidor.sort(key=lambda p: (os.path.basename(p).lower() not in _NOMBRES_SERVIDOR, len(p)))
    login_suelto = False
    for ruta in candidatos_servidor[:20]:
        cabecera = _leer_cabecera(ruta)
        if not cabecera:
            continue
        if any(m in cabecera for m in _MARCAS_SERVIDOR):
            forma.servidor = True
            forma.archivos_servidor.append(os.path.relpath(ruta, raiz).replace("\\", "/"))
        if any(m in cabecera for m in _MARCAS_DB):
            forma.db = True
        bajo = cabecera.lower()
        # Las marcas de login solo cuentan si el fichero además es servidor: cualquier texto
        # con «session» o «cookie» las marcaría.
        if any(m.lower() in bajo for m in _MARCAS_LOGIN):
            login_suelto = True
        if re.search(r"(listen|port)\s*[(=:]\s*\d{4}", cabecera, re.IGNORECASE):
            forma.puerto = True
    # `login` solo si el proyecto tiene servidor. La autenticación puede estar en otro
    # fichero que el arranque (auth.py).
    if login_suelto and forma.servidor:
        forma.login = True
    # Una carpeta de documentos (sin servidor, web ni base de datos) no tiene suite:
    # un test_*.py suelto no cuenta como prueba del proyecto.
    if forma.tests and forma.documentos and not (forma.servidor or forma.web or forma.db):
        forma.tests = False
    # Las pruebas de otros encargos no cuentan: se avisa al agente al empezar
    # (ver `pruebas_en_la_foto` y `OSDeveloperOrchestrator._aviso_de_suite_ajena`).
    forma.suite_ajena = bool(solo_lo_nuevo and habia_tests and not forma.tests)
    return forma


def _leer_cabecera(ruta: str) -> str:
    try:
        with open(ruta, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(_BYTES_CABECERA)
    except Exception:
        return ""


@dataclass
class PerfilMision:
    """Describe qué clase de trabajo pide el encargo, sin llamar a ningún modelo.

    Lee el objetivo (la petición original, que pesa el doble), el plan maestro, las tareas y las
    extensiones del disco.
    """

    puntos: Dict[str, int] = field(default_factory=dict)
    evidencia: Dict[str, str] = field(default_factory=dict)
    # Todo el texto leído, en minúsculas. Lo usa `plan_de_skills` para descubrir en
    # disco habilidades cuyo nombre las tablas fijas no conocen.
    texto: str = ""

    def pide(self, faceta: str) -> bool:
        return self.puntos.get(faceta, 0) >= _UMBRAL_FACETA

    @property
    def dominante(self) -> Optional[str]:
        candidatas = [(v, k) for k, v in self.puntos.items() if v >= _UMBRAL_FACETA]
        return max(candidatas)[1] if candidatas else None

    def por_que(self, faceta: str) -> str:
        return self.evidencia.get(faceta, "")


def perfil_de_mision(objetivo: str = "", plan: str = "", tareas: Iterable[str] = (),
                     forma: Optional["FormaProyecto"] = None) -> PerfilMision:
    """Puntúa cada faceta con las palabras del encargo, del plan y de las tareas."""
    fuentes: List[Tuple[str, int]] = [(objetivo or "", 2), (plan or "", 1)]
    fuentes.extend((t or "", 1) for t in (tareas or ()))
    texto_acumulado = " ".join(t for t, _ in fuentes).lower()

    puntos: Dict[str, int] = {}
    evidencia: Dict[str, List[str]] = {}
    for texto, peso in fuentes:
        bajo = (texto or "").lower()
        if not bajo:
            continue
        for faceta, senales in _SENALES_FACETA.items():
            for aguja, valor in senales:
                if _menciona(aguja, bajo):
                    puntos[faceta] = puntos.get(faceta, 0) + valor * peso
                    vistas = evidencia.setdefault(faceta, [])
                    if aguja not in vistas and len(vistas) < 4:
                        vistas.append(aguja)

    # El disco desempata: unos .jsx delatan componentes, y un .css, diseño.
    if forma is not None:
        ext = forma.extensiones or {}
        if any(ext.get(e) for e in (".jsx", ".tsx", ".vue", ".svelte")):
            puntos["componentes"] = puntos.get("componentes", 0) + 4
            evidencia.setdefault("componentes", []).append("componentes en disco")
        if forma.css:
            puntos["diseno"] = puntos.get("diseno", 0) + 2
            evidencia.setdefault("diseno", []).append("hojas de estilo en disco")

    return PerfilMision(puntos=puntos,
                        evidencia={k: ", ".join(v) for k, v in evidencia.items()},
                        texto=texto_acumulado)


@dataclass
class EstadoMision:
    """Hechos que la brújula necesita. Los rellena el orquestador."""
    turno: int = 0
    limite: int = 0
    prorrogas: int = 0
    sin_progreso: int = 0
    estancada: bool = False
    skills_cargadas: Set[str] = field(default_factory=set)
    skills_disponibles: Set[str] = field(default_factory=set)
    archivos_creados: Set[str] = field(default_factory=set)
    turnos_archivo: Dict[str, int] = field(default_factory=dict)
    ultimos_turnos_archivo: Dict[str, int] = field(default_factory=dict)
    comandos_ok: List[str] = field(default_factory=list)
    servidor_ejecutado: bool = False
    pruebas_ok: bool = False
    pruebas_fallidas: bool = False
    web_auditada_ok: bool = False
    web_auditada_fallo: bool = False
    captura_tomada: bool = False
    # Imágenes que generó la misión con `generate_image`. La puerta de activos usa
    # `FormaProyecto.imagenes`, y este contador solo la afina.
    imagenes_generadas: int = 0
    # Secciones distintas de la última auditoría de `inspect_web` (recuento real).
    # A 0, la puerta pide el mínimo: no se exige lo no medido.
    secciones_web: int = 0
    auditoria_hecha: bool = False
    # Motivo por el que las referencias no salen de lo buscado y abierto; vacío si salen.
    # Lo rellena el orquestador en `done`, no en cada turno.
    referencias_faltan: str = ""
    # Todo el HTML de la carpeta se compiló a PDF: no hay ninguna web que auditar.
    solo_html_de_pdf: bool = False
    # Revisión de entrega (`security_web_audit`). La rellena el orquestador como `auditoria_hecha`:
    # con la habilidad cargada y el bloque en `summary`.
    revision_hecha: bool = False
    sintaxis_rota: bool = False
    fallos_pendientes: int = 0
    tareas_total: int = 0
    tareas_completadas: int = 0
    tarea_en_curso: str = ""
    hay_plan: bool = False
    objetivo: str = ""
    workspace: str = ""
    # Id de la `mcp_<nombre>` asignada, si su catálogo va en el prompt (`_fijar_mcp`). La brújula
    # no la propone, para no cargarlo dos veces.
    catalogo_mcp_en_el_prompt: str = ""
    # Id de la `mcp_<nombre>` asignada: "" si no hay MCP, None si no se sabe. Con None, la brújula
    # busca las `mcp_*` por las palabras del encargo.
    mcp_asignado: Optional[str] = None
    # Ruta absoluta -> mtime del documento cuando llegaron sus fotos al modelo. Lo rellena el
    # orquestador desde `_puente_de_la_vista`.
    documentos_mirados: Dict[str, float] = field(default_factory=dict)
    # Motivo por el que no puede haber fotos de documentos, o "" si puede. Con motivo, la puerta
    # `documento` no aplica.
    documentos_sin_fotos: str = ""
    # Versiones que `editar_documento` sustituyó: ruta -> mtime, o un conjunto de rutas (siempre
    # sustituidas). Por lo ocurrido, no por el nombre.
    documentos_reemplazados: Any = field(default_factory=dict)
    # Documentos cuyas fotos no salieron en su versión actual (cifrado, plazo agotado...):
    # ruta -> mtime. La puerta no los pide; los demás sí.
    fotos_fallidas: Dict[str, float] = field(default_factory=dict)
    # Cuándo empezó la misión (time.time()). Con 0 no se sabe, y la puerta `documento` no
    # aplica: sin fecha no se distingue lo nuevo de lo que ya estaba.
    inicio_mision: float = 0.0
    # DOM de la última auditoría web (`_indice_dom_web`). Tras escribir la interfaz ya no vale;
    # vacío, la puerta `pedido` lee el texto de la interfaz.
    pagina_vista: Dict[str, Any] = field(default_factory=dict)


# Deducción de la fase

def _ruta_normalizada(ruta: str) -> str:
    """Normaliza una ruta a barras `/`, minúsculas y sin `./` inicial, para que casen las rutas del
    ancla y del escaneo.
    """
    limpia = (ruta or "").replace("\\", "/").lower().strip()
    while limpia.startswith("./"):
        limpia = limpia[2:]
    return limpia.lstrip("/")


def _es_archivo_de_servidor(nombre: str, forma: FormaProyecto) -> bool:
    """Indica si el archivo es de servidor según la forma.

    La ruta exacta (relativa al workspace) manda: `public/js/app.js` es cliente aunque haya un
    `app.js` servidor. Si no casa, heurísticas de nombre.
    """
    bajo = _ruta_normalizada(nombre)
    if not bajo:
        return False
    return any(bajo == _ruta_normalizada(r) for r in (forma.archivos_servidor or ()))


def _capa_de_lo_ultimo_escrito(estado: EstadoMision, forma: FormaProyecto) -> Optional[str]:
    """Capa de la última tanda de escrituras; una tanda es un turno, no un archivo.

    Se toman los dos últimos turnos con escritura y, de cada archivo, el último en que se tocó.
    """
    turnos = estado.ultimos_turnos_archivo or estado.turnos_archivo
    if not turnos:
        return None
    ultimo = max(turnos.values())
    recientes = [(n, t) for n, t in turnos.items() if t >= ultimo - 1]
    votos: Dict[str, int] = {}
    for nombre, _ in recientes:
        ext = os.path.splitext(nombre.lower())[1]
        if ext in _EXT_DISENO:
            capa = "diseno"
        elif ext in _EXT_FRONTEND:
            capa = "frontend"
        elif ext in _EXT_BACKEND:
            capa = "backend"
        elif ext in _EXT_SERVIDOR_JS:
            # Un .js puede ser servidor o cliente: lo decide dónde vive.
            bajo = nombre.lower()
            if _es_archivo_de_servidor(nombre, forma):
                # El contenido manda sobre el nombre: un `app.js` que es servidor cuenta como
                # backend, aunque su ruta parezca de cliente.
                capa = "backend"
            elif any(s in bajo for s in ("public/", "static/", "assets/", "client/", "src/components", "frontend/", "js/")):
                capa = "frontend"
            elif forma.servidor and not forma.web:
                capa = "backend"
            else:
                capa = "backend" if any(s in bajo for s in ("server", "api", "routes", "controllers", "models", "db")) else "frontend"
        else:
            continue
        votos[capa] = votos.get(capa, 0) + 1
    if not votos:
        return None
    # Diseño y frontend son una capa. No gana la mayoría (una web mínima tiene más HTML y JS que
    # CSS): `diseno` gana si la tanda es casi solo estilos.
    css = votos.get("diseno", 0)
    otros = sum(v for k, v in votos.items() if k != "diseno")
    if css and css >= otros:
        return "diseno"
    votos.pop("diseno", None)
    if not votos:
        return "diseno"
    return max(votos.items(), key=lambda kv: kv[1])[0]


# Fase que manda cada puerta de `done` mientras está abierta.
_FASE_DE_LA_PUERTA: Dict[str, str] = {
    "ejecucion": "ejecutar",
    "pruebas": "verificar",
    "web": "verificar",
    "auditoria": "auditar",
    "revision": "entregar",
    "documento": "verificar",
    # Lo pedido que no se ve se arregla construyendo de nuevo. En `verificar` no sobra ninguna
    # habilidad; en `entregar` se soltarían frontend y diseño.
    "pedido": "verificar",
}


def fase_actual(forma: FormaProyecto, estado: EstadoMision) -> str:
    """Devuelve la fase que toca ahora. Determinista y barata.

    Sin nada hecho: entender y planificar. Escribiendo: la capa de lo escrito. Casi cerrado o sin
    escribir: lo que falta por verificar.
    """
    if forma.vacia and not estado.archivos_creados:
        return "planificar" if (estado.tareas_total and not estado.tareas_completadas) or estado.hay_plan else "entender"

    tareas_casi_cerradas = (
        estado.tareas_total > 0
        and estado.tareas_total - estado.tareas_completadas <= 1
    )
    # Turno de la última escritura de cada archivo, también si se reescribió o parcheó. Sin el
    # campo (checkpoint antiguo), se usa `turnos_archivo`.
    turnos_escritura = estado.ultimos_turnos_archivo or estado.turnos_archivo
    ultimo_turno_escritura = max(turnos_escritura.values()) if turnos_escritura else 0
    lleva_sin_escribir = estado.turno - ultimo_turno_escritura if ultimo_turno_escritura else 0

    # Al cerrar la construcción (tareas casi todas hechas, o 5 turnos sin escribir con código en
    # disco) manda lo que falta por verificar.
    cerrando = tareas_casi_cerradas or (lleva_sin_escribir >= 5 and bool(estado.archivos_creados))
    if cerrando:
        if estado.sintaxis_rota or estado.fallos_pendientes:
            return "verificar"
        # Lo que falta lo dice `evidencia_faltante`, la lista que frena `done`; aquí no se repiten
        # sus condiciones. Una captura no sustituye a la auditoría.
        for puerta, _motivo in evidencia_faltante(forma, estado):
            if puerta in _FASE_DE_LA_PUERTA:
                return _FASE_DE_LA_PUERTA[puerta]
        return "entregar"

    capa = _capa_de_lo_ultimo_escrito(estado, forma)
    # Un .py que genera un documento de Office (por ejemplo, con python-pptx) no es
    # backend.
    if capa in (None, "backend") and _es_trabajo_de_documento(forma, estado):
        return "documento"
    if capa:
        return capa
    if forma.servidor and not forma.web:
        return "backend"
    if forma.web:
        return "frontend"
    return "backend"


def _es_trabajo_de_documento(forma: FormaProyecto, estado: EstadoMision) -> bool:
    """Indica si la misión es un documento de oficina y no software.

    Lo dice la habilidad de formato cargada al delegar o el formato del encargo. Con servidor o
    páginas en disco es software, aunque saque un PDF.
    """
    if forma.servidor or forma.web:
        return False
    if set(estado.skills_cargadas) & set(_SKILL_DE_OFIMATICA.values()):
        return True
    return any(patron.search(estado.objetivo or "") for patron, _ in _FORMATO_EN_EL_ENCARGO)


def _skill_de_documento(estado: EstadoMision, forma: Optional[FormaProyecto]) -> Optional[str]:
    """La habilidad del formato con la que se trabaja, o None si ya hay una cargada.

    Primero el documento más reciente en disco; luego, el formato que nombra el encargo.
    """
    candidatas: List[str] = []
    cargadas = set(estado.skills_cargadas)
    # Power BI va antes y aparte de las de oficina: si fuera una de ellas, cargarla impediría la
    # del informe y el .xlsx en disco le ganaría.
    if "powerbi_pbip" not in cargadas and any(
            sk == "powerbi_pbip" and patron.search(estado.objetivo or "") for patron, sk in _FORMATO_EN_EL_ENCARGO):
        candidatas.append("powerbi_pbip")
    de_oficina = set(_SKILL_DE_OFIMATICA.values())
    if cargadas & de_oficina:
        return next((c for c in candidatas if c in estado.skills_disponibles), None)
    if forma is not None:
        for ruta, _ in sorted(forma.documentos.items(), key=lambda kv: kv[1], reverse=True):
            skill = _SKILL_DE_OFIMATICA.get(os.path.splitext(ruta)[1].lower())
            if skill:
                candidatas.append(skill)
    candidatas += [skill for patron, skill in _FORMATO_EN_EL_ENCARGO
                   if skill != "powerbi_pbip" and patron.search(estado.objetivo or "")]
    if "powerbi_pbip" in candidatas or "powerbi_pbip" in cargadas:
        # En un encargo de Power BI el Excel es la fuente de datos: la habilidad que toca después
        # es la del informe (Word o PDF), no la de hojas de cálculo.
        candidatas = [c for c in candidatas if c != "xlsx_generation"]
    return next((s for s in candidatas if s in estado.skills_disponibles and s not in cargadas), None)


# Habilidades

def skill_para_fase(fase: str, estado: EstadoMision,
                    forma: Optional[FormaProyecto] = None) -> Optional[str]:
    """La columna vertebral de esta fase, o None si ya la tiene."""
    if fase == "documento":
        return _skill_de_documento(estado, forma)
    candidatas = SKILLS_POR_FASE.get(fase, [])
    if forma is not None and not forma.requiere_revision_entrega:
        # Revisión de entrega (`security_web_audit`), para lo que otro va a abrir. Si la forma no
        # la pide (`requiere_revision_entrega`), no se propone.
        candidatas = [c for c in candidatas if c != "security_web_audit"]
    if any(c in estado.skills_cargadas for c in candidatas):
        return None
    for candidata in candidatas:
        if candidata in estado.skills_disponibles:
            return candidata
    return None


def plan_de_skills(fase: str, estado: EstadoMision, perfil: Optional[PerfilMision] = None,
                   prompts_dir: str = "", forma: Optional[FormaProyecto] = None) -> Dict[str, Any]:
    """Devuelve `{"sugeridas": [(id, motivo)], "sobran": [ids], "tope": aviso}`: lo que conviene
    cargar y lo que sobra.

    El tope va en tokens: cada habilidad cargada se reenvía en cada turno.
    """
    sugeridas: List[Tuple[str, str]] = []
    ya = set(estado.skills_cargadas)

    columna = skill_para_fase(fase, estado, forma)
    # Un juego no tiene servidor: si el encargo es un juego, no se propone el arquitecto
    # de backend, aunque sus ficheros sean .py.
    if (columna == "development_backend_architect"
            and perfil is not None and perfil.pide("juego")):
        columna = None
    if columna:
        sugeridas.append((columna, "es la habilidad del formato de este documento" if fase == "documento"
                          else "es la habilidad de la capa que estás construyendo"))

    if perfil is not None:
        for faceta, candidatas in SKILLS_POR_FACETA.items():
            if fase not in _FASES_DE_FACETA.get(faceta, frozenset()):
                continue
            if not perfil.pide(faceta):
                continue
            if any(c in ya for c in candidatas):
                continue
            elegida = next((c for c in candidatas
                            if c in estado.skills_disponibles
                            and c not in _SKILLS_SIN_PROPONER
                            and c != columna
                            and c not in [s for s, _ in sugeridas]), None)
            if elegida:
                razon = perfil.por_que(faceta)
                detalle = f" (lo pide el encargo: {razon})" if razon else ""
                nombre = _LABEL_FACETA.get(faceta, faceta)
                sugeridas.append((elegida, f"este trabajo es de {nombre}{detalle}"))

    # En frontend y diseño, sugiere diseño no cargado aún: evita interfaces monótonas.
    if fase in ("frontend", "diseno"):
        diseno_cands = SKILLS_POR_FACETA["diseno"]
        if not any(d in ya for d in diseno_cands):
            elegida_diseno = next(
                (d for d in diseno_cands
                 if d in estado.skills_disponibles and d not in [s for s, _ in sugeridas]),
                None
            )
            if elegida_diseno:
                sugeridas.append((elegida_diseno, "aporta identidad visual atractiva, estilo diferenciado y evita páginas monótonas"))

    if perfil is not None:
        skills_estaticas = set(_SKILLS_DE_CAPA.keys())
        for dispo in sorted(estado.skills_disponibles):
            if (dispo in ya or dispo in skills_estaticas or dispo in _SKILLS_SIN_PROPONER
                    or any(dispo == s for s, _ in sugeridas)):
                continue
            if dispo == getattr(estado, "catalogo_mcp_en_el_prompt", ""):
                # El catálogo MCP ya va en el prompt: no se propone otra vez.
                continue
            _de_oficina = set(_SKILL_DE_OFIMATICA.values())
            if dispo in _de_oficina and (set(ya) & _de_oficina or (
                    dispo == "pdf_generation" and next(
                        (sk for patron, sk in _FORMATO_EN_EL_ENCARGO if patron.search(estado.objetivo or perfil.texto or "")),
                        "") == "docx_generation")):
                continue
            asignado = getattr(estado, "mcp_asignado", None)
            if dispo.startswith("mcp_") and asignado is not None and dispo != asignado:
                continue
            # Cada trozo del nombre cuenta como palabra suelta (`_menciona`) si tiene tres letras o
            # más. El `mcp` inicial es la familia y se descarta.
            partes_nombre = [p for p in re.split(r"[-_]", dispo) if len(p) >= 3]
            if dispo.startswith("mcp_"):
                partes_nombre = partes_nombre[1:]
            if dispo in perfil.texto or any(_menciona(p, perfil.texto, suelta=True) for p in partes_nombre):
                sugeridas.append((dispo, "habilidad detectada en disco relevante para este encargo"))

    sobran = skills_sobrantes(fase, estado)

    # El coste es lo ya cargado más lo propuesto. Se recorta a lo que cabe de verdad; lo descartado
    # se nombra en el aviso, no desaparece en silencio.
    aviso_tope = ""
    if prompts_dir and sugeridas:
        # Lo que sobra no ocupa: se descuenta de tokens y unidades, que miden lo que habrá cargado
        # después. El aviso pide soltarlo antes de cargar.
        efectivas = ya - set(sobran)
        coste_actual = sum(coste_skill(s, prompts_dir) for s in efectivas)
        sugeridas_todas = list(sugeridas)
        caben: List[Tuple[str, str]] = []
        coste_caben = 0
        for sid, motivo in sugeridas:
            coste = coste_skill(sid, prompts_dir)
            if len(efectivas) + len(caben) + 1 > TOPE_SKILLS_A_LA_VEZ:
                break
            if coste_actual + coste_caben + coste > TOPE_TOKENS_SKILLS:
                break
            caben.append((sid, motivo))
            coste_caben += coste
        if len(caben) < len(sugeridas):
            # Si no cabe ninguna, se propone igual la primera: el agente necesita saber cuál
            # cargar después de soltar.
            sugeridas = caben or sugeridas[:1]
            propuestas = {s for s, _ in sugeridas}
            descartadas = [s for s, _ in sugeridas_todas if s not in propuestas]
            total = len(efectivas) + len(sugeridas)
            coste_total = coste_actual + sum(coste_skill(s, prompts_dir) for s, _ in sugeridas)
            miles = f"{coste_total:,}".replace(",", ".")
            fuera = ", ".join(f"`{s}`" for s in descartadas)
            # Las habilidades de MCP no se sueltan: su catálogo es del servidor asignado a la
            # misión.
            candidatos_a_soltar = sobran or sorted(
                (s for s in ya if not s.startswith("mcp_")),
                key=lambda s: coste_skill(s, prompts_dir), reverse=True)
            # Si no cabe ni la única propuesta, no se deja fuera nada: es esa la que espera sitio.
            if descartadas:
                que_falta = f"Dejo fuera {fuera}. Si la necesitas"
            else:
                que_falta = f"`{sugeridas[0][0]}` no cabe con lo que llevas. Para cargarla"
            if candidatos_a_soltar:
                cual = candidatos_a_soltar[0]
                aviso_tope = (
                    f"No caben todas a la vez: quedas en {total} habilidades y ~{miles} tokens por "
                    f"turno, y cada una se reenvía entera en cada turno. {que_falta}, suelta "
                    f"`{cual}` con skill(name=\"{cual}\", action=\"unload\") antes."
                )
            elif descartadas:
                aviso_tope = (
                    f"No caben todas a la vez: con estas ya vas por {total} habilidades y ~{miles} "
                    f"tokens por turno. Dejo fuera {fuera}; si la necesitas, suelta antes una de las "
                    f"que lleves cargadas con skill(name=..., action=\"unload\")."
                )
            else:
                aviso_tope = (
                    f"`{sugeridas[0][0]}` sola ya pasa del tope (~{miles} tokens por turno, y se "
                    f"reenvía entera en cada uno): cárgala solo si de verdad la necesitas."
                )

    return {"sugeridas": sugeridas, "sobran": sobran, "tope": aviso_tope}


def skills_sobrantes(fase: str, estado: EstadoMision) -> List[str]:
    """Sobran las capas superadas: backend en frontend, diseño o después; frontend y diseño al
    ejecutar. Al verificar no sobra nada: una corrección puede volver a cualquier capa. La
    auditoría nunca sobra.
    """
    orden = _ORDEN_FASE.get(fase, 0)
    sobran = []
    for sid in sorted(estado.skills_cargadas):
        capa = _SKILLS_DE_CAPA.get(sid)
        if not capa or capa == "auditar":
            continue
        orden_capa = _ORDEN_FASE[capa]
        if fase in ("verificar",):
            continue
        if capa == "backend" and orden > _ORDEN_FASE["backend"] and fase != "ejecutar":
            sobran.append(sid)
        elif capa in ("frontend", "diseno") and orden >= _ORDEN_FASE["ejecutar"] and fase != "ejecutar":
            sobran.append(sid)
        elif capa == "diseno" and fase == "backend" and orden_capa > orden:
            sobran.append(sid)
    return sobran


def puertas(forma: FormaProyecto, estado: EstadoMision) -> Dict[str, str]:
    """Estado de cada puerta: ok | pendiente | fallo | na.

    Lo pendiente sale de `evidencia_faltante`, que frena `done`. Aquí se añade solo si la puerta
    aplica al proyecto (na) y si lo último probado falló.
    """
    pendientes = {puerta for puerta, _motivo in evidencia_faltante(forma, estado)}

    def _puerta(nombre: str, aplica: bool, fallo: bool = False) -> str:
        if not aplica:
            return "na"
        if fallo:
            return "fallo"
        return "pendiente" if nombre in pendientes else "ok"

    p: Dict[str, str] = {}
    p["sintaxis"] = "fallo" if estado.sintaxis_rota else ("ok" if estado.archivos_creados else "na")
    if forma.servidor:
        p["ejecucion"] = _puerta("ejecucion", True, bool(estado.fallos_pendientes))
    else:
        p["ejecucion"] = "fallo" if estado.fallos_pendientes else ("ok" if estado.comandos_ok else "na")
    p["web"] = _puerta("web", forma.web, estado.web_auditada_fallo)
    p["pedido"] = _puerta("pedido", forma.web and _hay_pedido(estado))
    p["pruebas"] = _puerta("pruebas", forma.tests, estado.pruebas_fallidas and not estado.pruebas_ok)
    p["imagenes"] = _puerta("imagenes", forma.web and forma.css)
    p["auditoria"] = _puerta("auditoria", forma.requiere_auditoria)
    p["revision"] = _puerta("revision", forma.requiere_revision_entrega)
    p["documento"] = _puerta("documento", bool(documentos_de_la_mision(forma, estado)))
    return p


def _clave_de_ruta(ruta: str) -> str:
    return os.path.normcase(os.path.abspath(ruta))


def documentos_de_la_mision(forma: FormaProyecto, estado: EstadoMision) -> Dict[str, float]:
    """Documentos que hizo o cambió la misión, sin las versiones sustituidas: `editar_documento` no
    escribe en sitio, y estas van en `documentos_reemplazados`.

    Los que trajo el usuario no entran.
    """
    inicio = float(getattr(estado, "inicio_mision", 0) or 0)
    if not inicio:
        return {}
    sustituidas = versiones_sustituidas(getattr(estado, "documentos_reemplazados", None))
    ajenos = _documentos_de_la_usuaria()
    return {ruta: mtime for ruta, mtime in (getattr(forma, "documentos", {}) or {}).items()
            if mtime >= inicio - 1 and not sigue_sustituida(ruta, mtime, sustituidas)
            and _firma_de(ruta) not in ajenos}


def _firma_de(ruta: str):
    try:
        return (os.path.basename(ruta).lower(), os.path.getsize(ruta))
    except OSError:
        return None


def _documentos_de_la_usuaria() -> set:
    """(nombre, tamaño) de lo que mandó la usuaria (archivos/documentos/).

    Una copia en la carpeta de la misión no cuenta: sin conservar la fecha (`cp` sin `-p`) queda
    con la de hoy.
    """
    try:
        from core.documentos import carpeta_documentos
        base = carpeta_documentos()
        return {(n.lower(), os.path.getsize(os.path.join(base, n))) for n in os.listdir(base)
                if os.path.isfile(os.path.join(base, n))}
    except Exception:
        return set()


def versiones_sustituidas(reemplazados) -> Dict[str, Optional[float]]:
    """Clave de ruta -> mtime que tenía al sustituirse (None si no se apuntó)."""
    if isinstance(reemplazados, dict):
        return {_clave_de_ruta(r): (float(m) if m is not None else None) for r, m in reemplazados.items()}
    return {_clave_de_ruta(r): None for r in (reemplazados or ())}


def sigue_sustituida(ruta: str, mtime: float, sustituidas: Dict[str, Optional[float]]) -> bool:
    """Indica si `ruta` sigue siendo la versión sustituida.

    Compara ruta y mtime: si el fichero cambió después de sustituirse, es otra versión, aunque
    tenga el nombre original.
    """
    clave = _clave_de_ruta(ruta)
    if clave not in sustituidas:
        return False
    fecha = sustituidas[clave]
    return fecha is None or float(mtime) <= fecha + 1


def documentos_sin_mirar(forma: FormaProyecto, estado: EstadoMision) -> List[str]:
    """Los documentos de la misión cuya última versión aún no se ha mirado."""
    mirados = {_clave_de_ruta(r): v for r, v in (getattr(estado, "documentos_mirados", {}) or {}).items()}
    fallidas = {_clave_de_ruta(r): v for r, v in (getattr(estado, "fotos_fallidas", {}) or {}).items()}
    pendientes = []
    for ruta, mtime in documentos_de_la_mision(forma, estado).items():
        clave = _clave_de_ruta(ruta)
        visto = mirados.get(clave)
        if float(fallidas.get(clave, -1)) >= mtime - 1:
            continue  # fotos que no salieron en esta versión: no se piden
        if visto is None or float(visto) < mtime - 1:
            pendientes.append(ruta)
    return sorted(pendientes)


# Comprueba que la página enseña lo pedido, con el texto que dejó el auditor (`pagina_vista`); no
# abre navegador. Los adjetivos no cuentan.


def _sin_tildes(texto: str) -> str:
    """Minúsculas y sin tildes, conservando la puntuación: separa las listas."""
    descompuesto = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in descompuesto if not unicodedata.combining(c)).lower()


def _plano(texto: str) -> str:
    """Solo letras y números separados por un espacio: así se compara lo visto."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", _sin_tildes(texto)).split())


def _aguja(palabra: str) -> str:
    """Patrón sobre texto `_plano`: casa al principio de palabra («precio» vale para «precios»),
    nunca dentro de otra.
    """
    return r"(?<![a-z0-9])" + re.escape(_plano(palabra))


@dataclass(frozen=True)
class Requisito:
    """Dónde se busca un requisito: `agujas` en el texto visible, `patrones` en ese texto sin tildes
    pero con puntuación, `marcas` en el código y `cuentas` en lo que contó el auditor.

    `fuerte` frena `done`.
    """
    clave: str
    etiqueta: str
    tipo: str
    busca: str
    agujas: Tuple[str, ...] = ()
    patrones: Tuple[str, ...] = ()
    marcas: Tuple[str, ...] = ()
    cuentas: Tuple[Tuple[str, int], ...] = ()
    tono: str = ""
    idioma: str = ""
    fuerte: bool = True
    dice: str = ""


# Un importe es una moneda pegada a una cifra que termina ahí. Un hash como
# «$2a$10$...» no es un precio.
_RE_IMPORTE = (r"(?:(?<![\w$])[$€£]\s?\d{1,3}(?:[.,]?\d{3})*(?:[.,]\d{1,2})?(?![\w$])"
               r"|(?<![a-z0-9])\d[\d.,]*\s?(?:€|usd|eur|cop|mxn|ars|clp|pen)(?![a-z])|/\s?mes(?![a-z]))")
_RE_CORREO = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}"
# Un horario es un tramo («7:00 - 23:00», «9am a 6pm»), no una hora suelta.
# Una hora suelta daría falsos positivos, como «w-10 h-10» de Tailwind.
_UNA_HORA = r"\d{1,2}(?::\d{2}\s?(?:am|pm|a\.\s?m\.|p\.\s?m\.|h)?|\s?(?:am|pm|a\.\s?m\.|p\.\s?m\.|h))"
_RE_HORA = r"(?<![\d:])" + _UNA_HORA + r"\s?(?:-|–|a|hasta)\s?" + _UNA_HORA + r"(?![\d:a-z])"

# Cómo se reconoce en la página lo que nombra el encargo. Palabras en español e inglés; casan
# enteras, con su plural; con `*` final, como prefijo.
_CATALOGO_PEDIDO: Tuple[Tuple[Any, ...], ...] = (
    # Sin «planes», «mensual» ni «suscripción»: en otras páginas dan falsos positivos.
    ("precios", "precios", "seccion",
     r"precios?|tarifas?|pricing|planes de (?:precios?|pago|suscripcion)",
     ("precio", "tarifa", "pricing", "price"),
     (_RE_IMPORTE,), (), ()),
    ("contacto", "contacto", "seccion",
     r"contacto|contactanos|contactenos|contact us",
     ("contact*", "escribenos", "llamanos", "hablemos", "get in touch"),
     (_RE_CORREO,), ("mailto:", "tel:", "wa.me/", "api.whatsapp.com"), ()),
    ("formulario", "formulario", "elemento",
     r"formularios?", (), (), ("<form", "<input", "<textarea"), (("formularios", 1), ("inputs", 1))),
    ("testimonios", "testimonios", "seccion",
     r"testimonios?|testimonials?|opiniones|resenas|reviews?",
     ("testimon*", "opinion", "resena", "review", "lo que dicen", "nos recomiendan"), (), (), ()),
    # Las palabras de pantalla tienen que nombrar la cosa: «preguntas» sola aparece en
    # cualquier texto. Una galería no se reconoce por contar imágenes.
    ("faq", "preguntas frecuentes", "seccion",
     r"preguntas frecuentes|faqs?",
     ("preguntas frecuentes", "faq", "frequently asked", "dudas frecuentes"), (), (), ()),
    ("galeria", "galería", "seccion",
     r"galerias?|gallery|portafolio|portfolio",
     ("galeria", "gallery", "portafolio", "portfolio", "nuestros trabajos"), (), (), ()),
    ("equipo", "equipo", "seccion",
     r"nuestro equipo|equipo de trabajo|(?:seccion|apartado) (?:de|del) equipo|our team",
     ("equipo", "team", "staff", "quienes somos"), (), (), ()),
    ("servicios", "servicios", "seccion",
     r"servicios|services", ("servicio", "service", "que hacemos", "ofrecemos"), (), (), ()),
    ("nosotros", "sobre nosotros", "seccion",
     r"sobre nosotros|quienes somos|acerca de nosotros|about us|nuestra historia",
     ("nosotros", "quienes somos", "acerca de", "about", "nuestra historia", "conocenos"), (), (), ()),
    ("ubicacion", "ubicación", "seccion",
     r"mapa|ubicacion|como llegar|google maps",
     ("ubicacion", "como llegar", "encuentranos", "donde estamos", "location", "find us"), (),
     ("google.com/maps", "maps.google", "openstreetmap", "leaflet", "mapbox", "<iframe"), ()),
    ("horario", "horario", "seccion",
     r"horarios?|opening hours", ("horario", "opening hours", "schedule", "lunes"), (_RE_HORA,), (), ()),
    ("reservas", "reservas", "seccion",
     r"reservas?|reservar|reservaciones?|booking|agendar|pedir cita",
     ("reserva", "reservar", "reservacion", "reserve", "booking", "book now", "agendar", "agenda tu cita", "cita"),
     (), (), ()),
    ("carrito", "carrito de compra", "elemento",
     r"carrito(?: de compras?)?|cesta de (?:la )?compra|shopping cart",
     ("carrito", "cart", "cesta", "anadir al carrito", "agregar al carrito", "add to cart"), (), (), ()),
    ("buscador", "buscador", "elemento",
     r"buscador|barra de busqueda|campo de busqueda|search bar",
     ("buscar", "buscador", "search", "busqueda"), (), ('type="search"', "type='search'"), ()),
    ("blog", "blog o noticias", "seccion",
     r"blog|noticias|news", ("blog", "noticia", "news", "articulo"), (), (), ()),
    ("newsletter", "suscripción al boletín", "seccion",
     r"newsletter|boletin(?: de noticias)?|suscribete",
     ("newsletter", "boletin", "suscrib*", "subscribe"), (), (), ()),
    ("login", "inicio de sesión", "elemento",
     r"inicio de sesion|iniciar sesion|login|log in|sign in|acceso de usuarios",
     ("iniciar sesion", "inicia sesion", "inicio de sesion", "login", "log in", "sign in", "contrasena",
      "password"), (), ('type="password"', "type='password'"), ()),
    ("registro", "registro de usuarios", "elemento",
     r"registro de usuarios|registrarse|crear (?:una )?cuenta|sign ?up",
     ("registro", "registrate", "registrarse", "crear cuenta", "crea tu cuenta", "sign up", "create account"),
     (), (), ()),
    ("catalogo", "catálogo de productos", "seccion",
     r"catalogo|productos", ("catalogo", "producto", "product", "coleccion"), (), (), ()),
    ("eventos", "eventos o calendario", "seccion",
     r"eventos|calendario", ("evento", "calendario", "agenda", "event", "calendar"), (), (), ()),
    # Un gráfico no deja palabras: deja un lienzo o una librería. Un `<svg>` no
    # vale, porque cualquier página trae iconos en SVG.
    ("graficos", "gráficos", "elemento",
     r"graficas|graficos? (?:de|con|interactiv\w*|estadistic\w*|dinamic\w*)|charts?"
     r"|diagramas? de (?:barras|lineas|torta|pastel)",
     (), (), ("<canvas", "chart.js", "chartjs", "new chart", "recharts", "apexcharts", "echarts",
              "plotly", "d3."), ()),
    ("video", "vídeo", "elemento",
     r"videos?", (), (), ("<video", "youtube.com/embed", "youtube-nocookie", "player.vimeo",
                          "youtu.be", "<iframe"), ()),
    ("redes", "redes sociales", "seccion",
     r"redes sociales|social media|boton (?:flotante )?de whatsapp|whatsapp flotante",
     ("facebook", "instagram", "whatsapp", "twitter", "tiktok", "linkedin", "youtube"), (),
     ("facebook.com", "instagram.com", "wa.me/", "api.whatsapp.com", "twitter.com", "tiktok.com",
      "linkedin.com", "fa-facebook", "fa-instagram", "fa-whatsapp", "bi-whatsapp"), ()),
)
_PIDE_CATALOGO = [(entrada, re.compile(r"(?<![a-z0-9])(?:" + entrada[3] + r")(?![a-z0-9])"))
                  for entrada in _CATALOGO_PEDIDO]

# Lo que va delante y niega («sin formulario», «quita los precios»).
# Un «no» suelto no basta: «no olvides los precios» los pide. «Sin embargo» no.
_RE_NEGACION = re.compile(
    r"(?<![a-z])(?:sin(?! embargo)|ni|nada de|excepto|salvo|quita\w*|elimina\w*|borra\w*|evita\w*|omit\w*"
    r"|no (?:quiero|necesito|incluy\w*|pong\w*|hace falta|llev\w*|agregu\w*|anad\w*|uses|hagas))"
    r"(?![a-z])[^.;,\n]{0,25}$")


def _negado(bajo: str, inicio: int) -> bool:
    return bool(_RE_NEGACION.search(bajo[max(0, inicio - 45):inicio]))


# Secciones que el catálogo no conoce: solo se informan (`fuerte=False`).
# Usar `secci(?:on|ones)`, no `secciones?`, que no casa el singular.
_RE_LISTA_DE_SECCIONES = re.compile(
    r"(?<![a-z])(?:secci(?:on|ones)|apartados?|bloques?|pestanas?|modulos?|pantallas?)"
    r"(?:\s+(?:de|del|con|sobre|para|llamad[ao]s?)\s+|\s*:\s*)([^.;:\n()\"«»“”]{3,120})")
_RE_SEPARA_ITEMS = re.compile(r",|\s+(?:y|e|o|u)\s+|/")
_RE_CORTA_ITEM = re.compile(r"\s(?:con|que|donde|para|en|sobre|al?|del?|como|incluyendo|tipo|segun|mediante"
                            r"|usando|bien|muy|mas)\s")
_ARTICULOS = frozenset({"la", "el", "los", "las", "un", "una", "unos", "unas", "nuestro", "nuestra",
                        "nuestros", "nuestras", "tu", "tus", "su", "sus", "mi", "mis", "lo", "cada"})
# Lo que va detrás de «sección de» pero no es el nombre de una sección (el
# aspecto, el relleno o la propia página): se descarta.
_NO_ES_SECCION = frozenset({
    "diseno", "estilo", "estilos", "imagen", "imagenes", "foto", "fotos", "fondo", "color", "colores",
    "texto", "textos", "informacion", "contenido", "contenidos", "animacion", "animaciones", "efecto",
    "efectos", "icono", "iconos", "tarjeta", "tarjetas", "boton", "botones", "enlace", "enlaces",
    "titulo", "titulos", "inicio", "home", "principal", "cabecera", "encabezado", "pie", "footer",
    "header", "hero", "navegacion", "menu", "web", "pagina", "paginas", "sitio", "landing", "todo",
    "toda", "todos", "todas", "varias", "varios", "algunas", "algunos", "dos", "tres", "cuatro",
    "cinco", "seis", "siete", "ocho", "nueve", "diez", "otra", "otro", "otras", "otros", "esta",
    "este", "forma", "manera", "tipo", "responsive", "javascript", "css", "html", "zona", "area",
    "parte", "espacio", "lugar", "seccion", "secciones", "modulo", "modulos", "pantalla", "datos",
    "usuario", "usuarios", "interfaz", "presentacion", "calidad", "alta", "buena", "facil",
    # El dispositivo no es una sección: «pantallas de móvil, tablet y escritorio» no pide
    # tres. Las medidas («pantallas de 360px») se descartan aparte.
    "movil", "moviles", "celular", "celulares", "tablet", "tablets", "tableta", "tabletas", "escritorio",
    "ordenador", "ordenadores", "computador", "computadora", "portatil", "laptop", "dispositivo",
    "dispositivos", "resolucion", "resoluciones", "tamano", "tamanos", "ancho", "alto",
    # Ni el adjetivo que va delante del nombre («nuevas colecciones»).
    "moderno", "moderna", "modernos", "modernas", "bonito", "bonita", "bonitos", "bonitas", "elegante",
    "elegantes", "limpio", "limpia", "grande", "grandes", "pequeno", "pequena", "pequenos", "pequenas",
    "nuevo", "nueva", "nuevos", "nuevas", "oscuro", "oscura", "claro", "clara", "lateral", "superior",
    "inferior", "minimalista", "profesional", "atractivo", "atractiva", "llamativo", "llamativa",
    "sencillo", "sencilla", "simple", "completo", "completa", "amplio", "amplia", "interactivo",
    "interactiva", "dinamico", "dinamica", "visual", "corporativo", "corporativa", "creativo", "creativa",
    "unico", "unica", "mejor", "mejores", "propio", "propia", "general", "basico", "basica", "breve",
})

# Un arreglo nombra lo que ya existe: solo se informa; lo dado tal cual frena.
# Si pide más, no es arreglo. Verbos enteros: `crea\w*` casaría «creativa».
_RE_ARREGLO = re.compile(
    r"(?<![a-z])(?:corrig\w*|corrij\w*|correg(?:ir|irlo|irla|irlos|irlas)|arregl(?:a|ar|ame|alo|ala|alos|alas|es|en)"
    r"|repar(?:a|ar|ame|alo|ala|es)|solucion(?:a|ar|ame|alo|ala)|depur(?:a|ar|alo|ala)"
    r"|no (?:funciona\w*|abre\w*|carga\w*|responde\w*|envia\w*|se ve\w*|se abre\w*|se carga\w*|se muestra\w*))"
    r"(?![a-z])")
_RE_ENCARGO_QUE_CREA = re.compile(
    r"(?<![a-z])(?:haz|hazme|hacer|crea|creame|crear|construye|construyas|construir|disena|disename|disenar"
    r"|maqueta|maquetar|genera|generame|generar|desarrolla|desarrollame|desarrollar|monta|montame|montar"
    r"|anade|anadele|anadir|anadas|agrega|agregale|agregar|agregues|incluye|incluyas|incluir|pon|ponle"
    r"|pongas|que (?:tenga|lleve|incluya)n?)(?![a-z])")


def _es_mision_de_arreglo(bajo: str) -> bool:
    return bool(_RE_ARREGLO.search(bajo)) and not _RE_ENCARGO_QUE_CREA.search(bajo)


def _raiz_de_palabra(palabra: str) -> str:
    """«reportes» -> «report», «ventas» -> «venta»: raíz para el prefijo."""
    if len(palabra) > 5 and palabra.endswith("es") and palabra[-3] not in "aeiou":
        return palabra[:-2]
    if len(palabra) > 4 and palabra.endswith("s"):
        return palabra[:-1]
    return palabra


# Comillas de un texto literal que la página debe mostrar: título, lema o botón.
# Se reconocen «», “” y comillas rectas.
_RE_LITERAL = re.compile(r"«([^»\n]{2,90})»|“([^”\n]{2,90})”|\"([^\"\n]{2,90})\"")
_RE_LITERAL_NO_ES_TEXTO = re.compile(r"[/\\<>{}=`]|https?:|www\.|^[\w.-]+\.[a-z]{2,4}$")
# Lo citado que empieza por un verbo de encargo o un comando es una orden, no un
# texto que mostrar: «hazme una web bonita», "npm start".
_VERBOS_DE_ENCARGO = frozenset({"haz", "hazme", "crea", "creame", "quiero", "necesito", "disena", "construye",
                                "genera", "pon", "agrega", "anade", "modifica", "cambia", "arregla", "usa",
                                "npm", "npx", "pip", "python", "py", "node", "git", "cd", "docker", "yarn",
                                "pnpm", "go", "cargo", "curl"})
# También lo que describe la página y no es un texto suyo, como «una web con
# precios» citado del usuario.
_RE_LITERAL_DESCRIBE = re.compile(r"(?<![a-z])(?:web|pagina|landing|sitio|seccion(?:es)?|app|aplicacion)(?![a-z])")
# Lo citado tras estas palabras es un nombre, no un texto de la página.
_RE_CITA_QUE_NO_SE_PINTA = re.compile(
    r"(?:estilo|tipo|skill|habilidad|fuente|tipografia|paleta|carpeta|archivo|fichero|comando|clase"
    r"|libreria|framework|plantilla|tema|proyecto|repositorio|ejecuta|corre|lanza|instala|terminal)\s*:?\s*$")

_RE_CORREO_ENCARGO = re.compile(_RE_CORREO, re.IGNORECASE)
_RE_TELEFONO_ENCARGO = re.compile(r"(?<![\w.,$€£])\+?\d[\d \t().-]{5,18}\d(?![\w%€$])")
_RE_PRECIO_ENCARGO = re.compile(
    r"[$€£]\s?\d[\d.,]*|(?<![\w.,])\d[\d.,]*\s?(?:€|usd|eur|cop|mxn|ars|clp|pen|pesos|dolares|euros)(?![a-z])")
# Importe que cuesta el trabajo, no un precio que enseñe la página.
_RE_IMPORTE_DEL_TRABAJO = re.compile(
    r"(?:presupuesto|cobr\w*|pag\w*|invert\w*|inversion|honorarios|(?:costo|coste|precio) del proyecto)"
    r"[^.;\n]{0,25}$")

# Colores con nombre: tono, saturación y luminosidad, y nombres de Tailwind.
# Los tramos son anchos; la puerta pide que el color esté, no cuál.
_TONOS: Dict[str, Tuple[str, Tuple[float, float], Tuple[float, float], Tuple[float, float], str]] = {
    "azul": (r"azul(?:es)?", (190, 255), (0.22, 1), (0.12, 0.9), "blue|sky|indigo"),
    "celeste": (r"celestes?", (180, 215), (0.22, 1), (0.45, 0.96), "sky|cyan|blue"),
    "verde": (r"verdes?", (70, 170), (0.18, 1), (0.1, 0.9), "green|emerald|lime|teal"),
    "rojo": (r"roj[oa]s?", (345, 15), (0.3, 1), (0.15, 0.85), "red|rose"),
    "naranja": (r"naranjas?|anaranjad[oa]s?", (15, 42), (0.35, 1), (0.25, 0.85), "orange|amber"),
    "amarillo": (r"amarill[oa]s?", (44, 66), (0.35, 1), (0.3, 0.92), "yellow|amber"),
    "dorado": (r"dorad[oa]s?|oro", (36, 56), (0.3, 1), (0.25, 0.8), "amber|yellow"),
    "morado": (r"morad[oa]s?|violetas?|purpuras?|lilas?|lavanda", (250, 300), (0.18, 1), (0.12, 0.92),
               "purple|violet|indigo|fuchsia"),
    "rosa": (r"rosas?|rosad[oa]s?|fucsias?|magentas?", (295, 345), (0.25, 1), (0.25, 0.95), "pink|rose|fuchsia"),
    "turquesa": (r"turquesas?|aguamarina|cian", (160, 195), (0.25, 1), (0.2, 0.9), "teal|cyan"),
    "marron": (r"marron(?:es)?|cafe|chocolate|terracota", (10, 45), (0.15, 1), (0.08, 0.5), "amber|orange|stone"),
    "vinotinto": (r"vinotinto|burdeos|granate|vino tinto", (330, 20), (0.25, 1), (0.08, 0.42), "rose|red"),
    "beige": (r"beige|crema|arena", (25, 60), (0.15, 1), (0.72, 0.97), "stone|amber|orange"),
    "negro": (r"negr[oa]s?", (0, 360), (0, 1), (0, 0.16), r"black|(?:neutral|gray|zinc|slate|stone)-9\d0"),
    "blanco": (r"blanc[oa]s?", (0, 360), (0, 1), (0.93, 1), "white"),
    "gris": (r"gris(?:es)?|plateado|plata", (0, 360), (0, 0.16), (0.2, 0.88), "gray|slate|zinc|neutral|stone"),
}
_RE_VENTANA_COLOR = re.compile(
    r"(?<![a-z])(?:colou?r(?:es)?|tonos?|tonalidad(?:es)?|paleta|fondos?|gama|identidad visual)(?![a-z])"
    r"[^.;\n]{0,50}")
_RE_HEX_ENCARGO = re.compile(r"#(?:[0-9a-f]{6}|[0-9a-f]{3})(?![0-9a-z])")

_RE_IDIOMA = re.compile(r"(?<![a-z])(?:en|in|idioma)\s+(ingles|english|portugues|frances|aleman|italiano)(?![a-z])")
_RE_CONTEXTO_IDIOMA = re.compile(r"pagina|web|sitio|landing|texto|contenido|todo|toda|escrit|redact|traduc"
                                 r"|portal|interfaz|tienda")
_IDIOMAS = {"ingles": ("en", "inglés"), "english": ("en", "inglés"), "portugues": ("pt", "portugués"),
            "frances": ("fr", "francés"), "aleman": ("de", "alemán"), "italiano": ("it", "italiano")}
# Palabras que delatan cada idioma y apenas salen en los otros.
_PALABRAS_DEL_IDIOMA: Dict[str, frozenset] = {
    "es": frozenset({"el", "los", "las", "del", "que", "para", "con", "nuestro", "nuestra", "nuestros", "una",
                     "por", "es", "tu", "su", "y"}),
    "en": frozenset({"the", "and", "of", "to", "your", "our", "with", "for", "you", "we", "is", "are", "this",
                     "from"}),
    "pt": frozenset({"voce", "nao", "nosso", "nossa", "nossos", "sao", "com", "os", "ao", "seu", "sua", "uma"}),
    "fr": frozenset({"le", "les", "des", "et", "avec", "pour", "notre", "nos", "vous", "est", "une", "du", "au",
                     "sur"}),
    "de": frozenset({"der", "die", "das", "und", "mit", "fur", "ihr", "wir", "ist", "ein", "eine", "nicht", "zu"}),
    "it": frozenset({"il", "gli", "della", "che", "per", "nostro", "nostra", "sono", "di", "delle", "degli"}),
}

# Tope de requisitos: la puerta tiene que caber en un aviso legible.
_MAX_REQUISITOS = 16


def _palabra_entera(palabra: str) -> str:
    """Patrón de una palabra de pantalla: entera con su plural, o como principio si acaba en `*`."""
    if palabra.endswith("*"):
        return _aguja(palabra[:-1])
    return _aguja(palabra) + r"(?:s|es)?(?![a-z0-9])"


def _requisito_de_catalogo(entrada: Tuple[Any, ...], fuerte: bool = True) -> Requisito:
    clave, etiqueta, tipo, pide, palabras, patrones, marcas, cuentas = entrada
    pistas = [p.replace("*", "…") for p in palabras[:5]]
    if patrones:
        pistas.append({"precios": "un importe con moneda", "contacto": "un correo",
                       "horario": "una hora"}.get(clave, "su patrón"))
    if marcas:
        pistas.append("en el código: " + ", ".join(marcas[:4]))
    if cuentas:
        pistas.append(" o ".join(f"{n}+ {c}" for c, n in cuentas) + " según el auditor")
    return Requisito(clave=clave, etiqueta=etiqueta, tipo=tipo, busca=", ".join(pistas),
                     agujas=tuple(_palabra_entera(p) for p in palabras), patrones=tuple(patrones),
                     marcas=tuple(marcas), cuentas=tuple(cuentas), fuerte=fuerte,
                     dice=r"(?<![a-z0-9])(?:" + pide + r")(?![a-z0-9])")


def _patron_de_digitos(digitos: str, separadores: str) -> str:
    return r"(?<!\d)" + separadores.join(re.escape(d) for d in digitos) + r"(?!\d)"


@lru_cache(maxsize=64)
def requisitos_del_encargo(objetivo: str) -> Tuple[Requisito, ...]:
    """Lo que pide el encargo y se puede comprobar en la página, en su orden.

    Solo los `fuerte` frenan `done`; las secciones de «sección de…» se informan.
    Lo negado no se pide.
    """
    texto = objetivo or ""
    bajo = _sin_tildes(texto)
    if not bajo.strip():
        return ()
    hallados: Dict[str, Requisito] = {}
    arreglo = _es_mision_de_arreglo(bajo)

    def _anade(req: Requisito) -> None:
        if req.clave not in hallados and len(hallados) < _MAX_REQUISITOS:
            hallados[req.clave] = req

    for entrada, pide in _PIDE_CATALOGO:
        if any(not _negado(bajo, m.start()) for m in pide.finditer(bajo)):
            _anade(_requisito_de_catalogo(entrada, fuerte=not arreglo))

    # Las secciones nombradas a ciegas van al final: con el tope, una lista larga no debe
    # comerse el sitio de los datos y textos dados.
    nombradas: List[Requisito] = []
    for lista in _RE_LISTA_DE_SECCIONES.finditer(bajo):
        if _negado(bajo, lista.start()):
            continue
        for trozo in _RE_SEPARA_ITEMS.split(lista.group(1)):
            item = " " + trozo.strip() + " "
            if any(p.search(item) for _e, p in _PIDE_CATALOGO):
                continue  # ya lo pide el catálogo, en todas sus formas
            corte = _RE_CORTA_ITEM.search(item)
            palabras = _plano(item[:corte.start()] if corte else item).split()
            while palabras and palabras[0] in _ARTICULOS:
                palabras.pop(0)
            # Solo la primera palabra da la sección: si no es un nombre (corto, de aspecto o con
            # cifras), no hay sección.
            nombre = palabras[0] if palabras else ""
            if len(nombre) < 4 or nombre in _NO_ES_SECCION or any(c.isdigit() for c in nombre):
                continue
            raiz = _raiz_de_palabra(nombre)
            nombradas.append(Requisito(clave="seccion:" + raiz, etiqueta=nombre, tipo="seccion",
                                       busca=raiz + "…", agujas=(_aguja(raiz),), fuerte=False))

    for m in _RE_LITERAL.finditer(texto):
        literal = next(g for g in m.groups() if g is not None).strip()
        plano = _plano(literal)
        palabras = plano.split()
        if (not palabras or len(palabras) > 10 or sum(c.isalpha() for c in plano) < 2
                or _RE_LITERAL_NO_ES_TEXTO.search(literal) or palabras[0] in _VERBOS_DE_ENCARGO
                or _RE_LITERAL_DESCRIBE.search(plano)):
            continue
        antes = bajo[max(0, m.start() - 30):m.start()]
        if _RE_CITA_QUE_NO_SE_PINTA.search(antes) or _negado(bajo, m.start()):
            continue
        _anade(Requisito(clave="texto:" + plano, etiqueta="«" + literal + "»", tipo="texto",
                         busca="ese texto tal cual", agujas=(_aguja(literal) + r"(?![a-z0-9])",)))

    for m in _RE_CORREO_ENCARGO.finditer(texto):
        correo = m.group(0).lower().rstrip(".")
        _anade(Requisito(clave="dato:" + correo, etiqueta="correo " + correo, tipo="dato",
                         busca="ese correo en pantalla o en un mailto:", patrones=(re.escape(correo),),
                         marcas=("mailto:" + correo,)))
    for m in _RE_TELEFONO_ENCARGO.finditer(texto):
        bruto = m.group(0).strip()
        digitos = re.sub(r"\D", "", bruto)
        if (not 7 <= len(digitos) <= 13
                or re.fullmatch(r"(?:19|20)\d\d\s*[-–]\s*(?:19|20)\d\d", bruto)
                or re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?", bruto)
                or re.fullmatch(r"\d{1,2}[-.]\d{1,2}[-.]\d{2,4}", bruto)):
            continue
        if any(bruto in c.group(0) for c in _RE_CORREO_ENCARGO.finditer(texto)):
            continue
        clave = digitos[-10:]
        # NIT y cédula se piden igual que los teléfonos; solo cambia cómo se nombran al agente.
        es_telefono = re.search(r"(?:tel\w*|celular|movil|whatsapp|llam\w*|contacto)\W{0,3}(?:\w+\W+){0,2}$",
                                _sin_tildes(texto[max(0, m.start() - 30):m.start()]))
        _anade(Requisito(clave="dato:" + clave, etiqueta=("teléfono " if es_telefono else "número ") + bruto,
                         tipo="dato", busca="ese número en pantalla (con o sin espacios y prefijo)",
                         patrones=(_patron_de_digitos(clave, r"[\s().+-]{0,3}"),)))
    for m in _RE_PRECIO_ENCARGO.finditer(bajo):
        if _RE_IMPORTE_DEL_TRABAJO.search(bajo[max(0, m.start() - 45):m.start()]) or _negado(bajo, m.start()):
            continue
        cifra = re.sub(r"[.,]00(?!\d)", "", re.search(r"\d[\d.,]*", m.group(0)).group(0).rstrip(".,"))
        digitos = re.sub(r"\D", "", cifra)
        if not digitos:
            continue
        _anade(Requisito(clave="dato:precio:" + digitos, etiqueta="precio " + m.group(0).strip().rstrip(".,;:"), tipo="dato",
                         busca="esa cifra en pantalla", patrones=(_patron_de_digitos(digitos, r"[.,\s]?"),)))

    for ventana in _RE_VENTANA_COLOR.finditer(bajo):
        for tono, (nombres, *_resto) in _TONOS.items():
            for m in re.finditer(r"(?<![a-z])(?:" + nombres + r")(?![a-z])", ventana.group(0)):
                if not _negado(bajo, ventana.start() + m.start()):
                    # En un arreglo, «el fondo sale rojo» describe lo que hay.
                    _anade(Requisito(clave="color:" + tono, etiqueta="color " + m.group(0), tipo="color",
                                     busca=f"un color {tono} en los estilos (hex, rgb, hsl o clase de Tailwind)",
                                     agujas=(_aguja(m.group(0)),), tono=tono, fuerte=not arreglo))
                    break
    for m in _RE_HEX_ENCARGO.finditer(bajo):
        hexa = m.group(0)
        largo = hexa if len(hexa) == 7 else "#" + "".join(c * 2 for c in hexa[1:])
        _anade(Requisito(clave="color:" + largo, etiqueta="color " + hexa, tipo="color",
                         busca="ese hex en los estilos", agujas=(_aguja(hexa[1:]),),
                         marcas=tuple(sorted({hexa, largo}))))

    for m in _RE_IDIOMA.finditer(bajo):
        if not m.group(0).startswith("idioma") and not _RE_CONTEXTO_IDIOMA.search(bajo[max(0, m.start() - 60):m.start()]):
            continue
        codigo, nombre = _IDIOMAS[m.group(1)]
        _anade(Requisito(clave="idioma:" + codigo, etiqueta="en " + nombre, tipo="idioma",
                         busca=f"que el texto de la página esté en {nombre}",
                         agujas=(_aguja(m.group(1)), _aguja(nombre)), idioma=codigo))
    for req in nombradas:
        _anade(req)
    return tuple(hallados.values())


def _hay_pedido(estado: EstadoMision) -> bool:
    """Si la puerta aplica: con solo secciones informadas no hay nada que frene."""
    try:
        return any(r.fuerte for r in requisitos_del_encargo(getattr(estado, "objetivo", "") or ""))
    except Exception:
        return False


# Dónde puede vivir el texto visible: plantillas, componentes, JS que lo pinta y sus datos,
# estilos (colores) y cadenas de un backend sencillo.
_EXT_PEDIDO = _EXT_FRONTEND | _EXT_SERVIDOR_JS | _EXT_DISENO | {".json", ".py", ".php", ".rb"}
_EXT_CON_MARCADO = {".html", ".htm", ".ejs", ".hbs", ".pug", ".vue", ".svelte"}
# Extensiones que son una página con URL propia, no un componente de otra.
_EXT_PAGINA = {".html", ".htm", ".ejs", ".hbs", ".pug"}
_EXT_CON_COLORES = _EXT_DISENO | _EXT_CON_MARCADO | {".jsx", ".tsx", ".js"}
_NO_ES_INTERFAZ = frozenset({"package.json", "package-lock.json", "tsconfig.json", "jsconfig.json",
                             "composer.json", "composer.lock"})
_MAX_FICHEROS_PEDIDO = 120
_MAX_BYTES_PEDIDO = 600_000
_MAX_TEXTO_VISIBLE = 400_000

_RE_CADENA_CODIGO = re.compile(r"""(["'])((?:\\.|(?!\1)[^\\\n]){2,400})\1""")
_RE_PLANTILLA_JS = re.compile(r"`((?:\\.|[^`\\]){2,6000})`", re.S)
_RE_TEXTO_JSX = re.compile(r">([^<>{}]{2,400})<")
_RE_HEX_CSS = re.compile(r"#([0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![0-9a-z_-])")
_RE_RGB_CSS = re.compile(r"rgba?\(\s*(\d{1,3})[\s,]+(\d{1,3})[\s,]+(\d{1,3})")
_RE_HSL_CSS = re.compile(r"hsla?\(\s*(-?\d+(?:\.\d+)?)(?:deg)?[\s,]+(\d+(?:\.\d+)?)%[\s,]+(\d+(?:\.\d+)?)%")


def _sin_etiquetas(fragmento: str) -> str:
    """Texto que pinta un trozo de HTML, con alt, title, placeholder, aria-label y value.
    Los `id` no cuentan: una `<section id='precios'></section>` vacía
    no es una sección de precios.
    """
    s = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1\s*>", " ", fragmento)
    s = re.sub(r"(?s)<!--.*?-->", " ", s)
    extra = [m.group(2) for m in re.finditer(
        r"""(?i)\b(?:alt|title|placeholder|aria-label|value)\s*=\s*(["'])(.*?)\1""", s)]
    s = re.sub(r"\{\{.*?\}\}|\{%.*?%\}|<%.*?%>", " ", s, flags=re.S)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    return _html_std.unescape(s + " " + " ".join(extra))


def _cadenas_de_codigo(fuente: str, jsx: bool = False, almohadilla: bool = False) -> str:
    """Texto visible de un fichero de código: cadenas y texto entre etiquetas de un componente.

    `almohadilla` True abre comentario con `#` (Python, PHP, Ruby); en JS cortaría «el #1».
    """
    s = re.sub(r"(?s)/\*.*?\*/", " ", fuente)
    s = re.sub(r"(?m)(?<![:\"'\w])(?://|#).*$" if almohadilla else r"(?m)(?<![:\"'\w])//.*$", " ", s)
    # Sin espacios y con guion o barra baja es selector o clase ('btn_primary'), no texto.
    # Con etiquetas se lee como HTML, también el `d` de un SVG.
    partes = [_sin_etiquetas(m.group(2)) if "<" in m.group(2) else m.group(2)
              for m in _RE_CADENA_CODIGO.finditer(s)
              if not (m.group(2)[:1] in ".#/" or (" " not in m.group(2) and re.search(r"[-_]", m.group(2))))]
    partes += [_sin_etiquetas(re.sub(r"\$\{[^}]*\}", " ", m.group(1))) for m in _RE_PLANTILLA_JS.finditer(s)]
    if jsx:
        partes += [m.group(1) for m in _RE_TEXTO_JSX.finditer(s)]
    return " ".join(partes)


def _colores_del_codigo(codigo: str) -> List[Tuple[float, float, float, str]]:
    """Colores: (tono en grados, luminosidad, saturación, cómo está escrito)."""
    vistos: List[Tuple[float, float, float, str]] = []
    for m in _RE_HEX_CSS.finditer(codigo):
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h[:3])
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
        hue, luz, sat = colorsys.rgb_to_hls(r, g, b)
        vistos.append((hue * 360, luz, sat, "#" + m.group(1)))
    for m in _RE_RGB_CSS.finditer(codigo):
        r, g, b = (min(int(x), 255) / 255 for x in m.groups())
        hue, luz, sat = colorsys.rgb_to_hls(r, g, b)
        vistos.append((hue * 360, luz, sat, m.group(0) + ")"))
    for m in _RE_HSL_CSS.finditer(codigo):
        hue, sat, luz = float(m.group(1)) % 360, float(m.group(2)) / 100, float(m.group(3)) / 100
        vistos.append((hue, luz, sat, m.group(0) + ")"))
    return vistos[:300]


_CACHE_FICHERO_PEDIDO: Dict[str, Tuple[Tuple[int, int], Tuple[str, str, List[Tuple[float, float, float, str]]]]] = {}
_CACHE_INTERFAZ: Dict[str, Tuple[Tuple[Any, ...], Dict[str, Any]]] = {}


def _interfaz_de_fichero(ruta: str, firma: Tuple[int, int]) -> Tuple[str, str, List[Tuple[float, float, float, str]]]:
    """(texto que enseña, código en minúsculas, colores) de un fichero, por firma."""
    previo = _CACHE_FICHERO_PEDIDO.get(ruta)
    if previo and previo[0] == firma:
        return previo[1]
    bajo = os.path.basename(ruta).lower()
    ext = os.path.splitext(bajo)[1]
    if ".min." in bajo:
        # Una librería copiada se reconoce por el nombre (`.min.`): su texto no es el de la página.
        resultado: Tuple[str, str, List[Tuple[float, float, float, str]]] = ("", bajo, [])
    else:
        try:
            with open(ruta, "r", encoding="utf-8", errors="ignore") as f:
                fuente = f.read(_MAX_BYTES_PEDIDO)
        except OSError:
            fuente = ""
        if ext in _EXT_CON_MARCADO:
            guiones = " ".join(_cadenas_de_codigo(m.group(1)) for m in re.finditer(
                r"(?is)<script\b[^>]*>(.*?)</script\s*>", fuente))
            visible = _sin_etiquetas(fuente) + " " + guiones
        elif ext in _EXT_DISENO:
            visible = ""
        else:
            visible = _cadenas_de_codigo(fuente, jsx=ext in (".jsx", ".tsx"), almohadilla=ext in (".py", ".php", ".rb"))
        codigo = fuente.lower()
        colores = _colores_del_codigo(codigo) if ext in _EXT_CON_COLORES else []
        resultado = (visible, codigo, colores)
    if len(_CACHE_FICHERO_PEDIDO) > 2000:
        _CACHE_FICHERO_PEDIDO.clear()
    _CACHE_FICHERO_PEDIDO[ruta] = (firma, resultado)
    return resultado


def _interfaz_en_disco(raiz: str) -> Dict[str, Any]:
    """Ficheros de interfaz de `raiz`, en caché por firma (fecha y tamaño).

    Se llama varias veces por turno: solo se relee lo que cambió.
    """
    vacia: Dict[str, Any] = {"plano": "", "crudo": "", "codigo": "", "colores": [], "cuentas": {}, "paginas": {}}
    if not raiz or not os.path.isdir(raiz):
        return vacia
    firma: List[Tuple[str, int, int]] = []
    for actual, dirs, files in os.walk(raiz):
        rel = os.path.relpath(actual, raiz)
        profundidad = 0 if rel == "." else rel.count(os.sep) + 1
        dirs[:] = sorted(d for d in dirs if d not in _DIRS_IGNORADOS and not d.startswith("."))
        if profundidad >= _MAX_PROFUNDIDAD:
            dirs[:] = []
        for nombre in sorted(files):
            bajo = nombre.lower()
            if os.path.splitext(bajo)[1] not in _EXT_PEDIDO or bajo in _NO_ES_INTERFAZ:
                continue
            ruta = os.path.join(actual, nombre)
            try:
                st = os.stat(ruta)
            except OSError:
                continue
            if st.st_size <= _MAX_BYTES_PEDIDO:
                firma.append((ruta, st.st_mtime_ns, st.st_size))
            if len(firma) >= _MAX_FICHEROS_PEDIDO:
                break
        if len(firma) >= _MAX_FICHEROS_PEDIDO:
            break
    clave = tuple(firma)
    previo = _CACHE_INTERFAZ.get(raiz)
    if previo and previo[0] == clave:
        return previo[1]
    visibles, codigos, colores = [], [], []
    paginas: Dict[str, str] = {}
    for ruta, mtime, tam in firma:
        visible, codigo, cols = _interfaz_de_fichero(ruta, (mtime, tam))
        visibles.append(visible)
        codigos.append(codigo)
        nombre = os.path.relpath(ruta, raiz).replace("\\", "/")
        colores.extend((h, luz, sat, token, nombre) for h, luz, sat, token in cols)
        if os.path.splitext(nombre.lower())[1] in _EXT_PAGINA:
            paginas[nombre] = visible[:_MAX_TEXTO_VISIBLE]
    visible = " ".join(visibles)[:_MAX_TEXTO_VISIBLE]
    codigo = "\n".join(codigos)
    agregado = {
        "plano": _plano(visible), "crudo": _sin_tildes(visible), "codigo": codigo, "colores": colores[:800],
        "cuentas": {"formularios": codigo.count("<form"),
                    "inputs": codigo.count("<input") + codigo.count("<textarea") + codigo.count("<select"),
                    "imagenes": codigo.count("<img")},
        # Texto visible de cada página, por su ruta.
        # El navegador solo pinta la auditada; las demás se leen de su fichero.
        "paginas": paginas,
    }
    if len(_CACHE_INTERFAZ) > 16:
        _CACHE_INTERFAZ.clear()
    _CACHE_INTERFAZ[raiz] = (clave, agregado)
    return agregado


@dataclass
class _Vista:
    """Lo que la página enseña, en las formas en que se compara."""
    plano: str = ""
    crudo: str = ""
    codigo: str = ""
    colores: List[Tuple[float, float, float, str, str]] = field(default_factory=list)
    cuentas: Dict[str, int] = field(default_factory=dict)
    # True si el texto es el que pintó el navegador, y no el de los ficheros.
    en_pagina: bool = False
    url: str = ""
    # Texto de los ficheros, solo cuando manda el del navegador.
    # Sirve para decir «está escrito, pero no se pinta».
    plano_ficheros: str = ""
    # Páginas no auditadas, con el texto visible de su fichero: (ruta, plano, crudo).
    # Solo cuando manda el del navegador.
    otras: List[Tuple[str, str, str]] = field(default_factory=list)


def _pagina_de_la_url(url: str, raiz: str, paginas: Iterable[str]) -> str:
    """Página (ruta relativa a `raiz`, con /) que sirve la URL auditada, o cadena vacía si
    ninguna casa.

    Sin página, nada queda auditado. En `file://` la ruta es el fichero.
    """
    try:
        partes = urlsplit(url or "")
        ruta = unquote(partes.path or "")
    except ValueError:
        return ""
    if partes.scheme not in ("file", "http", "https"):
        return ""  # sin URL o about:blank: no hay página auditada

    def _n(s: str) -> str:
        # Usa / y minúsculas; `os.path.normcase` en Windows volvería a poner `\`.
        return s.replace("\\", "/").lower()

    lista = sorted(paginas, key=lambda p: (p.count("/"), p))
    if partes.scheme == "file":
        local = ruta.lstrip("/") if re.match(r"^/[a-zA-Z]:", ruta) else ruta
        if raiz and local:
            try:
                rel = _n(os.path.relpath(os.path.normpath(local), raiz))
            except ValueError:      # otra unidad, en Windows
                rel = ""
            for p in lista:
                if _n(p) == rel:
                    return p
        # Si la ruta no es la de esta carpeta (una copia): se busca por nombre de fichero y, entre
        # los que lo comparten, el de sufijo de ruta más largo.
        cola = _n(local)
        casan = [p for p in lista if cola == _n(p) or cola.endswith("/" + _n(p))]
        return max(casan, key=len) if casan else ""
    tramo = ruta.strip("/")
    sin_ext = os.path.splitext(tramo)[0] if os.path.splitext(tramo)[1].lower() in _EXT_PAGINA else tramo
    for buscado in ([sin_ext + "/index", sin_ext] if sin_ext else ["index"]):
        b = _n(buscado)
        for p in lista:
            sin = _n(os.path.splitext(p)[0])
            if sin == b or sin.endswith("/" + b):
                return p
    return ""


def _vista_de_la_pagina(forma: FormaProyecto, estado: EstadoMision) -> _Vista:
    raiz = getattr(forma, "raiz", "") or ""
    disco = _interfaz_en_disco(raiz)
    pv = getattr(estado, "pagina_vista", None)
    # Solo vale una auditoría vigente: cualquier escritura de interfaz baja `web_auditada_ok`
    # (ver `_anotar_evidencia`).
    pv = pv if isinstance(pv, dict) and getattr(estado, "web_auditada_ok", False) else {}
    # Las `secciones` del auditor son ids (`section#precios`), no texto.
    trozos = " ".join(str(x) for k in ("encabezados", "botones") for x in (pv.get(k) or []))
    texto = str(pv.get("texto") or "")
    en_pagina = bool(texto.strip())
    cuentas = dict(disco["cuentas"])
    for k in ("formularios", "inputs", "imagenes"):
        try:
            cuentas[k] = max(int(cuentas.get(k) or 0), int(pv.get(k) or 0))
        except (TypeError, ValueError):
            pass
    otras: List[Tuple[str, str, str]] = []
    url = str(pv.get("url") or "")
    if en_pagina:
        # Con texto pintado se usa solo ese: `innerText` de un elemento oculto devuelve su
        # texto igual; `body.innerText` sí lo deja fuera.
        plano, crudo, plano_ficheros = _plano(texto), _sin_tildes(texto), disco["plano"]
        # Solo una página está pintada: las demás se leen de su fichero.
        # Si la URL no casa con ninguna (ruta de SPA), se usa el texto de los ficheros.
        paginas = disco.get("paginas") or {}
        auditada = _pagina_de_la_url(url, raiz, paginas)
        if auditada:
            otras = [(nombre, _plano(visible), _sin_tildes(visible))
                     for nombre, visible in sorted(paginas.items()) if nombre != auditada and visible.strip()]
    else:
        plano = (disco["plano"] + " " + _plano(trozos)).strip()
        crudo, plano_ficheros = disco["crudo"] + " " + _sin_tildes(trozos), ""
    return _Vista(plano=plano, crudo=crudo, codigo=disco["codigo"], colores=disco["colores"], cuentas=cuentas,
                  en_pagina=en_pagina, url=url, plano_ficheros=plano_ficheros, otras=otras)


def _extracto(texto: str, m: "re.Match") -> str:
    ini, fin = max(0, m.start() - 25), min(len(texto), m.end() + 25)
    return ("…" if ini else "") + " ".join(texto[ini:fin].split()) + ("…" if fin < len(texto) else "")


def _tono_casa(tono: str, hue: float, luz: float, sat: float) -> bool:
    _nombres, (h0, h1), (s0, s1), (l0, l1), _tw = _TONOS[tono]
    en_tono = h0 <= hue <= h1 if h0 <= h1 else (hue >= h0 or hue <= h1)
    return en_tono and s0 <= sat <= s1 and l0 <= luz <= l1


def _evidencia_de(req: Requisito, vista: _Vista) -> str:
    """Dónde se ve el requisito en la página, o "" si no se ve."""
    if req.tipo == "idioma":
        palabras = vista.plano.split()
        if len(palabras) < 40:
            return ""
        cuenta = {cod: sum(1 for p in palabras if p in lista) for cod, lista in _PALABRAS_DEL_IDIOMA.items()}
        suyo = cuenta.get(req.idioma, 0)
        rival = max((n for cod, n in cuenta.items() if cod != req.idioma), default=0)
        return f"{suyo} palabras típicas del idioma frente a {rival} del siguiente" if suyo >= 8 and suyo > rival else ""
    if req.tipo == "color":
        for marca in req.marcas:
            if marca in vista.codigo:
                return f"{marca} en los estilos"
        if req.tono:
            for hue, luz, sat, token, fichero in vista.colores:
                if _tono_casa(req.tono, hue, luz, sat):
                    return f"{token} en {fichero}"
            tailwind = re.search(r"(?<![a-z])(?:bg|text|from|via|to|border|ring|fill|stroke|accent|outline|decoration"
                                 r"|shadow|divide)-(?:" + _TONOS[req.tono][4] + r")(?:-\d{2,3})?(?![a-z0-9])",
                                 vista.codigo)
            if tailwind:
                return f"clase {tailwind.group(0)}"
        return ""
    # Primero lo pintado; luego las páginas sin auditar, diciendo cuál.
    fuentes = [(vista.plano, vista.crudo, "")] + [
        (plano, crudo, f" en {nombre} (texto de su fichero: esa página no se auditó)")
        for nombre, plano, crudo in vista.otras]
    for plano, crudo, donde in fuentes:
        for patron in req.agujas:
            m = re.search(patron, plano)
            if m:
                return "«" + _extracto(plano, m) + "»" + donde
        for patron in req.patrones:
            m = re.search(patron, crudo)
            if m:
                return "«" + _extracto(crudo, m) + "»" + donde
    for clave, minimo in req.cuentas:
        n = int(vista.cuentas.get(clave) or 0)
        if n >= minimo:
            return f"{n} {clave}"
    for marca in req.marcas:
        if marca in vista.codigo:
            return f"{marca} en el código de la interfaz"
    return ""


# Válvula: una cláusula del summary cuenta como «FALTA» o «NO APLICA» solo si empieza
# por esa palabra; delante solo puede ir la viñeta.
_RE_VALVULA_PEDIDO = re.compile(r"^[\W\d_]*(?:faltan?|no aplican?)(?![a-z])")
# Separa lo que falta del motivo: «FALTA precios: las tarifas»,
# «NO APLICA mapa -- tienda solo online».
_RE_MOTIVO_VALVULA = re.compile(r":|\s[-–—]+\s|[–—]|\(|(?<![a-z])(?:porque|ya que|pues|dado que|al no|hasta que)(?![a-z])")
# Cláusulas del summary: cortan en cada línea, viñeta, «;» o punto final.
# Un punto dentro de «index.html» o «$29.99» no corta.
_RE_CLAUSULAS_SUMMARY = re.compile(r"[\n\r•;]+|\.(?=\s|$)")
_RE_VISTO_EN_LA_FOTO = re.compile(r"(?<![a-z])(?:en la foto|en las fotos|en la captura|en las capturas)(?![a-z])")


def _nombrado_en(req: Requisito, plano: str) -> Optional["re.Match"]:
    """Dónde nombra `plano` al requisito: por su etiqueta, por lo dicho en el encargo
    o por sus palabras en pantalla.
    """
    nombre_plano = _plano(req.etiqueta)
    patrones = ([r"(?<![a-z0-9])" + re.escape(nombre_plano)] if nombre_plano else [])
    patrones += ([req.dice] if req.dice else []) + list(req.agujas)
    for patron in patrones:
        try:
            m = re.search(patron, plano)
        except re.error:
            continue
        if m:
            return m
    return None


def _lo_declarado(req: Requisito, clausulas: List[str], foto: bool) -> str:
    """Devuelve 'falta' si una cláusula del summary empieza por FALTA o NO APLICA y nombra
    el requisito antes del motivo; 'foto' si es un color visto en la captura.
    `clausulas`: sin tildes, con puntuación.
    """
    for clausula in clausulas:
        valvula = _RE_VALVULA_PEDIDO.match(clausula)
        sep = _RE_MOTIVO_VALVULA.search(clausula, valvula.end()) if valvula else None
        # El nombre va antes del separador y el motivo después: sin separador no se sabe
        # dónde acaba la lista. Sin motivo, la cláusula no vale.
        if sep and _nombrado_en(req, _plano(clausula[valvula.end():sep.start()])) \
                and sum(c.isalpha() for c in clausula[sep.end():]) >= 8:
            return "falta"
        if req.tipo == "color" and foto and _RE_VISTO_EN_LA_FOTO.search(clausula) \
                and _nombrado_en(req, _plano(clausula)):
            return "foto"
    return ""


def _cotejo_del_pedido(forma: FormaProyecto, estado: EstadoMision,
                       summary: str = "") -> Tuple[List[Dict[str, Any]], Optional[_Vista]]:
    requisitos = requisitos_del_encargo(getattr(estado, "objetivo", "") or "")
    if not requisitos:
        return [], None
    vista = _vista_de_la_pagina(forma, estado)
    clausulas = [c.strip() for c in _RE_CLAUSULAS_SUMMARY.split(_sin_tildes(summary or "")) if c.strip()]
    foto = bool(getattr(estado, "captura_tomada", False))
    filas: List[Dict[str, Any]] = []
    for req in requisitos:
        evidencia = _evidencia_de(req, vista)
        declarado = "" if evidencia else _lo_declarado(req, clausulas, foto)
        # Solo para lo que se lee: el nombre de un color o de un idioma escrito en
        # un fichero no dice si está.
        en_ficheros = bool(not evidencia and vista.plano_ficheros and req.tipo in ("seccion", "texto")
                           and any(re.search(a, vista.plano_ficheros) for a in req.agujas))
        filas.append({"clave": req.clave, "etiqueta": req.etiqueta, "tipo": req.tipo, "busca": req.busca,
                      "visto": bool(evidencia), "evidencia": evidencia, "declarado": declarado,
                      "cerrado": bool(evidencia or declarado), "en_ficheros": en_ficheros,
                      "fuerte": req.fuerte})
    return filas, vista


def lo_pedido_frente_a_lo_entregado(forma: FormaProyecto, estado: EstadoMision,
                                    summary: str = "") -> List[Dict[str, Any]]:
    """Lista de comprobación: cada requisito del encargo con su evidencia.

    Filas: `etiqueta`, `visto`, `evidencia`, `declarado` ('falta' o 'foto'), `cerrado` (visto o
    dicho) y `fuerte` (frena `done`).
    """
    return _cotejo_del_pedido(forma, estado, summary)[0]


def _puerta_del_pedido(forma: FormaProyecto, estado: EstadoMision, summary: str = "") -> str:
    """Devuelve el motivo de la puerta `pedido`, o cadena vacía si no aplica o no falta nada.

    Nunca lanza: un error aquí haría que el `except` del orquestador
    abriera todas las puertas a la vez.
    """
    try:
        if not forma.web:
            return ""
        filas, vista = _cotejo_del_pedido(forma, estado, summary)
        # Solo frena lo fuerte: una sección nombrada sin comprobarla se informa en la
        # brújula, pero no retiene la entrega (ver `Requisito.fuerte`).
        filas = [f for f in filas if f.get("fuerte", True)]
        sin = [f for f in filas if not f["cerrado"]]
        if not sin or vista is None:
            return ""
        # La primera frase no lleva puntos: `_puertas_saltadas` del orquestador corta
        # en el primero.
        nombres = ", ".join("«" + f["etiqueta"].strip("«»").replace(".", "") + "»" for f in sin[:6])
        if len(sin) > 6:
            nombres += f" y {len(sin) - 6} más"
        donde = ("en lo que pintó el navegador en la última auditoría"
                 + (f" ({vista.url})" if vista.url else "")
                 + (" y, en las páginas que no auditaste (" + ", ".join(n for n, _p, _c in vista.otras[:4])
                    + ("…" if len(vista.otras) > 4 else "") + "), en el texto visible de sus ficheros"
                    if vista.otras else "")
                 if vista.en_pagina else
                 "en el texto visible de los ficheros de la interfaz (sin código ni comentarios)")
        detalle = "; ".join(
            f"«{f['etiqueta'].strip('«»')}»: {f['busca']}"
            + (" -- ESTÁ en los ficheros, pero no en la página que se pintó" if f["en_ficheros"] else "")
            for f in sin[:6])
        vistos = [f for f in filas if f["visto"]]
        return (
            f"el encargo pide {len(sin)} cosa(s) que no se ven en la página: {nombres}. "
            f"Lo busqué {donde}: {detalle}. "
            f"De lo pedido sí se ve {len(vistos)} de {len(filas)}"
            + (" (" + ", ".join(f["etiqueta"] for f in vistos[:6]) + ")" if vistos else "") + ". "
            "Añade lo que falte donde se VEA --texto en pantalla o el elemento de verdad, no un comentario, "
            "un id vacío ni el nombre de un fichero-- y vuelve a auditar con inspect_web. Si alguna de verdad "
            "no va (el encargo no lo pedía así, o falta un dato que solo tiene el usuario), escribe en el "
            "summary una línea que EMPIECE por FALTA o NO APLICA, con su nombre y, tras dos puntos, el "
            "motivo, p. ej. «FALTA precios: el cliente no dio las tarifas» o «NO APLICA mapa: tienda solo "
            "online»: esa línea le llega al usuario y esta puerta la da por dicha. La palabra suelta en "
            "otra frase no cuenta."
        )
    except Exception as e:
        logger.warning(f"[Puerta de lo pedido] no se pudo cotejar el encargo con la página: {e}")
        return ""


def _pendiente_del_pedido_corto(forma: FormaProyecto, estado: EstadoMision) -> str:
    """El recordatorio corto de la brújula, con lo que falta por nombre."""
    try:
        sin = [f["etiqueta"] for f in lo_pedido_frente_a_lo_entregado(forma, estado)
               if not f["cerrado"] and f.get("fuerte", True)]
    except Exception:
        sin = []
    if not sin:
        return _VERIFICACION_CORTA["pedido"]
    return ("que se VEA en la página lo pedido que falta: " + ", ".join(sin[:5])
            + (f" y {len(sin) - 5} más" if len(sin) > 5 else "")
            + " (o una línea «FALTA <cosa>: motivo» en el summary)")


def _pedido_para_la_brujula(forma: FormaProyecto, estado: EstadoMision, fuerte: bool = True) -> List[str]:
    """Lo que pide el encargo, para enseñarlo antes de maquetar.

    La fase sale del disco; sin fichero, también se mira si el encargo habla de una web.
    `fuerte=False` incluye lo solo nombrado; no frena `done`.
    """
    try:
        objetivo = getattr(estado, "objetivo", "") or ""
        if not (forma.web or _RE_ENCARGO_WEB.search(_sin_tildes(objetivo))):
            return []
        return [r.etiqueta for r in requisitos_del_encargo(objetivo) if r.fuerte == fuerte]
    except Exception:
        return []


_RE_ENCARGO_WEB = re.compile(r"(?<![a-z])(?:web|pagina|landing|sitio|html|portal|frontend|dashboard"
                             r"|tienda online|interfaz)(?![a-z])")


# Solo los documentos de la misión (`Orchestrator._textos_de_documentos`).
# Un título es real si es `<h2>`, `## ` o `heading`, no una columna «Fuentes».
_MARCA_TITULO = "§§ "
_RE_TITULO_REFERENCIAS = re.compile(
    r"^(?:(?:lista de )?referencias(?: bibliograficas)?|bibliografia(?: consultada)?|webgrafia"
    r"|fuentes(?: consultadas| bibliograficas| de informacion)?|references|bibliography|works cited|obras citadas)"
    r"(?:\s*[(:\-–—].*)?$")
_RE_CITA_APA = re.compile(r"\((?:1[5-9]|20)\d{2}[a-z]?(?:,[^)]{0,30})?\)|\(s\.\s*f\.[^)]{0,6}\)|\(n\.\s*d\.\)", re.I)
_RE_URL_REF = re.compile(r"https?://[^\s<>\"'\]]+")


def _urls_de(texto: str) -> List[str]:
    """Las URL de un texto: el `)` final solo se quita si no abrió ninguno dentro de la URL."""
    salida = []
    for u in _RE_URL_REF.findall(str(texto or "")):
        u = u.rstrip(".,;:")
        while u.endswith(")") and u.count(")") > u.count("("):
            u = u[:-1].rstrip(".,;:")
        salida.append(u)
    return salida
_NO_SIGNIFICA = frozenset({"del", "las", "los", "the", "and", "san", "santa", "por", "para", "con", "una", "sobre",
                           "como", "este", "esta", "from", "with", "that", "edicion", "editorial", "disponible"})
_TIPOS_DE_REFERENCIAS = frozenset({"references", "referencias", "bibliography", "bibliografia"})
_TIPOS_DE_TITULO = frozenset({"heading", "titulo", "title", "section"})
MARCAS_DE_REFERENCIA_DECLARADA = ("REFERENCIA SIN VERIFICAR", "REFERENCIA DEL USUARIO")
MARCA_DATO_SIN_FUENTE = "DATO SIN FUENTE"
MARCA_DATO_CALCULADO = "DATO CALCULADO"
_RE_CIFRA = re.compile(
    r"\$\s?\d[\d.,]*|\d[\d.,]*\s?(?:%|por ciento|hl/hl|mil millones|millones?|billones|paises|plantas|cervecerias"
    r"|empleados|trabajadores|marcas|usd|cop)(?![a-z])")
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre")
_RE_FECHA_ROTULADA = re.compile(r"fecha\s*:\s*(?:\d{1,2}\s+de\s+)?(" + "|".join(_MESES) + r")\s+(?:de\s+)?(\d{4})")


def _cuerpo_sin_referencias(texto: str) -> str:
    """El documento sin sus secciones de referencias."""
    fuera, dentro = [], False
    for l in str(texto or "").splitlines():
        limpia = " ".join(l.split())
        if limpia.startswith(_MARCA_TITULO.strip()):
            dentro = _es_titulo_de_referencias(limpia)
        elif len(limpia) < 80 and _es_titulo_de_referencias(limpia) and not _sin_tildes(limpia).lower().startswith("fuentes"):
            dentro = True
        if not dentro:
            fuera.append(limpia.replace(_MARCA_TITULO.strip(), "").strip())
    return "\n".join(fuera)


def cifras_sin_fuente(textos: Iterable[str], corpus: str, dadas: str = "", summary: str = "") -> List[str]:
    """Cifras del texto que no aparecen en lo leído: porcentajes, dinero y cantidades con
    unidad («3 páginas» no cuenta). No prueba que la frase sea cierta.
    """
    leido = _sin_tildes(f"{corpus or ''} {dadas or ''}").lower()
    declarado = _sin_tildes(" ".join(l for l in str(summary or "").splitlines()
                                     if MARCA_DATO_SIN_FUENTE in l or MARCA_DATO_CALCULADO in l)).lower()
    faltan: List[str] = []
    for t in textos:
        if not entradas_de_referencias(t):
            continue
        for linea in _cuerpo_sin_referencias(t).splitlines():
            for m in _RE_CIFRA.finditer(_sin_tildes(linea).lower()):
                numero = re.search(r"\d[\d.,]*", m.group(0)).group(0).rstrip(".,")
                patron = rf"(?<![\d.,]){re.escape(numero)}(?![\d])"
                # Un «7» sale en cualquier página: un número corto tiene que venir con su unidad.
                unidad = m.group(0)[m.group(0).index(numero) + len(numero):].strip()
                if len(numero) <= 3 and unidad:
                    u = r"(?:%|por ciento)" if unidad in ("%", "por ciento") else re.escape(unidad)
                    en_lo_leido = re.search(rf"{patron}\s*(?:de\s+)?{u}", leido)
                else:
                    en_lo_leido = re.search(patron, leido)
                if not en_lo_leido and not re.search(patron, declarado) and m.group(0) not in faltan:
                    faltan.append(m.group(0).strip())
    return faltan


def fecha_que_no_es_la_de_hoy(textos: Iterable[str], mes: int, anio: int, dadas: str = "") -> str:
    """El «Fecha: octubre de 2026» de un documento si no es el mes de hoy y el usuario no lo pidió así; "" si no."""
    pedido = _sin_tildes(dadas or "").lower()
    for t in textos:
        for m in _RE_FECHA_ROTULADA.finditer(_sin_tildes(t).lower()):
            if (_MESES.index(m.group(1)) + 1, int(m.group(2))) != (mes, anio) and m.group(1) not in pedido:
                return f"{m.group(1)} de {m.group(2)}"
    return ""


def _es_titulo_de_referencias(linea: str) -> bool:
    limpio = re.sub(r"^[\s#>*_\-\d.)§]+|[\s*_:]+$", "", _sin_tildes(linea).lower())
    return bool(_RE_TITULO_REFERENCIAS.match(" ".join(limpio.split())))


def _lineas_de_json(obj: Any) -> Iterable[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for x in obj:
            yield from _lineas_de_json(x)
    elif isinstance(obj, dict):
        tipo = _sin_tildes(str(obj.get("type") or obj.get("tipo") or "")).lower()
        if tipo in _TIPOS_DE_REFERENCIAS:
            yield _MARCA_TITULO + "Referencias"
        for k, v in obj.items():
            clave = _sin_tildes(str(k)).lower()
            if clave in ("type", "tipo", "style", "estilo"):
                continue
            if clave in _TIPOS_DE_REFERENCIAS:
                yield _MARCA_TITULO + "Referencias"
            if isinstance(v, str) and (clave in ("titulo", "title", "heading")
                                       or (clave in ("text", "texto") and tipo in _TIPOS_DE_TITULO)):
                yield _MARCA_TITULO + v
                continue
            yield from _lineas_de_json(v)


def texto_de_fuente_de_documento(contenido: str, ruta: str = "") -> str:
    """El texto legible de lo que genera un documento, una pieza por línea y con sus títulos marcados."""
    import json as _json
    texto = str(contenido or "")
    ext = os.path.splitext(str(ruta or ""))[1].lower()
    if ext in (".json", ".jsonl"):
        try:
            return "\n".join(_lineas_de_json(_json.loads(texto)))
        except ValueError:
            try:
                return "\n".join(s for l in texto.splitlines() if l.strip() for s in _lineas_de_json(_json.loads(l)))
            except ValueError:
                pass
    if ext in (".html", ".htm"):
        t = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", texto)
        t = " ".join(t.split())
        t = re.sub(r"""(?i)<a\b[^>]*href=["'](https?://[^"']+)["'][^>]*>""", r" \1 ", t)
        t = re.sub(r"(?is)<h[1-6]\b[^>]*>(.*?)</h[1-6]>", lambda m: f"\n{_MARCA_TITULO}{m.group(1)}\n", t)
        t = re.sub(r"(?i)</?(?:p|div|li|ul|ol|tr|td|th|br|section|article|table)\b[^>]*>", "\n", t)
        return _html_std.unescape(re.sub(r"<[^>]+>", "", t))
    if ext == ".py":
        cadenas = [a or b for a, b in re.findall(r'"([^"\n]{3,})"|\'([^\'\n]{3,})\'', texto)]
        salida = []
        for c in cadenas:
            if _es_titulo_de_referencias(c) and not _sin_tildes(c).lower().strip().startswith("fuentes"):
                salida.append(_MARCA_TITULO + c)
            elif _RE_CITA_APA.search(c) or _RE_URL_REF.search(c):
                salida.append(c)
        return "\n".join(salida)
    lineas = []
    for l in texto.splitlines():
        m = re.match(r"^\s*(?:#{1,6}\s*(.+)|\*\*(.+)\*\*\s*:?\s*|-?\s*(?:titulo|title)\s*:\s*(.+))$", l)
        if m:
            lineas.append(_MARCA_TITULO + (m.group(1) or m.group(2) or m.group(3)).strip().strip("\"'"))
        elif _es_titulo_de_referencias(l) and not _sin_tildes(l).lower().strip().startswith("fuentes"):
            lineas.append(_MARCA_TITULO + l)
        else:
            lineas.append(re.sub(r"^\s*-\s*", "", l).strip().strip("\"'"))
    return "\n".join(lineas)


_ARRANQUE_DE_FRASE = frozenset({"a", "de", "en", "el", "la", "las", "los", "se", "si", "segun", "como", "para",
                                "por", "con", "sin", "sobre", "esta", "estas", "este", "estos", "aqui", "todas",
                                "todos", "cada", "the", "this", "these", "all", "below", "following"})


def _parece_referencia(linea: str) -> bool:
    """Una cita, no una frase de presentación: lleva enlace o año APA, o empieza por autor
    o entidad de hasta siete palabras con mayúscula, seguida de coma o punto.
    """
    if linea.endswith(":"):
        return False
    if _RE_URL_REF.search(linea) or _RE_CITA_APA.search(linea):
        return True
    m = re.match(r"^\[?\d{0,3}[\].)]?\s*([^,.]{2,60}?)[,.](?:\s|$)", linea)
    if not m:
        return False
    cabeza = m.group(1).split()
    return (len(cabeza) <= 7 and any(p[:1].isupper() for p in cabeza)
            and _sin_tildes(cabeza[0]).lower() not in _ARRANQUE_DE_FRASE)


def entradas_de_referencias(texto: str) -> List[str]:
    """Devuelve las entradas de las secciones de referencias, de su título al siguiente.
    Una frase de presentación no es una entrada.
    """
    entradas: List[str] = []
    dentro = False
    for l in str(texto or "").splitlines():
        l = " ".join(l.split())
        if l.startswith(_MARCA_TITULO.strip()):
            dentro = _es_titulo_de_referencias(l)
        elif len(l) < 80 and _es_titulo_de_referencias(l) and not _sin_tildes(l).lower().startswith("fuentes"):
            dentro = True
        elif dentro and len(l) >= 12 and l not in entradas and _parece_referencia(l):
            entradas.append(l)
    return entradas


def _url_normal(url: str) -> str:
    u = re.sub(r"^https?://(?:www\.)?", "", str(url or "").strip().lower())
    return u.split("#")[0].rstrip("/.,;:")


def _autor_y_titulo(entrada: str) -> Tuple[str, List[str]]:
    """El primer apellido o entidad, y las palabras con peso del título."""
    sin_url = _RE_URL_REF.sub(" ", re.sub(r"^\s*\[?\d+[\].)]\s*", "", entrada))
    cita = _RE_CITA_APA.search(sin_url)
    cabeza = sin_url[:cita.start()] if cita else sin_url[:60]
    resto = sin_url[cita.end():] if cita else sin_url[60:]
    autor = next((p for p in re.findall(r"[^\W\d_]{2,}", _sin_tildes(cabeza).lower()) if p not in _NO_SIGNIFICA), "")
    palabras = [p for p in re.findall(r"[^\W\d_]{4,}", _sin_tildes(resto).lower()) if p not in _NO_SIGNIFICA]
    return autor, palabras[:8]


def referencias_sin_fuente(textos: Iterable[str], abiertas: Iterable[str], corpus: str, summary: str = "",
                           dadas: str = "", comprobar_autores: bool = True,
                           paginas: Optional[Dict[str, str]] = None,
                           intentadas: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Referencias que no salen de lo buscado y abierto: `urls` no abiertas (la portada no vale por
    sus páginas) y `autores` no hallados. No cuenta lo marcado con
    MARCAS_DE_REFERENCIA_DECLARADA.
    """
    entradas: List[str] = []
    for t in textos:
        for e in entradas_de_referencias(t):
            if e not in entradas:
                entradas.append(e)
    vistas = [_url_normal(u) for u in abiertas] + [_url_normal(u) for u in _urls_de(dadas)]
    leido = " " + re.sub(r"[^a-z0-9]+", " ", _sin_tildes(f"{corpus or ''} {dadas or ''}").lower()) + " "
    declarado = _sin_tildes(" ".join(l for l in str(summary or "").splitlines()
                                     if any(m in l for m in MARCAS_DE_REFERENCIA_DECLARADA))).lower()
    urls, autores, titulos, sin_intentar = [], [], [], []
    # Sin lista de intentadas (`intentadas` es None) una declaración vale; con
    # ella, solo si el enlace se intentó.
    probadas = None if intentadas is None else {_url_normal(u) for u in intentadas}
    leidas = {_url_normal(u): " " + re.sub(r"[^a-z0-9]+", " ", _sin_tildes(t or "").lower()) + " "
              for u, t in (paginas or {}).items()}
    for e in entradas:
        enlaces = _urls_de(e)
        if enlaces:
            for u in enlaces:
                n = _url_normal(u)
                dicha = _sin_tildes(n).lower() in declarado
                if n not in vistas:
                    # Abrir otra página del mismo sitio no cuenta como abrir esta.
                    if not dicha:
                        urls.append(u)
                    elif probadas is not None and n not in probadas:
                        sin_intentar.append(u)  # Nunca se intentó abrirlo: no es un fallo de apertura.
                elif n in leidas and not dicha:
                    # Abrir la página no basta: el título citado tiene que aparecer en ella.
                    _, palabras = _autor_y_titulo(e)
                    vistas_en_ella = sum(1 for p in palabras if f" {p} " in leidas[n])
                    if palabras and vistas_en_ella * 2 < len(palabras):
                        titulos.append(e[:90])
            continue
        autor, palabras = _autor_y_titulo(e)
        if not comprobar_autores or not autor or autor in declarado:
            continue
        vistas_titulo = sum(1 for p in palabras if f" {p} " in leido)
        if f" {autor} " not in leido or (palabras and vistas_titulo * 2 < len(palabras)):
            autores.append(e[:90])
    return {"entradas": entradas, "urls": urls, "autores": autores, "titulos": titulos, "sin_intentar": sin_intentar}


def motivo_de_referencias(res: Dict[str, Any], busquedas: int = 0) -> str:
    """El texto de la puerta `referencias`, o "" si todo sale de algo que se buscó."""
    urls, autores, titulos = res.get("urls") or [], res.get("autores") or [], res.get("titulos") or []
    sin_intentar, cifras, fecha = res.get("sin_intentar") or [], res.get("cifras") or [], res.get("fecha") or ""
    if not (urls or autores or titulos or sin_intentar or cifras or fecha):
        return ""
    partes = []
    if urls:
        partes.append(f"{len(urls)} enlace(s) que no abriste: " + ", ".join(urls[:6]) + (" y más" if len(urls) > 6 else ""))
    if autores:
        partes.append(f"{len(autores)} referencia(s) cuyo autor y título no aparecen en lo que buscaste: "
                      + " | ".join(autores[:5]) + (" y más" if len(autores) > 5 else ""))
    if titulos:
        partes.append(f"{len(titulos)} referencia(s) cuyo título no está en la página que abriste: "
                      + " | ".join(titulos[:5]) + ". Cita lo que la página dice, no lo que recuerdas")
    if sin_intentar:
        partes.append(f"{len(sin_intentar)} que declaras sin verificar sin haber intentado abrirlas: "
                      + ", ".join(sin_intentar[:5]) + ". Intenta abrirlas con webfetch y di lo que pasó de verdad")
    if cifras:
        partes.append(f"{len(cifras)} cifra(s) que no están en nada de lo que leíste: " + ", ".join(cifras[:8])
                      + f". Búscalas o quítalas; si las calculaste de lo que leíste, «{MARCA_DATO_CALCULADO}: <dato>: cómo»; "
                        f"si no hay de dónde sacarlas y hacen falta, «{MARCA_DATO_SIN_FUENTE}: <dato>» en el summary")
    if fecha:
        partes.append(f"el documento dice «{fecha}» y esa no es la fecha de hoy")
    inicio = ("No hiciste ninguna búsqueda y lo que escribiste trae referencias. " if not busquedas else "")
    return (inicio + "Hay datos sin una fuente abierta en lo que escribiste: " + "; ".join(partes) + ". Búscalas "
            "con websearch, abre cada enlace con webfetch y cita solo lo que encuentres. Si una no se puede comprobar, "
            "cámbiala por otra o escribe en el summary «REFERENCIA SIN VERIFICAR: <referencia>: motivo»; si te la dio "
            "el usuario, «REFERENCIA DEL USUARIO: <referencia>».")


def evidencia_faltante(forma: FormaProyecto, estado: EstadoMision, summary: str = "") -> List[Tuple[str, str]]:
    """Lo que falta para llamar a `done`: lista de (puerta, motivo).

    Solo cuenta lo que exige la forma del proyecto: un script suelto no necesita auditoría.
    """
    faltan: List[Tuple[str, str]] = []
    if forma.servidor and not estado.servidor_ejecutado:
        faltan.append((
            "ejecucion",
            "hay un servidor en disco (" + ", ".join(forma.archivos_servidor[:3]) + ") y no lo arrancaste ni una vez. "
            "Lánzalo con execute_command(run_in_background=True) y comprueba con curl o inspect_web que responde.",
        ))
    if forma.tests and not estado.pruebas_ok:
        faltan.append((
            "pruebas",
            "el proyecto tiene una suite de pruebas y no la ejecutaste con éxito. Córrela (pytest, npm test, go test...) "
            "y deja el resultado en el resumen.",
        ))
    if forma.web and not estado.web_auditada_ok:
        _url = url_de_la_pagina(forma)
        faltan.append((
            "web",
            "hay una interfaz web y no la auditaste. " + (
                "Llama a inspect_web(url=\"" + _url + "\", click_sections=True) y corrige lo que reporte hasta "
                "que quede limpia. Esa es la ruta de tu página en este disco: cópiala tal cual. "
                if _url else
                "Llama a inspect_web(url=..., click_sections=True) y corrige lo que reporte hasta que quede "
                "limpia. Si el proyecto levanta servidor, arráncalo y pásale su http://localhost:<puerto>; si "
                "es una página ESTÁTICA en disco NO levantes ninguno: ábrela tal cual con "
                "inspect_web(url=\"file:///<ruta absoluta>/index.html\", click_sections=True). "
            ) + "Una captura no sustituye a esto: el PNG no ve la consola ni lo que se sale de la ventana.",
        ))
    # Puerta de lo pedido: va después de la auditoría.
    # Tiene su propio `try` para que su fallo no impida abrir las demás puertas.
    motivo_pedido = _puerta_del_pedido(forma, estado, summary)
    if motivo_pedido:
        faltan.append(("pedido", motivo_pedido))
    # Puerta de activos: avisa sin bloquear. Salta con estilos y cero imágenes (disco o
    # generadas); se cierra diciéndolo en el summary (sin tildes).
    resumen_bajo = (summary or "").lower().replace("á", "a").replace("í", "i")
    # Mínimo de imágenes según secciones: 1 si son menos de 7, 2 de 7 a 11, 3 desde 12.
    # Tope de 3: cada `generate_image` cuesta tiempo y dinero.
    activos_graficos = forma.imagenes + estado.imagenes_generadas
    if estado.secciones_web >= 12:
        minimo_imagenes = 3
    elif estado.secciones_web >= 7:
        minimo_imagenes = 2
    else:
        minimo_imagenes = 1
    # La puerta se abre con «sin imágenes» (solo si la página no lleva ninguna) o con «imágenes
    # suficientes». Se buscan en el resumen sin tildes.
    if (forma.web and forma.css and activos_graficos < minimo_imagenes
            and "sin imagenes" not in resumen_bajo
            and "imagenes suficientes" not in resumen_bajo):
        if activos_graficos:
            faltan.append((
                "imagenes",
                f"la página que auditaste tiene {estado.secciones_web} secciones y el proyecto solo "
                f"{activos_graficos} imagen(es): con una sola, casi todas se quedan sin nada propio que "
                f"mirar. Sube hasta {minimo_imagenes} con generate_image(prompt=..., "
                f"target=\"public/img/....png\"), repartidas por las secciones que lo pidan, y enlázalas "
                f"desde el HTML. Si de verdad no necesita más, escribe \"imágenes suficientes\" en el "
                f"summary con el motivo y esta puerta se abre.",
            ))
        else:
            faltan.append((
                "imagenes",
                "es una interfaz con estilos y no hay ni un activo gráfico real en disco: un `data:image/svg+xml` "
                "incrustado en el HTML o un degradado no son una imagen. Genera los que pida el encargo con "
                "generate_image(prompt=..., target=\"public/img/....png\") y enlázalos desde el HTML. Si esta página de "
                "verdad no lleva ninguna, escribe \"sin imágenes\" en el summary con el motivo y esta puerta se abre."
                + (f" Para una página de {estado.secciones_web} secciones como la que auditaste, {minimo_imagenes}."
                   if minimo_imagenes > 1 else ""),
            ))
    if forma.requiere_auditoria and not estado.auditoria_hecha:
        motivo = "servidor con " + ("base de datos" if forma.db else "") + (" y " if forma.db and forma.login else "") + ("login/sesiones" if forma.login else "")
        faltan.append((
            "auditoria",
            f"es un sistema expuesto o con datos ({motivo}) y no consta la auditoría de seguridad. Carga "
            f"skill(name=\"security_audit\"), aplica sus comprobaciones, corrige, y pon en el summary el bloque "
            f"'Auditoría de seguridad' con la marca de cada punto (CORREGIDO / SIN HALLAZGOS / NO AUDITADO).",
        ))
    if forma.requiere_revision_entrega and not estado.revision_hecha:
        faltan.append((
            "revision",
            "se va a entregar algo que otra persona va a abrir y no consta la revisión de "
            "entrega. Carga skill(name=\"security_web_audit\"), pásale la lista (lo pedido "
            "contra lo entregado, relleno, enlaces muertos, imágenes, datos inventados, "
            "rastros, idioma, móvil y navegador), corrige lo que salga, y pon en el summary "
            "el bloque 'Revisión de entrega' con la marca de cada punto "
            "(CORREGIDO / SIN HALLAZGOS / NO REVISADO).",
        ))
    # Puerta de documentos: revisa con sus fotos la última versión de cada Word
    # o presentación. No aplica si `documentos_sin_fotos`.
    sin_mirar = [] if getattr(estado, "documentos_sin_fotos", "") else documentos_sin_mirar(forma, estado)
    if sin_mirar:
        raiz = getattr(forma, "raiz", "") or ""
        nombres = [os.path.relpath(r, raiz).replace("\\", "/") if raiz else os.path.basename(r)
                   for r in sin_mirar]
        faltan.append((
            "documento",
            f"no has mirado cómo quedó {', '.join('`' + n + '`' for n in nombres[:3])}"
            + (f" y {len(nombres) - 3} más" if len(nombres) > 3 else "")
            + ". Pide sus fotos con comando(nombre=\"abrir_documento\", argumentos='{\"ruta\": \""
            + nombres[0] + "\"}'), míralas página por página (texto que se sale, tablas partidas, títulos "
            "solos al pie, páginas vacías, restos de la base), corrige lo que veas y vuelve a mirar.",
        ))
    if getattr(estado, "referencias_faltan", ""):
        faltan.append(("referencias", estado.referencias_faltan))
    # Un HTML que solo es fuente de un PDF no cuenta como web: quita las puertas web,
    # pedido, imágenes y revisión.
    if getattr(estado, "solo_html_de_pdf", False):
        faltan = [(p, m) for p, m in faltan if p not in ("web", "pedido", "imagenes", "revision")]
    return faltan


def resumen_declara_auditoria(summary: str) -> bool:
    bajo = (summary or "").lower()
    return "auditoría de seguridad" in bajo or "auditoria de seguridad" in bajo


def resumen_declara_revision(summary: str) -> bool:
    bajo = (summary or "").lower()
    return "revisión de entrega" in bajo or "revision de entrega" in bajo


# Brújula: recordatorio corto y estado de la misión

# Recordatorio de cada puerta de `done`: los motivos de `evidencia_faltante`
# son párrafos y engordarían cada reinyección. La de `web` lleva la ruta.
_VERIFICACION_CORTA: Dict[str, str] = {
    "ejecucion": "arrancar el servidor (run_in_background=True) y probarlo con curl",
    "pruebas": "correr la suite de pruebas",
    "imagenes": ("activos gráficos reales con generate_image (o \"sin imágenes\" / "
                 "\"imágenes suficientes\" en el summary, con el motivo)"),
    "auditoria": "auditoría de seguridad (skill security_audit) al final",
    "revision": ("revisión de entrega (skill security_web_audit): lo pedido contra lo "
                 "entregado, enlaces muertos, relleno, datos inventados y móvil"),
    "documento": "mirar las fotos de la última versión de cada documento (abrir_documento) y corregir lo que se vea",
    "referencias": "buscar con websearch y abrir con webfetch cada referencia del documento; ninguna de memoria",
    "pedido": ("que la página enseñe lo que pidió el encargo (o «FALTA <cosa>: motivo» en el summary)"),
}


def _verificaciones_pendientes(forma: FormaProyecto, estado: EstadoMision, fase: str) -> List[str]:
    """Lo que queda antes de `done`, en corto y en el orden de `evidencia_faltante`.

    Mirar el acabado con `take_web_screenshot` no es una puerta: va detrás de las de
    funcionamiento.
    """
    out: List[str] = []
    captura = forma.web and not estado.captura_tomada and fase in ("frontend", "diseno", "verificar")
    for puerta, _motivo in evidencia_faltante(forma, estado):
        if captura and puerta not in ("ejecucion", "pruebas", "web"):
            out.append("take_web_screenshot para mirar el acabado visual")
            captura = False
        if puerta == "web":
            _url = url_de_la_pagina(forma)
            out.append("inspect_web(url=\"" + _url + "\", click_sections=True) hasta que quede limpia"
                       if _url else
                       "inspect_web(url=..., click_sections=True) hasta que quede limpia "
                       "(sin servidor: url=\"file:///<ruta absoluta>/index.html\")")
        elif puerta == "pedido":
            out.append(_pendiente_del_pedido_corto(forma, estado))
        else:
            out.append(_VERIFICACION_CORTA.get(puerta, puerta))
    if captura:
        out.append("take_web_screenshot para mirar el acabado visual")
    return out


def brujula(forma: FormaProyecto, estado: EstadoMision,
            perfil: Optional[PerfilMision] = None, prompts_dir: str = "") -> Dict[str, Any]:
    """Estado completo de la misión: fase, habilidades que tocan y puertas.

    `perfil` es lo que pide el encargo. Sin él solo se propone
    la habilidad de la capa.
    """
    fase = fase_actual(forma, estado)
    plan = plan_de_skills(fase, estado, perfil, prompts_dir, forma=forma)
    sugeridas = plan["sugeridas"]
    return {
        "activa": True,
        "objetivo": (estado.objetivo or "")[:160],
        "workspace": estado.workspace or "",
        "fase": fase,
        "fase_label": _LABEL_FASE.get(fase, fase),
        "turno": estado.turno,
        "limite": estado.limite,
        "prorrogas": estado.prorrogas,
        "sin_progreso": estado.sin_progreso,
        "estancada": estado.estancada,
        "skills_cargadas": sorted(estado.skills_cargadas),
        "skills_sugeridas": sugeridas,
        "skill_sugerida": sugeridas[0][0] if sugeridas else None,
        "skills_sobrantes": plan["sobran"],
        "aviso_tope_skills": plan["tope"],
        "faceta": perfil.dominante if perfil is not None else None,
        "forma": forma.etiquetas,
        "puertas": puertas(forma, estado),
        "tareas": {
            "total": estado.tareas_total,
            "completadas": estado.tareas_completadas,
            "en_curso": estado.tarea_en_curso,
        },
        "verificaciones": _verificaciones_pendientes(forma, estado, fase),
        # Lo que pide el encargo y `done` buscará en la página.
        "pedido": _pedido_para_la_brujula(forma, estado),
        # Lo que solo se nombra («sección de…», o lo que menciona un arreglo).
        "pedido_nombrado": _pedido_para_la_brujula(forma, estado, fuerte=False),
        "ultimo_aviso": None,
    }


def render_brujula(b: Dict[str, Any], motivo: str = "", siguiente_paso: str = "") -> str:
    """El bloque que se inyecta al agente. Corto: cabe en una pantalla."""
    lineas = [f"🧭 BRÚJULA DE FASE (turno {b['turno']}/{b['limite']}): estás en **{b['fase_label'].upper()}**."]
    if motivo:
        lineas.append(f"Motivo: {motivo}")
    if b.get("forma"):
        lineas.append("Forma del proyecto en disco: " + ", ".join(b["forma"]) + ".")
    cargadas = b.get("skills_cargadas") or []
    if cargadas:
        lineas.append("Habilidades cargadas: " + ", ".join(cargadas) + ".")
    else:
        lineas.append("No tienes ninguna habilidad cargada.")
    for skill_id, motivo in (b.get("skills_sugeridas") or []):
        lineas.append(
            f"Te sirve `{skill_id}`, porque {motivo}. Cárgala con "
            f"skill(name=\"{skill_id}\") antes de seguir escribiendo en esta capa."
        )
    if b.get("aviso_tope_skills"):
        lineas.append(b["aviso_tope_skills"])
    if b.get("skills_sobrantes"):
        lista = ", ".join(b["skills_sobrantes"])
        lineas.append(
            f"Ya no necesitas: {lista}. Suéltala con "
            f"skill(name=\"{b['skills_sobrantes'][0]}\", action=\"unload\") para que deje de aplicarse. "
            f"Si más adelante vuelves a esa capa, la cargas otra vez."
        )
    # Lo pedido, mientras se construye. Las secciones se fijan al escribir el primer HTML:
    # si `done` descubre que falta una, hay que rehacer.
    pedido = b.get("pedido") or []
    if pedido and b.get("fase") in ("entender", "planificar", "frontend", "diseno"):
        lineas.append("Lo que pide el encargo y `done` buscará en la página: " + ", ".join(pedido[:8])
                      + (f" y {len(pedido) - 8} más" if len(pedido) > 8 else "")
                      + ". Cada cosa tiene que VERSE (texto o elemento en pantalla), no solo estar en un fichero.")
    nombrado = b.get("pedido_nombrado") or []
    if nombrado and b.get("fase") in ("entender", "planificar", "frontend", "diseno"):
        lineas.append("El encargo además nombra: " + ", ".join(nombrado[:6])
                      + (f" y {len(nombrado) - 6} más" if len(nombrado) > 6 else "")
                      + ". `done` no lo exige: tú decides si es una sección que hay que hacer o algo que ya está.")
    verif = b.get("verificaciones") or []
    if verif:
        lineas.append("Verificación pendiente antes de `done`: " + "; ".join(verif) + ".")
    t = b.get("tareas") or {}
    if t.get("total"):
        en_curso = f" En curso: {t['en_curso']}." if t.get("en_curso") else ""
        lineas.append(f"Tareas: {t.get('completadas', 0)}/{t['total']} completadas.{en_curso}")
    if b.get("estancada") or (b.get("sin_progreso") or 0) >= 4:
        lineas.append(
            f"⚠️ Llevas {b.get('sin_progreso')} turnos sin progreso medible (ningún archivo nuevo, ningún comando en "
            f"verde, ninguna tarea cerrada, ninguna página auditada)."
        )
        if siguiente_paso:
            lineas.append(f"Próximo paso concreto: {siguiente_paso}")
        lineas.append("Hazlo en este mismo turno, o declara el bloqueo con `question` o `done`.")
    return "\n".join(lineas)


def siguiente_paso(b: Dict[str, Any], tarea_pendiente: str = "", plan: str = "") -> str:
    """Un paso concreto para salir de un estancamiento, derivado del estado."""
    if tarea_pendiente:
        return tarea_pendiente
    verif = b.get("verificaciones") or []
    if verif:
        return verif[0]
    if plan:
        for linea in plan.splitlines():
            l = linea.strip()
            if re.match(r"^(\d+[.)]|[-*•])\s+", l) and len(l) > 8:
                return l[:200]
    fase = b.get("fase")
    if fase == "entregar":
        # Una página o un documento construido se abre en el navegador del usuario
        # antes de dar la entrega por hecha. Debe ser el fichero que se creó.
        return ("si construiste una pagina o un documento QUE EXISTE, abresela primero al usuario "
                "en su navegador (un solo comando: Start-Process en Windows, xdg-open en Linux) "
                "-- abre el fichero que hiciste, no uno inventado: un Start-Process de un "
                "index.html que nunca creaste es un error y nada mas -- y luego llama a "
                "done con el resumen de lo construido y como se arranca")
    if fase == "ejecutar":
        return "arranca el servidor en segundo plano y comprueba que responde"
    return "escribe el siguiente archivo de la capa actual con write_file"


def listar_skills_disponibles(prompts_dir: str) -> Set[str]:
    skills_dir = os.path.join(prompts_dir, "skills")
    try:
        return {f[:-3] for f in os.listdir(skills_dir) if f.endswith(".md")}
    except Exception:
        return set()


def es_comando_servidor(cmd: str) -> bool:
    return bool(cmd) and bool(_PATRON_COMANDO_SERVIDOR.search(cmd))


def es_comando_pruebas(cmd: str) -> bool:
    return bool(cmd) and bool(_PATRON_COMANDO_PRUEBAS.search(cmd))
