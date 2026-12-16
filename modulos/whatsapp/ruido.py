# -*- coding: utf-8 -*-
"""Salida por terminal durante una llamada, en dos niveles.

`print` para errores e hitos; `charla` para el goteo, solo con `ATLAS_LLAMADAS_DEBUG=1`.
"""
from __future__ import annotations


# Se lee una vez, al importar: es un interruptor de arranque, no algo que se
# consulte en cada paquete. Hereda de `ATLAS_LOGS` si no está puesta.
from core.registro import detalle as _detalle
HABLADOR = _detalle("ATLAS_LLAMADAS_DEBUG")


def charla(*args, **kwargs) -> None:
    """Imprime solo con `ATLAS_LLAMADAS_DEBUG=1`: el goteo de la llamada (audio, niveles, parciales
    y estados).
    """
    if HABLADOR:
        print(*args, **kwargs)


def reloj() -> str:
    """Hora de pared con milisegundos, para leer una llamada en el log.

    Todas las partes de una llamada usan este mismo reloj, para poder restar instantes.
    """
    import time
    ahora = time.time()
    return time.strftime("%H:%M:%S", time.localtime(ahora)) + f".{int(ahora * 1000) % 1000:03d}"
