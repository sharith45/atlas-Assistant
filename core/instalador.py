# -*- coding: utf-8 -*-
"""Deja la máquina lista para Atlas: punto de entrada `asegurar_instalacion()`.

Un paso que falla no se reintenta en el mismo arranque durante unas horas.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from typing import Callable, List, Optional, Tuple

# Subir cuando cambien los pasos (no por requirements.txt, que ya entra en la
# huella). Fuerza una revisión completa.
VERSION_INSTALADOR = 3

_MARCA = "instalacion.json"


def _avisar_nada(_: str) -> None:
    pass


def _ruta_marca() -> Optional[str]:
    try:
        from core.paths import datos_dir
        return os.path.join(datos_dir(), _MARCA)
    except Exception:
        return None


def _raiz() -> str:
    try:
        from core.paths import app_root
        return app_root()
    except Exception:
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def huella_del_entorno() -> str:
    """Huella (sha256) del entorno: si cambia, hay que revisar la instalación. Es barata a
    propósito: solo lee un fichero y calcula su sha256.
    """
    h = hashlib.sha256()
    h.update(str(VERSION_INSTALADOR).encode())
    h.update(f"{sys.version_info[0]}.{sys.version_info[1]}".encode())
    h.update(sys.platform.encode())
    h.update(sys.prefix.encode())  # otro venv = otra instalación
    try:
        with open(os.path.join(_raiz(), "requirements.txt"), "rb") as f:
            h.update(f.read())
    except Exception:
        h.update(b"sin-requirements")
    return h.hexdigest()


def _leer_marca() -> dict:
    ruta = _ruta_marca()
    if not ruta or not os.path.isfile(ruta):
        return {}
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _guardar_marca(datos: dict) -> None:
    ruta = _ruta_marca()
    if not ruta:
        return
    try:
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(datos, f, indent=2)
    except Exception:
        pass


def ya_esta_lista() -> bool:
    """True si la última revisión completa, con este mismo entorno, salió bien.

    No sirve para saltarse el instalador: taparía cambios hechos a mano, como un paquete
    desinstalado.
    """
    marca = _leer_marca()
    return bool(marca.get("completa")) and marca.get("huella") == huella_del_entorno()


# `comprobar` debe ser barato: mirar un fichero, no levantar un proceso. `arreglar` devuelve (ok,
# detalle).


def _paso_dependencias() -> Tuple[bool, str]:
    from core import preparacion
    arreglo = preparacion.reparar_dependencias(_avisar_actual)
    faltan = preparacion.dependencias_que_faltan()
    if faltan:
        return False, "siguen faltando: " + ", ".join(sorted(faltan))
    return True, arreglo or ""


def _comprobar_dependencias() -> bool:
    from core import preparacion
    return not preparacion.dependencias_que_faltan()


def _comprobar_playwright() -> bool:
    from core import preparacion
    return preparacion.playwright_sin_driver() is None


def _paso_playwright() -> Tuple[bool, str]:
    from core import preparacion
    arreglo = preparacion.reparar_playwright(_avisar_actual)
    return preparacion.playwright_sin_driver() is None, arreglo or ""


def _comprobar_navegador() -> bool:
    """Hay navegador y arranca. Solo en Linux: en Windows lo trae el sistema."""
    from core import preparacion
    if not sys.platform.startswith("linux"):
        return True
    binarios = preparacion._binarios_chromium()
    if not binarios:
        return False
    return not any(preparacion._le_faltan_librerias(b) for b in binarios)


def _paso_navegador() -> Tuple[bool, str]:
    from core import preparacion
    arreglo = preparacion.reparar_navegador(_avisar_actual)
    return _comprobar_navegador(), arreglo or ""


def _comprobar_go() -> bool:
    from core import preparacion
    if not sys.platform.startswith("linux"):
        return True  # en Windows, Go es opcional y lo instala quien lo use
    return preparacion.hay_go()


def _paso_go() -> Tuple[bool, str]:
    from core import preparacion
    arreglo = preparacion.reparar_go(_avisar_actual)
    return preparacion.hay_go(), arreglo or ""


def _comprobar_ofimatica() -> bool:
    """Comprueba LibreOffice y sus fuentes, para las fotos de los documentos.

    Solo en Linux: en Windows se usa el Office instalado.
    """
    from core import preparacion
    if not sys.platform.startswith("linux"):
        return True
    return preparacion.hay_ofimatica()


def _paso_ofimatica() -> Tuple[bool, str]:
    from core import preparacion
    arreglo = preparacion.reparar_ofimatica(_avisar_actual)
    return _comprobar_ofimatica(), arreglo or ""


def _dir_motor() -> str:
    return os.path.join(_raiz(), "modulos", "whatsapp", "servidor")


def _binario_motor() -> str:
    """Ruta del binario del motor, tal como la resuelve el runtime.

    Usa `rutas.servidor_bin()`; compilar a otro nombre deja dos binarios y el viejo gana.
    """
    try:
        from modulos.whatsapp.rutas import servidor_bin
        return servidor_bin()
    except Exception:
        # Mismo nombre por defecto que `servidor_bin()`. Con otro, compilar deja dos
        # binarios y gana el viejo.
        nombre = "whatsapp.exe" if sys.platform == "win32" else "servidor"
        return os.path.join(_dir_motor(), nombre)


def _comprobar_motor_whatsapp() -> bool:
    """El motor de WhatsApp compilado y más nuevo que sus fuentes.

    Sin binario, Atlas cae a `go run`, que recompila en cada arranque.
    """
    ruta = _binario_motor()
    if not os.path.isfile(ruta):
        return False
    try:
        from modulos.whatsapp.motor_llamadas import _binario_al_dia
        return bool(_binario_al_dia(ruta))
    except Exception:
        return True  # Si no se puede comparar, no se recompila.


def _paso_motor_whatsapp() -> Tuple[bool, str]:
    from core import preparacion
    if not preparacion.hay_go():
        return False, "no hay Go con el que compilarlo"
    origen = os.path.join(_dir_motor(), "whatsapp")
    if not os.path.isdir(origen):
        return False, "no está el código del motor (modulos/whatsapp/servidor/whatsapp)"
    destino = _binario_motor()
    # Compila aparte y renombra encima del destino: en Linux no se escribe sobre un ejecutable en
    # marcha («text file busy»), pero sí se renombra.
    temporal = destino + ".nuevo"
    _avisar_actual("  [~] Compilando el motor de WhatsApp (una vez; luego arranca solo)…")
    try:
        # `./whatsapp` es el paquete Go, un directorio dentro de servidor/: el binario se llama
        # como diga `servidor_bin()`.
        r = subprocess.run(
            ["go", "build", "-o", os.path.basename(temporal), "./whatsapp"],
            cwd=_dir_motor(), capture_output=True, text=True, timeout=900)
    except Exception as e:
        return False, f"no se pudo compilar: {e}"
    if r.returncode != 0:
        try:
            os.remove(temporal)
        except Exception:
            pass
        return False, (r.stderr or "").strip()[:200] or "go build falló"
    # Si el destino es una carpeta (un binario con nombre de paquete, como `whatsapp`),
    # `os.replace` da Errno 21: por eso se mira `isdir` antes.
    if os.path.isdir(destino):
        try:
            os.remove(temporal)
        except Exception:
            pass
        return False, (f"el destino del binario es una carpeta, no un fichero: "
                       f"{destino} -- el nombre choca con un paquete Go; mira "
                       f"_NOMBRES_BINARIO en modulos/whatsapp/rutas.py")
    try:
        os.replace(temporal, destino)
    except Exception as e:
        try:
            os.remove(temporal)
        except Exception:
            pass
        # En Windows no se puede reemplazar un .exe en marcha: si falla así, es que el
        # motor está corriendo, no un error de compilación.
        return False, (f"compilado, pero no se pudo reemplazar el binario "
                       f"(¿el motor está en marcha?): {e}")
    return _comprobar_motor_whatsapp(), "motor de WhatsApp compilado"


# Solo se extraen los dos ejecutables, por nombre y huella (`escritorio/motor.py`). Su import va
# dentro de la función: no cargar el motor al arrancar.

# Tope del paquete descargado: trae los ejecutables de todas las plataformas.
# Si se supera, algo va mal y no se sigue leyendo.
_TOPE_DEL_PAQUETE = 80 * 1024 * 1024


def _carpeta_del_escritorio() -> str:
    """Ruta de `archivos/escritorio/agent-desktop-<versión>/`, sin crearla."""
    from escritorio import motor
    return os.path.join(_raiz(), "archivos", "escritorio", "agent-desktop-" + motor.ESCRITORIO_VERSION)


def ruta_del_escritorio_para_windows(arquitectura: str) -> str:
    """Ruta del agent-desktop de Windows para «x64» o «arm64», o `""` si no está o no pesa lo
    esperado.

    El transporte la usa para enviarlo a una PC, que comprueba su huella al recibirlo.
    """
    try:
        from escritorio import motor
        fijado = motor.ESCRITORIO_WINDOWS.get(str(arquitectura or "").strip().lower())
        if not fijado:
            return ""
        ruta = os.path.join(_carpeta_del_escritorio(), os.path.basename(fijado[0]))
        return ruta if os.path.isfile(ruta) and os.path.getsize(ruta) == fijado[1] else ""
    except Exception:
        return ""


def _comprobar_escritorio_windows() -> bool:
    """Comprueba los dos ejecutables y sus tamaños con dos `stat`. Se mira en cada arranque, sin
    atajo por la marca.
    """
    from escritorio import motor
    return all(ruta_del_escritorio_para_windows(a) for a in motor.ESCRITORIO_WINDOWS)


def _bajar_el_paquete(url: str) -> bytes:
    """Descarga el .tgz de npm en memoria, con tope. Usa urllib, sin npm ni Node."""
    import urllib.request
    peticion = urllib.request.Request(url, headers={"User-Agent": "atlas-instalador"})
    trozos, total = [], 0
    with urllib.request.urlopen(peticion, timeout=60) as respuesta:
        while True:
            trozo = respuesta.read(1 << 20)
            if not trozo:
                break
            total += len(trozo)
            if total > _TOPE_DEL_PAQUETE:
                raise ValueError(f"el paquete pasa de {_TOPE_DEL_PAQUETE // (1024 * 1024)} MB")
            trozos.append(trozo)
    return b"".join(trozos)


def sacar_del_paquete(datos: bytes, fijados: dict) -> Tuple[dict, str]:
    """Devuelve `({arquitectura: bytes}, motivo)`. Solo toma el nombre exacto; falla todo si no es
    fichero normal, aparece dos veces, no pesa lo fijado o no casa su sha256. No escribe en
    disco.
    """
    import io
    import tarfile
    try:
        tar = tarfile.open(fileobj=io.BytesIO(datos), mode="r:gz")
    except Exception as e:
        return {}, f"el paquete no se deja abrir ({type(e).__name__}: {e})"
    por_nombre = {fijado[0]: arquitectura for arquitectura, fijado in fijados.items()}
    sacados: dict = {}
    vistos: set = set()
    try:
        for miembro in tar:
            arquitectura = por_nombre.get(miembro.name)
            if arquitectura is None:
                continue
            nombre, bytes_, sha = fijados[arquitectura]
            if arquitectura in vistos:
                return {}, f"el paquete trae dos veces {nombre}"
            vistos.add(arquitectura)
            if not miembro.isreg():
                return {}, f"en el paquete, {nombre} no es un fichero normal"
            if miembro.size != bytes_:
                return {}, f"{nombre} pesa {miembro.size} bytes y tenía que pesar {bytes_}"
            fichero = tar.extractfile(miembro)
            contenido = fichero.read() if fichero is not None else b""
            if hashlib.sha256(contenido).hexdigest() != sha:
                return {}, f"{nombre} no tiene la huella fijada: es otro fichero"
            sacados[arquitectura] = contenido
    except Exception as e:
        return {}, f"el paquete está roto ({type(e).__name__}: {e})"
    finally:
        tar.close()
    faltan = [fijados[a][0] for a in fijados if a not in sacados]
    if faltan:
        return {}, "el paquete no trae " + ", ".join(faltan)
    return sacados, ""


def _paso_escritorio_windows() -> Tuple[bool, str]:
    """Baja el paquete fijado y deja los dos ejecutables en
    `archivos/escritorio/agent-desktop-<versión>/`, cada uno vía `.nuevo` y `os.replace`. Si algo
    falla, no deja nada y lo dice.
    """
    from escritorio import motor
    _avisar_actual("  [~] Bajando agent-desktop para las PC Windows (una vez: se lleva solo a cada PC que se conecta)…")
    try:
        datos = _bajar_el_paquete(motor.ESCRITORIO_PAQUETE)
    except Exception as e:
        return False, f"no se pudo bajar {motor.ESCRITORIO_PAQUETE} ({type(e).__name__}: {e})"
    sacados, motivo = sacar_del_paquete(datos, motor.ESCRITORIO_WINDOWS)
    if motivo:
        return False, motivo + "; no se dejó nada"
    carpeta = _carpeta_del_escritorio()
    for arquitectura, contenido in sacados.items():
        destino = os.path.join(carpeta, os.path.basename(motor.ESCRITORIO_WINDOWS[arquitectura][0]))
        temporal = destino + ".nuevo"
        try:
            os.makedirs(carpeta, exist_ok=True)
            with open(temporal, "wb") as f:
                f.write(contenido)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporal, destino)
        except Exception as e:
            try:
                os.remove(temporal)
            except Exception:
                pass
            return False, f"no se pudo guardar en {carpeta}: {e}"
    return _comprobar_escritorio_windows(), "agent-desktop para las PC Windows guardado (x64 y arm64)"


# `mayor_max` y `mayor_min` miran solo el número mayor; `minima` (primera válida) y `tope` (primera
# que ya no vale) comparan la versión entera.
VERSIONES_MAXIMAS = {
    "mcp": {
        "mayor_max": 1,
        "instalar": "mcp>=1.0,<2",
        "porque": ("en mcp 2.x `FastMCP` pasa a llamarse `MCPServer`; "
                   "browser/search/server.py hace `from mcp.server.fastmcp import FastMCP` "
                   "y con la 2.x el buscador entero no carga"),
    },
    # Usa la API interna de python-pptx 1.0 (duplicar diapositivas, gráficos y SmartArt).
    # Con 0.6, `duplicar_diapositiva` falla.
    "python-pptx": {
        "mayor_min": 1,
        "mayor_max": 1,
        "instalar": "python-pptx>=1.0.2,<2",
        "porque": ("el editor de presentaciones (herramientas/generador_pptx.py) usa la API de "
                   "python-pptx 1.x"),
    },
    # Debe pedir lo mismo que la línea correspondiente de requirements.txt.
    "edge-tts": {
        "minima": (7, 3, 1),
        "tope": (7, 4),
        "instalar": "edge-tts>=7.3.1,<7.4",
        "porque": ("desde el 10/10/2026 Microsoft rechaza con un 403 la firma de las anteriores a la 7.3 "
                   "(ni notas de voz, ni llamadas, ni la voz del panel), y la 7.4 no esta probada con las llamadas"),
    },
}


def _version_instalada(paquete: str) -> Optional[Tuple[int, ...]]:
    """La version instalada en numeros ("7.3.1" -> (7, 3, 1)), o None si no se sabe."""
    import re
    try:
        from importlib.metadata import version
        numeros = re.match(r"[0-9]+(?:[.][0-9]+)*", (version(paquete) or "").strip())
        return tuple(int(n) for n in numeros.group(0).split(".")) if numeros else None
    except Exception:
        return None


def versiones_incompatibles() -> dict:
    """{paquete: porque} de lo instalado que este codigo no sabe usar."""
    malas = {}
    for paquete, regla in VERSIONES_MAXIMAS.items():
        instalada = _version_instalada(paquete)
        if instalada is None:
            continue
        if (instalada[0] > regla.get("mayor_max", instalada[0])
                or instalada[0] < regla.get("mayor_min", 0)
                or instalada < regla.get("minima", ())
                or ("tope" in regla and instalada >= regla["tope"])):
            malas[paquete] = regla["porque"]
    return malas


def _comprobar_versiones() -> bool:
    return not versiones_incompatibles()


def _paso_versiones() -> Tuple[bool, str]:
    from core import preparacion
    malas = versiones_incompatibles()
    if not malas:
        return True, ""
    if preparacion._empaquetado():
        # En el ejecutable no hay pip: `sys.executable` es atlas.exe, y lanzarlo con
        # `-m pip` abriría otra Atlas.
        return False, "es un ejecutable: hay que compilarlo con " + ", ".join(
            VERSIONES_MAXIMAS[p]["instalar"] for p in malas)
    arreglados, fallidos = [], []
    for paquete in malas:
        regla = VERSIONES_MAXIMAS[paquete]
        _avisar_actual(f"  [~] {paquete} instalado no sirve ({regla['porque']}); "
                       f"poniendo {regla['instalar']}…")
        ok, salida = preparacion._pip("install", "--upgrade", regla["instalar"])
        if ok:
            arreglados.append(regla["instalar"])
        else:
            # Un paquete que falla no detiene a los demás: un fallo de mcp no puede dejar a
            # Atlas sin voz.
            fallidos.append(f"no se pudo instalar {regla['instalar']}: {salida[-200:]}")
    # Los metadatos ya leidos no valen: hay que volver a mirarlos.
    import importlib
    try:
        importlib.invalidate_caches()
    except Exception:
        pass
    if fallidos:
        return False, "; ".join(fallidos)
    if versiones_incompatibles():
        return False, "se instalo pero la version sigue sin ser la correcta"
    return True, "versiones corregidas: " + ", ".join(arreglados)


# Campos finales: esencial (sin él no se marca completa), caro (va tras el panel) y cara (la marca
# puede darla por revisada: `chrome --version`).
PASOS = (
    ("dependencias", "las librerías de Python", _comprobar_dependencias, _paso_dependencias, True, False, False),
    ("versiones", "las versiones de las librerías que importan", _comprobar_versiones, _paso_versiones, False, False, False),
    ("playwright", "Playwright con su driver", _comprobar_playwright, _paso_playwright, False, False, False),
    ("navegador", "el navegador y sus librerías", _comprobar_navegador, _paso_navegador, False, True, True),
    ("go", "Go (Sentinels y motor de WhatsApp)", _comprobar_go, _paso_go, False, True, False),
    ("ofimatica", "LibreOffice y sus fuentes (fotos de documentos)", _comprobar_ofimatica, _paso_ofimatica,
     False, True, False),
    ("motor_whatsapp", "el motor de WhatsApp compilado", _comprobar_motor_whatsapp, _paso_motor_whatsapp, False, True, False),
    # Su comprobación son dos `stat` y la marca no la tapa: un ejecutable borrado a mano se baja en
    # el arranque siguiente.
    ("escritorio_windows", "agent-desktop para las PC Windows que se conecten", _comprobar_escritorio_windows,
     _paso_escritorio_windows, False, True, False),
)

# `avisar` del paso en curso: los helpers de preparacion.py escriben por él sin
# recibirlo en cada firma.
_avisar_actual: Callable[[str], None] = print


def asegurar_instalacion(avisar: Callable[[str], None] = print,
                         forzar: bool = False,
                         solo: str = "todo") -> List[str]:
    """Revisa e instala lo que Atlas necesita. Nunca lanza excepciones.

    `solo`: "barato" (lo mínimo para importar), "caro" (descargas) o "todo". Devuelve los
    arreglos aplicados; vacía si no hizo falta nada.
    """
    global _avisar_actual
    _avisar_actual = avisar
    hechos: List[str] = []
    try:
        from core import preparacion
        # Fuera de los pasos, siempre: en un servidor sin tarjeta de sonido se calla SDL
        # antes de que nadie use pygame.
        try:
            preparacion.callar_audio_si_no_hay_tarjeta()
        except Exception:
            pass

        marca = _leer_marca()
        estado = dict(marca.get("pasos") or {})
        todo_lo_esencial = True
        primera_vez = not marca
        # La marca solo vale con la misma huella del entorno (requirements.txt, Python y
        # venv). Con otra huella se revisa todo.
        marca_sirve = (not forzar) and marca.get("huella") == huella_del_entorno()
        if not marca_sirve:
            # Con otra huella se olvida el estado anotado de todos los pasos: si no, un "ok"
            # viejo taparía la comprobación cara.
            for _paso in PASOS:
                if _paso[-1]:  # el último campo: comprobación cara
                    estado.pop(_paso[0], None)

        for clave, nombre, comprobar, arreglar, esencial, caro, cara in PASOS:
            if (solo == "barato" and caro) or (solo == "caro" and not caro):
                # Un paso esencial saltado que no quedó bien deja la instalación incompleta; sin
                # esto, la pasada cara cerraría la marca tapando un fallo de pip.
                if esencial and estado.get(clave) != "ok":
                    todo_lo_esencial = False
                continue
            # La marca solo tapa las comprobaciones caras (ver PASOS). Las baratas, un `stat`, se
            # miran siempre.
            if cara and marca_sirve and estado.get(clave) == "ok":
                continue
            try:
                if comprobar():
                    estado[clave] = "ok"
                    continue
            except Exception as e:
                avisar(f"  [!] No se pudo comprobar {nombre}: {e}")
                estado[clave] = "sin comprobar"
                continue

            if preparacion._fallo_reciente(f"instalador:{clave}"):
                estado[clave] = "se reintentará más tarde"
                if esencial:
                    todo_lo_esencial = False
                continue

            if primera_vez:
                avisar(f"  [~] Falta {nombre}; instalándolo…")
            try:
                ok, detalle = arreglar()
            except Exception as e:
                ok, detalle = False, str(e)
            if ok:
                estado[clave] = "ok"
                if detalle:
                    hechos.append(detalle)
            else:
                estado[clave] = f"falló: {detalle}"[:200]
                preparacion._anotar_fallo(f"instalador:{clave}")
                avisar(f"  [!] No se pudo dejar listo {nombre}: {detalle}")
                if esencial:
                    todo_lo_esencial = False

        # Solo cierra la marca una pasada que revise lo caro (`todo` o `caro`).
        # Una pasada solo barata guarda el avance sin cerrarla; la de detrás la cierra.
        _guardar_marca({
            "huella": huella_del_entorno(),
            "completa": bool(todo_lo_esencial and solo in ("todo", "caro")),
            "cuando": time.time(),
            "pasos": estado,
        })
    except Exception as e:
        # Instalar nunca puede impedir que Atlas abra.
        avisar(f"  [!] La instalación falló entera, se sigue igualmente: {e}")
    return hechos


def resumen() -> str:
    """Una línea con el estado de la instalación, para diagnóstico."""
    marca = _leer_marca()
    if not marca:
        return "sin instalar (no hay marca)"
    al_dia = marca.get("huella") == huella_del_entorno()
    pasos = marca.get("pasos") or {}
    malos = [k for k, v in pasos.items() if v != "ok"]
    return (f"{'al día' if al_dia else 'el entorno cambió: se revisará'}; "
            f"{len(pasos) - len(malos)}/{len(pasos)} pasos ok"
            + (f"; pendientes: {', '.join(malos)}" if malos else ""))
