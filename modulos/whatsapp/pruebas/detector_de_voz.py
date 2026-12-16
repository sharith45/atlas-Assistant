# -*- coding: utf-8 -*-
"""Banco del detector de voz.

Silero necesita 64 muestras de contexto antes de cada ventana de 512 (entrada de 576); sin ellas
la voz puntúa bajo.
"""
from __future__ import annotations

import os
import sys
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


def _voz_sintetica(np, segundos=3.0):
    """Genera una señal sintética con estructura de voz: armónicos sobre una fundamental que varía,
    con envolvente silábica.
    """
    n = int(16000 * segundos)
    t = np.arange(n) / 16000.0
    f0 = 130 + 35 * np.sin(2 * np.pi * 0.7 * t)
    fase = 2 * np.pi * np.cumsum(f0) / 16000.0
    onda = np.zeros(n, dtype=np.float32)
    for k, peso in ((1, 1.0), (2, 0.55), (3, 0.35), (4, 0.2), (5, 0.12)):
        onda += peso * np.sin(k * fase)
    # Sílabas: se abre y se cierra unas cuatro veces por segundo.
    silabas = (0.55 + 0.45 * np.sin(2 * np.pi * 4.0 * t)) ** 2
    onda *= silabas
    onda += np.random.randn(n).astype(np.float32) * 0.01
    onda = onda / (np.abs(onda).max() + 1e-9) * 0.35
    return (onda * 32767).astype(np.int16)


def _golpes(np, segundos=3.0):
    """Genera golpes secos, como teclas o un portazo: no son voz."""
    n = int(16000 * segundos)
    x = np.zeros(n, dtype=np.float32)
    for i in range(0, n - 600, 16000 // 6):
        g = np.random.randn(500).astype(np.float32)
        g *= np.exp(-np.linspace(0, 9, 500)) * 9000
        x[i:i + 500] += g
    return np.clip(x, -32768, 32767).astype(np.int16)


def _proporcion(det, muestras, np):
    """% de trozos de 100 ms con voz."""
    det.reiniciar()
    pcm = muestras.tobytes()
    paso = 1600 * 2
    con, total = 0, 0
    for i in range(0, len(pcm) - paso, paso):
        p = det.probabilidad(pcm[i:i + paso])
        if p is None:
            return None
        total += 1
        con += (p >= 0.5)
    return 100.0 * con / total if total else 0.0


def main() -> int:
    from core import vad as _vad

    print("\n== El detector se puede montar ==")
    det = _vad.DetectorDeVoz()
    listo = det.preparar()
    if not listo:
        print("  [ .. ] No hay modelo ni onnxruntime en esta máquina.")
        print("         Atlas funciona igual: el oído cae al nivel de audio.")
        print("         (Eso es justo lo que este caso comprueba.)")
        comprobar("Sin modelo, el detector no opina en vez de reventar",
                  det.hay_voz(b"\x00\x00" * 1600) is None,
                  "devuelve None y quien pregunta usa el nivel")
        print(f"\n  {bien} bien, {mal} mal\n")
        return 1 if mal else 0

    comprobar("El modelo carga", det.listo)
    ruta = _vad._ruta_del_modelo()
    comprobar("Y es el que viaja con Atlas", bool(ruta), ruta or "no encontrado")
    comprobar("La entrada lleva contexto de la ventana anterior",
              _vad.MUESTRAS_DE_CONTEXTO == 64,
              "576 = 64 de contexto + 512 nuevas; con 512 pelados contesta "
              "0,001 sobre voz clara y nadie se entera")

    import numpy as np

    print("\n== Distingue voz de ruido ==")
    voz = _proporcion(det, _voz_sintetica(np), np)
    golpes = _proporcion(det, _golpes(np), np)
    silencio = _proporcion(det, np.zeros(16000 * 3, dtype=np.int16), np)

    print(f"       voz      {voz:5.0f} %")
    print(f"       golpes   {golpes:5.0f} %")
    print(f"       silencio {silencio:5.0f} %")
    print()

    # Sobre voz, voz en al menos el 50 % de los trozos; sobre golpes secos, como mucho el 20 %.
    comprobar("Sobre voz dice que hay voz", voz >= 50,
              f"{voz:.0f} % de los trozos (con el bug del contexto: 0 %)")
    comprobar("Sobre golpes secos dice que NO", golpes <= 20,
              f"{golpes:.0f} % (el criterio de energía los daba por voz "
              f"el 75 % del tiempo)")
    comprobar("Y sobre silencio, tampoco", silencio == 0, f"{silencio:.0f} %")
    comprobar("La diferencia entre los dos es grande, no un pelo",
              voz - golpes >= 40, f"{voz - golpes:.0f} puntos")

    print("\n== No estorba ==")
    trozo = _voz_sintetica(np, 0.1).tobytes()
    det.reiniciar()
    det.probabilidad(trozo)                       # la primera calienta
    ms = []
    for _ in range(40):
        t0 = time.perf_counter()
        det.probabilidad(trozo)
        ms.append((time.perf_counter() - t0) * 1000)
    ms.sort()
    mediana = ms[len(ms) // 2]
    comprobar("Un trozo de 100 ms se juzga en mucho menos de 100 ms",
              mediana < 20.0,
              f"{mediana:.1f} ms de mediana, {ms[-1]:.1f} ms el peor")

    print("\n== Se puede apagar y se puede afinar ==")
    comprobar("El umbral sale del entorno",
              "ATLAS_VOZ_UMBRAL_VAD" in open(
                  os.path.join(RAIZ, "core", "vad.py"), encoding="utf-8").read(),
              f"ahora en {_vad.UMBRAL}")
    comprobar("Y se puede apagar entero",
              "ATLAS_VAD" in open(
                  os.path.join(RAIZ, "core", "vad.py"), encoding="utf-8").read(),
              "ATLAS_VAD=0 vuelve al criterio de energía")

    print("\n== El oído lo usa de verdad ==")
    fuente = open(os.path.join(RAIZ, "core", "listen.py"), encoding="utf-8").read()
    comprobar("El bucle del micrófono le pregunta", "self._vad.hay_voz(pcm)" in fuente)
    comprobar("Y cae al nivel si no hay detector",
              "if suena_a_voz is None:" in fuente,
              "sin modelo, el criterio de siempre")
    comprobar("Se reinicia por intervención",
              "self._vad.reiniciar()" in fuente,
              "el modelo es recurrente: arrastraría la anterior")

    print(f"\n  {bien} bien, {mal} mal\n")
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(main())
