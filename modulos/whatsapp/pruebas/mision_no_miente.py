# -*- coding: utf-8 -*-
"""Pruebas de que una misión fallida no se cuenta como éxito. No toca la red."""
from __future__ import annotations

import ast
import inspect
import os
import re
import shutil
import sys
import tempfile
import textwrap

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from os_agent.orchestrator import OSDeveloperOrchestrator as Orq   # noqa: E402

bien = 0
mal = 0


def comprobar(nombre: str, condicion: bool, detalle: str = "") -> None:
    global bien, mal
    if condicion:
        bien += 1
        print(f"  [OK ] {nombre}" + (f" -> {detalle}" if detalle else ""))
    else:
        mal += 1
        print(f"  [MAL] {nombre}")
        if detalle:
            print(f"        -> {detalle}")


def _con_workspace(html: str, ficheros: list):
    """Crea un workspace en disco y devuelve el orquestador apuntando a él."""
    carpeta = tempfile.mkdtemp(prefix="atlas_banco_")
    with open(os.path.join(carpeta, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    for rel in ficheros:
        destino = os.path.join(carpeta, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        open(destino, "w", encoding="utf-8").close()
    orq = Orq.__new__(Orq)  # Sin llamar a `__init__`.
    orq.workspace_dir = carpeta
    # `_es_raiz_comun` evita tomar la raíz del proyecto por un entregable.
    orq.project_root = tempfile.mkdtemp(prefix="atlas_banco_raiz_")
    return orq, carpeta


# Entregable.

print("=" * 68)
print("  UNA MISION QUE FRACASA NO SE CUENTA COMO UN EXITO")
print("=" * 68)
print("\n[1] SE MIRA EL DISCO: ¿ESTA LO QUE EL HTML PIDE?")

_HTML_REAL = """<!doctype html><html><head>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Ubuntu">
<link rel="stylesheet" href="css/base.css">
<link rel="stylesheet" href="css/modules.css">
</head><body>
<a href="#/inicio">Inicio</a>
<script src="js/data.js"></script>
<script src="js/core.js"></script>
<script src="js/modules/dashboard.js"></script>
<script src="js/modules/route.js"></script>
<script src="js/modules/glossary.js"></script>
<script src="js/modules/simulator.js"></script>
<script src="js/app.js"></script>
</body></html>"""

_LOS_QUE_SI_SE_ESCRIBIERON = [
    "css/base.css", "css/modules.css", "js/data.js", "js/core.js",
    "js/modules/dashboard.js", "js/modules/route.js",
    "js/modules/glossary.js", "js/modules/simulator.js",
]

orq, tmp = _con_workspace(_HTML_REAL, _LOS_QUE_SI_SE_ESCRIBIERON)
try:
    faltan = orq._entregable_roto()
    comprobar("se caza el fichero que falta (el caso real de esa noche)",
              len(faltan) == 1 and "js/app.js" in faltan[0],
              faltan[0] if faltan else "no detecto nada")
    comprobar("y NO se queja de fuentes ni CDN ni anclas",
              not any(("fonts.googleapis" in p or "#/" in p) for p in faltan),
              "solo mira rutas locales")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

orq, tmp = _con_workspace(_HTML_REAL, _LOS_QUE_SI_SE_ESCRIBIERON + ["js/app.js"])
try:
    comprobar("con todos los ficheros puestos, no se queja de nada",
              orq._entregable_roto() == [], "lista vacia")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# Rutas con `./`, con query y con ancla: son el mismo fichero.
orq, tmp = _con_workspace(
    '<script src="./js/app.js?v=3"></script><link href="css/a.css#x">',
    ["js/app.js", "css/a.css"])
try:
    comprobar("`./`, `?v=3` y `#ancla` no confunden a la comprobacion",
              orq._entregable_roto() == [], "lista vacia")
finally:
    shutil.rmtree(tmp, ignore_errors=True)


# Veredicto.

print("\n[2] EL VEREDICTO VA PRIMERO Y NO ADMITE LECTURAS")

fracaso, texto = Orq.veredicto_de_mision(
    "❌ La tarea falló o se agotaron los turnos sin alcanzar validación exitosa.", [])
comprobar("un fallo declarado se marca como fallo", fracaso, texto.splitlines()[0])
comprobar("y lo PRIMERO que se lee es que no se completo",
          texto.lstrip().startswith("⛔"), repr(texto[:34]))
comprobar("con la instruccion de no decir que esta lista",
          "NO digas que está lista" in texto, "esta la prohibicion")

fracaso, texto = Orq.veredicto_de_mision(
    "Tarea del sistema completada: montar el prototipo.",
    ["`index.html` carga `js/app.js` y ese fichero no existe"])
comprobar("un entregable roto MANDA sobre un resumen optimista", fracaso,
          "aunque el resumen diga 'completada'")
comprobar("y se dice QUE esta roto, no solo que fallo",
          "js/app.js" in texto, "el fichero aparece en el veredicto")

fracaso, texto = Orq.veredicto_de_mision(
    "✅ Tarea finalizada: prototipo montado y verificado.", [])
comprobar("pero un exito SIGUE siendo un exito", not fracaso, texto)
comprobar("y no se le mete miedo al que lo lee",
          "⛔" not in texto and "NO digas" not in texto, repr(texto))


# Se busca en el árbol de sintaxis, no con grep: las palabras salen también en los comentarios.

print("\n[3] LA VISTA PREVIA NO SE ABRE SI NO HAY ENTREGABLE")

_fuente = textwrap.dedent(inspect.getsource(Orq._finalize_os_mission))
_arbol = ast.parse(_fuente)

# La vista previa se abre con `_abrir_para_el_usuario` del orquestador, no con `startfile` directo.
_abre = [n for n in ast.walk(_arbol)
         if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
         and n.func.attr in ("startfile", "_abrir_para_el_usuario")]
comprobar("sigue habiendo una apertura de la vista previa", bool(_abre),
          f"{len(_abre)} llamada(s) que abren")


def _guardado_por_fracaso(arbol, nodo) -> bool:
    """Si el nodo está bajo un `if` sobre `fracaso`."""
    for n in ast.walk(arbol):
        if not isinstance(n, ast.If):
            continue
        nombres = {x.id for x in ast.walk(n.test) if isinstance(x, ast.Name)}
        if "fracaso" not in nombres:
            continue
        if any(h is nodo for h in ast.walk(n)):
            return True
    return False


comprobar("y esta dentro de un `if` que mira si la mision fracaso",
          all(_guardado_por_fracaso(_arbol, n) for n in _abre),
          "no se abre una pagina rota")

print("\n[4] `done` CON LA WEB ROTA ESTA BLOQUEADO")

_ejec = textwrap.dedent(inspect.getsource(Orq._execute_single_tool))
comprobar("el guardian del entregable corre al llamar a `done`",
          "_entregable_roto()" in _ejec,
          "se comprueba antes de dejar declarar exito")
comprobar("y bloquea, con las mismas palabras que los otros guardianes",
          "ENTREGABLE WEB INCOMPLETO" in _ejec and "prohibido" in _ejec,
          "mismo trato que sintaxis y compilacion")

print("\n[5] TRES RESPUESTAS MALAS NO TIRAN LA MISION")

_bucle = textwrap.dedent(inspect.getsource(Orq.run_os_developer_mode))
comprobar("el tope de respuestas ilegibles subio de 3 a 4",
          "_parse_fallos >= 4" in _bucle, "queda un intento mas")
comprobar("y el ultimo aviso es DISTINTO de los anteriores",
          "_parse_fallos == 3" in _bucle and "PARA." in _bucle,
          "se le pide una sola llamada, o `done`")
comprobar("y se le ensena la puerta de salida (`done`)",
          "llama a\n                            \"`done`" in _bucle
          or "`done`" in _bucle,
          "si estaba explicando, es que habia terminado")

print("\n[6] ABRIR UNA PAGINA QUE NO SE ABRIO NO ES ABRIRLA")

# El criterio de fallo coincide con el de `conversational_loop.py`: si `navigate()` cambia sus
# salidas de fallo sin marcarlas, la prueba se pone roja.

_f_nav = os.path.join(RAIZ, "browser", "commands", "navigation.py")
_f_conv = os.path.join(RAIZ, "core", "conversational_loop.py")
_src_nav = open(_f_nav, encoding="utf-8").read()
_src_conv = open(_f_conv, encoding="utf-8").read()

_cuerpo_nav = _src_nav[_src_nav.index("async def navigate("):
                       _src_nav.index("async def enfocar_pestana(")]

def _criterio_de_open_url(src):
    """Criterio de fallo de `open_url`, leído del fuente; None si no encuentra la línea.
    Admite la forma de una línea y la de varias entre paréntesis.
    """
    i = src.find("_fallo_nav =")
    if i < 0:
        return None
    expr = src[i + len("_fallo_nav ="):].lstrip()
    if expr.startswith("("):
        prof = 0
        for n, c in enumerate(expr):
            prof += (c == "(") - (c == ")")
            if prof == 0:
                expr = expr[:n + 1]
                break
        else:
            return None
    else:
        expr = expr.split("\n", 1)[0]
    try:
        cuerpo = eval("lambda resultado_nav, _texto_nav: ("      # noqa: S307
                      + " ".join(expr.split()) + ")")
    except SyntaxError:
        return None
    return lambda texto: cuerpo(texto, texto.lstrip())


_criterio = _criterio_de_open_url(_src_conv)

comprobar("el criterio de fallo de `open_url` se puede leer y ejecutar",
          _criterio is not None,
          "sale de `_fallo_nav`, en core/conversational_loop.py")

if _criterio is None:                      # sin criterio no hay nada que medir
    _criterio = lambda _texto: True        # noqa: E731

# Retornos literales de `navigate()`. Solo el de éxito dice «completada»; los demás son fallos.
_URL = "https://www.google.com/maps/dir/9.29,-75.38/9.30,-75.39/?hl=es"
_salidas = []
for _m in re.finditer(r"^\s*return (f?\"[^\"]*\")", _cuerpo_nav, re.M):
    _txt = re.sub(r"\{[^{}]*\}", _URL, _m.group(1).lstrip("f")[1:-1])
    _salidas.append(_txt)

_exitos = [s for s in _salidas if "completada" in s]
_fallos = [s for s in _salidas if "completada" not in s]

comprobar("se encontraron las salidas de `navigate()`",
          len(_exitos) == 1 and len(_fallos) >= 5,
          f"{len(_exitos)} de exito y {len(_fallos)} de fallo")

_colados = [s for s in _fallos if not _criterio(s.lstrip())]
comprobar("ningun fallo de `navigate()` se cuela como pagina abierta",
          not _colados,
          "se cuelan: " + " | ".join(s[:44] for s in _colados) if _colados
          else f"{len(_fallos)} salidas de fallo, todas detectadas")

comprobar("y el unico exito de verdad SIGUE contando como exito",
          all(not _criterio(s.lstrip()) for s in _exitos),
          "gritar 'fallo' en cada pagina se deja de leer, que es el punto 3")

comprobar("el ERR_FILE_NOT_FOUND del 18/09 se cuenta como fallo",
          _criterio(" Error critico navegando a "
                    "file:////home/admin/atlas/atlas_cache/ruta.html: "
                    "net::ERR_FILE_NOT_FOUND"),
          "es el caso que hizo falta para descubrir esto")

comprobar("y una URL que lleve 'completada.' dentro no convierte un error en exito",
          _criterio(" Error critico navegando a "
                    "https://ejemplo.com/tarea-completada.html: net::ERR_ABORTED"),
          "por eso la marca va anclada a la comilla de cierre de la URL")

comprobar("abrir OTRA direccion distinta de la pedida tambien es un fallo",
          _criterio("\u26a0\ufe0f ATENCION: La URL que introdujiste es invalida.\n\n"
                    "Navegacion a 'https://www.google.com' completada. lista"),
          "se pidio una pagina concreta, no el buscador")

# Un `[/subdirs]` suelto hace que Rich lance MarkupError: la prueba pinta la salida real con ese
# texto.

import io as _io           # noqa: E402
import asyncio as _asyncio  # noqa: E402
import os_agent.orchestrator as _om   # noqa: E402  (console/escape/Panel/constantes)

_VENENO = "[/subdirs]"   # una etiqueta de cierre suelta: lo que envenena a Rich

_console_orig = _om.console
_om.console = _om.Console(file=_io.StringIO())
try:
    print("\n[7] UN '[/subdirs]' EN LA SALIDA NO TUMBA EL PINTADO")

    def _pinta_sin_reventar(tc_name, tc_args, salida) -> bool:
        o = Orq.__new__(Orq)
        o.workspace_dir = tempfile.mkdtemp(prefix="atlas_banco_pinta_")
        try:
            o._print_tool_outcome(tc_name, tc_args, salida)
            return True
        except Exception:
            return False
        finally:
            shutil.rmtree(o.workspace_dir, ignore_errors=True)

    comprobar("execute_command con un stdout que trae '[/subdirs]' no revienta al pintar",
              _pinta_sin_reventar("execute_command", {"command": "pnputil /?"},
                                  "Uso de pnputil: opciones " + _VENENO + " y mas texto"),
              "es la salida real de `pnputil /?`")

    comprobar("un desenlace de error con '[/subdirs]' tampoco revienta al pintar",
              _pinta_sin_reventar("execute_command", {"command": "pnputil /?"},
                                  "[ERROR] pnputil no encontrado: opciones " + _VENENO),
              "la rama de desenlace no verde")

    # Si `pintar_sin_tumbar` recibe un renderable que Rich no puede pintar, cae a texto plano
    # en vez de propagar la excepción.
    _pst = getattr(Orq, "pintar_sin_tumbar", None)
    comprobar("existe el ayudante pintar_sin_tumbar", _pst is not None,
              "pinta y, si falla, cae a texto plano")
    if _pst is not None:
        _o = Orq.__new__(Orq)
        _cayo_bien = True
        try:
            _o.pintar_sin_tumbar(_om.Panel("contenido con " + _VENENO + " dentro"),
                                 "texto plano de reserva")
        except Exception:
            _cayo_bien = False
        comprobar("pintar_sin_tumbar no propaga el MarkupError, cae a texto plano",
                  _cayo_bien, "el trabajo ya hecho sigue")

    print("\n[8] EL EXCEPT DE LA MISION NO VUELVE A LANZAR CON '[/subdirs]'")

    # El except que pinta el error crítico debe usar `escape()`: con `{e}` sin escapar,
    # `[/subdirs]` vuelve a lanzar.
    _src_bucle = textwrap.dedent(inspect.getsource(Orq.run_os_developer_mode))
    _m_print = re.search(
        r'console\.print\(f"\[bold red\]❌ Error crítico en '
        r'run_os_developer_mode:[^"]*"\)', _src_bucle)
    comprobar("se encuentra la linea que pinta el error critico", _m_print is not None,
              "en el except de run_os_developer_mode")
    if _m_print is not None:
        _linea = _m_print.group(0)
        _ns = {"console": _om.console, "escape": _om.escape,
               "e": Exception("boom " + _VENENO + " boom")}
        _no_relanza = True
        try:
            exec(_linea, _ns)   # noqa: S102  (es la linea real del fichero)
        except Exception:
            _no_relanza = False
        comprobar("el except pinta el error con '[/subdirs]' sin volver a lanzar",
                  _no_relanza, "por eso {e} va con escape()")

    print("\n[9] PREGUNTAR / PEDIR PERMISO CON '[/x]' NO REVIENTA")

    class _ColaFalsa:
        def assume(self, turno, texto):
            return "[ASSUMED]"

    def _corre(corutina) -> bool:
        try:
            _asyncio.run(corutina)
            return True
        except Exception:
            return False

    _oq = Orq.__new__(Orq)
    _oq.headless = True
    _oq._current_turn = 1
    _oq.review_queue = _ColaFalsa()
    _oq.controller = None
    comprobar("ask_question (desatendido) con '[/x]' en el texto no revienta",
              _corre(_oq.ask_question("Donde lo dejo? " + _VENENO)),
              "el texto del modelo va escapado a la consola")

    _op = Orq.__new__(Orq)
    _op.headless = True
    _op.controller = None
    comprobar("ask_user_permission (desatendido) con '[/x]' en la accion no revienta",
              _corre(_op.ask_user_permission("ejecutar setup.exe " + _VENENO)),
              "action_desc va escapado a la consola")

    print("\n[10] UN 124 EN UN INSTALADOR NO ES EXITO NI SE APUNTA")

    # Exige que `es_comando_instalador` exista y acierte en cada caso.
    # Si falta, todos los casos quedan en MAL.
    _es_inst = getattr(_om, "es_comando_instalador", None)
    comprobar("existe es_comando_instalador", _es_inst is not None,
              "distingue instalar de arrancar un servidor")

    comprobar("msiexec/qn, NSIS /S, Inno, InstallShield y winget se ven como instalador",
              _es_inst is not None and all(_es_inst(c) for c in [
                  "msiexec /i app.msi /qn /norestart /l*v app.log",
                  "MyApp.exe /S",
                  "installer.exe /VERYSILENT /NORESTART",
                  'setup.exe /s /v"/qn"',
                  "winget install --id Foo -e --silent --accept-package-agreements",
                  ".\\vc_redist.x64.exe /install /quiet /norestart",
              ]),
              "los modos silenciosos de la guia")

    # dism, Add-WindowsDriver, Add-AppxPackage y `upgrade` también son instalación.
    # Un 124 en ellos no es éxito.
    comprobar("dism/Add-Driver, Add-WindowsDriver, Add-AppxPackage y winget/choco upgrade tambien",
              _es_inst is not None and all(_es_inst(c) for c in [
                  "dism /online /Add-Driver /Driver:C:\\drv\\net.inf /quiet",
                  "dism /online /Add-Package /PackagePath:C:\\pkg.cab",
                  "Add-WindowsDriver -Online -Driver C:\\drv\\net.inf",
                  "Add-AppxPackage -Path C:\\app.msix",
                  "winget upgrade --id Foo -e --silent",
                  "choco upgrade googlechrome -y",
              ]),
              "instaladores por comando que faltaban")
    comprobar("y consultar o nombrar el fichero NO es instalar",
              _es_inst is not None and not any(_es_inst(c) for c in [
                  "dism /online /Get-Drivers",
                  "Get-FileHash app.msi",
                  "Select-String -Path setup.exe -Pattern Nullsoft",
                  "echo dism /add-driver",
              ]),
              "nada de falsos positivos")

    comprobar("nombrar el fichero NO es instalarlo (Get-FileHash / Select-String)",
              _es_inst is not None and not any(_es_inst(c) for c in [
                  "Get-FileHash app.msi",
                  "Select-String -Path setup.exe -Pattern foo",
              ]),
              "el fichero va anclado a posicion de orden")

    comprobar("`pip install ... && python juego.py` es ambiguo, NO instalacion pura",
              _es_inst is not None and not _es_inst("pip install foo && python juego.py"),
              "detras se lanza un programa que puede quedarse vivo")

    _ver = getattr(Orq, "_veredicto_timeout_124", None)
    comprobar("existe _veredicto_timeout_124", _ver is not None,
              "que es un 124 para la validacion")
    if _ver is not None:
        _r_inst = Orq._veredicto_timeout_124("execute_command",
                                             "msiexec /i app.msi /qn /norestart")
        comprobar("un instalador cortado por 124 NO se valida como exito",
                  _r_inst.get("exito") is False, "no se cuenta como hecho")
        _r_srv = Orq._veredicto_timeout_124("execute_command", "python app.py")
        comprobar("un servidor con 124 sigue con AVISO_TIMEOUT",
                  _r_srv.get("exito") is True and _r_srv.get("detalles") == _om.AVISO_TIMEOUT,
                  "el caso de juegos/servidores no cambia")

    # Un instalador que sale con 124 no cuenta como comando hecho; un servidor con 124 sí, porque
    # ha arrancado.
    class _AnclaFalsa:
        def __init__(self):
            self.comandos = []

        def record_command(self, c):
            self.comandos.append(c)

    class _BudgetFalso:
        def record_progress(self, s):
            pass

    def _apunta(cmd, codigo):
        o = Orq.__new__(Orq)
        o.mission_anchor = _AnclaFalsa()
        o.turn_budget = _BudgetFalso()
        o.manifiesto = None
        o._current_turn = 1
        o._hechos_desde_ancla = 0
        o._last_command_exit = codigo
        o._record_mission_fact("execute_command", {"command": cmd},
                               "Stderr:\n(timeout 124)", False)
        return o.mission_anchor.comandos

    comprobar("un instalador con 124 no se apunta en el ancla",
              _apunta("msiexec /i app.msi /qn /norestart", _om.CODIGO_TIMEOUT) == [],
              "repetirlo con mas plazo, no darlo por hecho")

    comprobar("un servidor con 124 SI se apunta (arranco, es progreso)",
              _apunta("python app.py", _om.CODIGO_TIMEOUT) == ["python app.py"],
              "no cambia para servidores/juegos")

    print("\n[11] EL TEXTO DEL MODELO CON '[/subdirs]' NO TUMBA LA MISION")

    # Los paneles que pintan texto crudo del modelo deben usar `escape()`
    # y `self.pintar_sin_tumbar`. Un `[/subdirs]` en ese texto tumbaría la misión.
    _fuente_bucle = inspect.getsource(Orq.run_os_developer_mode)
    for _titulo in ("Texto sin herramienta", "Llamadas mal formadas", "Proveedor caído"):
        _m = re.search(r"(self\.pintar_sin_tumbar|console\.print)\(\s*Panel\(\s*([^,]+),\s*title=\"[^\"]*"
                       + re.escape(_titulo), _fuente_bucle)
        _ok = _m is not None and _m.group(1) == "self.pintar_sin_tumbar" and _m.group(2).startswith("escape(")
        comprobar(f"el panel «{_titulo}» va escapado y sin tumbar",
                  _ok, "un [/x] del modelo no puede matar la mision aqui")
finally:
    _om.console = _console_orig


print("\n" + "=" * 68)
print(f"  {bien} bien / {bien + mal}")
print("=" * 68)
raise SystemExit(1 if mal else 0)
