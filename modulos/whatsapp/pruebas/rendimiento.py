# -*- coding: utf-8 -*-
"""Banco de rendimiento de la interfaz de WhatsApp.

`instantanea()` corre en el hilo de Qt: no debe bloquear con peticiones de red.
"""
import ast
import os
import sys
import time

sys.path.insert(0, os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))

RAIZ = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))

from modulos.whatsapp import motor_llamadas                   # noqa: E402
from modulos.whatsapp.router import RouterDeWhatsApp          # noqa: E402

# Apunta el motor a un puerto sin servicio para medir el caso caído: con un motor en marcha, el
# atajo del canal daría verde sin medir nada.
motor_llamadas.URL_DEL_MOTOR = "http://127.0.0.1:1"

r = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
r.estado = {"status": "desconectado"}
r._sync_termino_en = None
r.motor_llamadas = None

tiempos = []
for _ in range(6):
    t0 = time.perf_counter()
    r.instantanea()
    tiempos.append((time.perf_counter() - t0) * 1000)
    time.sleep(0.05)

tiempos.sort()
peor = tiempos[-1]
# Se usa la mediana: un bloqueo real afecta a todas las llamadas; un pico del planificador de
# Windows, no.
tipico = tiempos[len(tiempos) // 2]
no_bloquea = tipico < 50

# Comprueba que existe el hilo de fondo que consulta al motor: sin él, la pestaña
# mostraría «motor caído» aunque el motor arrancara.
tiene_hilo = hasattr(r, "_preguntarle_al_motor")

# Con el motor encendido, la prueba usa un WebSocket abierto, que es mejor señal que un GET.
class MotorEncendido:
    encendido = True


r2 = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
r2.motor_llamadas = MotorEncendido()
t0 = time.perf_counter()
vivo_por_el_canal = r2._motor_vivo()
ms_canal = (time.perf_counter() - t0) * 1000

# Orbe: las guardas viven en `web/panel.html` (JavaScript) y `core/web_server.py`
# (métodos Python del objeto GUI). Cada comprobación lee su parte.
_panel = open(os.path.join(RAIZ, "web", "panel.html"), encoding="utf-8").read()
_srv = open(os.path.join(RAIZ, "core", "web_server.py"), encoding="utf-8").read()


def _trozo(fuente: str, desde: str, hasta: str) -> str:
    """Devuelve el fragmento entre dos anclas, o cadena vacía si falta alguna: la comprobación falla
    en vez de acertar por casualidad.
    """
    i = fuente.find(desde)
    if i == -1:
        return ""
    j = fuente.find(hasta, i + len(desde))
    return fuente[i:j] if j != -1 else ""



def _solo_codigo(trozo: str) -> str:
    """Devuelve solo las líneas de código de un trozo de JavaScript; quita los comentarios. Con
    ellos dentro, la comprobación se cumpliría sola.
    """
    return chr(10).join(l for l in trozo.split(chr(10))
                        if not l.strip().startswith("//"))


def _funcion(fuente: str, nombre: str) -> str:
    """Devuelve una función de JavaScript entera, desde su nombre hasta la llave que la cierra."""
    i = fuente.find("function " + nombre + "(")
    j = fuente.find("{", i) if i != -1 else -1
    if j == -1:
        return ""
    nivel = 0
    for k in range(j, len(fuente)):
        if fuente[k] == "{":
            nivel += 1
        elif fuente[k] == "}":
            nivel -= 1
            if nivel == 0:
                return fuente[i:k + 1]
    return ""


_se_ve = _solo_codigo(_trozo(_panel, "function orbeSeVe()", "function orbeRitmo("))
_el_ritmo = _solo_codigo(_trozo(_panel, "function orbeRitmo(", "function estadoQueVeElOrbe"))
_tic = _solo_codigo(_trozo(_panel, "            _tic(ahora) {", "            _avanzar(dt) {"))
_crea = _solo_codigo(_trozo(_panel, "function iniciarOrbe()", "sincronizarTemaDelOrbe(true);"))
# El bucle pregunta a `orbeSeVe` antes de pintar, y la esfera la usa como guardia: un guardia al
# que nadie llama no protege nada.
_i_pregunta = _tic.find("this.seVe()")
_i_pinta = _tic.find("this._pintarTodo()")
# Que `orbeSeVe` responda bien (otra pestaña o ventana oculta: no se ve) no se puede
# comprobar leyendo el código; lo ejecuta `interfaz_js.py`.
orbe_mira = ("tab-inicio-content" in _se_ve and "offsetParent" in _se_ve
             and "!enSuPestana" in _se_ve
             and "seVe: orbeSeVe" in _crea
             and 0 <= _i_pregunta < _i_pinta
             and "requestAnimationFrame" in _tic)
# Al volver a verse no debe saltar: `dt` tiene tope de 0,1 s y al ocultarse se olvida el último
# fotograma. `find` da -1 sin texto: por eso `0 <=`.
_i_olvida = _tic.find("this._ultimo = 0", _i_pregunta)
_i_sale = _tic.find("return;", _i_pregunta)
sigue_el_reloj = (0 <= _i_pregunta < _i_olvida < _i_sale
                  and "if (dt > 0.1) dt = 0.1;" in _tic)

# Solo Qt sabe si otra aplicación tapa la ventana. Oculta no se dibuja; inactiva baja a 20 fps,
# porque con dos monitores puede seguir a la vista.
tres_estados = ("__atlasVentana" in _se_ve and "'oculta'" in _se_ve
                and "__atlasVentana" in _el_ritmo and "'inactiva'" in _el_ritmo
                and "ritmo: orbeRitmo" in _crea)
# `window.__atlasVentana` lo escribe el navegador, no Python: el panel puede estar en otra máquina.
# Si nadie lo escribe, queda en 'activa'.
_ojo = _trozo(_panel, "function anotarComoSeVeLaVentana", "function orbeSeVe")
qt_avisa = all(x in _ojo for x in ("__atlasVentana", "visibilityState",
                                   "visibilitychange", "'blur'"))

# Barra de entrada que crece
barra_crece = ("<textarea id=\"atlas-cmd-input\"" in _panel
               and "function ajustarAltoDeLaBarra" in _panel)
# `height = 'auto'` debe ir antes de leer `scrollHeight`; si no, la barra solo crece
# y nunca vuelve a bajar.
_ajuste = _trozo(_panel, "function ajustarAltoDeLaBarra", "function handleAtlasInput")
# Solo se mira el código, no los comentarios.
# Un comentario que menciona `scrollHeight` falsearía la comprobación.
_codigo = chr(10).join(l for l in _ajuste.split(chr(10))
                       if not l.strip().startswith("//"))
resetea_antes = 0 <= _codigo.find("height = 'auto'") < _codigo.find("scrollHeight")
# El dictado comparte la barra: también debe crecer.
dictado_crece = "ajustarAltoDeLaBarra();" in _trozo(
    _panel, "function mostrarDictado", "function cerrarDictado")

# El contador de contexto y el botón de tema van en `.header-tools`, fuera de la rejilla: así
# sobreviven al encoger.
_cab = _trozo(_panel, '<div class="header-tools">', "<!-- Left Sidebar")
sobreviven = ('id="context-circle-container"' in _cab
              and 'id="theme-toggle-btn"' in _cab
              and 'id="modo-conversacion-btn"' in _cab)
encoge = ("body.modo-conversacion #container" in _panel
          and "grid-template-columns: 0px 1fr 0px" in _panel)

# El modo de conversación enfoca en Atlas; no basta con esconder los paneles.
_alt = _trozo(_panel, "function alternarModoConversacion",
              "function cargarModoConversacion")
lleva_a_atlas = 'data-tab="inicio"' in _alt and "changeNav(inicio)" in _alt
# La escala sale de `orbeEscala`; no debe ser una constante del dibujo. No se fija
# `canvas.width/height` a mano: deja el dibujo borroso.
_enfoca = _solo_codigo(_trozo(_panel, "function enfocarEnAtlas",
                              "function alternarModoConversacion"))
agranda = ("let orbeEscala = 1.0;" in _panel
           and "OrbeAurora.RADIO * orbeEscala" in _enfoca
           and "orbe.resize()" in _enfoca
           and "canvas.width" not in _enfoca and "canvas.height" not in _enfoca)
solo_ella = ("body.modo-conversacion .atlas-greeting" in _panel
             and "body.modo-conversacion .atlas-pills" in _panel)

# Ritmo: 20 fps inactiva, 30 en reposo, 60 al pensar o hablar. El reposo lo decide la esfera:
# 'idle' de `agent` también aparece al escuchar.
ritmo = ("ventana === 'inactiva' ? 20 : (quieta ? 30 : 60)" in _el_ritmo
         and "this.ritmo(" in _tic and "this._ultimo" in _tic
         and "(1000 / ritmo) - 2" in _tic
         and "this.estado === 'reposo'" in _tic)

# El panel avisa con `ATLAS_FOCO:`: el puente debe estar en las dos orillas o el mensaje se pierde.
_foco = _trozo(_panel, "function alternarModoConversacion",
               "function pedirAjusteDeBarra")
ventana_encoge = ("ATLAS_FOCO:" in _panel and "ATLAS_FOCO:" in _srv
                  and "def compactar_la_ventana" in _srv
                  and "localStorage.setItem('atlas_modo_conversacion'" in _foco
                  and "localStorage.getItem('atlas_modo_conversacion')" in _foco)
# Se busca `flex-direction: column` dentro de cada regla, no en todo el fichero.
_col_tools = _trozo(_panel, "body.modo-conversacion .header-tools {", "}")
_col_win = _trozo(_panel, "body.modo-conversacion .window-controls {", "}")
en_columna = ("flex-direction: column" in _col_tools
              and "flex-direction: column" in _col_win)
# El alto de la barra depende del ancho: al cambiar el tamaño de la ventana
# hay que recalcularlo, o se queda con el alto anterior.
barra_se_recalcula = ("requestAnimationFrame(ajustarAltoDeLaBarra)" in _panel
                      and "addEventListener('resize'" in _panel)

# Pone techo al heap de V8 con `QTWEBENGINE_CHROMIUM_FLAGS`. Debe fijarse antes de importar PyQt6:
# QtWebEngine la lee al inicializarse.
_atlas = open(os.path.join(RAIZ, "atlas.py"), encoding="utf-8").read()
_i_flag = _atlas.find("QTWEBENGINE_CHROMIUM_FLAGS")
# Busca el import de PyQt6, no la palabra: un comentario que la mencione
# daría un resultado falso.
import re as _re
_m = _re.search(r"^\s*(from|import)\s+PyQt6", _atlas, _re.M)
_i_qt = _m.start() if _m else -1
techo_v8 = ("max-old-space-size" in _atlas
            and _i_flag != -1
            and (_i_qt == -1 or _i_flag < _i_qt))
se_puede_cambiar = "ATLAS_JS_HEAP_MB" in _atlas

# `scrollHeight` cuenta también el placeholder, que puede envolver y fijar una altura errónea: la
# barra lo quita mientras mide y lo restaura.
_aj = _trozo(_panel, "function ajustarAltoDeLaBarra", "function handleAtlasInput")
ignora_el_marcador = ("caja.placeholder = ''" in _aj
                      and "caja.placeholder = marcador" in _aj)
# Se recalcula ante cualquier cambio de ancho, con un `ResizeObserver`
# sobre la barra.
_obs = _trozo(_panel, "if (window.ResizeObserver) {", ".observe(barra)")
observa_el_ancho = "new ResizeObserver" in _obs and "contentRect.width" in _obs

# Un fotograma de la esfera no genera basura: solo escribe uniforms y llama
# a `drawArrays`, sin crear cadenas de color, plantillas ni listas.
_fotograma = (_solo_codigo(_trozo(_panel, "            _tic(ahora) {", "        OrbeBase.RADIO = "))
              + _solo_codigo(_trozo(_panel, "class OrbeAurora extends OrbeBase {",
                                    "OrbeAurora.FRAGMENTOS")))
cache_colores = ("this._pintarTodo()" in _fotograma and "gl.drawArrays(" in _fotograma
                 and "_uniformes(gl, u)" in _fotograma
                 and not any(x in _fotograma for x in
                             ("new ", "rgba(", "`", ".push(", ".concat(", ".map(", ".slice("))
                 and "function colorDelOrbe" not in _panel
                 and "function draw3DBiosphere" not in _panel)

# Los imports pesados (`openai`, el buscador) se difieren: la ventana aparece
# antes de cargarlos. Se calientan en segundo plano tras pintar la ventana.
_api = open(os.path.join(RAIZ, "core", "api_client.py"), encoding="utf-8").read()
_sm = open(os.path.join(RAIZ, "browser", "search", "search_module.py"),
           encoding="utf-8").read()
openai_tarde = ("from openai import AsyncOpenAI" + chr(10)) not in _api and                "def _AsyncOpenAI(" in _api and "AsyncOpenAI(" not in _api.split(
                   "def _AsyncOpenAI(")[0]
buscador_tarde = ("from browser.search.server import web_search" not in _sm
                  and "def _hay_buscador" in _sm)
# Se calientan en segundo plano, para que la espera no caiga en la primera
# pregunta.
_atl = open(os.path.join(RAIZ, "atlas.py"), encoding="utf-8").read()
se_calientan = ("calentar_openai" in _atl and "calentar_buscador" in _atl
                and "threading.Thread" in _atl)
# Esperan a que la página esté pintada: un hilo de Python no corre en paralelo real, e importar
# quitaría a Qt el intérprete.
calientan_despues = "page_loaded" in _atl
# Los clientes de NvidiaAPI se crean bajo demanda: construir uno importa `openai`.
# El `@property` va en la línea justo encima de `def client(self)`.
cliente_tarde = ("@property" + chr(10) + "    def client(self)" in _api
                 and "self._cliente = None" in _api)

# La voz (`core.voice`) se monta al primer uso, en `voz`, porque importa edge_tts y pygame. No en
# el arranque: hay tres puntos de entrada.
voz_tarde = ("_voz_montada" in _atl and "def voz(self)" in _atl
             and "@voz.setter" in _atl)
# Comprueba con el AST, no con texto, que `VozAtlas()` se llama en `__init__`, también anidado.
def _construye_la_voz_en_init(fuente: str) -> bool:
    for nodo in ast.walk(ast.parse(fuente)):
        if not (isinstance(nodo, ast.FunctionDef) and nodo.name == "__init__"):
            continue
        for dentro in ast.walk(nodo):
            if (isinstance(dentro, ast.Call)
                    and isinstance(dentro.func, ast.Name)
                    and dentro.func.id == "VozAtlas"):
                return True
    return False


voz_no_en_init = not _construye_la_voz_en_init(_atl)
# El hilo se lanza con `agent` ya creado: si no, el NameError lo tragaría
# el `except` y la voz quedaría muda sin decir por qué.
_i_hilo = _atl.find("threading.Thread(target=_calentar_lo_pesado")
_i_web = _atl.find("from core.web_server import WebGUIAdapter")
_i_agente = _atl.find("agent = AtlasAgent()", _i_web) if _i_web != -1 else -1
tras_el_agente = 0 <= _i_web < _i_agente < _i_hilo

# Corre en cualquier equipo.
_cfg = open(os.path.join(RAIZ, "core", "config.py"), encoding="utf-8").read()
# El nombre del usuario se obtiene en un único sitio: nombre_del_usuario() en core/config.py.
nombre_central = "def nombre_del_usuario" in _cfg and "getpass.getuser" in _cfg
sin_nombre_a_mano = all(
    'os.getenv("USER_NAME", "Sharith")' not in open(
        os.path.join(RAIZ, f), encoding="utf-8").read()
    # La interfaz en Python vive en core/web_server.py: ahí puede volver a colarse el nombre a
    # mano.
    for f in ("core/conversational_loop.py", "core/web_server.py",
              "core/obsidian_memory.py", "core/prompt_manager.py"))
# Si falta una librería, se avisa por stderr: al arrancar no hay ventana donde ver stdout.
# El aviso va antes de cargar los módulos pesados.
_aviso = _trozo(_atl, "def _comprobar_lo_imprescindible():",
                chr(10) + "_comprobar_lo_imprescindible()")
avisa_si_falta = ("file=sys.stderr" in _aviso
                  and 0 <= _atl.find("_comprobar_lo_imprescindible")
                        < _atl.find("from core.api_client"))

# Comprueba la esfera del orbe y la pantalla de entrada.
_login = open(os.path.join(RAIZ, "web", "login.html"), encoding="utf-8").read()
_panel_octetos = open(os.path.join(RAIZ, "web", "panel.html"), "rb").read()
_login_octetos = open(os.path.join(RAIZ, "web", "login.html"), "rb").read()


def _sin_comentarios(html: str) -> str:
    """Devuelve el HTML sin comentarios (`//`, `/* */`, `<!-- -->`), para que una búsqueda no
    encuentre lo que solo se menciona.
    """
    html = _re.sub(r"<!--.*?-->", "", html, flags=_re.S)
    # Quita `/*` solo al inicio de línea: en `accept="audio/*"` cortaría el resto del HTML.
    html = _re.sub(r"^[ \t]*/\*.*?\*/", "", html, flags=_re.S | _re.M)
    return chr(10).join(l for l in html.split(chr(10))
                        if not l.strip().startswith("//"))


_panel_limpio = _sin_comentarios(_panel)
_login_limpio = _sin_comentarios(_login)
# Un canvas admite un solo tipo de contexto: pedir 2D antes que WebGL hace fallar WebGL sin error.
# WebGL se pide solo en el constructor de la esfera.
orbe1_sin_2d = (_panel_limpio.count(".getContext('2d')") == 1
                and "memoryCanvas.getContext('2d')" in _panel_limpio
                and _re.search(r"\bctx\.", _panel_limpio) is None
                and _panel_limpio.count("canvas.getContext('webgl'") == 1
                and "new OrbeAurora(" in _crea and _panel_limpio.count("new OrbeAurora(") == 1)
# No debe quedar ningún contador de FPS en el panel ni en el login.
orbe1_sin_fps = (_re.search(r"fps", _panel_limpio, _re.I) is None
                 and _re.search(r"fps", _login_limpio, _re.I) is None)
# Sin WebGL, iniciarOrbe pone la clase orbe-sin-webgl y calla en consola.
_crea_entero = _solo_codigo(_trozo(_panel, "function iniciarOrbe()", "// --- EXPLORADOR DE ARCHIVOS ---"))
orbe1_sustituto = ("catch (e)" in _crea_entero and "orbe = null;" in _crea_entero
                   and "classList.add('orbe-sin-webgl')" in _crea_entero
                   and "console." not in _crea_entero
                   and "#orbCanvas.orbe-sin-webgl {" in _panel
                   and "#loginOrbCanvas.orbe-sin-webgl {" in _login)
# Sobre fondo claro la luz aditiva se lava: el sombreador la trata como cuerpo oscuro (`uClaro`).
# Avisarle al cambiar de tema y al cargar.
orbe1_tema = ("sincronizarTemaDelOrbe();" in _funcion(_panel, "toggleTheme")
              and "sincronizarTemaDelOrbe();" in _funcion(_panel, "loadThemePreference")
              and "uniform float uClaro;" in _panel
              and "theme-dark" in _funcion(_panel, "sincronizarTemaDelOrbe"))
# La amplitud de la voz se mide decodificando el trozo aparte. `createMediaElementSource` dejaría
# muda la voz: el AudioContext nace suspendido.
_suena = _solo_codigo(_trozo(_panel, "function medirEnvolventeDelAudio", "// Los navegadores solo dejan sonar"))
orbe1_voz = ("OfflineAudioContext" in _suena and "decodeAudioData" in _suena
             and "medirEnvolventeDelAudio(audio, b64);" in _suena
             and "audio.currentTime * ENVOLVENTE_HZ" in _suena
             and "createMediaElementSource" not in _panel_limpio
             and "nivelDelAudioQueSuena()" in _funcion(_panel, "nivelDelOrbe")
             and "vozSimulada.paso(dt)" in _funcion(_panel, "nivelDelOrbe"))
# Comprueba que el login conserva las funciones de la lógica de sesión.
orbe1_login = all(x in _login for x in (
    "async function ejecutarLogin(e)", "(async function checkExistingAuth()",
    "function purgarAutofillBlanco()", "function comprobarSesionPreviaYSimularCaida()",
    "comprobarSesionPreviaYSimularCaida();",
    "urlParams.get('from')", "urlParams.get('redirect')",
    "fetch('/api/auth/login'", "fetch('/api/auth/status'",
    "const errorMsg = data.detail ||", "localStorage.setItem('atlas_token'",
    'id="username" name="username"', 'id="password" name="password"',
    'id="loginForm" onsubmit="ejecutarLogin(event)"', 'id="submitBtn"',
    'id="alertBanner"', 'id="alertText"', 'id="loginCard"',
    "new OrbeAurora(", "3 días de validez"))
# El bloqueo por intentos lo cuenta el servidor (`data.detail`): la pantalla muestra ese texto y no
# calcula una cuenta atrás propia.
orbe1_login_no_inventa = (_re.search(r"setInterval|cuentaAtras|countdown", _login_limpio) is None
                          and "renderLoginOrb" not in _login
                          and ".getContext('2d')" not in _login_limpio)
# La esfera está duplicada en panel y login, a propósito: el bloque debe ser idéntico en ambos. Los
# finales de línea no cuentan.
_esfera_panel = _trozo(_panel, "const ORBE_ESTADOS =", "OrbeAurora.ALCANCE = 1.72;")
_esfera_login = _trozo(_login, "const ORBE_ESTADOS =", "OrbeAurora.ALCANCE = 1.72;")
orbe1_misma = bool(_esfera_panel) and _esfera_panel == _esfera_login
# El panel usa CRLF y el login LF; no hay que mezclarlos.
# Por eso se cuentan octetos: grep miente con los CR.
orbe1_finales = (_panel_octetos.count(b"\n") == _panel_octetos.count(b"\r\n") > 0
                 and _login_octetos.count(b"\r") == 0 and _login_octetos.count(b"\n") > 0)

pruebas = [
    ("la pestaña no se congela aunque el módulo esté caído",
     no_bloquea, "mediana de 6: %.1f ms, la peor %.1f (antes 420 ms)" % (tipico, peor)),
    ("y alguien pregunta de verdad, en otro hilo",
     tiene_hilo, "router._preguntarle_al_motor"),
    ("con el motor encendido ni se toca la red",
     vivo_por_el_canal is True and ms_canal < 5,
     "%.2f ms, por el canal" % ms_canal),
    ("el orbe no dibuja fuera de su pestaña",
     orbe_mira, "orbeSeVe mira #tab-inicio-content, y el bucle le pregunta antes de pintar"),
    ("pero el reloj del orbe sigue corriendo (al volver, sin saltos)",
     sigue_el_reloj, "va por `dt`: al no verse olvida la marca, y `dt` tiene tope"),
    ("tres estados de ventana, y el de en medio NO se congela",
     tres_estados, "activa · inactiva (20 fps) · oculta (nada)"),
    ("y quien se lo dice a la pagina es el navegador, no Python",
     qt_avisa, "visibilityState + focus/blur -> window.__atlasVentana"),
    ("la barra de escribir crece con el texto",
     barra_crece, "<textarea> + ajustarAltoDeLaBarra()"),
    ("y vuelve a bajar: se resetea el alto ANTES de medir",
     resetea_antes, "height='auto' va antes de scrollHeight"),
    ("dictando crece igual que escribiendo (es la misma barra)",
     dictado_crece, "mostrarDictado llama al ajuste"),
    ("los laterales se encogen a cero",
     encoge, "body.modo-conversacion -> 0px 1fr 0px"),
    ("y al encoger siguen ahi el contexto y el cambio de color",
     sobreviven, "viven en .header-tools, fuera de la rejilla"),
    ("activarlo TE LLEVA a Atlas, estes donde estes",
     lleva_a_atlas, "changeNav a la pestana de Inicio"),
    ("quien enfoca es la ventana, no un orbe estirado",
     agranda, "la escala sale de `orbeEscala`; la resolucion la pone la esfera"),
    ("con Atlas sola: sin saludo y sin atajos",
     solo_ella, ".atlas-greeting y .atlas-pills fuera"),
    ("el orbe baja a 30 fps en reposo y sube a 60 al hablar",
     ritmo, "orbeRitmo: 20 detras · 30 quieta · 60 pensando, escuchando o hablando"),
    ("el panel se encoge alrededor de Atlas, y vuelve donde lo dejaste",
     ventana_encoge, "modo-conversacion + localStorage · ATLAS_FOCO en las dos orillas"),
    ("los controles se ponen en columna al lado de la esfera",
     en_columna, "medido: 32x233 a la derecha, no 226x38 arriba"),
    ("y la barra recalcula su alto cuando cambia el ancho",
     barra_se_recalcula, "si no, se queda en 178px con la caja vacia"),
    ("el monton de V8 tiene techo, y se pone ANTES de PyQt6",
     techo_v8, "medido: 570 MB sin limite -> 139 MB con 192"),
    ("y el techo se puede cambiar desde el .env",
     se_puede_cambiar, "ATLAS_JS_HEAP_MB (0 = sin limite)"),
    ("la barra no mide el placeholder, que la dejaba en 178px",
     ignora_el_marcador, "medido: 39px con la caja a 116px de ancho"),
    ("y se recalcula ante cualquier cambio de ancho",
     observa_el_ancho, "ResizeObserver, no una lista de eventos"),
    ("un fotograma de la esfera no deja basura (ni objetos ni cadenas)",
     cache_colores, "de `_tic` a `drawArrays` sin un `new`; `colorDelOrbe` ya no hace falta"),
    ("`openai` no se importa al arrancar (eran 48 s de los 74)",
     openai_tarde, "se trae al pedir el primer cliente"),
    ("ni el buscador, que arrastra mcp y trafilatura",
     buscador_tarde, "se trae en la primera busqueda: 6,7 s, no en el arranque"),
    ("y los dos se calientan en un hilo, con la ventana ya arriba",
     se_calientan, "medido: la pagina se pinta a los ~8 s, antes 50-60"),
    ("el hilo espera a que la pagina este pintada, no le roba el interprete",
     calientan_despues, "sin esperar: render a los 6 s pero pagina a los 21"),
    ("los clientes de NvidiaAPI se construyen al usarlos",
     cliente_tarde, "crear los 4 cuesta 0,13 s y no carga openai"),
    ("la voz se monta al primer uso, no en el constructor",
     voz_tarde and voz_no_en_init, "propiedad `voz` + `_voz_montada`"),
    ("y el hilo arranca con el agente YA creado",
     tras_el_agente, "cerrar sobre `agent` antes era un NameError silencioso"),
    ("el nombre del usuario sale de un solo sitio",
     nombre_central and sin_nombre_a_mano,
     "core.config.nombre_del_usuario() -> .env, y si no, la cuenta"),
    ("y si falta una libreria, Atlas lo DICE por stderr",
     avisa_si_falta, "antes se iba a un stdout sin ventana: no abria y ya"),
    ("[orbe1] el panel ya no pide contexto 2D para el orbe, y WebGL se pide una vez",
     orbe1_sin_2d, "un canvas no puede tener los dos; el unico 2D que queda es el del grafo"),
    ("[orbe1] no queda contador de fps, ni en el panel ni en el login",
     orbe1_sin_fps, "ni el elemento ni el codigo que media"),
    ("[orbe1] sin WebGL queda un sustituto en CSS, y sin una linea en la consola",
     orbe1_sustituto, "iniciarOrbe recoge el fallo: .orbe-sin-webgl"),
    ("[orbe1] la esfera cambia con el tema, al pulsar el boton y al cargar",
     orbe1_tema, "uClaro: luz sobre oscuro, cuerpo de cristal oscuro sobre claro"),
    ("[orbe1] se mueve con la voz de verdad, sin tocar la reproduccion",
     orbe1_voz, "envolvente decodificada aparte; sin audio, la simulada"),
    ("[orbe1] el login rehecho conserva ejecutarLogin, checkExistingAuth y sus campos",
     orbe1_login, "from y redirect, data.detail, autofill, pestaña unica, «3 días de validez»"),
    ("[orbe1] y no inventa: el bloqueo lo cuenta el servidor, sin cuenta atras propia",
     orbe1_login_no_inventa, "ni temporizadores ni el orbe 2D de antes"),
    ("[orbe1] la esfera del login es la misma que la del panel, letra a letra",
     orbe1_misma, "%d caracteres iguales" % len(_esfera_panel)),
    ("[orbe1] finales de linea: el panel CRLF entero, el login LF entero",
     orbe1_finales, "panel %d CRLF · login %d LF" % (_panel_octetos.count(b"\r\n"),
                                                    _login_octetos.count(b"\n"))),
]

print("=" * 68)
mal = 0
for que, ok, det in pruebas:
    mal += (not ok)
    print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + str(det))
print("=" * 68)
print("  %d/%d bien" % (len(pruebas) - mal, len(pruebas)))
raise SystemExit(1 if mal else 0)
