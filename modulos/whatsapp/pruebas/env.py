# -*- coding: utf-8 -*-
"""Contrato de lectura del `.env`: ningún `.py` debe leerlo mal.

`os.getenv` devuelve vacío sin `load_dotenv()` previo; sin ruta, este busca en los padres.
"""
import ast
import importlib
import io
import os
import sqlite3
import sys
import tempfile
import tokenize

# La raíz se deduce de la ubicación de este fichero, sin rutas fijas de un ordenador.
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, RAIZ)

# Carpetas que no se analizan: copias de seguridad, dependencias, árboles de trabajo
# y cuadernos de prueba.
FUERA = ("_respaldo", "node_modules", ".claude", "__pycache__", ".git",
         "workspace", "scratch")


def fuentes():
    """Todos los `.py` de Atlas.

    El filtro usa la ruta relativa a `RAIZ`: con la absoluta, una carpeta excluida por nombre
    podaría todo el recorrido.
    """
    for base, dirs, ficheros in os.walk(RAIZ):
        dentro = os.path.relpath(base, RAIZ).split(os.sep)
        if any(x in FUERA for x in dentro) or any(
                p.startswith("_respaldo") for p in dentro):
            dirs[:] = []
            continue
        for f in ficheros:
            if f.endswith(".py") and f != os.path.basename(__file__):
                yield os.path.join(base, f)


def relativo(p):
    return os.path.relpath(p, RAIZ).replace(os.sep, "/")


def comoSeLlama(nodo):
    """El nombre de lo que se esta llamando: `load_dotenv` u `os.path.isfile`."""
    if isinstance(nodo, ast.Name):
        return nodo.id
    if isinstance(nodo, ast.Attribute):
        return nodo.attr
    return ""


def llamadas():
    """Cada llamada de cada fichero, por árbol de `ast`: una búsqueda de texto confunde una llamada
    con una frase que la menciona.
    """
    for f in fuentes():
        texto = io.open(f, encoding="utf-8", errors="replace").read()
        try:
            arbol = ast.parse(texto)
        except SyntaxError:
            continue
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Call):
                yield f, nodo


pruebas = []

# Nadie llama a `load_dotenv()` sin indicar el fichero.
pelados = []
for f, c in llamadas():
    if comoSeLlama(c.func) == "load_dotenv" and not c.args and not c.keywords:
        pelados.append(relativo(f) + ":" + str(c.lineno))
pruebas.append(("nadie carga 'el .env que encuentre'",
                not pelados,
                "ninguno" if not pelados else " · ".join(pelados)))

# Un `.env` suelto es relativo al directorio de lanzamiento. Se perdonan `os.path.join(raiz,
# ".env")`, `raiz / ".env"` y las listas de extensiones.
def perdonablesDe(arbol, f):
    fuera = set()
    for nodo in ast.walk(arbol):
        candidatos = []
        if isinstance(nodo, ast.Call) and comoSeLlama(nodo.func) == "join":
            candidatos = list(nodo.args)
        elif (isinstance(nodo, ast.Call)
              and comoSeLlama(nodo.func) in ("endswith", "startswith")):
            candidatos = [n for a in nodo.args for n in ast.walk(a)]
        elif isinstance(nodo, ast.BinOp) and isinstance(nodo.op, ast.Div):
            candidatos = [nodo.left, nodo.right]
        for a in candidatos:
            if isinstance(a, ast.Constant) and a.value == ".env":
                fuera.add((f, a.lineno, a.col_offset))
    # En una tupla `(origen, destino)` de PyInstaller, `".env"` como destino es un nombre dentro
    # del ejecutable: solo se perdona en esa posición.
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Tuple) or len(nodo.elts) < 2:
            continue
        for a in nodo.elts[1:]:
            if isinstance(a, ast.Constant) and a.value == ".env":
                fuera.add((f, a.lineno, a.col_offset))
    # En `_ARCHIVOS_PROHIBIDOS_SUBIDA` el `".env"` no es ruta y se perdona solo con `x in LISTA`;
    # si se indexa, recorre o pasa a `open`, se marca.
    candidatos = {}
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Assign):
            continue
        valor = nodo.value
        if not isinstance(valor, (ast.Tuple, ast.List, ast.Set)):
            continue
        if not all(isinstance(e, ast.Constant) and isinstance(e.value, str)
                   for e in valor.elts):
            continue
        sitios = [(f, e.lineno, e.col_offset) for e in valor.elts
                  if e.value == ".env"]
        if not sitios:
            continue
        for destino in nodo.targets:
            if isinstance(destino, ast.Name):
                candidatos.setdefault(destino.id, []).extend(sitios)
    if candidatos:
        comparados = set()
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Compare):
                continue
            for op, otro in zip(nodo.ops, nodo.comparators):
                if isinstance(op, (ast.In, ast.NotIn)) and isinstance(otro, ast.Name):
                    comparados.add(id(otro))
        descartados = set()
        for nodo in ast.walk(arbol):
            if (isinstance(nodo, ast.Name) and isinstance(nodo.ctx, ast.Load)
                    and nodo.id in candidatos and id(nodo) not in comparados):
                descartados.add(nodo.id)
        for nombre, sitios in candidatos.items():
            if nombre not in descartados:
                fuera.update(sitios)
    return fuera


sueltos = []
for f in fuentes():
    texto = io.open(f, encoding="utf-8", errors="replace").read()
    try:
        arbol = ast.parse(texto)
    except SyntaxError:
        continue
    perdonados = perdonablesDe(arbol, f)
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Constant) and nodo.value == ".env":
            if (f, nodo.lineno, nodo.col_offset) not in perdonados:
                sueltos.append(relativo(f) + ":" + str(nodo.lineno))
pruebas.append(("ningun .env suelto, relativo al cwd",
                not sueltos,
                "ninguno" if not sueltos else " · ".join(sueltos)))

# Ningún `.py` debe contener una ruta de usuario de Windows.
# Las cadenas buscadas se arman con `chr()` para no escribir la ruta en el propio fichero.
agujas = ("C:" + chr(92) + "Users", "C:/Users")


def codigoDe(f):
    """Devuelve `(linea, trozo)` del fichero sin los comentarios `#`.

    Solo se quitan comentarios: las cadenas, docstrings incluidos, viajan dentro del ejecutable.
    Sin tokenizar, usa el texto crudo.
    """
    texto = io.open(f, encoding="utf-8", errors="replace").read()
    try:
        return [(t.start[0], t.string)
                for t in tokenize.generate_tokens(io.StringIO(texto).readline)
                if t.type != tokenize.COMMENT]
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return list(enumerate(texto.splitlines(), 1))


conRuta = []
for f in fuentes():
    for linea, trozo in codigoDe(f):
        if any(a in trozo for a in agujas):
            conRuta.append(relativo(f) + ":" + str(linea))
pruebas.append(("ningun .py lleva la ruta de un ordenador dentro",
                not conRuta, "ninguno" if not conRuta else " · ".join(conRuta)))

# Comportamiento
import core.paths as _paths                              # noqa: E402
from modulos.whatsapp import rutas                       # noqa: E402

env_de_verdad = _paths.env_path

# `leer_del_env` lee el fichero cuando el entorno está vacío.
d = tempfile.mkdtemp()
falso = os.path.join(d, ".env")
io.open(falso, "w", encoding="utf-8", newline="\n").write(
    "# el .env de mentira\nATLAS_WHATSAPP_URL=http://192.168.1.77:9999\n")
_paths.env_path = lambda: falso
os.environ.pop("ATLAS_WHATSAPP_URL", None)
leido = rutas.leer_del_env("ATLAS_WHATSAPP_URL")
pruebas.append(("lee el fichero aunque el entorno este vacio",
                leido == "http://192.168.1.77:9999", leido or "(vacio)"))

# El entorno manda sobre el fichero cuando tiene valor.
os.environ["ATLAS_WHATSAPP_URL"] = "http://10.0.0.5:8790"
leido2 = rutas.leer_del_env("ATLAS_WHATSAPP_URL")
pruebas.append(("el entorno manda si tiene valor",
                leido2 == "http://10.0.0.5:8790", leido2 or "(vacio)"))
os.environ.pop("ATLAS_WHATSAPP_URL", None)

# Importar el módulo no sobrescribe una URL ya definida en el `.env`.
guardado = io.open(falso, encoding="utf-8").read()
from modulos.whatsapp import motor_llamadas               # noqa: E402
importlib.reload(motor_llamadas)
tras = io.open(falso, encoding="utf-8").read()
pruebas.append(("importar el modulo no pisa la URL del .env",
                tras == guardado and "192.168.1.77:9999" in tras,
                "intacta" if tras == guardado else "LA PISO"))
pruebas.append(("y se queda con la del fichero, no la de por defecto",
                motor_llamadas.URL_DEL_MOTOR == "http://192.168.1.77:9999",
                motor_llamadas.URL_DEL_MOTOR))

# `guardar_en_env` conserva comentarios y no duplica.
d2 = tempfile.mkdtemp()
falso2 = os.path.join(d2, ".env")
io.open(falso2, "w", encoding="utf-8", newline="\n").write(
    "# arriba\nnvidia=nv-abc\n\n# la voz\nVOZ_ATLAS=clave\n")
_paths.env_path = lambda: falso2
rutas.guardar_en_env("ATLAS_WHATSAPP_URL", "http://127.0.0.1:8790")
rutas.guardar_en_env("ATLAS_WHATSAPP_URL", "http://127.0.0.1:8791")
t2 = io.open(falso2, encoding="utf-8").read()
pruebas.append(("guardar dos veces no duplica la clave",
                t2.count("ATLAS_WHATSAPP_URL=") == 1
                and "8791" in t2 and "8790" not in t2,
                str(t2.count("ATLAS_WHATSAPP_URL=")) + " vez/veces"))
pruebas.append(("y no se lleva por delante los comentarios",
                all(x in t2 for x in ("# arriba", "nvidia=nv-abc", "# la voz",
                                      "VOZ_ATLAS=clave")),
                "intactos"))
_paths.env_path = env_de_verdad
os.environ.pop("ATLAS_WHATSAPP_URL", None)

# "Hay sesión" se consulta en la tabla, no por el tamaño del fichero.
d3 = tempfile.mkdtemp()
bd = os.path.join(d3, "meow.db")
con = sqlite3.connect(bd)
con.execute("CREATE TABLE whatsmeow_device (jid TEXT)")
# Relleno: sin dispositivos, un fichero con datos no cuenta como sesión.
con.execute("CREATE TABLE relleno (x TEXT)")
con.executemany("INSERT INTO relleno VALUES (?)", [("x" * 500,)] * 300)
con.commit()
con.close()
motor_llamadas.DIR_DATOS = d3
vacia = motor_llamadas.hay_sesion_guardada()
pruebas.append((".db con tablas pero SIN dispositivo = no hay sesion",
                vacia is False,
                str(os.path.getsize(bd)) + " bytes, 0 filas -> " + str(vacia)))

con = sqlite3.connect(bd)
con.execute("INSERT INTO whatsmeow_device VALUES ('573000000000:1@s.whatsapp.net')")
con.commit()
con.close()
llena = motor_llamadas.hay_sesion_guardada()
pruebas.append(("con un dispositivo dentro, si hay sesion",
                llena is True, str(llena)))

# Las rutas van por `core/paths.py`, nunca con `os.getcwd()`: dependen de dónde se lance Atlas.
# Solo ese módulo lee `OBSIDIAN_VAULT_PATH`.
from core.paths import app_root, datos_dir, dato, vault_dir  # noqa: E402

# Cambia de directorio: sin eso, una ruta con `os.getcwd()` no se detectaría. La primera llamada va
# antes, por la migración.
datos_dir()
_cwd_de_antes = os.getcwd()
try:
    os.chdir(tempfile.mkdtemp())
    _datos_desde_fuera = datos_dir()
finally:
    os.chdir(_cwd_de_antes)
dentro_de_la_raiz = (os.path.commonpath([_datos_desde_fuera, app_root()])
                     == app_root())
pruebas.append(("`datos/` cuelga de la raiz de Atlas, no del directorio actual",
                dentro_de_la_raiz, _datos_desde_fuera))

_estado = {}
for _mod, _attr, _que in (("core.permissions", "_PERMISSIONS_PATH", "los permisos"),
                          ("core.location", "_CACHE_PATH", "la ubicacion")):
    _estado[_que] = getattr(importlib.import_module(_mod), _attr)
_fuera = {q: r for q, r in _estado.items()
          if os.path.dirname(r) != datos_dir()}
pruebas.append(("los ficheros de estado se escriben todos en `datos/`",
                not _fuera,
                "; ".join(_fuera.values()) if _fuera else " · ".join(
                    os.path.basename(r) for r in _estado.values())))


def _rutas_armadas_con_el_directorio_actual():
    """Busca rutas armadas como `os.path.join(os.getcwd(), "algo.json")`.

    Analiza el árbol de sintaxis, no el texto: los comentarios también citan las palabras clave.
    """
    malos = []
    for f in fuentes():
        try:
            arbol = ast.parse(io.open(f, encoding="utf-8", errors="ignore").read())
        except SyntaxError:
            continue
        for n in ast.walk(arbol):
            if not (isinstance(n, ast.Call) and comoSeLlama(n.func) == "join"):
                continue
            usa_cwd = any(isinstance(a, ast.Call) and comoSeLlama(a.func) == "getcwd"
                          for a in n.args)
            guarda = [a.value for a in n.args
                      if isinstance(a, ast.Constant) and isinstance(a.value, str)
                      and a.value.endswith((".json", ".db"))]
            if usa_cwd and guarda:
                malos.append(relativo(f) + ":" + str(n.lineno) + " -> " + guarda[0])
    return malos


_cwd = _rutas_armadas_con_el_directorio_actual()
pruebas.append(("nadie guarda estado en `os.getcwd()`", not _cwd,
                "; ".join(_cwd) if _cwd else "todo pasa por core/paths"))


def _quien_lee_la_variable_de_la_boveda():
    """Solo `core/paths.py` puede leer `OBSIDIAN_VAULT_PATH`.

    Cada lector nuevo sería otro resolutor: dos resolutores que no coinciden escriben en una
    carpeta y leen de otra.
    """
    lectores = []
    for f in fuentes():
        if relativo(f) == "core/paths.py":
            continue
        try:
            arbol = ast.parse(io.open(f, encoding="utf-8", errors="ignore").read())
        except SyntaxError:
            continue
        if any(isinstance(n, ast.Constant) and n.value == "OBSIDIAN_VAULT_PATH"
               for n in ast.walk(arbol)):
            lectores.append(relativo(f))
    return lectores


_lectores = _quien_lee_la_variable_de_la_boveda()
pruebas.append(("solo `core/paths.py` resuelve donde esta la boveda",
                not _lectores,
                ", ".join(_lectores) if _lectores else "un unico resolutor"))

# Por defecto, `vault_dir()` devuelve una carpeta local; `OBSIDIAN_VAULT_PATH` la cambia.
_antes = os.environ.pop("OBSIDIAN_VAULT_PATH", None)
_defecto = vault_dir()
os.environ["OBSIDIAN_VAULT_PATH"] = os.path.join(tempfile.mkdtemp(), "otra")
_movida = vault_dir()
if _antes is None:
    os.environ.pop("OBSIDIAN_VAULT_PATH", None)
else:
    os.environ["OBSIDIAN_VAULT_PATH"] = _antes
pruebas.append(("sin configurar, la memoria es local (al lado del .exe)",
                _defecto == os.path.join(app_root(), "obsidian_vault"), _defecto))
pruebas.append(("y `OBSIDIAN_VAULT_PATH` de verdad se la lleva a otro sitio",
                _movida != _defecto and _movida.endswith("otra"), _movida))

print("=" * 66)
mal = 0
for que, ok, det in pruebas:
    mal += (not ok)
    print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + det)
print("=" * 66)
print("  " + str(len(pruebas) - mal) + "/" + str(len(pruebas)) + " bien")
raise SystemExit(1 if mal else 0)
