# -*- coding: utf-8 -*-
"""Interruptor único de los logs técnicos de Atlas.

`ATLAS_LOGS=1` enciende todo; sin él, consola limpia y ningún fichero escrito.
"""
import os


def _encendido(nombre: str, defecto: bool) -> bool:
    v = (os.getenv(nombre) or "").strip().lower()
    if v == "":
        return defecto
    return v not in ("0", "no", "false", "off")


def logs_tecnicos() -> bool:
    """¿Se muestran los logs técnicos? Apagados por defecto; `ATLAS_LOGS=1` los enciende."""
    return _encendido("ATLAS_LOGS", False)


def detalle(nombre: str) -> bool:
    """Interruptor de una cosa, que sigue a `ATLAS_LOGS` si no tiene variable propia.

    `=1` la enciende aunque el general esté apagado; `=0` la apaga aunque esté encendido.
    """
    v = os.getenv(nombre)
    if v is None or v.strip() == "":
        return logs_tecnicos()
    return v.strip().lower() not in ("0", "no", "false", "off")


def nivel(nombre: str, si_general: str = "1") -> str:
    """Como `detalle`, pero con grados. `ATLAS_VOZ_DEBUG` vale 1 (traza) o 2 (además, la línea
    cruda). Sin variable, vale `si_general`.
    """
    v = os.getenv(nombre)
    if v is not None and v.strip() != "":
        return v.strip()
    return si_general if logs_tecnicos() else ""


def logs_llamadas() -> bool:
    """Logs del sistema de llamadas. Sin `ATLAS_LOGS_LLAMADAS`, sigue a `ATLAS_LOGS`."""
    return detalle("ATLAS_LOGS_LLAMADAS")


# Ficheros de depuración en disco: no son los logs impresos.
# Solo se crean con `ATLAS_LOGS` encendido, carpeta incluida.

def archivos_de_depuracion() -> bool:
    """¿Se escriben en disco los ficheros de depuración? Lo mismo que `logs_tecnicos()`."""
    return logs_tecnicos()


def carpeta_de_depuracion(crear: bool = False) -> str:
    """Carpeta de depuración, junto al ejecutable.

    `crear=True` solo al escribir, tras `archivos_de_depuracion()`: si no, queda una carpeta
    vacía.
    """
    import os as _os
    try:
        from core.paths import app_root
        raiz = app_root()
    except Exception:
        raiz = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    destino = _os.path.join(raiz, "logs")
    if crear:
        try:
            _os.makedirs(destino, exist_ok=True)
        except Exception:
            pass
    return destino
