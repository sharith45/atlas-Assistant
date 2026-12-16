"""Fuerza UTF-8 en la salida estándar de Windows para evitar errores con emojis."""

import sys

# Forzar codificación UTF-8 para stdout y stderr en Windows para evitar UnicodeEncodeError con emojis
if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass
