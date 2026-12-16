# -*- coding: utf-8 -*-
"""Banco del vigilante del bucle.

Con un bucle libre debe dar casi cero; alto en los dos casos, está roto.
Hay que comprobar también dónde se bloquea.
"""
from __future__ import annotations

import asyncio
import io
import os
import sys
import time
from contextlib import redirect_stdout

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

import core.vigilante_bucle as vb                     # noqa: E402
from core.vigilante_bucle import VigilanteDelBucle   # noqa: E402

# La medición siempre corre; `ATLAS_BUCLE_DEBUG=1` saca los avisos, callados en producción.
# Este banco los comprueba, así que lo activa.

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


def la_funcion_culpable(segundos: float) -> None:
    """Bloquea el bucle a propósito: el vigilante debe señalar esta función como culpable."""
    time.sleep(segundos)


async def main() -> int:
    print("\nBanco del vigilante del bucle")
    print("=" * 60)

    vb.CANTA = True
    v = VigilanteDelBucle("banco", cada_ms=20, aviso_ms=250)
    v.arrancar()
    await asyncio.sleep(0.3)

    t0 = time.perf_counter()
    await asyncio.sleep(0.5)
    suelto = v.retraso_maximo(t0)
    comprobar("Un bucle suelto no genera retrasos falsos", suelto < 0.05,
              f"peor parón {suelto*1000:.0f} ms")

    t1 = time.perf_counter()
    la_funcion_culpable(0.6)
    await asyncio.sleep(0.25)
    bloqueado = v.retraso_maximo(t1)
    # El límite que importa es el inferior, que no se quede corto. El superior es holgado: un parón
    # del sistema se suma al bloqueo.
    comprobar("Un bloqueo de 600 ms se mide como tal", 0.45 < bloqueado < 2.0,
              f"peor parón {bloqueado*1000:.0f} ms")

    # Total: suma los frenazos pequeños que el máximo no ve.
    t2 = time.perf_counter()
    for _ in range(6):
        la_funcion_culpable(0.1)
        await asyncio.sleep(0.03)
    comprobar("El total suma los frenazos pequeños", v.retraso_total(t2) > 0.4,
              f"total parado {v.retraso_total(t2):.2f}s, peor {v.retraso_maximo(t2)*1000:.0f} ms")

    salida = io.StringIO()
    with redirect_stdout(salida):
        la_funcion_culpable(0.9)
        await asyncio.sleep(0.3)
    dicho = salida.getvalue()
    comprobar("Dice en qué función estaba parado el bucle",
              "la_funcion_culpable" in dicho,
              (dicho.strip().splitlines() or ["(no dijo nada)"])[-1][:100])
    comprobar("Y con fichero y línea, no solo el nombre",
              "vigilante.py:" in dicho,
              (dicho.strip().splitlines() or ["(nada)"])[-1][:100])

    salida2 = io.StringIO()
    with redirect_stdout(salida2):
        la_funcion_culpable(1.5)
        await asyncio.sleep(0.3)
    avisos = [l for l in salida2.getvalue().splitlines() if "parado en" in l]
    # El aviso se repite si el frenazo se duplica, y bajo carga aún más veces.
    comprobar("Un puñado de avisos por frenazo, no uno por muestra",
              0 < len(avisos) <= 6, f"{len(avisos)} aviso(s) para un bloqueo de 1,5 s "
              f"(uno por muestra serian ~75)")

    # Veredicto: reparte la culpa.
    t3 = time.perf_counter()
    await asyncio.sleep(0.4)
    comprobar("Veredicto sin bloqueo", "iba suelto" in v.veredicto(t3, 0.4),
              v.veredicto(t3, 0.4))
    t4 = time.perf_counter()
    la_funcion_culpable(0.7)
    await asyncio.sleep(0.15)
    comprobar("Veredicto con bloqueo", "estuvo parado" in v.veredicto(t4, 0.85),
              v.veredicto(t4, 0.85))

    v.parar()
    print()
    print(f"{bien}/{bien + mal} bien.")
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
