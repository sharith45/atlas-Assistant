"""Voz de Atlas: sintetiza en voz alta el texto del streaming, frase a frase (Edge TTS).

`detener()` corta la reproducción y descarta la cola.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import threading
import time
from typing import Optional

# Fichero ligero: no carga WhatsApp.
from modulos.whatsapp.configuracion import VOZ_DE_FABRICA, cuenta_en_pesos

logger = logging.getLogger("AtlasVoz")

try:
    import edge_tts
    HAY_EDGE = True
except ImportError:
    HAY_EDGE = False

try:
    # Silencia el saludo de pygame por stdout: PYGAME_HIDE_SUPPORT_PROMPT debe fijarse antes del
    # import, que es cuando se imprime.
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame
    HAY_PYGAME = True
except ImportError:
    HAY_PYGAME = False


# Voz, velocidad y tono salen del entorno; el selector de la interfaz escribe esas variables.
VOZ_POR_DEFECTO = os.getenv("ATLAS_VOZ_NOMBRE") or VOZ_DE_FABRICA

# Velocidad de habla por defecto: +12%, que da un ritmo normal sin cambiar el timbre.
VELOCIDAD = os.getenv("ATLAS_VOZ_VELOCIDAD") or "+12%"

# Tono de la voz. Lo que suena robótico suele ser una entonación plana, no el timbre.
TONO = os.getenv("ATLAS_VOZ_TONO") or "+0Hz"


def voz_encendida() -> bool:
    """Indica si Atlas habla en voz alta (Ajustes -> Voz).
    Se lee en cada uso: así el cambio del panel se aplica en caliente.
    """
    return (os.getenv("ATLAS_VOZ_ENCENDIDA") or "1").strip().lower() \
        not in ("0", "no", "false", "off")

# Estado de la última síntesis. Lo escriben `VozAtlas._sintetizar` y
# `VozParaLlamada._mp3`; lo lee el supervisor (`core/servicios.py`).

# Un fallo suelto de Edge es un hipo: caída es volver a fallar al menos este
# tiempo después del primero. Un 403 lo es desde el primero.
SEGUNDOS_DE_HIPO = 60.0

# Último fallo, o None: {"desde", "ultimo", "rechazada", "motivo"}.
# Guarda el motivo y no la excepción: su traza arrastra el audio a medias.
_FALLO_DE_LA_VOZ: Optional[dict] = None

#: ¿Ha salido alguna en este arranque?
_LA_VOZ_HA_SALIDO = False


def la_rechazan(error) -> bool:
    """Indica si Microsoft rechazó la conexión con un 403 (`status` de aiohttp),
    ya agotados los reintentos. No es un hipo.
    """
    return getattr(error, "status", None) == 403


def explicar_fallo(error) -> str:
    """Explica en palabras por qué falló una síntesis, sin volcar la dirección."""
    if not HAY_EDGE:
        return "falta edge-tts, la librería de la voz"
    if la_rechazan(error):
        version = getattr(globals().get("edge_tts"), "__version__", "") or "desconocida"
        return (f"Microsoft rechaza la conexión de la voz (403, con edge-tts {version}): no es un corte, "
                f"es que ya no acepta la firma que manda esa versión, o no deja conectar desde esta máquina")
    return f"{type(error).__name__}: {error}"[:200]


def anotar_sintesis(error=None) -> None:
    """Registra cómo acabó una síntesis: `None` si salió, o su error.
    No lanza ni toca el disco.
    """
    global _FALLO_DE_LA_VOZ, _LA_VOZ_HA_SALIDO
    if error is None:
        _FALLO_DE_LA_VOZ, _LA_VOZ_HA_SALIDO = None, True
        return
    anterior, ahora = _FALLO_DE_LA_VOZ, time.time()
    _FALLO_DE_LA_VOZ = {"desde": anterior["desde"] if anterior else ahora, "ultimo": ahora,
                        "rechazada": la_rechazan(error), "motivo": explicar_fallo(error)}


def voz_por_comprobar() -> bool:
    """Hay un fallo sin aclarar: un 403 o uno de hace más de un minuto.
    El supervisor lo prueba: si sale, se borra; si falla, es una caída.
    """
    fallo = _FALLO_DE_LA_VOZ
    return fallo is not None and (fallo["rechazada"] or time.time() - fallo["desde"] >= SEGUNDOS_DE_HIPO)


def voz_caida() -> Optional[dict]:
    """Devuelve el fallo que cuenta como caída (ver `_FALLO_DE_LA_VOZ`), o None.

    Un solo fallo es un hipo: hace falta volver a fallar al menos
    SEGUNDOS_DE_HIPO después del primero.
    """
    fallo = _FALLO_DE_LA_VOZ
    if fallo is None or not (fallo["rechazada"] or fallo["ultimo"] - fallo["desde"] >= SEGUNDOS_DE_HIPO):
        return None
    return fallo


def la_voz_ha_salido() -> bool:
    """True si la última síntesis de este arranque salió (no solo «no se sabe»)."""
    return _LA_VOZ_HA_SALIDO and _FALLO_DE_LA_VOZ is None


# Tope de espera a Edge TTS: un trozo colgado bloquearía `cerrar_turno`.
# edge_tts tiene sus defaults propios (10 s conectar, 60 s recibir).
SEGUNDOS_MAXIMOS_SINTESIS = float(os.getenv("ATLAS_VOZ_TOPE") or "8")

# Ms de espera antes de abrir otra conexión en paralelo; con 0 se reintenta en serie.
# Casi todo ese tiempo es abrir la conexión, no sintetizar.
MS_ANTES_DE_DUPLICAR = int(os.getenv("ATLAS_VOZ_COBERTURA_MS") or "1200")

# Cuántas conexiones se abren por trozo, contando la de cobertura.
MAX_INTENTOS = 2

# Edge TTS deja silencio al principio y al final de cada trozo.
# Recortarlo evita las pausas largas entre frases.

# Trama mp3 de Edge TTS: `BYTES_POR_TRAMA` bytes para `MS_POR_TRAMA` ms.
# Si el formato cambia, `_sin_aire_muerto` devuelve el audio sin tocar.
BYTES_POR_TRAMA = 288
MS_POR_TRAMA = 48.0

# Margen que se deja a cada lado al recortar.
# Cortar a ras se come el final de la última palabra.
MS_DE_PROPINA = 80.0

#: A 0 se apaga y se reproduce el mp3 tal como llega.
RECORTAR_AIRE = (os.getenv("ATLAS_VOZ_RECORTAR") or "1").strip() not in ("0", "no")

# Tareas canceladas que aún cierran su WebSocket. Sin referencia, el recolector
# puede llevárselas y la conexión queda abierta.
_MURIENDO: set = set()


def _dejar_morir(tarea) -> None:
    """Cancela una tarea y la mantiene referenciada en `_MURIENDO` hasta que termine."""
    tarea.cancel()
    _MURIENDO.add(tarea)
    # `discard` y no `remove`: el callback puede llegar dos veces sin romper nada.
    tarea.add_done_callback(_MURIENDO.discard)

# El primer trozo va corto para que la voz arranque pronto; los siguientes
# pueden ser más largos, porque se sintetizan mientras suena el anterior.
LARGO_PRIMER_TROZO = 45
# El tamaño lo elige `_tope_adaptativo` según el audio que queda por sonar: corto si queda poco,
# largo si sobra, para cortar donde suene natural.
LARGO_TROZO_CORTO = 70       # ~12 palabras
LARGO_TROZO = 150            # ~25 palabras
LARGO_TROZO_HOLGADO = 240    # ~40 palabras

# Caracteres de texto que equivalen a un segundo de voz. Sirve para estimar el
# audio pendiente sin decodificar el mp3.
CARACTERES_POR_SEGUNDO = 15.0
# Mínimo de caracteres del primer trozo: un trozo más corto gasta una petición entera en poco
# audio.
MIN_PRIMER_TROZO = 14
# Síntesis pedidas a la vez a Edge TTS. Con 1 hay huecos de silencio entre trozos.
# Ver `_bucle_sintetizador`.
SINTESIS_EN_VUELO = int(os.getenv("ATLAS_VOZ_A_LA_VEZ") or "3")

# Dónde se puede cortar una frase para sintetizarla: tras puntuación
# (incluida la coma), seguida de espacio o del final del texto.
_FIN_DE_FRASE = re.compile(r"[.!?…:;,]['\"»)\]]?(\s|$)")


_PALABRAS = re.compile(r"[a-záéíóúüñ0-9]+")


# Solo se cambia lo que tiene una única lectura; abreviaturas, horas y siglas
# las decide el modelo.

# Pictogramas, banderas, símbolos técnicos y los caracteres invisibles que los unen.
# La voz los lee con su nombre, así que se quitan.
_EMOJIS = re.compile("[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF"
                     "\uFE0F\u200D\u20E3]")

# Cifra con puntos de miles («50.000», «1.250.000») y decimales opcionales por coma. No empieza por
# cero ni va seguida de cifra.
_CIFRA = r"(?P<cifra>[1-9]\d{0,2}(?:\.\d{3})+(?:,\d{1,2})?)(?!\d|[.,]\d)"

# Escala opcional tras la cifra (mil, millones, billones).
# No se toca si va pegada una letra o una abreviatura, como «$2.500M».
_ESCALA = r"(?![^\W\d_])(?P<escala>(?:[ \t]+mil)?[ \t]+(?:millones|billones)\b)?(?![ \t]+(?:mil|MM?|K)\b)"

# Moneda escrita tras la cifra (pesos, dólares, euros, USD); si la hay, sobra el «$». Entre
# paréntesis solo cuenta sin cifra propia.
_MONEDA = (r"[ \t]+(?:\((?!\w+:?[ \t]*\$?[ \t]?\d))?(?:de[ \t]+)?"
           r"(?i:pesos|d[óo]lares|euros|USD?(?!\$))\b")

# «COP» se toma como moneda solo junto a una cifra con miles.
# «COP16» y «COP 30» son otra cosa.
_COP_DELANTE = re.compile(r"\bCOP[ \t]?\$?[ \t]?" + _CIFRA + _ESCALA + "(?P<moneda>" + _MONEDA + ")?")
_COP_DETRAS = re.compile(r"(?<![A-Za-z$])(?:\$[ \t]?)?" + _CIFRA + r"[ \t]*COP\b(?P<moneda>" + _MONEDA + ")?")

# «$» con miles se lee en pesos solo si `cuenta_en_pesos` lo permite; no aplica a «US$», «USD $» ni
# «R$». Con moneda detrás se quita el signo.
_PESOS = re.compile(r"(?P<otra>\bUSD?[ \t]+)?(?<![A-Za-z$])\$[ \t]?" + _CIFRA + _ESCALA
                    + "(?P<moneda>" + _MONEDA + ")?")

# Rango de precios: la moneda va tras el segundo («entre $79.009 y $79.028 dólares»).
# Con «y» u «o», el segundo lleva «$»; si no, no es un rango.
_RANGO = re.compile(r"[ \t]*(?:(?:[-–—/]|(?:a|hasta)\b)[ \t]*\$?|[yo][ \t]+\$)[ \t]?"
                    + _CIFRA.replace("?P<cifra>", "?P<segunda>") + r"(?:[ \t]+(?:mil|millones|billones)\b)*" + _MONEDA)

# Se dice la almohadilla ante un número para no juntar cifras («Calle 23 # 45»).
# No en «C# 8», colores («#1B365D») ni formatos («#,##0»).
_TITULO = re.compile(r"^[ \t]*#{1,6}[ \t]+", re.MULTILINE)
_NUMERAL = re.compile(r"(?i:\bn[úu]mero[ \t]+)?(?<![^\W\d_])(?<!#)#[ \t]*(?=\d+\b)(?!\d{6}\b)")


def _en_pesos(m) -> str:
    cifra, escala = m.group("cifra"), m.groupdict().get("escala") or ""
    if m.group("moneda"):
        return cifra + escala + m.group("moneda")
    # Los millones justos llevan «de» («un millón de pesos»).
    justos = escala or ("," not in cifra and cifra.replace(".", "").endswith("000000"))
    return cifra + escala + (" de pesos" if justos else " pesos")


def _valor(cifra: str) -> float:
    return float(cifra.replace(".", "").replace(",", "."))


def _sin_el_signo(m) -> str:
    if m.group("otra"):
        return m.group(0)
    rango = None if m.group("moneda") else _RANGO.match(m.string, m.end())
    # Un mismo precio en dos monedas no es un rango: «$4.200.000 o $1.050 dólares»
    # son miles de pesos por dólar.
    if rango and _valor(m.group("cifra")) < 100 * _valor(rango.group("segunda")):
        return m.group("cifra") + (m.group("escala") or "")
    return _en_pesos(m)


def como_se_dice(texto: str) -> str:
    """Devuelve el texto con lo que la voz lee mal ya escrito como se dice."""
    # Los espacios duros (U+00A0, U+202F) se normalizan antes de las reglas; si no, con uno
    # entre la cifra y la moneda, «3.013,97 COP» no se reconoce.
    t = _EMOJIS.sub("", re.sub("[  ]", " ", texto or ""))
    t = _COP_DELANTE.sub(_en_pesos, t)
    t = _COP_DETRAS.sub(_en_pesos, t)
    if "$" in t and cuenta_en_pesos():
        t = _PESOS.sub(_sin_el_signo, t)
    return _NUMERAL.sub(" número ", _TITULO.sub("", t))


def limpiar_para_voz(texto: str) -> str:
    """Quita el marcado de pantalla del modelo (asteriscos, almohadillas, URLs);
    los enlaces quedan con su texto visible.
    """
    if not texto:
        return ""
    t = re.sub(r"```.*?```", " ", texto, flags=re.DOTALL)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    # Quita las URLs sin su puntuación final: un `\S+` se tragaría el punto.
    # No se quita el espacio de delante: el salto se vuelve punto.
    t = re.sub(r"\b(?:(?:file|https?)://|www\.)\S*[^\s.,;:!?)\]]", "", t)
    t = re.sub(r"[*_`]+", " ", t)  # Sin los asteriscos, «**$1.200**» es un solo precio.
    t = como_se_dice(t)  # Después de las URLs y antes de quitar la almohadilla.
    t = re.sub(r"[#>|]+", " ", t)
    # Un salto de párrafo al principio se quita sin ponerlo como punto.
    # El trozo anterior puede haber cerrado ya la frase; un punto la duplicaría.
    t = re.sub(r"^\s*\n+\s*", " ", t)
    t = re.sub(r"\s*\n+\s*", ". ", t)
    t = re.sub(r"\.{2,}", ".", t)
    t = re.sub(r"[ \t]+", " ", t)
    # Cierra los huecos que deja la marcación antes de la puntuación («informe , la hoja»):
    # el sintetizador los leería como pausa.
    t = re.sub(r"\s+([,.;:!?…])", r"\1", t)
    return t.strip()


class VozAtlas:
    """Locutor de ATLAS. Se instancia una vez y vive toda la sesión."""

    def __init__(self, voz: str = VOZ_POR_DEFECTO, dispositivo: Optional[str] = None, gui=None):
        self.voz = voz
        # Velocidad y tono son atributos de instancia, no constantes de módulo, para poder
        # cambiarlos en vivo con `aplicar_ajustes()`.
        self.velocidad = VELOCIDAD
        self.tono = TONO
        self.dispositivo = dispositivo
        self.gui = gui
        # `_hay_audio` es edge-tts disponible; `activa`, además, que no esté apagada en Ajustes.
        # Así reactivar la voz no pone `activa` a True sin audio.
        self._hay_audio = HAY_EDGE
        self.activa = self._hay_audio and voz_encendida()
        # Las interrupciones se cuentan, no se interpretan: el código registra el hecho y Atlas
        # decide en su turno siguiente qué decir.
        self.interrumpida_en_turno = False
        self.interrupciones_seguidas = 0
        self._audio_pendiente = 0.0
        self._mezclador_listo = False
        self._cola: Optional[asyncio.Queue] = None
        # Empieza en None: `ocupada` lo lee, y no debe fallar antes del primer turno.
        self._sintetizador: Optional[asyncio.Task] = None
        self._reproductor: Optional[asyncio.Task] = None
        self._pendiente = ""             # texto recibido que aún no forma frase
        self._dicho_reciente = ""        # todo lo del turno, para reconocer su propio eco
        self._primero = True
        self._t0 = 0.0
        self._detenido = threading.Event()
        self._on_empieza_a_sonar = None  # ver iniciar_turno()

    # Mezclador
    def _abrir_mezclador(self) -> bool:
        """Abre el mezclador una vez por sesión; reabrirlo en cada frase come el arranque del audio.
        """
        if not HAY_PYGAME:
            return False
        # Con SDL en el driver `dummy` (ver `preparacion.callar_audio_si_no_hay_tarjeta`) el
        # mezclador abre, pero nadie lo oye: la voz debe ir al navegador.
        if os.environ.get("SDL_AUDIODRIVER") == "dummy":
            return False
        if self._mezclador_listo:
            return True
        try:
            if pygame.mixer.get_init():
                pygame.mixer.quit()
            if self.dispositivo:
                pygame.mixer.init(devicename=self.dispositivo)
            else:
                pygame.mixer.init()
            self._mezclador_listo = True
        except Exception as e:
            # Sin audio propio no es un fallo: la voz sale por el panel.
            logger.debug(f"Sin audio en esta máquina ({e}); la voz va al navegador.")
        return self._mezclador_listo

    def cerrar(self) -> None:
        self.detener()
        if self._mezclador_listo:
            try:
                pygame.mixer.quit()
            except Exception:
                pass
            self._mezclador_listo = False

    # Eco
    def parece_eco(self, texto: str) -> bool:
        """Indica si lo oído es la propia voz de Atlas volviendo por el micrófono.

        Chrome cancela su eco, pero no el de pygame. Se compara por palabras: repetir
        una palabra es normal; repetir casi toda la frase, no.
        """
        oido = _PALABRAS.findall((texto or "").lower())
        if len(oido) < 4:
            return False        # muy corto para juzgarlo: pasa
        mias = set(_PALABRAS.findall(limpiar_para_voz(self._dicho_reciente).lower()))
        if not mias:
            return False
        return sum(1 for p in oido if p in mias) / len(oido) >= 0.8

    def descartar_interrupcion(self) -> None:
        """Deshace el registro de la última interrupción, cuando resultó ser eco propio."""
        self.interrumpida_en_turno = False
        self.interrupciones_seguidas = max(0, self.interrupciones_seguidas - 1)

    # Interrupción
    def detener(self) -> None:
        """Corta lo que se dice y descarta la cola.

        La detección de que el usuario habló encima vive fuera de esta clase.
        """
        if self.hablando and not self._detenido.is_set():
            # Solo cuenta como interrupción si la voz estaba sonando.
            # Llamar a detener() en silencio no interrumpe a nadie.
            self.interrumpida_en_turno = True
            self.interrupciones_seguidas += 1
        self._detenido.set()
        self._señal_estado("idle")
        # Lo que ya se envió al navegador suena en su propia cola, así que también se le pide
        # callar.
        try:
            from core.web_server import broadcast_js
            broadcast_js("window.detenerAudioWeb && window.detenerAudioWeb();")
        except Exception:
            pass
        if self._mezclador_listo:
            try:
                pygame.mixer.music.stop()
            except Exception:
                pass
        # Vacía las dos colas: el texto pendiente de sintetizar y el audio ya listo.
        # Si quedara audio, seguiría sonando tras el silencio.
        for cola in (getattr(self, "_cola_audio", None), self._cola):
            if cola is None:
                continue
            while not cola.empty():
                try:
                    cola.get_nowait()
                except Exception:
                    break
        if self._cola is not None:
            # Tras vaciar, reponer el None de fin de turno en ambas colas: sin él, el
            # reproductor espera en `cola.get()` y el turno nunca termina.
            try:
                self._cola.put_nowait(None)
                if getattr(self, "_cola_audio", None) is not None:
                    self._cola_audio.put_nowait(None)
            except Exception:
                pass

    def _señal_estado(self, estado: str) -> None:
        """Anima el orbe: 'speaking' mientras suena la voz, 'idle' al callar.
        El bucle conversacional pone 'thinking' mientras el modelo redacta.
        """
        if not self.gui:
            return
        try:
            self.gui.set_state_signal.emit(estado)
        except Exception:
            pass

    def nota_de_interrupcion(self) -> str:
        """Devuelve el hecho de la interrupción para el turno siguiente, con las veces seguidas.

        No sugiere qué responder: el modelo decide. Un texto fijo daría siempre la misma
        respuesta.
        """
        if not self.interrupciones_seguidas:
            return ""
        veces = self.interrupciones_seguidas
        if veces == 1:
            return "[El usuario te interrumpió mientras hablabas.]"
        return f"[El usuario te interrumpió mientras hablabas. Van {veces} veces seguidas.]"

    @property
    def hablando(self) -> bool:
        if not self._mezclador_listo:
            return False
        try:
            return bool(pygame.mixer.music.get_busy())
        except Exception:
            return False

    @property
    def ocupada(self) -> bool:
        """Indica si hay un turno de voz en marcha, también el audio que aún no suena.

        `hablando` no sirve: pregunta a pygame y es False durante toda la síntesis.
        """
        return (self._sintetizador is not None
                or self._reproductor is not None
                or self.hablando)

    def por_terminar(self, margen: float = 2.0) -> bool:
        """Indica si quedan menos de `margen` segundos de voz por sonar.

        Sirve para abrir el micrófono antes de que acabe la voz. El eco lo filtra `parece_eco`.
        """
        if not self.hablando:
            return False
        return self._queda_por_sonar() <= margen

    def _queda_por_sonar(self) -> float:
        """Segundos de voz que faltan por sonar.

        `_audio_pendiente` solo baja al terminar un trozo; el trozo en curso se resta con
        `get_pos()`.
        """
        sonado = 0.0
        # Se usa getattr porque algunos dobles de prueba no montan el mezclador.
        # Sin mezclador no hay progreso que descontar.
        if getattr(self, "_mezclador_listo", False):
            try:
                pos = pygame.mixer.music.get_pos()
                # `get_pos()` devuelve -1 si no hay nada cargado y se reinicia con cada
                # `play()`, así que mide solo el trozo actual.
                if pos > 0:
                    sonado = pos / 1000.0
            except Exception:
                pass
        return max(0.0, self._audio_pendiente - sonado)

    # Ciclo de un turno
    async def iniciar_turno(self, on_empieza_a_sonar=None) -> None:
        """Prepara la voz para una respuesta nueva.

        `on_empieza_a_sonar`, si se da, es una función async que recibe el texto de cada trozo al
        empezar a sonar.
        """
        if not self.activa or not HAY_EDGE:
            return
        self.detener()
        # Para los bucles de un turno que no se cerró. Cancelar solo pide parar: cada bucle
        # usa las colas con las que nació (ver `_bucle_sintetizador`).
        for vieja in (self._sintetizador, self._reproductor):
            if vieja is not None and not vieja.done():
                _dejar_morir(vieja)
        self._detenido.clear()
        self.interrumpida_en_turno = False
        self._pendiente = ""
        self._dicho_reciente = ""
        self._primero = True
        self._algo_encolado = False  # Si este turno ya encoló algún trozo (ver `asegurar_dicho`).
        self._audio_pendiente = 0.0   # segundos de voz encolados sin sonar todavía
        self._ya_sono = False  # Se reinicia en cada turno.
        self._t0 = time.time()
        self._cola = asyncio.Queue()
        self._cola_audio = asyncio.Queue()
        self._on_empieza_a_sonar = on_empieza_a_sonar
        self._abrir_mezclador()
        self._sintetizador = asyncio.create_task(self._bucle_sintetizador())
        self._reproductor = asyncio.create_task(self._bucle_reproductor())

    async def alimentar(self, fragmento: str) -> None:
        """Recibe un fragmento del streaming y manda a sintetizar cada frase en cuanto se cierra.

        No espera al final del párrafo: el audio arranca mientras el modelo sigue escribiendo.
        """
        # Quien llama (core/api_client.py) traga cualquier excepción del callback,
        # por eso cada descarte deja su motivo en `_motivo_mudez`.
        if not self.activa or not self._cola or self._detenido.is_set():
            self._motivo_mudez = (
                "voz desactivada" if not self.activa
                else "sin turno abierto (falta iniciar_turno)" if not self._cola
                else "turno interrumpido"
            )
            logger.warning(f"Voz: fragmento descartado — {self._motivo_mudez}")
            return
        self._pendiente += fragmento
        self._dicho_reciente += fragmento
        tope = LARGO_PRIMER_TROZO if self._primero else self._tope_adaptativo()

        while True:
            corte = self._buscar_corte(self._pendiente, tope, self._primero)
            if corte <= 0:
                break
            trozo, self._pendiente = self._pendiente[:corte], self._pendiente[corte:]
            limpio = limpiar_para_voz(trozo)
            if limpio:
                self._primero = False
                self._algo_encolado = True
                self._audio_pendiente += len(limpio) / CARACTERES_POR_SEGUNDO
                tope = self._tope_adaptativo()
                await self._cola.put(limpio)

    def _tope_adaptativo(self) -> int:
        """Cuánto texto juntar antes de mandar el trozo siguiente; depende del audio que queda por
        sonar.

        Si queda poco, se corta pronto. El colchón debe cubrir el tiempo de síntesis de un trozo.
        """
        queda = self._audio_pendiente
        if queda < 4.0:
            return LARGO_TROZO_CORTO
        if queda < 9.0:
            return LARGO_TROZO
        return LARGO_TROZO_HOLGADO

    async def asegurar_dicho(self, texto_final: str) -> None:
        """Si el turno no encoló nada, dice el texto final completo.

        Si el extractor no encuentra el campo "response", la voz se quedaría muda sin error.
        """
        # Deja en el log el motivo de cada salida. Es el último punto donde se puede
        # recuperar la voz de un turno.
        if not self.activa or not self._cola or self._detenido.is_set():
            logger.info(
                "Voz: no se aplica la red de seguridad "
                f"(activa={self.activa}, turno_abierto={self._cola is not None}, "
                f"interrumpida={self._detenido.is_set()})"
            )
            return
        # Si queda texto pendiente, `cerrar_turno` lo dirá: no aplicar la red en ese
        # caso evita decir la respuesta dos veces.
        if self._algo_encolado or self._pendiente.strip():
            return
        if not (texto_final or "").strip():
            logger.warning(
                "Voz: el turno terminó sin decir nada y sin texto final que decir. "
                "La respuesta no llegó al sistema de voz."
            )
            return
        limpio = limpiar_para_voz(texto_final)
        if not limpio:
            return
        logger.info("Voz: el streaming no entregó nada; se dice la respuesta final completa.")
        self._algo_encolado = True
        self._audio_pendiente += len(limpio) / CARACTERES_POR_SEGUNDO
        await self._cola.put(limpio)

    @staticmethod
    def _buscar_corte(texto: str, tope: int, primero: bool = False,
                      minimo_primero: Optional[int] = None) -> int:
        """Dónde cortar el texto pendiente, o 0 si conviene esperar.

        Corta por puntuación, no por caracteres: partir una frase a la mitad se nota.
        El primer trozo usa `minimo_primero` (por defecto `MIN_PRIMER_TROZO`).
        """
        if minimo_primero is None:
            minimo_primero = MIN_PRIMER_TROZO
        if primero:
            # Filtra por `m.end()`, no por el inicio del match: el inicio pierde el punto de una
            # frase corta.
            m = next((c for c in _FIN_DE_FRASE.finditer(texto) if c.end() >= minimo_primero), None)
            if m and m.end() <= tope * 2:
                return m.end()
            # Sin punto cerca: se espera a tener el tope completo y ahí se
            # aplica la regla general.
            if len(texto) < tope:
                return 0

        if len(texto) < tope:
            return 0

        # Trozos de tamaño parejo dan tiempos de síntesis predecibles.
        antes = None
        for m in _FIN_DE_FRASE.finditer(texto, 0, min(len(texto), tope)):
            if m.end() >= tope * 0.55:
                antes = m.end()
        despues = None
        m = _FIN_DE_FRASE.search(texto, tope - 1)
        if m and m.end() <= tope * 1.35:
            despues = m.end()

        candidatos = [c for c in (antes, despues) if c]
        if candidatos:
            return min(candidatos, key=lambda c: abs(c - tope))

        # Corte en coma: pausa natural que no parte una idea.
        coma = texto.rfind(", ", int(tope * 0.6), int(tope * 1.3))
        if coma > 0:
            return coma + 2

        # Si el texto no supera bastante el tope, espera al fragmento siguiente por si trae el
        # punto.
        if len(texto) > tope * 1.6:
            hueco = texto.rfind(" ", tope)
            if hueco > 0:
                return hueco + 1
        return 0

    async def cerrar_turno(self) -> None:
        """Dice lo que quedó suelto y espera a que termine de sonar."""
        if not self.activa or not self._cola:
            return
        if not self._detenido.is_set():
            resto = limpiar_para_voz(self._pendiente)
            self._pendiente = ""
            if resto:
                # Suma al depósito de audio pendiente: `por_terminar()` lo usa para reabrir el
                # micrófono, y el reproductor lo resta al sonar cada trozo.
                self._audio_pendiente += len(resto) / CARACTERES_POR_SEGUNDO
                await self._cola.put(resto)
        # El None recorre la cadena: el sintetizador lo recibe y pasa otro al reproductor.
        # Sin él, una de las dos etapas esperaría un trozo que nunca llega.
        await self._cola.put(None)
        # Espera solo a sus propios bucles: otro turno puede reasignar los atributos.
        # Por eso se capturan en variables locales antes de esperar.
        sintetizador, reproductor = self._sintetizador, self._reproductor
        for tarea in (sintetizador, reproductor):
            if tarea:
                try:
                    await tarea
                except asyncio.CancelledError:
                    pass
        if self._sintetizador is sintetizador:
            self._sintetizador = None
        if self._reproductor is reproductor:
            self._reproductor = None
        self._señal_estado("idle")
        if not self.interrumpida_en_turno:
            self.interrupciones_seguidas = 0

    # Interno
    async def calentar(self) -> float:
        """Paga el saludo TLS con Microsoft antes de hablar; devuelve cuánto costó.

        Nunca lanza: si el servicio no está, el fallo se verá al hablar y hay reintento.
        """
        if not HAY_EDGE:
            return 0.0
        t0 = time.time()
        try:
            # Consumir el stream entero, sin `break`: salir a medias deja la conexión abierta.
            # `aclosing` no basta: la sesión vive en `Communicate.__stream`.
            async for _ in edge_tts.Communicate("Hola", self.voz).stream():
                pass
        except Exception as e:
            logger.debug(f"Voz: no se pudo calentar Edge TTS: {e}")
        return time.time() - t0

    async def _una_pasada(self, texto: str) -> bytes:
        """Una sola conexión con Edge TTS. Devuelve b"" si la cortaron."""
        audio = bytearray()
        flujo = edge_tts.Communicate(
            texto, self.voz, rate=self.velocidad, pitch=self.tono).stream()
        try:
            async for evento in flujo:
                if self._detenido.is_set():
                    return b""
                if evento["type"] == "audio":
                    audio += evento["data"]
        finally:
            # Cierra el flujo al salir, para no dejar la conexión abierta. Si se consumió
            # entero o se canceló, no hace nada.
            cerrar = getattr(flujo, "aclose", None)
            if cerrar is not None:
                try:
                    await cerrar()
                except Exception:
                    pass
        return bytes(audio)

    async def _sintetizar(self, texto: str) -> bytes:
        """Sintetiza un trozo de texto a audio, con tope de tiempo.

        Si falla con `NoAudioReceived`, reintenta. Tras `MS_ANTES_DE_DUPLICAR` abre
        otra conexión sin cancelar la primera; gana la que antes responda.
        """
        limite = time.time() + SEGUNDOS_MAXIMOS_SINTESIS
        cobertura = MS_ANTES_DE_DUPLICAR / 1000.0
        ultimo_error = None

        en_vuelo = {asyncio.create_task(self._una_pasada(texto))}
        abiertas = 1
        try:
            while en_vuelo:
                restante = limite - time.time()
                if restante <= 0:
                    ultimo_error = ultimo_error or TimeoutError(
                        f"Edge TTS no contestó en {SEGUNDOS_MAXIMOS_SINTESIS:.0f}s")
                    break

                # Con una sola petición en vuelo, espera como mucho la cobertura: después ya no
                # compensa seguir esperando a esa conexión concreta.
                puede_duplicar = (cobertura > 0 and abiertas < MAX_INTENTOS
                                  and len(en_vuelo) == 1)
                espera = min(cobertura, restante) if puede_duplicar else restante

                hechas, en_vuelo = await asyncio.wait(
                    en_vuelo, timeout=espera, return_when=asyncio.FIRST_COMPLETED)

                for tarea in hechas:
                    try:
                        audio = tarea.result()
                    except asyncio.CancelledError:
                        audio = b""
                    except Exception as e:
                        ultimo_error = e
                        audio = b""
                    if audio:
                        anotar_sintesis()
                        return audio

                # Si se interrumpe, no se reintenta: `_una_pasada` devuelve b'' y eso no cuenta
                # como NoAudioReceived. Las pasadas en vuelo las cierra el `finally`.
                if self._detenido.is_set():
                    return b""

                if not hechas and puede_duplicar:
                    en_vuelo = set(en_vuelo)
                    en_vuelo.add(asyncio.create_task(self._una_pasada(texto)))
                    abiertas += 1
                elif hechas and not en_vuelo and abiertas < MAX_INTENTOS:
                    # Si todas las pasadas acaban sin audio (NoAudioReceived), se reintenta.
                    await asyncio.sleep(0.2)
                    en_vuelo = {asyncio.create_task(self._una_pasada(texto))}
                    abiertas += 1
        finally:
            # Las sobrantes se cierran con `_dejar_morir`, no con `cancel()`: sin referencia
            # guardada, el recolector puede llevarse una tarea a medio morir.
            for tarea in en_vuelo:
                _dejar_morir(tarea)

        ultimo_error = ultimo_error or RuntimeError("el servicio no devolvió audio")
        anotar_sintesis(ultimo_error)
        raise ultimo_error

    @staticmethod
    def _sin_aire_muerto(mp3: bytes) -> bytes:
        """Quita el silencio de los bordes del MP3 de Edge TTS.

        Si no puede decodificarlo o el recorte sale absurdo, devuelve el original.
        Recortar de menos deja una pausa; de más, se come una palabra.
        """
        if not RECORTAR_AIRE or not mp3 or len(mp3) < BYTES_POR_TRAMA * 4:
            return mp3
        try:
            import numpy as np
            import av
        except ImportError:
            return mp3

        try:
            cont = av.open(io.BytesIO(mp3))
            corriente = cont.streams.audio[0]
            # Solo se recorta con el formato conocido: con bitrate variable, el tamaño en bytes no
            # es proporcional al tiempo.
            if (corriente.codec_context.bit_rate != 48000
                    or corriente.codec_context.sample_rate != 24000):
                return mp3
            trozos = []
            for marco in cont.decode(audio=0):
                trozos.append(marco.to_ndarray().reshape(-1).astype(np.float32))
            if not trozos:
                return mp3
            x = np.concatenate(trozos)
            if np.abs(x).max() > 2:  # Datos en enteros
                x = x / 32768.0
        except Exception:
            return mp3

        sr = 24000
        v = sr // 100                        # ventanas de 10 ms
        n = (len(x) // v) * v
        if n < v * 4:
            return mp3
        ventanas = np.abs(x[:n]).reshape(-1, v).max(axis=1)
        pico = float(ventanas.max())
        if pico <= 0:
            return mp3
        # El 2 % del pico: por debajo de eso no hay voz, es el suelo del códec.
        fuertes = np.nonzero(ventanas > pico * 0.02)[0]
        if len(fuertes) == 0:
            return mp3

        ms_totales = len(x) / sr * 1000.0
        ms_inicio = max(0.0, fuertes[0] * 10.0 - MS_DE_PROPINA)
        ms_final = max(0.0, (len(ventanas) - 1 - fuertes[-1]) * 10.0 - MS_DE_PROPINA)

        primera = int(ms_inicio // MS_POR_TRAMA)
        ultima = int((ms_totales - ms_final) // MS_POR_TRAMA) + 1
        total_tramas = len(mp3) // BYTES_POR_TRAMA
        ultima = min(ultima, total_tramas)
        if ultima - primera < 1:
            return mp3

        recortado = mp3[primera * BYTES_POR_TRAMA:ultima * BYTES_POR_TRAMA]
        # Si el recorte deja menos de la cuarta parte, se devuelve el audio completo: mejor
        # silencio que cortar una palabra.
        if len(recortado) < len(mp3) // 4:
            return mp3
        return recortado

    def _reproducir(self, mp3: bytes) -> None:
        if not mp3 or self._detenido.is_set():
            return
        try:
            mp3 = self._sin_aire_muerto(mp3)
            # Suena en un solo sitio: aquí si hay altavoces propios, o en el navegador del panel.
            # En los dos a la vez sonaría dos veces y desfasado.
            if not self._mezclador_listo:
                from core.web_server import broadcast_audio
                broadcast_audio(mp3)
                return
            pygame.mixer.music.load(io.BytesIO(mp3))
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                if self._detenido.is_set():
                    pygame.mixer.music.stop()
                    return
                time.sleep(0.03)
        except Exception as e:
            logger.warning(f"Error reproduciendo un fragmento: {e}")

    async def _bucle_sintetizador(self) -> None:
        """Sintetiza por adelantado: mientras suena un trozo, el siguiente ya se prepara.

        Hasta SINTESIS_EN_VUELO peticiones en curso a la vez. El primer trozo es corto
        a propósito para arrancar la voz antes.
        """
        # Captura las colas al arrancar el turno: leer self._cola_audio más tarde podría dar las
        # del siguiente turno, y su None dejaría mudo a este.
        cola, cola_audio = self._cola, self._cola_audio
        en_vuelo: list[tuple[str, asyncio.Task]] = []  # (trozo, tarea de _sintetizar), en orden
        pedir_texto: Optional[asyncio.Task] = None
        agotada = False
        try:
            while not agotada or en_vuelo or pedir_texto is not None:
                if not agotada and pedir_texto is None and len(en_vuelo) < SINTESIS_EN_VUELO:
                    pedir_texto = asyncio.create_task(cola.get())

                espera = set()
                if pedir_texto is not None:
                    espera.add(pedir_texto)
                if en_vuelo:
                    espera.add(en_vuelo[0][1])
                done, _ = await asyncio.wait(espera, return_when=asyncio.FIRST_COMPLETED)

                if pedir_texto is not None and pedir_texto in done:
                    trozo = pedir_texto.result()
                    pedir_texto = None
                    if trozo is None:
                        agotada = True
                    else:
                        en_vuelo.append((trozo, asyncio.create_task(self._sintetizar(trozo))))

                # Se procesa siempre la cabeza de `en_vuelo`, aunque otra haya terminado antes:
                # `_cola_audio` debe recibir los trozos en el orden en que se hablan.
                if en_vuelo and en_vuelo[0][1] in done:
                    trozo, tarea = en_vuelo.pop(0)
                    if self._detenido.is_set():
                        # Aunque el trozo cortado no suene, su tarea se consulta: si falló, su
                        # excepción se recoge aquí.
                        if not tarea.cancelled():
                            tarea.exception()
                    else:
                        try:
                            mp3 = tarea.result()
                        except Exception as e:
                            # Un fallo de síntesis se registra como aviso: si no, la voz se
                            # quedaría muda sin explicación.
                            logger.warning(f"Voz: no se pudo sintetizar «{trozo[:40]}»: {explicar_fallo(e)}")
                        else:
                            if not mp3:
                                logger.warning(f"Voz: síntesis vacía para «{trozo[:40]}»")
                            else:
                                await cola_audio.put((mp3, len(trozo) / CARACTERES_POR_SEGUNDO, trozo))
        finally:
            # Al salir por excepción o cancelación, cancela las peticiones pendientes para no dejar
            # a Edge TTS trabajando en segundo plano.
            if pedir_texto is not None and not pedir_texto.done():
                pedir_texto.cancel()
            for _, tarea in en_vuelo:
                if not tarea.done():
                    tarea.cancel()
                elif not tarea.cancelled():
                    tarea.exception()
        await cola_audio.put(None)

    async def _bucle_reproductor(self) -> None:
        """Reproduce el audio ya preparado, uno detrás de otro sin huecos."""
        # Usa la cola con la que nació: leer self._cola_audio más tarde podría robarle trozos al
        # turno siguiente.
        cola_audio = self._cola_audio
        while True:
            item = await cola_audio.get()
            if item is None:
                return
            mp3, segundos, trozo = item
            if self._detenido.is_set():
                self._audio_pendiente = max(0.0, self._audio_pendiente - segundos)
                continue
            if self._primero_sonando():
                logger.info(f"Voz: primer audio a los {time.time() - self._t0:.2f}s")
            # La animación pasa a 'hablando' con el primer audio real, no al arrancar el turno:
            # mientras llega el audio, el orbe sigue pensando.
            self._señal_estado("speaking")
            if self._on_empieza_a_sonar:
                # El aviso va justo antes de reproducir: significa 'empieza a sonar ahora', no 'ya
                # sonó'.
                try:
                    await self._on_empieza_a_sonar(trozo)
                except Exception as e:
                    logger.warning(f"Voz: on_empieza_a_sonar falló para «{trozo[:40]}»: {e}")
            # Reproducir bloquea: va en to_thread para no frenar el bucle de eventos, que debe
            # seguir sintetizando.
            await asyncio.to_thread(self._reproducir, mp3)
            # Descuenta el trozo reproducido de _audio_pendiente, que el siguiente corte usa para
            # decidir si hay prisa.
            self._audio_pendiente = max(0.0, self._audio_pendiente - segundos)

    def aplicar_ajustes(self, voz: str = None, velocidad: str = None,
                       tono: str = None, encendida: bool = None) -> None:
        """Cambia la voz sin reiniciar Atlas. Cada campo es opcional.

        Lo ya sintetizado o en cola sale con la voz anterior: descartarlo cortaría la frase
        en curso. Lo que se pida después usa la nueva.
        """
        if voz:
            self.voz = voz
        if velocidad is not None:
            self.velocidad = velocidad or "+0%"
        if tono is not None:
            self.tono = tono or "+0Hz"
        if encendida is not None:
            # Solo se activa si hay audio disponible (_hay_audio): sin edge-tts fallaría en cada
            # turno en vez de callarse. Ver `_hay_audio`.
            self.activa = self._hay_audio and bool(encendida)
            if not self.activa:
                self.detener()

    def _primero_sonando(self) -> bool:
        if getattr(self, "_ya_sono", False):
            return False
        self._ya_sono = True
        return True


_CATALOGO: dict[str, list] = {}


def catalogo_de_voces(idioma: str = "es", bloquear: bool = True) -> list[dict]:
    """Devuelve el catálogo de voces del idioma, síncrono y cacheado.

    Con `bloquear=False` devuelve [] si aún no está listo, sin pedirlo por red.
    Devuelve [] también si falla; nunca lanza excepciones.
    """
    if idioma in _CATALOGO:
        return _CATALOGO[idioma]
    if not bloquear:
        return []
    try:
        from core.bucles import correr
        voces = correr(voces_disponibles(idioma))
    except Exception as e:
        logger.warning(f"No se pudo pedir el catálogo de voces: {e}")
        return []
    if voces:
        _CATALOGO[idioma] = voces
    return voces


async def voces_disponibles(idioma: str = "es") -> list[dict]:
    """El catálogo real de voces del idioma pedido, no una lista escrita a mano."""
    if not HAY_EDGE:
        return []
    try:
        todas = await edge_tts.list_voices()
    except Exception as e:
        logger.warning(f"No se pudo pedir el catálogo de voces: {e}")
        return []
    return sorted(
        (v for v in todas if v.get("Locale", "").startswith(f"{idioma}-")),
        key=lambda v: (v["Locale"], v["Gender"]),
    )
