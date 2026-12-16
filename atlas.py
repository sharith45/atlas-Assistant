"""Punto de entrada de Atlas: comprueba las librerías, arranca el agente y muestra el banner."""

import os
import sys
import logging
import asyncio
import threading
import signal
import re
import time
import traceback

# Antes de cualquier import pesado. Si falta una librería imprescindible, el error sale por la
# terminal: aún no hay ventana.
def _comprobar_lo_imprescindible():
    # La lista es `preparacion.IMPRESCINDIBLES`. `preparacion` solo usa la biblioteca estándar, así
    # que puede importarse primero.
    from core import preparacion
    from core.paths import is_frozen

    faltan = preparacion.imprescindibles_que_faltan()
    if not faltan:
        return

    # Instala con pip lo que falte. Solo con intérprete: el ejecutable congelado no tiene pip. Su
    # salida no se captura.
    if not is_frozen():
        print("=" * 68, file=sys.stderr)
        print("  Faltan librerias (%s). Instalandolas..." %
              ", ".join(faltan), file=sys.stderr)
        print("  Es la primera vez en este equipo; puede tardar unos minutos.", file=sys.stderr)
        print("=" * 68, file=sys.stderr)
        try:
            preparacion.reparar_dependencias(
                lambda texto: print(texto, file=sys.stderr), a_la_vista=True)
        except Exception as e:
            print(f"  [!] No se pudieron instalar: {e}", file=sys.stderr)
        faltan = preparacion.imprescindibles_que_faltan()
        if not faltan:
            print("  [OK] Librerias instaladas. Siguiendo con el arranque.\n", file=sys.stderr)
            return

    raya = "=" * 68
    print(raya, file=sys.stderr)
    print("  ATLAS NO PUEDE ARRANCAR: faltan librerias", file=sys.stderr)
    print(raya, file=sys.stderr)
    for modulo, paquete in faltan.items():
        print("    falta  %-28s  ->  pip install %s" % (modulo, paquete),
              file=sys.stderr)
    print("", file=sys.stderr)
    print("  Todas de una vez:", file=sys.stderr)
    print("      pip install -r requirements.txt", file=sys.stderr)
    print("      python -m playwright install chromium", file=sys.stderr)
    print(raya, file=sys.stderr)
    sys.exit(2)


_comprobar_lo_imprescindible()


# Escribe la pila de todos los hilos en `logs/caidas.txt` al morir. Una muerte nativa (PortAudio,
# Qt, onnxruntime) no sube como excepción.
try:
    from core.caidas import (vigilar_caidas as _vigilar_caidas,
                             hubo_caida_la_vez_pasada as _hubo_caida)
    _parte_de_caidas = _vigilar_caidas()
    # Si la ejecución anterior se cayó, avisa al arrancar y muestra dónde está el parte.
    # Sin ese aviso, una caída pasaría sin que nadie la notara.
    _lo_de_ayer = _hubo_caida()
    if _lo_de_ayer:
        print("\n  [!] La vez pasada ATLAS se cerro sola. El parte esta en:",
              file=sys.stderr)
        print(f"      {_parte_de_caidas}", file=sys.stderr)
        for _linea in _lo_de_ayer.splitlines()[1:4]:
            print(f"      {_linea}", file=sys.stderr)
        print("", file=sys.stderr)
except Exception:
    pass


# Acota el heap de V8 con ATLAS_JS_HEAP_MB (MB; 0 quita el límite). Fijarlo antes de importar
# PyQt6: QtWebEngine lee las banderas al iniciar.
_js_mb = (os.environ.get("ATLAS_JS_HEAP_MB") or "").strip()
if not _js_mb:
    try:
        from dotenv import dotenv_values as _dv
        _js_mb = (_dv().get("ATLAS_JS_HEAP_MB") or "").strip()
    except Exception:
        _js_mb = ""
_js_mb = _js_mb or "192"
if _js_mb != "0" and "QTWEBENGINE_CHROMIUM_FLAGS" not in os.environ:
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (
        "--js-flags=--max-old-space-size=" + _js_mb)

# Apunta Playwright a la caché del sistema si va empaquetado. Debe ejecutarse antes de importar
# playwright en cualquier módulo.
from core.paths import ensure_playwright_browsers_path, fijar_directorio_de_trabajo
ensure_playwright_browsers_path()

# Instala lo barato antes de importar Playwright: el paquete de apt de Kali/Debian viene sin
# `driver/`. Lo pesado va en segundo plano.
try:
    from core.instalador import asegurar_instalacion as _asegurar_instalacion
    _asegurar_instalacion(solo="barato")
except Exception as _e_prep:
    print(f"  [!] No se pudo preparar el entorno, se sigue igualmente: {_e_prep}",
          file=sys.stderr)

# Fija el directorio de trabajo a la carpeta de Atlas: varias rutas son relativas a él.
fijar_directorio_de_trabajo()

def global_exception_logger(exc_type, exc_value, exc_traceback):
    msg = f"\n🔥 [FATAL EXCEPTION CATCHER {time.strftime('%Y-%m-%d %H:%M:%S')}]: {exc_type.__name__}: {exc_value}\n"
    try:
        sys.__stderr__.write(msg)
        traceback.print_exception(exc_type, exc_value, exc_traceback, file=sys.__stderr__)
        sys.__stderr__.flush()
    except Exception:
        pass
    try:
        # Ruta absoluta: una relativa dependería del directorio desde el que se lance. Se escribe
        # aunque la depuración esté apagada.
        from core.registro import carpeta_de_depuracion
        _destino = os.path.join(carpeta_de_depuracion(crear=True), "fatal_error.log")
        with open(_destino, "a", encoding="utf-8") as f:
            f.write(msg)
            traceback.print_exception(exc_type, exc_value, exc_traceback, file=f)
            f.write("\n" + "="*60 + "\n")
    except Exception:
        pass

sys.excepthook = global_exception_logger
threading.excepthook = lambda args: global_exception_logger(args.exc_type, args.exc_value, args.exc_traceback)

class DynamicStream:
    def __init__(self, original_stream):
        self.original_stream = original_stream
        self.signal_emitter = None
        self.ansi_escape = re.compile(r'\x1B(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1B]*(?:\x07|\x1B\\))')
        self.buffer = []
        self.lock = threading.Lock()
        self.timer_started = False

    def write(self, text):
        if self.original_stream:
            try:
                self.original_stream.write(text)
                self.original_stream.flush()
            except Exception:
                pass

        if self.signal_emitter and text:
            clean_text = self.ansi_escape.sub('', text)
            if clean_text:
                spawn_thread = False
                with self.lock:
                    self.buffer.append(clean_text)
                    if not self.timer_started:
                        self.timer_started = True
                        spawn_thread = True
                if spawn_thread:
                    threading.Thread(target=self._flush_loop, daemon=True).start()

    def _flush_loop(self):
        import time
        while True:
            time.sleep(0.05)
            with self.lock:
                if not self.buffer:
                    self.timer_started = False
                    break
                to_send = "".join(self.buffer)
                self.buffer.clear()
            try:
                if self.signal_emitter:
                    self.signal_emitter.emit(to_send)
            except (AttributeError, RuntimeError):
                # Objeto de Qt destruido o aplicación cerrándose: se escribe en la consola
                # original.
                if self.original_stream:
                    try:
                        self.original_stream.write(to_send)
                        self.original_stream.flush()
                    except Exception:
                        pass
                break

    def flush(self):
        # Con la consola de origen cerrada, flush lanza BrokenPipeError. logging lo llama en
        # cada línea, así que el error se silencia aquí.
        if self.original_stream:
            try:
                self.original_stream.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        if self.original_stream:
            return getattr(self.original_stream, name)
        raise AttributeError(f"DynamicStream object has no attribute '{name}'")

def redirect_logging_to_gui(gui_signal):
    import logging
    
    class GUILogHandler(logging.Handler):
        def __init__(self, signal_emitter):
            super().__init__()
            self.signal_emitter = signal_emitter

        def emit(self, record):
            try:
                msg = self.format(record)
                self.signal_emitter.emit(msg + "\n")
            except Exception:
                self.handleError(record)

    formatter = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s')
    gui_handler = GUILogHandler(gui_signal)
    gui_handler.setFormatter(formatter)
    gui_handler.setLevel(logging.INFO)

    root = logging.getLogger()
    # Añade el handler de la GUI sin reemplazar los existentes: `root.handlers =
    # [gui_handler]` borraría también `_consola_logs`, el handler de consola.
    if gui_handler not in root.handlers:
        root.addHandler(gui_handler)
    root.setLevel(logging.INFO)

    for logger_name in logging.root.manager.loggerDict:
        l = logging.getLogger(logger_name)
        if l.handlers:
            l.handlers = []
        l.propagate = True

# Redirección inmediata de streams antes de cualquier importación de librerías o configuración de logging
sys.stdout = DynamicStream(sys.stdout)
sys.stderr = DynamicStream(sys.stderr)
 
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("openai").setLevel(logging.WARNING)
logging.getLogger("openai._base_client").setLevel(logging.WARNING)
# El SDK de Gemini anuncia con logging.info una línea (AFC) en cada llamada.
# Se silencia aquí porque la raíz queda en INFO más abajo.
logging.getLogger("google_genai").setLevel(logging.WARNING)

# Raíz en WARNING a propósito: con INFO, los mensajes por clic de interaction.py taparían lo
# importante. El handler no pasa por la señal de la GUI.
_consola_logs = logging.StreamHandler(DynamicStream(sys.stderr.original_stream))
_consola_logs.setFormatter(logging.Formatter("%(message)s"))
logging.getLogger().addHandler(_consola_logs)
logging.getLogger("atlas_nexus_v5").setLevel(logging.INFO)

if sys.platform == 'win32':
    # Evita fallos de caracteres en la consola de Windows.
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

    # Evita el `ValueError: I/O operation on closed pipe` de Playwright en Windows: envuelve
    # `__del__` del transporte de pipes para silenciar esa excepción.
    from asyncio.proactor_events import _ProactorBasePipeTransport
    
    def _silence_io_error(func):
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except (RuntimeError, ValueError, AttributeError):
                pass
        return wrapper
    _ProactorBasePipeTransport.__del__ = _silence_io_error(_ProactorBasePipeTransport.__del__)

from core.api_client import NvidiaAPI
from browser.web_controller import WebController
from core.memory import SessionMemory
from core.planner import MasterPlanner
from core.executor import CommandExecutor
from core.orchestrator import NavigationOrchestrator
from core.conversational_loop import ConversationalLoop

# Registrar comandos del navegador
import browser.commands  # noqa: F401

class AtlasAgent:
    """Cerebro principal que coordina los Modos y el Historial"""

    # La voz se monta en la primera petición: VozAtlas abre el mezclador de audio y es lento de
    # importar.
    @property
    def voz(self):
        if self._voz_montada is None:
            try:
                from core.voice import VozAtlas
                self._voz_montada = VozAtlas()
                if not self._voz_montada.activa:
                    # `_hay_audio` falso: faltan edge-tts o pygame. Si están y la voz está apagada
                    # (ATLAS_VOZ_ENCENDIDA), se enciende desde el panel.
                    if getattr(self._voz_montada, "_hay_audio", False):
                        print("[ATLAS] La voz esta apagada; responde por escrito. "
                              "Se enciende desde el panel.")
                    else:
                        print("[ATLAS] Sin audio disponible (falta edge-tts); "
                              "responde solo por escrito.")
            except Exception as e_voz:
                print(f"[ATLAS] La voz no esta disponible ({e_voz}); "
                      f"el chat sigue funcionando escrito.")
                self._voz_montada = False      # False = ya se intento y no hay
        return self._voz_montada or None

    @voz.setter
    def voz(self, valor):
        self._voz_montada = valor

    
    def __init__(self):
        # Un NvidiaAPI por rol. Sin variable propia, cada rol usa NVIDIA_MODEL: ver
        # get_model_for_role en core/config.py.
        self.api = NvidiaAPI(role="conversational")
        self.api_os_agent = NvidiaAPI(role="os_agent")
        self.api_navigate = NvidiaAPI(role="navigate")
        # El agente de escritorio tiene su propio rol de modelo, separado del de navegación.
        # Se cambia en Ajustes.
        self.api_desktop = NvidiaAPI(role="desktop")
        # Rol propio para los contactos de WhatsApp: llamadas cortas y aisladas por chat, que
        # pueden usar un modelo más rápido o barato.
        self.api_whatsapp_contacts = NvidiaAPI(role="whatsapp_contacts")

        # Mismo objeto que usa llamadas.py (`_cliente_del_modelo`), no una copia. En agente.py,
        # `agente` es otra cosa: leer el atributo del módulo.
        try:
            from modulos.whatsapp import agente as _agente_whatsapp
            _agente_whatsapp.api_whatsapp_contacts = self.api_whatsapp_contacts
        except Exception as _e:
            print(f"[ATLAS] No se pudo publicar el cliente de WhatsApp para "
                  f"las llamadas: {_e}")

        # Modelo conversacional: es el que muestra el arranque.
        from core.config import get_model_config, get_reasoning_effort_for_model
        cfg = get_model_config(self.api.model)
        active_effort = get_reasoning_effort_for_model(self.api.model) or "none"

        if cfg.has_reasoning and active_effort != "none":
            json_status = "Desactivado (Conflicto de Razonamiento)"
        elif cfg.supports_json_object:
            json_status = "Activo"
        else:
            json_status = "Inactivo (vLLM Schema Constraint)"

        # La GUI muestra el mensaje de bienvenida si está activa;
        # en CLI se imprime un aviso mínimo.
        if "--cli" in sys.argv or "--no-hud" in sys.argv:
            print(f"✦ ATLAS ONLINE ✦ | Modelo: {self.api.model}")

        self.controller = WebController()
        self.controller.api = self.api_navigate
        self.search = self.controller.search
        self.memory = SessionMemory()

        # Una sola voz por sesión: el mezclador se abre una vez. Nace encendida; la crea la
        # propiedad `voz` al pedirla.
        self._voz_montada = None

        # Cada cliente tiene su propio MasterPlanner: así la navegación y el Agente OS pueden
        # usar modelos distintos.
        self.planner = MasterPlanner(self.api_navigate)
        self.planner_os_agent = MasterPlanner(self.api_os_agent)
        self.executor = CommandExecutor(self.controller)
        self.orchestrator = NavigationOrchestrator(
            self.api_navigate, self.planner, self.executor, self.memory, self.controller
        )

        from os_agent.orchestrator import OSDeveloperOrchestrator
        self.os_orchestrator = OSDeveloperOrchestrator(
            self.api_os_agent, self.planner_os_agent, self.executor, self.memory, self.controller
        )
        self.loop = ConversationalLoop(self.api, self.orchestrator, self.memory, self.os_orchestrator, agent=self)

    def conectar_gui(self, gui) -> None:
        """Reparte la GUI a los clientes que la usan.

        `api_whatsapp_contacts` no la recibe: cada mensaje de un contacto refrescaría los
        contadores del panel.
        """
        self.gui = gui
        self.controller.gui = gui
        self.controller.agent = self
        for cliente in (self.api, self.api_os_agent, self.api_navigate, self.api_desktop):
            cliente.gui = gui
        # `self.loop.os_orchestrator` es este mismo objeto, así que ya recibe la GUI.
        self.os_orchestrator.gui = gui

    def limpiar_procesos_de_fondo(self) -> None:
        """Mata los procesos de fondo del Agente OS, de los agentes y de los orquestadores por
        equipo. Las misiones terminadas no se tocan: ver `limpiar_al_cerrar`.
        """
        from os_agent.orchestrator import limpiar_al_cerrar
        bucle = getattr(self, "loop", None)
        por_equipo = getattr(bucle, "_orquestadores_por_equipo", None) or {}
        # Solo limpia lo de las misiones en curso; lo que una misión terminada dejó
        # corriendo se queda (ver `limpiar_al_cerrar`).
        for orq in [self.os_orchestrator, *por_equipo.values()]:
            try:
                limpiar_al_cerrar(orq)
            except Exception:
                pass
        try:
            bucle.agentes.limpiar_todos()
        except Exception:
            pass

    async def run(self):
        """Bucle conversacional de Atlas.

        No limpia nada al volver: `una_vuelta_del_bucle` lo relanza. El apagado real es la señal
        (Ctrl+C o stop del servicio) y lo gestiona `sigint_handler`.
        """
        await self.loop.run()

    def una_vuelta_del_bucle(self, bucle, gui) -> None:
        """Una vuelta de `run` en el hilo del agente; `run_agent_thread` la repite.

        Repone el terminal del panel antes de cada vuelta: el bucle deja `signal_emitter` a None
        al terminar.
        """
        for flujo in (sys.stdout, sys.stderr):
            if hasattr(flujo, "signal_emitter"):
                flujo.signal_emitter = gui.append_text_signal
        try:
            bucle.run_until_complete(self.run())
        except BaseException as e:
            print(f"\n❌ [Agent Thread Error]: {e}")
            traceback.print_exc()
            try:
                gui.append_text_signal.emit(f"\n⚠️ [ERROR EN AGENTE ATLAS]: {e}\n")
            except Exception:
                pass
            time.sleep(1.0)

    async def run_headless(self, task: str, permission_mode: str = "auto") -> int:
        """Ejecuta una misión de principio a fin y termina, sin interfaz ni respuestas.

        Lo que requiera autorización se anota y se informa al final. Devuelve 0 si no quedó nada
        pendiente de revisar.
        """
        orq = self.os_orchestrator
        orq.headless = True
        modo = orq.permissions.set_mode(permission_mode)
        # Fija el modo de permisos: si no, la misión lo deriva del tipo de ejecución y una
        # tarea con plan acabaría en modo manual, esperando a nadie.
        orq.permission_mode_pinned = True

        print(f"\n✦ ATLAS — misión desatendida ✦")
        print(f"  Modelo    : {self.api.model}")
        print(f"  Permisos  : {modo.label} — {modo.description}")
        print(f"  {orq.perimeter.describe()}")
        print(f"  {orq.perimeter_rules.describe()}")
        print(f"  Tarea     : {task}\n")

        try:
            _, texto = await orq.run_os_developer_mode(task)
            print(f"\n{'=' * 60}\n{texto}\n{'=' * 60}")
            return 0 if orq.review_queue.is_empty else 2
        finally:
            orq.cleanup()
            await self.controller.stop()

def arg_value(nombre: str):
    """Lee `--clave valor` o `--clave=valor` de la línea de comandos.

    Sin argparse: `sys.argv` se reparte entre modos de arranque y argparse se quedaría con
    `--help`.
    """
    for i, a in enumerate(sys.argv):
        if a == nombre and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if a.startswith(nombre + "="):
            return a.split("=", 1)[1]
    return None


def sigint_handler(sig, frame):
    # Primero el supervisor: `os._exit(0)` se salta `atexit`, así que hay que pararlo a mano o
    # seguiría reponiendo servicios.
    try:
        from core.servicios import parar_supervisor
        parar_supervisor()
    except Exception:
        pass
    print("\n\033[91m👋 ¡Hasta la próxima!\033[0m")
    global_vars = globals()
    # Una misión `--task` no es la Atlas que tiene WhatsApp, y su salida por
    # señal no es un 0: ver el final de esta función.
    en_tarea = bool(global_vars.get("tarea_directa"))
    gui = None
    try:
        if "agent" in global_vars:
            agent_obj = global_vars["agent"]
            gui = getattr(agent_obj, "gui", None)

            # `os._exit` no ejecuta el `finally` de `AtlasAgent.run`: los procesos de fondo se
            # limpian aquí, antes de la consolidación.
            try:
                agent_obj.limpiar_procesos_de_fondo()
            except Exception:
                pass

            # El cleanup asíncrono corre en un hilo aparte para no reentrar en el event loop
            # principal y evitar deadlocks.
            def do_cleanup():
                try:
                    # Usa `core/bucles.py` (`correr`) en vez de un bucle a mano: un bucle creado y
                    # cerrado aquí no apaga los generadores asíncronos.
                    from core.bucles import correr
                    if hasattr(agent_obj, "loop") and agent_obj.loop:
                        try:
                            correr(agent_obj.loop.handle_exit_consolidation())
                        except Exception:
                            pass
                    # Detiene Playwright en el bucle del agente, donde se creó: desde otro hilo no
                    # guarda la sesión. Sin bucle en marcha, usa uno aparte.
                    if agent_obj.controller and (agent_obj.controller.context or agent_obj.controller.playwright):
                        try:
                            bucle_del_agente = getattr(gui, "agent_loop", None)
                            if bucle_del_agente is not None and bucle_del_agente.is_running():
                                asyncio.run_coroutine_threadsafe(
                                    agent_obj.controller.stop(), bucle_del_agente).result(timeout=10.0)
                            else:
                                correr(agent_obj.controller.stop())
                        except Exception:
                            pass
                except Exception:
                    pass

            cleanup_thread = threading.Thread(target=do_cleanup, daemon=True)
            cleanup_thread.start()
            cleanup_thread.join(timeout=10.0)
    except Exception:
        pass

    # Apaga el motor de WhatsApp antes del `os._exit`, que no ejecuta `finally` ni `atexit`. Solo
    # si el motor es de esta Atlas.
    if not en_tarea:
        try:
            from core.instancia import apagar_whatsapp_si_es_mio
            apagar_whatsapp_si_es_mio(gui)
        except Exception:
            pass

    try:
        from core.instancia import soltar_mando
        soltar_mando()
    except Exception:
        pass

    # Una misión desatendida cortada por señal sale con 128 + la señal (130 con Ctrl+C).
    # El cierre normal de Atlas sigue saliendo con 0.
    os._exit(128 + int(sig) if en_tarea else 0)


# Banner de arranque con lo necesario para entrar al panel. Solo en modo panel: `--task` no tiene
# panel al que entrar.

def _banner_modo_de_color(flujo) -> str:
    """Nivel de color: '24', '256', '16' o '' (sin ANSI).

    Mira la consola de origen de `flujo`. Sin terminal, `NO_COLOR` o `TERM=dumb`: sin color;
    `FORCE_COLOR` lo fuerza.
    """
    if os.environ.get("NO_COLOR"):
        return ""
    term = os.environ.get("TERM", "").lower()
    if term == "dumb":
        return ""
    real = getattr(flujo, "original_stream", None) or flujo
    try:
        es_terminal = bool(real.isatty())
    except Exception:
        es_terminal = False
    if not es_terminal and os.environ.get("FORCE_COLOR", "").strip() in ("", "0"):
        return ""
    if sys.platform == "win32" and es_terminal:
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            consola = k32.GetStdHandle(-11)
            modo = ctypes.c_uint32()
            if not k32.GetConsoleMode(consola, ctypes.byref(modo)):
                return ""
            # 0x0004 = ENABLE_VIRTUAL_TERMINAL_PROCESSING
            if not (modo.value & 0x0004) and not k32.SetConsoleMode(consola, modo.value | 0x0004):
                return ""
        except Exception:
            return ""
        return "24"  # la consola de Windows con VT admite 24 bits
    if os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit") or os.environ.get("WT_SESSION"):
        return "24"
    if "256" in term:
        return "256"
    return "16"


def _banner_de_arranque_texto(datos: dict, ancho: int, modo: str, unicode_ok: bool = True) -> str:
    """Banner compuesto. Sin `modo` no lleva ANSI.

    `datos`: `urls` (lista de (etiqueta, url)), `usuario`, `clave_puesta`, `env`, `modelo`, `pc`;
    lo que falte no se pinta. `unicode_ok=False` fuerza ASCII.
    """
    # Violetas del panel, de oscuro a claro: #6d28d9, #7c3aed, #8b5cf6, #a78bfa.
    violetas = ((0x6d, 0x28, 0xd9), (0x7c, 0x3a, 0xed), (0x8b, 0x5c, 0xf6), (0xa7, 0x8b, 0xfa))
    oscuro, medio, vivo, claro = violetas
    blanco = (0xff, 0xff, 0xff)

    def color(rgb, negrita=False) -> str:
        if not modo:
            return ""
        r, g, b = rgb
        pre = "1;" if negrita else ""
        if modo == "24":
            return f"\x1b[{pre}38;2;{r};{g};{b}m"
        if modo == "256":
            n = 16 + 36 * round(r / 255 * 5) + 6 * round(g / 255 * 5) + round(b / 255 * 5)
            return f"\x1b[{pre}38;5;{n}m"
        basico = "97" if min(rgb) > 200 else ("95" if sum(rgb) > 450 else "35")
        return f"\x1b[{pre}{basico}m"

    def degradado(t: float):
        x = max(0.0, min(1.0, t)) * (len(violetas) - 1)
        i = min(int(x), len(violetas) - 2)
        f = x - i
        a, b = violetas[i], violetas[i + 1]
        return tuple(round(a[k] + (b[k] - a[k]) * f) for k in range(3))

    fin = "\x1b[0m" if modo else ""
    if unicode_ok:
        logo = (
            " █████╗ ████████╗██╗      █████╗ ███████╗",
            "██╔══██╗╚══██╔══╝██║     ██╔══██╗██╔════╝",
            "███████║   ██║   ██║     ███████║███████╗",
            "██╔══██║   ██║   ██║     ██╔══██║╚════██║",
            "██║  ██║   ██║   ███████╗██║  ██║███████║",
            "╚═╝  ╚═╝   ╚═╝   ╚══════╝╚═╝  ╚═╝╚══════╝",
        )
        raya, borde, esq_ini, esq_med, esq_fin, flecha, elipsis, rombo = "─", "│", "┌", "├", "└", "▸", "…", "◆"
    else:
        logo = (
            "    _  _____ _        _    ____ ",
            "   / \\|_   _| |      / \\  / ___|",
            "  / _ \\ | | | |     / _ \\ \\___ \\",
            " / ___ \\| | | |___ / ___ \\ ___) |",
            "/_/   \\_\\_| |_____/_/   \\_\\____/ ",
        )
        raya, borde, esq_ini, esq_med, esq_fin, flecha, elipsis, rombo = "-", "|", "+", "+", "+", ">", "...", "*"

    sangria = "  "
    ancho = max(30, min(int(ancho or 80), 78))
    ancho_logo = max(len(f) for f in logo)
    lineas = [""]
    if ancho >= ancho_logo + len(sangria):
        for fila in logo:
            trozos, ultimo = [], None
            for i, ch in enumerate(fila):
                if ch != " ":
                    cod = color(degradado(i / max(1, ancho_logo - 1)), True)
                    if cod != ultimo:
                        trozos.append(cod)
                        ultimo = cod
                trozos.append(ch)
            lineas.append((sangria + "".join(trozos)).rstrip() + fin)
        lema = "A S I S T E N T E   P E R S O N A L"
        if ancho >= len(lema) + len(sangria):
            lineas.append(sangria + color(medio) + lema + fin)
    else:
        lineas.append(sangria + color(claro, True) + rombo + " A T L A S" + fin)
    lineas.append("")
    estado = sangria + color(vivo, True) + flecha + " Iniciando Atlas" + elipsis + fin
    coletilla = "panel listo, servicios en camino"
    if ancho >= len(sangria) + 20 + len(coletilla):
        estado += " " + color(claro) + coletilla + fin
    lineas.append(estado)

    def titulo(texto: str, esquina: str) -> None:
        cabeza = f"{esquina}{raya} {texto} "
        resto = max(3, ancho - len(sangria) - len(cabeza))
        lineas.append(sangria + color(oscuro) + esquina + raya + " " + fin + color(claro, True) + texto + fin
                      + " " + color(oscuro) + raya * resto + fin)

    def fila(etiqueta: str, valor, destacar: bool = True) -> None:
        if not valor:
            return
        tinta = color(blanco, True) if destacar else color(claro)
        lineas.append(sangria + color(oscuro) + borde + fin + "  " + color(medio) + f"{etiqueta:<12}" + fin
                      + tinta + str(valor) + fin)

    lineas.append("")
    urls = list(datos.get("urls") or [])
    if urls:
        titulo("PANEL", esq_ini)
        for etiqueta, url in urls:
            fila(etiqueta, url)
        fila("Se habla", "desde el panel; aquí solo va el registro", destacar=False)
        titulo("INICIO DE SESIÓN" if unicode_ok else "INICIO DE SESION", esq_med)
    else:
        titulo("INICIO DE SESIÓN" if unicode_ok else "INICIO DE SESION", esq_ini)
        fila("Se habla", "desde el panel; aquí solo va el registro", destacar=False)
    fila("Usuario", datos.get("usuario"))
    clave = datos.get("clave_puesta")
    if clave is True:
        fila("Contraseña", "configurada (no se muestra)", destacar=False)
    elif clave is False:
        fila("Contraseña", "sin definir: solo se entra desde la red local", destacar=False)
    fila("Se cambian", "ATLAS_WEB_USER / ATLAS_WEB_PASSWORD", destacar=False)
    fila("en", datos.get("env"), destacar=False)
    if datos.get("modelo") or datos.get("pc"):
        titulo("ATLAS", esq_med)
        fila("Modelo", datos.get("modelo"), destacar=False)
        fila("PC", datos.get("pc"), destacar=False)
    lineas.append(sangria + color(oscuro) + esq_fin + raya * max(3, ancho - len(sangria) - 1) + fin)
    lineas.append("")
    texto = "\n".join(lineas)
    if not unicode_ok:
        # Las tildes de los textos tampoco caben en ASCII.
        import unicodedata
        texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return texto


def _banner_datos(host: str, agent) -> dict:
    """Lo que enseña el banner, sacado de donde ya lo calcula Atlas. Sin red ni esperas."""
    datos: dict = {"urls": []}
    try:
        from core import sentinel_builder as _sb
        puerto = _sb._puerto_servidor()
        datos["urls"].append(("Local", f"http://localhost:{puerto}"))
        h = (host or "").strip()
        if h in ("", "0.0.0.0", "::"):
            ip = _sb._ip_lan()  # socket UDP sin enviar nada
            if ip:
                datos["urls"].append(("Red local", f"http://{ip}:{puerto}"))
        elif h not in ("127.0.0.1", "localhost", "::1"):
            datos["urls"].append(("Red", f"http://{h}:{puerto}"))
        publica = (os.environ.get("ATLAS_PUBLIC_URL") or "").strip()
        if publica:
            datos["urls"].append(("Pública", publica))
        tunel = _sb._detectar_url_cloudflared()
        if tunel and tunel.rstrip("/") != publica.rstrip("/"):
            datos["urls"].append(("Cloudflare", tunel))
    except Exception:
        pass
    try:
        from core.web_server import _obtener_credenciales_servidor
        usuario, clave = _obtener_credenciales_servidor()
        datos["usuario"] = usuario
        datos["clave_puesta"] = bool(clave)
        del clave
    except Exception:
        pass
    try:
        from core.paths import env_path
        datos["env"] = env_path()
    except Exception:
        pass
    try:
        modelo = getattr(getattr(agent, "api", None), "model", None)
        if modelo:
            datos["modelo"] = str(modelo).split("/")[-1]
    except Exception:
        pass
    try:
        from core.node_manager import node_manager
        datos["pc"] = node_manager.obtener_resumen_terminal()
    except Exception:
        pass
    return datos


def _mostrar_banner_de_arranque(host: str, agent) -> None:
    """Pinta el banner de arranque. Nunca impide el arranque: si algo falla, deja al menos la URL
    local.
    """
    try:
        import shutil
        datos = _banner_datos(host, agent)
        flujo = sys.stdout
        real = getattr(flujo, "original_stream", None) or flujo
        codificacion = getattr(real, "encoding", None) or "utf-8"
        modo = _banner_modo_de_color(flujo)
        ancho = shutil.get_terminal_size((80, 24)).columns
        texto = _banner_de_arranque_texto(datos, ancho, modo, True)
        try:
            texto.encode(codificacion)
        except (UnicodeError, LookupError):
            texto = _banner_de_arranque_texto(datos, ancho, modo, False)
        flujo.write(texto + "\n")
        flujo.flush()
    except Exception:
        try:
            from core.web_server import _puerto_activo
            print(f"[Atlas] Panel web: http://localhost:{_puerto_activo}")
        except Exception:
            pass


if __name__ == "__main__":
    # Entorno al arrancar: máquina y PC del usuario conectada. De ahí depende dónde ejecuta el
    # Agente OS (`core/entorno.py`).
    try:
        from core.entorno import resumen_al_arrancar
        print(f"[ENTORNO] {resumen_al_arrancar()}")
    except Exception as _e_entorno:
        print(f"[ENTORNO] No se pudo determinar el entorno de ejecucion: {_e_entorno}")

    # Misión desatendida (`--task`). Se lee antes de enganchar las señales: de ello depende qué se
    # apaga al salir.
    tarea_directa = arg_value("--task") or arg_value("-t")

    signal.signal(signal.SIGINT, sigint_handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, sigint_handler)

    try:
        import atexit
        from core.instancia import apagar_whatsapp_si_es_mio, soltar_mando
        # Atexit corre en orden inverso: el motor de WhatsApp, registrado primero, se apaga el
        # último. Una tarea directa no lo registra.
        if not tarea_directa:
            atexit.register(apagar_whatsapp_si_es_mio)
        atexit.register(soltar_mando)
        # El supervisor repone los servicios que se apagan al cerrar:
        # por eso se para antes de apagarlos.
        from core.servicios import parar_supervisor
        atexit.register(parar_supervisor)
    except Exception:
        pass

    # Una misión desatendida (`--task`) se atiende antes que nada:
    # no necesita interfaz ni bucle conversacional.
    if tarea_directa:
        agent = AtlasAgent()
        modo_pedido = arg_value("--mode") or "auto"
        try:
            codigo = asyncio.run(agent.run_headless(tarea_directa, modo_pedido))
        except KeyboardInterrupt:
            codigo = 130
        sys.exit(codigo)

    # Modo web: toda la interfaz se sirve en el navegador, en local o desde la IP de un VPS.
    from core.web_server import WebGUIAdapter, iniciar_servidor_web_en_hilo

    agent = AtlasAgent()
    gui = WebGUIAdapter(agent=agent)
    agent.conectar_gui(gui)

    sys.stdout.signal_emitter = gui.append_text_signal
    sys.stderr.signal_emitter = gui.append_text_signal
    redirect_logging_to_gui(gui.append_text_signal)

    host_web = os.environ.get("ATLAS_WEB_HOST", "0.0.0.0")
    puerto_web = int(os.environ.get("ATLAS_WEB_PORT", "8000"))
    # No abre el navegador salvo con `--open-browser` o `--browser`
    # (pensado para VPS, servidores y control manual).
    abrir_nav = ("--open-browser" in sys.argv or "--browser" in sys.argv)
    # El recuadro de URLs del servidor lo sustituye el banner, que enseña el puerto real.
    iniciar_servidor_web_en_hilo(host=host_web, port=puerto_web, abrir_navegador=abrir_nav, gui=gui, agent=agent,
                                 anunciar=False)
    _mostrar_banner_de_arranque(host_web, agent)

    # Primero lo costoso (Chromium, Go, motor compilado) y después los servicios,
    # que quedan vigilados. Los pasos se imprimen en pantalla.
    def _instalar_y_levantar():
        def _decir(texto: str) -> None:
            print(texto)
        try:
            from core.instalador import asegurar_instalacion
            hechos = asegurar_instalacion(_decir, solo="caro")
            if hechos:
                _decir(f"[instalador] Listo: {'; '.join(hechos)}.")
        except Exception as e:
            _decir(f"[instalador] No se pudo completar la instalacion: {e}")
        try:
            from core.servicios import arrancar_todo
            arrancar_todo(_decir)
        except Exception as e:
            _decir(f"[servicios] No se pudo arrancar el supervisor: {e}")
        # Barrido de arranque: borra los restos de transferencias a medias, que nadie recoge.
        try:
            from core.canal_archivos import barrer_lo_viejo
            barrer_lo_viejo()
        except Exception:
            pass
        # Borra los ficheros sueltos de `archivos/temporales/` de más de 6 horas. Las subcarpetas
        # no se tocan; las 6 horas protegen a otra Atlas viva.
        try:
            from core.documentos import limpiar_temporales
            limpiar_temporales(6 * 3600)
        except Exception:
            pass

    threading.Thread(target=_instalar_y_levantar, daemon=True,
                     name="atlas-instalador-servicios").start()

    # Precalienta en segundo plano OpenAI, oído, buscador y voz.
    def _calentar_lo_pesado():
        for _ in range(30):
            if getattr(gui, "page_loaded", False):
                break
            time.sleep(0.1)
        for de_donde, como in (("core.api_client", "calentar_openai"),
                               ("browser.search.search_module", "calentar_buscador"),
                               ("core.listen", "calentar_oido")):
            try:
                __import__(de_donde, fromlist=[como])
                getattr(sys.modules[de_donde], como)()
            except Exception:
                pass
        try:
            voz = agent.voz
            if voz is not None:
                voz.gui = gui
                try:
                    voz._abrir_mezclador()
                except Exception:
                    pass
                from core.voice import catalogo_de_voces
                catalogo_de_voces("es")
        except Exception:
            pass

    threading.Thread(target=_calentar_lo_pesado, daemon=True, name="calentar-lo-pesado").start()

    # Bucle conversacional del agente Atlas
    def run_agent_thread():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        gui.agent_loop = loop
        gui.input_queue = asyncio.Queue()

        model_name = agent.api.model.split("/")[-1] if agent.api.model else "Desconocido"
        from core.node_manager import node_manager
        resumen_pc = node_manager.obtener_resumen_terminal()
        welcome_text = (
            f"✦ ATLAS CLOUD ONLINE ✦\n"
            f"Model: {model_name}\n"
            f"Panel web: http://localhost:{puerto_web}\n"
            f"PC Conectada: {resumen_pc}\n"
            f"------------------------------------------\n"
        )
        gui.append_text_signal.emit(welcome_text)
        print(f"[Atlas Sentinel] 💻 Estado PC inicial: {resumen_pc}")

        # Un «salir» o una excepción solo termina el bucle, no el proceso: se relanza sin apagar
        # nada.
        while True:
            agent.una_vuelta_del_bucle(loop, gui)

    t = threading.Thread(target=run_agent_thread, daemon=True, name="atlas-agent-thread")
    t.start()

    # El hilo principal solo espera; el cierre entra por `sigint_handler`.
    # SIGINT y SIGTERM se capturan arriba, nunca llega KeyboardInterrupt.
    while True:
        time.sleep(1)

