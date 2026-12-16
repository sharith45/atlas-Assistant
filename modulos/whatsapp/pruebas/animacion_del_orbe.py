# -*- coding: utf-8 -*-
"""Comprueba que los estados del orbe coinciden con lo que hace Atlas.

Ejecutar: python -m modulos.whatsapp.pruebas.animacion_del_orbe
"""
import io
import os
import sys

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.web_server import AtlasGUI                                    # noqa: E402

bien = mal = 0


def comprobar(nombre: str, condicion: bool, detalle: str = "") -> None:
    global bien, mal
    if condicion:
        bien += 1
        print(f"  [OK ] {nombre}")
    else:
        mal += 1
        print(f"  [MAL] {nombre}")
        if detalle:
            print(f"         -> {detalle}")


class _Orbe:
    """Doble de Atlas con los métodos reales; guarda la línea de tiempo de estados que llegaría al
    JavaScript de la ventana.
    """

    MINIMO_HABLANDO_MS = AtlasGUI.MINIMO_HABLANDO_MS
    set_agent_state = AtlasGUI.set_agent_state
    _reposo_diferido = AtlasGUI._reposo_diferido
    append_text = AtlasGUI.append_text

    def __init__(self):
        self.linea = []          # los setState() que llegarían al orbe

    def run_js(self, js: str) -> None:
        if js.startswith("setState("):
            self.linea.append(js[len('setState("'):-3])

    @property
    def ultimo(self):
        return self.linea[-1] if self.linea else None


def _turno(*pasos):
    """Corre una secuencia y devuelve la línea de tiempo del orbe. Un paso es un estado ('thinking')
    o una línea de terminal, escrita como ('log', "texto").
    """
    orbe = _Orbe()
    for paso in pasos:
        if isinstance(paso, tuple):
            orbe.append_text(paso[1])
        else:
            orbe.set_agent_state(paso)
    return orbe


print("Banco del orbe: la animación frente a lo que Atlas hace")
print("=" * 56)

# Turno normal, por el ciclo real.
print("\n== Un turno de principio a fin ==")

o = _turno("thinking", "speaking")
comprobar("Mientras redacta, PENSANDO",
          o.linea[0] == "thinking", str(o.linea))
comprobar("Cuando empieza a sonar/aparecer, HABLANDO",
          o.ultimo == "speaking", str(o.linea))

# El `idle` final se aplaza hasta el mínimo visible: el orbe sigue en 'hablando'
# hasta que vence.
o = _turno("thinking", "speaking", "idle")
comprobar("Al terminar NO se apaga de golpe (mínimo visible)",
          o.ultimo == "speaking", str(o.linea))

o = _turno("thinking", "idle")
comprobar("Un turno sin hablar (solo pensó) vuelve a REPOSO",
          o.ultimo == "idle", str(o.linea))

print("\n== Lo que se imprime ya no mueve el orbe ==")

# Las líneas impresas no cambian el estado del orbe, aunque contengan 'Atlas:'.
for titulo, linea in (
    ("Un razonamiento no es hablar",
     "Razonamiento de Atlas:" + chr(10) + "quiere saber la hora"),
    ("Un error no es hablar",
     "❌ Error en loop principal de Atlas: connection reset"),
    ("Ni el error de cierre",
     "Error cerrando recursos de Atlas: timeout"),
    ("Ni la respuesta ya impresa",
     "Atlas: claro, te lo miro ahora mismo"),
):
    o = _turno("thinking", ("log", linea))
    comprobar(titulo, o.linea == ["thinking"],
              f"la terminal movio el orbe a {o.ultimo!r} · {o.linea}")

print("\n== La carrera del texto que llega tarde ==")

# Un 'Atlas:' que llega tras el cierre no reabre 'hablando': el temporizador de
# reposo ya está puesto y quedaría obsoleto.
o = _turno("thinking", "speaking", "idle",
           ("log", "Atlas: claro, te lo miro ahora mismo"))
comprobar("Un 'Atlas:' que llega DESPUES del cierre no reabre el hablando",
          o.linea.count("speaking") == 1,
          f"'speaking' {o.linea.count('speaking')} veces · {o.linea}")

print("\n== Solo hay tres estados ==")

o = _Orbe()
for inventado in ("listening", "working", ""):
    o.set_agent_state(inventado)
comprobar("Un estado inventado no llega al orbe", o.linea == [], str(o.linea))

# Python nunca pone 'listening' en agentState: el JavaScript no debe compararlo. El micrófono
# abierto se ve en el aviso verde.
_panel = io.open(os.path.join(os.path.dirname(__file__), "..", "..", "..",
                              "web", "panel.html"), encoding="utf-8").read()
comprobar("Y el JavaScript ya no consulta uno que no existe",
          "agentState === 'listening'" not in _panel,
          "queda una comparacion con 'listening' en web/panel.html")

# La interfaz no pone el orbe en reposo al empezar la respuesta: saltaría el mínimo visible de
# set_agent_state.
print("\n== El turno visto por el JavaScript de verdad ==")


def _correr_el_panel(guion):
    """Corre el JavaScript del panel por Node y devuelve lo que imprime `guion`."""
    import re as _re
    import shutil as _sh
    import subprocess as _sp
    import tempfile as _tmp
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import interfaz_js as _h

    node = _sh.which("node")
    if not node:
        return None
    html = _panel
    if not html:
        return None
    js = chr(10).join(_re.findall(r"<script[^>]*>(.*?)</script>", html, _re.S))
    # Huecos del navegador: el JavaScript del panel lee window.location al cargar; sin ellos Node
    # falla antes de definir ninguna función.
    navegador = r"""
globalThis.location = { protocol: 'http:', host: 'localhost:8765',
                        hostname: 'localhost', port: '8765', pathname: '/',
                        href: 'http://localhost:8765/', search: '', hash: '',
                        origin: 'http://localhost:8765',
                        reload() {}, assign() {}, replace() {} };
globalThis.WebSocket = function () { this.send = function () {}; this.close = function () {}; };
globalThis.EventSource = function () { this.close = function () {}; };
globalThis.fetch = () => Promise.resolve({ ok: true, text: () => Promise.resolve(''),
                                           json: () => Promise.resolve({}) });
globalThis.navigator = globalThis.navigator || { userAgent: 'node', clipboard: { writeText() {} } };
"""
    f = os.path.join(_tmp.mkdtemp(), "turno.js")
    io.open(f, "w", encoding="utf-8").write(
        _h._ANTES + chr(10) + navegador + chr(10) + js + chr(10) + guion)
    r = _sp.run([node, f], capture_output=True, text=True,
                encoding="utf-8", errors="replace")
    return [l.strip() for l in (r.stdout or "").splitlines() if l.strip()]


def _estados_de_un_turno():
    """Devuelve el estado del orbe tras cada paso de un turno con voz."""
    return _correr_el_panel(r"""
const ver = (f) => { try { f(); } catch (e) {} console.log(agentState); };
ver(() => setState('thinking'));                    // el usuario escribe
ver(() => startAtlasResponseBubble('b1'));          // empieza a llegar texto
ver(() => setState('speaking'));                    // la voz empieza a sonar
ver(() => addChatMessage('atlas', 'hola'));         // se pinta la respuesta
ver(() => setState('idle'));                        // fin del turno
""")


_vistos = _estados_de_un_turno()
if _vistos is None:
    print("  [--] hace falta Node para esta parte; se salta")
else:
    _esperado = ["thinking", "thinking", "speaking", "speaking", "idle"]
    comprobar("Mientras llega el texto sigue PENSANDO (no reposo)",
              _vistos[:2] == ["thinking", "thinking"], str(_vistos))
    comprobar("Pintar la respuesta NO apaga el hablando",
              _vistos[3] == "speaking" if len(_vistos) > 3 else False, str(_vistos))
    comprobar("El turno entero cuadra de principio a fin",
              _vistos == _esperado, f"{_vistos} != {_esperado}")

# La esfera escucha solo con el micrófono listo (setMicListo), no al pulsar el botón. Si Atlas
# piensa o habla, manda ese estado.
print("\n== La esfera escucha; el agente sigue con sus tres estados ==")

_pasos = _correr_el_panel(r"""
const ver = (f) => { try { f(); } catch (e) {} console.log(estadoQueVeElOrbe() + '|' + agentState); };
ver(() => setState('idle'));                        // libre, micrófono apagado
ver(() => setMicEstado(true));                      // se pulsa el botón
ver(() => setMicListo(true));                       // ya oye de verdad
ver(() => setMicPausado(true));                     // Atlas va a hablar: pausa
ver(() => setMicPausado(false));
ver(() => setState('thinking'));                    // piensa, con el micrófono abierto
ver(() => setState('speaking'));                    // habla
ver(() => setState('idle'));                        // termina: vuelve a escuchar
ver(() => setMicEstado(false));                     // se apaga el micrófono
""")
if _pasos is None:
    print("  [--] hace falta Node para esta parte; se salta")
else:
    _esfera = [p.split("|")[0] for p in _pasos]
    _agente = [p.split("|")[1] if "|" in p else "?" for p in _pasos]
    comprobar("Pulsar el botón NO es escuchar: hasta que no oye de verdad, reposo",
              _esfera[:2] == ["idle", "idle"], str(_esfera))
    comprobar("Con el micrófono oyendo y Atlas libre, la esfera ESCUCHA",
              _esfera[2:3] == ["listening"], str(_esfera))
    comprobar("En pausa (Atlas habla) deja de escuchar, y al soltarla vuelve",
              _esfera[3:5] == ["idle", "listening"], str(_esfera))
    comprobar("Si Atlas piensa o habla manda eso, aunque el micrófono siga abierto",
              _esfera[5:8] == ["thinking", "speaking", "listening"], str(_esfera))
    comprobar("Apagado el micrófono, reposo",
              _esfera[8:9] == ["idle"], str(_esfera))
    comprobar("Y `agentState` no se entera: nunca vale otra cosa que sus tres",
              len(_agente) == 9 and set(_agente) <= {"idle", "thinking", "speaking"}
              and _agente[2] == "idle",
              str(_agente))

# La esfera sigue el audio que suena, no agentState: el servidor cierra el turno mientras los
# trozos siguen sonando en el navegador.
print("\n== La voz que suena aquí manda sobre el 'idle' del servidor ==")

_voz = _correr_el_panel(r"""
const creados = [];
globalThis.Audio = function (src) {
  this.src = src; this.paused = true; this.currentTime = 0;
  this.play = () => { this.paused = false; return Promise.resolve(); };
  this.pause = () => { this.paused = true; };
  creados.push(this);
};
const falsa = { estado: null, nivel: -1, historial: [],
                setState(e) { this.estado = e; this.historial.push(e); },
                setLevel(n) { this.nivel = n; } };
orbe = falsa;
const rotulo = () => document.getElementById('atlas-status').innerHTML;
const ver = (paso) => console.log([paso, falsa.estado, agentState, rotulo(),
                                   (+falsa.nivel).toFixed(2)].join('|'));
try {
  setState('thinking');
  setState('speaking');
  reproducirAudioBase64('AAAA');                    // primera frase: suena
  reproducirAudioBase64('BBBB');                    // el resto, en cola
  setState('idle');                                 // el servidor cierra el turno
  ver('idle_con_voz');
  const a1 = creados[0];
  a1.paused = false; a1.currentTime = 0.25;
  a1._envolvente = new Float32Array(50).fill(0.8);  // lo que mediria el navegador
  nivelDelOrbe(1 / 60);
  ver('nivel');
  falsa.historial = [];
  a1.onended();                                     // acaba la frase 1, entra la 2
  console.log('entre|' + falsa.historial.join(',') + '|' + creados.length);
  ver('segundo_trozo');
  creados[1].onended();                             // acaba la última
  ver('fin');
  nivelDelOrbe(1 / 60);
  ver('nivel_fin');
  reproducirAudioBase64('CCCC');                    // otra respuesta...
  ver('otra');
  detenerAudioWeb();                                // ...y se la calla
  ver('detenida');
} catch (e) { console.log('lanzo|' + e.message); }
""")
if _voz is None:
    print("  [--] hace falta Node para esta parte; se salta")
else:
    _filas = {}
    for _l in _voz:
        _c = _l.split("|")
        _filas[_c[0]] = _c[1:]
    _f = lambda paso: _filas.get(paso, ["?", "?", "?", "?"])  # noqa: E731
    comprobar("Con el servidor en 'idle' y la voz sonando aquí, la esfera HABLA",
              _f("idle_con_voz")[:2] == ["speaking", "idle"], str(_voz))
    comprobar("...y el rótulo dice «Respondiendo...», no «Estoy lista»",
              _f("idle_con_voz")[2] == "Respondiendo...", str(_f("idle_con_voz")))
    comprobar("...y recibe el nivel REAL de lo que suena",
              _f("nivel")[3] == "0.80", str(_f("nivel")))
    _entre = _filas.get("entre", ["", "0"])
    comprobar("Entre dos trozos encolados no pasa por reposo",
              _entre[1] == "2" and "idle" not in _entre[0].split(",")
              and _f("segundo_trozo")[0] == "speaking", str(_entre))
    comprobar("Al acabar el último trozo vuelve a reposo y a «Estoy lista»",
              _f("fin")[:3] == ["idle", "idle", "Estoy lista para ayudarte"]
              and _f("nivel_fin")[3] == "0.00", f"{_f('fin')} · {_f('nivel_fin')}")
    comprobar("Callarla (`detenerAudioWeb`) la devuelve al reposo",
              _f("otra")[0] == "speaking"
              and _f("detenida")[:3] == ["idle", "idle", "Estoy lista para ayudarte"],
              f"{_f('otra')} · {_f('detenida')}")
    comprobar("Y `agentState` lo sigue poniendo solo el servidor",
              all(_f(p)[1] == "idle" for p in ("idle_con_voz", "fin", "detenida"))
              and "lanzo" not in _filas, str(_voz))

print()
print(f"{bien}/{bien + mal} bien.")
sys.exit(1 if mal else 0)
