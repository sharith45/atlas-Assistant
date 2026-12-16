# -*- coding: utf-8 -*-
"""Repara Playwright al arrancar si le falta `driver/` (el paquete de apt de Debian y Kali no lo
trae). Si no hay red o falla algo, avisa y sigue arrancando.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import subprocess
import sys
from typing import Callable, List, Optional

# Versión de Playwright que se instala al reparar: debe ser la de PyPI (trae su driver),
# no la `+ds` de apt. Se fija con ATLAS_PLAYWRIGHT_VERSION.
VERSION_PLAYWRIGHT = (os.getenv("ATLAS_PLAYWRIGHT_VERSION") or "").strip() or "1.55.0"

# Tiempo máximo de un `pip install` antes de darlo por perdido, por si se cuelga.
TIMEOUT_PIP_SEG = 600

# Tiempo máximo de un `pip install` cuya salida se ve en pantalla (primera
# instalación). Más corto dejaría un equipo lento a medio instalar.
TIMEOUT_PIP_A_LA_VISTA_SEG = 1800


def _empaquetado() -> bool:
    """True si Atlas corre como ejecutable congelado (atlas.exe).

    La decide `core.paths.is_frozen`, la fuente única para todo el proyecto.
    """
    from core.paths import is_frozen
    return is_frozen()


def _dir_del_paquete(nombre: str) -> Optional[str]:
    """Carpeta del paquete que se resolvería con `import <nombre>`, sin ejecutarlo."""
    try:
        spec = importlib.util.find_spec(nombre)
    except Exception:
        return None
    if not spec or not spec.origin:
        return None
    return os.path.dirname(spec.origin)


def playwright_sin_driver() -> Optional[str]:
    """Ruta del paquete Playwright si le falta su driver; None si está entero o no instalado.

    No avisa si Playwright falta: eso lo hace el chequeo de `atlas.py`.
    """
    pkg = _dir_del_paquete("playwright")
    if not pkg:
        return None
    carpeta = os.path.join(pkg, "driver")
    node = os.path.join(carpeta, "node.exe" if os.name == "nt" else "node")
    if os.path.isdir(carpeta) and os.path.isfile(node):
        return None
    return pkg


def _pip(*args: str, a_la_vista: bool = False) -> tuple[bool, str]:
    """Lanza pip con el intérprete actual y devuelve (ok, detalle).

    Con `a_la_vista` no captura la salida, para ver el avance; el detalle vuelve vacío.
    """
    plazo = TIMEOUT_PIP_A_LA_VISTA_SEG if a_la_vista else TIMEOUT_PIP_SEG
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pip", *args],
            capture_output=not a_la_vista, text=True, timeout=plazo,
        )
    except subprocess.TimeoutExpired:
        return False, f"pip tardó más de {plazo}s"
    except Exception as e:
        return False, str(e)
    return r.returncode == 0, (r.stderr or r.stdout or "").strip()[-700:]


def _olvidar_playwright() -> None:
    """Quita Playwright de los módulos cargados: sin esto Python sigue usando la versión rota."""
    importlib.invalidate_caches()
    for nombre in [m for m in sys.modules if m == "playwright" or m.startswith("playwright.")]:
        sys.modules.pop(nombre, None)


def reparar_playwright(avisar: Callable[[str], None] = print) -> Optional[str]:
    """Instala el Playwright oficial si el que se resuelve no puede arrancar.

    Devuelve un texto con lo hecho, o None si no hubo nada que hacer.
    """
    roto = playwright_sin_driver()
    if roto is None:
        return None

    if _empaquetado():
        # En ejecutable congelado no hay pip: el driver tiene que venir en el paquete.
        # Se avisa sin intentar nada.
        avisar("  [!] El Playwright empaquetado no trae driver; la navegación no funcionará.")
        return None

    avisar(f"  [preparación] Playwright sin driver en {roto}")
    avisar(f"  [preparación] instalando el oficial {VERSION_PLAYWRIGHT} en este entorno…")

    # `--no-deps`: no reinstala `greenlet` (en Python 3.14 se cuelga o tarda; solo lo usa la API
    # sync). `--ignore-installed`: gana al del sistema.
    ok, detalle = _pip("install", "--ignore-installed", "--no-deps",
                       f"playwright=={VERSION_PLAYWRIGHT}")
    if not ok:
        avisar(f"  [!] No se pudo instalar Playwright: {detalle}")
        return None

    # `pyee` sí lo necesita la API async; si no viene del sistema, se instala aparte.
    if _dir_del_paquete("pyee") is None:
        ok_dep, detalle_dep = _pip("install", "pyee")
        if not ok_dep:
            avisar(f"  [!] Playwright instalado, pero falta 'pyee': {detalle_dep}")

    _olvidar_playwright()

    if playwright_sin_driver() is not None:
        avisar("  [!] Playwright sigue sin driver tras instalarlo; revisa el entorno.")
        return None

    hecho = f"Playwright reparado (oficial {VERSION_PLAYWRIGHT}, con su driver)"
    avisar(f"  [preparación] {hecho}")
    return hecho


# Módulos que, si faltan, apagan una función entera de Atlas sin avisarlo claro.
# El valor es el texto que el aviso muestra.
MODULOS_CLAVE = {
    "dotenv": "el arranque (leer el .env)",
    "rich": "la consola",
    "fastapi": "el panel web",
    "uvicorn": "el panel web",
    "websockets": "el motor de WhatsApp",
    "edge_tts": "la voz (sintesis)",
    "pygame": "la voz (reproduccion)",
    "qrcode": "el QR para vincular WhatsApp",
    "onnxruntime": "el detector de voz",
    "numpy": "el audio del microfono",
    "soundfile": "las notas de voz de WhatsApp",
}

# Sin estos Atlas no abre el panel, y atlas.py se para. fastapi y uvicorn van aquí porque
# core/web_server.py los importa al inicio.
IMPRESCINDIBLES = ("dotenv", "rich", "fastapi", "uvicorn")


def dependencias_que_faltan() -> dict:
    """{modulo: para_que_sirve} de lo que falta. Solo mira, no importa nada."""
    return {m: para for m, para in MODULOS_CLAVE.items()
            if _dir_del_paquete(m) is None}


def imprescindibles_que_faltan() -> dict:
    """{modulo: paquete_de_pip} de lo que impide arrancar. Solo mira."""
    return {m: _PAQUETE_DE.get(m, m) for m in IMPRESCINDIBLES
            if _dir_del_paquete(m) is None}


def reparar_dependencias(avisar: Callable[[str], None] = print,
                         a_la_vista: bool = False) -> Optional[str]:
    """Instala requirements.txt si falta algo importante; None si no hizo falta. `a_la_vista` lo
    pasa el guardián de atlas.py.

    Un pip fallido se reintenta en el siguiente arranque, no en el mismo.
    """
    faltan = dependencias_que_faltan()
    if not faltan:
        return None

    nombres = set(faltan)
    if _empaquetado():
        avisar("  [!] Faltan librerias y esto es un ejecutable: %s" % ", ".join(sorted(nombres)))
        return None

    requisitos = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "requirements.txt")
    if not os.path.isfile(requisitos):
        return None

    avisar("  [preparacion] faltan librerias: " +
           "; ".join("%s (%s)" % (m, p) for m, p in sorted(faltan.items())))
    avisar("  [preparacion] instalando requirements.txt...")
    ok, detalle = _pip("install", "-r", requisitos, a_la_vista=a_la_vista)
    if not ok:
        # Una dependencia rota hace fallar el `-r` entero: si falla en bloque, se reintenta
        # una a una.
        avisar("  [preparacion] falló en bloque; probando una a una...")
        for modulo in sorted(nombres):
            _pip("install", _PAQUETE_DE.get(modulo, modulo), a_la_vista=a_la_vista)

    importlib.invalidate_caches()
    siguen = dependencias_que_faltan()
    if siguen:
        avisar("  [!] No se pudieron instalar: " + ", ".join(sorted(siguen)))
    arreglado = sorted(nombres - set(siguen))
    if not arreglado:
        return None
    hecho = "instaladas: " + ", ".join(arreglado)
    avisar("  [preparacion] " + hecho)
    return hecho


# Nombre en PyPI cuando no coincide con el del import.
_PAQUETE_DE = {"edge_tts": "edge-tts", "dotenv": "python-dotenv"}


# Lo que no es Python: librerías del navegador (p. ej. libatk-1.0.so.0 para Chromium)
# y Go, necesario para compilar el Sentinel.

# Go que se instala si no hay ninguno; basta con que sea reciente.
VERSION_GO = (os.getenv("ATLAS_GO_VERSION") or "").strip() or "1.23.6"

# Tiempo máximo de una descarga grande (Go, Chromium).
TIMEOUT_DESCARGA_SEG = 900

_MARCA_SISTEMA = "preparacion_sistema.json"
# Si un arreglo falló hace menos de esto en el mismo arranque, no se reintenta.
# Entre arranques no cuenta (ver `_fallo_reciente`).
ESPERA_REINTENTO_SEG = 6 * 3600

# Identificador de este arranque, calculado al importar el módulo.
# Un fallo de otro arranque merece otra oportunidad: solo cuenta el de este.
_ID_ARRANQUE = None


def _id_arranque() -> str:
    global _ID_ARRANQUE
    if _ID_ARRANQUE is None:
        import uuid
        _ID_ARRANQUE = uuid.uuid4().hex
    return _ID_ARRANQUE


def _es_linux() -> bool:
    return sys.platform.startswith("linux")


def _sudo() -> Optional[List[str]]:
    """Prefijo para mandar como root: [] si ya lo somos, ["sudo","-n"] si se puede."""
    try:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            return []
    except Exception:
        pass
    import shutil
    return ["sudo", "-n"] if shutil.which("sudo") else None


def _ruta_marca_sistema() -> Optional[str]:
    try:
        from core.paths import datos_dir
        return os.path.join(datos_dir(), _MARCA_SISTEMA)
    except Exception:
        return None


def _fallo_reciente(clave: str) -> bool:
    """True si esto ya falló en este mismo arranque hace poco; un fallo de otro arranque no cuenta.

    Así no se reintenta cada pocos segundos ni se esconde un problema ya arreglado.
    """
    ruta = _ruta_marca_sistema()
    if not ruta or not os.path.isfile(ruta):
        return False
    try:
        import json
        import time
        with open(ruta, "r", encoding="utf-8") as f:
            apunte = (json.load(f) or {}).get(clave)
        if isinstance(apunte, dict):
            if apunte.get("arranque") != _id_arranque():
                return False  # otro arranque: se merece otra oportunidad
            cuando = float(apunte.get("cuando") or 0)
        else:
            # Formato antiguo, solo con la hora: sin arranque conocido, se le da otra oportunidad.
            # Se reescribe con el formato nuevo en el primer fallo.
            return False
        return (time.time() - cuando) < ESPERA_REINTENTO_SEG
    except Exception:
        return False


def _anotar_fallo(clave: str) -> None:
    ruta = _ruta_marca_sistema()
    if not ruta:
        return
    try:
        import json
        import time
        datos = {}
        if os.path.isfile(ruta):
            try:
                with open(ruta, "r", encoding="utf-8") as f:
                    datos = json.load(f) or {}
            except Exception:
                datos = {}
        datos[clave] = {"cuando": time.time(), "arranque": _id_arranque()}
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(datos, f)
    except Exception:
        pass


def _raiz_navegadores() -> str:
    ruta = (os.getenv("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if ruta and os.path.isdir(ruta):
        return ruta
    return os.path.expanduser("~/.cache/ms-playwright")


def _binarios_chromium() -> List[str]:
    """Los ejecutables de Chromium ya descargados, sin levantar el driver."""
    import glob
    raiz = _raiz_navegadores()
    patrones = (
        "chromium-*/chrome-linux/chrome",
        "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell",
    )
    salida: List[str] = []
    for patron in patrones:
        salida += [p for p in glob.glob(os.path.join(raiz, patron)) if os.path.isfile(p)]
    return salida


def _le_faltan_librerias(binario: str) -> bool:
    """True si el ejecutable existe pero el enlazador no lo puede cargar.

    Prueba con `--version`: no abre ventana ni descarga nada, y el error de librería aparece
    igual.
    """
    try:
        r = subprocess.run([binario, "--version"], capture_output=True, text=True, timeout=30)
    except Exception:
        return False
    texto = (r.stdout or "") + (r.stderr or "")
    return r.returncode != 0 and "shared librar" in texto.lower()


def reparar_navegador(avisar: Callable[[str], None] = print) -> Optional[str]:
    """Chromium arrancable; None si no hizo falta."""
    if not _es_linux() or _empaquetado():
        return None
    if _dir_del_paquete("playwright") is None:
        return None  # sin cliente no hay nada que descargar

    hechos: List[str] = []
    if not _binarios_chromium() and not _fallo_reciente("chromium"):
        avisar("  [~] No hay navegador para Playwright; descargando Chromium (una sola vez)...")
        try:
            r = subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"],
                               capture_output=True, text=True, timeout=TIMEOUT_DESCARGA_SEG)
            if r.returncode == 0 and _binarios_chromium():
                hechos.append("Chromium descargado")
            else:
                _anotar_fallo("chromium")
                avisar("  [!] No se pudo descargar Chromium; navegar en este equipo no funcionara.")
        except Exception as e:
            _anotar_fallo("chromium")
            avisar(f"  [!] No se pudo descargar Chromium: {e}")

    binarios = _binarios_chromium()
    if binarios and any(_le_faltan_librerias(x) for x in binarios) and not _fallo_reciente("librerias"):
        sudo = _sudo()
        if sudo is None:
            avisar("  [!] A Chromium le faltan librerias del sistema y no hay permisos para instalarlas.")
            avisar(f"      Como root:  {sys.executable} -m playwright install-deps chromium")
            _anotar_fallo("librerias")
        else:
            avisar("  [~] A Chromium le faltan librerias del sistema; instalandolas...")
            try:
                r = subprocess.run(sudo + [sys.executable, "-m", "playwright", "install-deps", "chromium"],
                                   capture_output=True, text=True, timeout=TIMEOUT_DESCARGA_SEG)
                if r.returncode == 0 and not any(_le_faltan_librerias(x) for x in _binarios_chromium()):
                    hechos.append("librerias del navegador instaladas")
                else:
                    _anotar_fallo("librerias")
                    avisar("  [!] No se pudieron instalar; el navegador de ESTE equipo no abrira.")
            except Exception as e:
                _anotar_fallo("librerias")
                avisar(f"  [!] No se pudieron instalar las librerias del navegador: {e}")

    return " y ".join(hechos) if hechos else None


_ARCO_DE_GO = {
    "x86_64": "amd64", "amd64": "amd64",
    "aarch64": "arm64", "arm64": "arm64",
    "armv6l": "armv6l", "armv7l": "armv6l",
    "i386": "386", "i686": "386",
}


def hay_go() -> bool:
    """True si `go` se puede ejecutar; de paso lo pone en el PATH si vive en /usr/local."""
    import shutil
    if shutil.which("go"):
        return True
    suelto = "/usr/local/go/bin/go"
    if os.path.isfile(suelto) and os.access(suelto, os.X_OK):
        os.environ["PATH"] = "/usr/local/go/bin" + os.pathsep + os.environ.get("PATH", "")
        return True
    return False


def reparar_go(avisar: Callable[[str], None] = print) -> Optional[str]:
    """Instala el Go oficial si no hay ninguno. Sin Go no hay Sentinel ni motor."""
    if not _es_linux() or _empaquetado() or hay_go() or _fallo_reciente("go"):
        return None
    import platform
    arco = _ARCO_DE_GO.get(platform.machine().lower())
    sudo = _sudo()
    if not arco:
        avisar(f"  [!] Arquitectura {platform.machine()} desconocida: instala Go a mano.")
        _anotar_fallo("go")
        return None
    if sudo is None:
        avisar("  [!] Falta Go (Sentinel y motor de WhatsApp) y no hay permisos para instalarlo.")
        _anotar_fallo("go")
        return None

    url = f"https://go.dev/dl/go{VERSION_GO}.linux-{arco}.tar.gz"
    destino = os.path.join("/tmp", f"go{VERSION_GO}.linux-{arco}.tar.gz")
    avisar(f"  [~] Falta Go; descargando el oficial {VERSION_GO} ({arco})...")
    try:
        import urllib.request
        with urllib.request.urlopen(url, timeout=120) as r, open(destino, "wb") as f:
            while True:
                trozo = r.read(1 << 20)
                if not trozo:
                    break
                f.write(trozo)
        if os.path.getsize(destino) < 10 * 1024 * 1024:
            raise RuntimeError("la descarga vino incompleta")
        subprocess.run(sudo + ["rm", "-rf", "/usr/local/go"], capture_output=True, timeout=60)
        r = subprocess.run(sudo + ["tar", "-C", "/usr/local", "-xzf", destino],
                           capture_output=True, text=True, timeout=TIMEOUT_DESCARGA_SEG)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "").strip()[:200] or "no se pudo descomprimir")
        for enlace in ("/usr/local/bin/go", "/usr/bin/go"):
            if subprocess.run(sudo + ["ln", "-sf", "/usr/local/go/bin/go", enlace],
                              capture_output=True, timeout=30).returncode == 0:
                break
        try:
            os.remove(destino)
        except Exception:
            pass
        if hay_go():
            return f"Go {VERSION_GO} instalado"
        raise RuntimeError("instalado, pero `go` sigue sin responder")
    except Exception as e:
        _anotar_fallo("go")
        avisar(f"  [!] No se pudo instalar Go: {e}")
        avisar("      Sin Go no se podran compilar Sentinels ni el motor de WhatsApp.")
        return None


# Paquetes mínimos para Office a PDF sin pantalla.
# Carlito y Caladea miden como Calibri y Cambria; sin ellas la foto del documento no es fiel.
_PAQUETES_OFIMATICA = ("libreoffice-writer-nogui", "libreoffice-calc-nogui",
                       "libreoffice-impress-nogui", "fonts-crosextra-carlito",
                       "fonts-crosextra-caladea", "fonts-dejavu-core")
_FUENTES_METRICAS = ("/usr/share/fonts/truetype/crosextra/Carlito-Regular.ttf",
                     "/usr/share/fonts/truetype/crosextra/Caladea-Regular.ttf")


def hay_ofimatica() -> bool:
    """True si este Linux puede sacar fotos de documentos: LibreOffice y sus fuentes."""
    from core.documentos import ruta_soffice
    return bool(ruta_soffice()) and all(os.path.isfile(f) for f in _FUENTES_METRICAS)


def reparar_ofimatica(avisar: Callable[[str], None] = print) -> Optional[str]:
    """Instala LibreOffice sin interfaz y las fuentes métricas que falten, para
    `fotos_de_documento`.

    En Windows no hace falta (Office por COM). Sin apt-get o permisos, muestra el comando y sigue
    sin fotos.
    """
    import shutil
    if not _es_linux() or _empaquetado() or hay_ofimatica() or _fallo_reciente("ofimatica"):
        return None
    if not shutil.which("apt-get"):
        avisar("  [!] Sin apt-get: instala LibreOffice (sin interfaz) y las fuentes Carlito y Caladea "
               "a mano para que Atlas pueda mirar los documentos que hace.")
        _anotar_fallo("ofimatica")
        return None
    sudo = _sudo()
    if sudo is None:
        avisar("  [!] Falta LibreOffice para las fotos de los documentos y no hay permisos para instalarlo.")
        avisar(f"      Como root:  apt-get install -y --no-install-recommends {' '.join(_PAQUETES_OFIMATICA)}")
        _anotar_fallo("ofimatica")
        return None
    avisar("  [~] Instalando LibreOffice sin interfaz y sus fuentes (fotos de los documentos; una sola vez)...")
    entorno = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    try:
        r = subprocess.run(sudo + ["apt-get", "install", "-y", "--no-install-recommends", *_PAQUETES_OFIMATICA],
                           capture_output=True, text=True, timeout=TIMEOUT_DESCARGA_SEG, env=entorno)
        if r.returncode != 0:
            # La lista de paquetes puede estar vieja en un servidor recién creado.
            subprocess.run(sudo + ["apt-get", "update"], capture_output=True, text=True,
                           timeout=TIMEOUT_DESCARGA_SEG, env=entorno)
            r = subprocess.run(sudo + ["apt-get", "install", "-y", "--no-install-recommends",
                                       *_PAQUETES_OFIMATICA],
                               capture_output=True, text=True, timeout=TIMEOUT_DESCARGA_SEG, env=entorno)
        if r.returncode == 0 and hay_ofimatica():
            return "LibreOffice y sus fuentes instalados (fotos de documentos)"
        raise RuntimeError(((r.stderr or r.stdout or "").strip().splitlines() or ["sin detalle"])[-1][:200])
    except Exception as e:
        _anotar_fallo("ofimatica")
        avisar(f"  [!] No se pudo instalar LibreOffice: {e}")
        avisar("      Atlas sigue funcionando; solo que no podrá mirar los documentos que hace.")
        return None


def sin_tarjeta_de_sonido() -> bool:
    """True en un equipo sin audio (un servidor, un contenedor)."""
    if not _es_linux():
        return False
    try:
        return not any(n.startswith(("pcm", "controlC"))
                       for n in os.listdir("/dev/snd"))
    except Exception:
        return True  # ni /dev/snd hay


def callar_audio_si_no_hay_tarjeta() -> None:
    """Fuerza SDL_AUDIODRIVER=dummy si no hay tarjeta de sonido.

    Evita que pygame pruebe ALSA en servidores sin audio. Si SDL_AUDIODRIVER ya está fijado, se
    respeta.
    """
    if os.environ.get("SDL_AUDIODRIVER"):
        return
    if sin_tarjeta_de_sonido():
        os.environ["SDL_AUDIODRIVER"] = "dummy"


# El orden de estas llamadas lo decide `core/instalador.py` (`asegurar_instalacion`).
