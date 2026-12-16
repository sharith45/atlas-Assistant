# -*- coding: utf-8 -*-
"""Carga el JavaScript que Atlas ejecuta en la página.

El JS va en archivos .js de browser/commands/js/, no en cadenas de Python.
"""
import os

_CACHE: dict = {}


def leer_js(nombre: str) -> str:
    """Devuelve el contenido de un .js de `browser/commands/js/`, cacheado tras la primera lectura.

    La ruta sale de `app_root()`: dentro del .exe los .js van junto al ejecutable.
    """
    if nombre not in _CACHE:
        from core.paths import app_root
        ruta = os.path.join(app_root(), "browser", "commands", "js", nombre)
        with open(ruta, "r", encoding="utf-8") as f:
            _CACHE[nombre] = f.read()
    return _CACHE[nombre]
