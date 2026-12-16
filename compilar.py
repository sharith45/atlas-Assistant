# -*- coding: utf-8 -*-
"""Acceso directo al compilador de Atlas."""
import os
import sys
import runpy

AQUI = os.path.dirname(os.path.abspath(__file__))
compilador_script = os.path.join(AQUI, "compilador", "compilar.py")

if __name__ == "__main__":
    if os.path.isfile(compilador_script):
        runpy.run_path(compilador_script, run_name="__main__")
    else:
        print(f"[!] Error: No se encontró el script del compilador en {compilador_script}")
        sys.exit(1)
