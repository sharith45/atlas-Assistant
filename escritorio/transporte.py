# -*- coding: utf-8 -*-
"""Lanzamiento del escritorio, en esta máquina o en la PC vía Sentinel.

En la PC va por `mcp_call`, no por `cmd_exec`: PowerShell se come las refs.
"""

from __future__ import annotations

import base64
import hashlib
import os
import ntpath
import re
import shutil
import tempfile
import threading
import time
from typing import Any, Dict, Optional, Tuple

from escritorio import motor

# node_id -> {"exe", "version", "tmp", "t"}. Se recuerda unas horas (`_SE_RECUERDA`): cada consulta
# es un viaje por el túnel.
_EN_LA_PC: Dict[str, dict] = {}
_SE_RECUERDA = 3 * 3600.0

# Busca primero en ~/.atlas/escritorio, donde lo deja preparar_escritorio. La salida va en UTF-8:
# powershell.exe no cambia la página de códigos.
_GUION_WIN = (
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
    "$a = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') {'arm64'} else {'x64'}; "
    "$n = 'agent-desktop\\bin\\agent-desktop-win32-' + $a + '.exe'; $e = $null; "
    "$c = if ($env:USERPROFILE) { Join-Path $env:USERPROFILE '.atlas' } else { '' }; "
    "$s = if ($c) { Join-Path $c ('escritorio\\agent-desktop-" + motor.ESCRITORIO_VERSION + "-win32-' + $a + '.exe') } "
    "else { $null }; "
    "foreach ($p in @($s, $env:AGENT_DESKTOP_BIN, (Join-Path $env:APPDATA ('npm\\node_modules\\' + $n)))) "
    "{ if (-not $e -and $p -and (Test-Path -LiteralPath $p -PathType Leaf)) { $e = $p } }; "
    "if (-not $e) { $g = Get-Command agent-desktop.exe -ErrorAction SilentlyContinue; if ($g) { $e = $g.Source } }; "
    "if (-not $e) { $r = (& npm root -g) 2>$null | Select-Object -First 1; if ($r) { $p = Join-Path $r $n; "
    "if (Test-Path -LiteralPath $p -PathType Leaf) { $e = $p } } }; "
    "if ($e) { 'ATLAS_AD|' + $e + '|' + ((& $e --version) 2>$null) + '|' + $env:TEMP + '|' + "
    "[Environment]::GetFolderPath('MyPictures') } "
    "else { 'ATLAS_AD_NO|' + $env:TEMP + '|' + $a + '|' + $c }"
)
_GUION_SH = (
    'e=$(command -v agent-desktop 2>/dev/null); if [ -n "$e" ]; then '
    'echo "ATLAS_AD|$e|$($e --version 2>/dev/null)|${TMPDIR:-/tmp}"; else echo "ATLAS_AD_NO|${TMPDIR:-/tmp}"; fi'
)


# Las capturas no reciben un nombre elegido: quedan en este servidor y el agente las entrega al
# usuario si lo pidió.
_SIN_NOMBRE = ("[ERROR] Las capturas no se guardan con nombre: pide la captura sin más (`screenshot`) y, si hay "
               "que mandársela al usuario, dilo al terminar.")

# Lleva un fichero a la PC con la orden `guardar`, en base64 por la entrada estándar (admite 16
# MiB). Lo demás va por el canal de ficheros.
LLEVAR_POR_EL_AYUDANTE = 6_000_000
_PROHIBIDOS_EN_UN_NOMBRE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def nombre_para_la_pc(nombre: str, ruta_local: str = "") -> str:
    """Nombre de fichero válido en Windows, sin carpetas y con la extensión original."""
    base = os.path.basename(str(nombre or "").replace("\\", "/")) or os.path.basename(ruta_local) or "imagen"
    base = " ".join(_PROHIBIDOS_EN_UN_NOMBRE.sub(" ", base).split()).strip(" .") or "imagen"
    raiz, ext = os.path.splitext(base)
    real = os.path.splitext(ruta_local)[1].lower()
    if real and ext.lower() != real:
        raiz, ext = base, real
    return (raiz[:100] or "imagen") + (ext or real or ".png")


def _imagenes_de_esta_maquina() -> str:
    """Devuelve la carpeta Imágenes de esta máquina: la del registro de Windows (respeta OneDrive),
    o ~/Pictures.
    """
    try:
        import winreg
    except ImportError:
        winreg = None
    if winreg is not None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as clave:
                valor, _tipo = winreg.QueryValueEx(clave, "My Pictures")
            carpeta = os.path.expandvars(str(valor or ""))
            if carpeta and os.path.isdir(carpeta):
                return carpeta
        except OSError:
            pass
    return os.path.join(os.path.expanduser("~"), "Pictures")


class Transporte:
    """Las cuatro funciones de una máquina, y lo que hay que saber de ella."""

    def __init__(self, correr, capturar, menu, ayuda, donde: str, traer=None, es_windows: bool = True,
                 tmp: str = "", version: str = "", nodo: Any = None, instalado: bool = True, consola=None,
                 traer_foto=None, llevar=None, instalar=None, fallo_de_la_busqueda: str = ""):
        self.correr, self.capturar, self.menu, self.ayuda = correr, capturar, menu, ayuda
        # Respuesta de la PC a la búsqueda de agent-desktop; vacía si fue correcta.
        # Sin ella ni sus temporales no se sabe si la PC lo tiene.
        self.fallo_de_la_busqueda = fallo_de_la_busqueda
        # instalar(cual): compila ese ayudante en la máquina sin lanzarlo. None si queda resuelto o
        # si el transporte no sabe instalarlo.
        self.instalar = instalar
        self.consola = consola  # Lo que escribe el guion; solo guiones fijos del código.
        self.instalado = instalado
        self.donde = donde  # Para el modelo: «la PC 'DESKTOP-X'» o «esta máquina».
        # traer(ruta, borrar=True) -> (ruta_local, fallo). Con borrar=False no toca el fichero de
        # esa máquina y conserva su extensión.
        self.traer = traer
        # llevar(ruta_local, nombre, carpeta="imagenes") -> (ruta, fallo), o None si el transporte
        # no sabe. No pisa nada; "temporal" va a sus temporales.
        self.llevar = llevar
        # Para una captura, traer_foto: en la PC viene en JPEG y en una sola orden
        # (`_foto_en_una_orden`).
        self._traer_foto = traer_foto
        self.es_windows = es_windows
        self.tmp = tmp
        self.version = version  # versión de agent-desktop en esa máquina
        self.nodo = nodo              # None si es esta máquina

    @property
    def es_remoto(self) -> bool:
        return self.nodo is not None

    def temporal(self, nombre: str) -> str:
        """Una ruta en los temporales de ESA máquina."""
        carpeta = (self.tmp or ("C:\\Windows\\Temp" if self.es_windows else "/tmp")).rstrip("\\/")
        return carpeta + ("\\" if self.es_windows else "/") + nombre

    async def traer_foto(self, ruta: str):
        """Trae una captura de la máquina, en JPEG y en una sola orden si cabe; si no, con traer."""
        return await (self._traer_foto or self.traer)(ruta)


# Esta máquina

def local() -> Transporte:
    """Las ventanas de la máquina donde corre Atlas."""
    binario = motor.escritorio_binario_local()

    async def correr(argv, texto, plazo):
        if not binario:
            return {"ok": False, "no_instalado": True}
        return await motor._esc_correr_local(binario, argv, texto, plazo)

    async def capturar(argv, nombre=""):
        if nombre:
            return "", None, _SIN_NOMBRE
        if not binario:
            return "", None, motor._esc_no_instalado("esta máquina")
        ruta = os.path.join(tempfile.gettempdir(), f"atlas_escritorio_{int(time.time() * 1000)}.png")
        sobre, fallo = motor._esc_sobre(await motor._esc_correr_local(binario, list(argv) + [ruta], None, 60.0))
        if fallo:
            return "", None, fallo
        if not sobre.get("ok") or not os.path.isfile(ruta):
            return "", sobre, None
        return ruta, sobre, None

    async def traer(ruta, borrar=True):
        # Aquí nunca se borra nada: la ruta ya es de esta máquina.
        if os.path.isfile(ruta):
            return ruta, None
        return "", ("[ERROR] La captura no quedó guardada." if borrar else f"[ERROR] No existe el fichero {ruta}.")

    async def llevar(ruta_local, nombre, carpeta="imagenes"):
        """Copia local en Imágenes\\Atlas (o en temporales); no pisa nada."""
        if not os.path.isfile(ruta_local):
            return "", f"no existe {ruta_local}"
        destino = os.path.join(_imagenes_de_esta_maquina() if carpeta == "imagenes" else tempfile.gettempdir(), "Atlas")
        nombre = nombre_para_la_pc(nombre, ruta_local)
        raiz, ext = os.path.splitext(nombre)
        try:
            os.makedirs(destino, exist_ok=True)
            ruta, n = os.path.join(destino, nombre), 2
            while os.path.exists(ruta) and n < 500:
                ruta, n = os.path.join(destino, f"{raiz} ({n}){ext}"), n + 1
            shutil.copyfile(ruta_local, ruta)
        except OSError as e:
            return "", f"no se pudo copiar a {destino}: {e}"
        return ruta, None

    async def consola(guion):
        if os.name != "nt":
            return ""
        import asyncio
        import subprocess
        try:
            proceso = await asyncio.create_subprocess_exec(
                "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", guion,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW)
            salida, _errores = await asyncio.wait_for(proceso.communicate(), timeout=40.0)
        except Exception:
            return ""
        return salida.decode("utf-8", "replace")

    return Transporte(correr, capturar, motor._esc_menu_local, motor._esc_ayuda_local(binario), "esta máquina",
                      traer=traer, es_windows=os.name == "nt", tmp=tempfile.gettempdir(),
                      version=motor.ESCRITORIO_VERSION if binario else "", instalado=bool(binario), consola=consola,
                      llevar=llevar)


# En la PC remota

# JPEG con el tamaño en píxeles de las coordenadas. La salida se corta en 2 MiB y base64 suma un
# tercio: más grande va como fichero.
_FOTO_EN_LA_RESPUESTA = 1_400_000


def _guion_de_la_foto(ruta: str) -> str:
    """Script PowerShell: pasa el PNG `ruta` a JPEG, lo escribe en base64 tras
    `ATLAS_FOTO|ancho|alto|` y borra el PNG. Si no cabe, escribe `ATLAS_FOTO_GRANDE` y deja el
    PNG.
    """
    p = "'" + str(ruta).replace("'", "''") + "'"
    return (
        "$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Drawing; "
        f"$i=[System.Drawing.Image]::FromFile({p}); "
        "try { $w=$i.Width; $h=$i.Height; "
        "$c=[System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' } "
        "| Select-Object -First 1; "
        "$e=New-Object System.Drawing.Imaging.EncoderParameters(1); "
        "$e.Param[0]=New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [long]80); "
        "$m=New-Object System.IO.MemoryStream; $i.Save($m, $c, $e); $b=$m.ToArray() } finally { $i.Dispose() }; "
        f"if ($b.Length -gt {_FOTO_EN_LA_RESPUESTA}) {{ 'ATLAS_FOTO_GRANDE|' + $b.Length }} "
        f"else {{ Remove-Item -Force -LiteralPath {p} -ErrorAction SilentlyContinue; "
        "'ATLAS_FOTO|' + $w + '|' + $h + '|' + [Convert]::ToBase64String($b) }"
    )


async def _foto_en_una_orden(llamar, nodo, ruta_pc: str, traer, es_win: bool = True) -> Tuple[str, Optional[str]]:
    """Trae una captura de la PC en una sola orden (`_FOTO_EN_LA_RESPUESTA`). Devuelve (ruta en este
    servidor, fallo); si no cabe o no hay JPEG, la trae con `traer`.
    """
    if es_win:
        try:
            res = await llamar(nodo, "cmd_exec", {"command": _guion_de_la_foto(ruta_pc), "workdir": "", "timeout": 40},
                               timeout=55.0)
            hallado = re.search(r"ATLAS_FOTO\|(\d+)\|(\d+)\|([A-Za-z0-9+/=]+)", str((res or {}).get("stdout") or ""))
            datos = base64.b64decode(hallado.group(3)) if hallado else b""
            if datos[:2] == b"\xff\xd8":
                from core.canal_archivos import carpeta_de_paso
                destino = os.path.join(carpeta_de_paso(), f"escritorio_{int(time.time() * 1000)}.jpg")
                with open(destino, "wb") as f:
                    f.write(datos)
                return destino, None
        except Exception:
            pass
    return await traer(ruta_pc)


async def _sitio_en_la_pc(nodo) -> dict:
    """Dónde está agent-desktop en esa PC: {"exe", "version", "tmp"}. Sin `exe` si no está; `error`
    dice lo que contestó la PC.
    """
    from os_agent.remote_dispatch import _es_windows, _llamar
    previo = _EN_LA_PC.get(nodo.node_id)
    if previo and previo.get("exe") and time.time() - previo.get("t", 0) < _SE_RECUERDA:
        return previo
    guion = _GUION_WIN if _es_windows(nodo) else _GUION_SH
    res = await _llamar(nodo, "cmd_exec", {"command": guion, "workdir": "", "timeout": 40}, timeout=55.0)
    # Tras sus temporales, el guion mira su carpeta Imágenes real, también si está en OneDrive.
    hallado = re.search(r"ATLAS_AD\|([^|\r\n]+)\|([^|\r\n]*)\|([^|\r\n]*)(?:\|([^\r\n]*))?", str(res.get("stdout") or ""))
    if not hallado:
        # Tras sus temporales, el guion devuelve también su arquitectura y su carpeta de Atlas
        # (`_GUION_WIN`).
        sin = re.search(r"ATLAS_AD_NO\|([^|\r\n]*)(?:\|([^|\r\n]*))?(?:\|([^\r\n]*))?", str(res.get("stdout") or ""))
        sitio = {"exe": "", "tmp": sin.group(1).strip() if sin else "",
                 "arq": ((sin.group(2) or "").strip() if sin else ""), "atlas": ((sin.group(3) or "").strip() if sin else ""),
                 "error": " ".join(str(res.get("error") or res.get("stderr") or "").split())[:240]}
        _apuntar_la_busqueda(nodo, sitio)
        return sitio
    sitio = {"exe": hallado.group(1).strip(), "version": hallado.group(2).strip(),
             "tmp": hallado.group(3).strip(), "imagenes": (hallado.group(4) or "").strip(), "t": time.time()}
    _EN_LA_PC[nodo.node_id] = sitio
    _apuntar_la_busqueda(nodo, sitio)
    return sitio


# Última línea del registro con lo que contestó cada PC a la búsqueda: node_id -> línea.
_BUSQUEDA_DICHA: Dict[Any, str] = {}


def _apuntar_la_busqueda(nodo, sitio: dict) -> None:
    """Anota en el registro lo que contestó esa PC a la búsqueda de agent-desktop, solo si cambió
    desde la última vez.
    """
    if sitio.get("exe"):
        linea = f"agent-desktop está en {sitio['exe']} ({sitio.get('version') or 'sin versión'})"
    else:
        linea = (f"agent-desktop no está (arquitectura {sitio.get('arq') or 'sin decir'}, carpeta de Atlas "
                 f"{sitio.get('atlas') or 'sin decir'})" + (f"; contestó: {sitio['error']}" if sitio.get("error") else ""))
    suyo = getattr(nodo, "node_id", None)
    if _BUSQUEDA_DICHA.get(suyo) == linea:
        return
    _BUSQUEDA_DICHA[suyo] = linea
    motor.logger.info(f"[Escritorio] En la PC '{getattr(nodo, 'name', '')}': {linea}")


# Textos que pone este servidor si la orden no llegó a la PC o no volvió su respuesta. No indican
# que el programa no se pudo lanzar.
_PERDIDA_POR_EL_CAMINO = ("Tiempo de espera agotado", "La PC se desconectó", "Error en la comunicación con la PC",
                          "Respuesta inesperada de la PC", "No hay ninguna PC conectada",
                          "La conexión con la PC aún no está lista", "El servidor web que sostiene el túnel")


def _se_perdio_por_el_camino(res: dict) -> bool:
    """True si la orden se perdió por el túnel (plazo agotado aquí, PC desconectada o orden
    soltada), no por no poder lanzarse allí. Llega sin `output`.
    """
    if not isinstance(res, dict):
        return False
    if res.get("timed_out") or res.get("soltada"):
        return True
    return str(res.get("error") or "").startswith(_PERDIDA_POR_EL_CAMINO)


# node_id -> hora del último viaje perdido por el túnel. Un corte se rehace al instante: no cuenta
# como intento sin efecto (`MAX_SIN_EFECTO`).
_CORTES: Dict[Any, float] = {}


def _apuntar_corte(nodo) -> None:
    """Un viaje a esa PC se acaba de perder por el camino."""
    suyo = getattr(nodo, "node_id", None)
    if suyo is not None:
        _CORTES[suyo] = time.time()


def ultimo_corte(nodo_id) -> float:
    """Cuándo se perdió por el camino el último viaje a la PC `nodo_id` (0 si nunca, o si no es una PC)."""
    return float(_CORTES.get(nodo_id, 0.0)) if nodo_id is not None else 0.0


def _sin_respuesta(res) -> bool:
    """True si el viaje se perdió por el túnel sin respuesta (ni `output` ni `stdout`). Un plazo
    agotado en la PC sí responde y no cuenta.
    """
    return (isinstance(res, dict) and not res.get("ok") and "output" not in res and "stdout" not in res
            and _se_perdio_por_el_camino(res))


# Segundos de espera antes de reintentar la instalación del ayudante, si la anterior se perdió por
# el camino.
REINTENTAR_LA_INSTALACION = 60.0


async def remoto(nodo) -> Transporte:
    """Las ventanas de la PC de ese nodo: todo se lanza allí, por el Sentinel."""
    from os_agent.remote_dispatch import _error_pc, _es_windows, _llamar, _tamanos_en_la_pc
    win = _es_windows(nodo)
    sitio = await _sitio_en_la_pc(nodo)
    # Si la PC no es la principal, la nombra con su apodo.
    donde = nombre_de_la_pc(nodo) + (f" (la PC contestó: {sitio['error']})" if sitio.get("error") else "")

    async def correr(argv, texto, plazo):
        if not sitio.get("exe"):
            return {"ok": False, "no_instalado": True}
        orden = list(argv) + (["--", str(texto)] if texto is not None else [])
        res = await _llamar(nodo, "mcp_call", {"command": sitio["exe"], "args": orden, "input": "", "workdir": "",
                                               "env": {}, "timeout": int(plazo)}, timeout=plazo + 15)
        if not res.get("ok") and "output" not in res and _se_perdio_por_el_camino(res):
            # Tras un corte, agent-desktop sigue en su sitio y la orden pudo hacerse allí: no se
            # borra su ruta. Se responde como `ayuda`.
            _apuntar_corte(nodo)
            return {"ok": False, "timed_out": bool(res.get("timed_out")), "por_el_camino": True,
                    "error": f"la orden no contestó desde la PC '{nodo.name}' "
                             f"({' '.join(str(res.get('error') or 'sin detalle').split())[:160]})"}
        if not res.get("ok") and "output" not in res:
            # La ruta guardada pudo dejar de existir: la próxima vez se vuelve a buscar.
            _EN_LA_PC.pop(nodo.node_id, None)
            return {"ok": False, "error": f"la PC '{nodo.name}' no pudo lanzar agent-desktop: "
                                          f"{res.get('error') or 'sin detalle'}"}
        if res.get("timed_out"):
            return {"ok": False, "timed_out": True,
                    "error": f"agent-desktop no contestó en {int(plazo)} s en la PC '{nodo.name}'"}
        return {"ok": True, "output": str(res.get("output") or ""), "stderr": str(res.get("stderr") or ""),
                "exit_code": res.get("exit_code")}

    async def traer(ruta_pc, borrar=True):
        """Trae un fichero de los temporales de la PC a este servidor. Con `borrar=True` (por
        defecto) lo borra de la PC; con `borrar=False` es un fichero del usuario que no se toca.
        """
        from core.canal_archivos import guion_borrar, traer_del_nodo
        marca = int(time.time() * 1000)
        extension = (os.path.splitext(str(ruta_pc).replace("\\", "/"))[1].lower() or ".png") if not borrar else ".png"
        try:
            bytes_ = (await _tamanos_en_la_pc(nodo, [ruta_pc])).get(0)
            if not bytes_:
                return "", (f"[ERROR] La captura no quedó guardada en la PC '{nodo.name}'." if borrar else
                            f"[ERROR] En la PC '{nodo.name}' no está el fichero {ruta_pc} (o está vacío).")
            traida = await traer_del_nodo(nodo.node_id, ruta_pc, bytes_, win, f"escritorio_{marca}{extension}",
                                          lambda *_a, **_k: None)
        finally:
            if borrar:
                try:
                    await _llamar(nodo, "cmd_exec", {"command": guion_borrar(ruta_pc, win), "workdir": "",
                                                     "timeout": 20}, timeout=30.0)
                except Exception:
                    pass
        if not traida.get("ok"):
            return "", _error_pc(nodo, traida, "No se pudo traer la captura" if borrar else "No se pudo traer el fichero")
        return traida["ruta"], None

    async def llevar(ruta_local, nombre, carpeta="imagenes"):
        """Deja un fichero de este servidor en Imágenes de Atlas de la PC («temporal»: sus
        temporales). Devuelve (ruta, fallo).

        Hasta LLEVAR_POR_EL_AYUDANTE, orden `guardar` (no pisa nada); lo demás, por el canal.
        """
        from core.canal_archivos import llevar_al_nodo
        if not os.path.isfile(ruta_local):
            return "", f"no existe {ruta_local}"
        if not win:
            return "", "llevar ficheros a la PC solo está hecho para Windows"
        nombre = nombre_para_la_pc(nombre, ruta_local)
        raiz_pc = (str(sitio.get("imagenes") or "").rstrip("\\/") if carpeta == "imagenes"
                   else str(sitio.get("tmp") or "").rstrip("\\/"))
        if "\ufffd" in raiz_pc:
            raiz_pc = ""  # Sin carpeta conocida: solo el nombre, y el ayudante la pone.
        carpeta_pc = (raiz_pc + "\\Atlas") if raiz_pc else ""
        tam = os.path.getsize(ruta_local)
        if tam <= LLEVAR_POR_EL_AYUDANTE:
            with open(ruta_local, "rb") as f:
                datos = f.read()
            sha = hashlib.sha256(datos).hexdigest()
            # Sin carpeta conocida, solo el nombre: el ayudante lo pone en la suya.
            carga = {"ruta": (carpeta_pc + "\\" + nombre) if carpeta_pc else nombre,
                     "datos": base64.b64encode(datos).decode("ascii"), "sha256": sha}
            corregida = dudosa = False
            while True:
                res = await ayuda("guardar", carga, 120.0)
                dicho = motor._esc_json_del_ayudante(res)
                if dicho.get("ok") and dicho.get("ruta") and str(dicho.get("sha256") or "").lower() == sha:
                    return str(dicho["ruta"]), None
                error = str(dicho.get("error") or "")
                if (error == "fuera_de_su_carpeta" and carpeta == "imagenes" and dicho.get("imagenes")
                        and not corregida):
                    corregida = True
                    sitio["imagenes"] = str(dicho["imagenes"]).rstrip("\\/").rsplit("\\", 1)[0]
                    carga = dict(carga, ruta=nombre)
                    continue
                # Dudosa: se perdió por el túnel, o el ayudante pasó su plazo y lo cortó la PC (pudo dejarla a medias).
                dudosa_ahora = isinstance(res, dict) and bool(res.get("por_el_camino") or res.get("timed_out"))
                if dudosa_ahora and not dudosa:
                    dudosa = True
                    continue
                break
            if error == "fuera_de_su_carpeta":
                return "", "la PC no deja guardarlo fuera de su carpeta Imágenes\\Atlas"
            if error == "no_hay_carpeta_imagenes":
                return "", "en esa PC Windows no encuentra la carpeta Imágenes, así que no hay dónde dejarlo"
            if dudosa_ahora:
                return "", (f"{res.get('error') or 'la PC no contestó'}; no se mandó por otro camino para no dejarlo "
                            f"dos veces")
        # Nombre libre en la carpeta que conoce la PC, sin pisar nada suyo.
        raiz, ext = os.path.splitext(nombre)

        def citar(texto):
            return "'" + str(texto).replace("'", "''") + "'"
        de_donde = "[Environment]::GetFolderPath('MyPictures')" if carpeta == "imagenes" else "$env:TEMP"
        guion = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                 f"$p={de_donde}; if (-not $p -or -not [System.IO.Path]::IsPathRooted($p)) {{ 'ATLAS_SIN_CARPETA' }} "
                 "else { $d=Join-Path $p 'Atlas'; New-Item -ItemType Directory -Force -Path $d | Out-Null; "
                 f"$r=Join-Path $d {citar(nombre)}; $i=2; while (Test-Path -LiteralPath $r) "
                 f"{{ $r=Join-Path $d ({citar(raiz)} + ' (' + $i + ')' + {citar(ext)}); $i++ }}; 'ATLAS_LIBRE|' + $r }}")
        res = await _llamar(nodo, "cmd_exec", {"command": guion, "workdir": "", "timeout": 30}, timeout=45.0)
        if _se_perdio_por_el_camino(res):
            _apuntar_corte(nodo)
        if "ATLAS_SIN_CARPETA" in str(res.get("stdout") or ""):
            return "", (f"en esa PC Windows no encuentra la carpeta {'Imágenes' if carpeta == 'imagenes' else 'de temporales'}"
                        f", así que no hay dónde dejarlo")
        libre = re.search(r"ATLAS_LIBRE\|([^\r\n]+)", str(res.get("stdout") or ""))
        if not libre:
            return "", _error_pc(nodo, res, "No se pudo preparar la carpeta")
        destino = libre.group(1).strip()
        llevado = await llevar_al_nodo(nodo.node_id, ruta_local, destino, win, lambda *_a, **_k: None)
        if not llevado.get("ok") and _se_perdio_por_el_camino(llevado):
            _apuntar_corte(nodo)
        if not llevado.get("ok"):
            return "", _error_pc(nodo, llevado, "No se pudo llevar el fichero")
        return destino, None

    async def traer_foto(ruta_pc):
        return await _foto_en_una_orden(_llamar, nodo, ruta_pc, traer, win)

    async def capturar(argv, nombre=""):
        if nombre:
            return "", None, _SIN_NOMBRE
        if not sitio.get("exe"):
            return "", None, motor._esc_no_instalado(donde)
        carpeta = (sitio.get("tmp") or ("C:\\Windows\\Temp" if win else "/tmp")).rstrip("\\/")
        ruta_pc = carpeta + ("\\" if win else "/") + f"atlas_escritorio_{int(time.time() * 1000)}.png"
        sobre, fallo = motor._esc_sobre(await correr(list(argv) + [ruta_pc], None, 60.0))
        if fallo:
            return "", None, fallo
        if not sobre.get("ok"):
            return "", sobre, None
        ruta, fallo = await traer_foto(ruta_pc)
        return (ruta, sobre, None) if ruta else ("", None, fallo)

    async def menu(nombre, amplio, abrir=True):
        # El catálogo del menú Inicio sale de PowerShell (`Get-StartApps`),
        # así que se ejecuta por `cmd_exec`.
        if not win:
            return {"estado": "ninguna"}
        res = await _llamar(nodo, "cmd_exec", {"command": motor.escritorio_guion_del_menu(nombre, amplio, abrir),
                                               "workdir": "", "timeout": 40}, timeout=55.0)
        return motor._esc_del_menu(str(res.get("stdout") or ""))

    async def por_la_entrada(argumentos, entrada):
        """powershell.exe por el lanzador de procesos del Sentinel, con su código por la entrada estándar."""
        res = await _llamar(nodo, "mcp_call", {"command": "powershell.exe", "args": list(argumentos), "input": entrada,
                                               "workdir": "", "env": {}, "timeout": 120}, timeout=135.0)
        if _sin_respuesta(res):
            sitio["instalacion_por_el_camino"] = True  # Corte del túnel; ver `ayuda`.
        fallo = res.get("error") or res.get("stderr") or ("no terminó en 120 s" if res.get("timed_out") else "")
        return str(res.get("output") or ""), str(fallo or "")

    async def por_la_linea(guion):
        """Respaldo: instala con el guion de una línea por `cmd_exec`."""
        res = await _llamar(nodo, "cmd_exec", {"command": guion, "workdir": "", "timeout": 90}, timeout=105.0)
        if _sin_respuesta(res):
            sitio["instalacion_por_el_camino"] = True
        return str(res.get("stdout") or ""), str(res.get("stderr") or res.get("error") or "")

    async def instalar(cual):
        """Deja compilado el ayudante `cual` en esa PC sin lanzarlo. None si queda resuelto; si se
        perdió por el túnel, devuelve lo que `ayuda` (`por_el_camino`). Una a la vez por PC y
        ayudante.
        """
        import asyncio
        if not win:
            return {"ok": False, "no_hay": True}
        huella = motor.escritorio_huella_del_ayudante(cual)
        while sitio.get("huella_del_" + cual) != huella:
            # Si se pierde por el túnel no sella la huella: reintenta tras
            # REINTENTAR_LA_INSTALACION. Nunca `no_hay` mientras tanto (relanzaría sin vigía).
            espera = float(sitio.get("reintentar_" + cual) or 0.0) - time.time()
            if espera > 0:
                # Sin viaje a la PC no hay corte que apuntar: el agente añadiría un aviso de que
                # pudo hacerse, aunque no se lanzó.
                return {"ok": False, "por_el_camino": True,
                        "error": (f"la conexión con la PC '{nodo.name}' se cortó mientras se preparaba "
                                  f"{motor.escritorio_nombre_del_ayudante(cual)}: se vuelve a intentar dentro de "
                                  f"{int(espera) + 1} s")}
            mia, otra = _turno_de_instalar(nodo.node_id, cual)
            if otra is not None:
                # Si ya hay una instalación en curso, se espera a ella (protegida: parar esta no la
                # corta) y se queda con lo que dejó.
                try:
                    hecho = await asyncio.shield(asyncio.wrap_future(otra))
                except Exception:
                    hecho = None
                if hecho and hecho[2] == huella and sitio.get("huella_del_" + cual) != huella:
                    sitio[cual] = hecho[0]
                    if not hecho[0]:
                        sitio["por_que_no_" + cual] = hecho[1]
                    sitio["huella_del_" + cual] = huella
                    sitio.pop("reintentar_" + cual, None)
                continue
            hecho = None
            try:
                sitio["instalacion_por_el_camino"] = False
                ruta, motivo = await motor.escritorio_instalar_ayudante(cual, por_la_entrada, por_la_linea)
                if not ruta and sitio.get("instalacion_por_el_camino"):
                    # Una instalación perdida por el túnel no avisa al registro; un fallo de
                    # compilación en el reintento sí se escribe.
                    sitio[cual] = ruta
                    sitio.pop("huella_del_" + cual, None)
                    sitio["reintentar_" + cual] = time.time() + REINTENTAR_LA_INSTALACION
                    _apuntar_corte(nodo)
                    motor.logger.info(f"[Escritorio] En la PC '{nodo.name}' la instalación de "
                                      f"{motor.escritorio_nombre_del_ayudante(cual)} se perdió por el túnel; se reintenta "
                                      f"en {int(REINTENTAR_LA_INSTALACION)} s")
                    return {"ok": False, "por_el_camino": True,
                            "error": (f"la conexión con la PC '{nodo.name}' se cortó mientras se preparaba "
                                      f"{motor.escritorio_nombre_del_ayudante(cual)}: se vuelve a intentar dentro de "
                                      f"{int(REINTENTAR_LA_INSTALACION)} s")}
                if not ruta and sitio.get(cual) and sitio.get("huella_del_" + cual) == huella:
                    # Un fallo no pisa una instalación buena de esta misma versión que ya dejó otra
                    # llamada.
                    hecho = (sitio[cual], "", huella)
                    return None
                sitio[cual] = ruta
                if not ruta:
                    sitio["por_que_no_" + cual] = motivo
                    if sitio.get("avisado_" + cual) != huella:
                        # Avisa al registro una vez por versión del ayudante, solo ante un fallo
                        # real: sin ese aviso el escritorio queda sin manos.
                        sitio["avisado_" + cual] = huella
                        motor.logger.warning(f"[Escritorio] En la PC '{nodo.name}' no se pudo preparar "
                                             f"{motor.escritorio_nombre_del_ayudante(cual)}: {motivo}")
                sitio["huella_del_" + cual] = huella
                sitio.pop("reintentar_" + cual, None)
                hecho = (ruta, motivo, huella)
            finally:
                _fin_de_instalar(nodo.node_id, cual, mia, hecho)
        return None

    async def ayuda(accion, carga, plazo):
        # Compila el ayudante en la PC al cambiar su código: va por `mcp_call` (16 MiB) o, si no
        # cabe, por `cmd_exec`. Un nodo confinado rechaza ambos.
        if not win or not sitio.get("exe"):
            return {"ok": False, "no_hay": True}
        cual = motor.escritorio_cual_ayudante(accion)
        corte = await instalar(cual)
        if corte is not None:
            return corte
        if not sitio.get(cual):
            return {"ok": False, "no_hay": True, "error": sitio.get("por_que_no_" + cual, "")}
        orden, entrada = motor.escritorio_entrada_del_ayudante(
            accion, dict(carga, exe=sitio["exe"]) if accion == "orden" else carga)
        res = await _llamar(nodo, "mcp_call", {"command": sitio[cual], "args": orden, "input": entrada,
                                               "workdir": "", "env": {}, "timeout": int(plazo)}, timeout=plazo + 15)
        if not res.get("ok") and "output" not in res:
            if _se_perdio_por_el_camino(res):
                # La orden pudo hacerse aunque la respuesta se perdiera: no se pasa al respaldo,
                # que la repetiría a ciegas. Devuelve `por_el_camino`.
                _apuntar_corte(nodo)
                return {"ok": False, "timed_out": bool(res.get("timed_out")), "por_el_camino": True,
                        "error": f"la orden no contestó desde la PC '{nodo.name}' "
                                 f"({' '.join(str(res.get('error') or 'sin detalle').split())[:160]})"}
            # Si la orden no llegó a lanzarse (el ayudante se borró, o un nodo confinado no lo
            # deja), no se ejecutó nada: no hay nada que repetir.
            sitio[cual] = ""
            return {"ok": False, "no_hay": True}
        if res.get("timed_out"):
            return {"ok": False, "timed_out": True,
                    "error": f"la orden no contestó en {int(plazo)} s en la PC '{nodo.name}'"}
        return {"ok": True, "output": str(res.get("output") or ""), "stderr": str(res.get("stderr") or ""),
                "exit_code": res.get("exit_code")}

    async def consola(guion):
        if not win:
            return ""
        res = await _llamar(nodo, "cmd_exec", {"command": guion, "workdir": "", "timeout": 40}, timeout=55.0)
        return str(res.get("stdout") or "")

    return Transporte(correr, capturar, menu, ayuda, donde, traer=traer, traer_foto=traer_foto, es_windows=win,
                      tmp=str(sitio.get("tmp") or ""), version=str(sitio.get("version") or ""), nodo=nodo,
                      instalado=bool(sitio.get("exe")), consola=consola, llevar=llevar, instalar=instalar,
                      fallo_de_la_busqueda=str(sitio.get("error") or "") if not sitio.get("exe") else "")


# Qué escritorio toca

def donde_hay_escritorio(target: Optional[str] = None) -> Tuple[str, Any, str]:
    """Devuelve `(modo, nodo, motivo)`: dónde están las ventanas. `modo` es "pc" (`nodo` es su
    sesión), "local" (este equipo) o "" (`motivo` lo explica).

    En el servidor no hay ventanas: «vps» no es un destino.
    """
    from core import entorno as _entorno
    pedido = _entorno._equipo_pedido(target, None)
    if pedido is None and isinstance(target, str) and _entorno._FORMA_ID_DE_EQUIPO.match(target.strip()):
        # Un equipo pedido que ya no está en el registro de equipos (una PC temporal caducada, por
        # ejemplo) no se sustituye por otro: se devuelve el motivo.
        return "", None, ("ese equipo ya no está entre los suyos (si era una PC temporal, caducó): no puedo ver ni "
                          "manejar sus ventanas")
    if pedido is not None:
        vivo = bool(getattr(pedido, "online", False)) and not bool(getattr(pedido, "esta_expirado", False))
        nombre = getattr(pedido, "nombre_visible", "") or getattr(pedido, "name", "") or "ese equipo"
        if not vivo:
            return "", None, f"«{nombre}» no está conectado: no puedo ver ni manejar sus ventanas"
        nodo = pedido
    else:
        nodo = _entorno._nodo_conectado()
    if nodo is not None and not _entorno._es_esta_misma_maquina(nodo):
        return "pc", nodo, f"las ventanas de {getattr(nodo, 'nombre_visible', '') or getattr(nodo, 'name', 'tu PC')}"
    if _entorno.ES_WINDOWS_ATLAS or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return "local", None, "las ventanas de este mismo equipo, donde corre Atlas"
    return "", None, ("tu PC no está conectada, y en el servidor no hay ventanas que mirar ni manejar: "
                      "abre el Sentinel en tu PC y vuelve a pedírmelo")


async def abrir(target: Optional[str] = None) -> Tuple[Optional[Transporte], str]:
    """El transporte que toca, o `(None, motivo)` si no hay escritorio al que llegar."""
    modo, nodo, motivo = donde_hay_escritorio(target)
    if modo == "pc":
        return await remoto(nodo), motivo
    if modo == "local":
        return local(), motivo
    return None, motivo


# Cada PC y su principal

def es_la_principal(nodo) -> bool:
    """Indica si `nodo` es la PC principal del usuario. `True` para `None` y para los equipos que el
    registro no conoce (dobles de pruebas); `False` solo si el registro lo conoce y su principal
    es otra.
    """
    if nodo is None:
        return True
    try:
        from core.node_manager import node_manager
        suyo = getattr(nodo, "node_id", None)
        if suyo not in node_manager._nodos:
            return True
        return bool(node_manager.es_principal(suyo))
    except Exception:
        return True


def nombre_de_la_pc(nodo) -> str:
    """Nombre con el que se llama a esa PC: su apodo si no es la principal (`como_se_llama_la_pc`);
    si no, «la PC '<nombre de red>'».
    """
    return como_se_llama_la_pc(nodo) or f"la PC '{getattr(nodo, 'name', '')}'"


def como_se_llama_la_pc(nodo) -> str:
    """Nombre de una PC que no es la principal: «la PC «<apodo>»» o, sin apodo, «la PC '<nombre de
    red>'». Devuelve "" si es la principal, esta máquina o desconocida.
    """
    if es_la_principal(nodo):
        return ""
    apodo = " ".join(str(getattr(nodo, "apodo", "") or "").split())
    if apodo:
        return f"la PC «{apodo}»"
    return f"la PC '{getattr(nodo, 'name', '') or getattr(nodo, 'hostname', '') or getattr(nodo, 'node_id', '')}'"


def ya_no_puede_volver(nodo) -> str:
    """Motivo por el que la PC no puede volver: «caducada» (plazo vencido: solo entonces),
    «sustituida» (permanente, por un Sentinel nuevo del mismo nombre) o «quitada»; "" si puede
    volver.
    """
    if nodo is None:
        return ""
    try:
        if getattr(nodo, "tipo", "") == "temporal" and bool(getattr(nodo, "esta_expirado", False)):
            return "caducada"
        from core.node_manager import node_manager
        suyo = str(getattr(nodo, "node_id", "") or "")
        if not node_manager.esta_revocado(suyo):
            return ""
        maquina = str(getattr(nodo, "hostname", "") or "")
        if getattr(nodo, "tipo", "") == "permanente" and maquina and any(
                getattr(otro, "node_id", "") != suyo and getattr(otro, "tipo", "") == "permanente"
                and getattr(otro, "hostname", "") == maquina for otro in list(node_manager._nodos.values())):
            return "sustituida"
        return "quitada"
    except Exception:
        return ""


# Lleva agent-desktop a la PC Windows sin encierro y compila sus ayudantes sin lanzarlos. Las
# encerradas no se tocan.

# Preparación en marcha por node_id. Dos a la vez en la misma PC no: la segunda espera y toma su
# resultado. Sirve entre hilos y bucles.
_PREPARANDO: Dict[Any, Any] = {}
_CERROJO_DE_PREPARAR = threading.Lock()
# Segundos de espera antes de reintentar la preparación al conectar tras un fallo.
# Una misión que la necesita la intenta siempre.
REPREPARAR_AL_CONECTAR_TRAS_UN_FALLO = 600.0
_FALLO_AL_CONECTAR: Dict[Any, float] = {}
# Última línea escrita en el registro de preparación de cada PC al conectar
# (node_id → línea).
_PREPARACION_DICHA: Dict[Any, str] = {}
#: Los ayudantes que se dejan compilados al preparar una PC.
_AYUDANTES = ("ayudante", "oficina")
# Instalación en curso (node_id, ayudante) → Future de `(ruta, por qué no, huella)`; None si se
# perdió. Entre hilos no basta el cerrojo de asyncio.
_INSTALANDO: Dict[Any, Any] = {}
_CERROJO_DE_INSTALAR = threading.Lock()


def _turno_de_instalar(suyo, cual):
    """Devuelve `(mía, otra)`: `mía` si la instalación de `cual` en `suyo` empieza aquí (se cierra
    con `_fin_de_instalar`); si no, `otra` para esperarla.
    """
    import concurrent.futures
    with _CERROJO_DE_INSTALAR:
        otra = _INSTALANDO.get((suyo, cual))
        if otra is not None and not otra.done():
            return None, otra
        mia = concurrent.futures.Future()
        _INSTALANDO[(suyo, cual)] = mia
        return mia, None


def _fin_de_instalar(suyo, cual, mia, hecho) -> None:
    """Cierra la instalación `mia` con `hecho` y suelta a quien la esperaba. Se llama siempre,
    también si la paran.
    """
    with _CERROJO_DE_INSTALAR:
        if _INSTALANDO.get((suyo, cual)) is mia:
            _INSTALANDO.pop((suyo, cual), None)
    if mia is not None and not mia.done():
        mia.set_result(hecho)
ENCERRADA = ("está encerrada en su carpeta (su ejecutable solo deja tocar su carpeta de trabajo), y para ver y manejar "
             "sus ventanas hace falta un ejecutable temporal SIN encierro")


def _resultado(estado: str, detalle: str = "", ayudantes: Optional[dict] = None, destino: str = "") -> dict:
    """`estado` es uno de «listo», «ya_estaba», «encerrada», «sin_binario», «no_llego»,
    «sin_respuesta», «preparandose», «no_es_windows», «no_es_una_pc», «esta_maquina».
    `ayudantes`: {cual: motivo} de los fallidos.
    """
    return {"estado": estado, "detalle": " ".join(str(detalle or "").split())[:300], "ayudantes": dict(ayudantes or {}),
            "destino": destino}


def _carpeta_de_atlas_en_la_pc(nodo, sitio: dict) -> str:
    """Carpeta `~\\.atlas` de esa PC: la que contestó la búsqueda o la de su `workspace` del
    Sentinel; "" si no se sabe (nunca se inventa).
    """
    for candidata in (str(sitio.get("atlas") or ""),
                      ntpath.dirname(str(getattr(nodo, "workspace_dir", "") or "").rstrip("\\/"))):
        candidata = candidata.strip().rstrip("\\/")
        if re.match(r"^[A-Za-z]:\\", candidata) and "\ufffd" not in candidata and ntpath.basename(candidata) == ".atlas":
            return candidata
    return ""


def _guion_dejarlo_en_su_sitio(parcial: str, destino: str, sha: str) -> str:
    """Si `parcial` tiene la huella fijada pasa a `destino` (`ATLAS_AD_PUESTO|destino`); si no, se
    borra (`ATLAS_AD_MAL|por qué`).

    Rutas con `core.canal_archivos._ps_quote`: PowerShell cierra también con ‘ ’ ‚ ‛.
    """
    from core.canal_archivos import _ps_quote
    return ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $ErrorActionPreference = 'Stop'; "
            f"$p = {_ps_quote(parcial)}; $d = {_ps_quote(destino)}; "
            "try { $h = (Get-FileHash -Algorithm SHA256 -LiteralPath $p).Hash.ToLower(); "
            f"if ($h -ne '{sha}') {{ Remove-Item -Force -LiteralPath $p -ErrorAction SilentlyContinue; "
            "'ATLAS_AD_MAL|llego con otra huella' } "
            "else { Move-Item -Force -LiteralPath $p -Destination $d; 'ATLAS_AD_PUESTO|' + $d } } "
            "catch { 'ATLAS_AD_MAL|' + (([string]$_.Exception.Message) -replace '\\s+', ' ') }")


async def _llevar_agent_desktop(nodo, sitio: dict) -> Tuple[str, str, str]:
    """Lleva agent-desktop a la carpeta de Atlas de esa PC. Devuelve `(estado, motivo, ruta)`, con
    estado "" si quedó bien. Se envía como `.parcial`: la PC comprueba la huella antes de
    renombrarlo.
    """
    from core import instalador
    from core.canal_archivos import llevar_al_nodo
    from os_agent.remote_dispatch import _llamar
    arquitectura = str(sitio.get("arq") or "").strip().lower()
    if arquitectura not in motor.ESCRITORIO_WINDOWS:
        arquitectura = "x64"
    ruta_local = instalador.ruta_del_escritorio_para_windows(arquitectura)
    if not ruta_local:
        return "sin_binario", (f"este servidor todavía no tiene la copia de agent-desktop para Windows {arquitectura} que "
                               f"se le lleva a cada PC (se baja sola una vez, al arrancar Atlas con internet)"), ""
    carpeta = _carpeta_de_atlas_en_la_pc(nodo, sitio)
    if not carpeta:
        return "no_llego", "no se sabe dónde está la carpeta de Atlas en esa PC", ""
    destino = carpeta + "\\escritorio\\" + motor.escritorio_nombre_en_la_pc(arquitectura)
    parcial = destino + ".parcial"
    llevado = await llevar_al_nodo(nodo.node_id, ruta_local, parcial, True, lambda *_a, **_k: None)
    if not llevado.get("ok"):
        if _se_perdio_por_el_camino(llevado):
            _apuntar_corte(nodo)
        return "no_llego", f"no llegó a esa PC ({' '.join(str(llevado.get('error') or 'sin detalle').split())[:200]})", ""
    res = await _llamar(nodo, "cmd_exec", {"command": _guion_dejarlo_en_su_sitio(
        parcial, destino, motor.ESCRITORIO_WINDOWS[arquitectura][2]), "workdir": "", "timeout": 40}, timeout=55.0)
    salida = str(res.get("stdout") or "")
    if "ATLAS_AD_PUESTO|" not in salida:
        mal = re.search(r"ATLAS_AD_MAL\|([^\r\n]*)", salida)
        motivo = mal.group(1) if mal else (res.get("error") or res.get("stderr") or "no contestó")
        return "no_llego", f"llegó a esa PC pero no quedó en su sitio ({' '.join(str(motivo).split())[:200]})", ""
    return "", "", destino


async def _preparar(nodo) -> dict:
    """Deja listo el escritorio de esa PC: agent-desktop y sus dos ayudantes compilados. Sin viaje
    si lo recordado ya dice que está listo. Nunca en esta máquina, ni en PC no Windows ni
    encerradas.
    """
    from os_agent.remote_dispatch import _es_windows
    if nodo is None or getattr(nodo, "node_id", None) is None:
        return _resultado("no_es_una_pc", "no es una PC conectada por el Sentinel")
    if not _es_windows(nodo):
        return _resultado("no_es_windows", "esa PC no es Windows: agent-desktop solo se lleva a Windows")
    if bool(getattr(nodo, "encerrado", False)):
        return _resultado("encerrada", ENCERRADA)
    try:
        from core import entorno
        if entorno._es_esta_misma_maquina(nodo):
            return _resultado("esta_maquina", "es la máquina donde corre Atlas: su escritorio se maneja aquí mismo")
    except Exception:
        pass
    sitio = await _sitio_en_la_pc(nodo)
    estado, destino = "ya_estaba", ""
    if not sitio.get("exe"):
        if "confinado" in str(sitio.get("error") or "").lower():
            return _resultado("encerrada", ENCERRADA)
        if not sitio.get("tmp") and sitio.get("error"):
            # Sin respuesta no se sabe si la PC lo tiene: no equivale a «no llegó».
            return _resultado("sin_respuesta", f"la PC no contestó a la búsqueda ({sitio['error']})")
        fallo, motivo, destino = await _llevar_agent_desktop(nodo, sitio)
        if fallo:
            return _resultado(fallo, motivo)
        _EN_LA_PC.pop(nodo.node_id, None)
        sitio = await _sitio_en_la_pc(nodo)
        if not sitio.get("exe"):
            return _resultado("no_llego", f"se dejó en {destino}, pero la búsqueda no lo encuentra allí")
        estado = "listo"
    t = await remoto(nodo)
    fallos = {}
    for cual in _AYUDANTES:
        instalar = getattr(t, "instalar", None)
        corte = await instalar(cual) if instalar is not None else {"error": "ese transporte no sabe instalarlo"}
        suyo = _EN_LA_PC.get(nodo.node_id) or {}
        if corte is not None:
            fallos[cual] = str(corte.get("error") or "no se pudo preparar")
        elif not suyo.get(cual):
            fallos[cual] = str(suyo.get("por_que_no_" + cual) or "no se pudo compilar")
    return _resultado(estado, "", fallos, destino)


def preparar_en_segundo_plano(nodo):
    """Lanza la preparación de esa PC en un hilo propio, o devuelve la que ya esté en marcha: un
    `concurrent.futures.Future` con lo que devuelve `_preparar`. Nunca lanza: un fallo es su
    resultado.
    """
    import concurrent.futures
    suyo = getattr(nodo, "node_id", None)
    with _CERROJO_DE_PREPARAR:
        en_marcha = _PREPARANDO.get(suyo)
        if en_marcha is not None and not en_marcha.done():
            return en_marcha
        futuro = concurrent.futures.Future()
        _PREPARANDO[suyo] = futuro

    def en_su_hilo():
        import asyncio
        try:
            resultado = asyncio.run(_preparar(nodo))
        except BaseException as e:  # No dejar que un fallo tumbe a quien espera.
            resultado = _resultado("no_llego", f"falló al prepararla ({type(e).__name__}: {e})")
        with _CERROJO_DE_PREPARAR:
            if _PREPARANDO.get(suyo) is futuro:
                _PREPARANDO.pop(suyo, None)
        if not futuro.done():
            futuro.set_result(resultado)
    threading.Thread(target=en_su_hilo, name=f"atlas-escritorio-{suyo}", daemon=True).start()
    return futuro


async def preparar_escritorio(nodo, plazo: Optional[float] = None) -> dict:
    """Prepara el escritorio de esa PC esperando como mucho `plazo` segundos. Si se pasa, sigue por
    detrás. Si ya hay una en marcha, espera a esa en vez de empezar otra.
    """
    import asyncio
    futuro = preparar_en_segundo_plano(nodo)
    try:
        return await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(futuro)), plazo)
    except asyncio.TimeoutError:
        # Agotado el plazo, el estado es «preparandose», no «no_llego»: el escritorio puede estar
        # ya listo. Quien espera vuelve a mirar.
        return _resultado("preparandose", f"no terminó de prepararse en {int(plazo or 0)} s (sigue haciéndolo por detrás)")


def lo_que_impide_prepararla(t) -> Optional[dict]:
    """Motivo por el que no tiene sentido llevar agent-desktop a esa PC, o None si se puede
    intentar: no Windows (allí vale solo npm), encerrada, o sin respuesta a la búsqueda (no se
    sabe si la tiene).
    """
    nodo = getattr(t, "nodo", None)
    if nodo is None:
        return None
    if not getattr(t, "es_windows", True):
        return _resultado("no_es_windows", "esa PC no es Windows: agent-desktop solo se lleva a Windows")
    fallo = " ".join(str(getattr(t, "fallo_de_la_busqueda", "") or "").split())
    if bool(getattr(nodo, "encerrado", False)) or "confinado" in fallo.lower():
        return _resultado("encerrada", ENCERRADA)
    if fallo and not str(getattr(t, "tmp", "") or "").strip():
        return _resultado("sin_respuesta", f"la PC no contestó a la búsqueda ({fallo})")
    return None


def _ya_preparada(nodo) -> bool:
    """Si lo recordado de esa PC (`_EN_LA_PC`) dice que tiene agent-desktop y sus ayudantes en esta
    versión.
    """
    sitio = _EN_LA_PC.get(getattr(nodo, "node_id", None)) or {}
    if not sitio.get("exe") or time.time() - float(sitio.get("t") or 0.0) >= _SE_RECUERDA:
        return False
    return all(sitio.get("huella_del_" + cual) == motor.escritorio_huella_del_ayudante(cual) for cual in _AYUDANTES)


def _apuntar_la_preparacion(nodo, resultado: dict) -> None:
    """Apunta en el registro, en una línea y solo si cambió, el resultado de preparar esa PC al
    conectar. No avisa al usuario.
    """
    estado = str(resultado.get("estado") or "")
    if estado in ("listo", "ya_estaba"):
        fallos = resultado.get("ayudantes") or {}
        linea = ("escritorio listo: agent-desktop llevado a " + str(resultado.get("destino") or "su carpeta de Atlas")
                 if estado == "listo" else "escritorio listo: ya tenía agent-desktop")
        if fallos:
            linea += "; sin " + "; sin ".join(f"{motor.escritorio_nombre_del_ayudante(c)} ({m})" for c, m in fallos.items())
        _FALLO_AL_CONECTAR.pop(getattr(nodo, "node_id", None), None)
    else:
        linea = f"escritorio sin preparar ({estado}): {resultado.get('detalle') or 'sin detalle'}"
        if estado in ("no_llego", "sin_binario", "sin_respuesta"):
            _FALLO_AL_CONECTAR[getattr(nodo, "node_id", None)] = time.time()
    suyo = getattr(nodo, "node_id", None)
    if _PREPARACION_DICHA.get(suyo) == linea:
        return
    _PREPARACION_DICHA[suyo] = linea
    nombre = getattr(nodo, "name", "") or suyo
    if estado in ("listo", "ya_estaba") and not resultado.get("ayudantes"):
        motor.logger.info(f"[Escritorio] Al conectar la PC '{nombre}': {linea}")
    else:
        motor.logger.warning(f"[Escritorio] Al conectar la PC '{nombre}': {linea}")


def preparar_al_conectar(nodo):
    """Prepara en segundo plano el escritorio de una PC al autenticarse: devuelve su Future o None
    si no hace falta. Nunca lanza ni avisa.

    Con `ATLAS_ESCRITORIO_AL_CONECTAR=off` no hace nada.
    """
    if str(os.environ.get("ATLAS_ESCRITORIO_AL_CONECTAR") or "").strip().lower() == "off":
        return None
    try:
        from core import entorno
        from os_agent.remote_dispatch import _es_windows
        if nodo is None or not _es_windows(nodo) or entorno._es_esta_misma_maquina(nodo):
            return None
        if bool(getattr(nodo, "encerrado", False)):
            _apuntar_la_preparacion(nodo, _resultado("encerrada", ENCERRADA))
            return None
        if _ya_preparada(nodo):
            return None
        fallo = _FALLO_AL_CONECTAR.get(getattr(nodo, "node_id", None))
        if fallo and time.time() - fallo < REPREPARAR_AL_CONECTAR_TRAS_UN_FALLO:
            return None
        futuro = preparar_en_segundo_plano(nodo)

        def al_acabar(f, n=nodo):
            try:
                _apuntar_la_preparacion(n, f.result())
            except Exception:
                pass
        futuro.add_done_callback(al_acabar)
        return futuro
    except Exception as e:
        motor.logger.warning(f"[Escritorio] Al conectar la PC '{getattr(nodo, 'name', '')}' no se pudo preparar su "
                             f"escritorio: {type(e).__name__}: {e}")
        return None
