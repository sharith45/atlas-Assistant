
"""Voz a texto con el reconocedor de Chrome: `a_texto()` para ficheros, `Oido` en directo.

El servicio puede cortarse: un sustituto debe callarse ante el ruido.
"""
from __future__ import annotations

import array
import json
import logging
import math
import os
import queue
import threading
import time
from typing import Optional

logger = logging.getLogger("AtlasOido")

try:
    # Con ruta explícita (`core/paths.py::env_path`): sin ruta, `load_dotenv()` sube por los padres
    # y puede coger el `.env` de otro proyecto.
    from core.paths import env_path
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=env_path(), override=True)
except Exception:
    pass

# Clave del reconocimiento de voz: `VOZ_ATLAS` en el `.env` (o `voz_atlas`, `MIWA_CLAVE_GOOGLE`).
# Distinta de `GOOGLE_API_KEY` y de core/voice.py.
_NOMBRES_DE_LA_CLAVE = ("VOZ_ATLAS", "voz_atlas", "MIWA_CLAVE_GOOGLE")

# Motivo que devuelve `disponible()` sin clave. Se avisa una vez por arranque
# (`_avisado_sin_clave`): `disponible()` se consulta mucho.
FALTA_LA_CLAVE = ("falta VOZ_ATLAS en el .env: es la clave del reconocimiento de voz y sin ella "
                  "Atlas no oye el micrófono, las llamadas ni las notas de voz")
_avisado_sin_clave = False


def clave() -> str:
    """Devuelve la clave del reconocimiento de voz del entorno, o "" si no hay. Se lee en cada uso:
    el panel recarga el `.env` al cambiar.
    """
    for nombre in _NOMBRES_DE_LA_CLAVE:
        valor = (os.getenv(nombre) or "").strip()
        if valor:
            return valor
    return ""


ARRIBA = "https://www.google.com/speech-api/full-duplex/v1/up"
ABAJO = "https://www.google.com/speech-api/full-duplex/v1/down"

# Idioma del reconocimiento (`ATLAS_IDIOMA_VOZ`). La variedad regional importa: cambia el modelo de
# lenguaje que desempata palabras parecidas.
IDIOMA = os.getenv("ATLAS_IDIOMA_VOZ", "es-CO")

# `phone_call` para llamadas y notas de WhatsApp (audio de línea): cierra antes la frase.
# El micrófono usa el general (`model=` vacío).
MODELO_LLAMADA = os.getenv("ATLAS_VOZ_MODELO_LLAMADA", "phone_call")
MODELO_MICROFONO = os.getenv("ATLAS_VOZ_MODELO_MICROFONO", "")

# Si `ATLAS_VOZ_MODELO` está definido, manda sobre los dos anteriores (compatibilidad).
_MODELO_FORZADO = os.getenv("ATLAS_VOZ_MODELO")
if _MODELO_FORZADO is not None:
    MODELO_LLAMADA = MODELO_MICROFONO = _MODELO_FORZADO

MODELO = MODELO_LLAMADA

# Frecuencia de audio que espera el servicio y que entregan el micrófono y el motor de llamadas.
# Cambiarla obliga a revisar el resto del audio.
FRECUENCIA = 16000

# Tamaño de cada trozo de audio: 100 ms, lo que entrega el motor de llamadas. Es un compromiso
# entre dar contexto al reconocedor y no añadir retraso.
MS_POR_TANDA = 100
MUESTRAS_POR_TANDA = FRECUENCIA * MS_POR_TANDA // 1000

# La bajada espera a que el POST de subida cree la pareja: si llega antes,
# recibe HTTP 400.
#
# Mientras no responde, la subida manda silencio.
SEGUNDOS_ANTES_DE_BAJAR = 0.35

# Nivel RMS de 16 bits objetivo de la voz que entra.
# Por debajo de unos 500, el reconocedor duda de lo ya escrito
# y reescribe la frase a la baja.
VOLUMEN_OBJETIVO = float(os.getenv("ATLAS_VOZ_OBJETIVO") or 2500)

# Ganancia máxima que se aplica: doce veces recupera un altavoz sobre la mesa.
# Una ganancia mayor amplifica el ruido de la habitación.
GANANCIA_MAXIMA = float(os.getenv("ATLAS_VOZ_GANANCIA_MAX") or 12.0)

# Por debajo de este nivel no se aplica ganancia: es silencio o ruido de fondo.
# Amplificarlo hace que el reconocedor invente palabras.
PISO_DE_RUIDO = float(os.getenv("ATLAS_VOZ_PISO") or 45)

# Suavizado de la ganancia al subir; bajar es instantáneo.
# Con 0.6, el volumen llega a nivel útil en dos tandas, sin comerse el inicio.
SUAVIZADO = 0.6

# Fracción del techo de 16 bits que se deja libre al escalar.
# Recortar la punta de la voz crea una onda cuadrada que el reconocedor entiende peor.
MARGEN = 0.95

# Silencios que dan el turno por terminado (`.env` con `_ms`); `suelo` es el mínimo.
#
# Bajarlos demasiado corta a la gente a media frase.
def _ms(clave: str, defecto: int, suelo: int = 150) -> int:
    try:
        return max(suelo, int(float(os.getenv(clave) or defecto)))
    except (TypeError, ValueError):
        return defecto


# Ventana de silencio para una frase ya cerrada, 250 ms por defecto.
# Ver `ventana_segun_lo_dicho`.
MS_SILENCIO_SI_CERRÓ = _ms("ATLAS_VOZ_SILENCIO_CERRADA", 250)

# Ventana normal de silencio: 500 ms, el suelo de los asistentes de voz que se sienten
# rápidos (entre 500 y 800).
MS_SILENCIO_COMO_MUCHO = _ms("ATLAS_VOZ_SILENCIO", 500)

# Palabras mínimas para creer que es frase entera (`frase_cerrada`):
# acorta la espera a la mitad.
#
# Una sola palabra, como «¿Qué?», no basta.
PALABRAS_PARA_CREERSE_EL_PUNTO = int(
    os.getenv("ATLAS_VOZ_PALABRAS_PARA_CERRAR") or 3)

# Tope desde la última palabra: el turno se cierra aunque siga entrando audio,
# porque la guardia de voz no tiene techo.
MS_ESPERA_MAXIMA = _ms("ATLAS_VOZ_ESPERA_MAXIMA", 2000)

# Tope por si no calla: se contesta con lo que haya.
MS_MAXIMO_ESCUCHANDO = 30_000


# El silencio se mide desde que la persona calla, no desde la última entrega de Google:
# así, la espera de Google se solapa con la ventana.

# Gracia para que Google suelte las palabras en vuelo tras callar.
# No es plazo fijo: mientras lleguen parciales, se espera.
MS_GRACIA_TRANSCRIPCION = _ms("ATLAS_VOZ_GRACIA", 350)

# Silencio si la frase queda colgada: lo transcrito termina en «y», «que»,
# «para» o «porque»; quien habla sigue en mitad de la idea.
MS_SILENCIO_SI_COLGADA = _ms("ATLAS_VOZ_SILENCIO_COLGADA", 800)

# Palabras que dejan la frase colgada. Van sin tilde a propósito: Google acentúa, y «qué», «cómo» o
# «sí» son frase entera.
PALABRAS_QUE_DEJAN_COLGADO = frozenset("""
    y e o u ni que pero sino aunque porque pues mientras si como cuando donde
    mas cual cuales cuyo cuya cuyos cuyas quien quienes
    a ante bajo con contra de desde durante en entre hacia hasta para por
    según sin sobre tras
    el la los las un una unos unas lo al del
    mi mis tu tus su sus nuestro nuestra nuestros nuestras
""".split())


def frase_colgada(texto: str) -> bool:
    """¿Termina en una palabra que obliga a seguir hablando?"""
    if not texto:
        return False
    palabras = texto.strip().rstrip(",;:").split()
    if not palabras:
        return False
    return palabras[-1].lower().strip(",;:") in PALABRAS_QUE_DEJAN_COLGADO


def techo_de_espera(ventana_ms: float) -> float:
    """Lo máximo que se espera tras callarse la persona.

    Techo, no plazo: evita que un micrófono que nunca calla deje el turno abierto. Si la ventana
    lo supera, gana el techo; si coinciden, la frase se corta.
    """
    return max(MS_ESPERA_MAXIMA, ventana_ms + MS_GRACIA_TRANSCRIPCION)


def ventana_segun_lo_dicho(texto: str, cerrada: bool, ms_colgada: float = None,
                           ms_cerrada: float = None, ms_normal: float = None) -> tuple:
    """Devuelve (ms de silencio, ventana) para cerrar el turno.

    «colgada»: acaba en palabra que obliga a seguir. «corta»: menos de
    `PALABRAS_PARA_CREERSE_EL_PUNTO` palabras. Un ms_* None toma su constante al momento.
    """
    if ms_colgada is None:
        ms_colgada = MS_SILENCIO_SI_COLGADA
    if ms_cerrada is None:
        ms_cerrada = MS_SILENCIO_SI_CERRÓ
    if ms_normal is None:
        ms_normal = MS_SILENCIO_COMO_MUCHO
    if frase_colgada(texto):
        return ms_colgada, "colgada"

    # Menos de `PALABRAS_PARA_CREERSE_EL_PUNTO` palabras sin cerrar: la frase todavía no ha
    # empezado, y se espera la ventana colgada, no la corta.
    if not cerrada and len(texto.split()) < PALABRAS_PARA_CREERSE_EL_PUNTO:
        return ms_colgada, "corta"

    if cerrada:
        return ms_cerrada, "cerrada"
    return ms_normal, "normal"


def espera_segun_lo_dicho(texto: str, cerrada: bool) -> float:
    """Cuántos ms de silencio hacen falta, según la ventana de `ventana_segun_lo_dicho`."""
    return ventana_segun_lo_dicho(texto, cerrada)[0]


def intensidad(pcm: bytes) -> float:
    """Fuerza media del trozo de audio (RMS de 16 bits). Sin numpy, para correr en cada tanda."""
    if len(pcm) < 2:
        return 0.0
    muestras = array.array("h")
    muestras.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    return math.sqrt(sum(m * m for m in muestras) / len(muestras))


# Traza de la voz por pantalla, no al log, porque se mira al encender el micrófono.
# Con `ATLAS_VOZ_DEBUG=1`; si no está, hereda `ATLAS_LOGS`.
from core.registro import nivel as _nivel_de
_NIVEL_TRAZA = _nivel_de("ATLAS_VOZ_DEBUG")
TRAZA = _NIVEL_TRAZA not in ("", "0")

# Con `ATLAS_VOZ_DEBUG=2` sale además la línea cruda que manda el servicio.
TRAZA_CRUDA = _NIVEL_TRAZA not in ("", "0", "1")

# Con `ATLAS_VOZ_GRABAR=1` se guarda en `.wav` lo que va al reconocedor.
#
# Apagado por defecto: graba todo lo que se dice por teléfono.
GRABAR = os.getenv("ATLAS_VOZ_GRABAR", "") not in ("", "0")


class _Grabadora:
    """Guarda en un .wav el audio de una sesión, solo con `ATLAS_VOZ_GRABAR`.

    Sin audio no crea fichero.
    """

    def __init__(self, sesion: int):
        self.sesion = sesion
        self._wav = None
        self.ruta = ""
        self.muestras = 0

    def _abrir(self) -> None:
        import wave
        carpeta = os.path.join(_carpeta_de_grabaciones(), "oido")
        os.makedirs(carpeta, exist_ok=True)
        marca = time.strftime("%Y%m%d-%H%M%S")
        self.ruta = os.path.join(carpeta, f"{marca}-sesion{self.sesion}.wav")
        self._wav = wave.open(self.ruta, "wb")
        self._wav.setnchannels(1)
        self._wav.setsampwidth(2)
        self._wav.setframerate(FRECUENCIA)
        print(f"  [oido] grabando lo que se le manda al reconocedor -> {self.ruta}")

    def anotar(self, pcm: bytes) -> None:
        if not pcm:
            return
        try:
            if self._wav is None:
                self._abrir()
            self._wav.writeframes(pcm)
            self.muestras += len(pcm) // 2
        except Exception as e:
            print(f"  [oido] no se pudo grabar: {e}")
            self._wav = None

    def cerrar(self) -> None:
        if self._wav is None:
            return
        try:
            self._wav.close()
            print(f"  [oido] grabados {self.muestras / FRECUENCIA:.1f}s en {self.ruta}")
        except Exception:
            pass
        self._wav = None


def _carpeta_de_grabaciones() -> str:
    """Devuelve (y crea) la carpeta de los .wav, la de la depuración de `core.registro`."""
    from core.registro import carpeta_de_depuracion
    return carpeta_de_depuracion(crear=True)


# Registro de lo que envía el servicio.
# Se abre de forma perezosa, como el .wav.
_CUADERNO = {"ruta": "", "avisado": False}


def _apuntar_lo_que_llega(linea: str) -> None:
    """Con `ATLAS_VOZ_GRABAR=1`, escribe cada línea del servicio en un `.jsonl`.

    El fichero sirve de entrada a `procesar_linea` en un banco de pruebas.
    """
    if not GRABAR:
        return
    try:
        if not _CUADERNO["ruta"]:
            carpeta = os.path.join(_carpeta_de_grabaciones(), "oido")
            os.makedirs(carpeta, exist_ok=True)
            marca = time.strftime("%Y%m%d-%H%M%S")
            _CUADERNO["ruta"] = os.path.join(
                carpeta, f"{marca}-lo-que-llega.jsonl")
            print("  [oido] apuntando lo que manda el servicio -> "
                  f"{_CUADERNO['ruta']}", flush=True)
        with open(_CUADERNO["ruta"], "a", encoding="utf-8") as f:
            f.write(linea + "\n")
    except Exception as e:
        # Avisa una vez; si falla, falla en cada línea que llega.
        if not _CUADERNO["avisado"]:
            _CUADERNO["avisado"] = True
            print(f"  [oido] no se pudo apuntar lo que llega: {e}", flush=True)


# Si está activo, la traza no saca parciales, solo el resultado final.
# Se usa al transcribir ficheros, donde nadie mira la terminal.
SOLO_EL_RESULTADO = False

# Caracteres del final que se muestran cuando el reconocedor corrige
# lo que ya se había dicho.
COLA_AL_CORREGIR = 70


def _traza(mensaje: str, parcial: bool = False) -> None:
    if not TRAZA:
        return
    if parcial and SOLO_EL_RESULTADO:
        return
    print(f"  [voz->texto] {mensaje}", flush=True)


def nombre_del_modelo(modelo: str) -> str:
    """Nombre del modelo para mostrar.
    La cadena vacía (micrófono) pide a Google el modelo general, sin parámetro.
    """
    return modelo or "general (sin parámetro)"


def donde_se_oye(modelo: str = None) -> str:
    """Devuelve el endpoint y el modelo para mostrar. Sin argumento, usa el defecto de `Oido`
    (`MODELO`).
    """
    cual = MODELO if modelo is None else modelo
    return (f"{ARRIBA} (sube) | {ABAJO} (baja) | "
            f"lang={IDIOMA} | model={nombre_del_modelo(cual)}")


def disponible() -> tuple:
    """Indica si el oído se puede usar: devuelve (sí o no, y el motivo si no)."""
    global _avisado_sin_clave
    try:
        import requests  # noqa: F401
    except ImportError:
        return False, "falta requests: pip install requests"
    if not clave():
        # Sin clave, Google rechaza cada sesión y el oído se queda sordo sin decir por qué: se
        # dice aquí, antes de abrir nada.
        if not _avisado_sin_clave:
            _avisado_sin_clave = True
            logger.warning(f"No hay oído: {FALTA_LA_CLAVE}.")
        return False, FALTA_LA_CLAVE
    return True, ""


class Oido:
    """Conexión abierta a la que se pasa audio según llega; va devolviendo lo que oye."""

    def __init__(self, idioma: str = IDIOMA, modelo: str = MODELO):
        self.idioma = idioma
        self.modelo = modelo
        self.error = ""

        # La frase se guarda por trozos, con su `result_index`. El servicio corrige los anteriores
        # al hablar: sustituir un solo campo deja solo el último.
        self._segmentos: dict = {}          # {posición: (texto, ¿final?)}
        self._desde = 0                     # de aquí para atrás, ya contestado
        # El servicio numera los trozos desde cero en cada sesión; `_base` desplaza esos índices
        # para que sigan creciendo.
        self._base = 0
        self.frase_cerrada = False
        self.ultima_palabra = 0.0
        self.palabras = 0

        self._hay_novedad = False
        self._lock = threading.Lock()
        self._cola: queue.Queue = queue.Queue()
        self._activo = False
        self._hilos: list = []
        self._sesion = 0
        # Mantener la escucha abierta es cosa de quien llama a `abrir()`, no del
        # servicio: si la conexión se cae, se levanta otra.
        self._quiere_oir = False
        self._abierta_desde = 0.0
        # Se enciende cuando la bajada de esta sesión recibe un 200 (`_bajar`). Sin ella, una
        # sesión con hilos vivos es sorda, no viva.
        self._escuchando = None
        self._vigilante = None
        # Última vez que el vigilante reabrió una sesión caída (ver
        # `_arrancar_vigilante`).
        self._ultimo_reintento = 0.0
        # Ganancia aplicada al audio. Cambia despacio.
        self._ganancia = 1.0

    # Abrir y cerrar

    def abrir(self) -> bool:
        """Levanta y mantiene las dos mitades.

        La conexión caduca hacia el minuto. Si se corta, `_activo` sigue en `True` y la escucha
        parece abierta sin audio: por eso se rota antes de caducar y se reabre si cae.
        """
        ok, motivo = disponible()
        if not ok:
            self.error = motivo
            return False
        self.cerrar()
        self._quiere_oir = True
        if not self._abrir_sesion(desde_cero=True):
            return False
        self._vigilar_la_sesion()
        return True

    def _abrir_sesion(self, desde_cero: bool) -> bool:
        """Abre una sesión con el servicio. `desde_cero` solo es verdadero la primera vez.

        Al relevar, la cola no se vacía: lo grabado durante el relevo se conserva.
        """
        self._activo = True
        self._sesion += 1
        sesion = self._sesion
        self._abierta_desde = time.monotonic()
        pareja = os.urandom(8).hex().upper()
        if desde_cero:
            while not self._cola.empty():
                try:
                    self._cola.get_nowait()
                except queue.Empty:
                    break
            self.reiniciar()
            self._desde = 0
            self._base = 0
        else:
            # Al relevar, la numeración sigue donde estaba: sin desplazar `_base`, los trozos
            # nuevos caerían por debajo de `_desde` y se descartarían.
            with self._lock:
                visto = max(self._segmentos) + 1 if self._segmentos else 0
                self._base = max(self._desde, visto)

        _traza(f"abriendo sesion {sesion} -> {ABAJO}"
               f"?lang={self.idioma}&model={self.modelo}")
        # La subida se abre primero y da de alta la pareja (`SEGUNDOS_ANTES_DE_BAJAR`).
        # La bajada sale cuando la subida ya está conectada y envió un paquete.
        subida_lista = threading.Event()
        bajada_escucha = threading.Event()
        # Se guarda para el vigilante: es la única señal de que esta mitad de la
        # sesión llegó a existir en el servicio (ver `_arrancar_vigilante`).
        self._escuchando = bajada_escucha
        subida = threading.Thread(target=self._subir,
                                  args=(sesion, pareja, subida_lista,
                                        bajada_escucha),
                                  daemon=True, name=f"AtlasOidoSubida-{sesion}")
        subida.start()
        # Hilos que vigila el vigilante. Los de la sesión anterior se están cerrando
        # por el relevo y no deben contar.
        self._hilos = [subida]
        subida_lista.wait(timeout=2.0)
        time.sleep(SEGUNDOS_ANTES_DE_BAJAR)
        if not self._activo or self._sesion != sesion:
            # Si la sesión se cerró o la relevó otra, la subida termina sin bajada.
            return True
        bajada = threading.Thread(target=self._bajar,
                                  args=(sesion, pareja, bajada_escucha),
                                  daemon=True, name=f"AtlasOidoBajada-{sesion}")
        bajada.start()
        self._hilos = [bajada, subida]
        return True

    # Segundos de vida de una sesión antes de relevarla. El servicio la corta
    # hacia el minuto. Es un mínimo: el relevo espera a un silencio.
    VIDA_DE_LA_SESION = 45.0

    # Tope duro: pasado este tiempo se releva aunque la persona siga hablando.
    # Evita que el servicio corte la sesión en mitad de una frase.
    TOPE_DE_LA_SESION = 55.0

    # Segundos que la bajada tiene para contestar 200 antes de cortarla por sorda.
    # Una sesión sorda no espera al plazo de vida.
    SESION_SORDA = 1.5

    def _vigilar_la_sesion(self):
        """Lanza un único vigilante por escucha: `abrir()` puede llamarse varias veces, y
        dos vigilantes se pisarían relevando sesiones en bucle.
        """
        if getattr(self, "_vigilante", None) and self._vigilante.is_alive():
            return
        self._arrancar_vigilante()

    def relevar(self, motivo: str = "") -> bool:
        """Cambia de sesión ahora, sin esperar al vigilante. Devuelve si se pudo.

        Para una sesión abierta que deja de devolver resultados, algo que el vigilante
        no detecta.
        """
        if not self._quiere_oir:
            return False
        _traza(f"relevo de sesion{(' ' + motivo) if motivo else ''}")
        return self._abrir_sesion(desde_cero=False)

    def _arrancar_vigilante(self):
        """Releva la sesión antes de que caduque, y la reabre si se cayó.

        Espera a un silencio: relevar a mitad de frase la partiría en dos.
        El plazo es un mínimo.
        """
        def vigilar():
            while self._quiere_oir:
                time.sleep(0.5)
                if not self._quiere_oir:
                    return
                # Exige que todos los hilos estén vivos, no alguno: una bajada rechazada con
                # la subida todavía en marcha es una sesión sorda, no viva.
                vivo = bool(self._hilos) and all(h.is_alive() for h in self._hilos)
                edad = time.monotonic() - self._abierta_desde
                # Dos segundos sin palabras cuentan como silencio. `ultima_palabra` se escribe con
                # `time.monotonic()`: con `time.time()` siempre parecería silencio.
                callado = (time.monotonic() - (self.ultima_palabra or 0)) > 2.0

                # Sorda es la que no enciende `escuchando` tras `SESION_SORDA` s. El silencio no
                # cuenta: una sesión sana puede estar callada un buen rato.
                sorda = (self._escuchando is not None
                         and not self._escuchando.is_set()
                         and edad >= self.SESION_SORDA)

                if not vivo or sorda:
                    # Como mucho una reapertura cada 1,5 s: si el servicio rechaza todas las
                    # bajadas, reabrir en cada vuelta solo encadena sesiones muertas.
                    ahora = time.monotonic()
                    if ahora - self._ultimo_reintento >= 1.5:
                        self._ultimo_reintento = ahora
                        _traza(f"la sesion {self._sesion} "
                               f"{'no llegó a oír' if vivo else 'se cayó'}"
                               f"; reabriendo")
                        self._abrir_sesion(desde_cero=False)
                elif edad >= self.VIDA_DE_LA_SESION and callado:
                    _traza(f"relevo de sesion a los {edad:.0f}s (en silencio)")
                    self._abrir_sesion(desde_cero=False)
                elif edad >= self.TOPE_DE_LA_SESION:
                    # Al llegar al tope se releva aunque siga hablando: el servicio corta por su
                    # cuenta, y si lo hace antes la frase se parte sin aviso.
                    _traza(f"relevo de sesion a los {edad:.0f}s "
                           f"(TOPE: sigue hablando, pero el servicio va a cortar)")
                    self._abrir_sesion(desde_cero=False)

        self._vigilante = threading.Thread(target=vigilar, daemon=True,
                                           name="AtlasOidoVigilante")
        self._vigilante.start()

    def cerrar(self):
        self._quiere_oir = False
        self._activo = False
        try:
            self._cola.put_nowait(None)
        except Exception:
            pass

    @property
    def abierto(self) -> bool:
        return self._activo

    # Subida y bajada

    def _subir(self, sesion: int, pareja: str,
               lista: Optional[threading.Event] = None,
               escuchando: Optional[threading.Event] = None):
        """Manda el audio según llega y mantiene la conexión abierta.

        `lista` se enciende al salir el primer paquete y es lo que abre la bajada. Sin
        `escuchando` encendida no sale audio de la cola.
        """
        import requests

        grabadora = _Grabadora(sesion) if GRABAR else None
        # Tanda de silencio: se manda primero, para que la `pair` exista antes de que
        # llegue la bajada, y cuando la cola no trae nada.
        silencio = b"\x00" * (MUESTRAS_POR_TANDA * 2)

        def ir_dando():
            try:
                # `requests` no pide el primer trozo hasta tener la conexión
                # abierta y las cabeceras enviadas: este es ese instante.
                if lista is not None:
                    lista.set()
                yield silencio
                ultimo_envio = time.time()
                while self._activo and self._sesion == sesion:
                    try:
                        # El audio no sale hasta que la bajada escucha: lo enviado antes se pierde.
                        # La subida espera en la cola a esa sesión.
                        if escuchando is not None and not escuchando.wait(0.2):
                            raise queue.Empty
                        trozo = self._cola.get(timeout=0.2)
                    except queue.Empty:
                        # Si pasa más de un segundo sin datos se manda una tanda de silencio, para
                        # que el servicio no dé la subida por acabada.
                        if time.time() - ultimo_envio >= 1.0:
                            ultimo_envio = time.time()
                            yield silencio
                        continue
                    if trozo is None:
                        return
                    if trozo:
                        ultimo_envio = time.time()
                        # Se graba aquí, justo antes de enviarlo: es el byte exacto que sale por el
                        # cable.
                        if grabadora is not None:
                            grabadora.anotar(trozo)
                        yield trozo
            finally:
                if grabadora is not None:
                    grabadora.cerrar()

        try:
            requests.post(
                ARRIBA,
                params={"key": clave(), "pair": pareja, "output": "json",
                        "lang": self.idioma, "pFilter": "0",
                        "maxAlternatives": "1", "app": "chromium",
                        "model": self.modelo,
                        "continuous": "", "interim": ""},
                headers={"Content-Type": f"audio/l16; rate={FRECUENCIA}"},
                data=ir_dando(), timeout=(10, None))
        except Exception as e:
            if self._activo and self._sesion == sesion:
                logger.debug(f"la subida terminó: {e}")

    def _bajar(self, sesion: int, pareja: str,
               escuchando: Optional[threading.Event] = None):
        """Lee resultados hasta que se corte. Es una conexión larga."""
        import requests

        def conectar():
            return requests.get(ABAJO,
                                params={"key": clave(), "pair": pareja,
                                        "output": "json"},
                                stream=True, timeout=(10, None))

        try:
            r = conectar()
            if r.status_code == 400:
                # Un 400 suele significar que la subida aún no dio de alta la `pair` (ver
                # `SEGUNDOS_ANTES_DE_BAJAR`): se espera otro margen antes de darla por perdida.
                time.sleep(SEGUNDOS_ANTES_DE_BAJAR)
                r = conectar()
            if r.status_code != 200:
                # Google responde con una página HTML de error: de ahí se saca solo el
                # `<title>`.
                detalle = ""
                try:
                    import re
                    titulo = re.search(r"<title>(.*?)</title>", r.text, re.S)
                    if titulo:
                        detalle = f" ({titulo.group(1).strip()})"
                except Exception:
                    pass
                self.error = f"la bajada contestó HTTP {r.status_code}{detalle}"
                logger.warning(self.error)
                return
            # A partir de aquí la subida ya puede sacar audio de la cola (ver `_subir`).
            if escuchando is not None:
                escuchando.set()
            # Traza de la bajada, solo con `ATLAS_VOZ_DEBUG`. Sin troceo en la respuesta,
            # `iter_lines` retiene los parciales hasta llenar su búfer.
            _traza(f"bajada {sesion}: {r.status_code} · transfer-encoding="
                   f"{r.headers.get('Transfer-Encoding', '-')} · "
                   f"chunked={getattr(r.raw, 'chunked', None)}")
            for cruda in r.iter_lines():
                if not self._activo or self._sesion != sesion:
                    break
                if not cruda:
                    continue
                self.procesar_linea(cruda.decode("utf-8", "replace").strip())
        except Exception as e:
            if self._activo and self._sesion == sesion:
                logger.debug(f"la bajada terminó: {e}")
        finally:
            # Al cortarse la bajada, la subida deja de sacar audio; lo que llegue espera
            # a la sesión que la releve.
            if escuchando is not None:
                escuchando.clear()

    def procesar_linea(self, linea: str) -> bool:
        """Aplica una línea del servicio a la frase; devuelve si trajo algo.

        Va separada del HTTP para probar el armado con líneas reales, sin copiar la lógica
        en las pruebas.
        """
        if not linea:
            return False
        if TRAZA_CRUDA:
            print(f"  [voz->texto crudo] {linea}", flush=True)
        # Se guarda la línea antes de parsearla, por si no es JSON.
        _apuntar_lo_que_llega(linea)
        try:
            datos = json.loads(linea)
        except Exception:
            return False

        indice = int(datos.get("result_index", 0) or 0)
        resultados = datos.get("result", []) or []
        hubo = False
        with self._lock:
            antes_de_todo = self._juntar()
            for n, res in enumerate(resultados):
                alternativas = res.get("alternative", [])
                if not alternativas:
                    continue
                trozo = alternativas[0].get("transcript", "")
                if not trozo.strip():
                    continue
                donde = self._base + indice + n
                if donde < self._desde:
                    continue                # de una frase ya entregada
                cerrado = bool(res.get("final"))

                # Si el servicio devuelve un prefijo de lo ya escrito, se conserva lo más largo.
                # El `final` no manda: el servicio también se retracta al final.
                antes = self._segmentos.get(donde)
                if antes is not None and not antes[1]:
                    trozo = self.fundir(antes[0], trozo, mismo_trozo=True)
                    if trozo == antes[0] and not cerrado:
                        continue            # no trajo nada nuevo

                self._segmentos[donde] = (trozo, cerrado)
                hubo = True

            if hubo:
                # Desde `result_index` el resultado reemplaza lo anterior: se descartan los no
                # definitivos tras el último trozo. Los definitivos se conservan.
                tope = self._base + indice + len(resultados)
                for pos in [p for p, (_t, fin) in self._segmentos.items()
                            if p >= tope and not fin]:
                    del self._segmentos[pos]

                ultimo = self._segmentos[max(self._segmentos)]
                entero = self._juntar()

                # El reloj del silencio solo se reinicia si la frase crece; las repeticiones no
                # cuentan. `palabras` cuenta todo lo que llega.
                self.palabras += 1
                self._hay_novedad = True
                # Un signo final solo cuenta con al menos `PALABRAS_PARA_CREERSE_EL_PUNTO`
                # palabras: sobre una palabra suelta no indica que haya terminado.
                puntuada = (ultimo[1]
                            or entero.endswith((".", "?", "!", "…")))
                self.frase_cerrada = (
                    puntuada and len(entero.split()) >= PALABRAS_PARA_CREERSE_EL_PUNTO)
                if entero != antes_de_todo:
                    self.ultima_palabra = time.monotonic()
                    anterior = antes_de_todo
                    antes_de_todo = entero
                    if self.frase_cerrada:
                        remate = "  (frase cerrada)"
                    elif puntuada:
                        remate = "  (puntuada, pero muy corta: se espera)"
                    else:
                        remate = ""
                    # Al crecer se traza la cola; al corregirse o cerrarse, entera.
                    if self.frase_cerrada or not entero.startswith(anterior):
                        if self.frase_cerrada:
                            # La frase que cierra se traza entera: es el resultado.
                            _traza(f'oigo: "{entero}"{remate}')
                        else:
                            # Una corrección a mitad se traza solo con la cola, para ver qué
                            # cambió.
                            cola = entero[-COLA_AL_CORREGIR:]
                            puntos = "..." if len(entero) > COLA_AL_CORREGIR else ""
                            _traza(f'oigo: (corregido) {puntos}{cola}{remate}',
                                   parcial=True)
                    else:
                        nuevo = entero[len(anterior):].strip()
                        if nuevo:
                            _traza(f"oigo: ...{nuevo}{remate}", parcial=True)
        return hubo

    # Preparación del audio

    def _subir_el_volumen(self, pcm: bytes) -> bytes:
        """Sube la ganancia del audio flojo.
        Sin numpy o con la tanda callada, devuelve el PCM tal cual.

        Con audio muy flojo, el reconocedor revisa hacia abajo lo ya escrito.
        El silencio no se amplifica.
        """
        try:
            import numpy as np
        except ImportError:
            return pcm

        muestras = np.frombuffer(pcm, dtype=np.int16)
        if muestras.size == 0:
            return pcm
        flotante = muestras.astype(np.float32)
        fuerza = float(np.sqrt(np.mean(flotante ** 2)))
        if fuerza < PISO_DE_RUIDO:
            return pcm

        deseada = min(VOLUMEN_OBJETIVO / fuerza, GANANCIA_MAXIMA)

        # Baja la ganancia al instante y la sube despacio: subirla despacio evita el bombeo;
        # bajarla despacio deja saturar la señal.
        if deseada < self._ganancia:
            self._ganancia = deseada
        else:
            self._ganancia = (SUAVIZADO * self._ganancia
                              + (1.0 - SUAVIZADO) * deseada)

        # Techo por pico: la ganancia nunca deja saturar la señal,
        # pase lo que pase con su historial.
        pico = float(np.max(np.abs(flotante)))
        if pico > 0:
            self._ganancia = min(self._ganancia, (32767.0 * MARGEN) / pico)

        if self._ganancia <= 1.05:
            return pcm

        subido = flotante * self._ganancia
        np.clip(subido, -32768, 32767, out=subido)
        return subido.astype(np.int16).tobytes()

    def oir(self, pcm: bytes) -> bool:
        """Tanda de audio. True si acaban de aparecer palabras nuevas.

        No bloquea: el audio se encola y lo atienden los hilos.
        """
        if not self._activo:
            return False
        if pcm:
            try:
                self._cola.put_nowait(self._subir_el_volumen(pcm))
            except queue.Full:
                pass
        with self._lock:
            if self._hay_novedad:
                self._hay_novedad = False
                return True
            return False

    @staticmethod
    def fundir(viejo: str, nuevo: str, mismo_trozo: bool = False) -> str:
        """Une `viejo` y `nuevo` en una frase.

        Con `mismo_trozo`, `nuevo` reemplaza a `viejo` y gana el más largo. El solape se busca
        por palabras; la última se compara por prefijo, pues puede venir a medio escribir.
        """
        def llano(p: str) -> str:
            """Normaliza `p` solo para comparar, no para guardar: el servicio pone mayúscula al
            empezar frase.
            """
            return p.strip(".,;:¿?¡!…").lower()

        v, n = viejo.split(), nuevo.split()
        if not v:
            return nuevo
        if not n:
            return viejo
        if v == n:
            return viejo

        # Conserva el espacio inicial: `_juntar` lo usa para saber si un trozo empieza
        # palabra nueva o continúa la anterior.
        sangria = viejo[:len(viejo) - len(viejo.lstrip())] or             nuevo[:len(nuevo) - len(nuevo.lstrip())]

        vl, nl = [llano(p) for p in v], [llano(p) for p in n]
        if vl == nl:
            return viejo

        # Si lo que llevamos está dentro de lo que llega, el servicio mandó la ventana más
        # atrás: se devuelve lo nuevo, que trae más.
        for i in range(len(nl) - len(vl) + 1):
            if nl[i:i + len(vl)] == vl:
                return sangria + " ".join(n)

        # Retractación: lo nuevo es prefijo de lo viejo, no aporta nada.
        if len(n) < len(v) and vl[:len(n)] == nl:
            return viejo

        for k in range(min(len(v), len(n)), 0, -1):
            cola, cabeza = vl[-k:], nl[:k]
            if cola[:-1] != cabeza[:-1]:
                continue
            # La ultima del solape puede venir a medio escribir.
            if cabeza[-1] == cola[-1] or cabeza[-1].startswith(cola[-1]):
                return sangria + " ".join(v[:-k] + n)

        # Sin solape. Si empieza igual, es una reescritura de la frase entera.
        if nl[0] == vl[0]:
            return sangria + " ".join(n)

        # Con `mismo_trozo`, `nuevo` reemplaza a `viejo` y se conserva el más largo: pegar
        # duplicaría la frase. Si no, se pegan.
        if mismo_trozo:
            return viejo if len(v) >= len(n) else sangria + " ".join(n)

        return sangria + " ".join(v + n)

    def _juntar(self) -> str:
        """Une los trozos en orden. Hay que tener el lock tomado.

        Si un trozo no empieza por espacio es continuación de la palabra anterior y se pega tal
        cual.
        """
        trozos = [t for _, (t, _f) in sorted(self._segmentos.items())]
        if not trozos:
            return ""
        entero = trozos[0]
        for t in trozos[1:]:
            if not t:
                continue
            if t[:1].isspace() or not entero[-1:].strip():
                entero = self.fundir(entero, t)
            else:
                entero += t
        return " ".join(entero.split())

    def texto(self) -> str:
        """La frase de esta intervención, tal como va hasta ahora."""
        with self._lock:
            return self._juntar()

    def hubo_palabras(self) -> bool:
        with self._lock:
            return self.palabras > 0

    def reiniciar(self):
        """Empieza una intervención nueva sin cerrar la conexión, que dura toda la sesión.

        Marca hasta dónde se entregó: los índices del servicio siguen creciendo y sin ella la
        frase arrastraría la anterior.
        """
        with self._lock:
            if self._segmentos:
                self._desde = max(self._segmentos) + 1
            self._segmentos.clear()
            self.frase_cerrada = False
            self.ultima_palabra = 0.0
            self.palabras = 0
            self._hay_novedad = False

    def toca_contestar(self, desde_cuando: float) -> bool:
        """Dice si toca contestar. `desde_cuando` es cuándo empezó a hablar.

        El silencio se cuenta desde la última palabra, no desde el último ruido: un portazo no
        cierra la frase.
        """
        if not self.palabras:
            return False
        ahora = time.monotonic()
        callado = (ahora - self.ultima_palabra) * 1000
        # El tope sale de `espera_segun_lo_dicho`, la misma escalera que usa listen.py.
        tope = espera_segun_lo_dicho(self.texto(), self.frase_cerrada)
        return (callado >= tope
                or (ahora - desde_cuando) * 1000 >= MS_MAXIMO_ESCUCHANDO)


# Funciones de uso directo.

def a_pcm(fuente) -> bytes:
    """Convierte la fuente a PCM de 16 bits, 16 kHz, mono.

    Acepta una ruta en cualquier formato que lea libsndfile, bytes ya en PCM o un array de numpy.
    """
    if isinstance(fuente, (bytes, bytearray)):
        return bytes(fuente)

    import numpy as np
    import soundfile as sf

    if isinstance(fuente, np.ndarray):
        datos, frec = fuente, FRECUENCIA
    else:
        datos, frec = sf.read(str(fuente), dtype="float32", always_2d=True)
    if getattr(datos, "ndim", 1) > 1:
        datos = datos.mean(axis=1)
    if frec != FRECUENCIA:
        try:
            from math import gcd
            from scipy.signal import resample_poly
            g = gcd(int(frec), FRECUENCIA)
            datos = resample_poly(datos, FRECUENCIA // g, int(frec) // g)
        except Exception:
            duracion = len(datos) / frec
            num_muestras = int(duracion * FRECUENCIA)
            t_antiguo = np.linspace(0, duracion, len(datos), endpoint=False)
            t_nuevo = np.linspace(0, duracion, num_muestras, endpoint=False)
            datos = np.interp(t_nuevo, t_antiguo, datos)
    return np.clip(datos * 32767, -32768, 32767).astype("<i2").tobytes()


# Velocidad de envío de un fichero, en veces el tiempo real (por defecto 4).
# No se manda de golpe: puede atragantar al reconocedor.
VECES_MAS_RAPIDO = float(os.getenv("ATLAS_VOZ_RAPIDEZ", "4"))


def a_texto(fuente, idioma: str = IDIOMA, espera: float = 8.0,
            tiempo_real: bool = False, modelo: str = MODELO) -> str:
    """Audio -> texto.

    Por defecto se envía más rápido que el tiempo real (`VECES_MAS_RAPIDO`). Con
    `tiempo_real=True` va al ritmo del audio, necesario con micrófono o llamada en vivo.
    """
    pcm = a_pcm(fuente)
    if len(pcm) < FRECUENCIA:          # menos de medio segundo: no hay palabra
        return ""

    # Al transcribir un fichero se muestra solo el resultado final (`SOLO_EL_RESULTADO`),
    # no las palabras según se forman.
    global SOLO_EL_RESULTADO
    callado_antes = SOLO_EL_RESULTADO
    SOLO_EL_RESULTADO = True

    oreja = Oido(idioma, modelo)
    if not oreja.abrir():
        logger.warning(f"no se pudo oír: {oreja.error}")
        return ""
    try:
        paso = MUESTRAS_POR_TANDA * 2
        pausa = (MS_POR_TANDA / 1000) / (1 if tiempo_real else max(1.0, VECES_MAS_RAPIDO))
        for i in range(0, len(pcm), paso):
            oreja.oir(pcm[i:i + paso])
            time.sleep(pausa)
        # El silencio final le indica al servicio que la frase terminó; sin él no cierra.
        callado = b"\x00\x00" * MUESTRAS_POR_TANDA
        limite = time.monotonic() + espera
        while time.monotonic() < limite:
            oreja.oir(callado)
            time.sleep(MS_POR_TANDA / 1000)
            if oreja.frase_cerrada and oreja.ultima_palabra:
                if (time.monotonic() - oreja.ultima_palabra) > 1.0:
                    break
        return oreja.texto()
    finally:
        oreja.cerrar()
        SOLO_EL_RESULTADO = callado_antes


def escuchar_del_microfono(indice: Optional[int] = None,
                           idioma: str = IDIOMA,
                           modelo: str = MODELO,
                           al_parcial=None,
                           al_detectar_voz=None,
                           parar=None) -> str:
    """Escucha una intervención completa por el micrófono y bloquea hasta que termine.

    `al_parcial(texto)` se llama según se forman las palabras.
    """
    try:
        import pyaudio
    except ImportError:
        logger.warning("falta pyaudio: pip install pyaudio")
        return ""

    pa = pyaudio.PyAudio()
    oreja = Oido(idioma, modelo)
    flujo = None
    try:
        if not oreja.abrir():
            logger.warning(f"no se pudo oír: {oreja.error}")
            return ""
        flujo = pa.open(format=pyaudio.paInt16, channels=1, rate=FRECUENCIA,
                        input=True, input_device_index=indice,
                        frames_per_buffer=MUESTRAS_POR_TANDA)
        empezo = 0.0
        aviso = False
        ultimo = ""
        while not (parar and parar()):
            pcm = flujo.read(MUESTRAS_POR_TANDA, exception_on_overflow=False)
            if oreja.oir(pcm):
                if not empezo:
                    empezo = time.monotonic()
                if not aviso and al_detectar_voz:
                    aviso = True
                    try:
                        al_detectar_voz()
                    except Exception:
                        pass
                texto = oreja.texto()
                if texto != ultimo:
                    ultimo = texto
                    if al_parcial:
                        try:
                            al_parcial(texto)
                        except Exception:
                            pass
            if empezo and oreja.toca_contestar(empezo):
                return oreja.texto()
        return oreja.texto()
    finally:
        try:
            if flujo:
                flujo.stop_stream()
                flujo.close()
        except Exception:
            pass
        oreja.cerrar()
        pa.terminate()


def microfonos() -> list:
    """Los micrófonos que ve el sistema: [(número, nombre), ...]."""
    try:
        import pyaudio
    except ImportError:
        return []
    pa = pyaudio.PyAudio()
    try:
        return [(i, pa.get_device_info_by_index(i).get("name", "?"))
                for i in range(pa.get_device_count())
                if pa.get_device_info_by_index(i).get("maxInputChannels", 0) > 0]
    finally:
        pa.terminate()


def _probar() -> int:
    """python core/oido.py <audio>   ·   python core/oido.py --micro"""
    import sys

    ok, motivo = disponible()
    if not ok:
        print(f"No se puede: {motivo}")
        return 1

    if "--dispositivos" in sys.argv:
        for n, nombre in microfonos():
            print(f"  {n:>2}  {nombre}")
        return 0

    if "--micro" in sys.argv:
        print(f"  {donde_se_oye()}")
        print(f"  Habla ({IDIOMA}). Se para sola cuando termines.\n")
        texto = escuchar_del_microfono(
            al_parcial=lambda t: print(f"\r  ... {t}", end="", flush=True))
        print(f"\n\n  -> {texto or '(no se entendió nada)'}")
        return 0

    if len(sys.argv) < 2:
        print("Uso: python core/oido.py <audio>  |  --micro  |  --dispositivos")
        return 1

    print(f"  {donde_se_oye()}")
    print()
    t0 = time.perf_counter()
    texto = a_texto(sys.argv[1])
    print(f"  {time.perf_counter() - t0:.1f}s")
    print(f"\n  {texto or '(no se entendió nada)'}")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_probar())
