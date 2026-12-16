# -*- coding: utf-8 -*-
"""Vuelca la pila de los hilos a `caidas.txt` si el proceso muere por un fallo de segmento."""
from __future__ import annotations

import logging
import os
import time

logger = logging.getLogger("AtlasCaidas")

# El fichero queda abierto mientras viva el proceso: `faulthandler` guarda el descriptor, y
# cerrarlo haría escribir en un descriptor muerto.
_fichero = None


def donde_se_apuntan() -> str:
    from core.registro import carpeta_de_depuracion
    return os.path.join(carpeta_de_depuracion(), "caidas.txt")


def vigilar_caidas() -> str:
    """Instala el manejador y devuelve la ruta del parte, o cadena vacía si no se pudo.

    Llamar una vez al arrancar. No se desinstala, para cubrir también las caídas del arranque.
    """
    global _fichero
    if _fichero is not None:
        return donde_se_apuntan()
    from core.registro import archivos_de_depuracion
    if not archivos_de_depuracion():
        return ""
    try:
        import faulthandler
    except ImportError:                     # pragma: no cover - no pasa
        return ""
    ruta = donde_se_apuntan()
    try:
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        _fichero = open(ruta, "a", encoding="utf-8", buffering=1)
        # La cabecera (fecha y pid) se escribe en cada arranque, aunque no haya caídas, para
        # distinguir partes de distintas ejecuciones.
        _fichero.write(
            f"\n===== ATLAS arrancó el {time.strftime('%Y-%m-%d %H:%M:%S')} "
            f"(pid {os.getpid()}) =====\n")
        _fichero.flush()
        faulthandler.enable(file=_fichero, all_threads=True)
    except Exception as e:                  # pragma: no cover - disco lleno
        logger.debug(f"No se pudo dejar puesto el vigilante de caídas: {e}")
        _fichero = None
        return ""
    return ruta


def hubo_caida_la_vez_pasada() -> str:
    """Devuelve el parte de la última caída, o cadena vacía si todo fue bien.

    Llamar después de instalar el manejador: el resultado es de la ejecución anterior.
    """
    ruta = donde_se_apuntan()
    try:
        with open(ruta, encoding="utf-8", errors="ignore") as f:
            texto = f.read()
    except OSError:
        return ""
    # Toma el bloque del arranque anterior (el último es el actual) y lo devuelve solo si tiene
    # una traza (`Current thread`).
    trozos = texto.split("===== ATLAS arrancó el ")
    if len(trozos) < 3:
        return ""
    anterior = trozos[-2]
    return anterior.strip() if "Current thread" in anterior else ""
