# -*- coding: utf-8 -*-
"""Motor de llamadas de WhatsApp: binario de Go en `servidor/`.

Con `SIN_CABEZA=1` no abre audio, que lleva la Atendedora; dos puertas sobre una llamada se
pisan.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import subprocess
import time
import shutil
from typing import Awaitable, Callable, Optional
from modulos.whatsapp.rutas import servidor_dir, servidor_bin

# Logs del motor de llamadas. `print` está sombreado en este módulo y solo imprime
# si están activados (`ATLAS_LOGS=1` o `ATLAS_LOGS_LLAMADAS=1`).
import builtins as _builtins
from core.registro import logs_llamadas as _logs_llamadas


def print(*args, **kwargs):        # noqa: A001  (sombra intencionada del builtin)
    if _logs_llamadas():
        _builtins.print(*args, **kwargs)


AQUI = os.path.dirname(os.path.abspath(__file__))

# Carpeta del motor. Se puede mover con `MOTOR_LLAMADAS_DIR`.
DIR_MOTOR = servidor_dir()

def _binario() -> str:
    return servidor_bin()


def _binario_al_dia(ruta_bin: str) -> bool:
    """True si el binario es tan nuevo como el código Go (`.go`, `go.mod`, `go.sum`).

    Si está viejo, se prefiere `go run`, que recompila.
    """
    try:
        t_bin = os.path.getmtime(ruta_bin)
    except OSError:
        return False
    t_fuente = 0.0
    for base, _dirs, ficheros in os.walk(DIR_MOTOR):
        for n in ficheros:
            if n.endswith((".go", ".mod", ".sum")):
                try:
                    t_fuente = max(t_fuente, os.path.getmtime(os.path.join(base, n)))
                except OSError:
                    pass
    return t_bin >= t_fuente


def _resolver_comando_motor(modo: str = "-servidor") -> tuple[list[str], str]:
    """Devuelve (comando, error): argumentos para arrancar el motor, o lista vacía y motivo. Orden:
    `ATLAS_WHATSAPP_MOTOR` (`binario`/`go`), binario al día, `go run`, binario viejo. Modo
    personal: añade `-personal`.
    """
    try:
        from modulos.whatsapp import configuracion
        personal = ["-personal"] if configuracion.modo() == "personal" else []
    except Exception:
        personal = []
    forzar = (os.getenv("ATLAS_WHATSAPP_MOTOR") or "").strip().lower()
    if forzar == "binario":
        ruta = _binario()
        if os.path.isfile(ruta):
            return [ruta, modo] + personal, ""
        return [], f"binario compilado no encontrado en {ruta}"

    hay_go = bool(shutil.which("go")) and os.path.isdir(DIR_MOTOR)

    # Binario al día: se usa sin recompilar. Sin Go instalado se usa aunque esté viejo.
    if forzar != "go":
        ruta = _binario()
        if os.path.isfile(ruta) and (not hay_go or _binario_al_dia(ruta)):
            return [ruta, modo] + personal, ""

    if hay_go:
        pkg = "./whatsapp" if os.path.isdir(os.path.join(DIR_MOTOR, "whatsapp")) else "./atlas"
        return ["go", "run", pkg, modo] + personal, ""

    ruta = _binario()
    if os.path.isfile(ruta):
        return [ruta, modo] + personal, ""

    # El nombre del binario lo decide `servidor_bin()`; no repetir la regla en otros sitios.
    # Fuera de Windows, `whatsapp` choca con el paquete Go.
    nombre_salida = os.path.basename(ruta)
    return [], (f"falta el binario en {ruta} y 'go' no está instalado en el sistema. "
               f"Instala Go o compila el binario con: cd {DIR_MOTOR} && go build -o {nombre_salida} ./whatsapp")


# Sesión y registro del motor: `meow.db`, `motor.log` y `qr.txt`. Los medios no están aquí: son de
# `MOTOR_MEDIOS`.
DIR_DATOS = os.path.join(DIR_MOTOR, "datos")


def _entorno_del_motor(empotrado: bool) -> dict:
    """Entorno del motor de Go, en sus dos modos.

    `empotrado`: habla por tubería con `SIN_CABEZA=1`, sin puerta de audio. Si no, modo servidor,
    por puerto.
    """
    from modulos.whatsapp import rutas
    entorno = dict(os.environ)
    entorno.update({
        "SIN_CABEZA" if empotrado else "ATLAS_WHATSAPP_SERVIDOR": "1",
        "MOTOR_DATOS": DIR_DATOS,
        # La carpeta de medios la fija Python (`rutas.medios_dir()`); el motor solo descarga en
        # ella.
        "MOTOR_MEDIOS": rutas.medios_dir(),
        "PYTHONIOENCODING": "utf-8",
    })
    return entorno

# Segundos que se espera a que el motor confirme su sesión antes de darlo por muerto;
# en redes lentas, la conexión con WhatsApp puede tardar.
SEGUNDOS_PARA_ENCENDER = 25.0

# Si `ATLAS_WHATSAPP_URL` está puesta, se engancha al motor que responda en `/salud`; si no, lo
# lanza. Sin ella, lanza un hijo por tubería.
URL_POR_DEFECTO = "http://127.0.0.1:8790"

def _url_del_env() -> str:
    """URL del módulo, leída del `.env`.

    No hay URLs fijas en el código: si la clave falta, se siembra con `URL_POR_DEFECTO`, y
    después manda el `.env`.
    """
    from modulos.whatsapp import rutas as _rutas
    # Se lee con `rutas.leer_del_env`, no con `os.getenv`: sin `load_dotenv()` el entorno puede
    # estar vacío y sembrar pisaría la URL del usuario.
    puesta = _rutas.leer_del_env("ATLAS_WHATSAPP_URL").rstrip("/")
    if puesta:
        os.environ["ATLAS_WHATSAPP_URL"] = puesta
        return puesta
    if _rutas.guardar_en_env("ATLAS_WHATSAPP_URL", URL_POR_DEFECTO):
        print(f"[WhatsApp] ATLAS_WHATSAPP_URL no estaba en el .env; "
              f"se sembró con {URL_POR_DEFECTO}")
    return URL_POR_DEFECTO


URL_DEL_MOTOR = _url_del_env()

# Segundos que se espera a que el motor recién lanzado abra su puerto; incluye el arranque.
SEGUNDOS_PARA_EL_PUERTO = 40.0


def _contesta(url: str, plazo: float = 1.5) -> bool:
    """Indica si ya responde un motor en esa URL. Se pregunta antes de lanzar uno, para no tener dos
    procesos con la misma sesión y el mismo `meow.db`.
    """
    import urllib.request
    try:
        with urllib.request.urlopen(url + "/salud", timeout=plazo) as r:
            return bool(json.load(r).get("ok"))
    except Exception:
        return False


def peticion_al_motor(ruta: str, plazo: float, post: bool = False,
                      cuerpo: Optional[dict] = None, url: Optional[str] = None) -> dict:
    """Petición HTTP al motor de Go; devuelve su JSON o lanza excepción.

    `URL_DEL_MOTOR` se lee en cada llamada, porque puede cambiar en caliente.
    """
    import urllib.request
    url = (URL_DEL_MOTOR if url is None else url) or ""
    url = url.strip().rstrip("/")
    if not url:
        raise ValueError("no hay URL del módulo de WhatsApp (ATLAS_WHATSAPP_URL vacía)")
    datos, cabeceras = None, {}
    if cuerpo is not None:
        post = True
        datos = json.dumps(cuerpo).encode("utf-8")
        cabeceras["Content-Type"] = "application/json"
    elif post:
        datos = b""
    peticion = urllib.request.Request(url + "/" + ruta.lstrip("/"), data=datos,
                                      headers=cabeceras, method="POST" if post else "GET")
    with urllib.request.urlopen(peticion, timeout=plazo) as r:
        fuera = json.load(r)
    return fuera if isinstance(fuera, dict) else {}


def hay_sesion_guardada() -> bool:
    """Indica si hay una sesión de WhatsApp guardada en `meow.db`.

    No pregunta al motor: se usa al arrancar Atlas, cuando el motor puede no estar levantado.
    """
    bd = os.path.join(DIR_DATOS, "meow.db")
    if not os.path.isfile(bd):
        return False
    # Se consulta la tabla `whatsmeow_device`, no el tamaño del fichero.
    # Al desvincular, whatsmeow borra el dispositivo pero deja el fichero con sus tablas.
    import sqlite3
    try:
        # Se abre en solo lectura: el motor puede tener el fichero abierto, y escribir
        # desde aquí daría "database is locked".
        con = sqlite3.connect(f"file:{bd}?mode=ro", uri=True, timeout=1.0)
        try:
            fila = con.execute("SELECT COUNT(*) FROM whatsmeow_device").fetchone()
            return bool(fila and fila[0])
        finally:
            con.close()
    except Exception:
        # Sin la tabla o sin poder leerla no hay sesión: es preferible pedir un QR de más.
        return False


# PIDs de los procesos del motor de WhatsApp, para apagarlos en cascada.
_PIDS_ACTIVOS_WHATSAPP: set[int] = set()

# Handles de Job Object en uso, uno por proceso atado.
_jobs_de_procesos_hijos: list = []


def obtener_pid_en_puerto(puerto: int = 8790) -> Optional[int]:
    """PID del proceso que escucha en `puerto`."""
    try:
        import psutil
        for conn in psutil.net_connections(kind='inet'):
            if conn.laddr and conn.laddr.port == puerto and conn.status in (getattr(psutil, 'CONN_LISTEN', 'LISTEN'), 'LISTEN'):
                if conn.pid and conn.pid > 0:
                    return conn.pid
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            cmd = ["netstat", "-ano", "-p", "tcp"]
            res = subprocess.run(
                cmd, capture_output=True, text=True, timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            for line in res.stdout.splitlines():
                line = line.strip()
                if f":{puerto}" in line and "LISTENING" in line:
                    parts = line.split()
                    pid_str = parts[-1]
                    if pid_str.isdigit() and int(pid_str) > 0:
                        return int(pid_str)
        except Exception:
            pass
    else:
        try:
            res = subprocess.run(
                ["ss", "-lptn", f"sport = :{puerto}"],
                capture_output=True, text=True, timeout=3
            )
            import re
            m = re.search(r"pid=(\d+)", res.stdout)
            if m:
                return int(m.group(1))
        except Exception:
            pass
        try:
            res2 = subprocess.run(
                ["lsof", "-ti", f":{puerto}"],
                capture_output=True, text=True, timeout=3
            )
            if res2.stdout.strip().isdigit():
                return int(res2.stdout.strip())
        except Exception:
            pass
    return None


def _puerto_del_motor(url: str) -> Optional[int]:
    """Devuelve el puerto de `url` si ese motor es de esta máquina; si no, `None`.

    No se asume el 8790: el apagado no debe matar un proceso ajeno. Una URL remota no mata nada
    local.
    """
    from urllib.parse import urlsplit
    try:
        partes = urlsplit(url or URL_POR_DEFECTO)
        maquina = (partes.hostname or "").lower()
        puerto = partes.port
    except ValueError:
        return None
    if maquina not in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        return None
    return puerto


def _guardar_pid_motor(pid: Optional[int] = None) -> None:
    try:
        if pid and pid > 0:
            _PIDS_ACTIVOS_WHATSAPP.add(pid)
        os.makedirs(DIR_DATOS, exist_ok=True)
        pid_archivo = os.path.join(DIR_DATOS, "motor.pid")
        with open(pid_archivo, "w", encoding="utf-8") as f:
            for p in _PIDS_ACTIVOS_WHATSAPP:
                f.write(f"{p}\n")
    except Exception:
        pass


def _limpiar_pid_motor() -> None:
    pid_archivo = os.path.join(DIR_DATOS, "motor.pid")
    try:
        if os.path.isfile(pid_archivo):
            os.remove(pid_archivo)
    except Exception:
        pass


# Tamaño a partir del cual `motor_avisos.log` pasa a `.1` y empieza otro.
# Hay una sola generación, como en `depuracion.py`.
TOPE_AVISOS_BYTES = 5 * 1024 * 1024


def _abrir_fichero_de_avisos():
    """Abre `motor_avisos.log` para añadir, o devuelve `None`.

    Va en `DIR_DATOS`, no en `logs/`, porque Go vacía `motor.log` en cada arranque.
    """
    ruta = os.path.join(DIR_DATOS, "motor_avisos.log")
    try:
        os.makedirs(DIR_DATOS, exist_ok=True)
        if os.path.isfile(ruta) and os.path.getsize(ruta) > TOPE_AVISOS_BYTES:
            os.replace(ruta, ruta + ".1")
    except OSError:
        pass  # si no se puede girar, se sigue escribiendo en el mismo
    try:
        fichero = open(ruta, "ab")
        # Separa los avisos de cada arranque; sin esta línea se leerían como uno solo.
        fichero.write(f"\n===== motor lanzado por Atlas el "
                      f"{time.strftime('%Y-%m-%d %H:%M:%S')} =====\n".encode("utf-8"))
        fichero.flush()
        return fichero
    except OSError:
        return None


def asegurar_servidor_en_marcha(url: str = URL_DEL_MOTOR,
                                avisar=print) -> tuple[bool, str]:
    """Deja el motor escuchando. Devuelve (ok, motivo_si_no).

    Si el motor ya responde, no hace nada: un segundo proceso pelearía por la misma sesión.
    """
    if not url:
        return False, "no hay ATLAS_WHATSAPP_URL en el .env"
    if _contesta(url):
        return True, ""

    cmd, err = _resolver_comando_motor("-servidor")
    if err:
        return False, err

    entorno = _entorno_del_motor(empotrado=False)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    # Sin PIPE: sin lector, el motor se bloquea al llenar el buffer. stdout va a DEVNULL; stderr,
    # al fichero de avisos.
    avisos = _abrir_fichero_de_avisos()
    try:
        proceso = subprocess.Popen(
            cmd, cwd=DIR_MOTOR, env=entorno,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=avisos if avisos is not None else subprocess.DEVNULL,
            creationflags=flags,
            start_new_session=True,  # ver `_lanzar_servidor`
        )
    except Exception as e:
        return False, f"no se pudo lanzar el motor: {e}"
    finally:
        # El hijo tiene su propia copia del fichero; la nuestra ya no hace falta.
        if avisos is not None:
            avisos.close()

    _guardar_pid_motor(proceso.pid)
    _atar_para_que_muera_con_atlas(proceso.pid)
    _apagar_el_motor_al_salir()

    limite = time.time() + SEGUNDOS_PARA_EL_PUERTO
    while time.time() < limite:
        if proceso.poll() is not None:
            _limpiar_pid_motor()
            return False, f"el motor se cerro solo (codigo {proceso.returncode})"
        if _contesta(url, plazo=1.0):
            avisar(f"[WhatsApp] Motor levantado en {url} (pid {proceso.pid})")
            return True, ""
        time.sleep(0.5)

    return False, f"el motor no abrio su puerto en {SEGUNDOS_PARA_EL_PUERTO:.0f} s"


def apagar_motor_whatsapp(url: str = URL_DEL_MOTOR) -> None:
    """Apaga el motor sin dejar procesos huérfanos: pide `POST /apagar` y, si es local, mata en
    árbol lo registrado o escuchando en su puerto.
    """
    target_url = url or URL_DEL_MOTOR or URL_POR_DEFECTO
    # Usa el puerto de la URL, no el 8790 fijo, y no mata nada por puerto si la URL es de otra
    # máquina. Ver `_puerto_del_motor`.
    puerto = _puerto_del_motor(target_url)

    # Parada HTTP solo si la URL es de esta máquina: un motor ajeno no se apaga.
    # El propio muere por su PID.
    if puerto:
        try:
            import urllib.request
            req = urllib.request.Request(
                f"{target_url.rstrip('/')}/apagar",
                data=b"{}",
                headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=0.3):
                pass
        except Exception:
            pass

    pids = set(_PIDS_ACTIVOS_WHATSAPP)
    pid_en_puerto = obtener_pid_en_puerto(puerto) if puerto else None
    if pid_en_puerto:
        pids.add(pid_en_puerto)

    pid_archivo = os.path.join(DIR_DATOS, "motor.pid")
    if os.path.isfile(pid_archivo):
        try:
            with open(pid_archivo, "r", encoding="utf-8") as f:
                for line in f:
                    v = line.strip()
                    if v.isdigit() and int(v) > 0:
                        pids.add(int(v))
        except Exception:
            pass

    mi_pid = os.getpid()
    pids.discard(mi_pid)
    pids.discard(0)

    for pid in pids:
        try:
            if sys.platform == "win32":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                )
            else:
                import signal
                try:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                except Exception:
                    os.kill(pid, signal.SIGKILL)
        except Exception:
            pass

    _PIDS_ACTIVOS_WHATSAPP.clear()
    _limpiar_pid_motor()


def _atar_para_que_muera_con_atlas(pid: int) -> None:
    """Solo Windows. Ata `pid` a un Job Object con `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`: al cerrar
    Atlas, Windows mata al hijo.
    """
    if sys.platform != "win32" or not pid or pid <= 0:
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.SetInformationJobObject.argtypes = (
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)

        class _LIMITE_BASICO(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _CONTADORES_IO(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _LIMITE_EXTENDIDO(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _LIMITE_BASICO),
                ("IoInfo", _CONTADORES_IO),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        JobObjectExtendedLimitInformation = 9
        PROCESS_TERMINATE = 0x0001
        PROCESS_SET_QUOTA = 0x0100

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return

        info = _LIMITE_EXTENDIDO()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
                job, JobObjectExtendedLimitInformation,
                ctypes.byref(info), ctypes.sizeof(info)):
            kernel32.CloseHandle(job)
            return

        proceso_h = kernel32.OpenProcess(PROCESS_TERMINATE | PROCESS_SET_QUOTA, False, pid)
        if not proceso_h:
            kernel32.CloseHandle(job)
            return

        if not kernel32.AssignProcessToJobObject(job, proceso_h):
            kernel32.CloseHandle(proceso_h)
            kernel32.CloseHandle(job)
            return

        kernel32.CloseHandle(proceso_h)
        _jobs_de_procesos_hijos.append(job)
    except Exception as e:
        pass


# Solo quien lanza el motor o se engancha a él programa su parada; importar no.
# La parada al salir la registra `atlas.py` en `atexit`.
_apagado_al_salir_puesto = False
_global_win_ctrl_handler = None


def _apagar_el_motor_al_salir() -> None:
    global _apagado_al_salir_puesto, _global_win_ctrl_handler
    if _apagado_al_salir_puesto:
        return
    _apagado_al_salir_puesto = True
    import atexit
    atexit.register(apagar_motor_whatsapp)

    if sys.platform == "win32":
        # Cerrar la consola no pasa por `atexit`. El manejador devuelve False para que los demás
        # sigan su curso.
        try:
            import ctypes
            from ctypes import wintypes
            _PHANDLER_ROUTINE = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

            def _win_console_ctrl_handler(ctrl_type):
                apagar_motor_whatsapp()
                return False
            # Se guarda en una global: si el callback se recolectara, Windows llamaría a memoria
            # liberada.
            _global_win_ctrl_handler = _PHANDLER_ROUTINE(_win_console_ctrl_handler)
            ctypes.windll.kernel32.SetConsoleCtrlHandler(_global_win_ctrl_handler, True)
        except Exception:
            pass
    else:
        # Fuera del hilo principal, el SIGTERM lo atiende `atlas.py`.
        # Encadenado, el propio va primero: `sigint_handler` hace `os._exit` y se salta `atexit`.
        try:
            import signal
            _anterior = signal.getsignal(signal.SIGTERM)

            if callable(_anterior) and _anterior not in (signal.SIG_DFL, signal.SIG_IGN):
                def _sigterm(s, f, _sig=_anterior):
                    apagar_motor_whatsapp()
                    _sig(s, f)
            else:
                # Ejecutado suelto (`python -m modulos.whatsapp.motor_llamadas`), no tiene este
                # manejador.
                def _sigterm(s, f):
                    apagar_motor_whatsapp()
                    sys.exit(0)

            signal.signal(signal.SIGTERM, _sigterm)
        except Exception:
            pass


class MotorDeLlamadas:
    """Proceso de Go gobernado desde aquí.

    `al_mensaje` recibe los eventos del motor, con el vocabulario de
    `llamadas_nucleo.Atendedora`.
    """

    def __init__(self, al_mensaje: Optional[Callable[[dict], Awaitable[None]]] = None):
        self.al_mensaje = al_mensaje
        self.proceso: Optional[asyncio.subprocess.Process] = None
        self.url = URL_DEL_MOTOR
        self._canal = None          # el WebSocket, cuando se va por URL
        self.numero = ""
        self.encendido = False
        self.motivo_del_fallo = ""
        self._tareas: list = []
        # Carriles del canal (llamadas y chats). Se montan al abrir el canal, porque
        # necesitan un bucle en marcha y el `listo` de esa conexión.
        self._reparto = None

    # Encender y apagar

    def disponible(self) -> tuple:
        """(se_puede, motivo). Se pregunta ANTES de prometer que Atlas contesta."""
        # Con URL, el binario local puede no existir: el motor puede correr en otra
        # terminal o en otra máquina. Lo que manda es si contesta.
        if self.url and _contesta(self.url):
            return True, ""
        cmd, err = _resolver_comando_motor("-servidor")
        if err:
            return False, err
        if not hay_sesion_guardada():
            return False, ("el motor no tiene vinculación propia todavía. "
                           "Arráncalo suelto una vez y escanea su QR.")
        return True, ""

    async def encender_motor_de_llamadas(self) -> bool:
        """Lanza el motor y espera su `listo`: sin acuse, un fallo al arrancar pasaría
        desapercibido.
        """
        if self.encendido:
            return True
        if self.url:
            return await self._encender_por_url()

        se_puede, motivo = self.disponible()
        if not se_puede:
            self.motivo_del_fallo = motivo
            print(f"[Llamadas] EL MOTOR NO PUEDE ARRANCAR: {motivo}")
            return False

        # El motor no lanza ninguna propia ni abre la puerta del audio: Atlas es la
        # cabeza. Ver `_entorno_del_motor`.
        entorno = _entorno_del_motor(empotrado=True)

        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        cmd, err = _resolver_comando_motor("-empotrado")
        if err:
            self.motivo_del_fallo = err
            print(f"[Llamadas] {err}")
            return False
        try:
            self.proceso = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=DIR_MOTOR,
                env=entorno,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=flags,
                # Grupo de procesos propio: `apagar_motor_whatsapp` mata con `os.killpg`; con el de
                # Atlas, mataría a Atlas. En Windows se ignora.
                start_new_session=True,
            )
        except NotImplementedError:
            # El bucle selector de Windows no soporta subprocesos. Con
            # `WindowsSelectorEventLoopPolicy` el fallo sale aquí, sin explicación.
            self.motivo_del_fallo = ("el bucle de asyncio no soporta subprocesos "
                                     "(¿WindowsSelectorEventLoopPolicy?)")
            print(f"[Llamadas] {self.motivo_del_fallo}")
            return False
        except Exception as e:
            self.motivo_del_fallo = str(e)
            print(f"[Llamadas] no se pudo lanzar el motor: {e}")
            return False

        _atar_para_que_muera_con_atlas(self.proceso.pid)
        _apagar_el_motor_al_salir()

        listo = asyncio.get_running_loop().create_future()
        self._tareas = [
            asyncio.create_task(self._leer_protocolo(listo)),
            asyncio.create_task(self._leer_quejas()),
        ]

        try:
            await asyncio.wait_for(asyncio.shield(listo), SEGUNDOS_PARA_ENCENDER)
        except asyncio.TimeoutError:
            # El plazo es un aviso, no un veredicto: si el motor tarda, no se mata y el lector
            # sigue escuchando. Si el `listo` llega tarde, `_del_motor` lo recoge.
            self.motivo_del_fallo = (f"el motor no dijo tener sesión en "
                                     f"{SEGUNDOS_PARA_ENCENDER:.0f} s")
            print(f"[Llamadas] El motor tarda más de {SEGUNDOS_PARA_ENCENDER:.0f} s "
                  f"en decir que tiene sesión. NO se da por perdido: sigue "
                  f"arrancando y se avisará en cuanto conteste.")
            return False

        self.encendido = True
        print(f"[Llamadas] Motor de llamadas encendido ({self.numero or 'sin número'})")
        return True

    async def apagar(self) -> None:
        for t in self._tareas:
            t.cancel()
        self._tareas = []
        self.encendido = False
        # El parte se da al apagar, cuando ya hay cifras: mensajes por carril, tiempo del
        # peor y colas que quedaron atrás.
        if self._reparto is not None:
            print(self._reparto.parte())
            await self._reparto.parar()
            self._reparto = None
        if self._canal is not None:
            try:
                await self._canal.close()
            except Exception:
                pass
            self._canal = None
        # Un motor cerrado no deja procesos huérfanos: apagado total
        await asyncio.to_thread(apagar_motor_whatsapp, self.url)
        self.proceso = None

    # Órdenes al motor

    async def orden_al_motor(self, mensaje: dict) -> bool:
        """Envía un verbo al motor; True si la orden salió.

        Sin salir, reintentar es seguro; si salió sin saber si llegó, duplicaría el mensaje.
        Órdenes de llamada con `t`; del puente de chats, `type`.
        """
        cual = mensaje.get("t") or mensaje.get("type")
        if self._canal is not None:
            try:
                await self._canal.send(json.dumps(mensaje))
                return True
            except Exception as e:
                print(f"[Llamadas] se cayó el canal al mandar una orden ({cual}): {e}")
                self._canal = None
            return False
        if not self.proceso or not self.proceso.stdin or self.proceso.stdin.is_closing():
            print(f"[Llamadas] la orden '{cual}' no salió: no hay canal con el motor "
                  f"ni un proceso propio al que escribirle.")
            return False
        try:
            self.proceso.stdin.write((json.dumps(mensaje) + chr(10)).encode("utf-8"))
            await self.proceso.stdin.drain()
            return True
        except Exception as e:
            print(f"[Llamadas] no se pudo escribir al motor: {e}")
            return False

    async def llamar_a(self, numero: str) -> None:
        """Marcar. El motor admite el número con o sin `+`."""
        await self.orden_al_motor({"t": "llamar", "numero": numero})

    # Mensajes del motor

    async def _del_motor(self, m: dict, listo: asyncio.Future) -> None:
        """Atiende un mensaje del motor, venga por tubería o WebSocket.

        Una sola copia para los dos: una llamada no se trata distinto según el transporte.
        """
        if m.get("t") == "listo" or (m.get("type") == "status" and m.get("state") == "connected"):
            if m.get("numero"):
                self.numero = str(m.get("numero") or "")
            elif m.get("phone"):
                self.numero = str(m.get("phone") or "")
            if not listo.done():
                listo.set_result(True)
            elif not self.encendido:
                self.encendido = True
                self.motivo_del_fallo = ""
                print(f"[Llamadas] Motor de llamadas activo "
                      f"({self.numero or 'sin número'}). Atlas puede descolgar.")
            else:
                self.encendido = True
                self.motivo_del_fallo = ""
            if m.get("t") == "listo":
                return
        if m.get("t") == "qr" or m.get("type") == "qr":
            self._qr_mostrado = True
            if m.get("t") == "qr":
                print("[Llamadas] el motor pide vincularse: hay un QR nuevo en "
                      + os.path.join(DIR_DATOS, "qr.txt"))
                return

        if self.al_mensaje is not None:
            try:
                await self.al_mensaje(m)
            except Exception as e:
                # Un mensaje malo no debe tumbar el lector: si fallara, la llamada quedaría muda
                # sin explicación.
                print(f"[Llamadas] fallo atendiendo {m.get('t') or m.get('type')}: {type(e).__name__}: {e}")

    # Motor por URL

    async def _encender_por_url(self) -> bool:
        """Engancharse al motor de la URL; lanzarlo solo si no contesta."""
        try:
            import websockets  # noqa: F401
        except ImportError:
            self.motivo_del_fallo = (
                "falta el paquete `websockets`, que es como se habla con el "
                "motor cuando corre aparte. Instálalo con: pip install websockets")
            print("[Llamadas] " + self.motivo_del_fallo)
            return False

        if not await asyncio.to_thread(_contesta, self.url):
            print(f"[Llamadas] no hay motor en {self.url}; lo lanzo yo.")
            # No se devuelve False aunque falle: el reenganche de `_vivir_en_el_canal` insiste;
            # salir aquí dejaría a Atlas sorda hasta el siguiente arranque.
            await self._lanzar_servidor()
        else:
            print(f"[Llamadas] hay un motor corriendo en {self.url}; me engancho.")
            # Solo se ata el proceso que escucha en el puerto de la URL, y solo si es de esta
            # máquina (`_puerto_del_motor`).
            puerto = _puerto_del_motor(self.url)
            child_pid = (await asyncio.to_thread(obtener_pid_en_puerto, puerto)
                         if puerto else None)
            if child_pid:
                _guardar_pid_motor(child_pid)
                _atar_para_que_muera_con_atlas(child_pid)
            _apagar_el_motor_al_salir()

        import websockets
        destino = self.url.replace("https://", "wss://").replace("http://", "ws://") + "/canal"
        try:
            # Ping explícito: con los valores por defecto, un bucle ocupado más de 20 s se
            # lee como conexión muerta.
            self._canal = await websockets.connect(
                destino, max_size=8 * 1024 * 1024,
                ping_interval=20, ping_timeout=20)
        except Exception as e:
            # No se reintenta aquí: el motor puede reiniciarse entre `/salud` y `/canal`.
            # `_canal` va a None explícito: `_leer_del_canal` depende de ese valor.
            self._canal = None
            self.motivo_del_fallo = f"no pude abrir el canal en {destino}: {e}"
            print("[Llamadas] " + self.motivo_del_fallo)

        listo = asyncio.get_running_loop().create_future()
        self._tareas.append(
            asyncio.create_task(self._vivir_en_el_canal(destino, listo)))
        try:
            await asyncio.wait_for(asyncio.shield(listo), SEGUNDOS_PARA_ENCENDER)
        except asyncio.TimeoutError:
            if getattr(self, "_qr_mostrado", False) or (
                    self._canal is not None
                    and os.path.exists(os.path.join(DIR_DATOS, "qr.txt"))):
                # Un QR pendiente no es un fallo: el motor espera el escaneo.
                # `qr.txt` solo cuenta con canal abierto; si no, un fichero viejo parece sesión.
                return True
            self.motivo_del_fallo = (f"el motor de {self.url} no dijo tener sesión "
                                     f"en {SEGUNDOS_PARA_ENCENDER:.0f} s")
            print("[Llamadas] EL MOTOR DE LLAMADAS NO ARRANCÓ: " + self.motivo_del_fallo)
            return False

        self.encendido = True
        print(f"[Llamadas] Motor de llamadas enganchado en {self.url} "
              f"({self.numero or 'sin número'})")
        return True

    async def _lanzar_servidor(self) -> bool:
        """Levantar el motor en modo servidor y esperar a que abra el puerto."""
        cmd, err = _resolver_comando_motor("-servidor")
        if err:
            self.motivo_del_fallo = f"no hay motor en {self.url} y {err}"
            print("[Llamadas] " + self.motivo_del_fallo)
            return False

        entorno = _entorno_del_motor(empotrado=False)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            self.proceso = await asyncio.create_subprocess_exec(
                *cmd, cwd=DIR_MOTOR, env=entorno,
                stdin=asyncio.subprocess.DEVNULL,
                # stdout va a DEVNULL: el protocolo viaja por WebSocket. Una tubería que nadie lee
                # bloquea al motor a unos 64 KiB; stderr se lee en `_leer_quejas`.
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                creationflags=flags,
                # Grupo de procesos propio: `apagar_motor_whatsapp` mata con `os.killpg`; con el de
                # Atlas, mataría a Atlas. En Windows se ignora.
                start_new_session=True,
            )
        except Exception as e:
            self.motivo_del_fallo = f"no se pudo lanzar el motor: {e}"
            print("[Llamadas] " + self.motivo_del_fallo)
            return False

        _guardar_pid_motor(self.proceso.pid)
        _atar_para_que_muera_con_atlas(self.proceso.pid)
        _apagar_el_motor_al_salir()

        # Las quejas van al registro y a `motor_avisos.log`. Ese registro solo se imprime con los
        # logs encendidos.
        self._tareas.append(asyncio.create_task(
            self._leer_quejas(copia=_abrir_fichero_de_avisos())))

        bucle = asyncio.get_running_loop()
        hasta = bucle.time() + SEGUNDOS_PARA_EL_PUERTO
        while bucle.time() < hasta:
            if await asyncio.to_thread(_contesta, self.url):
                # Captura y ata el PID del servidor en el puerto de la URL, si es de esta máquina.
                # Ver `_puerto_del_motor`.
                puerto = _puerto_del_motor(self.url)
                child_pid = (await asyncio.to_thread(obtener_pid_en_puerto, puerto)
                             if puerto else None)
                if child_pid:
                    _guardar_pid_motor(child_pid)
                    _atar_para_que_muera_con_atlas(child_pid)
                return True
            if self.proceso.returncode is not None:
                self.motivo_del_fallo = (f"el motor se murió al arrancar "
                                         f"(código {self.proceso.returncode})")
                print("[Llamadas] " + self.motivo_del_fallo)
                return False
            await asyncio.sleep(0.5)

        self.motivo_del_fallo = (f"el motor no abrió {self.url} en "
                                 f"{SEGUNDOS_PARA_EL_PUERTO:.0f} s")
        print("[Llamadas] " + self.motivo_del_fallo)
        return False

    def _montar_carriles(self, listo: asyncio.Future) -> None:
        """Monta los dos carriles de esta conexión.

        `listo` llega por parámetro y no se guarda en el objeto: pertenece a la conexión. Si el
        canal se reabre, tiene un futuro nuevo.
        """
        from modulos.whatsapp.carriles import Reparto

        # Para los carriles de la conexión anterior. Si no se paran, cada reconexión suma
        # consumidores y un mensaje se atiende dos veces.
        viejo = self._reparto
        if viejo is not None:
            asyncio.create_task(viejo.parar())

        async def atender(m: dict) -> None:
            await self._del_motor(m, listo)

        self._reparto = Reparto(atender)
        self._reparto.arrancar()

        # Vigilante del bucle: atribuye la demora cuando algo tarda. Va aquí porque este bucle
        # atiende llamadas y chats a la vez.
        try:
            from core.vigilante_bucle import encender_en_este_bucle
            encender_en_este_bucle("agente")
        except Exception as e:
            print(f"[Llamadas] sin vigilante del bucle: {e}")

    def _repartir(self, m: dict) -> None:
        """Deja el mensaje en su carril. Sin carriles montados, el mensaje se atiende sin reparto:
        perder uno es peor que atenderlo en el sitio equivocado.
        """
        if self._reparto is not None:
            self._reparto.entregar(m)
            return
        print("[Llamadas] sin carriles montados; el mensaje se pierde: "
              + str(m.get("t") or m.get("type") or "?"))

    # Esperas entre reenganches, en segundos. Crecen hasta un tope.
    # Insistir cada medio segundo llenaría la terminal si el motor está caído.
    ESPERAS_PARA_REENGANCHAR = (0.5, 1.0, 2.0, 4.0, 8.0, 15.0)

    # Tiempo que una conexión debe aguantar para contar como buena.
    # Si lo cumple, la espera vuelve a empezar desde el principio. Ver `_vivir_en_el_canal`.
    SEGUNDOS_PARA_DARLA_POR_BUENA = 10.0

    async def _vivir_en_el_canal(self, destino: str, listo: asyncio.Future) -> None:
        """Si el canal se cae, se reengancha mientras Atlas viva.

        Solo `router.py` debe llamar a `encender_motor_de_llamadas`: dos conexiones se echan una
        a otra. `apagar()` cancela esta tarea.
        """
        import websockets

        intento = 0
        while True:
            abierto_en = time.monotonic()
            try:
                await self._leer_del_canal(listo)
            except asyncio.CancelledError:
                raise
            duro = time.monotonic() - abierto_en

            # La espera se reinicia solo tras una conexión que aguantó. Con un motor que la tira al
            # instante, quedaría siempre en el mínimo.
            if duro >= self.SEGUNDOS_PARA_DARLA_POR_BUENA:
                intento = 0

            if self._canal is not None:
                # Si el canal ya tiene un lector nuevo, esta tarea sobra.
                return

            espera = self.ESPERAS_PARA_REENGANCHAR[
                min(intento, len(self.ESPERAS_PARA_REENGANCHAR) - 1)]
            intento += 1
            print(f"[Llamadas] reenganchando con el módulo en {espera:.0f}s "
                  f"(intento {intento})...")
            try:
                await asyncio.sleep(espera)
            except asyncio.CancelledError:
                raise

            try:
                self._canal = await websockets.connect(
                    destino, max_size=8 * 1024 * 1024,
                    ping_interval=20, ping_timeout=20)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # No se avisa cada fallo: durante un corte serían decenas de líneas iguales.
                if intento in (1, 5) or intento % 20 == 0:
                    print(f"[Llamadas] el módulo sigue sin contestar: {e}")
                continue

            print("[Llamadas] canal reenganchado con el módulo.")

    async def _leer_del_canal(self, listo: asyncio.Future) -> None:
        """Lee los mensajes del WebSocket (un JSON por mensaje) y los reparte a los carriles.

        No espera a atender cada mensaje: lo atiende el consumidor de cada carril.
        """
        # Al terminar, desengancha solo si el canal sigue siendo el suyo: un lector viejo no debe
        # borrar el nuevo. Con `_canal` en None no monta carriles.
        if self._canal is None:
            return
        canal = self._canal
        self._montar_carriles(listo)
        try:
            async for crudo in canal:
                try:
                    m = json.loads(crudo)
                except Exception:
                    print(f"[Llamadas] el motor mandó algo que no es JSON: {str(crudo)[:160]}")
                    continue
                self._repartir(m)
        except Exception as e:
            print(f"[Llamadas] se cortó el canal con el motor: {type(e).__name__}: {e}")
        finally:
            # No usar `return` dentro de `finally`: descartaría la excepción en vuelo, como
            # `asyncio.CancelledError`. Por eso es if/else.
            if self._canal is not canal:
                print("[Llamadas] se cerró un canal antiguo; el de ahora sigue en pie.")
            else:
                self._canal = None
                self.encendido = False
                if self._reparto is not None:
                    print(self._reparto.parte())
                print("[Llamadas] EL MOTOR SE FUE (sin él no se pueden atender llamadas)")

    async def _leer_protocolo(self, listo: asyncio.Future) -> None:
        """stdout es SOLO el protocolo: una línea de JSON por mensaje."""
        assert self.proceso and self.proceso.stdout
        self._montar_carriles(listo)
        while True:
            linea = await self.proceso.stdout.readline()
            if not linea:
                break
            texto = linea.decode("utf-8", "replace").strip()
            if not texto.startswith("{"):
                # Una línea que no es JSON suele ser un print suelto del motor: se registra y se
                # sigue leyendo.
                print(f"[Llamadas] el motor escribió algo que no es del protocolo: {texto[:160]}")
                continue
            try:
                m = json.loads(texto)
            except Exception:
                continue

            # Se reparte y se sigue leyendo. Si este bucle se bloqueara, la tubería se llenaría
            # y el motor se bloquearía al escribir.
            self._repartir(m)

        self.encendido = False
        print("[Llamadas] EL MOTOR SE FUE (sin él no se pueden atender llamadas)")

    async def _leer_quejas(self, copia=None) -> None:
        """Lee stderr del motor y lo pasa al registro de Atlas.

        `copia` (ver `_abrir_fichero_de_avisos`) recibe cada línea tal cual, filtre o no el
        registro; se cierra al acabar.
        """
        assert self.proceso and self.proceso.stderr
        from modulos.whatsapp import depuracion
        traza = depuracion.activo()
        copiar = copia is not None
        try:
            while True:
                try:
                    linea = await self.proceso.stderr.readline()
                except ValueError:
                    # `readline` descarta una línea de más de 64 KiB. El bucle debe seguir leyendo:
                    # si se parase, la tubería se llenaría y el motor se bloquearía.
                    continue
                if not linea:
                    break
                if copiar:
                    try:
                        copia.write(linea)
                        copia.flush()
                    except OSError:
                        copiar = False  # sin disco, la tubería se vacía igual
                texto = linea.decode("utf-8", "replace").rstrip()
                if not texto:
                    continue
                # Lo importante siempre; el detalle, solo con la traza encendida.
                importante = any(p in texto for p in (
                    "LLAMADA", "se acabó", "NO SE PUDO", "PUERTA", "sesión",
                    "VINCULADO", "QR", "ERROR", "cabeza"))
                if importante or traza:
                    print(f"[Llamadas] {texto}")
        finally:
            if copia is not None:
                try:
                    copia.close()
                except OSError:
                    pass


# Prueba suelta.

async def _probar() -> int:
    """Enciende el motor y escucha sin arrancar Atlas (`python -m modulos.whatsapp.motor_llamadas`).

    No contesta llamadas: solo muestra lo que cuenta el motor (binario, vinculación, tubería).
    """
    async def contar(m: dict) -> None:
        print("   <-", json.dumps(m, ensure_ascii=False)[:200])

    motor = MotorDeLlamadas(al_mensaje=contar)
    if not await motor.encender_motor_de_llamadas():
        return 1
    print("   (Ctrl+C para salir)")
    try:
        await asyncio.sleep(3600)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await motor.apagar()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(_probar()))
    except KeyboardInterrupt:
        sys.exit(0)
