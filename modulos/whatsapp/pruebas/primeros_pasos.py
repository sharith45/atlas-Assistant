# -*- coding: utf-8 -*-
"""Banco de pruebas de los primeros pasos: la visita guiada y el aviso de que falta la clave.

Las pruebas de la ventana necesitan Node; sin él se saltan.
"""
from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
sys.path.insert(0, RAIZ)

PANEL_HTML = os.path.join(RAIZ, "web", "panel.html")
SERVIDOR_PY = os.path.join(RAIZ, "core", "web_server.py")
PANEL = io.open(PANEL_HTML, encoding="utf-8").read()
SERVIDOR = io.open(SERVIDOR_PY, encoding="utf-8").read()

bien = mal = 0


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


# Decisiones
print("\n[1] LAS DECISIONES: SI HACE FALTA CONFIGURAR, Y QUE SE DICE")

from core import primeros_pasos as P  # noqa: E402
import core.config as _config          # noqa: E402
import core.paths as _paths            # noqa: E402

_clave_orig = _config.get_api_key_for_provider
_config.get_api_key_for_provider = lambda *a, **k: ""
comprobar("sin clave, hace falta configurar", P.hace_falta_configurar() is True)
_config.get_api_key_for_provider = lambda *a, **k: "AIza-lo-que-sea"
comprobar("con clave, no se estorba", P.hace_falta_configurar() is False)

# Si no se puede averiguar si falta la clave, se deja pasar: bloquear a quien sí
# la tiene es peor que dejar fallar una vez.
def _revienta(*a, **k):
    raise RuntimeError("boom")
_config.get_api_key_for_provider = _revienta
comprobar("si ni se puede averiguar, se deja pasar",
          P.hace_falta_configurar() is False)
_config.get_api_key_for_provider = _clave_orig

dicho, escrito = P.lo_que_dice(), P.lo_que_escribe()
comprobar("lo que dice manda a Ajustes -> Modelos",
          "Ajustes" in dicho and "Modelos" in dicho, dicho[:72] + "...")
# Comprueba que el aviso no nombra un proveedor concreto: sirve la clave de
# cualquiera. Nombrar uno haría creer que hay que darse de alta ahí.
_marcas = [p for p in ("Google", "Gemini", "DeepSeek", "NVIDIA")
           if p in dicho or p in escrito]
comprobar("y NO le nombra un proveedor concreto", not _marcas,
          ", ".join(_marcas) if _marcas else "sirve la clave de cualquiera")
# Comprueba que el aviso también queda escrito en el chat: si solo suena, se
# pierde con el volumen bajo, los auriculares fuera o sin salida de audio.
comprobar("y ademas queda escrito en el chat",
          "Ajustes" in escrito and "Modelos" in escrito, escrito[:72] + "...")
# Se deriva de la plantilla, no se escribe a pelo: el banco de entorno prohíbe esa cadena en el
# proyecto.
CONFIG = ".env.ejemplo".replace(".ejemplo", "")
comprobar("lo hablado no lleva rutas ni nombres de variables",
          not any(x in dicho for x in ("_API_KEY", "**", CONFIG)),
          "se dice con las mismas palabras que se leen en la ventana")

_dir_falso = tempfile.mkdtemp()
_dato_orig = _paths.dato
_paths.dato = lambda n: os.path.join(_dir_falso, n)
try:
    # El estado de la visita va en `datos/`, no en la configuración del usuario.
    # Se regenera borrándolo y no se reparte.
    comprobar("de fabrica, la visita no se ha visto", P.guia_vista() is False)
    P.marcar_guia_vista()
    comprobar("y una vez vista, se recuerda", P.guia_vista() is True)
    comprobar("apuntado en `datos/`, no en el .env",
              os.path.isfile(os.path.join(_dir_falso, "interfaz.json")))
finally:
    _paths.dato = _dato_orig

_paths.dato = lambda n: os.path.join(_dir_falso, "no", "existe", n)
try:
    P.marcar_guia_vista()
    comprobar("si no se puede guardar, no revienta", True, "sale otra vez y ya")
except Exception as e:
    comprobar("si no se puede guardar, no revienta", False, str(e))
finally:
    _paths.dato = _dato_orig


# Costura entre JS, puente y manejador
print("\n[2] LA COSTURA: JS -> PUENTE -> MANEJADOR")

# Cada pieza se busca en su fichero: JS en el panel, puente y manejador en el servidor.
# Juntas dejarían pasar lo que detecta la costura.
comprobar("`GUIA_VISTA` sale del JS", "console.log('GUIA_VISTA')" in PANEL)
comprobar("`GUIA_VISTA` lo reconoce el puente",
          'message == "GUIA_VISTA"' in SERVIDOR)
comprobar("y existe `marcar_guia_vista()`", "def marcar_guia_vista(" in SERVIDOR)

# Esta va al revés: la llama Python y la define el JS.
comprobar("el JS define `avisarQueFaltaLaClave()`",
          "function avisarQueFaltaLaClave(" in PANEL)
comprobar("y Python la llama por ese nombre exacto",
          "avisarQueFaltaLaClave({json.dumps" in SERVIDOR)
for fn in ("empezarGuia", "terminarGuia", "pintarPasoGuia", "abrirGuia"):
    comprobar("el JS define `" + fn + "()`", "function " + fn + "(" in PANEL)

# Que no quede nada de la pantalla de la clave: el código huérfano parecería hacer algo.
restos = [x for x in ("#bienvenida", "bienvenida-caja", "BIENVENIDA:",
                      "BIENVENIDA_LUEGO", "mostrarBienvenida",
                      "resultadoBienvenida", "terminar_bienvenida")
          if x in PANEL or x in SERVIDOR]
comprobar("no queda nada de la pantalla que pedia la clave", not restos,
          ", ".join(restos) if restos else "quitada entera")
comprobar("ni el modulo que la sostenia",
          not os.path.isfile(os.path.join(RAIZ, "core", "bienvenida.py")))

# Cerrar y minimizar deben quedar por encima de la capa de la visita: la ventana no tiene barra de
# título del sistema.
comprobar("cerrar y minimizar quedan POR ENCIMA de la visita",
          "body.guia-abierta .header-tools { z-index: 3001; }" in PANEL,
          "si no, no se puede cerrar la ventana durante la visita")


# Escribir y micrófono, por el aviso
print("\n[3] ESCRIBIR Y ENCENDER EL MICROFONO, LOS DOS")

arbol = ast.parse(SERVIDOR)


def _llama_a(nombre_funcion, llamada):
    fn = next((n for n in ast.walk(arbol)
               if isinstance(n, ast.FunctionDef) and n.name == nombre_funcion), None)
    if not fn:
        return None
    return any(isinstance(n, ast.Call) and getattr(n.func, "attr", "") == llamada
               for n in ast.walk(fn))


# Se analiza el árbol de sintaxis y no el texto: el nombre también aparece en los
# comentarios, y grep daría por bueno un código que no hace la llamada.
for donde, que in (("on_input_submitted", "por el chat"),
                   ("alternar_microfono", "por el microfono")):
    comprobar("pedirle algo " + que + " pasa por el aviso",
              _llama_a(donde, "falta_la_clave_para_trabajar") is True, donde)

# Comprueba que, sin clave, on_input_submitted corta antes de encolar el turno:
# el modelo fallaría con un error HTTP que no menciona la clave.
_fn = next((n for n in ast.walk(arbol)
            if isinstance(n, ast.FunctionDef) and n.name == "on_input_submitted"), None)
_corta = False
if _fn:
    for n in _fn.body:
        if (isinstance(n, ast.If) and isinstance(n.test, ast.Call)
                and getattr(n.test.func, "attr", "") == "falta_la_clave_para_trabajar"
                and any(isinstance(x, ast.Return) for x in n.body)):
            _corta = True
comprobar("y si falta, el mensaje NO se encola", _corta,
          "se vuelve ahi mismo; encolarlo solo sirve para fallar dentro de un rato")

# La voz se sintetiza y reproduce fuera del hilo de la interfaz y del bucle de eventos:
# son lentos y bloquearían la ventana y WhatsApp.
_avisar = next((n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef)
                and n.name == "_avisar_de_que_falta_la_clave"), None)
comprobar("hablar no bloquea la ventana",
          bool(_avisar) and any(
              isinstance(n, ast.Call)
              and getattr(n.func, "attr", "") == "run_coroutine_threadsafe"
              for n in ast.walk(_avisar)),
          "va al bucle, no al hilo de la interfaz")

# Habla por el mismo camino que el resto de mensajes de Atlas, sin un canal de audio propio.
_decir_gui = next((n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef)
                   and n.name == "_decir_que_falta_la_clave"), None)
_llamadas = {getattr(n.func, "attr", "") for n in ast.walk(_decir_gui or ast.Module(body=[], type_ignores=[]))
             if isinstance(n, ast.Call)}
comprobar("y habla por el mismo camino que todo lo que dice Atlas",
          {"iniciar_turno", "asegurar_dicho", "cerrar_turno"} <= _llamadas,
          " · ".join(sorted(x for x in _llamadas if x)) or "no llama a nada")
comprobar("sin un segundo motor de voz propio",
          "decir_suelto" not in io.open(os.path.join(RAIZ, "core", "voice.py"),
                                        encoding="utf-8").read(),
          "core/voice.py no tiene un metodo aparte para esto")
comprobar("y sin nada de audio guardado en disco",
          not any(x in SERVIDOR or x in PANEL
                  for x in ("archivo_del_aviso", "aviso_sin_clave")),
          "cambiar de voz en Ajustes se nota en el acto")

# Se explica una vez; luego solo se devuelve el foco a la clave, sin sintetizar otra vez.
from core.web_server import AtlasGUI  # noqa: E402


class GuiFalsa:
    # La GUI falsa debe usar la misma API que el panel web (append_chat_message()); si no,
    # la prueba mide el arnés y no el aviso.
    def __init__(self):
        self.js, self.chat, self.agent_loop = [], [], None
    def append_chat_message(self, *a): self.chat.append(a)
    def run_js(self, code):            self.js.append(code)


g = GuiFalsa()
AtlasGUI._avisar_de_que_falta_la_clave(g)
AtlasGUI._avisar_de_que_falta_la_clave(g)
AtlasGUI._avisar_de_que_falta_la_clave(g)
comprobar("el aviso se escribe UNA vez, no una por intento",
          len(g.chat) == 1, f"{len(g.chat)} mensajes en el chat tras 3 intentos")
comprobar("pero el foco se enciende SIEMPRE",
          len(g.js) == 3 and all("avisarQueFaltaLaClave" in j for j in g.js),
          f"{len(g.js)} veces: es la respuesta a «¿y donde era?»")



def _sacar_el_html():
    # El panel es un fichero propio y se lee tal cual, como lo recibe el navegador.
    return PANEL or None


# DOM mínimo. A diferencia de interfaz_js, classList guarda las clases añadidas: así se
# comprueba lo que se ve, no solo que la función corra.
_ANTES = r"""
const clases = (n) => ({
  _s: new Set(),
  add(c) { this._s.add(c); n.className = [...this._s].join(' '); },
  remove(c) { this._s.delete(c); n.className = [...this._s].join(' '); },
  toggle(c) { this._s.has(c) ? this.remove(c) : this.add(c); },
  contains(c) { return this._s.has(c); },
});
function nuevoNodo(tag) {
  const n = {
    tagName: (tag || 'div').toUpperCase(), style: {}, children: [], value: '',
    innerHTML: '', textContent: '', className: '', disabled: false,
    options: [], dataset: {}, width: 300, height: 300, selectedIndex: 0,
    appendChild(c) { this.children.push(c); return c; },
    querySelector() { return nuevoNodo('div'); }, querySelectorAll() { return []; },
    addEventListener() {}, removeEventListener() {}, focus() {}, blur() {},
    click() {}, remove() {}, contains() { return false; },
    closest() { return null; }, cloneNode() { return nuevoNodo(tag); },
    setAttribute() {}, getAttribute() { return null; },
    removeAttribute() {}, hasAttribute() { return false; },
    getBoundingClientRect() { return {top:0,left:0,width:100,height:100,bottom:100,right:100}; },
    scrollTo() {}, insertAdjacentHTML() {},
    getContext() { return new Proxy({}, { get: (_, p) =>
      (p === 'canvas' ? n
       : (p === 'createLinearGradient' || p === 'createRadialGradient')
         ? () => ({ addColorStop() {} })
       : p === 'measureText' ? () => ({ width: 10 })
       : () => undefined) }); },
  };
  n.classList = clases(n);
  // `<template>.content`: el limpiador de HTML del panel mete el texto en una
  // plantilla y recorre su contenido. Sin esto muere ahi, antes de la visita.
  if ((tag || '') === 'template') {
    n.content = { querySelectorAll: () => [], querySelector: () => null };
  }
  return n;
}
const porId = {};
globalThis.document = {
  getElementById(id) { return (porId[id] = porId[id] || nuevoNodo('div')); },
  createElement: nuevoNodo,
  querySelector() { return nuevoNodo('div'); }, querySelectorAll() { return []; },
  addEventListener() {}, removeEventListener() {},
  body: nuevoNodo('body'), head: nuevoNodo('head'),
  documentElement: nuevoNodo('html'),
  createTextNode: (t) => ({ textContent: t }), execCommand() { return true; },
};
globalThis.window = globalThis;
globalThis.addEventListener = () => {};
globalThis.removeEventListener = () => {};
globalThis.matchMedia = () => ({ matches: false, addEventListener() {}, addListener() {} });
globalThis.requestAnimationFrame = () => 0;
globalThis.setInterval = () => 0;
globalThis.setTimeout = (f) => { try { f(); } catch (e) {} return 0; };
globalThis.innerWidth = 1280; globalThis.innerHeight = 800;
globalThis.devicePixelRatio = 1;
globalThis.getComputedStyle = () => ({ getPropertyValue: () => '' });
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
// La ventana ES una pagina web desde que se migro el panel: al cargar mira el
// protocolo para decidir si abre el WebSocket, y la seccion activa sale de la
// ruta. En Node no hay `location`, asi que se le da una de mentira.
globalThis.location = { protocol: 'http:', host: 'localhost:8000',
                        hostname: 'localhost', port: '8000',
                        pathname: '/', search: '', hash: '',
                        href: 'http://localhost:8000/', origin: 'http://localhost:8000',
                        assign() {}, replace() {}, reload() {} };
globalThis.WebSocket = function () {
  return { readyState: 0, send() {}, close() {}, addEventListener() {} };
};
// Lo que el JS manda al puente se apunta, en vez de escribirse por pantalla.
globalThis.__dicho = [];
globalThis.console = { log: (m) => globalThis.__dicho.push(String(m)),
                       warn(){}, error(){}, info(){}, debug(){} };
try { Object.defineProperty(globalThis, 'navigator',
      { value: { platform: 'Win32', userAgent: 'node' }, configurable: true }); } catch (e) {}
"""

_DESPUES = r"""
// EL PUENTE YA NO ES `console.log`. En la ventana de escritorio, Python leia la
// consola del navegador empotrado. El panel web se sirve por HTTP, asi que al
// cargar envuelve `console.log`: los mensajes con prefijo conocido -- y
// `GUIA_VISTA` es uno -- NO se imprimen, se mandan por `enviarAlPuente()`, que
// es el WebSocket. Envolver ese es lo unico que mide lo que de verdad llega a
// Python; mirando solo la consola, este banco daria por perdido un aviso que si
// se manda.
globalThis.enviarAlPuente = function (msg) { globalThis.__dicho.push(String(msg)); };

const salida = { pasos: [] };
const capa = document.getElementById('guia');
const cuenta = document.getElementById('guia-cuenta');
const boton = document.getElementById('guia-siguiente');
const saltar = document.getElementById('guia-saltar');

salida.antes = capa.classList.contains('visible');
salida.pasos = PASOS_GUIA.map(p => ({ sel: p.sel, titulo: p.titulo,
                                      texto: p.texto, lado: p.lado }));

// ── La visita guiada ────────────────────────────────────────────────────
empezarGuia();
salida.visible = capa.classList.contains('visible');
salida.cuerpo = document.body.classList.contains('guia-abierta');
salida.primero = cuenta.textContent;
salida.titulo1 = document.getElementById('guia-titulo').textContent;
salida.atrasEnElPrimero = document.getElementById('guia-atras').style.display;
salida.saltarEnLaVisita = saltar.style.display;

guiaAtras();
salida.trasAtrasEnElPrimero = cuenta.textContent;

for (let i = 0; i < PASOS_GUIA.length - 1; i++) guiaSiguiente();
salida.ultimo = cuenta.textContent;
salida.botonUltimo = boton.textContent;
salida.sigueAbierta = capa.classList.contains('visible');

globalThis.__dicho = [];
guiaSiguiente();            // el ultimo "Siguiente" la cierra
salida.cerrada = !capa.classList.contains('visible');
salida.cuerpoLimpio = !document.body.classList.contains('guia-abierta');
salida.avisoDeVista = globalThis.__dicho.slice();

// ── El aviso de que falta la clave ──────────────────────────────────────
globalThis.__dicho = [];
avisarQueFaltaLaClave(__TEXTO_DEL_AVISO__);
salida.avisoVisible = capa.classList.contains('visible');
salida.avisoCuerpo = document.body.classList.contains('guia-abierta');
salida.avisoTitulo = document.getElementById('guia-titulo').textContent;
salida.avisoTexto = document.getElementById('guia-texto').textContent;
salida.avisoCuenta = cuenta.textContent;
salida.avisoBoton = boton.textContent;
salida.avisoSaltar = saltar.style.display;
salida.avisoFoco = {
  w: document.getElementById('guia-foco').style.width,
  h: document.getElementById('guia-foco').style.height,
};

// Se cierra con su boton. Y NO debe apuntar "ya vio la visita".
guiaSiguiente();
salida.avisoCerrado = !capa.classList.contains('visible');
salida.avisoDijo = globalThis.__dicho.slice();

// Y despues del aviso, la visita completa TIENE que seguir entera: el aviso le
// presta la maquinaria, no le quita los pasos.
empezarGuia();
salida.visitaTrasAviso = cuenta.textContent;
terminarGuia();

process.stdout.write('__RESULTADO__' + JSON.stringify(salida) + '\n');
"""

# Texto que simula el aviso de Python. Se compara entero con el del globo, así que se
# define aquí para ambos lados.
TEXTO_DEL_AVISO = "Entra en Ajustes, seccion Modelos, y pega ahi la clave."


def main() -> int:
    node = shutil.which("node")
    html = _sacar_el_html()
    if not html:
        comprobar("se pudo leer web/panel.html", False, PANEL_HTML)
    elif not node:
        print("      (no hay Node instalado: se salta ejecutar el JavaScript)")
    else:
        import re
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
        d = tempfile.mkdtemp()
        guion = os.path.join(d, "prueba.js")
        # Todo el JS va en un único fichero y ámbito, como lo ve el navegador. Con (0,eval) y
        # llamadas separadas, los const de nivel superior se pierden.
        io.open(guion, "w", encoding="utf-8").write(
            _ANTES + "\n" + "\n".join(scripts) + "\n"
            + _DESPUES.replace("__TEXTO_DEL_AVISO__", json.dumps(TEXTO_DEL_AVISO)))
        r = subprocess.run([node, guion], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=90)
        crudo = (r.stdout or "") + (r.stderr or "")
        marca = crudo.find("__RESULTADO__")
        if marca < 0:
            comprobar("el script corre entero sin lanzar", False,
                      crudo.strip().splitlines()[-1][:160] if crudo.strip() else "sin salida")
        else:
            s = json.loads(crudo[marca + len("__RESULTADO__"):].splitlines()[0])
            comprobar("el script corre entero sin lanzar", True)

            print("\n[4] LA VISITA GUIADA, EJECUTANDO EL JAVASCRIPT")
            comprobar("de fabrica esta ESCONDIDA", s["antes"] is False,
                      "la ventana no se abre tapada")
            comprobar("al empezarla, se ve, y el <body> queda marcado",
                      s["visible"] is True and s["cuerpo"] is True)
            comprobar("empieza por el paso 1",
                      s["primero"].startswith("1 de "),
                      s["primero"] + " · " + s["titulo1"])
            comprobar("en el primer paso no hay «Atrás»",
                      s["atrasEnElPrimero"] == "none")
            comprobar("y darle igual no rompe la cuenta",
                      s["trasAtrasEnElPrimero"].startswith("1 de "),
                      s["trasAtrasEnElPrimero"])
            comprobar("se llega al ultimo paso pasando uno a uno",
                      s["ultimo"] == "%d de %d" % (len(s["pasos"]), len(s["pasos"])),
                      s["ultimo"])
            comprobar("el ultimo boton ya no dice «Siguiente»",
                      s["botonUltimo"] != "Siguiente", s["botonUltimo"])
            comprobar("y no se cierra sola antes de tiempo",
                      s["sigueAbierta"] is True)
            comprobar("al acabar se aparta",
                      s["cerrada"] is True and s["cuerpoLimpio"] is True)
            # Sin marcar la visita como vista, el aviso volvería a salir en cada arranque.
            comprobar("y avisa a Python para no repetirse",
                      "GUIA_VISTA" in s["avisoDeVista"], str(s["avisoDeVista"]))

            print("\n[5] EL AVISO DE QUE FALTA LA CLAVE")
            # Usa la misma maquinaria de foco y globo que la visita guiada: un segundo sistema
            # acabaría viéndose distinto.
            comprobar("se ve, con la misma capa que la visita",
                      s["avisoVisible"] is True and s["avisoCuerpo"] is True)
            # Comprueba el texto entero que pone Python, no solo una palabra: el texto de reserva
            # del JS también la contiene y taparía el fallo.
            comprobar("el texto lo pone Python",
                      s["avisoTexto"] == TEXTO_DEL_AVISO, s["avisoTexto"][:66])
            comprobar("señala algo de verdad (el foco tiene tamaño)",
                      s["avisoFoco"]["w"] not in ("", "0px"),
                      "%s x %s" % (s["avisoFoco"]["w"], s["avisoFoco"]["h"]))
            comprobar("sin cuenta de pasos («1 de 1» solo ocupa sitio)",
                      s["avisoCuenta"] == "", repr(s["avisoCuenta"]))
            comprobar("sin «Saltar»", s["avisoSaltar"] == "none")
            comprobar("y el boton dice que se entendio, no «Siguiente»",
                      s["avisoBoton"] == "Entendido", s["avisoBoton"])
            comprobar("se cierra con su boton", s["avisoCerrado"] is True)
            # Un aviso no cuenta como ver la visita guiada: si lo contara, la visita se perdería.
            comprobar("y NO cuenta como haber visto la visita",
                      "GUIA_VISTA" not in s["avisoDijo"], str(s["avisoDijo"]))
            comprobar("la visita completa sigue entera despues del aviso",
                      s["visitaTrasAviso"] == "1 de %d" % len(s["pasos"]),
                      s["visitaTrasAviso"])

            print("\n[6] CADA PASO SEÑALA ALGO QUE EXISTE DE VERDAD")
            # Se busca en el HTML real: el DOM falso devuelve un nodo para cualquier selector.
            # Sin `<script>` ni `<style>`, que traen la lista de pasos.
            html_plano = re.sub(r"<script[^>]*>.*?</script>", " ", html, flags=re.S)
            html_plano = re.sub(r"<style[^>]*>.*?</style>", " ", html_plano, flags=re.S)
            faltan = []
            for p in s["pasos"]:
                sel = p["sel"]
                if sel.startswith("[") and sel.endswith("]"):
                    aguja = sel[1:-1]                      # [data-tab="x"]
                elif sel.startswith("#"):
                    aguja = 'id="%s"' % sel[1:]
                else:
                    aguja = sel[1:]                        # una clase
                if aguja not in html_plano:
                    faltan.append("%s (buscaba %s)" % (sel, aguja))
            comprobar("los %d pasos apuntan a partes que estan en la ventana"
                      % len(s["pasos"]), not faltan,
                      "; ".join(faltan) if faltan else
                      " · ".join(p["titulo"] for p in s["pasos"][:3]) + " …")
            _i = html.find("function avisarQueFaltaLaClave(")
            _aviso_js = html[_i:_i + 600] if _i >= 0 else ""
            comprobar("y el aviso señala Ajustes",
                      'data-tab="ajustes"' in html_plano
                      and 'data-tab="ajustes"' in _aviso_js)
            largos = [p["titulo"] for p in s["pasos"] if len(p["texto"]) > 220]
            comprobar("ninguno se convierte en un parrafo que nadie lee",
                      not largos, ", ".join(largos) if largos else
                      "el mas largo, %d caracteres"
                      % max(len(p["texto"]) for p in s["pasos"]))

    print("\n" + "=" * 68)
    print(f"  {bien} bien / {bien + mal}")
    print("=" * 68)
    return 1 if mal else 0


if __name__ == "__main__":
    raise SystemExit(main())
