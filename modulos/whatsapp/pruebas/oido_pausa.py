# -*- coding: utf-8 -*-
"""El micrófono no se abre mientras Atlas contesta, aunque el estado sea 'idle' con la voz sonando.
"""
import asyncio
import io
import os
import sys
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
sys.path.insert(0, RAIZ)

try:
    from core import web_server as _gui
except ImportError as e:
    print(f"  se salta: no se puede importar la interfaz ({e}).")
    raise SystemExit(0)

# El objeto GUI (run_js, _bucle_escucha, puerta del micrófono) está en core/web_server.py;
# el HTML, JS y CSS, en web/panel.html.
FUENTE_PY = io.open(os.path.join(RAIZ, "core", "web_server.py"),
                    encoding="utf-8").read()
FUENTE_PANEL = io.open(os.path.join(RAIZ, "web", "panel.html"),
                       encoding="utf-8").read()


def _cuerpo_del_metodo(fuente, firma):
    """Devuelve las líneas de un único método (`firma`) dentro de `fuente`, no del fichero entero.

    web_server.py repite llamadas como `input_queue.put_nowait(` en métodos sin relación.
    """
    lineas = fuente.split("\n")
    try:
        ini = next(n for n, l in enumerate(lineas) if l.strip().startswith(firma))
    except StopIteration:
        return []
    sangria = len(lineas[ini]) - len(lineas[ini].lstrip())
    fin = ini + 1
    while fin < len(lineas):
        l = lineas[fin]
        if l.strip() and (len(l) - len(l.lstrip())) <= sangria:
            break
        fin += 1
    return lineas[ini:fin]


# Tiempos acortados para ir rápido. Asignar sobre el módulo crea el atributo
# aunque nadie lo lea: MANDOS_QUE_FALTAN lo comprueba antes.
MANDOS = ("_ARRANQUE_DEL_TURNO", "_TOPE_DE_LA_PAUSA", "_MUESTREO_DE_LA_PAUSA",
          "_COLA_TRAS_HABLAR", "_CADUCA_LO_GUARDADO")
MANDOS_QUE_FALTAN = [n for n in MANDOS if not hasattr(_gui, n)]

_gui._ARRANQUE_DEL_TURNO = 0.3
_gui._TOPE_DE_LA_PAUSA = 0.6

# La cola debe ser el doble del muestreo, porque la espera se redondea a sus saltos.
# Se bajan juntos; no se arregla ablandando el margen.
_gui._MUESTREO_DE_LA_PAUSA = 0.05
_gui._COLA_TRAS_HABLAR = 0.10

esperar = _gui.AtlasGUI._esperar_a_que_atlas_termine


class SenalFalsa:
    def __init__(self):
        self.dichas = []

    def emit(self, js):
        self.dichas.append(js)


class VozFalsa:
    """`ocupada` no es `hablando`. Este es el estado de pygame (False mientras se sintetiza);
    `ocupada` cubre el turno entero.
    """

    def __init__(self, hablando=False, ocupada=None):
        self.hablando = hablando
        # Sin `ocupada`, el estado sigue a `hablando`.
        self._ocupada = ocupada

    @property
    def ocupada(self):
        return self.hablando if self._ocupada is None else self._ocupada


class GuiFalsa:
    """Doble de la GUI con lo mínimo que toca el método, sin Qt.

    Ambas salidas (`run_js` y `run_js_signal.emit`) caen en la misma lista, que lee `pausas()`.
    """

    def __init__(self, estado="idle", escuchando=True, acabo_de_hablarle=False):
        self._estado_agente = estado
        self._escuchando = escuchando
        self._acabo_de_hablarle = acabo_de_hablarle
        self.run_js_signal = SenalFalsa()

    def run_js(self, js):
        self.run_js_signal.dichas.append(js)

    def pausas(self):
        return [j for j in self.run_js_signal.dichas if "setMicPausado" in j]


async def _tras(segundos, fn):
    await asyncio.sleep(segundos)
    fn()


class ColaFalsa:
    def __init__(self):
        self.dentro = []

    def put_nowait(self, x):
        self.dentro.append(x)


class ChatFalso:
    def __init__(self):
        self.dichos = []

    def emit(self, quien, texto):
        self.dichos.append((quien, texto))


class OidoFalso:
    """Devuelve las frases de un guion. Si `al_oir` está definido, se llama antes de entregar
    cada frase: simula que Atlas se ocupa mientras habla la persona.
    """

    def __init__(self, guion, al_oir=None):
        self.motor = "google"
        self.guion = list(guion)
        self.al_oir = al_oir

    async def escuchar_una_frase_async(self, a=None, b=None):
        if not self.guion:
            await asyncio.sleep(0.05)
            return ""
        if self.al_oir:
            self.al_oir()
        return self.guion.pop(0)


class GuiConMicro(GuiFalsa):
    """La GuiFalsa de arriba, mas lo que `_bucle_escucha` necesita tocar."""

    def __init__(self, oido, voz=None, **kw):
        super().__init__(**kw)
        self._oido = oido
        self.input_queue = ColaFalsa()
        self.append_chat_signal = ChatFalso()
        self.agent_loop = object()          # basta con que no sea None
        self.agent = type("A", (), {"voz": voz})()
        self._guardado = None

    def append_chat_message(self, quien, texto):
        """Apunta `quien` y `texto` en la lista de la prueba.

        `_bucle_escucha` lo llama y el servidor lo reparte al panel.
        """
        self.append_chat_signal.emit(quien, texto)

    def set_agent_state(self, estado):
        """Fija el estado y avisa a la ventana; la puerta del micrófono lo lee para decidir si abre.
        """
        self._estado_agente = estado
        self.run_js("setState(%r);" % estado)

    async def _esperar_a_que_atlas_termine(self, voz):
        """Ejecuta la función real sobre un doble de la voz, sin reimplementarla:
        si cambia la puerta del micrófono, el banco lo detecta.
        """
        return await _gui.AtlasGUI._esperar_a_que_atlas_termine(self, voz)


async def caso_lo_dicho_no_se_borra(p):
    """Lo dicho mientras Atlas contesta se guarda y se envía, no se descarta.
    El micrófono se reabre en los últimos segundos de la voz.
    """
    bucle = _gui.AtlasGUI._bucle_escucha
    g = None

    def se_ocupa():
        # Atlas empieza a contestar mientras la persona habla: lo dicho no arranca otro turno.
        g._estado_agente = "thinking"

    g = GuiConMicro(OidoFalso(["quiero saber el clima"], al_oir=se_ocupa))
    tarea = asyncio.ensure_future(bucle(g))
    await asyncio.sleep(0.25)

    p.append(("mientras contesta, lo dicho NO arranca otro turno",
              g.input_queue.dentro == [],
              f"en la cola: {g.input_queue.dentro}"))
    p.append(("pero tampoco se pierde: queda guardado",
              bool(g._guardado) and g._guardado[0] == "quiero saber el clima",
              f"guardado: {g._guardado!r}"))

    g._estado_agente = "idle"
    await asyncio.sleep(0.4)
    g._escuchando = False
    tarea.cancel()

    p.append(("al quedar libre se entrega sola, sin volver a hablar",
              g.input_queue.dentro == ["quiero saber el clima"],
              f"en la cola: {g.input_queue.dentro}"))
    p.append(("y aparece en el chat como algo que dijo el usuario",
              ("user", "quiero saber el clima") in g.append_chat_signal.dichos,
              f"{g.append_chat_signal.dichos}"))

    # Con el plazo a cero reproduce el `continue` original.
    # Al salir se restaura el valor previo, o se borra si no existía.
    SIN_PONER = object()
    antes = getattr(_gui, "_CADUCA_LO_GUARDADO", SIN_PONER)
    _gui._CADUCA_LO_GUARDADO = 0.0
    try:
        g2 = None

        def se_ocupa2():
            g2._estado_agente = "thinking"

        g2 = GuiConMicro(OidoFalso(["esto se va a perder"], al_oir=se_ocupa2))
        t2 = asyncio.ensure_future(bucle(g2))
        await asyncio.sleep(0.25)
        g2._estado_agente = "idle"
        await asyncio.sleep(0.4)
        g2._escuchando = False
        t2.cancel()
        p.append(("el control reproduce el fallo: sin guardar, la frase se pierde",
                  g2.input_queue.dentro == [],
                  f"en la cola: {g2.input_queue.dentro}"))
    finally:
        if antes is SIN_PONER:
            del _gui._CADUCA_LO_GUARDADO
        else:
            _gui._CADUCA_LO_GUARDADO = antes


async def main() -> int:
    p = []

    # Los tiempos se escriben sobre el módulo, aunque la puerta ya no los lea:
    # por eso se comprueba que existen (MANDOS).
    p.append(("la puerta del microfono conserva sus mandos de tiempo",
              not MANDOS_QUE_FALTAN,
              "estan los cinco" if not MANDOS_QUE_FALTAN else
              "no existen en core/web_server.py: " + ", ".join(MANDOS_QUE_FALTAN)))

    g = GuiFalsa()
    t0 = time.monotonic()
    sigue = await esperar(g, VozFalsa())
    tardo = time.monotonic() - t0
    p.append(("con Atlas libre, el microfono se abre en el acto",
              sigue is True and tardo < 0.15 and g.pausas() == [],
              f"{tardo * 1000:.0f} ms, {len(g.pausas())} aviso(s) a la interfaz"))

    g = GuiFalsa(estado="thinking")

    def _libera():
        g._estado_agente = "idle"

    t0 = time.monotonic()
    asyncio.ensure_future(_tras(0.3, _libera))
    sigue = await esperar(g, VozFalsa())
    tardo = time.monotonic() - t0
    p.append(("mientras Atlas contesta, el microfono NO se abre",
              sigue is True and 0.25 < tardo < 0.9,
              f"espero {tardo:.2f}s (Atlas tardo 0,30 en quedar libre)"))
    p.append(("y se le avisa a la interfaz: primero en pausa, luego no",
              [j.split("(")[1].rstrip(");") for j in g.pausas()] == ["true", "false"],
              str(g.pausas())))

    g = GuiFalsa(estado="idle")
    voz = VozFalsa(hablando=True)

    def _calla():
        voz.hablando = False

    t0 = time.monotonic()
    asyncio.ensure_future(_tras(0.3, _calla))
    sigue = await esperar(g, voz)
    tardo = time.monotonic() - t0
    p.append(("con el estado ya en 'idle' pero la voz SONANDO, sigue cerrado",
              sigue is True and tardo > 0.25 and g.pausas(),
              f"espero {tardo:.2f}s a que dejara de sonar"))

    # Respiro tras la última sílaba: pygame da la voz por acabada antes de que el altavoz calle.
    # El margen se deduce del muestreo de 150 ms.
    muestreo = _gui._MUESTREO_DE_LA_PAUSA
    con_cola = tardo
    cola_real = _gui._COLA_TRAS_HABLAR
    _gui._COLA_TRAS_HABLAR = 0.0
    try:
        g2 = GuiFalsa(estado="idle")
        voz2 = VozFalsa(hablando=True)

        def _calla2():
            voz2.hablando = False

        t0 = time.monotonic()
        asyncio.ensure_future(_tras(0.3, _calla2))
        await esperar(g2, voz2)
        sin_cola = time.monotonic() - t0
    finally:
        _gui._COLA_TRAS_HABLAR = cola_real

    # El margen mínimo es `cola - un salto del muestreo`. Si esa cuenta da <= 0, el caso no
    # mide nada, y el test falla en vez de pasar en verde.
    minimo = cola_real - muestreo - 0.01      # los 10 ms, por el planificador
    assert minimo > 0, (
        f"este caso no puede medir nada: la cola ({cola_real*1000:.0f} ms) no "
        f"supera al muestreo ({muestreo*1000:.0f} ms). Sube la cola arriba.")
    p.append(("y espera un respiro extra despues de callarse",
              con_cola - sin_cola >= minimo,
              f"con cola {con_cola:.3f}s, sin cola {sin_cola:.3f}s "
              f"-> {(con_cola - sin_cola)*1000:.0f} ms de mas "
              f"(la cola son {cola_real*1000:.0f} ms; el minimo, "
              f"{minimo*1000:.0f}, sale de descontar el muestreo de "
              f"{muestreo*1000:.0f} ms)"))

    g = GuiFalsa(estado="thinking")

    def _apaga():
        g._escuchando = False

    asyncio.ensure_future(_tras(0.2, _apaga))
    t0 = time.monotonic()
    sigue = await esperar(g, VozFalsa())
    p.append(("si apagas el microfono mientras espera, se entera y sale",
              sigue is False and time.monotonic() - t0 < 0.6,
              f"devolvio {sigue} en {time.monotonic() - t0:.2f}s"))

    # Freno ante un turno que nunca cierra: sin él, un fallo a mitad de turno deja el
    # micrófono cerrado para siempre.
    g = GuiFalsa(estado="thinking")
    t0 = time.monotonic()
    try:
        sigue = await asyncio.wait_for(esperar(g, VozFalsa()),
                                       _gui._TOPE_DE_LA_PAUSA + 3)
    except asyncio.TimeoutError:
        sigue = "se colgo"
    tardo = time.monotonic() - t0
    p.append(("un turno que nunca cierra NO deja el microfono muerto",
              sigue is True and tardo < _gui._TOPE_DE_LA_PAUSA + 0.4,
              f"se reabrio solo a los {tardo:.2f}s (tope {_gui._TOPE_DE_LA_PAUSA})"
              if sigue is True else f"devolvio {sigue!r} tras {tardo:.2f}s"))

    # Entre `put_nowait` y el estado 'thinking' pasa un instante: sin esperar, el micrófono se
    # reabriría ahí y oiría el eco.
    g = GuiFalsa(estado="idle", acabo_de_hablarle=True)
    t0 = time.monotonic()
    sigue = await esperar(g, VozFalsa())
    tardo = time.monotonic() - t0
    p.append(("tras mandarle una frase, no se reabre en el hueco de arranque",
              sigue is True and tardo >= _gui._ARRANQUE_DEL_TURNO * 0.9,
              f"aguanto {tardo:.2f}s (arranque {_gui._ARRANQUE_DEL_TURNO})"))
    p.append(("y la marca se consume: no se espera dos veces por lo mismo",
              g._acabo_de_hablarle is False, str(g._acabo_de_hablarle)))

    # Se mira solo el cuerpo de `_bucle_escucha`: el fichero tiene otros `put_nowait(`,
    # como el de la caja de texto del panel.
    lineas = _cuerpo_del_metodo(FUENTE_PY, "async def _bucle_escucha")
    try:
        i_espera = next(n for n, l in enumerate(lineas)
                        if "_esperar_a_que_atlas_termine(voz)" in l)
        # Se comprueba el orden de las llamadas, no el nombre de los argumentos: con el nombre
        # fijado, la comprobación se rompería por un renombrado.
        i_oir = next(n for n, l in enumerate(lineas)
                     if "escuchar_una_frase_async(" in l)
        antes = i_espera < i_oir
    except StopIteration:
        antes = False
    p.append(("el bucle espera ANTES de ponerse a oir, no despues",
              antes, "core/web_server.py · _bucle_escucha"))

    # No se fija el argumento de `put_nowait(`: la entrega puede estar en `entregar`.
    # Lo vigilado: al enviar se marca `_acabo_de_hablarle = True`.
    try:
        i_cola = next(n for n, l in enumerate(lineas) if "input_queue.put_nowait(" in l)
        marca = any("_acabo_de_hablarle = True" in l for l in lineas[i_cola:i_cola + 5])
    except StopIteration:
        marca = False
    p.append(("y al mandarle una frase se anota que hay turno en marcha",
              marca, "junto al put_nowait, dentro de _bucle_escucha"))

    # Comprueba que `web/panel.html` tiene `setMicPausado()` y sus dos reglas CSS.
    p.append(("la interfaz tiene con que pintar la pausa",
              "function setMicPausado(" in FUENTE_PANEL
              and ".atlas-mic-icon.mic-pausado" in FUENTE_PANEL,
              "setMicPausado() + regla CSS"))
    # Las dos reglas CSS tienen la misma especificidad: la de pausa debe ir después de la de
    # escuchando, o no gana.
    p.append(("la regla de la pausa va DESPUES de la de escuchando (si no, no gana)",
              FUENTE_PANEL.index(".atlas-mic-icon.mic-pausado")
              > FUENTE_PANEL.index(".atlas-mic-icon.mic-activo"),
              "mic-activo -> mic-pausado"))
    p.append(("apagar el microfono deshace tambien la pausa",
              "setMicPausado(false); cerrarDictado();" in FUENTE_PANEL,
              "setMicEstado(false)"))

    print("=" * 68)

    # Estado 'idle' con la voz aún sintetizando: `hablando` es False durante la síntesis,
    # y mirarlo solo abriría el micrófono demasiado pronto.
    g = GuiFalsa(estado="idle")
    voz = VozFalsa(hablando=False, ocupada=True)

    def _empieza_a_sonar():
        voz.hablando = True

    def _termina():
        voz.hablando = False
        voz._ocupada = False

    t0 = time.monotonic()
    asyncio.ensure_future(_tras(0.2, _empieza_a_sonar))
    asyncio.ensure_future(_tras(0.5, _termina))
    sigue = await esperar(g, voz)
    tardo = time.monotonic() - t0
    p.append(("sintetizando (todavia sin sonar), el microfono NO se abre",
              sigue is True and tardo > 0.4,
              f"espero {tardo:.2f}s; con el criterio viejo habria abierto a los 0,00"))

    # Control: mirando solo `hablando`, ese mismo estado abre el micrófono de inmediato.
    g2 = GuiFalsa(estado="idle")
    t0 = time.monotonic()
    await esperar(g2, VozFalsa(hablando=False))      # `ocupada` sigue a `hablando`
    viejo = time.monotonic() - t0
    p.append(("el control reproduce el fallo: mirando solo `hablando`, abria ya",
              viejo < 0.15,
              f"{viejo * 1000:.0f} ms"))

    # Lo dicho mientras Atlas contesta.
    await caso_lo_dicho_no_se_borra(p)

    mal = 0
    for que, ok, det in p:
        mal += (not ok)
        print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + str(det))
    print("=" * 68)
    print(f"  {len(p) - mal}/{len(p)} bien")
    return 1 if mal else 0


raise SystemExit(asyncio.run(main()))
