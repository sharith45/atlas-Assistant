"""Captura la pantalla completa del escritorio y la devuelve en base64 PNG."""

import mss
import mss.tools
import base64
import os
from io import BytesIO
from PIL import Image

def take_desktop_screenshot() -> str:
    """
    Captura la pantalla completa del escritorio (OS) y la devuelve en base64 PNG.
    """
    try:
        with mss.mss() as sct:
            monitor = sct.monitors[1]
            sct_img = sct.grab(monitor)
            
            img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
            
            buffered = BytesIO()
            img.save(buffered, format="PNG")
            
            img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
            return img_str
    except Exception as e:
        print(f"Error capturando escritorio: {e}")
        return ""
