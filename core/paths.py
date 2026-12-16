"""Raíz de la aplicación, resuelta una vez para todo el proyecto.

No usar `__file__`: en un ejecutable congelado no apunta a una carpeta estable.
"""
import os
import sys


def is_frozen() -> bool:
    """True si el proceso es un ejecutable congelado (PyInstaller o similar, con la misma bandera).
    """
    return bool(getattr(sys, "frozen", False))


def app_root() -> str:
    """Carpeta base de Atlas: la del ejecutable, o la raíz del repo si corre como script.

    Raíz de los datos escritos (.env, logs/, la bóveda) y de los recursos de solo lectura
    (prompts/, herramientas/).
    """
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    # Este archivo vive en core/; la raiz del proyecto es un nivel arriba.
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ensure_playwright_browsers_path() -> None:
    """Si está empaquetado, apunta PLAYWRIGHT_BROWSERS_PATH a la instalación del usuario
    (`playwright install`).

    El Chromium no viaja en el build. Debe ejecutarse antes de importar playwright.
    """
    if not is_frozen():
        return
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Caches")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    if base:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(base, "ms-playwright")


# Estado de Atlas: permisos, ubicación, sesiones del navegador y caché. Respaldar `datos/` junto al
# .env y la bóveda.
_CARPETA_DE_DATOS = "datos"

# Lo que quedó suelto en la raíz pasa a `datos/` en el primer `datos_dir()` de cada arranque.
# `atlas_cache/` no se muda: es estado vivo.
_MUDANZA = {
    "atlas_permissions.json": "permisos.json",
    "atlas_location_cache.json": "ubicacion.json",
    "browser_state.json": "navegador.json",
    "atlas_cache.json": "cache_web.json",
    "agent_providers.json": "agent_providers.json",
}

_mudanza_hecha = False


def _mudar_lo_que_quedo_en_la_raiz(destino: str) -> None:
    """Sube a `datos/` lo que la versión anterior dejó suelto en la raíz.

    No pisa: si `datos/` ya tiene el fichero, el de la raíz es un resto viejo.
    """
    raiz = app_root()
    for viejo, nuevo in _MUDANZA.items():
        origen, llegada = os.path.join(raiz, viejo), os.path.join(destino, nuevo)
        if not os.path.exists(origen) or os.path.exists(llegada):
            continue
        try:
            os.replace(origen, llegada)
        except OSError:
            # No impide el arranque: se sigue sin el fichero y se reintenta en el siguiente.
            # Típico: fichero abierto por otro proceso o discos distintos.
            pass


def datos_dir() -> str:
    """Carpeta de estado en tiempo de ejecución, creada si no existe. No repetir el `makedirs` en
    cada módulo.
    """
    global _mudanza_hecha
    ruta = os.path.join(app_root(), _CARPETA_DE_DATOS)
    os.makedirs(ruta, exist_ok=True)
    if not _mudanza_hecha:
        _mudanza_hecha = True
        _mudar_lo_que_quedo_en_la_raiz(ruta)
    return ruta


def dato(nombre: str) -> str:
    """Ruta de un archivo de estado dentro de `datos/`.

    No armar la ruta a mano: las relativas a `os.getcwd()` dependen de dónde se lance Atlas.
    """
    return os.path.join(datos_dir(), nombre)


# Carpeta de archivos y documentos del usuario (`archivos/`), fuera de `datos/`.
_CARPETA_DE_ARCHIVOS = "archivos"


def escribir_entero(ruta: str, texto: str, reintentos: int = 1, newline: str = None) -> None:
    """Escribe el fichero entero (temporal y `os.replace`) o no lo toca; si falla, levanta la
    excepción.

    `reintentos` repite tras una pausa: en Windows un antivirus puede bloquear el fichero un
    instante. `newline=""` escribe los finales de línea tal cual vienen en `texto`.
    """
    import tempfile
    import time
    carpeta = os.path.dirname(os.path.abspath(ruta))
    os.makedirs(carpeta, exist_ok=True)
    fd, temporal = tempfile.mkstemp(dir=carpeta, prefix="." + os.path.basename(ruta) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            f.write(texto)
            f.flush()
            os.fsync(f.fileno())
        for intento in range(max(0, reintentos) + 1):
            try:
                os.replace(temporal, ruta)
                return
            except PermissionError:
                if intento >= reintentos:
                    raise
                time.sleep(0.05)
    except BaseException:
        try:
            os.remove(temporal)
        except OSError:
            pass
        raise


def archivos_dir(subcarpeta: str = None) -> str:
    """Carpeta central de archivos de Atlas: documentos/ (originales), markdown/ (transcripciones),
    medios/ y temporales/.
    """
    base = os.path.join(app_root(), _CARPETA_DE_ARCHIVOS)
    os.makedirs(base, exist_ok=True)
    if subcarpeta:
        sub = os.path.join(base, subcarpeta)
        os.makedirs(sub, exist_ok=True)
        return sub
    return base


# Carpeta de cada agente, fuera de `workspace/`. Pública porque os_agent/perimeter.py necesita el
# nombre sin crear la carpeta.
CARPETA_DE_AGENTES = "agentes"


def agentes_dir(nombre: str = "") -> str:
    """`agentes/`, o la casa de un agente concreto. Creada si no existe."""
    base = os.path.join(app_root(), CARPETA_DE_AGENTES)
    os.makedirs(base, exist_ok=True)
    if not nombre:
        return base
    propia = os.path.join(base, nombre)
    os.makedirs(propia, exist_ok=True)
    return propia


def vault_dir() -> str:
    """Carpeta de la bóveda de Obsidian que escribe Atlas (por defecto `obsidian_vault/`, junto al
    ejecutable).

    `OBSIDIAN_VAULT_PATH` la cambia; si es relativa, cuelga de app_root(). Único resolutor de
    esta ruta.
    """
    configurada = (os.environ.get("OBSIDIAN_VAULT_PATH") or "").strip()
    if not configurada:
        return os.path.join(app_root(), "obsidian_vault")
    if os.path.isabs(configurada):
        return os.path.abspath(configurada)
    return os.path.abspath(os.path.join(app_root(), configurada))


def fijar_directorio_de_trabajo() -> None:
    """Fija el directorio de trabajo en la raíz de Atlas. Llamar una vez, al arrancar.

    Muchas rutas se resuelven con `os.getcwd()`, y el cwd lo hereda de quien lanza el programa.
    """
    try:
        os.chdir(app_root())
    except OSError:
        # Si la raíz no es accesible hay problemas mayores; no se detiene el arranque por esto.
        pass


def env_path() -> str:
    """Ruta del .env junto a app_root(). Todo load_dotenv() del proyecto debe pasar esta ruta.

    Sin ruta, load_dotenv() sube desde el cwd y puede cargar un .env ajeno.
    """
    return os.path.join(app_root(), ".env")
