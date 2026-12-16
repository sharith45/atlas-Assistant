"""Baja el navegador de Playwright si falta en el ejecutable.

Chromium no va en el build: pesa unos 400 MB y se fijaría a una versión que Playwright rechaza.
"""
import os
import subprocess
import sys
from typing import Callable, Optional

from core.paths import ensure_playwright_browsers_path

# Se intenta la descarga una vez por proceso: el navegador visible y el buscador la piden a la vez.
_ya_resuelto = False


def _carpeta_navegadores() -> str:
    """Donde Playwright guarda (o guardaria) sus navegadores."""
    ensure_playwright_browsers_path()
    ruta = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if ruta:
        return ruta
    # Sin la variable, Playwright usa su caché por defecto del sistema operativo.
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA", "")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Caches")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "ms-playwright") if base else ""


def navegador_instalado() -> bool:
    """Indica si Chromium está listo, mirando el disco sin lanzar Playwright.

    Exige a la vez el Chromium completo y el headless del motor de búsqueda: si falta uno, no
    vale.
    """
    carpeta = _carpeta_navegadores()
    if not carpeta or not os.path.isdir(carpeta):
        return False
    try:
        entradas = os.listdir(carpeta)
    except OSError:
        return False
    tiene_completo = any(
        e.startswith("chromium-") and os.path.isdir(os.path.join(carpeta, e))
        for e in entradas
    )
    tiene_headless = any(
        e.startswith("chromium_headless_shell-") and os.path.isdir(os.path.join(carpeta, e))
        for e in entradas
    )
    return tiene_completo and tiene_headless


def instalar_navegador(reportar: Optional[Callable[[str], None]] = None) -> bool:
    """Descarga Chromium con el driver Node del build; devuelve True si queda disponible.

    No lanza excepciones: ante un fallo devuelve False y quien llama decide si es fatal.
    """
    decir = reportar or (lambda m: None)
    try:
        from playwright._impl._driver import compute_driver_executable, get_driver_env
    except Exception as e:
        decir(f"No pude preparar el instalador del navegador: {e}")
        return False

    try:
        driver = compute_driver_executable()
        # Puede devolver (node.exe, cli.js) o una sola ruta: se aceptan ambas.
        comando = list(driver) if isinstance(driver, (list, tuple)) else [driver]
        comando += ["install", "chromium"]

        entorno = dict(os.environ)
        try:
            entorno.update(get_driver_env())
        except Exception:
            pass
        # Que la descarga vaya a la misma carpeta que despues se va a leer.
        carpeta = _carpeta_navegadores()
        if carpeta:
            entorno["PLAYWRIGHT_BROWSERS_PATH"] = carpeta

        decir("Descargando el navegador que Atlas usa para navegar y buscar (~400 MB). Solo pasa la primera vez.")

        # `creationflags` oculta la ventana de Node cuando el build es console=False.
        extra = {}
        if sys.platform == "win32":
            extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        proc = subprocess.run(
            comando,
            env=entorno,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1800,  # 30 min: ~400 MB con conexiones lentas
            **extra,
        )
        if proc.returncode != 0:
            detalle = (proc.stderr or proc.stdout or "").strip()
            decir(f"No se pudo descargar el navegador: {detalle[:300]}")
            return False
    except subprocess.TimeoutExpired:
        decir("La descarga del navegador tardo demasiado y se cancelo.")
        return False
    except Exception as e:
        decir(f"No se pudo descargar el navegador: {e}")
        return False

    if navegador_instalado():
        if sys.platform.startswith("linux"):
            try:
                cmd_deps = list(driver) if isinstance(driver, (list, tuple)) else [driver]
                cmd_deps += ["install-deps", "chromium"]
                subprocess.run(
                    cmd_deps,
                    env=entorno,
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
            except Exception:
                pass
        decir("Navegador listo.")
        return True
    decir("La descarga termino pero el navegador sigue sin aparecer.")
    return False


def asegurar_navegador(reportar: Optional[Callable[[str], None]] = None) -> bool:
    """Punto de entrada: comprueba y, si hace falta, instala. Idempotente."""
    global _ya_resuelto
    ensure_playwright_browsers_path()
    if navegador_instalado():
        _ya_resuelto = True
        return True
    if _ya_resuelto:
        # Si ya falló en este proceso, no reintenta: cada búsqueda esperaría hasta media hora.
        return False
    _ya_resuelto = True
    return instalar_navegador(reportar)
