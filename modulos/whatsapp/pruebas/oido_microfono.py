# -*- coding: utf-8 -*-
"""Banco del oído de la mesa: modelo, corte del turno y micro abierto a tiempo."""
from __future__ import annotations

import json
import os
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from core import oido as mod_oido        # noqa: E402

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


def _linea(texto: str, final: bool, indice: int = 0) -> str:
    """Una linea como las que manda el servicio de verdad."""
    return json.dumps({
        "result_index": indice,
        "result": [{"alternative": [{"transcript": texto}], "final": final}],
    })


def _oreja():
    """Una oreja sin red: solo se le dan lineas y se le pregunta el estado."""
    o = mod_oido.Oido.__new__(mod_oido.Oido)
    o.__init__()
    return o


def main() -> int:
    print("\nBanco del oido de la mesa")
    print("=" * 64)

    comprobar("El microfono NO usa el modelo de telefonia",
              mod_oido.MODELO_MICROFONO != "phone_call",
              f"micro={mod_oido.MODELO_MICROFONO!r}")
    comprobar("Y las llamadas SI lo usan, que para eso es",
              mod_oido.MODELO_LLAMADA == "phone_call",
              f"llamada={mod_oido.MODELO_LLAMADA!r}")

    fuente = open(os.path.join(RAIZ, "core", "listen.py"), encoding="utf-8").read()
    comprobar("El microfono pide su modelo al abrir la oreja",
              "MODELO_MICROFONO" in fuente,
              "listen.py pasa el modelo" if "MODELO_MICROFONO" in fuente
              else "SE QUEDA CON EL DE LAS LLAMADAS")

    # Un punto final sobre una palabra no cierra el turno.
    o = _oreja()
    o.procesar_linea(_linea("qué", final=True))
    comprobar("Una palabra suelta con punto NO cierra el turno",
              not o.frase_cerrada, f"texto={o.texto()!r} cerrada={o.frase_cerrada}")

    o = _oreja()
    o.procesar_linea(_linea("estoy", final=True))
    comprobar("Tampoco 'estoy' (el otro caso del log)",
              not o.frase_cerrada, f"texto={o.texto()!r} cerrada={o.frase_cerrada}")

    o = _oreja()
    o.procesar_linea(_linea("qué estás haciendo", final=True))
    comprobar("Una frase de verdad SI cierra, como antes",
              o.frase_cerrada, f"texto={o.texto()!r} cerrada={o.frase_cerrada}")

    # Lo dicho después se sigue acumulando: lo que cuenta es cuándo se cierra el turno.
    o = _oreja()
    o.procesar_linea(_linea("qué", final=False))
    o.procesar_linea(_linea("qué estás haciendo", final=True))
    comprobar("Lo que se dice despues se sigue juntando",
              "haciendo" in o.texto(), f"texto={o.texto()!r}")

    comprobar("El umbral es configurable, no un numero pegado",
              mod_oido.PALABRAS_PARA_CREERSE_EL_PUNTO >= 2,
              f"hacen falta {mod_oido.PALABRAS_PARA_CREERSE_EL_PUNTO} palabras "
              f"(ATLAS_VOZ_PALABRAS_PARA_CERRAR)")

    # El micrófono se abre antes de que Atlas calle del todo.
    from core.voice import VozAtlas

    class _VozFalsa(VozAtlas):
        def __init__(self, hablando, pendiente):
            self._hablando = hablando
            self._audio_pendiente = pendiente

        @property
        def hablando(self):
            return self._hablando

    comprobar("Con mucha voz por delante, el micro NO se abre",
              not _VozFalsa(True, 9.0).por_terminar(2.0), "quedan 9 s")
    comprobar("Faltando poco, SI se abre",
              _VozFalsa(True, 1.2).por_terminar(2.0), "quedan 1,2 s")
    comprobar("Y si no esta hablando, no hay nada que esperar",
              not _VozFalsa(False, 0.0).por_terminar(2.0), "callada")

    # El portero del micrófono (en core/web_server.py) debe usar el margen de
    # `por_terminar()` de core/voice.py: si nadie lo consulta, no tiene efecto.
    portero = open(os.path.join(RAIZ, "core", "web_server.py"),
                   encoding="utf-8").read()
    comprobar("El portero del microfono usa ese margen",
              "_MARGEN_PARA_REABRIR" in portero and "por_terminar" in portero,
              "abre sin esperar al silencio absoluto")
    comprobar("Y el eco de la propia Atlas se sigue descartando",
              "parece_eco" in portero,
              "si no, se contestaria a si misma al abrir antes")

    la_antesala_no_pierde_audio()
    no_escucharse_a_si_misma()

    print()
    print(f"{bien}/{bien + mal} bien.")
    return 1 if mal else 0


def no_escucharse_a_si_misma():
    """Un dispositivo de bucle, como «Mezcla estéreo», no debe ser el micrófono de Atlas.

    PortAudio entrega los nombres en UTF-8 leído como latin-1: se reparan antes de comparar.
    """
    from core import listen as _l

    print()
    print("  -- que no se oiga a si misma --")

    # Nombres escritos a mano.
    for nombre, esperado in (
        ("Mezcla estéreo (Realtek Audio)", True),
        ("Stereo Mix (Realtek(R) Audio)", True),
        ("What U Hear (Sound Blaster)", True),
        ("Monitor of Built-in Audio", True),
        ("Micrófono (Realtek Audio)", False),
        ("Headset Microphone (Jabra)", False),
        ("Line In (Realtek Audio)", False),
    ):
        comprobar(f"{'bucle' if esperado else 'microfono'}: {nombre[:34]}",
                  _l.es_un_bucle(nombre) is esperado)

    # Nombres tal como llegan, mal decodificados.
    comprobar("El nombre estropeado se repara",
              _l.arreglar_el_nombre("Mezcla estÃ©reo (Realtek Audio)")
              == "Mezcla estéreo (Realtek Audio)",
              "'Mezcla estÃ©reo' -> 'Mezcla estéreo'")
    comprobar("Y asi SI se reconoce el bucle tal como llega",
              _l.es_un_bucle("Mezcla estÃ©reo (Realtek Audio)"),
              "sin esto, la deteccion acertaba a mano y fallaba en la maquina")
    comprobar("Un nombre sano no se toca",
              _l.arreglar_el_nombre("Headset Microphone (Jabra)")
              == "Headset Microphone (Jabra)")

    # Los enrutadores del sistema no cuentan como micrófono.
    comprobar("El asignador de Microsoft no cuenta como microfono",
              _l._es_virtual("Asignador de sonido Microsoft - Input"),
              "reenvia al predeterminado: seria volver al bucle dando un rodeo")
    comprobar("Ni el controlador primario de captura",
              _l._es_virtual("Controlador primario de captura de sonido"))

    dispositivos = _l.microfonos_disponibles()
    if not dispositivos:
        print("         (sin dispositivos de entrada: no se puede probar la eleccion)")
        return
    utiles = [m for m in dispositivos
              if not _l.es_un_bucle(m["nombre"]) and not _l._es_virtual(m["nombre"])]
    elegido = next((m for m in utiles if _l._suena_a_microfono(m["nombre"])),
                   utiles[0] if utiles else None)
    if elegido is not None:
        comprobar("Lo que se elegiria aqui no es un bucle",
                  not _l.es_un_bucle(elegido["nombre"]),
                  f"{elegido['nombre']}")
    else:
        print("         (esta maquina solo tiene bucles: nada que elegir)")



def la_antesala_no_pierde_audio():
    """Lo dicho al pulsar el micrófono no se pierde: la antesala graba mientras Google abre la
    sesión.
    """
    import threading
    import time as _t
    from core import listen as _l
    from core import oido as _o

    entregados = []

    class _OrejaLenta:
        """Simula una sesión que tarda en abrir y anota los trozos que recibe."""
        abierto = False
        error = ""

        def __init__(self, *a, **kw):
            pass

        def abrir(self):
            _t.sleep(0.5)
            self.abierto = True
            return True

        def oir(self, pcm):
            entregados.append(pcm)
            return False

        def texto(self):
            return ""

        def reiniciar(self):
            pass

        def cerrar(self):
            self.abierto = False

    class _Flujo:
        """Un microfono que entrega un trozo numerado cada 100 ms."""
        def __init__(self):
            self.n = 0

        def read(self, cuantas, exception_on_overflow=True):
            _t.sleep(0.1)
            self.n += 1
            return bytes([self.n % 256]) * (cuantas * 2)

        def get_read_available(self):
            return 0

        def stop_stream(self):
            pass

        def close(self):
            pass

    oido = _l.OidoAtlas()
    oido.motor = "google"
    oido._oreja = None
    oido._abrir = lambda: _Flujo()

    oreja_real = _o.Oido
    _o.Oido = _OrejaLenta
    # Corta enseguida: solo importa lo que llega antes de escuchar.
    hilo = threading.Thread(target=lambda: (_t.sleep(1.0), oido.detener()), daemon=True)
    hilo.start()
    try:
        oido.escuchar_una_frase()
    except Exception:
        pass
    finally:
        _o.Oido = oreja_real

    # Mientras se abre la sesión, el micrófono ya entrega trozos: deben llegar antes
    # de que empiece a escuchar.
    comprobar("El microfono graba mientras se abre la sesion",
              len(entregados) >= 3,
              f"{len(entregados)} trozo(s) entregados; con el orden viejo: 0")
    comprobar("Y la antesala tiene tope, no crece sin freno",
              _l.TROZOS_DE_ANTESALA <= 40,
              f"{_l.TROZOS_DE_ANTESALA} trozos = {_l.TROZOS_DE_ANTESALA * 100} ms")

    # Busca la llamada `self._abrir()`, no la línea entera: un renombrado de la
    # variable no debe romper el banco.
    fuente = open(os.path.join(RAIZ, "core", "listen.py"), encoding="utf-8").read()
    i_micro = fuente.index("= self._abrir()")
    i_sesion = fuente.index("hilo = threading.Thread(target=_abrir_la_sesion")
    comprobar("El microfono se abre ANTES que la sesion",
              i_micro < i_sesion,
              "ese orden es todo el arreglo")

if __name__ == "__main__":
    sys.exit(main())
