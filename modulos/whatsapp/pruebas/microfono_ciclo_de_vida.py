# -*- coding: utf-8 -*-
"""Banco del ciclo de vida del micrófono: quién abre y quién cierra.

El flujo falso denuncia read() tras close() y lecturas concurrentes.
"""
from __future__ import annotations

import os
import sys
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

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
            print(f"         {detalle}")


# Micrófono falso.

MS_POR_TROZO = 0.012          # lo que "tarda" en llegar un trozo


class FlujoFalso:
    """Flujo de PyAudio que denuncia leer tras cerrar y leer desde dos hilos a la vez: los dos
    fallos de PortAudio.
    """

    def __init__(self, delitos: list, numero: int):
        self.numero = numero
        self._delitos = delitos
        self._cerrado = False
        self._dentro = 0
        self._candado = threading.Lock()
        self.lecturas = 0

    def _denunciar(self, que: str) -> None:
        self._delitos.append(f"flujo #{self.numero}: {que}")

    def read(self, n, exception_on_overflow=True):
        if self._cerrado:
            # Equivale en PortAudio a leer memoria ya liberada.
            self._denunciar("read() DESPUES de close()")
            return b"\x00\x00" * n
        with self._candado:
            self._dentro += 1
            if self._dentro > 1:
                self._denunciar("DOS hilos dentro de read() a la vez")
        try:
            time.sleep(MS_POR_TROZO)
            # Cerrar mientras se lee.
            if self._cerrado:
                self._denunciar("cerrado MIENTRAS estaba dentro de read()")
            self.lecturas += 1
            return b"\x00\x00" * n
        finally:
            with self._candado:
                self._dentro -= 1

    def get_read_available(self):
        return 0

    def stop_stream(self):
        if self._cerrado:
            self._denunciar("stop_stream() sobre un flujo ya cerrado")

    def close(self):
        if self._cerrado:
            self._denunciar("close() dos veces")
        self._cerrado = True

    @property
    def cerrado(self):
        return self._cerrado


class OrejaFalsa:
    """Simula la sesión con Google sin entregar texto: el bucle sigue escuchando hasta que se le
    pide parar.
    """
    abierto = True
    frase_cerrada = False
    palabras = 0

    def oir(self, pcm):
        return False

    def texto(self):
        return ""

    def reiniciar(self):
        pass

    def cerrar(self):
        pass


class VadFalso:
    def hay_voz(self, pcm):
        return None          # se cae al criterio de nivel, como sin modelo

    def reiniciar(self):
        pass

    def preparar(self):
        pass


# Versión anterior, como control.

class OidoDeAntes:
    """Control: ciclo de vida sin la corrección. Si no denuncia los usos ilegales, el banco no mide
    nada.
    """

    def __init__(self, abrir):
        self._abrir = abrir
        self._flujo = None
        self._parar = threading.Event()

    def escuchar_una_frase(self):
        self._parar.clear()
        self._flujo = self._abrir()  # pisa el de la otra
        try:
            while not self._parar.is_set():
                self._flujo.read(1600)  # relee self._flujo en cada vuelta
        except Exception:
            pass
        finally:
            self._cerrar_flujo()  # cierra el flujo ajeno o propio
        return ""

    def _cerrar_flujo(self):
        try:
            if self._flujo:
                self._flujo.stop_stream()
                self._flujo.close()
        except Exception:
            pass
        self._flujo = None

    def detener(self):
        self._parar.set()

    def cerrar(self):
        self.detener()
        self._cerrar_flujo()  # no espera al lector


# Utilidades

def _oido_de_hoy(delitos, flujos):
    """Un `OidoAtlas` de verdad, con el micrófono y la red sustituidos."""
    from core import listen

    oido = listen.OidoAtlas.__new__(listen.OidoAtlas)
    listen.OidoAtlas.__init__(oido, indice_dispositivo=None)
    oido.motor = "google"                 # ya "preparado": ni pyaudio ni red
    oido._oreja = OrejaFalsa()
    oido._vad = VadFalso()

    def abrir():
        f = FlujoFalso(delitos, len(flujos) + 1)
        flujos.append(f)
        return f

    oido._abrir = abrir
    return oido


def _en_un_hilo(fn):
    h = threading.Thread(target=fn, daemon=True)
    h.start()
    return h


# Dos escuchas solapadas.

def caso_solapadas():
    print("\n1) DOS ESCUCHAS A LA VEZ")
    print("   El bucle de la ventana no debería lanzar dos, pero un doble clic")
    print("   o una tarea que reabre el micrófono sí puede. Antes eso bastaba.")

    delitos, flujos = [], []

    def abrir_viejo():
        f = FlujoFalso(delitos, len(flujos) + 1)
        flujos.append(f)
        return f

    viejo = OidoDeAntes(abrir_viejo)
    h1 = _en_un_hilo(viejo.escuchar_una_frase)
    time.sleep(0.05)
    h2 = _en_un_hilo(viejo.escuchar_una_frase)
    time.sleep(0.15)
    viejo.detener()
    h1.join(timeout=2)
    h2.join(timeout=2)
    comprobar("el código de antes se delata al solaparse",
              bool(delitos),
              f"{len(delitos)} uso(s) ilegal(es): {delitos[0] if delitos else '-'}")

    delitos, flujos = [], []
    oido = _oido_de_hoy(delitos, flujos)
    salidas = []
    h1 = _en_un_hilo(lambda: salidas.append(("a", oido.escuchar_una_frase())))
    time.sleep(0.05)
    h2 = _en_un_hilo(lambda: salidas.append(("b", oido.escuchar_una_frase())))
    time.sleep(0.15)
    comprobar("la segunda escucha se retira sola",
              len(salidas) == 1,
              f"{len(salidas)} de las 2 volvió mientras la otra seguía")
    comprobar("no se abrió un segundo micrófono",
              len(flujos) == 1, f"{len(flujos)} flujo(s) abierto(s)")
    oido.detener()
    h1.join(timeout=2)
    h2.join(timeout=2)
    comprobar("hoy no hay ni un uso ilegal al solaparse",
              not delitos, "; ".join(delitos) or "ninguno")
    comprobar("el flujo queda cerrado al salir",
              all(f.cerrado for f in flujos))


def caso_cerrar_leyendo():
    print("\n2) CERRAR EL MICRÓFONO CON EL LECTOR DENTRO")
    print("   Es lo que hace la ventana al apagar la escucha: `_detener_escucha`")
    print("   llama a `cerrar()` desde un hilo aparte. Éste es el camino que")
    print("   mató al proceso el 26/08.")

    delitos, flujos = [], []

    def abrir_viejo():
        f = FlujoFalso(delitos, len(flujos) + 1)
        flujos.append(f)
        return f

    viejo = OidoDeAntes(abrir_viejo)
    h = _en_un_hilo(viejo.escuchar_una_frase)
    time.sleep(0.05)
    viejo.cerrar()  # desde este hilo, con el otro dentro de read()
    h.join(timeout=2)
    comprobar("el código de antes cierra por debajo del lector",
              bool(delitos),
              f"{len(delitos)} uso(s) ilegal(es): {delitos[0] if delitos else '-'}")

    delitos, flujos = [], []
    oido = _oido_de_hoy(delitos, flujos)
    # Se comprueba el orden y no el tiempo: cerrar() tiene que volver
    # después de que el lector salga.
    salio_el_lector = []

    def escuchar_y_apuntar():
        oido.escuchar_una_frase()
        salio_el_lector.append(time.perf_counter())

    h = _en_un_hilo(escuchar_y_apuntar)
    time.sleep(0.05)
    oido.cerrar()
    volvio_cerrar = time.perf_counter()
    h.join(timeout=2)
    comprobar("hoy `cerrar()` no toca el flujo ajeno",
              not delitos, "; ".join(delitos) or "ninguno")
    comprobar("`cerrar()` vuelve DESPUÉS de que el lector salió",
              bool(salio_el_lector) and salio_el_lector[0] <= volvio_cerrar,
              f"lector fuera {'antes' if salio_el_lector and salio_el_lector[0] <= volvio_cerrar else 'DESPUÉS'} "
              f"de volver cerrar()")
    comprobar("y el micrófono queda suelto",
              all(f.cerrado for f in flujos) and oido._flujo is None)


def caso_portaudio_compartido():
    print("\n3) APAGAR EL MICRÓFONO NO ES APAGAR PORTAUDIO")
    print("   `_pa_global` es el MISMO objeto para todo el proceso. `cerrar()`")
    print("   le hacía `terminate()` y dejaba la global apuntando a algo")
    print("   muerto: la escucha siguiente abría un flujo encima.")
    from core import listen

    class PaFalso:
        def __init__(self):
            self.apagado = False

        def terminate(self):
            self.apagado = True

    antes = listen._pa_global
    try:
        pa = PaFalso()
        listen._pa_global = pa
        delitos, flujos = [], []
        oido = _oido_de_hoy(delitos, flujos)
        oido.cerrar()
        comprobar("soltar el micrófono deja PortAudio en pie",
                  not pa.apagado)
        comprobar("y la global sigue siendo válida",
                  listen._pa_global is pa)

        listen.apagar_el_audio()
        comprobar("`apagar_el_audio()` sí lo apaga", pa.apagado)
        comprobar("y deja la global vacía, no apuntando a un muerto",
                  listen._pa_global is None)
        listen.apagar_el_audio()        # dos veces no debe reventar
        comprobar("apagarlo dos veces no revienta", True)
    finally:
        listen._pa_global = antes


# La ventana no cierra el proceso a la fuerza.

def _llamadas_de(funcion) -> set:
    """Devuelve los nombres que la función llama, sacados con AST.
    No se busca texto: un comentario con `terminate` daría falso positivo.
    """
    import ast
    import inspect
    import textwrap

    arbol = ast.parse(textwrap.dedent(inspect.getsource(funcion)))
    nombres = set()
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Call):
            continue
        f = nodo.func
        if isinstance(f, ast.Attribute):
            nombres.add(f.attr)
        elif isinstance(f, ast.Name):
            nombres.add(f.id)
    return nombres


def _citados_en(funcion) -> set:
    """Devuelve los atributos que la función nombra, se llamen o no. Hace falta junto a
    `_llamadas_de`: `_detener_escucha` pasa `oido.cerrar` como `target` sin llamarlo.
    """
    import ast
    import inspect
    import textwrap

    arbol = ast.parse(textwrap.dedent(inspect.getsource(funcion)))
    return {n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)}


def caso_ventana():
    print("\n4) LO QUE HACE LA VENTANA AL APAGAR EL MICRÓFONO")
    from core import web_server as gui, listen

    detener = _llamadas_de(gui.AtlasGUI._detener_escucha)
    comprobar("`_detener_escucha` no cierra el flujo por su cuenta",
              "close" not in detener and "_cerrar_flujo" not in detener,
              f"llama a: {sorted(detener)}")
    comprobar("le pide a `cerrar()` que se encargue",
              "cerrar" in _citados_en(gui.AtlasGUI._detener_escucha))

    cerrar = _llamadas_de(listen.OidoAtlas.cerrar)
    comprobar("`cerrar()` espera al lector antes de tocar nada",
              "wait" in cerrar, f"llama a: {sorted(cerrar)}")
    comprobar("`cerrar()` ya no apaga PortAudio",
              "terminate" not in cerrar)

    cierre = _llamadas_de(gui.AtlasGUI.closeEvent)
    comprobar("al cerrar Atlas sí se apaga PortAudio, una vez",
              "apagar_el_audio" in cierre)


def main() -> int:
    print("=" * 70)
    print("EL CICLO DE VIDA DEL MICRÓFONO")
    print("=" * 70)
    print("  Cada caso se mide contra el código de antes: si el control no se")
    print("  delata, el banco no está probando nada.")
    caso_solapadas()
    caso_cerrar_leyendo()
    caso_portaudio_compartido()
    caso_ventana()
    print()
    print("=" * 70)
    if mal:
        print(f"  {mal} MAL de {bien + mal}")
        return 1
    print(f"  todo bien ({bien} comprobaciones)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
