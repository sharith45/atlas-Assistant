# -*- mode: python ; coding: utf-8 -*-
"""
Build --onedir de Atlas: una carpeta (dist/Atlas/) con Atlas.exe y todas sus
DLLs/recursos al lado, no un .exe único que autoextrae a un temp en cada
arranque. Con --onedir, `sys.executable` y la carpeta de recursos coinciden,
que es justo lo que core/paths.app_root() necesita para que .env,
agent_providers.json, logs/, el cortex y la bóveda de Obsidian se escriban
al lado del ejecutable y sobrevivan entre arranques -- ver core/paths.py.

Uso:
    python compilador/compilar.py
    # o directamente: pyinstaller compilador/atlas.spec --distpath dist --workpath build
"""
import os
import shutil
import sys
import playwright
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# Resolver la raíz del proyecto dinámicamente
_spec_dir = os.path.abspath(SPECPATH)
if os.path.basename(_spec_dir).lower() == "compilador":
    PROJECT_ROOT = os.path.dirname(_spec_dir)
else:
    PROJECT_ROOT = _spec_dir

PLAYWRIGHT_DRIVER = os.path.join(os.path.dirname(playwright.__file__), "driver")

# ── ¿COMPILACION CIFRADA? ──────────────────────────────────────────────────
#
# `compilador/compilar.py` cifra el codigo propio con PyArmor y nos pasa la
# carpeta espejo por estas variables de entorno. Si estan, se empaqueta el
# codigo CIFRADO; si no, el fuente en claro, exactamente como antes.
#
# Por que asi y no con dos `.spec`: el que decide es el compilador, y el `.spec`
# no tiene que saber de PyArmor mas que "coge esta carpeta en vez de la raiz".
# Ver el porque del cierre de imports en `compilador/cifrado.py`.
OBF_DIR = os.environ.get("ATLAS_OBF_DIR") or None
OBF_HIDDEN = os.environ.get("ATLAS_OBF_HIDDEN") or None
if OBF_DIR:
    print(f"[atlas.spec] CIFRADO: empaquetando el codigo de {OBF_DIR}")
    ENTRADA = os.path.join(OBF_DIR, "atlas.py")
    # SOLO el espejo protegido para los modulos propios: nada de la raiz en
    # claro, para que no se cuele un `.py` sin proteger. Los terceros estan en
    # site-packages (ya en sys.path), no en la raiz.
    PATHEX = [OBF_DIR]
    if OBF_DIR not in sys.path:
        sys.path.insert(0, OBF_DIR)
else:
    ENTRADA = os.path.join(PROJECT_ROOT, "atlas.py")
    PATHEX = [PROJECT_ROOT]

# El proyecto tiene que estar en el path ANTES de barrer sus paquetes: esto se
# evalua fuera de la aplicacion, con el cwd de PyInstaller.
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _submodulos(paquete, excluir=()):
    """Todos los modulos de un paquete, para que uno nuevo no se quede fuera.

    A MANO ESTO YA FALLABA, y de las dos formas posibles:

      · sobraba  `modulos.whatsapp.bridge_manager`, borrado en el port a Go
      · faltaban `perdidas`, `revisar`, `carriles` y `core.vigilante_bucle`

    Y falta uno de estos no se ve al compilar: se ve **en el arranque del .exe**,
    con un `ModuleNotFoundError` de un import que en el codigo esta perfecto.
    Ese es el peor sitio donde enterarse, asi que la lista se genera sola.

    Los bancos de pruebas se quedan fuera a proposito: no son parte de Atlas y
    arrastran dependencias que el ejecutable no necesita.
    """
    fuera = tuple(excluir)
    return [n for n in collect_submodules(paquete)
            if not any(n == e or n.startswith(e + ".") for e in fuera)]

# ── Recursos que van DENTRO de _internal (maquinaria propia de un paquete) ──
datas = [
    (PLAYWRIGHT_DRIVER, os.path.join("playwright", "driver")),
]

# playwright_stealth trae sus scripts de evasión (.js) como datos del propio paquete
datas += collect_data_files("playwright_stealth")

# ── Recursos que van AL LADO del .exe (en la raíz de dist/Atlas/) ──────────
#
# LA LISTA VIVE EN `compilador/recursos.py`, NO AQUI.
#
# Estaba escrita aqui abajo, y un `.spec` solo lo ejecuta PyInstaller: no se
# puede importar desde ningun otro sitio. Al probar Nuitka la unica salida era
# copiarla, y esta lista no es decoracion -- es la que decide que la boveda que
# viaja sea la PLANTILLA y no la de quien compila, y que el `.env` vaya sin
# claves. Dos copias de esa decision es una copia que algun dia no se actualiza,
# y eso no se ve al compilar: se ve cuando alguien abre el ejecutable que le
# mandaste y encuentra dentro tus conversaciones.
#
# Alli estan tambien los comentarios de por que viaja cada cosa -- y por que NO
# viajan los permisos, la configuracion de agentes ni el `.env` de verdad. Eso
# es lo unico que evita que alguien los "arregle" anadiendo lo que parece faltar.
from compilador.recursos import recursos_al_lado_del_exe, copiar_recursos  # noqa: E402

RECURSOS_AL_LADO_DEL_EXE = recursos_al_lado_del_exe(PROJECT_ROOT)


hiddenimports = [
    # PyQt6
    "PyQt6.QtWebEngineWidgets",
    "PyQt6.QtWebEngineCore",
    "PyQt6.QtNetwork",
    "PyQt6.QtSvg",
    "PyQt6.QtMultimedia",
    "PyQt6.QtCore",
    "PyQt6.QtGui",
    "PyQt6.QtWidgets",
    # Playwright
    "playwright.async_api",
    "playwright._impl._driver",
    # Herramientas
    "herramientas",
    "herramientas.generador_docx",
    "herramientas.generador_xlsx",
    "herramientas.generador_pptx",
    "herramientas.generador_pdf",
    "modulos.skills_installer",
    # WhatsApp y core van ENTEROS y generados, no a mano: ver `_submodulos`.
    # Librerías de audio y red
    "soundfile",
    "pyaudio",
    "edge_tts",
    "pygame",
    "requests",
    "numpy",
    # El motor del detector de voz. Trae DLLs nativas, asi que no basta con
    # que `core.vad` lo importe: hay que nombrarlo.
    "onnxruntime",
    "dotenv",
    "rich",
    "google.genai",
    # Parsers y documentos
    "docx2txt",
    "pypdf",
    "openpyxl",
    "pptx",
    "reportlab",
    "trafilatura",
    "bs4",
    "html2text",
    "youtube_transcript_api",
    "duckduckgo_search",
    "winsdk",
    "winsdk.windows.devices.geolocation",
    # Audio y Remuestreo
    "scipy",
    "scipy.signal",
    "scipy.signal._signaltools",
]

# LOS PAQUETES PROPIOS, ENTEROS Y AUTOMATICOS. Cualquier .py nuevo en `core/` o
# en `modulos/whatsapp/` entra solo en la compilacion desde el momento en que
# existe -- que es lo unico que evita el `ModuleNotFoundError` en el arranque
# del .exe por un import que en el codigo esta bien.
#
# CIFRADO: `collect_submodules` importa el paquete para recorrerlo, y el codigo
# cifrado no se puede importar sin el runtime aqui. Por eso, cuando se cifra, la
# lista de modulos propios NO se barre: la calcula `cifrado.py` leyendo el
# fuente en claro, junto con el cierre de imports (estandar + terceros) que la
# ofuscacion esconde al analizador. Ver la nota en `compilador/cifrado.py`.
if OBF_DIR and OBF_HIDDEN:
    import json as _json
    with open(OBF_HIDDEN, "r", encoding="utf-8") as _fh:
        hiddenimports += _json.load(_fh)
else:
    hiddenimports += _submodulos("core")
    hiddenimports += _submodulos("modulos", excluir=("modulos.whatsapp.pruebas",))
    hiddenimports += _submodulos("herramientas")
hiddenimports = sorted(set(hiddenimports))
print(f"[atlas.spec] {len(hiddenimports)} modulos a empaquetar "
      f"({'lista del cifrado' if OBF_DIR else 'los propios, barridos automaticamente'})")

a = Analysis(
    [ENTRADA],
    pathex=PATHEX,
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Frameworks pesados de ML no utilizados en Atlas
        "torch", "torchvision", "torchaudio",
        "cv2", "opencv_python", "opencv_python_headless",
        "sklearn", "scikit-learn",
        "vosk",
        "matplotlib",
        # Librerías de datos pesadas (Atlas usa estructuras nativas de Python y openpyxl)
        "pandas",
        "pyarrow", "llvmlite", "numba",
        # Bases de datos pesadas (Atlas usa sqlite3 y JSON)
        "sqlalchemy", "asyncpg", "psycopg2", "psycopg2_binary", "psycopg", "psycopg_binary", "MySQLdb",
        # Módulos innecesarios en runtime
        "tkinter", "_tkinter",
        "grpc", "sympy", "IPython", "jupyter",
        "boto3", "botocore",
        "opentelemetry",
        "pytest",
    ],
    noarchive=False,
    cipher=block_cipher,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Atlas",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=os.path.join(PROJECT_ROOT, "assets", "atlas_icon.png") if os.path.exists(
        os.path.join(PROJECT_ROOT, "assets", "atlas_icon.png")
    ) else None,
    # Sin firma de código (cuesta dinero, a propósito no se compra), pero
    # esto sí es gratis: nombre de producto, autor y versión declarados en
    # las Propiedades de Windows -- un .exe sin ningún dato ahí es la otra
    # mitad de por qué algo se ve "raro". Ver compilador/version_info.txt.
    version=os.path.join(os.path.dirname(os.path.abspath(SPEC)), "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="Atlas",
)

# ── Copiar los recursos "al lado del .exe" ────────────────────────────────
_dist_atlas = os.path.join(DISTPATH, "Atlas") if DISTPATH else os.path.join(PROJECT_ROOT, "dist", "Atlas")
copiar_recursos(PROJECT_ROOT, _dist_atlas)
