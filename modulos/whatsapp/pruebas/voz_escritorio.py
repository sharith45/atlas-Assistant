# -*- coding: utf-8 -*-
"""Banco de la voz del escritorio: VozAtlas sin red ni altavoz."""
from __future__ import annotations

import asyncio
import os
import re
import sys
import time
import types

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from core import voice                                          # noqa: E402
from core.voice import (CARACTERES_POR_SEGUNDO, LARGO_PRIMER_TROZO,   # noqa: E402
                        MIN_PRIMER_TROZO, VozAtlas, limpiar_para_voz)

# Valores de producción, guardados antes de tocar nada.
# La cabecera los imprime: el banco baja el tope a `TOPE_CORTO` para la prueba.
COBERTURA_REAL = voice.MS_ANTES_DE_DUPLICAR
TOPE_REAL = voice.SEGUNDOS_MAXIMOS_SINTESIS

# Demora de una conexión atascada, el caso que la cobertura debe cubrir.
DEMORA_ATASCADA = 3.0
# Demora de la conexión de cobertura, la que llega bien.
DEMORA_RAPIDA = 0.2
# Una conexión que no responde nunca: sin tope, colgaría el turno entero.
NUNCA_VUELVE = 30.0

# Tope de tiempo del banco; en producción es `TOPE_REAL`.
# Se acorta porque la prueba espera el tope entero.
TOPE_CORTO = 2.0
# Margen que se tolera por encima del tope: es tiempo de bucle de eventos
# y de cancelar tareas, no de red.
MARGEN_DEL_TOPE = 0.6

# Texto suelto al final de un turno. Es largo a propósito: si el depósito
# no lo cuenta, `por_terminar()` da 0 s con el texto aún por sonar.
RESTO_SUELTO = ("y con eso te dejo listo el resumen de la semana, "
                "que ya lo tienes en la carpeta de siempre")

bien = 0
mal = 0


def comprobar(nombre: str, condicion: bool, detalle: str = "") -> None:
    global bien, mal
    if condicion:
        bien += 1
        print(f"  [OK  ] {nombre}" + (f" -> {detalle}" if detalle else ""))
    else:
        mal += 1
        print(f"  [FALLA] {nombre}")
        if detalle:
            print(f"          -> {detalle}")


class VozQueSuena(VozAtlas):
    """Como `VozAtlas`, pero que siempre se cree sonando: `hablando` consulta a pygame, apagado
    aquí. Sin ello, `por_terminar()` devolvería False por el motivo equivocado.
    """

    @property
    def hablando(self) -> bool:
        return True


def _voz_de_mentira(guion=((0.05, True),), clase=VozAtlas):
    """Una `VozAtlas` sin red ni altavoz. `guion` lista `(demora, ¿devuelve audio?)`, una entrada
    por conexión abierta, en orden.
    """
    estado = {"abiertas": 0, "vivas": 0, "textos": []}

    class ComunicaDeMentira:
        # Misma firma que la real: `_una_pasada` pasa rate y pitch; `calentar`, ninguno.
        def __init__(self, texto, voz=None, rate=None, pitch=None, **_otros):
            self.texto = texto

        async def stream(self):
            n = estado["abiertas"]
            estado["abiertas"] += 1
            estado["vivas"] += 1
            estado["textos"].append(self.texto)
            demora, con_audio = guion[min(n, len(guion) - 1)]
            try:
                await asyncio.sleep(demora)
                if con_audio:
                    yield {"type": "audio", "data": self.texto.encode("utf-8")}
            finally:
                # Se descuenta también si la tarea se cancela durante el sleep, como hace
                # `_sintetizar` con la conexión que pierde la carrera.
                estado["vivas"] -= 1

    voice.edge_tts = types.SimpleNamespace(Communicate=ComunicaDeMentira)
    voice.HAY_EDGE = True
    # Con `HAY_PYGAME` a False, `_abrir_mezclador` no abre nada y `_reproducir`
    # no suena: el banco no compite por el altavoz.
    voice.HAY_PYGAME = False

    v = clase(voz="voz-de-mentira")
    # `activa` depende de `HAY_EDGE` y `HAY_PYGAME`; se fija a mano porque lo
    # que se prueba es la síntesis, no el altavoz.
    v.activa = True
    return v, estado


def _ajustar(cobertura_ms: int, tope_s: float) -> None:
    """Los dos números que gobiernan `_sintetizar`, puestos por caso."""
    voice.MS_ANTES_DE_DUPLICAR = cobertura_ms
    voice.SEGUNDOS_MAXIMOS_SINTESIS = tope_s


def _turno_sin_bucles(voz: VozAtlas) -> None:
    """Abre el turno como `iniciar_turno`, sin los dos bucles. Con ellos en marcha,
    `_audio_pendiente` vuelve a cero solo y la suma no se observa.
    """
    voz._detenido.clear()
    voz._pendiente = ""
    voz._dicho_reciente = ""
    voz._primero = True
    voz._algo_encolado = False
    voz._audio_pendiente = 0.0
    voz._ya_sono = False
    voz._t0 = time.time()
    voz._cola = asyncio.Queue()
    voz._cola_audio = asyncio.Queue()
    # `cerrar_turno` espera a estas dos tareas; en None se las salta.
    voz._sintetizador = None
    voz._reproductor = None


def _segundos_de(texto: str) -> float:
    """Los segundos de voz que el código le atribuye a un texto ya limpio."""
    return len(limpiar_para_voz(texto)) / CARACTERES_POR_SEGUNDO


async def _pedir(voz: VozAtlas, texto: str = "hola Sharith"):
    """Pide un trozo; devuelve `(audio, error, segundos)`. Captura lo que lanza `_sintetizar` al
    rendirse, para que el fallo quede marcado.
    """
    t0 = time.perf_counter()
    try:
        return await voz._sintetizar(texto), None, time.perf_counter() - t0
    except Exception as e:
        return b"", e, time.perf_counter() - t0


# Tope de tiempo.

async def _el_tope_corta() -> None:
    print("\n  1. EL TOPE DE TIEMPO CORTA")
    _ajustar(COBERTURA_REAL, TOPE_CORTO)
    voz, estado = _voz_de_mentira([(NUNCA_VUELVE, True)])

    _audio, error, tardo = await _pedir(voz, "una frase cualquiera")

    comprobar("Una conexión que no vuelve nunca no cuelga el turno",
              error is not None and tardo < TOPE_CORTO + MARGEN_DEL_TOPE,
              f"lanzó {type(error).__name__} a los {tardo*1000:.0f} ms "
              f"(tope {TOPE_CORTO:.1f}s; sin tope se esperaban hasta 60 s)")
    comprobar("Y no corta ANTES de tiempo por otro motivo",
              tardo >= TOPE_CORTO * 0.9,
              f"{tardo*1000:.0f} ms frente al tope de {TOPE_CORTO*1000:.0f} ms")
    comprobar("El error dice que fue el tiempo, no otra cosa",
              isinstance(error, TimeoutError), f"{type(error).__name__}: {error}")

    await asyncio.sleep(0.1)
    comprobar("Y al cortar no deja conexiones girando",
              estado["vivas"] == 0,
              f"{estado['vivas']} viva(s) de {estado['abiertas']} abierta(s)")


# Petición duplicada y su control.

async def _la_peticion_duplicada() -> None:
    print("\n  2. LA PETICIÓN DUPLICADA (y su control)")
    print(f"     La primera conexión tarda {DEMORA_ATASCADA:.1f}s; "
          f"la segunda, {DEMORA_RAPIDA:.1f}s.")

    # Control: con la cobertura apagada, la petición espera a que el intento
    # falle del todo. Si no tarda los 3 s, la prueba no mide la cobertura.
    _ajustar(0, 8.0)
    voz_a, estado_a = _voz_de_mentira([(DEMORA_ATASCADA, True), (DEMORA_RAPIDA, True)])
    audio_a, _error_a, tardo_a = await _pedir(voz_a)

    comprobar("CONTROL: con la cobertura apagada se comen los 3 s enteros",
              bool(audio_a) and tardo_a >= DEMORA_ATASCADA * 0.95
              and estado_a["abiertas"] == 1,
              f"{tardo_a*1000:.0f} ms con {estado_a['abiertas']} conexión(es)")

    # Cobertura de producción.
    _ajustar(COBERTURA_REAL, 8.0)
    voz_b, estado_b = _voz_de_mentira([(DEMORA_ATASCADA, True), (DEMORA_RAPIDA, True)])
    audio_b, _error_b, tardo_b = await _pedir(voz_b)

    esperado = COBERTURA_REAL / 1000.0 + DEMORA_RAPIDA
    comprobar("Con la cobertura puesta gana la segunda conexión",
              bool(audio_b) and tardo_b < DEMORA_ATASCADA * 0.7,
              f"{tardo_b*1000:.0f} ms (lo previsible: {esperado*1000:.0f} ms = "
              f"cobertura {COBERTURA_REAL} ms + {DEMORA_RAPIDA*1000:.0f} ms)")
    comprobar("Devuelve poco más de lo que dura la cobertura",
              tardo_b < esperado + 0.5,
              f"{tardo_b*1000:.0f} ms frente a {esperado*1000:.0f} ms previstos")
    comprobar("Se abre la SEGUNDA conexión, no una tercera",
              estado_b["abiertas"] == 2, f"{estado_b['abiertas']} conexión(es)")
    comprobar("Y las dos piden el mismo texto",
              len(set(estado_b["textos"])) == 1, f"{estado_b['textos']}")
    comprobar("La diferencia entre control y cobertura es real",
              tardo_a > tardo_b * 1.8,
              f"{tardo_a*1000:.0f} ms sin cobertura frente a {tardo_b*1000:.0f} ms con "
              f"({tardo_a/max(tardo_b, 1e-6):.1f}x)")

    # Cancelar la conexión que pierde la carrera: viva, cuesta una conexión a Microsoft por trozo y
    # deja 'Task exception was never retrieved'.
    print("\n  3. NO QUEDAN CONEXIONES SUELTAS")
    await asyncio.sleep(0.15)
    comprobar("La que pierde la carrera se cancela",
              estado_b["vivas"] == 0,
              f"{estado_b['vivas']} viva(s) de {estado_b['abiertas']} abierta(s)")

    # Confirma que la conexión perdedora seguiría dormida si no se cancelara.
    comprobar("Y el cero no es de regalo: la perdedora aún no había terminado",
              tardo_b < DEMORA_ATASCADA,
              f"se devolvió a los {tardo_b*1000:.0f} ms y la otra dormía "
              f"{DEMORA_ATASCADA*1000:.0f} ms")

    sueltas = [t for t in asyncio.all_tasks()
               if not t.done() and t is not asyncio.current_task()]
    comprobar("Ni tareas del sintetizador dando vueltas",
              len(sueltas) == 0, f"{len(sueltas)} tarea(s) vivas")


# Reintento de respuesta muda.

async def _el_reintento_sigue_vivo() -> None:
    print("\n  4. EL REINTENTO SIGUE VIVO")
    _ajustar(COBERTURA_REAL, 8.0)

    # Caso `NoAudioReceived`: la conexión responde sin error pero con audio vacío
    # (b""). Sin reintento, ese trozo queda mudo.
    voz, estado = _voz_de_mentira([(0.05, False), (0.05, True)])
    audio, error, tardo = await _pedir(voz, "buenas tardes")

    comprobar("Si la primera vuelve muda, se reintenta y suena la segunda",
              audio == b"buenas tardes" and estado["abiertas"] == 2,
              f"{estado['abiertas']} conexión(es) en {tardo*1000:.0f} ms, "
              f"audio={len(audio)} bytes"
              + (f", se rindió con {type(error).__name__}" if error else ""))
    comprobar("El reintento no espera al tope: es rápido",
              tardo < 1.0, f"{tardo*1000:.0f} ms")

    voz2, estado2 = _voz_de_mentira([(0.05, False)])
    _audio2, error, tardo2 = await _pedir(voz2, "buenas tardes")
    comprobar("Si todas vuelven mudas se rinde, no reintenta sin fin",
              error is not None and estado2["abiertas"] == voice.MAX_INTENTOS
              and tardo2 < 1.5,
              f"{estado2['abiertas']} intento(s) (tope {voice.MAX_INTENTOS}) "
              f"en {tardo2*1000:.0f} ms, {type(error).__name__}")


# Depósito de audio pendiente.

async def _el_deposito_se_cuenta() -> None:
    print("\n  5. EL DEPÓSITO SE CUENTA EN TODOS LOS CAMINOS")
    voz, _ = _voz_de_mentira(clase=VozQueSuena)

    # `alimentar` suma al depósito. Sirve de referencia: si este caso diera cero,
    # la prueba estaría mal.
    _turno_sin_bucles(voz)
    await voz.alimentar("Ya te dejé lista la landing page. "
                        "Le puse el formulario de contacto que pediste.")
    comprobar("PATRÓN: `alimentar` suma al depósito (esto ya era así)",
              voz._audio_pendiente > 0,
              f"{voz._audio_pendiente:.2f}s tras alimentar")

    # `cerrar_turno` suma el texto pendiente: el reproductor resta al sonar, y sin esa suma el
    # depósito llegaría a cero con audio por sonar.
    _turno_sin_bucles(voz)
    voz._pendiente = RESTO_SUELTO
    await voz.cerrar_turno()
    previsto = _segundos_de(RESTO_SUELTO)
    comprobar("`cerrar_turno` suma lo que quedaba suelto",
              abs(voz._audio_pendiente - previsto) < 0.01,
              f"{voz._audio_pendiente:.2f}s contados, {previsto:.2f}s previstos "
              f"({len(limpiar_para_voz(RESTO_SUELTO))} caracteres)")

    comprobar("Y con eso `por_terminar` ya no dice que no queda nada",
              not voz.por_terminar(margen=2.0),
              f"quedan {voz._audio_pendiente:.2f}s, margen 2.00s")

    # Control: con el depósito en cero, el micrófono se abriría con audio aún por
    # sonar.
    voz._audio_pendiente = 0.0
    comprobar("CONTROL: con el depósito en cero se reabría el micrófono",
              voz.por_terminar(margen=2.0),
              "por_terminar() = True con el mismo trozo por sonar")

    # `asegurar_dicho` dice el texto si el streaming no entregó nada; ese texto también debe
    # contarse en el depósito.
    _turno_sin_bucles(voz)
    final = ("El informe ya está en la carpeta compartida, "
             "con los tres gráficos que faltaban.")
    await voz.asegurar_dicho(final)
    previsto = _segundos_de(final)
    comprobar("`asegurar_dicho` suma la respuesta que rescata",
              abs(voz._audio_pendiente - previsto) < 0.01,
              f"{voz._audio_pendiente:.2f}s contados, {previsto:.2f}s previstos")

    _turno_sin_bucles(voz)
    await voz.alimentar("Listo, ya está hecho. ")
    antes = voz._audio_pendiente
    await voz.asegurar_dicho("Listo, ya está hecho.")
    comprobar("Y no suma dos veces si el turno ya había dicho algo",
              abs(voz._audio_pendiente - antes) < 0.001,
              f"{antes:.2f}s antes, {voz._audio_pendiente:.2f}s después")


# Dónde corta el troceador de texto.

def _donde_corta() -> None:
    print("\n  6. `_FIN_DE_FRASE` CORTA DONDE DEBE")
    # Control con la regla antigua, que exigía un espacio tras la puntuación: un
    # fragmento que acaba en punto no tenía corte.
    vieja = re.compile(r"[.!?…:;,]['\"»)\]]?\s")

    saludo = "Hola, Sharith."
    nuevos = list(voice._FIN_DE_FRASE.finditer(saludo))
    viejos = list(vieja.finditer(saludo))

    comprobar("CONTROL: la regla vieja no veía el punto final sin espacio",
              len(viejos) == 1 and viejos[-1].end() < len(saludo),
              f"la vieja acaba en {viejos[-1].end() if viejos else None} "
              f"de {len(saludo)} caracteres")
    comprobar("Ahora corta en el punto final aunque no haya espacio detrás",
              bool(nuevos) and nuevos[-1].end() == len(saludo),
              f"corte en {nuevos[-1].end() if nuevos else None} "
              f"de {len(saludo)} ({saludo!r})")
    comprobar("Y sigue cortando en la coma",
              bool(nuevos) and nuevos[0].end() == 6,
              f"primer corte en {nuevos[0].end() if nuevos else None} "
              f"-> {saludo[:nuevos[0].end()]!r}")

    # El saludo entero es un trozo y se sintetiza al llegar. Sin ese corte, se
    # fundiría con el texto siguiente y la voz tardaría en arrancar.
    corte = VozAtlas._buscar_corte(saludo, LARGO_PRIMER_TROZO, primero=True)
    comprobar("El saludo entero sale ya como primer trozo",
              corte == len(saludo),
              f"corte en {corte} de {len(saludo)} (mínimo {MIN_PRIMER_TROZO})")

    # Una coma también sirve de corte si no hay ningún punto; sin ella el párrafo
    # esperaría al tope de tiempo.
    sin_puntos = "Te cuento lo que pasó ayer, con el informe que mandaste el jueves"
    corte_coma = VozAtlas._buscar_corte(sin_puntos, 30)
    comprobar("Sin ningún punto, la coma vale como corte",
              corte_coma > 0 and sin_puntos[corte_coma - 2] == ",",
              f"corte en {corte_coma} -> {sin_puntos[:corte_coma]!r}")


def _lo_que_no_se_dice() -> None:
    """Las direcciones se callan, pero sin llevarse la frase por delante."""
    print("\n  7. LAS DIRECCIONES SE CALLAN SIN COMERSE LA PUNTUACIÓN")
    # El patrón no debe acabar en `\S+`: la dirección se tragaría el punto pegado.
    con_punto = "Lo tienes en https://x.com. Y ademas hay mas."
    comprobar("El punto de detrás del enlace se queda, y sin hueco delante",
              limpiar_para_voz(con_punto) == "Lo tienes en. Y ademas hay mas.",
              repr(limpiar_para_voz(con_punto)))
    ruta = "El informe esta en file:///C:/tmp/a.pdf. Miralo luego."
    comprobar("Y con una ruta de fichero, igual",
              limpiar_para_voz(ruta) == "El informe esta en. Miralo luego.",
              repr(limpiar_para_voz(ruta)))
    comprobar("`file://` y `https://` se siguen callando enteros",
              "file:" not in limpiar_para_voz("Abre file:///C:/tmp/a.pdf y me cuentas")
              and "http" not in limpiar_para_voz("Mira https://x.com y dime"),
              repr(limpiar_para_voz("Abre file:///C:/tmp/a.pdf y me cuentas")))
    # Un salto de línea delante del enlace cuenta como punto, así que el espacio
    # previo no se quita: con `\s*` las frases se pegaban.
    comprobar("Un salto de línea delante del enlace sigue siendo un punto",
              limpiar_para_voz("Uno\nhttps://x.com dos") == "Uno. dos",
              repr(limpiar_para_voz("Uno\nhttps://x.com dos")))


def _la_ventana_del_margen() -> None:
    """El depósito baja mientras suena, no de golpe al final: si saltara a cero sin pasar por la
    ventana del margen, `por_terminar()` nunca daría True.
    """
    import time as _t
    import core.voice as _v

    class _Musica:
        """Dice que suena, y cuánto lleva sonando este trozo."""
        def __init__(self):
            self.t0 = _t.time()
            self.vivo = True

        def get_busy(self):
            return self.vivo

        def get_pos(self):
            return int((_t.time() - self.t0) * 1000)

    musica = _Musica()
    real = _v.pygame
    _v.pygame = type("m", (), {"mixer": type("x", (), {"music": musica})})
    try:
        voz = _v.VozAtlas()
        voz._mezclador_listo = True
        voz._audio_pendiente = 6.0  # un trozo de 6 s empezando a sonar

        # Compara con el criterio antiguo (`_audio_pendiente <= margen`); este debe fallar siempre,
        # o la prueba no dice nada.
        viejo, nuevo = 0, 0
        for transcurrido in (0.0, 1.0, 2.0, 3.0, 4.0, 4.5, 5.0, 5.5):
            musica.t0 = _t.time() - transcurrido
            if voz._audio_pendiente <= 2.0:
                viejo += 1
            if voz.por_terminar(2.0):
                nuevo += 1

        comprobar("El control reproduce el fallo: con el criterio viejo, nunca",
                  viejo == 0,
                  "`_audio_pendiente` se queda en 6.00s todo el trozo")
        comprobar("Y ahora sí hay ventana antes de que calle",
                  nuevo >= 3,
                  f"{nuevo} de 8 instantes dentro del margen de 2 s")

        musica.t0 = _t.time() - 3.5
        antes = voz.por_terminar(2.0)
        musica.t0 = _t.time() - 4.5
        despues = voz.por_terminar(2.0)
        comprobar("La ventana se abre justo a falta de dos segundos",
                  (not antes) and despues,
                  "a los 3,5 s de un trozo de 6 s todavía no; a los 4,5 s sí")

        # Si no está sonando, no hay nada que anticipar.
        musica.vivo = False
        comprobar("Y con la voz callada no dice que esté por terminar",
                  not voz.por_terminar(2.0),
                  "`hablando` es False: el micrófono se abre por la otra vía")
    finally:
        _v.pygame = real


def _el_aire_muerto() -> None:
    """Comprueba el recorte del silencio de los bordes: ante cualquier duda debe devolver el audio
    tal cual.
    """
    import core.voice as _v

    # Formato desconocido, basura, y trozos diminutos: intacto.
    basura = b"no soy un mp3 ni de lejos" * 40
    comprobar("Con basura devuelve lo mismo, no revienta",
              _v.VozAtlas._sin_aire_muerto(basura) == basura)
    comprobar("Con un trozo diminuto ni lo intenta",
              _v.VozAtlas._sin_aire_muerto(b"\x00" * 100) == b"\x00" * 100)
    comprobar("Y con vacío, vacío", _v.VozAtlas._sin_aire_muerto(b"") == b"")

    antes = _v.RECORTAR_AIRE
    _v.RECORTAR_AIRE = False
    try:
        comprobar("Apagado con ATLAS_VOZ_RECORTAR=0, no toca nada",
                  _v.VozAtlas._sin_aire_muerto(basura) == basura,
                  "el mp3 sale como llegó")
    finally:
        _v.RECORTAR_AIRE = antes

    # Valores de formato de Edge TTS: con otro bitrate, el recorte cortaría mal. `_sin_aire_muerto`
    # comprueba el formato antes de tocar nada.
    comprobar("La trama es la del formato que entrega Edge TTS",
              _v.BYTES_POR_TRAMA == 288 and abs(_v.MS_POR_TRAMA - 48.0) < 0.01,
              "48 kbps constantes a 24 kHz = 288 bytes y 48 ms por trama")
    comprobar("Se comprueba el formato antes de cortar",
              "bit_rate != 48000" in open(
                  os.path.join(RAIZ, "core", "voice.py"), encoding="utf-8").read(),
              "con bitrate variable el byte no es proporcional al tiempo")
    comprobar("Se deja propina a los dos lados, no se corta a ras",
              _v.MS_DE_PROPINA >= 50,
              f"{_v.MS_DE_PROPINA:.0f} ms; cortar a ras se come la última palabra")

    fuente = open(os.path.join(RAIZ, "core", "voice.py"), encoding="utf-8").read()
    comprobar("Y hay un suelo: nunca deja menos de la cuarta parte",
              "len(mp3) // 4" in fuente,
              "si el cálculo se va, mejor el audio entero con su silencio")
    comprobar("El reproductor lo usa de verdad",
              "self._sin_aire_muerto(mp3)" in fuente)


def _los_bucles_de_usar_y_tirar() -> None:
    """Un bucle que se monta y se cierra no debe dejar conexiones vivas: cerrar el generador con
    `aclosing` y no salir del flujo con `break`. Una sola no basta.
    """
    import core.voice as _v

    fuente = open(os.path.join(RAIZ, "core", "voice.py"), encoding="utf-8").read()
    bucles = open(os.path.join(RAIZ, "core", "bucles.py"), encoding="utf-8").read()

    comprobar("Los generadores asíncronos se apagan antes de cerrar el bucle",
              "shutdown_asyncgens" in bucles,
              "`asyncio.run` lo hace solo; un bucle a mano, no")

    # Comprueba que `calentar` no sale del flujo con `break`.
    i = fuente.index("async def calentar")
    cuerpo = fuente[i:i + 2600]
    comprobar("El calentamiento NO sale del flujo con `break`",
              "async for _ in edge_tts.Communicate" in cuerpo
              and "break" not in cuerpo.split("async for _ in edge_tts")[1][:300],
              "medido: con break y aclosing seguía saliendo `Unclosed client "
              "session`; consumiéndolo entero, limpio")

    comprobar("Nadie fabrica bucles a mano en la voz",
              "new_event_loop" not in fuente,
              "todo va por core.bucles.correr")

    # `correr` debe funcionar también dentro de un bucle en marcha.
    from core.bucles import correr, hay_bucle_corriendo

    async def _diez():
        return 10

    # El banco corre dentro de un bucle (`main` es async): `correr` delega en otro hilo
    # con bucle propio, porque montar otro aquí lanzaría RuntimeError.
    comprobar("Sabe que ya está dentro de un bucle",
              hay_bucle_corriendo() is True,
              "`main` es async: si dijera que no, montaría un segundo bucle aquí")
    comprobar("Y aun así puede esperar a una corrutina, desde otro hilo",
              correr(_diez()) == 10,
              "es lo que hace el botón de probar la voz desde la interfaz")


async def main() -> int:
    print("\n  BANCO DE LA VOZ DEL ESCRITORIO (core/voice.py)")
    print("  " + "-" * 62)
    print(f"  En producción: cobertura {COBERTURA_REAL} ms, tope {TOPE_REAL:.0f}s, "
          f"{voice.SINTESIS_EN_VUELO} síntesis a la vez.")
    print(f"  Aquí el tope baja a {TOPE_CORTO:.1f}s para no esperarlo entero. "
          "Ni red ni altavoz.")

    await _el_tope_corta()
    await _la_peticion_duplicada()
    await _el_reintento_sigue_vivo()
    await _el_deposito_se_cuenta()
    _donde_corta()
    _lo_que_no_se_dice()
    _la_ventana_del_margen()
    _el_aire_muerto()
    _los_bucles_de_usar_y_tirar()

    print()
    print(f"  {bien}/{bien + mal} bien.")
    if mal:
        print("  La voz del escritorio tiene algo roto.")
        return 1
    print("  Todo en verde: la voz cubre, corta a tiempo y cuenta lo que encola.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
