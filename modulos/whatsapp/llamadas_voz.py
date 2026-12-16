# -*- coding: utf-8 -*-
"""Voz de Atlas para las llamadas (Edge TTS).

La salida es PCM 16 kHz mono de 16 bits, como pide el `offer`.
"""
from __future__ import annotations

import asyncio
from collections import deque
import io
import os
import re
import time
from typing import AsyncIterator, Optional

from modulos.whatsapp import depuracion
# Sale de `configuracion.voz_de_ahora`, que también lee el prompt: la voz que Atlas cree tener es
# la que suena.
from modulos.whatsapp.configuracion import voz_de_ahora
# Imports arriba: uno dentro de una función lo pagaría la primera llamada. Los cortes de frase se
# deciden en `VozAtlas` (`core/voice.py`).
from core.voice import VozAtlas, _dejar_morir, anotar_sintesis, como_se_dice, explicar_fallo

try:
    import edge_tts
    HAY_EDGE = True
except ImportError:
    HAY_EDGE = False

# Piezas internas de edge_tts, sin API pública: reusan el WebSocket.
# Si una versión las mueve, la voz sigue por `Communicate`, más lenta.
try:
    import aiohttp
    from edge_tts import communicate as _edge
    from edge_tts import constants as _edge_const
    from edge_tts.drm import DRM as _EDGE_DRM
    _EDGE_POR_DENTRO = (
        all(hasattr(_edge, n) for n in (
            "Communicate", "connect_id", "date_to_string", "mkssml",
            "ssml_headers_plus_data", "get_headers_and_data"))
        and all(hasattr(_edge_const, n) for n in (
            "WSS_URL", "WSS_HEADERS", "SEC_MS_GEC_VERSION"))
        and all(hasattr(_EDGE_DRM, n) for n in (
            "generate_sec_ms_gec", "headers_with_muid")))
except Exception:
    _EDGE_POR_DENTRO = False

try:
    import numpy as np
    import soundfile as sf
    HAY_AUDIO = True
except Exception:  # `import soundfile` sin libsndfile: OSError, no ImportError
    HAY_AUDIO = False

def __getattr__(nombre: str):
    """Expone `VOZ`, `VELOCIDAD` y `TONO` de `llamadas_voz` a quien los lee desde fuera; se calculan
    al pedirlos (ver `configuracion.voz_de_ahora`).
    """
    if nombre in ("VOZ", "VELOCIDAD", "TONO"):
        return voz_de_ahora()[("VOZ", "VELOCIDAD", "TONO").index(nombre)]
    raise AttributeError(f"module {__name__!r} has no attribute {nombre!r}")

SEGUNDOS_MAXIMOS_SINTESIS = float(os.getenv("MIWA_TOPE_VOZ", "8"))

# Al arrancar se espera como máximo 6 s por frase fija antes de seguir.
SEGUNDOS_MAXIMOS_AL_ARRANCAR = float(os.getenv("MIWA_TOPE_VOZ_ARRANQUE", "6"))

# Frecuencia que pide la llamada, según el `offer`: `<audio rate="16000">`.
FRECUENCIA = 16000

# El primer trozo se corta antes que los demás, para empezar a hablar pronto.
# Su mínimo es de cuatro letras, para que un «Sí,» o un «Dime,» salga solo.
LARGO_PRIMER_TROZO = 35
LARGO_TROZO = 120
MIN_PRIMER_TROZO = 4

# El segundo trozo se corta a 60 caracteres para no esperar al modelo tras la primera palabra;
# desde el tercero el largo no se nota.
LARGO_SEGUNDO_TROZO = 60

# Trozos sintetizados a la vez: abrir la conexión es casi todo el coste. El tope evita abrir
# demasiados WebSockets de golpe.
TROZOS_A_LA_VEZ = int(os.getenv("MIWA_VOZ_A_LA_VEZ", "3"))

# Tiempo en ms que se espera a un intento antes de abrir otro en paralelo; gana el que llegue
# antes. A 0 se reintenta en serie.
MS_ANTES_DE_DUPLICAR = int(os.getenv("MIWA_VOZ_COBERTURA_MS", "700"))

# Cuántas conexiones se abren por trozo, contando la de cobertura.
MAX_INTENTOS = 2

# WebSockets de Edge TTS abiertos de antemano en una llamada; dos cubren el primer y el segundo
# trozo. A 0 cada trozo abre el suyo.
SOCKETS_CALIENTES = int(os.getenv("MIWA_VOZ_SOCKETS", "2"))

# Segundos que se fía de un socket quieto: el servidor cierra los ociosos aunque se les mande ping,
# así que pasado este plazo se cambia.
SEGUNDOS_SOCKET_OCIOSO = float(os.getenv("MIWA_VOZ_SOCKET_OCIOSO", "18"))

# Cada cuánto repasa el guardián los sockets y cuánto espera tras un fallo.
SEGUNDOS_ENTRE_REPASOS = 2.0
SEGUNDOS_TRAS_UN_FALLO = 5.0
SEGUNDOS_PARA_CERRAR = 2.0


def limpiar_para_voz(texto: str, en_llamada: bool = False) -> str:
    """Texto listo para decir en notas y llamadas: sin markdown ni viñetas, con pausa en cada salto
    de línea.

    `en_llamada`: sin mensaje escrito detrás, un `www.` solo pierde el `www.`.
    """
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", texto or "")
    # Quita las direcciones sueltas (la voz las deletrearía), sin comerse el punto final.
    # El salto de línea se conserva: es una pausa.
    if en_llamada:
        t = re.sub(r"\bwww\.(?=\w)", "", t)
    t = re.sub(r"(?<![ \t])[ \t]*(?:https?://|\bwww\.)\S*[^\s.,;:!?)\]]", "", t)
    t = re.sub(r"[*_`]+", "", t)  # Sin los asteriscos, «**$1.200**» es un solo precio.
    t = como_se_dice(t)              # antes de borrar los «#», que los mira
    t = re.sub(r"[#>]+", "", t)
    t = re.sub(r"^\s*[-•]\s*", "", t, flags=re.MULTILINE)
    # Quita el hueco que deja un enlace en su línea: su signo se pega al texto y, si ya acababa en
    # puntuación, sobraría. Los «...» no se tocan.
    t = re.sub(r"(?<=[.,;:!?…])\s+[.,;:](?=\s|$)", "", t)
    t = re.sub(r"(?<=\S)\s+(?=[.,;:!?](?:\s|$))", "", t)
    # Un salto de línea es una pausa: entre dos líneas se añade un punto si la primera no acaba en
    # puntuación. No aplica al inicio ni al final.
    t = re.sub(r"(?<=[^\s.!?…:;,])[ \t]*\n\s*(?=\S)", ". ", t)
    return re.sub(r"\s+", " ", t).strip()


def _buscar_corte(texto: str, tope: int, primero: bool = False) -> int:
    """Dónde cortar el texto pendiente, o 0 si conviene esperar.

    Mismo criterio que `core/voice.py`, con el piso del primer trozo en las llamadas.
    `decir_en_trozos` la llama: no cambiar el nombre ni la firma.
    """
    return VozAtlas._buscar_corte(texto, tope, primero, MIN_PRIMER_TROZO)



def _sin_silencio_en_los_bordes(muestras, margen: float = 0.02):
    """Quita el silencio de delante y de detrás, dejando un respiro corto."""
    if muestras.size == 0:
        return muestras
    ventana = int(FRECUENCIA * 0.02) or 1
    sobra = muestras.size % ventana
    util = muestras[: muestras.size - sobra] if sobra else muestras
    if util.size == 0:
        return muestras
    fuerza = np.sqrt((util.reshape(-1, ventana) ** 2).mean(axis=1))
    tope = fuerza.max()
    if tope <= 0:
        return muestras
    suena = np.flatnonzero(fuerza > tope * 0.02)
    if suena.size == 0:
        return muestras
    colchon = int(FRECUENCIA * margen)
    desde = max(0, suena[0] * ventana - colchon)
    hasta = min(muestras.size, (suena[-1] + 1) * ventana + colchon)
    return muestras[desde:hasta]


# Indica si ya se importó `scipy.signal` en este proceso.
_REMUESTREO_LISTO = False


def _preparar_remuestreo() -> None:
    """Importa `resample_poly` por adelantado. Nunca lanza.

    La primera importación de `scipy.signal` es lenta y ocupa el GIL: no debe hacerse dentro de
    `a_pcm`.
    """
    global _REMUESTREO_LISTO
    if _REMUESTREO_LISTO or not HAY_AUDIO:
        return
    try:
        from scipy.signal import resample_poly
        resample_poly(np.zeros(480, dtype=np.float32), 2, 3)
    except Exception:
        pass
    _REMUESTREO_LISTO = True


# Sin referencia viva, el recolector puede interrumpir el cierre a medias.
_CIERRES: set = set()


def _en_marcha(corrutina, donde: set) -> asyncio.Task:
    tarea = asyncio.ensure_future(corrutina)
    donde.add(tarea)
    tarea.add_done_callback(donde.discard)
    return tarea


async def _cerrar_sin_quejas(ws) -> None:
    # Con tope: un servidor que no contesta al cierre no puede dejar la tarea
    # viva el rato que aiohttp espera por defecto.
    try:
        await asyncio.wait_for(ws.close(), SEGUNDOS_PARA_CERRAR)
    except Exception:
        pass


def _ruta_del_mensaje(texto: str) -> str:
    """El `Path:` de un mensaje de texto del servicio (`turn.end`, ...)."""
    for linea in texto.split("\r\n\r\n", 1)[0].split("\r\n"):
        clave, _, valor = linea.partition(":")
        if clave.strip() == "Path":
            return valor.strip()
    return ""


def _configuracion_de_edge() -> str:
    """`speech.config` que manda `Communicate` al abrir: MP3 a 24 kHz con marcas por frase."""
    return (f"X-Timestamp:{_edge.date_to_string()}\r\n"
            "Content-Type:application/json; charset=utf-8\r\n"
            "Path:speech.config\r\n\r\n"
            '{"context":{"synthesis":{"audio":{"metadataoptions":{'
            '"sentenceBoundaryEnabled":"true","wordBoundaryEnabled":"false"},'
            '"outputFormat":"audio-24khz-48kbitrate-mono-mp3"}}}}\r\n')


class _SocketsDeEdge:
    """WebSockets de Edge TTS abiertos durante una llamada, para no abrirlos por trozo.

    Un socket vuelve al montón solo si acabó con `turn.end`: con medio turno daría el audio de la
    frase anterior.
    """

    def __init__(self, voz: "VozParaLlamada"):
        self.voz = voz
        self.encendido = False
        self._sesion = None
        self._ociosos: list = []          # [(ws, quieto_desde)]
        self._abriendo = 0
        # Sockets que están sintetizando un trozo ahora mismo. Cuentan para el tope,
        # así que no se reponen mientras trabajan.
        self._prestados = 0
        self._pausa_hasta = 0.0
        self._tareas: set = set()

    def encender(self) -> None:
        if self.encendido:
            return
        self._sesion = aiohttp.ClientSession(trust_env=True)
        self.encendido = True
        _en_marcha(self._guardar(), self._tareas)

    def apagar(self) -> Optional[asyncio.Task]:
        """Suelta los sockets. Devuelve la tarea que termina de cerrarlos."""
        if not self.encendido:
            return None
        self.encendido = False
        # Se captura aquí, antes de esperar: si otra llamada arranca mientras esto cierra, su
        # `encender` no se lleva este cierre por delante.
        sesion, self._sesion = self._sesion, None
        ociosos, self._ociosos = self._ociosos, []
        tareas, self._tareas = self._tareas, set()
        for tarea in tareas:
            tarea.cancel()

        async def cerrar() -> None:
            await asyncio.gather(*tareas, return_exceptions=True)
            for ws, _ in ociosos:
                await _cerrar_sin_quejas(ws)
            if sesion is not None:
                await sesion.close()

        return _en_marcha(cerrar(), _CIERRES)

    async def prestar(self):
        """Presta un socket para UN trozo: uno caliente si hay, o uno nuevo. Se devuelve con
        `soltar`.
        """
        self._prestados += 1
        try:
            return self.tomar() or await self.abrir()
        except BaseException:
            self._prestados -= 1
            raise

    def soltar(self, ws, limpio: bool) -> None:
        """Devuelve un socket prestado: al montón si acabó su turno limpio; si no, se cierra."""
        if ws is None:
            return
        self._prestados -= 1
        if limpio:
            self.devolver(ws)
        else:
            self.tirar(ws)

    def tomar(self):
        """Un socket abierto y fresco, solo para quien lo pide. O None."""
        ahora = time.monotonic()
        while self._ociosos:
            ws, desde = self._ociosos.pop()
            if not ws.closed and ahora - desde < SEGUNDOS_SOCKET_OCIOSO:
                return ws
            self.tirar(ws)
        return None

    def devolver(self, ws) -> None:
        """Un socket que acabó su trozo limpio vuelve al montón, si cabe."""
        if (self.encendido and not ws.closed
                and len(self._ociosos) < SOCKETS_CALIENTES):
            self._ociosos.append((ws, time.monotonic()))
        else:
            self.tirar(ws)

    def tirar(self, ws) -> None:
        if ws is not None:
            _en_marcha(_cerrar_sin_quejas(ws), _CIERRES)

    async def abrir(self):
        """Un socket nuevo, ya configurado. Lanza si no se puede."""
        if self._sesion is None:
            raise ConnectionError("los sockets de la voz están apagados")
        ws = await self._sesion.ws_connect(
            f"{_edge_const.WSS_URL}&ConnectionId={_edge.connect_id()}"
            f"&Sec-MS-GEC={_EDGE_DRM.generate_sec_ms_gec()}"
            f"&Sec-MS-GEC-Version={_edge_const.SEC_MS_GEC_VERSION}",
            compress=15,
            headers=_EDGE_DRM.headers_with_muid(_edge_const.WSS_HEADERS),
            ssl=getattr(_edge, "_SSL_CTX", True))
        try:
            await ws.send_str(_configuracion_de_edge())
        except BaseException:
            self.tirar(ws)
            raise
        return ws

    async def pasada(self, ws, texto: str) -> bytes:
        """Un trozo por un socket ya abierto. Lanza ante cualquier rareza."""
        voz = self.voz
        # `Communicate` se construye solo para validar y escapar el texto. No abre
        # ninguna conexión.
        comunicado = _edge.Communicate(texto, voz.voz, rate=voz.velocidad,
                                       pitch=voz.tono)
        partes = list(comunicado.texts)
        if len(partes) != 1:
            raise ValueError(f"texto en {len(partes)} partes")
        await ws.send_str(_edge.ssml_headers_plus_data(
            _edge.connect_id(), _edge.date_to_string(),
            _edge.mkssml(comunicado.tts_config, partes[0])))
        audio = bytearray()
        async for mensaje in ws:
            if mensaje.type == aiohttp.WSMsgType.TEXT:
                if _ruta_del_mensaje(mensaje.data) == "turn.end":
                    if not audio:
                        raise ConnectionError("turn.end sin audio")
                    return bytes(audio)
            elif mensaje.type == aiohttp.WSMsgType.BINARY:
                datos = mensaje.data
                if len(datos) < 2 or int.from_bytes(datos[:2], "big") > len(datos):
                    raise ConnectionError("mensaje binario sin cabecera")
                largo = int.from_bytes(datos[:2], "big")
                cabecera, cuerpo = _edge.get_headers_and_data(datos, largo)
                if cabecera.get(b"Path") != b"audio":
                    raise ConnectionError("mensaje binario que no es audio")
                audio += cuerpo
            else:
                raise ConnectionError(f"el socket devolvió {mensaje.type!r}")
        raise ConnectionError("el socket se cerró a mitad del trozo")

    async def _guardar(self) -> None:
        """Cambia los sockets quietos de más y repone los que faltan."""
        while self.encendido:
            ahora = time.monotonic()
            frescos = []
            for ws, desde in self._ociosos:
                if ws.closed or ahora - desde >= SEGUNDOS_SOCKET_OCIOSO:
                    self.tirar(ws)
                else:
                    frescos.append((ws, desde))
            self._ociosos = frescos
            if ahora >= self._pausa_hasta:
                for _ in range(SOCKETS_CALIENTES - len(frescos) - self._abriendo
                               - self._prestados):
                    self._abriendo += 1
                    _en_marcha(self._abrir_uno(), self._tareas)
            await asyncio.sleep(SEGUNDOS_ENTRE_REPASOS)

    async def _abrir_uno(self) -> None:
        try:
            ws = await self.abrir()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # No se reintenta en bucle: si Edge no deja abrir sockets, cada trozo sigue
            # usando la vía normal con `Communicate`.
            self._pausa_hasta = time.monotonic() + SEGUNDOS_TRAS_UN_FALLO
            depuracion.log(f"    [voz] no pude dejar un socket abierto: "
                           f"{type(e).__name__}: {e}")
            return
        finally:
            self._abriendo -= 1
        self.devolver(ws)


class VozParaLlamada:
    """Texto a PCM, en memoria, en trozos que salen en cuanto están listos."""

    # Evita avisar más de una vez por proceso de que no hay sockets calientes.
    _sin_sockets_dicho = False

    def __init__(self, voz: Optional[str] = None, velocidad: Optional[str] = None,
                 tono: Optional[str] = None):
        # Valores pedidos explícitamente al construir; no cambian. Los que quedaron en
        # None siguen a Ajustes (ver `_al_dia`).
        self._a_mano = (voz, velocidad, tono)
        ahora = voz_de_ahora()
        voz, velocidad, tono = (voz or ahora[0], velocidad or ahora[1],
                                tono or ahora[2])
        self.voz = voz
        self.velocidad = velocidad
        self.tono = tono
        self._precocinado: dict = {}
        #: Las que se están rehaciendo porque cambió la voz (ver `_al_dia`).
        self._rehaciendo: set = set()
        # Sockets de Edge abiertos de antemano, solo durante una llamada (ver
        # `encender`). None si esta versión de edge-tts no permite reutilizarlos.
        self._sockets = (_SocketsDeEdge(self)
                         if _EDGE_POR_DENTRO and SOCKETS_CALIENTES > 0 else None)

    def _al_dia(self) -> None:
        """Si cambió la voz de Ajustes, descarta las frases precocinadas y rehace las fijas en
        segundo plano.

        Sin bucle en marcha no se rehace: se dicen en vivo.
        """
        ahora = tuple(a_mano or vivo
                      for a_mano, vivo in zip(self._a_mano, voz_de_ahora()))
        if ahora == (self.voz, self.velocidad, self.tono):
            return
        self.voz, self.velocidad, self.tono = ahora
        frases = list(self._precocinado)
        self._precocinado.clear()
        if not frases:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        _en_marcha(self._rehacer(frases), self._rehaciendo)

    async def _rehacer(self, frases: list) -> None:
        for frase in frases:
            await self.precocinar(frase)

    def adelantar_remuestreo(self) -> None:
        """Importa `scipy.signal` en un hilo. La importación ocupa el GIL y bloquearía el bucle si
        se hiciera en plena llamada.

        Lo llama `CabezaDeLlamada.preparar` al arrancar.
        """
        if _REMUESTREO_LISTO:
            return
        try:
            asyncio.get_running_loop().run_in_executor(None, _preparar_remuestreo)
        except RuntimeError:
            _preparar_remuestreo()

    def encender(self) -> None:
        """Empieza una llamada: abre los sockets y deja el remuestreo listo.

        No espera: abrir conexiones e importar scipy van por detrás. Normalmente `preparar()` ya
        importó scipy.
        """
        self.adelantar_remuestreo()
        if self._sockets is not None:
            self._sockets.encender()
        elif HAY_EDGE and SOCKETS_CALIENTES > 0 and not VozParaLlamada._sin_sockets_dicho:
            VozParaLlamada._sin_sockets_dicho = True
            print("  [voz] esta edge-tts no deja reusar conexiones: "
                  "cada trozo abrirá la suya (más lento)")

    def apagar(self) -> Optional[asyncio.Task]:
        """Suelta los sockets al acabar la llamada. Devuelve la tarea que los cierra, o None si no
        había nada.
        """
        return self._sockets.apagar() if self._sockets is not None else None

    def disponible(self) -> tuple:
        """(puede_hablar, motivo). Se consulta antes de contestar una llamada: aceptar y quedarse
        muda es peor que no aceptar.
        """
        if not HAY_EDGE:
            return False, "falta edge-tts (pip install edge-tts)"
        if not HAY_AUDIO:
            return False, "falta soundfile/numpy (pip install soundfile numpy)"
        return True, ""

    async def calentar(self, saludo: str = "") -> float:
        """Abre la conexión antes de la llamada: la primera síntesis paga el saludo TLS y, al
        descolgar, habría silencio.

        Con `saludo`, lo deja ya sintetizado en memoria. Devuelve cuánto costó.
        """
        t0 = time.perf_counter()
        try:
            # Se etiqueta `abriendo`, no `voz`: no suena en ningún sitio, solo paga el
            # saludo TLS.
            await self._mp3("Hola", etiqueta="abriendo")
        except Exception:
            pass
        if saludo:
            await self.precocinar(saludo)    # si falla, se dirá en vivo
        return time.perf_counter() - t0

    async def precocinar(self, frase: str) -> bool:
        """Deja una frase fija ya sintetizada; no lanza excepciones. Si falla, se avisa y se
        sintetiza más tarde, cuando haga falta.
        """
        self._al_dia()
        if not frase or frase in self._precocinado:
            return True
        # Con qué voz se va a sintetizar: si cambia a mitad, esto ya no vale.
        con = (self.voz, self.velocidad, self.tono)
        try:
            # Se etiqueta `grabando`, no `voz`: al arrancar no hay llamada y el audio solo va a
            # `_precocinado`. Con `voz` parecería que habla sola.
            pcm = await self.decir(
                frase, tope=SEGUNDOS_MAXIMOS_AL_ARRANCAR, etiqueta="grabando")
            if con != (self.voz, self.velocidad, self.tono):
                return False
            self._precocinado[frase] = pcm
            return True
        except Exception:
            return False

    def precocinado(self, texto: str) -> Optional[bytes]:
        """El PCM ya listo de una frase fija, o None si no estaba."""
        self._al_dia()
        return self._precocinado.get(texto)

    async def _una_pasada(self, texto: str) -> bytes:
        """Un intento de sintetizar `texto`: por un socket abierto si hay llamada, o por
        `Communicate` (renueva la firma ante un 403).

        Puede cancelarse a mitad de un socket.
        """
        sockets = self._sockets
        if sockets is not None and sockets.encendido:
            ws = None
            limpio = False
            try:
                ws = await sockets.prestar()
                audio = await sockets.pasada(ws, texto)
                limpio = True
                return audio
            except asyncio.CancelledError:
                raise
            except Exception as e:
                depuracion.log(f"    [voz] el socket caliente falló "
                               f"({type(e).__name__}: {e}); por la vía de siempre")
            finally:
                sockets.soltar(ws, limpio)
        audio = bytearray()
        async for ev in edge_tts.Communicate(
                texto, self.voz, rate=self.velocidad, pitch=self.tono).stream():
            if ev["type"] == "audio":
                audio += ev["data"]
        return bytes(audio)

    async def _mp3(self, texto: str, tope: float = 0.0,
                   etiqueta: str = "voz") -> bytes:
        """Devuelve el trozo sintetizado, con reintento y logs.

        `etiqueta` solo cambia lo que se muestra en la terminal.
        """
        self._al_dia()
        tope = tope or SEGUNDOS_MAXIMOS_SINTESIS
        ultimo = None
        t_start = time.perf_counter()
        preview = texto[:45] + ("..." if len(texto) > 45 else "")
        limite = t_start + tope
        # El respaldo en paralelo solo aplica a lo que suena ahora; las frases fijas
        # que se graban al arrancar no lo necesitan.
        cobertura = (MS_ANTES_DE_DUPLICAR / 1000.0) if etiqueta == "voz" else 0.0

        en_vuelo = {asyncio.create_task(self._una_pasada(texto))}
        abiertas = 1
        try:
            while en_vuelo:
                restante = limite - time.perf_counter()
                if restante <= 0:
                    ultimo = ultimo or TimeoutError(
                        f"Edge TTS no contestó en {tope:.0f}s para '{preview}'")
                    break

                # Con una sola petición en vuelo, espera como mucho la cobertura: después ya no
                # compensa seguir esperando a esa conexión concreta.
                puede_duplicar = cobertura > 0 and abiertas < MAX_INTENTOS and len(en_vuelo) == 1
                espera = min(cobertura, restante) if puede_duplicar else restante

                hechas, en_vuelo = await asyncio.wait(
                    en_vuelo, timeout=espera, return_when=asyncio.FIRST_COMPLETED)

                for tarea in hechas:
                    try:
                        audio = tarea.result()
                    except asyncio.CancelledError:
                        audio = b""
                    except Exception as e:
                        ultimo = e
                        audio = b""
                    if audio:
                        demora = time.perf_counter() - t_start
                        extra = f" · {abiertas} conexiones" if abiertas > 1 else ""
                        depuracion.log(f"    [{etiqueta}] '{preview}' -> {len(audio)} bytes "
                                       f"en {demora:.2f}s{extra}")
                        anotar_sintesis()
                        return audio

                if not hechas and puede_duplicar:
                    # Si nadie ha vuelto en el plazo, se abre otra conexión sin cancelar la
                    # primera, que puede llegar en cualquier momento. Gana la que llegue antes.
                    depuracion.log(f"    [{etiqueta}] '{preview}' tarda; abro otra conexión")
                    en_vuelo = set(en_vuelo)
                    en_vuelo.add(asyncio.create_task(self._una_pasada(texto)))
                    abiertas += 1
                elif hechas and not en_vuelo and abiertas < MAX_INTENTOS:
                    # Solo se reintenta si todas las conexiones terminaron sin audio
                    # (`NoAudioReceived`).
                    depuracion.log(f"    [{etiqueta}] reintentando síntesis de '{preview}'...")
                    await asyncio.sleep(0.2)
                    en_vuelo = {asyncio.create_task(self._una_pasada(texto))}
                    abiertas += 1
        finally:
            # Usar `_dejar_morir`, no `cancel()`: `cancel()` no espera al cierre del WebSocket, y
            # sin referencia viva la tarea puede morir a medias.
            for tarea in en_vuelo:
                _dejar_morir(tarea)

        anotar_sintesis(ultimo or RuntimeError("el servicio no devolvió audio"))
        if ultimo:
            depuracion.log(f"    [!] Error en síntesis de '{preview}': {explicar_fallo(ultimo)}")
            raise ultimo
        return b""

    @staticmethod
    def a_pcm(mp3: bytes) -> bytes:
        """MP3 a PCM 16 kHz mono de 16 bits, sin pasar por disco.

        Decodifica con `soundfile` desde memoria (libsndfile 1.1 o superior). El remuestreo usa
        `resample_poly`: una interpolación simple suena metálica.
        """
        if not mp3:
            return b""
        datos, hz = sf.read(io.BytesIO(mp3), dtype="float32", always_2d=True)
        mono = datos.mean(axis=1)
        if hz != FRECUENCIA:
            try:
                from math import gcd
                from scipy.signal import resample_poly
                # Marca el remuestreo como listo, para que `_preparar_remuestreo` no lo repita
                # durante una llamada. Ambas comprobaciones deben leer esta misma bandera.
                global _REMUESTREO_LISTO
                _REMUESTREO_LISTO = True
                g = gcd(int(hz), FRECUENCIA)
                mono = resample_poly(mono, FRECUENCIA // g, int(hz) // g)
            except Exception:
                duracion = len(mono) / hz
                num_muestras = int(duracion * FRECUENCIA)
                t_antiguo = np.linspace(0, duracion, len(mono), endpoint=False)
                t_nuevo = np.linspace(0, duracion, num_muestras, endpoint=False)
                mono = np.interp(t_nuevo, t_antiguo, mono)
        # Corta el silencio de los bordes por energía, no con un número fijo de muestras: la cola
        # que deja Edge TTS varía de una frase a otra.
        recortado = _sin_silencio_en_los_bordes(mono)
        return (np.clip(recortado, -1.0, 1.0) * 32767).astype("<i2").tobytes()

    async def decir(self, texto: str, tope: float = 0.0,
                    etiqueta: str = "voz") -> bytes:
        """Sintetiza una frase entera a PCM, sin trocearla."""
        limpio = limpiar_para_voz(texto, en_llamada=True)
        if not limpio:
            return b""
        return await self._a_pcm_fuera_del_bucle(await self._mp3(limpio, tope, etiqueta))

    async def _a_pcm_fuera_del_bucle(self, mp3: bytes) -> bytes:
        """Ejecuta `a_pcm` en un hilo aparte: decodificar y remuestrear bloquearía el bucle y se
        cortaría el audio de la llamada.
        """
        if not mp3:
            return b""
        return await asyncio.to_thread(self.a_pcm, mp3)

    async def decir_en_trozos(self, fragmentos: AsyncIterator[str],
                              parada: Optional[asyncio.Event] = None,
                              al_trozo=None) -> AsyncIterator[bytes]:
        """Sintetiza en trozos solapados, según los escribe el modelo, y entrega el PCM en orden.
        `parada` cancela los trozos en vuelo y no deja salir más.
        `al_trozo(texto)` se llama antes de soltar cada PCM.
        """
        parada = parada if parada is not None else asyncio.Event()
        acumulado = ""
        cortados = 0
        topes = (LARGO_PRIMER_TROZO, LARGO_SEGUNDO_TROZO, LARGO_TROZO)
        pendientes: deque = deque()          # (texto, tarea), en orden
        leyendo = fragmentos.__aiter__()
        al_final = False

        def lanzar(texto: str) -> None:
            limpio = limpiar_para_voz(texto, en_llamada=True)
            if limpio and not parada.is_set():
                pendientes.append((limpio, asyncio.create_task(self._mp3(limpio))))

        def toca_cobrar() -> bool:
            # Con demasiados trozos en vuelo se cobra primero el más viejo: limita las conexiones
            # abiertas y conserva el orden.
            return bool(pendientes) and (al_final or len(pendientes) >= TROZOS_A_LA_VEZ
                                         or pendientes[0][1].done())

        async def cobrar_el_primero() -> tuple:
            """Devuelve (texto, PCM) del trozo más viejo, esperándolo si hace falta. El PCM sale
            vacío si la parada salta antes de tenerlo.
            """
            texto, tarea = pendientes.popleft()
            try:
                if not tarea.done():
                    vigia = asyncio.ensure_future(parada.wait())
                    try:
                        await asyncio.wait({tarea, vigia},
                                           return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        vigia.cancel()
                    if not tarea.done():
                        return texto, b""
                mp3 = tarea.result()
            finally:
                if not tarea.done():
                    _dejar_morir(tarea)     # sujeta hasta que muera: ver `_mp3`
            if parada.is_set():
                return texto, b""
            pcm = await self._a_pcm_fuera_del_bucle(mp3)
            return texto, (b"" if parada.is_set() else pcm)

        try:
            while True:
                while toca_cobrar():
                    texto, pcm = await cobrar_el_primero()
                    # Entre la comprobación de `parada` y el `yield` no debe haber ninguna espera.
                    if parada.is_set():
                        return
                    if pcm:
                        if al_trozo is not None:
                            al_trozo(texto)
                        yield pcm
                if al_final:
                    return
                # `_buscar_corte` devuelve 0 si conviene esperar más texto. No se corta contra
                # `len(acumulado)`: cortar al final de lo que hay parte las frases.
                corte = _buscar_corte(acumulado, topes[min(cortados, 2)], cortados == 0)
                if corte > 0:
                    pedazo, acumulado = acumulado[:corte], acumulado[corte:]
                    lanzar(pedazo)
                    cortados += 1
                    continue
                try:
                    trozo = await leyendo.__anext__()
                except StopAsyncIteration:
                    lanzar(acumulado)
                    al_final = True
                    continue
                if parada.is_set():
                    return
                acumulado += trozo
        finally:
            # Al salir por error o cancelación, se cancelan las síntesis en vuelo con
            # `_dejar_morir` y se cierra el generador para no dejar tareas sueltas.
            for _, tarea in pendientes:
                _dejar_morir(tarea)
            pendientes.clear()
            cerrar = getattr(leyendo, "aclose", None)
            if cerrar is not None:
                await cerrar()
