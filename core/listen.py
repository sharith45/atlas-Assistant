"""Oído de ATLAS: micrófono, detección de voz y transcripción.

El reloj de la intervención corre desde la última palabra reconocida, no desde el último ruido.
"""

import asyncio
import logging
import os
import threading
import time
from typing import Callable, Optional

from core import oido as _oido
from core import vad as _vad

logger = logging.getLogger("AtlasOido")

try:
    import pyaudio
    HAY_PYAUDIO = True
except ImportError:
    HAY_PYAUDIO = False

FRECUENCIA = _oido.FRECUENCIA
TROZO = _oido.MUESTRAS_POR_TANDA
CANALES = 1

VENTANAS_DE_RUIDO = 80
VECES_SOBRE_EL_RUIDO = 3.0
# Veces sobre el piso de ruido para contar como voz (no respiración ni ventilador).
# Se ajusta con ATLAS_VOZ_LISTON_DE_VOZ.
VECES_SOBRE_EL_RUIDO_PARA_VOZ = float(
    os.getenv("ATLAS_VOZ_LISTON_DE_VOZ") or 1.8)

# Trozos de 100 ms guardados mientras se abre la sesión del reconocedor (ver `escuchar_una_frase`).
# Si abrirla tarda más, un búfer no lo arregla.
TROZOS_DE_ANTESALA = 20
SUELO_ABSOLUTO = 180.0
TECHO_ABSOLUTO = 3000.0


intensidad = _oido.intensidad


# Silencio, en segundos, que cierra una intervención; quien habla se para a pensar a mitad de idea.
# El reconocedor marca si la frase cerró.
SILENCIO_PARA_CORTAR = _oido.MS_SILENCIO_COMO_MUCHO / 1000

# Techo por intervención: si alguien habla sin parar, igual hay que contestarle.
MAX_SEGUNDOS_FRASE = _oido.MS_MAXIMO_ESCUCHANDO / 1000

# Variedad regional del español.
IDIOMA_WEB = _oido.IDIOMA


_pa_global = None

def calentar_oido() -> None:
    """Pre-inicializa PyAudio y el reconocedor de Google en segundo plano, para que el escaneo de
    audio de Windows no pese en el primer clic. Lo llama `_calentar_lo_pesado`.
    """
    global _pa_global
    # Carga antes el detector de voz, aunque no haya PyAudio: cargarlo al pulsar el botón haría
    # esperar al usuario.
    try:
        _vad.DetectorDeVoz().preparar()      # la sesión queda compartida
    except Exception as e:
        logger.debug(f"Precalentamiento del detector: {e}")
    if not HAY_PYAUDIO:
        return
    try:
        if _pa_global is None:
            _pa_global = pyaudio.PyAudio()
            try:
                _pa_global.get_default_input_device_info()
            except Exception:
                pass
        _oido.disponible()
    except Exception as e:
        logger.debug(f"Precalentamiento de oído: {e}")


def por_que_no_se_puede_oir() -> str:
    """Motivo por el que no se puede oír, para mostrárselo al usuario.
    Cadena vacía si nada falta.

    La clave VOZ_ATLAS va en el `.env` (ver `.env.ejemplo`); si falta, el motivo lo dice.
    """
    if not HAY_PYAUDIO:
        return "falta PyAudio, que es lo que abre el micrófono (pip install pyaudio)"
    ok, motivo = _oido.disponible()
    return "" if ok else motivo


class OidoAtlas:
    """Oye por el micrófono y entrega la intervención completa, en texto."""

    def __init__(self, indice_dispositivo: Optional[int] = None,
                 idioma: str = IDIOMA_WEB):
        global _pa_global
        if indice_dispositivo is None:
            indice_env = os.getenv("ATLAS_MICROFONO_INDICE", "").strip()
            if indice_env.isdigit():
                indice_dispositivo = int(indice_env)
            else:
                nombre_env = os.getenv("ATLAS_MICROFONO_NOMBRE", "").strip().lower()
                if nombre_env:
                    for m in microfonos_disponibles():
                        if nombre_env in m["nombre"].lower():
                            indice_dispositivo = m["indice"]
                            break
        self.indice = indice_dispositivo
        self.idioma = idioma if "-" in idioma else IDIOMA_WEB
        self.motor = ""
        self._oreja: Optional[_oido.Oido] = None
        self._pa = _pa_global
        self._flujo = None
        self._parar = threading.Event()
        # El flujo lo cierra quien lo abrió: si otro hilo lo cierra mientras `read()` bloquea en
        # PortAudio, el proceso cae sin excepción.
        self._una_a_la_vez = threading.Lock()
        self._lector_fuera = threading.Event()
        self._lector_fuera.set()
        self._recientes: list[float] = []
        self._umbral = 0.0
        # La voz la decide el detector (core/vad.py), no el volumen: un portazo también lo tiene.
        # Sin modelo, `hay_voz()` devuelve None.
        self._vad = _vad.DetectorDeVoz()

    # Puesta en marcha

    def preparar(self) -> str:
        """Deja el oído listo y devuelve cuál quedó activo ("" si ninguno)."""
        global _pa_global
        if self.motor:
            return self.motor
        ok, motivo = _oido.disponible()
        if not ok:
            logger.warning(f"No hay oído: {motivo}")
            return ""
        if not HAY_PYAUDIO:
            logger.warning("Falta pyaudio: no se puede abrir el micrófono.")
            return ""
        self.motor = "google"
        # Carga el modelo del detector de voz al arrancar, para no pagar ese coste
        # en la primera frase.
        self._vad.preparar()
        
        info_disp = ""
        try:
            if self._pa is None:
                if _pa_global is not None:
                    self._pa = _pa_global
                else:
                    self._pa = pyaudio.PyAudio()
                    _pa_global = self._pa
            if self.indice is not None:
                dinfo = self._pa.get_device_info_by_index(self.indice)
                info_disp = (f" (dispositivo [{self.indice}] "
                             f"{arreglar_el_nombre(dinfo.get('name', ''))})")
            else:
                dinfo = self._pa.get_default_input_device_info()
                # Un predeterminado que graba los altavoces hace que Atlas se oiga a sí misma sin
                # error. Abre y da audio: hay que detectarlo a propósito.
                cambio = self._huir_del_bucle(dinfo)
                if cambio is not None:
                    dinfo = cambio
                    self.indice = int(dinfo.get("index"))
                    info_disp = (f" (dispositivo [{self.indice}] "
                                 f"{arreglar_el_nombre(dinfo.get('name', ''))})")
                else:
                    info_disp = (f" (predeterminado [{dinfo.get('index', '')}] "
                                 f"{arreglar_el_nombre(dinfo.get('name', ''))})")
        except Exception:
            pass

        # No se muestra la URL del servicio de voz a texto: solo el micrófono y el
        # idioma. El detalle técnico va en los logs (`ATLAS_LOGS=1`).
        from core.registro import logs_tecnicos as _logs_tecnicos
        if _logs_tecnicos():
            print(f"  [Atlas/oído] micrófono{info_disp} -> "
                  f"{_oido.donde_se_oye(_oido.MODELO_MICROFONO)}", flush=True)
        else:
            print(f"  [Atlas/oído] micrófono{info_disp} listo (idioma {self.idioma}).",
                  flush=True)
        logger.info(f"Oído listo (idioma {self.idioma}), sin navegador de por medio.")
        return self.motor

    def _huir_del_bucle(self, dinfo):
        """Si el predeterminado graba los altavoces, busca otro.

        Devuelve el elegido, o None si sirve el predeterminado. Ni actúa si se eligió a mano
        (`ATLAS_MICROFONO_INDICE`, `ATLAS_MICROFONO_NOMBRE` o Ajustes).
        """
        if not es_un_bucle(dinfo.get("name") or ""):
            return None
        utiles = [m for m in microfonos_disponibles()
                  if not es_un_bucle(m["nombre"]) and not _es_virtual(m["nombre"])]
        alternativa = next((m for m in utiles if _suena_a_microfono(m["nombre"])),
                           utiles[0] if utiles else None)
        if alternativa is None:
            print(f"  [Atlas/oído] OJO: el único dispositivo de entrada es "
                  f"'{arreglar_el_nombre(dinfo.get('name', ''))}', que graba lo que suena por los "
                  f"altavoces. Atlas se va a oír a sí misma.", flush=True)
            return None
        print(f"  [Atlas/oído] el predeterminado de Windows es "
              f"'{arreglar_el_nombre(dinfo.get('name', ''))}', que graba los altavoces y no una voz. "
              f"Uso '{alternativa['nombre']}' en su lugar.", flush=True)
        try:
            return self._pa.get_device_info_by_index(alternativa["indice"])
        except Exception:
            return None

    # Escucha

    def _abrir(self):
        if self._pa is None:
            self._pa = pyaudio.PyAudio()
        return self._pa.open(format=pyaudio.paInt16, channels=CANALES,
                             rate=FRECUENCIA, input=True,
                             input_device_index=self.indice,
                             frames_per_buffer=TROZO)

    def escuchar_una_frase(self, al_detectar_voz: Optional[Callable] = None,
                           al_parcial: Optional[Callable] = None) -> str:
        """Bloquea hasta oír una intervención completa y devuelve su texto."""
        if not self.motor and not self.preparar():
            return ""

        # Solo una escucha a la vez: si hay otra, devuelve cadena vacía; encolarla o esperarla
        # pisaría el flujo.
        if not self._una_a_la_vez.acquire(blocking=False):
            logger.debug("Ya había una escucha en marcha; esta se descarta.")
            # Pausa de 0,1 s antes de devolver cadena vacía: sin ella, quien llama reintenta sin
            # freno y el bucle gira al 100 % de CPU.
            time.sleep(0.1)
            return ""
        try:
            return self._escuchar_de_verdad(al_detectar_voz, al_parcial)
        finally:
            self._una_a_la_vez.release()

    def _escuchar_de_verdad(self, al_detectar_voz, al_parcial) -> str:
        self._parar.clear()

        # Abre antes el micrófono y luego la sesión, sin dejar de grabar: no se pierde lo dicho al
        # pulsar.
        #
        # `flujo` es local: lo cierra este método.
        try:
            flujo = self._abrir()
        except Exception as e:
            logger.warning(f"No se pudo abrir el micrófono: {e}")
            return ""
        self._flujo = flujo
        self._lector_fuera.clear()

        # Descarta el audio que sobró de la escucha anterior.
        try:
            disponible = flujo.get_read_available()
            if disponible > 0:
                flujo.read(disponible, exception_on_overflow=False)
        except Exception:
            pass

        # Mantiene la sesión abierta entre frases: abrirla en cada una retrasaría el
        # inicio de cada respuesta. Solo se abre la primera vez y cuando caduca.
        antesala = []
        if self._oreja is None or not self._oreja.abierto:
            # Modelo del micrófono, no el de llamadas: sin el segundo argumento, Google usa
            # `phone_call` (ver `MODELO_MICROFONO` en core/oido.py).
            oreja = _oido.Oido(self.idioma, _oido.MODELO_MICROFONO)
            salio_mal = []

            def _abrir_la_sesion():
                try:
                    if not oreja.abrir():
                        salio_mal.append(oreja.error or "sin motivo")
                except Exception as e:      # pragma: no cover - red
                    salio_mal.append(str(e))

            hilo = threading.Thread(target=_abrir_la_sesion, daemon=True)
            hilo.start()
            # Mientras se abre la sesión sigue grabando, para no perder las palabras
            # dichas justo al pulsar el botón.
            while hilo.is_alive() and not self._parar.is_set():
                try:
                    antesala.append(flujo.read(TROZO, exception_on_overflow=False))
                except Exception:
                    break
                if len(antesala) > TROZOS_DE_ANTESALA:
                    antesala.pop(0)
            hilo.join(timeout=3.0)
            if salio_mal:
                logger.warning(f"No se pudo abrir el oído: {salio_mal[0]}")
                return ""
            self._oreja = oreja
        else:
            self._oreja.reiniciar()

        # El detector de voz tiene estado (analiza el audio como secuencia), así que
        # se reinicia para que la intervención nueva no arrastre la anterior.
        self._vad.reiniciar()

        # No se filtra aquí si era voz: lo decidirán el reconocedor y el detector.
        for _guardado in antesala:
            try:
                self._oreja.oir(_guardado)
            except Exception:
                break

        empezo = 0.0
        aviso_dado = False
        ultimo = ""
        hablo = False

        # Dos relojes distintos: el del último sonido del micrófono y el de la última
        # palabra nueva de Google. Ver `espera_segun_lo_dicho` en core/oido.py.
        ultimo_sonido = 0.0
        ultima_palabra = 0.0
        palabras_vistas = 0     # cuántas van; distingue palabras nuevas de correcciones

        try:
            while not self._parar.is_set():
                pcm = flujo.read(TROZO, exception_on_overflow=False)
                if not pcm:
                    continue

                ahora = time.monotonic()
                if not empezo:
                    empezo = ahora

                nivel = intensidad(pcm)
                self._recientes.append(nivel)
                if len(self._recientes) > VENTANAS_DE_RUIDO:
                    self._recientes.pop(0)
                self._umbral = min(max(min(self._recientes) * VECES_SOBRE_EL_RUIDO,
                                       SUELO_ABSOLUTO), TECHO_ABSOLUTO)

                # Último sonido real, según el detector de voz, no el volumen: teclear no debe
                # alargar el turno. Sin modelo (`hay_voz()` es None), manda el nivel.
                suena_a_voz = self._vad.hay_voz(pcm)
                if suena_a_voz is None:
                    suena_a_voz = nivel > self._umbral * VECES_SOBRE_EL_RUIDO_PARA_VOZ
                if suena_a_voz:
                    ultimo_sonido = ahora

                oreja = self._oreja
                if oreja is None:
                    break

                if oreja.oir(pcm):
                    hablo = True
                    # Si llegan palabras antes de que el nivel pase el umbral, el reloj de sonido
                    # arranca aquí: no queda en cero con alguien hablando.
                    if not ultimo_sonido:
                        ultimo_sonido = ahora
                    if not aviso_dado and al_detectar_voz:
                        aviso_dado = True
                        _avisar(al_detectar_voz)

                    texto = oreja.texto()

                    # Las correcciones no reinician la espera; llegan tarde.
                    #
                    # Se cuentan palabras (`oreja.palabras`): perder una corta la frase; cambiar
                    # una tilde, no.
                    cuantas_palabras = len(texto.split())
                    if cuantas_palabras > palabras_vistas:
                        palabras_vistas = cuantas_palabras
                        ultima_palabra = ahora

                    if texto and texto != ultimo:
                        ultimo = texto
                        _avisar(al_parcial, texto)

                if not hablo:
                    continue

                # ¿Terminó el turno?
                frase_cerrada = getattr(oreja, "frase_cerrada", False)
                callado_ms = (ahora - ultimo_sonido) * 1000
                sin_texto_ms = (ahora - ultima_palabra) * 1000
                pasado_ms = (ahora - empezo) * 1000

                if pasado_ms >= _oido.MS_MAXIMO_ESCUCHANDO:
                    break

                # Techo duro: el turno cierra pase lo que pase. Con casco, la respiración puede
                # frenar el reloj acústico; el de la transcripción siempre crece.
                ventana_ms = _oido.espera_segun_lo_dicho(ultimo, frase_cerrada)

                # Si el techo no supera la ventana de frase colgada, gana el techo y el turno
                # cierra antes de las últimas palabras.
                techo_ms = _oido.techo_de_espera(ventana_ms)
                if callado_ms >= techo_ms or sin_texto_ms >= techo_ms:
                    break

                # Primero, el silencio debe cubrir la ventana de la última frase: una colgada
                # espera más; una terminada corta ya.
                if callado_ms < ventana_ms:
                    continue

                # Después, el turno cierra cuando la transcripción deja de crecer: Google puede
                # tener texto en vuelo. No se usa un plazo fijo.
                if sin_texto_ms < _oido.MS_GRACIA_TRANSCRIPCION:
                    continue

                break
        except Exception as e:
            logger.warning(f"Error leyendo del micrófono: {e}")
        finally:
            # Cierra el flujo de este método, no `self._flujo`, que ya pudo cambiar. Al final
            # activa `_lector_fuera` para avisar a `cerrar()`.
            self._cerrar(flujo)
            if self._flujo is flujo:
                self._flujo = None
            self._lector_fuera.set()

        texto = ""
        oreja = self._oreja
        if oreja is not None:
            try:
                texto = oreja.texto()
                oreja.reiniciar()
            except Exception:
                pass
        if not texto:
            logger.debug("Ruido descartado: no salió ninguna palabra.")
        return texto

    async def escuchar_una_frase_async(self, al_detectar_voz=None,
                                       al_parcial=None) -> str:
        """La captura bloquea; se va a un hilo para no congelar la interfaz."""
        return await asyncio.to_thread(self.escuchar_una_frase,
                                       al_detectar_voz, al_parcial)

    @staticmethod
    def _cerrar(flujo) -> None:
        """Cierra el flujo recibido sin tocar `self`."""
        if not flujo:
            return
        try:
            flujo.stop_stream()
        except Exception:
            pass
        try:
            flujo.close()
        except Exception:
            pass

    def detener(self) -> None:
        """Corta la escucha en curso, pero deja el oído vivo para la siguiente."""
        self._parar.set()

    def cerrar(self, espera: float = 2.0) -> None:
        """Suelta el micrófono. Lo llama la ventana al apagar la escucha.

        Pide salir al lector y espera hasta `espera` segundos; no lo cierra por debajo, pues el
        lector puede estar en `read()`.
        """
        self.detener()
        salio = self._lector_fuera.wait(timeout=espera)
        # Cuando el lector ya ha salido, aquí solo queda el flujo de una escucha que nunca arrancó.
        if salio:
            self._cerrar(self._flujo)
            self._flujo = None
        else:
            logger.warning(
                "El micrófono sigue ocupado tras %.1fs; no se cierra a la fuerza.",
                espera)
        if self._oreja is not None:
            self._oreja.cerrar()
            self._oreja = None
        # No se apaga PortAudio aquí: `self._pa` es `_pa_global`, compartido por el proceso.
        # El micrófono se libera con `close()` del flujo.
        self.motor = ""


# Bucles: graban la salida de altavoces; se reconocen por nombre, multiidioma.
# Se amplía con `ATLAS_MICROFONOS_DE_BUCLE`, separados por comas.
NOMBRES_DE_BUCLE = (
    "stereo mix", "mezcla estereo", "mixagem estereo", "mixage stereo",
    "stereomix", "stereomischung", "missaggio stereo", "stereo-mix",
    "what u hear", "wave out mix", "loopback", "monitor of ", "mezcla de sonido",
)


# Reenvían al predeterminado: si este es un bucle, elegirlos vuelve al bucle.
# No son bucles, pero tampoco son una salida.
NOMBRES_VIRTUALES = (
    "asignador de sonido", "sound mapper", "mapeador de sonido",
    "controlador primario", "primary sound capture", "mappeur de sons",
)

# Nombres de micrófono real: se prefiere uno de estos al primero que no sea bucle,
# porque el asignador de Windows reenvía al predeterminado.
NOMBRES_DE_MICROFONO = (
    "microfono", "microphone", "mikrofon", "micro", "headset", "mic ",
)


def arreglar_el_nombre(texto: str) -> str:
    """Repara los nombres que PortAudio entrega mal decodificados.

    Llegan como UTF-8 leído en latin-1: se deshace esa conversión. Si falla, se devuelve el
    nombre tal cual.
    """
    if not texto:
        return texto
    if not any(p in texto for p in ("Ã", "Â", "â€", "Ð")):
        return texto
    try:
        arreglado = texto.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return texto
    return arreglado or texto


def _sin_tildes(texto: str) -> str:
    import unicodedata
    limpio = unicodedata.normalize("NFD", arreglar_el_nombre(texto).lower())
    return "".join(c for c in limpio if unicodedata.category(c) != "Mn")


def es_un_bucle(nombre: str) -> bool:
    """Indica si el dispositivo es un bucle que graba los altavoces."""
    if not nombre:
        return False
    plano = _sin_tildes(nombre)
    extra = [n.strip() for n in
             (os.getenv("ATLAS_MICROFONOS_DE_BUCLE") or "").split(",") if n.strip()]
    return any(m in plano for m in NOMBRES_DE_BUCLE) or \
        any(_sin_tildes(n) in plano for n in extra)


def _es_virtual(nombre: str) -> bool:
    """Indica si es un enrutador del sistema y no hardware real."""
    plano = _sin_tildes(nombre or "")
    return any(v in plano for v in NOMBRES_VIRTUALES)


def _suena_a_microfono(nombre: str) -> bool:
    plano = _sin_tildes(nombre or "")
    return any(m in plano for m in NOMBRES_DE_MICROFONO)


def apagar_el_audio() -> None:
    """Apaga PortAudio del todo; se llama una sola vez, al cerrar Atlas.

    El objeto `_pa_global` es único para el proceso.
    Apagarlo en cada escucha dejaría la variable apuntando a un objeto muerto.
    """
    global _pa_global
    pa, _pa_global = _pa_global, None
    if pa is None:
        return
    try:
        pa.terminate()
    except Exception as e:
        logger.debug(f"No se pudo apagar PortAudio: {e}")


def _avisar(fn, texto: str = "") -> None:
    """Llama a la función de aviso sin dejar que su fallo pare la escucha."""
    if not fn:
        return
    try:
        fn(texto) if texto else fn()
    except Exception:
        pass


def microfonos_disponibles() -> list:
    """Los micrófonos reales del sistema, sin duplicados de nombre."""
    if not HAY_PYAUDIO:
        return []
    # Reutiliza el PortAudio del proceso si existe; si no, crea uno propio.
    # Levantar y soltar otra capa de audio bajo un flujo abierto puede romperla.
    propia = _pa_global is None
    pa = pyaudio.PyAudio() if propia else _pa_global
    vistos, salida = set(), []
    try:
        try:
            por_defecto = pa.get_default_input_device_info().get("index")
        except Exception:
            por_defecto = None
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            # El nombre se repara antes de deduplicar y de mostrarlo.
            nombre = arreglar_el_nombre((info.get("name") or "").strip())
            if info.get("maxInputChannels", 0) <= 0 or nombre in vistos:
                continue
            vistos.add(nombre)
            salida.append({"indice": i, "nombre": nombre,
                           "por_defecto": i == por_defecto})
    finally:
        if propia:
            pa.terminate()
    return salida
