# -*- coding: utf-8 -*-
"""Dónde guarda WhatsApp sus datos: sesión, libreta, trazas y medios.

`datos/` va en .gitignore: son de quien usa Atlas, no del proyecto.
"""
import io
import os
import re
import sys
import shutil
import tempfile
import threading

from core.paths import app_root, is_frozen


def modulo_dir() -> str:
    """Carpeta de este módulo, en desarrollo y empaquetado.

    Con PyInstaller, `__file__` apunta a un zip sin escritura: la ruta va junto al ejecutable
    (`RECURSOS_AL_LADO_DEL_EXE`).
    """
    if is_frozen():
        return os.path.join(app_root(), "modulos", "whatsapp")
    return os.path.dirname(os.path.abspath(__file__))


def servidor_dir() -> str:
    """Carpeta donde vive el motor/servidor Go de WhatsApp."""
    env_dir = os.getenv("MOTOR_LLAMADAS_DIR")
    if env_dir and os.path.exists(env_dir):
        return env_dir
    if is_frozen():
        cand = os.path.join(app_root(), "modulos", "whatsapp", "servidor")
        if os.path.isdir(cand):
            return cand
    return os.path.join(modulo_dir(), "servidor")


# Nombres del binario, por orden; fuera de Windows, sin `.exe`.
# `whatsapp` no va por defecto: `servidor/` es una carpeta con ese nombre.
_NOMBRES_BINARIO = (
    ("whatsapp.exe", "whatsapp", "servidor.exe", "servidor")
    if sys.platform == "win32"
    else ("servidor", "whatsapp")
)


def servidor_bin() -> str:
    """Ruta al ejecutable binario del servidor Go de WhatsApp."""
    s_dir = servidor_dir()
    for base in (s_dir, os.path.join(modulo_dir(), "servidor")):
        for nombre in _NOMBRES_BINARIO:
            ruta = os.path.join(base, nombre)
            if os.path.isfile(ruta):
                return ruta
    if is_frozen():
        for nombre in _NOMBRES_BINARIO:
            cand = os.path.join(app_root(), "modulos", "whatsapp", "servidor", nombre)
            if os.path.isfile(cand):
                return cand
    # Nombre del binario cuando aún no existe: el que compilará el instalador.
    # Fuera de Windows debe ser `servidor`: `servidor/whatsapp` es el paquete Go.
    nombre_defecto = "whatsapp.exe" if sys.platform == "win32" else "servidor"
    return os.path.join(s_dir, nombre_defecto)


def _asegurar(ruta: str) -> str:
    _migrar_una_vez()
    os.makedirs(ruta, exist_ok=True)
    return ruta


def datos_dir() -> str:
    return _asegurar(os.path.join(modulo_dir(), "datos"))


def sesion_dir() -> str:
    """Carpeta de credenciales antiguas del puente de Node; ya nadie la escribe.

    La sesión vive en `meow.db`. Se mantiene para mudar instalaciones viejas (`_MUDANZAS`).
    """
    return _asegurar(os.path.join(modulo_dir(), "datos", "sesion"))


def medios_dir() -> str:
    """Medios en proceso (notas de voz, stickers, imágenes) en `archivos/medios/`, compartida por
    todo Atlas.
    """
    from core.paths import archivos_dir
    return archivos_dir("medios")


def temporales_dir() -> str:
    """Carpeta central de archivos temporales y búferes en proceso."""
    from core.paths import archivos_dir
    return archivos_dir("temporales")


def almacen_dir() -> str:
    """La libreta local (ver `almacen.py`): contactos, chats y mensajes."""
    return _asegurar(os.path.join(modulo_dir(), "datos", "almacen"))


def mensajes_dir() -> str:
    return _asegurar(os.path.join(modulo_dir(), "datos", "almacen", "chats"))


def logs_depuracion_dir() -> str:
    """Los .txt de depuración por contacto, dentro de `datos/`.

    Son conversaciones privadas: viven en la carpeta del módulo, para que se borren con él.
    """
    return _asegurar(os.path.join(modulo_dir(), "datos", "depuracion"))


_MUDANZAS = [
    (("workspace", "whatsapp_auth"), "sesion"),
    (("workspace", "whatsapp_contactos"), "almacen"),
    (("logs", "whatsapp_chats"), "depuracion"),
]

# La mudanza corre una vez por proceso. Va colgada de la resolución de rutas, no de la entrada del
# módulo: importar el almacén también la dispara.
_migracion_hecha = False


def _migrar_una_vez() -> None:
    global _migracion_hecha
    if _migracion_hecha:
        return
    # Se marca antes de mover: las rutas de destino vuelven a pasar por aquí, y sin
    # esto habría recursión infinita.
    _migracion_hecha = True
    for linea in _mudar_desde_workspace():
        print(f"[WhatsApp] Datos mudados al módulo: {linea}")


def _mudar_desde_workspace() -> list:
    """Mueve el contenido de `workspace/` de la organización de origen; no pisa archivos existentes.

    Devuelve la lista de lo movido.
    """
    movidos = []
    for partes, destino_nombre in _MUDANZAS:
        viejo = os.path.join(app_root(), *partes)
        if not os.path.isdir(viejo):
            continue
        destino = os.path.join(modulo_dir(), "datos", destino_nombre)
        try:
            contenido = os.listdir(viejo)
        except OSError:
            continue
        if not contenido:
            _borrar_si_vacio(viejo)
            continue
        os.makedirs(destino, exist_ok=True)
        movidos_aqui = 0
        for nombre in contenido:
            final = os.path.join(destino, nombre)
            if os.path.exists(final):
                continue
            try:
                shutil.move(os.path.join(viejo, nombre), final)
                movidos_aqui += 1
            except OSError as e:
                print(f"[WhatsApp] No se pudo mudar '{nombre}': {e}")
        if movidos_aqui:
            movidos.append(f"{os.path.join(*partes)} -> datos/{destino_nombre} ({movidos_aqui} archivos)")
        _borrar_si_vacio(viejo)
    return movidos


def _borrar_si_vacio(carpeta: str) -> None:
    try:
        if not os.listdir(carpeta):
            os.rmdir(carpeta)
    except OSError:
        pass

# Un solo escritor a la vez: el panel y el motor pueden guardar a la vez, y dos
# reescrituras cruzadas se pisan.
_CERROJO_DEL_ENV = threading.Lock()

# Valores que se escriben sin comillas: sin espacios, `#`, comillas ni barras
# invertidas, que python-dotenv leería distinto.
_VALOR_LLANO = re.compile(r"""[^\s"'#\\]*""")


def _valor_para_la_linea(valor: str) -> str:
    """Valor tras `CLAVE=`: entre comillas solo si hace falta.

    Dentro de comillas dobles, python-dotenv deshace barras, comillas y saltos de línea: se
    escapan antes.
    """
    v = str(valor).replace("\r", "")
    if _VALOR_LLANO.fullmatch(v):
        return v
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _valor_de_la_linea(crudo: str) -> str:
    """Lo contrario de `_valor_para_la_linea`, como lo lee python-dotenv."""
    v = crudo.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        escapes = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}
        return re.sub(r"\\(.)", lambda m: escapes.get(m.group(1), "\\" + m.group(1)), v[1:-1])
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1]
    return re.split(r"\s+#", v, maxsplit=1)[0].rstrip()


def leer_del_env(clave: str) -> str:
    """Devuelve el valor de `clave` del `.env`, o del entorno.

    No basta `os.getenv`: el `.env` solo se ve si antes se llamó a `load_dotenv()`.
    Se lee como python-dotenv, sin comillas ni escapes del panel.
    """
    import os as _os
    puesta = (_os.getenv(clave) or "").strip()
    if puesta:
        return puesta
    try:
        from core.paths import env_path
        for l in io.open(env_path(), encoding="utf-8"):
            l = l.strip()
            if l.startswith(clave + "="):
                return _valor_de_la_linea(l.split("=", 1)[1])
    except Exception:
        pass
    return ""


def guardar_en_env(clave: str, valor: str, ruta: str = None) -> bool:
    """Escribe o sustituye `clave` en el `.env`; por defecto, `ruta` es `core.paths`.

    Se escribe a un temporal que reemplaza al fichero, así no se rompe un enlace
    (en el VPS, `.env` apunta a /etc/atlas/atlas.env).
    """
    import os as _os
    if ruta is None:
        try:
            from core.paths import env_path
            ruta = env_path()
        except Exception as e:
            print(f"[WhatsApp] no encuentro el .env: {e}")
            return False

    valor = str(valor if valor is not None else "").replace("\r", "")
    linea = f"{clave}={_valor_para_la_linea(valor)}"
    real = _os.path.realpath(ruta)
    try:
        with _CERROJO_DEL_ENV:
            try:
                lineas = io.open(real, encoding="utf-8").read().split("\n")
            except FileNotFoundError:
                lineas = []
            nuevas, puesta = [], False
            for l in lineas:
                if l.strip().startswith(clave + "="):
                    if not puesta:
                        nuevas.append(linea)
                        puesta = True
                    continue
                nuevas.append(l)
            if not puesta:
                if nuevas and nuevas[-1].strip() != "":
                    nuevas.append("")
                nuevas.append(linea)
            texto = "\n".join(nuevas)

            temporal = None
            try:
                fd, temporal = tempfile.mkstemp(dir=_os.path.dirname(real), prefix="atlas_env_", suffix=".tmp")
                with io.open(fd, "w", encoding="utf-8", newline="\n") as f:
                    f.write(texto)
                if _os.path.exists(real):
                    shutil.copymode(real, temporal)
                _os.replace(temporal, real)
                temporal = None
            except OSError:
                if temporal:
                    try:
                        _os.remove(temporal)
                    except OSError:
                        pass
                with io.open(real, "w", encoding="utf-8", newline="\n") as f:
                    f.write(texto)
        _os.environ[clave] = valor
        return True
    except Exception as e:
        print(f"[WhatsApp] no pude guardar {clave} en el .env: {e}")
        return False
