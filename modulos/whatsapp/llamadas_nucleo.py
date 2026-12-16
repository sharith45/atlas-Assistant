# -*- coding: utf-8 -*-
"""Atlas contesta el teléfono de WhatsApp.

La única conexión con WhatsApp es la de `servidor/` (Go); este módulo le habla por líneas de
JSON.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
import subprocess
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

try:
    import numpy as np
except ImportError:  # sin numpy no hay guardia del eco
    np = None

# Sin la raíz de Atlas en sys.path falla con `No module named 'modulos'`: el fichero necesita
# `modulos.whatsapp` y `core`.
sys.path.insert(0, os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))

# `PUENTE` se importa de aquí: el binario del motor se decide en un solo sitio,
# no en cada fichero.
from modulos.whatsapp.llamadas import (CabezaDeLlamada as Cerebro, PUENTE,
                                       MULETILLA, PERDIDA, INSISTE,
                                       normalizar_palabras)
from modulos.whatsapp.ruido import charla, reloj as _reloj
from core.oido import (Oido as OidoGoogle, FRECUENCIA,
                       frase_colgada, ventana_segun_lo_dicho, intensidad,
                       _ms as _ms_del_env)

AQUI = os.path.dirname(os.path.abspath(__file__))
# Motor de llamadas: el de Go, no `llamadas/atlas-puente.mjs`.
def _respiro_antes_de_saludar() -> float:
    """Segundos que Atlas espera antes de saludar; se leen del `.env`.

    Se acota a 2 s: más tiempo y quien llama cree que no hay nadie y cuelga.
    """
    from modulos.whatsapp.rutas import leer_del_env
    try:
        return max(0.0, min(2.0, float(leer_del_env("ATLAS_LLAMADA_RESPIRO") or 1.2)))
    except (TypeError, ValueError):
        return 1.2


# Tandas de 100 ms para estimar el ruido de fondo. El suelo es un percentil bajo; los tramos
# callados lo marcan, así la voz no lo envenena.
VENTANAS_DE_RUIDO = 80

# Cuánto tiene que subir sobre el ruido medido para contar como voz.
VECES_SOBRE_EL_RUIDO = 3.0

# Por debajo no hay voz humana, ni con el micrófono pegado a la boca. Evita que un ruido medido
# casi cero deje el umbral en nada.
SUELO_ABSOLUTO = 180.0

# Techo del umbral: si el suelo sale de un tramo de solo voz, el umbral quedaría por encima de ella
# y dejaría de oírla.
TECHO_ABSOLUTO = 1200.0

# Veces sobre el umbral que debe tener el último paquete para seguir hablando
# (`Turno._sigue_sonando`). La mesa usa 1,8.
VECES_SOBRE_EL_UMBRAL_PARA_SONAR = 2.0

# Solo cuenta las llamadas sin respuesta; si cuelgan, no se vuelve a llamar.
VECES_QUE_SE_VUELVE_A_MARCAR = 3
SEGUNDOS_ANTES_DE_REMARCAR = 8

# Segundos para esperar el `<preaccept>`, que indica que el teléfono suena. Sin él, no contestar se
# ve igual que un número inalcanzable.
SEGUNDOS_PARA_QUE_LE_SUENE = 12.0

# Segundos que se sigue llamando antes de dar la llamada por no contestada.
SEGUNDOS_ANTES_DE_RENDIRSE = 45.0

# Segundos para esperar a que la voz salga a la red antes de hablar. Mejor hablar sin confirmación
# que quedarse muda con alguien al teléfono.
SEGUNDOS_ESPERANDO_CAMINO = 4.0

# `rejected` no está: colgar es una respuesta y hay que respetarla.
MERECEN_OTRA = ("timeout", "no_answer", "connection_lost", "")

# `_ms_del_env`: plazo en ms con suelo (`core.oido._ms`).


# Tope de escucha en ms. Si la persona no para de hablar, se contesta igual,
# con lo que haya.
MS_MAXIMO_ESCUCHANDO = 15_000

# Cuánto se retrasa como mucho el cierre de un turno si sigue entrando voz, una vez
# cumplido el silencio (ver `Turno._toca_contestar`).
MS_TECHO_CON_VOZ = _ms_del_env("ATLAS_LLAMADA_TECHO_MS", 4000)

# Voz tras la última palabra transcrita y más allá del margen de la cola: el reconocedor aún no la
# ha devuelto, así que se espera.
SEGUNDOS_VOZ_TRAS_EL_TEXTO = 0.1
SEGUNDOS_TEXTO_DE_CAMINO = 0.5

# Audio al reconocedor en directo, tanda a tanda, también mientras Atlas habla. Sin audio previo:
# el reconocedor decide dónde empieza cada frase.

# Si la frase cierra en punto o interrogación, se contesta pronto; a medias, se espera hasta el
# tope. Cortar de más pierde la frase.
MS_SILENCIO_SI_LA_FRASE_CERRÓ = _ms_del_env("ATLAS_LLAMADA_SILENCIO_CERRADA", 250)
MS_SILENCIO_COMO_MUCHO = _ms_del_env("ATLAS_LLAMADA_SILENCIO", 500)

# Silencio para una frase a medias: tercer caso de `core/oido.py::ms_de_silencio`. Más larga a
# propósito: sus pausas pasan de un segundo.
MS_SILENCIO_SI_QUEDO_COLGADA = _ms_del_env("ATLAS_LLAMADA_SILENCIO_COLGADA", 800)

# Atlas se calla si el otro habla encima (`VozParaLlamada.detener()`).
# Apagado por defecto (`ATLAS_LLAMADA_INTERRUMPIR`): el eco la callaría.
CORTAR_SI_HABLAN_ENCIMA = (os.getenv("ATLAS_LLAMADA_INTERRUMPIR") or "0") not in ("0", "no")

# Nivel desde el que el otro cuenta como hablando mientras Atlas habla. Es suelo contra el eco; la
# voz la decide `core/vad.py`.
NIVEL_PARA_CORTARLA = float(os.getenv("ATLAS_LLAMADA_NIVEL_INTERRUMPIR") or 500)

# Paquetes de 120 ms seguidos para cortarla. Dos (240 ms) evitan callarse por un golpe de micrófono
# sin hacer lento el corte.
PAQUETES_PARA_CORTARLA = int(os.getenv("ATLAS_LLAMADA_PAQUETES_INTERRUMPIR") or 2)

# Nivel de audio por debajo del cual no hay voz: solo silencio de línea.
# Evita avisar de «no entiendo» cuando no hay nada que entender.
NIVEL_MINIMO_PARA_QUEJARSE = 120.0

# Segundos de audio sin palabras reconocidas antes de pedir sesión nueva. Seis es un tramo difícil
# normal; doce, sesión muerta.
SEGUNDOS_SORDA_PARA_RELEVAR = float(
    os.getenv("ATLAS_LLAMADA_SEGUNDOS_SORDA") or 10)

# Cada cuánto se registra el nivel de audio mientras nadie habla.
# Sirve para ver en el log que sigue llegando audio.
SEGUNDOS_ENTRE_NIVELES = 4.0

# Si el mismo texto vuelve a cerrar un turno antes de este plazo, es el rebote
# del anterior y no una frase nueva. Ver `Atendedora._es_rebote`.
SEGUNDOS_ANTIRREBOTE = 4.0

# Ventana corta para el rebote del final de lo contestado («estás» tras «Cómo estás»). Más tarde
# puede ser una respuesta real.
SEGUNDOS_ANTIRREBOTE_COLA = 2.0

# Adelanta la respuesta con la frase quieta (`CabezaDeLlamada.adelantar`). Si sigue hablando, se
# descarta; las ventanas de silencio no cambian.
ADELANTAR = (os.getenv("ATLAS_LLAMADA_ADELANTAR") or "1") not in ("0", "no")

# Frase quieta, en ms, para adelantar la respuesta; con 0 basta con que haya callado
# (`_quiza_adelantar`). Una frase colgada espera: suele seguir.
MS_ADELANTO = _ms_del_env("ATLAS_LLAMADA_ADELANTO_MS", 0, suelo=0)
MS_ADELANTO_COLGADA = _ms_del_env("ATLAS_LLAMADA_ADELANTO_COLGADA_MS", 400, suelo=0)

# Silencio, en ms, para pedir borrador mientras Atlas habla. Un paquete suelto entre dos palabras
# no basta: se gastarían antes de tiempo.
MS_ADELANTO_ENCIMA = _ms_del_env("ATLAS_LLAMADA_ADELANTO_ENCIMA_MS", 300, suelo=0)

# Respuestas adelantadas por turno, como mucho: si la frase crece, se tira la anterior.
BORRADORES_POR_TURNO = int(os.getenv("ATLAS_LLAMADA_BORRADORES") or 3)

# Pausa tras la voz de Atlas, antes de contestar lo que llega encima.
# Sin ella, empalmaría una respuesta con otra sin oír el final.
MS_PAUSA_TRAS_ELLA = _ms_del_env("ATLAS_LLAMADA_PAUSA_TRAS_ELLA_MS", 250, suelo=0)

# Silencio en ms entre trozos de voz: respiro tras punto, casi nada tras coma. Solo si la voz va
# por delante; si llega tarde, no se espera.
MS_PAUSA_FRASE = _ms_del_env("ATLAS_LLAMADA_PAUSA_FRASE_MS", 180, suelo=0)
MS_PAUSA_COMA = _ms_del_env("ATLAS_LLAMADA_PAUSA_COMA_MS", 60, suelo=0)

# Respuestas seguidas a lo dicho sobre su voz, sin ventana de espera. Freno del bucle: si su eco
# entra como «otro», cada respuesta genera otra.
ENCIMA_SEGUIDAS = int(os.getenv("ATLAS_LLAMADA_ENCIMA_SEGUIDAS") or 2)

# Lo dicho en el último tramo de su voz se contesta, aunque sea un «sí». Antes de ese tramo, un
# «ajá» suelto es asentimiento, no turno.
MS_COLA_RESPONDIBLE = _ms_del_env("ATLAS_LLAMADA_COLA_RESPONDIBLE_MS", 1500, suelo=0)

#: Lo que se dice por teléfono para acompañar sin pedir la palabra. Sin tildes:
#: se compara con `normalizar_palabras`.
ASENTIMIENTOS = frozenset({
    "si", "aja", "ah", "ok", "okey", "vale", "ya", "claro", "listo", "bueno",
    "mm", "mmm", "entiendo", "perfecto", "dale"})

# Saludos sueltos al descolgar: no preguntan nada.
SALUDOS_SUELTOS = frozenset({"hola", "alo", "buenas", "buenos", "dias",
                             "tardes", "noches"})

# Asentimientos que solo acompañan. Los demás de `ASENTIMIENTOS` pueden ser respuesta y se miran
# aparte si ella ha preguntado.
SOLO_ACOMPANAN = frozenset({"aja", "mm", "mmm", "ah", "ya", "entiendo"})

# Palabras de quien llama, que no sean eco, para cortarla.
# Las de `INTERRUPCIONES` cuentan doble: quien dice «espera» quiere que calle ya.
PALABRAS_PARA_CORTAR = int(os.getenv("ATLAS_LLAMADA_PALABRAS_PARA_CORTAR") or 2)
INTERRUPCIONES = frozenset({"espera", "esperate", "para", "oye", "perdona",
                            "perdon", "momento", "escucha", "escuchame"})

# Milisegundos de lo último recibido que tienen que ser ajenos a su eco para
# cortarla (ver `_ReferenciaDeEco.otro_ms`).
MS_OTRO_PARA_CORTAR = 240

# Veredictos del eco en paquetes de 120 ms.
# Adelanto de la voz sobre el texto de cada turno.
VEREDICTOS_GUARDADOS = 100
SEGUNDOS_POR_PAQUETE = 0.12
SEGUNDOS_DE_VOZ_ANTES_DEL_TEXTO = 0.6

# Retardo de la boca del motor al empezar a sonar.
# Tics de 60 ms: de media, medio tic.
SEGUNDOS_HASTA_LA_BOCA = 0.03

# Parámetros de la guardia del eco (ver `_ReferenciaDeEco`).
ECO_MUESTRAS = FRECUENCIA * 20 // 1000  # ventanas de 20 ms
ECO_VENTANAS = 60                             # se comparan los últimos 1,2 s
ECO_RETARDOS = tuple(r / 1000 for r in range(60, 801, 20))
ECO_CORRELACION = 0.7
ECO_CORRELACION_CLARA = 0.8                   # con esto se fija el retraso
ECO_HOLGURA_RETARDO = 0.06
ECO_CAMBIO_DE_RETARDO = 0.1
ECO_VECINOS = 1                               # 20 ms de holgura al comparar
ECO_PERCENTIL = 30
ECO_MARGEN = 4.0                              # 6 dB sobre lo que su eco pone
ECO_SIN_EXPLICAR = 0.05
ECO_MARGEN_SIN_DATOS = 1e6                    # sin ganancia: todo lo suyo explica
OTRO_PARTE = 0.4
OTRO_VENTANAS = 15                            # 300 ms
ECO_NIVEL_MINIMO = 200.0
ECO_SEGUNDOS_GUARDADOS = 3.0


# Motivos de corte en lenguaje llano.
# No es lista cerrada: un desconocido se muestra con su nombre.
PORQUE_SE_CORTAN = {
    "timeout": "no contestó (dejó de sonar)",
    "rejected": "te colgó",
    "decline": "te colgó",
    "busy": "estaba ocupado en otra llamada",
    "accepted_elsewhere": "lo cogieron en otro aparato",
    "handled_elsewhere": "lo atendieron en otro aparato",
    "caller_cancelled": "colgamos nosotros",
    "connection_lost": "se perdió la conexión a mitad",
    "no_answer": "no contestó",
    "not_authorized": "WhatsApp no autorizó la llamada",
    "invalid": "la llamada iba mal formada (fallo nuestro)",
    "unknown": "cortó sin decir por qué",
}


# Códigos de cierre de WhatsApp: esperar, volver a vincular o revisar el código.
QUE_SIGNIFICA_ESE_CODIGO = {
    "405": "La versión de WhatsApp Web que anuncia el cliente ya no vale. "
           "Se pregunta sola al arrancar; si sigue saliendo, WhatsApp la cambió otra vez.",
    "401": "La sesión ya no sirve. Hay que volver a vincular: pestaña WhatsApp del "
           "panel de Atlas, botón «Vincular WhatsApp», y escanear el QR.",
    "403": "WhatsApp bloqueó la cuenta para esto.",
    "428": "La conexión se cerró. Vuelve sola.",
    "408": "Se agotó el tiempo. Vuelve sola.",
    "440": "Otra sesión tomó el relevo: hay algo más conectado con el mismo enlace.",
    "515": "WhatsApp pide reiniciar la conexión. Vuelve sola.",
}


_PALABRA = re.compile(r"\w+")


def _es_eco(oido: str, dicho: str) -> bool:
    """Indica si lo oído es un trozo de lo que Atlas acaba de decir.

    Compara por palabras, sin mayúsculas ni puntuación. Un «vale» suelto de quien llama puede
    perderse como eco: es el precio de no contestarse.
    """
    oidas = " ".join(_PALABRA.findall((oido or "").lower()))
    dichas = " ".join(_PALABRA.findall((dicho or "").lower()))
    return bool(oidas) and f" {oidas} " in f" {dichas} "


def _cuanto_es_suyo(oido: str, dicho: str) -> float:
    """Fracción (0 a 1) de lo oído que son palabras de lo que Atlas dijo.

    Cada palabra cuenta por separado. Las de cuatro letras o más valen si se parecen
    (`SequenceMatcher` >= 0,75); las cortas, si son iguales.
    """
    oidas = normalizar_palabras(oido).split()
    suyas = set(normalizar_palabras(dicho).split())
    if not oidas or not suyas:
        return 0.0
    largas = [s for s in suyas if len(s) >= 4]

    def es_suya(p: str) -> bool:
        return p in suyas or (len(p) >= 4 and any(
            SequenceMatcher(None, p, s).ratio() >= 0.75 for s in largas))

    return sum(map(es_suya, oidas)) / len(oidas)


# Palabras seguidas de las suyas, al principio de lo oído, que bastan para darlo por eco. Con
# menos, confirmar repitiendo se tomaría por eco entero.
ECO_TIRADA_MINIMA = int(os.getenv("ATLAS_LLAMADA_ECO_TIRADA") or 8)


def _sin_su_eco(oido: str, dicho: str) -> str:
    """Devuelve lo oído sin la tirada de su voz que lo abre; cadena vacía si no queda nada.

    El eco llega en orden: lo que sigue a la tirada es de quien llama. Si quedan menos de dos
    palabras, era solo eco.
    """
    oidas = normalizar_palabras(oido).split()
    suyas = normalizar_palabras(dicho).split()
    if len(oidas) < ECO_TIRADA_MINIMA or not suyas:
        return oido

    def igual(a: str, b: str) -> bool:
        return a == b or (len(a) >= 4 and len(b) >= 4
                          and SequenceMatcher(None, a, b).ratio() >= 0.75)

    # Racha más larga de palabras oídas que aparece seguida en lo que ella dijo.
    mejor = 0
    for j in range(len(suyas)):
        k = 0
        while k < len(oidas) and j + k < len(suyas) and igual(oidas[k], suyas[j + k]):
            k += 1
        if k > mejor:
            mejor = k
    if mejor < ECO_TIRADA_MINIMA:
        return oido
    if len(oidas) - mejor < 2:
        return ""
    palabras = list(_PALABRA.finditer(oido))
    return oido[palabras[mejor].start():] if mejor < len(palabras) else ""


def _envolvente(pcm: bytes, desde: float) -> tuple:
    """Devuelve (instantes, fuerza) de `pcm` cada 20 ms, empezando en `desde`."""
    x = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype="<i2").astype(np.float32)
    n = len(x) // ECO_MUESTRAS
    fuerza = np.sqrt((x[: n * ECO_MUESTRAS].reshape(n, ECO_MUESTRAS) ** 2).mean(axis=1))
    return desde + np.arange(n) * (ECO_MUESTRAS / FRECUENCIA), fuerza


def _suavizar(p):
    """Media de 3 ventanas (60 ms) sobre el último eje, mismo largo."""
    q = np.pad(p, [(0, 0)] * (p.ndim - 1) + [(1, 1)])
    return (q[..., :-2] + q[..., 1:-1] + q[..., 2:]) / 3.0


class _ReferenciaDeEco:
    """Reconoce el eco de lo que Atlas acaba de emitir, para no contestarse.

    Devuelve 'eco' si casa, 'otro' si los últimos 300 ms casi no se explican, 'dudoso' en el
    resto; None si ella no sonó o sin numpy.
    """

    def __init__(self):
        vacio = np.zeros(0) if np is not None else None
        self._salida_t = self._salida_f = vacio
        self._entrada_t = self._entrada_f = vacio
        # Retraso del eco, en segundos, una vez identificado con claridad.
        self._retardo = None
        # Milisegundos de los últimos 1,2 s que el eco no explica; si son muchos, alguien habla
        # encima. Se suman sin exigir continuidad.
        self.otro_ms = 0.0

    def anotar_salida(self, pcm: bytes, inicio: float) -> None:
        if np is None or not pcm:
            return
        t, f = _envolvente(pcm, inicio)
        quedan = self._salida_t >= time.monotonic() - ECO_SEGUNDOS_GUARDADOS
        self._salida_t = np.concatenate([self._salida_t[quedan], t])
        self._salida_f = np.concatenate([self._salida_f[quedan], f])

    def callar(self, desde: float) -> None:
        """Lo encolado a partir de `desde` ya no va a sonar: el motor lo tiró."""
        if np is None:
            return
        quedan = self._salida_t < desde
        self._salida_t = self._salida_t[quedan]
        self._salida_f = self._salida_f[quedan]

    def anotar_entrada(self, pcm: bytes, llegada: float):
        """Mete lo que llegó y dice qué es: 'eco', 'otro', 'dudoso' o None."""
        self.otro_ms = 0.0
        if np is None or not len(self._salida_t) or len(pcm) < 2:
            return None
        t, f = _envolvente(pcm, llegada - len(pcm) / 2 / FRECUENCIA)
        quedan = self._entrada_t >= llegada - ECO_SEGUNDOS_GUARDADOS
        self._entrada_t = np.concatenate([self._entrada_t[quedan], t])
        self._entrada_f = np.concatenate([self._entrada_f[quedan], f])
        return self._veredicto()

    def _veredicto(self):
        t = self._entrada_t[-ECO_VENTANAS:]
        oido = self._entrada_f[-ECO_VENTANAS:]
        if len(oido) < OTRO_VENTANAS:
            return None
        retardos = np.asarray(ECO_RETARDOS)
        # Instante de salida que implica cada retardo para cada ventana oída.
        cuando = t[None, :] - retardos[:, None]
        # Busca en toda la envolvente de salida, incluido lo encolado que aún no ha sonado.
        # Acotarla no ayuda: lo caro es la matriz posterior.
        k = np.searchsorted(self._salida_t, cuando, side="right") - 1
        kk = np.clip(k, 0, None)
        hay = (k >= 0) & (cuando - self._salida_t[kk] < ECO_MUESTRAS / FRECUENCIA)
        suyo = np.where(hay, self._salida_f[kk], 0.0)
        en_juego = (suyo >= ECO_NIVEL_MINIMO).any(axis=1)
        if not en_juego.any():
            return None

        # Potencias suavizadas en 60 ms: una sílaba desfasada 10 ms no puede
        # parecer otra voz.
        p_oido = _suavizar(oido * oido)
        p_suyo = _suavizar(suyo * suyo)

        a = np.log1p(np.sqrt(p_oido))
        b = np.log1p(np.sqrt(p_suyo))
        a = a - a.mean()
        b = b - b.mean(axis=1, keepdims=True)
        den = np.sqrt((a * a).sum() * (b * b).sum(axis=1))
        parecido = np.where(en_juego & (den > 0), (b @ a) / np.where(den > 0, den, 1.0), -1.0)
        j = int(np.argmax(parecido))
        if self._retardo is not None:
            # Busca cerca del retraso ya visto, salvo que lejos case mucho mejor: el
            # camino del eco puede cambiar (otra red, el altavoz).
            cerca_del_visto = np.abs(retardos - self._retardo) <= ECO_HOLGURA_RETARDO
            k = int(np.argmax(np.where(cerca_del_visto, parecido, -1.0)))
            if parecido[j] - parecido[k] < ECO_CAMBIO_DE_RETARDO:
                j = k

        # Con poca voz suya la ganancia no es fiable: solo cuenta como sin explicar lo que llega
        # cuando no podía sonar. Su inicio no es otra persona.
        alineado = p_suyo[j]
        fuerte = alineado >= ECO_NIVEL_MINIMO ** 2
        if fuerte.sum() >= 5:
            ganancia = float(np.percentile(p_oido[fuerte] / alineado[fuerte], ECO_PERCENTIL))
            cerca = p_suyo[max(0, j - ECO_VECINOS): j + ECO_VECINOS + 1].max(axis=0)
        else:
            ganancia = ECO_MARGEN_SIN_DATOS
            cerca = p_suyo.max(axis=0)
        # Lo que no explica el eco, con una ventana de holgura a cada lado.
        suelo = (2.0 * max(100.0, float(np.percentile(oido, 10)))) ** 2
        sin_explicar = ((p_oido > ECO_MARGEN * ganancia * cerca + suelo)
                        & (p_oido >= NIVEL_PARA_CORTARLA ** 2))
        self.otro_ms = float(sin_explicar.sum()) * 1000 * ECO_MUESTRAS / FRECUENCIA

        if sin_explicar[-OTRO_VENTANAS:].mean() >= OTRO_PARTE:
            return "otro"
        con_voz = fuerte & (p_oido >= ECO_NIVEL_MINIMO ** 2)
        if (parecido[j] >= ECO_CORRELACION and sin_explicar.mean() < ECO_SIN_EXPLICAR
                and con_voz.sum() >= 5):
            # El retraso solo se fija con media ventana de su voz detrás: al empezar a
            # sonar, lo que casa es el encendido, no su forma.
            if parecido[j] >= ECO_CORRELACION_CLARA and fuerte.sum() >= ECO_VENTANAS // 2:
                self._retardo = float(retardos[j])
            return "eco"
        return "dudoso"


def _por_detras(hacer) -> None:
    """Ejecuta `hacer()` en un hilo sin esperarlo; un fallo no hace ruido.

    Es trabajo adelantado: quien lo necesite lo repite en el momento.
    """
    futuro = asyncio.get_running_loop().run_in_executor(None, hacer)
    futuro.add_done_callback(lambda f: f.cancelled() or f.exception())


# `_reloj` es `ruido.reloj`. El router usa este mismo reloj para las horas de
# la oferta, del descolgado y de la línea: solo así se pueden restar.


def _pausa_tras(texto: str) -> float:
    """El silencio natural después de este trozo, en segundos."""
    final = (texto or "").rstrip()[-1:]
    if final in ".?!…":
        return MS_PAUSA_FRASE / 1000
    if final in ",;:":
        return MS_PAUSA_COMA / 1000
    return 0.0


def _cuentas_nuevas() -> dict:
    """Cuentas nuevas para una llamada; se resumen al colgar (`_resumen`).

    `su_voz` cuenta los paquetes con voz de quien llama que el eco no explica. Los veredictos del
    eco no lo indican.
    """
    return {"adelantadas": 0, "usadas": 0, "tiradas": 0, "eco": 0, "otro": 0,
            "dudoso": 0, "cortes": 0, "huecos": [], "su_voz": 0}


# Centinela para `_le_hablan_encima`: la opinión del detector aún no se ha pedido.
_SIN_MIRAR = object()


# `intensidad`, la fuerza media de un trozo, viene de `core/oido.py`.


# Abrir, relevar y cerrar el oído van en un hilo propio y en fila, fuera de asyncio: un `cerrar()`
# a mitad de una apertura apagaría banderas.
_HILO_DEL_OIDO = ThreadPoolExecutor(max_workers=1, thread_name_prefix="AtlasOidoFila")


def _en_el_hilo_del_oido(hacer, *args) -> asyncio.Future:
    """Encarga `hacer(*args)` a `_HILO_DEL_OIDO` y devuelve su futuro; no espera.
    Un fallo se informa aquí, porque nadie lo espera.

    Quien necesite el oído abierto (`simular`) espera el futuro.
    """
    futuro = asyncio.get_running_loop().run_in_executor(_HILO_DEL_OIDO, hacer, *args)

    def decir_si_fallo(f: asyncio.Future) -> None:
        if f.cancelled() or f.exception() is None:
            return
        e = f.exception()
        print(f"  [!] el oído no pudo {getattr(hacer, '__name__', hacer)}: "
              f"{type(e).__name__}: {e}")

    futuro.add_done_callback(decir_si_fallo)
    return futuro


class Turno:
    """Decide cuándo el otro terminó de hablar.

    Lo cierran las palabras del reconocedor, no el volumen. Sin reconocedor no hay respaldo: un
    turno no se podría contestar.
    """

    def __init__(self, recientes: list | None = None, portero=None):
        self.piezas: list[bytes] = []
        self.recientes: list[float] = recientes if recientes is not None else []
        self.portero = portero
        self.umbral = 0.0  # Solo informativo; no decide el turno.
        self.hablo = False
        self.hablado = 0               # cuántas tandas trajeron palabras
        self.ultimo_sonido = 0.0  # cuándo llegó la última palabra
        self.empezo = 0.0
        self.frase_cerrada = False     # ¿lo transcrito termina en punto?
        self.parcial = ""              # lo que lleva dicho, según el oído
        # Lo que decidió `oir()` con el último paquete; se mira al callarse Atlas
        # (`Atendedora._lo_que_dijeron_encima`).
        self.esta_cerrado = False
        # Lo que Atlas estaba diciendo cuando este turno quedó abierto al callarse
        # ella. Vive en el turno y muere con él (`reiniciar`).
        self.sonaba_encima = ""
        # Cuándo cambió por última vez lo transcrito (reloj del reconocedor).
        self.t_texto = 0.0
        self._palabras = ""
        # Último paquete con voz que no trajo palabras nuevas.
        self.ultima_voz = 0.0
        # Ventana que decidió el cierre, y su motivo, para la línea de cierre.
        self.ventana_ms = 0
        self.cual_ventana = ""

    def reiniciar(self):
        """Empieza un turno nuevo con el mismo oído: la ventana de ruido se conserva."""
        portero = self.portero
        self.__init__(self.recientes, portero)
        if portero:
            portero.reiniciar()

    def oir(self, pcm: bytes, voz=None) -> bool:
        """Mete una tanda de audio. Devuelve True si toca contestar.

        El reloj de silencio corre desde la última palabra.

        `voz`: True si es de quien llama, False si no lo es o es eco, None si decide el nivel.
        """
        self.esta_cerrado = self._toca_contestar(pcm, voz)
        return self.esta_cerrado

    def _sigue_sonando(self) -> bool:
        """La regla del nivel: el último paquete, muy por encima del ruido."""
        return (bool(self.recientes)
                and self.recientes[-1] > self.umbral * VECES_SOBRE_EL_UMBRAL_PARA_SONAR)

    def _toca_contestar(self, pcm: bytes, voz=None) -> bool:
        ahora = time.monotonic()

        # El nivel se mide solo para los logs: no decide nada.
        self.recientes.append(intensidad(pcm))
        if len(self.recientes) > VENTANAS_DE_RUIDO:
            self.recientes.pop(0)
        self.umbral = min(max(min(self.recientes) * VECES_SOBRE_EL_RUIDO,
                              SUELO_ABSOLUTO), TECHO_ABSOLUTO)

        self.piezas.append(pcm)  # Solo para medir la duración.

        if self.portero.oir(pcm):
            # `MS_MAXIMO_ESCUCHANDO` cuenta desde la primera palabra, no desde el primer paquete,
            # para que la respuesta larga de Atlas no lo agote.
            if not self.hablo:
                self.empezo = ahora
            self.hablo = True
            self.hablado += 1
            # Se mide desde la última palabra transcrita: el reconocedor repite el texto con
            # mayúsculas y puntos, y eso no reinicia el reloj.
            try:
                palabras = normalizar_palabras(self.portero.texto())
            except Exception:
                palabras = ""               # el portero de un banco puede no tenerlo
            self.frase_cerrada = getattr(self.portero, "frase_cerrada", False)
            if palabras != self._palabras or not palabras:
                self._palabras = palabras
                palabra = getattr(self.portero, "ultima_palabra", 0.0) or ahora
                self.t_texto = palabra
                self.ultimo_sonido = max(self.ultimo_sonido, palabra)
                return False
            # Sin palabras nuevas no hace falta esperar otro paquete: si la frase ya parece
            # cerrada, el turno puede cerrarse antes.

        if not self.hablo:
            return False                  # aún no ha dicho una palabra

        sigue = voz if voz is not None else self._sigue_sonando()
        if sigue:
            self.ultima_voz = ahora

        self.frase_cerrada = getattr(self.portero, "frase_cerrada", False)
        callado = (ahora - self.ultimo_sonido) * 1000
        pasado = (ahora - self.empezo) * 1000
        # Tres ventanas según el texto, no el volumen: frase colgada, sin empezar y cerrada
        # (contesta ya). Ver `MS_SILENCIO_SI_QUEDO_COLGADA`.
        try:
            dicho = self.portero.texto() or ""
        except Exception:
            dicho = ""                    # el portero de un banco puede no tenerlo
        self.parcial = dicho              # para poder verlo desde fuera
        # Las ventanas de silencio salen de las constantes del módulo, sin copias locales: un
        # cambio en ellas llega aquí igual.
        tope, self.cual_ventana = ventana_segun_lo_dicho(
            dicho, self.frase_cerrada, ms_colgada=MS_SILENCIO_SI_QUEDO_COLGADA,
            ms_cerrada=MS_SILENCIO_SI_LA_FRASE_CERRÓ, ms_normal=MS_SILENCIO_COMO_MUCHO)
        self.ventana_ms = tope
        if pasado >= MS_MAXIMO_ESCUCHANDO:
            self.cual_ventana = "tope"
            return True
        if callado < tope:
            return False

        # No cierra mientras entre voz. El nivel solo retrasa el cierre hasta `MS_TECHO_CON_VOZ`;
        # `voz`, si viene, manda.
        if sigue and callado < MS_TECHO_CON_VOZ:
            return False
        # Habla tras la última palabra transcrita aún sin transcribir: se le da el tiempo del texto
        # para que una pausa corta no cierre el turno.
        if (self.ultima_voz > self.ultimo_sonido + SEGUNDOS_VOZ_TRAS_EL_TEXTO
                and ahora - self.ultima_voz < SEGUNDOS_TEXTO_DE_CAMINO
                and callado < MS_TECHO_CON_VOZ):
            return False
        if sigue:
            self.cual_ventana += ", techo con voz"
        return True

    def lo_dicho(self) -> bytes:
        return b"".join(self.piezas)


class Atendedora:
    def __init__(self, llamar_a: str = "", cerebro=None):
        self.llamar_a = llamar_a  # Si se indica, llama en vez de esperar.
        # Sin chat, la cabeza empieza en blanco y no lee ni escribe historial.
        # Para usar una con historial, se pasa en `cerebro`.
        self.cerebro = cerebro if cerebro is not None else Cerebro()
        self.puente = None
        self.portero = OidoGoogle()
        self.turno = Turno(portero=self.portero)
        self.hablando = False
        self.en_llamada = False
        self.oido_total = 0          # bytes de audio que han llegado del otro
        # Bytes recibidos sin que el reconocedor saque palabras; se pone a cero al entender algo.
        # No es `oido_total`: el aviso de no entender usa este.
        self.oido_sin_entender = 0
        # Última disculpa dicha, para no repetirla dos veces seguidas.
        # Se vacía en cuanto el modelo responde de verdad.
        self.ultima_disculpa = ""
        # Detector de voz propio de esta llamada, para el barge-in (ver `_le_hablan_encima`).
        # Cuántos paquetes seguidos llevan voz encima de la de la respuesta.
        self._oreja_de_corte = None
        self._oreja_cargando = False
        self._paquetes_encima = 0
        # Respuesta adelantada de este turno (ver `_quiza_adelantar`) y cuántas se han pedido en
        # él.
        self._borrador = None
        self._borradores_del_turno = 0
        # Hasta cuándo tiene voz encolada la salida del motor (`_anotar_en_la_boca`).
        # Trozos de la voz actual: (empieza, dura, texto, silencio_delante).
        self._boca_hasta = 0.0
        self._sonando: list = []
        # Se activa al cortar la voz actual (saludo o respuesta).
        # Cada voz tiene el suyo: una cortada que aún se vacía no espera a la siguiente.
        self._cortada = asyncio.Event()
        self._hablando_el_saludo = False
        # Texto transcrito al empezar a sonar la voz actual (`_anotar_lo_oido_al_sonar`); None
        # mientras no ha sonado. Lo único seguro que no es eco.
        self._oido_al_sonar = None
        #: Cuándo acabó de sonar su última voz (filtro de asentimientos).
        self._ella_acabo = 0.0
        # Lo que salió por la boca, para reconocer su eco en lo que entra.
        # Veredicto de cada paquete: (llegada, veredicto).
        self._eco = _ReferenciaDeEco()
        self._veredictos: deque = deque(maxlen=VEREDICTOS_GUARDADOS)
        # Respuestas seguidas a algo dicho encima de ella (ver `ENCIMA_SEGUIDAS`).
        self._encima_seguidas = 0
        self._cuentas = _cuentas_nuevas()
        # Marca si la cortaron a media frase.
        # `contestar_a_lo_oido` no debe dormir el audio que ya no sonará
        # ni borrar el turno de quien habla ahora.
        self._me_cortaron = False
        # Respuestas en vuelo, en conjunto: `_contestar_ya` puede estar lanzada al volver a
        # llamarse. Solo `fin` las cancela (ver `_me_cortaron`).
        self._respondiendo: set = set()
        self.ultimo_parte = 0.0
        self.ultimo_aviso_sorda = 0.0
        self.intentos = 0
        self.remarcando = False
        self.ultimo_parcial_mostrado = ""   # para no repetir el mismo parcial
        self.venia_hablando = False         # para avisar solo al arrancar el turno
        self.ultimo_nivel = 0.0             # cuándo se enseñó el nivel por última vez
        self.ultimo_contestado = ""         # contra el turno gemelo (ver `_es_rebote`)
        self.cuando_contesto = 0.0
        self.saliente = False        # ¿la llamada la hacemos nosotros?
        self.linea = False           # el motor ya pide voz
        self.contesto = False        # alguien descolgó de verdad
        self.saludado = False        # el saludo se da una vez
        # Resumen para quien lanzó la llamada. Lo deja `_dejar_el_parte` en `cerebro.parte` al
        # colgar; `_al_descolgar` lo pone a cero.
        self._t_descolgo = 0.0
        self._t_saludo = 0.0
        self._saludo_dicho = ""
        self._sin_contestar: list = []
        # Si el otro tiene el micrófono cerrado. Lo indica WhatsApp (`mute_v2`): el nivel de audio
        # puede engañar.
        self.otro_en_mute = False
        self.le_suena = False  # Llega `<preaccept>` cuando al otro le suena la llamada.
        self.medio = False           # el motor dio la línea por buena (`medio_listo`)
        self._espera_de_medio = None # red de seguridad por si no se confirma
        self._vigilante = None       # vigila una saliente que no dice nada

        # Orden al motor de audio: por `enviar_al_motor` si está puesto (corrutina `async (mensaje:
        # dict)`), si no por la entrada del proceso.
        self.enviar_al_motor = None

    async def mandar(self, mensaje: dict):
        if self.enviar_al_motor is not None:
            await self.enviar_al_motor(mensaje)
            return
        if not self.puente or self.puente.stdin.is_closing():
            return
        self.puente.stdin.write((json.dumps(mensaje) + "\n").encode("utf-8"))
        await self.puente.stdin.drain()

    def _le_hablan_encima(self, pcm: bytes, veredicto=None, humana=_SIN_MIRAR) -> bool:
        """Decide si le hablan encima a Atlas.

        Con `veredicto`: `MS_OTRO_PARA_CORTAR` no explicado por su eco y `PALABRAS_PARA_CORTAR`
        palabras ajenas. Sin él: palabras, o nivel sobre `NIVEL_PARA_CORTARLA` con voz.
        """
        if not CORTAR_SI_HABLAN_ENCIMA:
            return False
        if getattr(self, "_hablando_el_saludo", False) and not getattr(self, "_sonando", None):
            # Durante el saludo, lo oído («¿aló?») no es interrupción: no corta.
            # `_lo_que_dijeron_encima` lo recoge tras el saludo.
            return False
        if veredicto is not None:
            palabras, urge = self._palabras_ajenas()
            # Con un «espera» basta la mitad del umbral, porque quien lo dice quiere que
            # calle. Con solo eco no se alcanza ni eso (ver `_ReferenciaDeEco.otro_ms`).
            umbral = MS_OTRO_PARA_CORTAR / 2 if urge else MS_OTRO_PARA_CORTAR
            return palabras >= PALABRAS_PARA_CORTAR and self._eco.otro_ms >= umbral
        if self._hay_palabras_encima():
            return True
        if intensidad(pcm) < NIVEL_PARA_CORTARLA:
            self._paquetes_encima = 0
            return False
        if (humana is _SIN_MIRAR and self._oreja_de_corte is None
                and not self._oreja_cargando):
            try:
                from core.vad import DetectorDeVoz
                # Cada fuente tiene su detector: el modelo es recurrente y no se puede compartir.
                # Sin `preparar()` no está cargado y `hay_voz` devuelve None.
                d = DetectorDeVoz()
                d.preparar()
                self._oreja_de_corte = d if d.listo else False
            except Exception:
                self._oreja_de_corte = False
        # Sin detector no se corta: el nivel solo no distingue la voz de quien
        # llama del eco de Atlas, y fallar la dejaría muda a media frase.
        if not self._oreja_de_corte:
            return False
        if humana is _SIN_MIRAR:
            try:
                humana = self._oreja_de_corte.hay_voz(pcm)
            except Exception:
                return False
        if humana is not True:
            self._paquetes_encima = 0
            return False
        self._paquetes_encima += 1
        return self._paquetes_encima >= PAQUETES_PARA_CORTARLA

    def _hay_palabras_encima(self) -> bool:
        """Hay palabras de quien llama mientras Atlas habla; no espera a `PAQUETES_PARA_CORTARLA`.

        Va tras el interruptor: el eco de Atlas también se transcribe. No anota el rebote: haría
        repetido el turno real.
        """
        if not self.turno.hablo:
            return False
        texto = (self.portero.texto() or "").strip()
        empezo = getattr(self.turno, "empezo", 0.0)
        return bool(texto) and not self._es_rebote(texto, anotar=False, desde=empezo)

    def _palabras_ajenas(self) -> tuple:
        """Devuelve (palabras, si alguna pide que calle) de quien llama, sin el eco de Atlas. Una de
        `INTERRUPCIONES` cuenta por dos: quien dice «espera» quiere que calle.
        """
        if not self.turno.hablo:
            return 0, False
        texto = (self.portero.texto() or "").strip()
        empezo = getattr(self.turno, "empezo", 0.0)
        if (not texto or self._es_rebote(texto, anotar=False, desde=empezo)
                or self._es_su_voz(texto, self._lo_que_va_diciendo(),
                                   self._veredicto_del_turno())):
            return 0, False
        palabras = normalizar_palabras(texto).split()
        urgentes = sum(p in INTERRUPCIONES for p in palabras)
        return len(palabras) + urgentes, urgentes > 0

    def _voz_del_paquete(self, pcm: bytes, veredicto) -> tuple:
        """Devuelve (voz, humana) de este paquete.

        Con su voz o su eco en la línea decide la comparación con lo dicho (el detector oye
        también su eco). Si no, el detector, que debe recibir todo el audio.
        """
        oreja = self._oreja_de_corte
        humana = oreja.hay_voz(pcm) if oreja else None
        # Cuenta lo que el detector oye y la guardia no atribuye a Atlas. Con su voz o eco en el
        # aire solo cuenta el veredicto «otro».
        if veredicto == "otro" or (
                veredicto is None and humana is True
                and time.monotonic() >= getattr(self, "_boca_hasta", 0.0) + ECO_RETARDOS[-1]):
            self._cuentas["su_voz"] = self._cuentas.get("su_voz", 0) + 1
        if veredicto is None:
            return humana, humana
        self._cuentas[veredicto] += 1
        self._veredictos.append((time.monotonic(), veredicto))
        return {"eco": False, "otro": True}.get(veredicto), humana

    def _veredicto_del_turno(self):
        """Veredicto de la guardia del eco para las palabras del turno; se consulta al cerrar, no
        mientras llegan. El texto va detrás de la voz: lo dicho al final no tendría con qué
        compararse.
        """
        t = self.turno
        if not t.hablo:
            return None
        desde = t.empezo - SEGUNDOS_DE_VOZ_ANTES_DEL_TEXTO
        hasta = max(t.t_texto, t.empezo)
        cuenta: dict = {}
        for cuando, v in self._veredictos:
            if desde <= cuando <= hasta:
                cuenta[v] = cuenta.get(v, 0) + 1
        if not cuenta:
            return None
        if cuenta.get("otro", 0) * SEGUNDOS_POR_PAQUETE * 1000 >= MS_OTRO_PARA_CORTAR:
            return "otro"
        return "eco" if cuenta.get("eco", 0) > cuenta.get("dudoso", 0) else "dudoso"

    def _es_su_voz(self, texto: str, dicho: str, veredicto=None) -> bool:
        """Decide si lo oído es eco de Atlas. Con veredicto «otro» no lo es; frase exacta, siempre
        (`_es_eco`); si no, mandan las palabras: media escasa si el sonido lo explica su voz,
        casi todas si no.
        """
        if not dicho or not texto or veredicto == "otro":
            return False
        if _es_eco(texto, dicho):
            return True
        parte = _cuanto_es_suyo(texto, dicho)
        return parte >= (0.4 if veredicto == "eco" else 0.7)

    def _empezo_antes_de_su_voz(self) -> bool:
        """Dice si las palabras del turno llegaron antes de que sonara la voz de Atlas, y entonces
        no son su eco.

        Mira la llegada de la primera palabra: así solo dice que sí cuando es seguro.
        """
        t = getattr(self, "turno", None)
        sonando = getattr(self, "_sonando", None)
        if t is None or not t.hablo or not sonando:
            return False
        inicio, _dura, _texto, silencio = sonando[0]
        return t.empezo < inicio + silencio

    def _anotar_lo_oido_al_sonar(self, ahora: float) -> None:
        """Guarda lo transcrito cuando empieza a sonar la voz de Atlas, una vez por voz
        (`_empezar_a_hablar` lo devuelve a None).

        Es lo único seguro de un turno que no es su eco: el eco vuelve después.
        """
        sonando = getattr(self, "_sonando", None)
        if not sonando or getattr(self, "_oido_al_sonar", None) is not None:
            return
        inicio, _dura, _texto, silencio = sonando[0]
        if ahora < inicio + silencio:
            return
        t, portero = getattr(self, "turno", None), getattr(self, "portero", None)
        self._oido_al_sonar = (" ".join((portero.texto() or "").split())
                               if t is not None and t.hablo and portero is not None else "")

    def _partir_lo_de_antes(self, texto: str) -> tuple:
        """Parte `texto` en (lo dicho antes de su voz, lo posterior).

        Solo protege lo transcrito al empezar a sonar (`_oido_al_sonar`); lo demás va por la
        guardia del eco. Sin voz de Atlas, todo es de antes.
        """
        if not texto or not self._empezo_antes_de_su_voz():
            return "", texto
        previo = getattr(self, "_oido_al_sonar", None)
        if previo is None:
            inicio, _dura, _texto, silencio = self._sonando[0]
            # Sin paquetes desde que empezó a sonar no se sabe qué era de antes: todo pasa
            # por la guardia del eco.
            return (texto, "") if time.monotonic() < inicio + silencio else ("", texto)
        n = len(previo.split())
        if not n:
            return "", texto
        palabras = texto.split()
        return " ".join(palabras[:n]), " ".join(palabras[n:])

    def _quitar_lo_suyo(self, texto: str, dicho: str, veredicto=None) -> tuple:
        """Devuelve (lo dicho por quien llama, si todo era eco) de un turno.

        Lo anterior a su voz se conserva (`_partir_lo_de_antes`); de lo demás se quita el eco, o
        se descarta si es todo eco.
        """
        previo, resto = self._partir_lo_de_antes(texto)
        if resto and self._es_su_voz(resto, dicho, veredicto):
            if not previo:
                return "", True
            charla(f'  (se le quitó su eco de detrás: "{texto}" -> "{previo}")')
            resto = ""
        elif resto:
            resto = self._quitar_su_eco(resto, dicho)
        return " ".join(x for x in (previo, resto) if x), False

    def _quitar_su_eco(self, texto: str, dicho: str) -> str:
        """Devuelve `texto` sin el eco de Atlas delante, y deja constancia en el log de lo quitado.
        """
        resto = _sin_su_eco(texto, dicho)
        if resto != texto:
            charla(f'  (se le quitó su eco de delante: "{texto}" -> "{resto}")')
        return resto

    def _es_asentimiento_de_fondo(self, texto: str, cuando: float,
                                  fin_de_ella: float, lo_dicho: str = "",
                                  saludo: bool = False) -> bool:
        """Asentimiento de fondo, sin contestar: hasta tres palabras de `ASENTIMIENTOS` antes de
        `MS_COLA_RESPONDIBLE`. No si ella preguntó. Sí «¿aló?»/«hola» sobre el saludo, y siempre
        `SOLO_ACOMPANAN`.
        """
        palabras = normalizar_palabras(texto).split()
        if not palabras or len(palabras) > 3:
            return False
        if (saludo and lo_dicho.rstrip().endswith("?")
                and all(p in ASENTIMIENTOS or p in SALUDOS_SUELTOS for p in palabras)):
            return True
        if not all(p in ASENTIMIENTOS for p in palabras):
            return False
        if cuando >= fin_de_ella - MS_COLA_RESPONDIBLE / 1000:
            return False
        if (any(p not in SOLO_ACOMPANAN for p in palabras)
                and "?" in self._lo_que_se_oyo(cuando)):
            return False
        return True

    def _hay_palabras_sin_contestar(self) -> bool:
        """Dice si hay algo transcrito sin contestar. Lo consulta el colgar de una despedida: en el
        respiro entre vaciar la boca y colgar cabe una frase de quien llama.
        """
        return bool(self.portero and (self.portero.texto() or "").strip())

    def _lo_que_va_diciendo(self) -> str:
        """El texto de lo que ya salió hacia la boca en la voz de ahora."""
        return " ".join(t for _, _, t, _ in self._sonando if t)

    def _lo_que_dijeron_encima(self, lo_dicho: str, saludo: bool = False) -> None:
        """Atlas acaba de callarse: si le hablaron mientras tanto, se contesta tras
        `MS_PAUSA_TRAS_ELLA`, o el turno queda abierto si lo dicho sigue.

        Lo oído que sea trozo de `lo_dicho` es eco y no se contesta.
        """
        self._ella_acabo = time.monotonic()
        if not self.turno.hablo:
            self.turno.reiniciar()
            return
        texto = (self.portero.texto() or "").strip()
        if self._encima_seguidas >= ENCIMA_SEGUIDAS:
            # Freno tras varias respuestas seguidas a lo dicho encima: el turno espera su silencio.
            # Si era eco de Atlas, deja de crecer al callar ella.
            self.turno.sonaba_encima = lo_dicho
            self.turno.ultimo_sonido = time.monotonic()
            self.turno.esta_cerrado = False
            return
        if not (texto and self.turno.esta_cerrado):
            # Lo cierra `atender_mensaje`, que puede ser eco de Atlas al callar. Lo adelantado se
            # conserva hasta ese cierre, que lo confirma o no.
            self.turno.sonaba_encima = lo_dicho
            return
        cuando = self.turno.t_texto
        empezo = getattr(self.turno, "empezo", 0.0)  # Rebote del turno anterior; lo borra `_turno_nuevo`.
        veredicto = self._veredicto_del_turno()
        # Lo dicho antes de que sonara la voz de Atlas no es su eco; lo de después puede
        # serlo. `_turno_nuevo` borra `empezo`.
        resto, todo_suyo = self._quitar_lo_suyo(texto, lo_dicho, veredicto)
        borrador = self._tomar_borrador()
        # El texto ya está leído: `reiniciar()` vacía también al portero.
        self._turno_nuevo()
        if todo_suyo:
            motivo = "su propia voz de vuelta"
        else:
            # Si es solo en parte eco, se quita la parte de Atlas. `_es_su_voz` mira el turno
            # entero.
            if not resto:
                motivo = "solo era su eco"
            elif self._es_asentimiento_de_fondo(resto, cuando, self._ella_acabo,
                                                lo_dicho, saludo):
                motivo = "acompañaba, no pedía la palabra"
                # Lo dicho no se contesta, pero se apunta: quien hizo la llamada debe saber que
                # habló si cuelga sin más.
                self._apuntar_sin_contestar(resto)
            elif self._es_rebote(resto, desde=empezo):
                motivo = "rebote del turno anterior"
            else:
                charla(f'  [full-duplex] le hablaron mientras hablaba: "{resto}"')
                self._encima_seguidas += 1
                self._contestar_ya(resto, borrador, MS_PAUSA_TRAS_ELLA / 1000)
                return
        charla(f'  ({motivo}: "{texto}")')
        self._tirar_borrador(borrador, motivo)

    def _turno_nuevo(self) -> None:
        """Turno cerrado: el oído y sus cuentas vuelven a empezar."""
        self.ultimo_aviso_sorda = 0.0
        self.oido_sin_entender = 0
        self.ultimo_parcial_mostrado = ""
        self.venia_hablando = False
        self._borradores_del_turno = 0
        self.turno.reiniciar()

    def _quiza_adelantar(self, voz, humana=None) -> None:
        """Prepara la respuesta si la frase parece acabada: `MS_ADELANTO` quieto, más si queda
        colgado.

        No con su voz en el paquete, ni en rebote o eco. El cierre suelta el borrador si es para
        esa frase.
        """
        adelantar = getattr(self.cerebro, "adelantar", None)
        if not ADELANTAR or not self.turno.hablo or adelantar is None:
            return
        texto = (self.portero.texto() or "").strip()
        if not texto or (self._borrador is not None and self._borrador.mismo_texto(texto)):
            return
        if self._borradores_del_turno >= BORRADORES_POR_TURNO:
            return
        # Mientras Atlas habla no se adelanta: sería media frase. Su voz da «dudoso» en la guardia
        # y el nivel no sirve, así que decide el detector (`humana`).
        if voz is True:
            return
        if voz is None and (humana if self.hablando else self.turno._sigue_sonando()):
            return
        if not self._texto_asentado(texto):
            return
        if self.hablando:
            pendiente = self._pendiente_para_adelantar_encima(texto)
            if pendiente is None:
                return
            encima = True
        else:
            if self._es_rebote(texto, anotar=False):
                return
            encima = bool(self.turno.sonaba_encima)
            if encima and self._es_su_voz(texto, self.turno.sonaba_encima,
                                          self._veredicto_del_turno()):
                return
            pendiente = ()
        self._tirar_borrador(self._tomar_borrador(), "la frase siguió")
        self._borrador = adelantar(texto, pendiente, encima)
        self._borradores_del_turno += 1
        self._cuentas["adelantadas"] += 1

    def _texto_asentado(self, texto: str) -> bool:
        """Indica si el texto lleva quieto el tiempo necesario para adelantar la respuesta."""
        if frase_colgada(texto):
            espera = MS_ADELANTO_COLGADA
        elif self.hablando:
            espera = MS_ADELANTO_ENCIMA
        else:
            espera = MS_ADELANTO
        return (time.monotonic() - self.turno.t_texto) * 1000 >= espera

    def _pendiente_para_adelantar_encima(self, texto: str):
        """Lo que añadir para pensar ya la respuesta mientras ella habla, o None.

        No debe ser eco ni asentimiento sin contestar, el freno no debe haber saltado y lo de
        Atlas debe estar entero. Soltarlo espera al cierre.
        """
        if self._encima_seguidas >= ENCIMA_SEGUIDAS:
            return None
        # No se piensa el final repetido de lo que se acaba de contestar: no se va a
        # contestar (ver `_es_rebote`).
        if self._es_rebote(texto, anotar=False, desde=getattr(self.turno, "empezo", 0.0)):
            return None
        dicho = self._lo_que_va_diciendo()
        if self._es_su_voz(texto, dicho, self._veredicto_del_turno()):
            return None
        if self._es_asentimiento_de_fondo(texto, self.turno.t_texto, self._boca_hasta,
                                          dicho, self._hablando_el_saludo):
            return None
        if self._hablando_el_saludo:
            return ()                     # el saludo no va en la conversación
        en_curso = getattr(self.cerebro, "en_curso", None)
        if en_curso is None or not en_curso.texto_listo:
            return None
        return self.cerebro._turnos_de_la_respuesta(
            self.cerebro.ultimo_oido, en_curso.texto_para_apuntar())

    def _tomar_borrador(self):
        # Se lee con `getattr`: la Atendedora puede llegar sin pasar por `__init__`,
        # con `entra` y `fin` directos.
        borrador = getattr(self, "_borrador", None)
        self._borrador = None
        return borrador

    def _tirar_borrador(self, borrador, motivo: str) -> None:
        if borrador is not None:
            borrador.descartar(motivo)
            self._cuentas["tiradas"] += 1

    def _contestar_ya(self, texto: str, borrador, pausa: float) -> None:
        """Contesta `texto`, con el borrador adelantado si sirve.

        Marca `hablando` aquí, no en la tarea: entre crearla y arrancar entrarían paquetes por
        callada.
        """
        self.hablando = True
        tarea = asyncio.create_task(
            self.contestar_a_lo_oido(texto, borrador, pausa))
        self._respondiendo.add(tarea)
        # Se quita del conjunto al terminar; si no, `fin` recorrería tareas muertas.
        tarea.add_done_callback(self._respondiendo.discard)

    def _empezar_a_hablar(self) -> asyncio.Event:
        """Voz nueva (saludo o respuesta). Devuelve su señal de corte."""
        cortada = asyncio.Event()
        self._cortada = cortada
        self._sonando = []
        self._oido_al_sonar = None
        self._me_cortaron = False
        self._paquetes_encima = 0
        self.hablando = True
        return cortada

    def _anotar_en_la_boca(self, pcm: bytes, texto: str, silencio: float) -> None:
        """Registra en el reloj de la boca lo que sale hacia el motor.

        La boca de Go es una cola: si se vacía, hay silencio hasta el siguiente tic de 60 ms.
        Restar la síntesis del total ignora esos huecos.
        """
        inicio = max(time.monotonic() + SEGUNDOS_HASTA_LA_BOCA, self._boca_hasta)
        dura = len(pcm) / 2 / FRECUENCIA
        self._boca_hasta = inicio + dura
        self._sonando.append((inicio, dura, texto, silencio))
        self._eco.anotar_salida(pcm, inicio)

    async def _esperar_a_que_calle(self, cortada: asyncio.Event = None) -> None:
        """Hasta que la boca acabe lo encolado, o hasta que corten esta voz."""
        cortada = cortada if cortada is not None else self._cortada
        while not cortada.is_set():
            queda = self._boca_hasta - time.monotonic()
            if queda <= 0:
                return
            try:
                await asyncio.wait_for(cortada.wait(), queda)
            except asyncio.TimeoutError:
                pass

    def _lo_que_se_oyo(self, hasta: float) -> str:
        """Texto de la voz actual que llegó a sonar hasta `hasta`.

        Los trozos enteros que ya sonaron y, del que sonaba, la parte que le toca por tiempo,
        cortada en la última palabra entera.
        """
        partes = []
        for inicio, dura, texto, silencio in self._sonando:
            empieza, acaba = inicio + silencio, inicio + dura
            if hasta >= acaba:
                partes.append(texto)
                continue
            if hasta > empieza and texto and acaba > empieza:
                n = int(len(texto) * (hasta - empieza) / (acaba - empieza))
                trozo = texto[:n]
                if n < len(texto) and not texto[n].isspace():
                    trozo = trozo[: trozo.rfind(" ")] if " " in trozo else ""
                partes.append(trozo)
            break
        return " ".join(p.strip() for p in partes if p and p.strip())

    async def _callarse_y_escuchar(self) -> None:
        """Corta la voz de Atlas y deja el turno abierto.

        Hacen falta `Borrador.cortar` y la orden `callar`: sin esta, por la línea se siguen
        oyendo los segundos ya enviados. El turno no se reinicia.
        """
        ahora = time.monotonic()
        oido = self._lo_que_se_oyo(ahora)
        self._paquetes_encima = 0
        self._me_cortaron = True
        self.hablando = False
        self._cortada.set()
        self._boca_hasta = ahora
        self._eco.callar(ahora)
        self._cuentas["cortes"] += 1
        print(f"  {_reloj()} >>> te oigo; me callo")
        en_curso = getattr(self.cerebro, "en_curso", None)
        if en_curso is not None and not self._hablando_el_saludo:
            en_curso.cortar(oido)
        # Cortada en mitad de una despedida no se cuelga. El temporizador se arma al generar el
        # último trozo, no al acabar de sonar.
        no_colgar = getattr(self.cerebro, "_no_colgar", None)
        if callable(no_colgar) and no_colgar():
            print("  [llamada] la cortaron despidiéndose: no se cuelga")
        try:
            await self.mandar({"t": "callar"})
        except Exception:
            pass

    async def decir_pcm(self, pcm: bytes, texto: str = "", silencio: float = 0.0):
        """Manda voz al motor; `silencio` son segundos mudos delante. Es la única puerta: con la
        línea cerrada no sale nada.

        Cancelar no basta: el `finally` de la respuesta puede disculparse con la llamada muerta.
        """
        if not self.en_llamada:
            return
        if pcm:
            if silencio > 0:
                # `bytes(n)` son n ceros: silencio de 16 bits, sin escapes.
                pcm = bytes(2 * int(FRECUENCIA * silencio)) + pcm
            self._anotar_en_la_boca(pcm, texto, silencio)
            charla(f"  [voz->motor] despachando {len(pcm)} bytes de PCM al motor...")
            await self.mandar({"t": "decir", "pcm": _b64(pcm)})

    async def contestar_a_lo_oido(self, texto: str, borrador=None, pausa: float = 0.0):
        """Contesta a lo dicho y manda la voz según sale: cada trozo va a la línea al sintetizarse.

        `borrador` es la respuesta adelantada; la cabeza decide si vale. `pausa` es el silencio
        antes del primer trozo.
        """
        cortada = self._empezar_a_hablar()
        print(f'  {_reloj()} DICE   > "{texto}"')
        t0 = time.perf_counter()
        total = 0
        t_primero = None
        ella_acabo = self._boca_hasta
        hueco = None
        anterior = None
        self.cerebro.hasta_que_suene = lambda: self._esperar_a_que_calle(cortada)
        # Indica si alguien está a media frase: `CabezaDeLlamada._colgar` lo mira antes
        # de cortar una despedida.
        self.cerebro.aun_hay_palabras = self._hay_palabras_sin_contestar
        try:
            respuesta = (self.cerebro.responder(texto, borrador) if borrador is not None
                         else self.cerebro.responder(texto))
            async for pcm in respuesta:
                if cortada.is_set():
                    # Cortada la voz no se manda más, pero el generador se vacía para apuntar lo
                    # oído.
                    continue
                trozo = getattr(getattr(self.cerebro, "en_curso", None),
                                "texto_del_ultimo", "")
                objetivo = pausa if anterior is None else _pausa_tras(anterior)
                silencio = max(0.0, objetivo - max(0.0, time.monotonic() - self._boca_hasta))
                if t_primero is None:
                    t_primero = time.perf_counter() - t0
                total += len(pcm)
                await self.decir_pcm(pcm, trozo, silencio)
                if anterior is None and pausa:
                    inicio, _, _, delante = self._sonando[-1]
                    hueco = inicio + delante - ella_acabo
                anterior = trozo
            if self.cerebro.ultimo_dicho:
                print(f"  {_reloj()} ATLAS > {self.cerebro.ultimo_dicho}")
        except Exception as e:
            print(f"  [!] el cerebro falló: {e}")
        finally:
            dicho = self.cerebro.ultimo_dicho
            if borrador is not None:
                # Se cuentan por `confirmado`, no por `adelanto`: una adelantada que sonó y falló
                # contaría como tirada.
                cual = "usadas" if borrador.confirmado else "tiradas"
                self._cuentas[cual] += 1
            if not total and cortada.is_set():
                pass  # Nada que disculpar si calló antes de la primera palabra.
            elif not total:
                # Ni una palabra. Callarse no es opción por teléfono: el
                # silencio se lee como que se cortó, y cuelgan.
                cual = (PERDIDA if texto else MULETILLA)
                # Si la disculpa sería la misma que la vez anterior, se usa `INSISTE`: una frase
                # enlatada repetida delata a una máquina. Ver `INSISTE` en `llamadas.py`.
                if cual == self.ultima_disculpa:
                    cual = INSISTE
                self.ultima_disculpa = cual
                # `cual` se fija aquí y no en la rama «sí contestó»: allí no existe, y el turno
                # fallaría con `UnboundLocalError`.
                pcm = self.cerebro.pcm_de(cual)
                if pcm:
                    print(f"  {_reloj()} ATLAS > {cual}")
                    await self.decir_pcm(pcm, cual)
                    total = len(pcm)
                    dicho = cual
            else:
                # Al contestar de verdad se reinicia `ultima_disculpa`; si no, un tropiezo
                # haría raras las disculpas del resto de la llamada.
                self.ultima_disculpa = ""

            t_1a_palabra = t_primero if t_primero is not None else (time.perf_counter() - t0)
            pensar = self.cerebro.demora_pensar
            # Tiempos desde que se decidió contestar. Con respuesta adelantada, pensar y sintetizar
            # salen en cero; `adelantada` dice cuánto antes empezó.
            primera_voz = getattr(self.cerebro, "demora_1a_voz", 0.0) or t_1a_palabra
            sintetizar = max(0.0, primera_voz - pensar)
            duracion_audio = total / 2 / FRECUENCIA
            adelanto = getattr(self.cerebro, "adelanto", 0.0)
            extra = f" · adelantada {adelanto * 1000:.0f} ms" if adelanto else ""
            if hueco is not None:
                extra += f" · hueco tras ella {hueco * 1000:.0f} ms"
                self._cuentas["huecos"].append(hueco)
            print(f"          motor: {self.cerebro.oido.ultimo_modelo} en tiempo real")
            print(f"  {_reloj()} pensar {pensar:.2f}s · sintetizar {sintetizar:.2f}s"
                  f" · 1a voz: {primera_voz:.2f}s · habló {duracion_audio:.1f}s{extra}")
            # Espera a que la boca acabe de verdad (ver `_anotar_en_la_boca`).
            await self._esperar_a_que_calle(cortada)
            # Si ya hay otra voz, esta no toca el estado: una respuesta cortada que termina
            # de vaciarse no puede dar por callada a la siguiente.
            if self._cortada is cortada:
                self.hablando = False
                # Si la cortaron, el turno no se reinicia: `reiniciar()` borraría lo oído, y en
                # un barge-in eso es justo lo que la persona está diciendo ahora.
                if not cortada.is_set():
                    self._lo_que_dijeron_encima(dicho)

    async def atender_mensaje(self, m: dict):
        tipo = m.get("t")

        if tipo == "listo":
            print(f"  Vinculado como {m.get('numero','')}")
            print("\n" + "=" * 62)
            if self.llamar_a:
                print(f"  ATLAS VA A LLAMAR A {self.llamar_a}")
                print("=" * 62 + "\n")
                self.intentos = 0
                await self.mandar({"t": "llamar", "numero": self.llamar_a})
            else:
                print("  ATLAS ESTÁ ESPERANDO LLAMADAS.")
                print("  Deja sonar el teléfono: si contestas ahí, esto se apaga.")
                print("=" * 62 + "\n")

        elif tipo == "entra":
            quien = m.get("nombre") or m.get("de", "")

            # Idempotente por persona: un `entra` repetido de la misma llamada no hace nada.
            # Rehacerlo reabriría el oído y recargaría el historial.
            if self.en_llamada and getattr(self, "_quien_llama", None) == quien:
                charla(f"  >>> (la llamada de {quien} ya estaba montada)")
                return
            self._quien_llama = quien

            print(f"  >>> LLAMA {quien}")
            self.saliente = False
            self.en_llamada = True
            self.oido_total = 0
            self.linea = self.contesto = self.saludado = False
            self.otro_en_mute = False        # otra llamada, otro microfono
            # Llamada nueva: el oído se abre desde cero, otra persona trae otro ruido.
            # No se espera a que abra: el saludo no debe aguardar.
            if self.portero:
                _en_el_hilo_del_oido(self.portero.abrir)
            self._tirar_borrador(self._tomar_borrador(), "llamada nueva")
            self.turno = Turno(portero=self.portero)
            # No usar `turnos.clear()` a secas: borraría lo recién cargado.
            # Sin chat_id la llamada empieza en blanco.
            if not self.cerebro.cargar_historial():
                self.cerebro.turnos.clear()
            self._al_descolgar()

        elif tipo == "llamando":
            print(f"  >>> LLAMANDO a {m.get('a','')} ({m.get('aparatos',0)} aparato(s))")
            self.saliente = True
            self.en_llamada = True
            self.oido_total = 0
            self.linea = self.contesto = self.saludado = False
            self.otro_en_mute = False        # otra llamada, otro microfono
            self.le_suena = False
            self.medio = False
            self._vigilar_la_saliente()
            # Llamada nueva: el oído se abre desde cero, sin esperar, como en `entra`.
            # El umbral no se hereda entre llamadas, porque otra persona trae otro ruido.
            if self.portero:
                _en_el_hilo_del_oido(self.portero.abrir)
            self._tirar_borrador(self._tomar_borrador(), "llamada nueva")
            self.turno = Turno(portero=self.portero)
            # No usar `turnos.clear()` a secas: borraría lo recién cargado.
            # Sin chat_id la llamada empieza en blanco.
            if not self.cerebro.cargar_historial():
                self.cerebro.turnos.clear()
            self._al_descolgar()

        elif tipo == "contestada":
            charla(f"  >>> CONTESTADA (acceptCall con {m.get('argumentos')} argumentos)")
            self._descolgaron()
            asyncio.create_task(self._saludar_si_toca())

        elif tipo == "linea_abierta":
            charla("  >>> el motor ya pide voz")
            self.en_llamada = True
            self.linea = True
            asyncio.create_task(self._saludar_si_toca())

        elif tipo == "oigo":
            import base64
            pcm = base64.b64decode(m["pcm"])
            # Se cuenta siempre: es la única señal en vivo de audio del otro lado.
            # No abre la línea; eso lo dice el motor con `linea_abierta`.
            self.oido_total += len(pcm)
            # `oido_sin_entender` se cuenta más abajo, junto al nivel. Ver
            # `NIVEL_MINIMO_PARA_QUEJARSE`.
            ahora = time.monotonic()
            # Solo mientras suena el tono: es la única señal de que el otro lado vive.
            # Con la línea contestada, el motor informa por su cuenta y esto se calla.
            if not self.contesto and ahora - self.ultimo_parte > 3.0:
                self.ultimo_parte = ahora
                charla(f"  ... el motor entrega audio "
                       f"({self.oido_total/2/FRECUENCIA:.0f}s — aún es el tono)")
            if not self.en_llamada:
                return
            # No se pasa audio al reconocedor hasta que la llamada esté contestada.
            # Mientras suena, el tono de llamada parece voz y el reconocedor inventa palabras.
            if not self.contesto:
                return
            # Todo el audio va al reconocedor, también mientras Atlas habla.
            # El eco se distingue al decidir (`_ReferenciaDeEco`), no se filtra.
            veredicto = self._eco.anotar_entrada(pcm, ahora)
            voz, humana = self._voz_del_paquete(pcm, veredicto)
            cerrado = self.turno.oir(pcm, voz)
            self._anotar_lo_oido_al_sonar(ahora)

            # Mientras Atlas habla no se cierra el turno, para no responderle encima.
            # El turno sigue creciendo y se cierra en cuanto ella calla.
            if self.hablando:
                if self._le_hablan_encima(pcm, veredicto, humana):
                    await self._callarse_y_escuchar()
                else:
                    self._quiza_adelantar(voz, humana)
                return

            # A 350 ms de silencio se transcribe; a 900 ms el texto está listo.
            # El nivel sale de `turno.recientes`; audio sin voz se avisa.
            recientes = getattr(self.turno, "recientes", None)
            fuerza_ahora = recientes[-1] if recientes else intensidad(pcm)
            if self.turno.hablo:
                self.oido_sin_entender = 0
            elif fuerza_ahora >= NIVEL_MINIMO_PARA_QUEJARSE:
                # Cuenta solo audio que suena mientras Atlas calla; el silencio no suma.
                # Bajo el `return` de `self.hablando`: su propia voz no cuenta.
                self.oido_sin_entender += len(pcm)
            if (not self.turno.hablo and self.oido_sin_entender > 0
                    and fuerza_ahora >= NIVEL_MINIMO_PARA_QUEJARSE):
                mudo = self.oido_sin_entender / 2 / FRECUENCIA
                if mudo - self.ultimo_aviso_sorda > 6.0:
                    self.ultimo_aviso_sorda = mudo
                    # Hay voz si lo dice el reconocedor, no el umbral de nivel. El aviso de audio
                    # sin entender no salta con silencio (`NIVEL_MINIMO_PARA_QUEJARSE`).
                    print(f"  [?] llegan {mudo:.0f}s de audio y el reconocedor no "
                          f"saca ni una palabra (nivel {fuerza_ahora:.0f}) -- "
                          f"hay voz pero no se entiende")

                # Relevo de sesión: el reconocedor puede callar con la conexión abierta.
                # El vigilante del oído no lo ve y el plazo de 45 s llega tarde.
                if mudo >= SEGUNDOS_SORDA_PARA_RELEVAR:
                    self.oido_sin_entender = 0
                    self.ultimo_aviso_sorda = 0.0
                    print(f"  [!] {mudo:.0f}s sin entender nada: sesion nueva "
                          f"del reconocedor (la de ahora no devuelve)")
                    try:
                        # El relevo se encola en el hilo del oído; el audio espera en la cola a la
                        # sesión nueva.
                        _en_el_hilo_del_oido(self.portero.relevar,
                                             "porque no devolvia nada")
                    except Exception as e:
                        print(f"  [!] no se pudo relevar la sesion: {e}")

            # Marca el instante exacto en que arranca un turno.
            # Sin ella no se distingue la latencia de respuesta de la de escucha.
            if self.turno.hablo and not self.venia_hablando:
                self.venia_hablando = True
                charla("  ‹ te oigo")

            # Sin turno abierto, muestra el nivel de vez en cuando:
            # sirve para distinguir «no dice nada» de «no llega audio».
            if not self.turno.hablo:
                self._enseñar_nivel(fuerza_ahora)

            # Los parciales llegan solos del reconocedor; aquí solo se leen, sin pedirle audio.
            if self.turno.hablo:
                texto = self.portero.texto()
                if texto and texto != self.ultimo_parcial_mostrado:
                    self.ultimo_parcial_mostrado = texto
                    self.turno.frase_cerrada = self.portero.frase_cerrada
                    charla(f'  ... "{texto}"'
                          f'{"" if self.turno.frase_cerrada else "  (sigue)"}')

            if not cerrado:
                self._quiza_adelantar(voz)
            else:
                # Leer el texto antes de `Turno.reiniciar()`: reiniciar también vacía el portero,
                # y leerlo después da una cadena vacía.
                texto = self.portero.texto()
                encima = self.turno.sonaba_encima
                oido = self.turno.lo_dicho()
                cuando = self.turno.t_texto
                empezo = getattr(self.turno, "empezo", 0.0)
                veredicto_del_turno = self._veredicto_del_turno()
                borrador = self._tomar_borrador()
                # Eco de Atlas seguido de la persona: `_es_su_voz` decide sobre el texto entero.
                # `_sin_su_eco` quita solo el eco si no era todo eco.
                entero, todo_suyo = texto, False
                # Lo dicho antes de que suene la voz de Atlas no es su eco.
                # Lo que llega después sí puede serlo (`_quitar_lo_suyo`).
                if texto and encima:
                    texto, todo_suyo = self._quitar_lo_suyo(texto, encima, veredicto_del_turno)
                    todo_suyo = todo_suyo or not texto
                self._contar_el_cierre(texto, borrador)
                charla(f"  (oyó {len(oido)/2/FRECUENCIA:.1f}s · cortó por "
                      f"{'punto final' if self.turno.frase_cerrada else 'silencio'})")
                self._turno_nuevo()
                motivo = ""
                if not entero:
                    # Sin texto no hay turno.
                    # El reconocedor puede rellenar huecos con palabras inventadas, como «Gracias».
                    print("  (sin palabras: no era voz)")
                    motivo = "sin palabras"
                elif todo_suyo:
                    # Era la propia voz de Atlas; ver `_lo_que_dijeron_encima`.
                    charla(f'  (su propia voz de vuelta: "{entero}")')
                    motivo = "su propia voz"
                elif encima and self._es_asentimiento_de_fondo(
                        texto, cuando, self._ella_acabo, encima,
                        saludo=encima == getattr(self.cerebro, "saludo", None)):
                    charla(f'  (acompañaba, no pedía la palabra: "{texto}")')
                    motivo = "acompañaba"
                    self._apuntar_sin_contestar(texto)
                elif self._es_rebote(texto, desde=empezo):
                    # La ventana de cola cuenta desde las primeras palabras, suene o no Atlas.
                    # Un final tardío abriría un turno gemelo; ver `_es_rebote`.
                    print(f'  (repetido: "{texto}" — rebote del turno anterior)')
                    motivo = "rebote"
                else:
                    if not encima:
                        self._encima_seguidas = 0
                    self._contestar_ya(texto, borrador, 0.0)
                if motivo:
                    self._tirar_borrador(borrador, motivo)

        elif tipo == "fin":
            # Olvida a quien se atendía: si no, la siguiente llamada de la misma persona
            # se tomaría por la anterior.
            self._quien_llama = None
            motivo = m.get("motivo", "")
            # Se imprime siempre, haya o no llamada, para que ningún cierre sea silencioso.
            print(f"  {_reloj()} <<< {'SE ACABÓ LA LLAMADA' if self.en_llamada else 'SE PARÓ'}"
                  f" ({motivo})")
            # El resumen va al final del cierre, tras tirar lo pendiente:
            # así `adelantadas` cuadra con `usadas + tiradas`.
            estaba_en_llamada = self.en_llamada
            # Guarda lo ocurrido antes de borrar nada: el turno a medias y las horas.
            # Lo lee el router al soltar la cabeza (`_del_motor`).
            if estaba_en_llamada:
                self._dejar_el_parte()
            self._parar_vigilante()
            self._parar_espera_de_medio()
            # Cancela las respuestas en vuelo (`_respondiendo`); si no, escriben tras colgar.
            # El barge-in no las cancela, a propósito.
            en_vuelo = getattr(self, "_respondiendo", None)
            if en_vuelo:
                for tarea in list(en_vuelo):
                    if not tarea.done():
                        tarea.cancel()
                # Se vacía el conjunto, no se sustituye: los avisos de fin de tarea apuntan a él.
                en_vuelo.clear()
            # Si el otro ya colgó, olvidar el temporizador de `[COLGAR]`.
            # `colgar` en Go corta la llamada que haya en ese momento (`laDeAhora()`).
            cabeza = getattr(self, "cerebro", None)
            if cabeza is not None and hasattr(cabeza, "olvidar_el_corte"):
                cabeza.olvidar_el_corte()
            self.medio = False
            self.en_llamada = False
            # Apaga las condiciones del saludo pendiente, para que no salga sobre la llamada
            # siguiente.
            self.contesto = False
            self.linea = False
            # Si Atlas está hablando, la frase en curso se corta y queda registrada
            # con lo que llegó a oírse.
            en_curso = getattr(self.cerebro, "en_curso", None)
            if (getattr(self, "hablando", False) and en_curso is not None
                    and not getattr(self, "_hablando_el_saludo", False)):
                en_curso.cortar(self._lo_que_se_oyo(time.monotonic()))
            cortada = getattr(self, "_cortada", None)
            if cortada is not None:
                cortada.set()
            # Al colgar se confirma el borrador pendiente, para conservar el recado de quien llamó.
            # El resto de la respuesta y la voz se descartan.
            borrador = self._tomar_borrador()
            if borrador is not None:
                borrador.confirmar()
            self._tirar_borrador(borrador, "colgaron")
            if estaba_en_llamada:
                print(self._resumen())
            print()
            apagar = getattr(getattr(self.cerebro, "voz", None), "apagar", None)
            if callable(apagar):
                apagar()
            self.hablando = False
            if self.portero:
                # Se cierra en la misma cola que las aperturas, detrás de ellas: cerrar antes
                # dejaría abierto un abrir o un relevo que siguiera a medias.
                _en_el_hilo_del_oido(self.portero.cerrar)
            self.turno.reiniciar()
            if (self.llamar_a and motivo in MERECEN_OTRA
                    and not self.remarcando
                    and self.intentos < VECES_QUE_SE_VUELVE_A_MARCAR):
                self.remarcando = True
                asyncio.create_task(self._volver_a_marcar())

            if motivo == "otro_conectado":
                print("      Hay otra cosa conectada con la misma sesión de")
                print("      WhatsApp. Lo más probable: ATLAS ESTÁ ABIERTA -- su")
                print("      puente de chats usa estas mismas credenciales, y")
                print("      WhatsApp solo admite una conexión. Ciérrala y")
                print("      vuelve a arrancar esto.")
            if motivo in ("sin_sesion", "sesion_invalida", "otro_conectado"):
                raise SystemExit(1)

        elif tipo == "relays":
            # Número de relés por donde puede salir la voz. Con 0 no hay camino y la llamada
            # se queda en «conectando».
            charla(f"  >>> camino de audio: {m.get('cuantos',0)} relay(s)")

        elif tipo == "mute":
            # Mute del otro, comunicado por WhatsApp: no es silencio, el nivel no lo refleja.
            # Solo se anota; no se contesta desde aquí.
            mudo = bool(m.get("mudo"))
            cambio = mudo != getattr(self, "otro_en_mute", False)
            self.otro_en_mute = mudo
            cabeza = getattr(self, "cerebro", None)
            if cabeza is not None and hasattr(cabeza, "anotar_mute"):
                cambio = cabeza.anotar_mute(mudo) or cambio
            if cambio:
                print("  🔇 el otro CERRÓ su micrófono"
                      if mudo else "  🔊 el otro abrió su micrófono")

        elif tipo == "estado":
            charla(f"  ··· estado: {m.get('nombre','')}")

        elif tipo == "hito":
            # El puente numera los pasos (`paso`, de 1 a 8).
            print(f"  [flujo {m.get('paso')}/8] {m.get('texto','')}"
                  + (f" — {m.get('detalle')}" if m.get("detalle") else ""))

        elif tipo == "transporte":
            self.paquetes_salidos = m.get("sentPackets", 0)

        elif tipo == "medio_listo":
            # `medido` es true solo si llegó la voz del otro; false con el respaldo de 2 s.
            # Se habla igual, sin afirmar un camino sin confirmar.
            if not self.medio:
                self.medio = True
                if m.get("medido") is False:
                    charla("  >>> línea abierta por RESPALDO: no consta que la voz llegue al otro teléfono")
                else:
                    charla("  >>> hay camino de voz hacia el otro teléfono")
                asyncio.create_task(self._saludar_si_toca())

        elif tipo == "voz_confirmada":
            # Llegó la voz del otro después de que el respaldo abriera la línea. No abre ni
            # cambia nada: solo corrige lo dicho con `medido` false.
            charla("  >>> entró la voz del otro tras el respaldo: el audio sí conecta")

        elif tipo == "protocolo":
            self._traducir(m)

        elif tipo == "evento":
            self._contar_lo_que_dice_el_motor(m)

        elif tipo == "aviso":
            msg = m.get("msg", "")
            print(f"  [!] {msg}")
            for codigo, explicacion in QUE_SIGNIFICA_ESE_CODIGO.items():
                if f"({codigo}" in msg:
                    print(f"      {explicacion}")
                    break



    def _enseñar_nivel(self, fuerza: float):
        """Muestra el nivel de audio cada pocos segundos, para leer los logs.

        No abre turnos: eso lo decide el reconocedor. Nivel en cero: falta el audio.
        """
        # Se muestra desde que la llamada está contestada, sin esperar al umbral.
        # Sirve para distinguir «no llega audio» de «no habla nadie».
        if not self.contesto:
            return
        ahora = time.monotonic()
        if ahora - self.ultimo_nivel < SEGUNDOS_ENTRE_NIVELES:
            return
        self.ultimo_nivel = ahora
        # No compara con el umbral: el turno lo abren las palabras, no el volumen.
        charla(f"    · nivel {fuerza:>5.0f} · nadie ha dicho nada todavía")

    def _es_rebote(self, texto: str, anotar: bool = True,
                   desde: float = 0.0) -> bool:
        """Dice si el texto es rebote de lo contestado (o de su cola, `SEGUNDOS_ANTIRREBOTE_COLA`).

        Una repetición real no es palabra por palabra ni llega en menos de cuatro segundos. Con
        `anotar=False` solo pregunta.
        """
        ahora = time.monotonic()
        anterior = normalizar_palabras(self.ultimo_contestado).split()
        oido = normalizar_palabras(texto).split()
        igual = texto == self.ultimo_contestado or (bool(oido) and oido == anterior)
        if igual and ahora - self.cuando_contesto < SEGUNDOS_ANTIRREBOTE:
            return True
        cola = (not igual and bool(oido) and len(oido) < len(anterior)
                and anterior[-len(oido):] == oido)
        cuando = min(desde, ahora) if desde > 0 else ahora
        if cola and cuando - self.cuando_contesto < SEGUNDOS_ANTIRREBOTE_COLA:
            return True
        if anotar:
            self.ultimo_contestado = texto
            self.cuando_contesto = ahora
        return False

    async def _volver_a_marcar(self):
        """Vuelve a marcar: segunda pasada, porque mucha gente no descuelga a la primera."""
        await asyncio.sleep(SEGUNDOS_ANTES_DE_REMARCAR)
        self.remarcando = False
        if self.en_llamada:
            return                      # ya está hablando: no se marca encima
        self.intentos += 1
        print()
        print(f"  >>> NO CONTESTÓ. Intento {self.intentos + 1} "
              f"de {VECES_QUE_SE_VUELVE_A_MARCAR + 1}...")
        print()
        await self.mandar({"t": "llamar", "numero": self.llamar_a})

    def _vigilar_la_saliente(self) -> None:
        """Vigila la llamada saliente y avisa si no avanza.

        Sin `<preaccept>` a los 12 s no consta que suene; sin `<accept>` a los 45 s se cuelga.
        """
        self._parar_vigilante()

        async def vigilar():
            try:
                await asyncio.sleep(SEGUNDOS_PARA_QUE_LE_SUENE)
                if not self.contesto and not self.le_suena:
                    print(f"  [!] {SEGUNDOS_PARA_QUE_LE_SUENE:.0f}s sin <preaccept>: "
                          f"NO CONSTA que le esté sonando a nadie.")
                    print("      El tono que se oye lo genera este motor, no el otro "
                          "teléfono. Puede estar apagado, sin datos, o la")
                    print("      señalización no llegó. Con MIWA_SIGNAL_LOG=1 se ve "
                          "qué stanza salió y si volvió su <ack>.")
                resta = SEGUNDOS_ANTES_DE_RENDIRSE - SEGUNDOS_PARA_QUE_LE_SUENE
                if resta > 0:
                    await asyncio.sleep(resta)
                if not self.contesto:
                    print(f"  ))) NO CONTESTÓ tras {SEGUNDOS_ANTES_DE_RENDIRSE:.0f}s. "
                          f"Colgando.")
                    await self.mandar({"t": "colgar"})
            except asyncio.CancelledError:
                pass

        self._vigilante = asyncio.create_task(vigilar())

    def _parar_vigilante(self) -> None:
        tarea = getattr(self, "_vigilante", None)
        if tarea and not tarea.done():
            tarea.cancel()
        self._vigilante = None

    async def _hablar_aunque_no_haya_camino(self):
        """Red de seguridad: habla aunque el camino de voz no esté confirmado.

        La puerta de `medio` no debe bloquear para siempre: callar con alguien al teléfono es
        peor que hablar sin estar seguro.
        """
        try:
            await asyncio.sleep(SEGUNDOS_ESPERANDO_CAMINO)
            if self.saludado or not (self.contesto and self.linea):
                return
            print(f"  [!] {SEGUNDOS_ESPERANDO_CAMINO:.0f}s sin confirmar camino de "
                  f"voz; se saluda igual por si acaso.")
            self.medio = True
            await self._saludar_si_toca()
        except asyncio.CancelledError:
            pass

    def _parar_espera_de_medio(self) -> None:
        tarea = getattr(self, "_espera_de_medio", None)
        if tarea and not tarea.done():
            tarea.cancel()
        self._espera_de_medio = None

    async def _saludar_si_toca(self):
        """Saluda solo con camino para la voz (`linea`) y alguien descolgado (`contesto`).

        En una llamada saliente `linea` llega antes de que suene el otro teléfono: por eso sola
        no basta.
        """
        if self.saludado or not (self.contesto and self.linea):
            return

        # Espera a `medio`: antes del `<transport>` del otro el audio se pierde.
        # Si `medio` tarda, se habla igual: quedarse muda es peor.
        if not self.medio:
            if self._espera_de_medio is None:
                self._espera_de_medio = asyncio.create_task(
                    self._hablar_aunque_no_haya_camino())
            return
        self._parar_espera_de_medio()
        self.saludado = True
        self.en_llamada = True
        cortada = self._empezar_a_hablar()
        self._hablando_el_saludo = True

        # Primero se elige el saludo, según si llamamos o nos llamaron, y después se
        # imprime: si no, lo impreso y lo que suena pueden ser distintos.
        saludo = self.cerebro.saludo_pcm(self.saliente)
        en_vivo = None
        if not saludo:
            # Si el saludo no está precocinado, se sintetiza ahora. Tarda un par de segundos,
            # pero descolgar y callar es peor: el otro cuelga creyendo que se cortó.
            print(f"  {_reloj()} [!] el saludo no estaba listo, sintetizando ahora...")
            t0 = time.monotonic()
            try:
                saludo = await self.cerebro.voz.decir(self.cerebro.saludo)
                # La voz es la misma para todas las llamadas (`_VOZ_COMPARTIDA`), así que el saludo
                # se guarda en `_precocinado` para las siguientes.
                if saludo:
                    self.cerebro.voz._precocinado[self.cerebro.saludo] = saludo
            except Exception as e:
                print(f"  [!] tampoco se pudo decir el saludo: {e}")
            en_vivo = time.monotonic() - t0
            if not saludo or not self.en_llamada:
                # Sin audio, o si cuelgan antes, el saludo no cuenta como dicho.
                # Hablarle durante la síntesis no lo cancela; no pasa por el modelo.
                self._hablando_el_saludo = False
                if self._cortada is cortada:
                    self.hablando = False
                print(f"  {_reloj()} (el saludo no sale: "
                      f"{'ya colgaron' if not self.en_llamada else 'no se pudo sintetizar'})")
                return
            if cortada.is_set():
                # Si la callan antes de que suene nada del saludo, se dice igual, con su propia
                # señal de corte.
                cortada = self._empezar_a_hablar()
        # El respiro va como silencio delante del audio; `asyncio.sleep()` aquí haría perder el
        # saludo. Ajustable con `ATLAS_LLAMADA_RESPIRO`.
        respiro = _respiro_antes_de_saludar()

        # El respiro se cuenta desde `_t_descolgo`, que es cuando descolgaron: es el hueco
        # que se oye.
        ahora = time.monotonic()
        descolgo = getattr(self, "_t_descolgo", 0.0)
        self._t_saludo = ahora + respiro
        self._saludo_dicho = self.cerebro.saludo
        cuando = []
        if descolgo:
            cuando.append(f"a los {self._t_saludo - descolgo:.1f} s de descolgar")
        if en_vivo is not None:
            cuando.append(f"sintetizado en vivo en {en_vivo:.1f} s")
        print(f"  {_reloj()} ATLAS > {self.cerebro.saludo}"
              + (f"  ({' · '.join(cuando)})" if cuando else ""))
        await self.decir_pcm(saludo, self.cerebro.saludo, respiro)
        # Espera a que el saludo suene entero o lo corten. Dormir su duración a secas
        # dejaría sordo a quien habla encima.
        await self._esperar_a_que_calle(cortada)
        self._hablando_el_saludo = False
        if self._cortada is cortada:
            self.hablando = False
            # Lo que llegó mientras sonaba. El ruido no abre turno: lo abren las palabras (ver
            # `Turno`), así que si hay algo es alguien contestando al saludo.
            if not cortada.is_set():
                self._lo_que_dijeron_encima(self.cerebro.saludo, saludo=True)

    def _al_descolgar(self) -> None:
        """Prepara por detrás, sin esperar: la boca y el eco desde cero, la voz con sus sockets, el
        prompt fuera del bucle (lee `missions/`) y el detector de voz en un hilo.
        """
        self._boca_hasta = 0.0
        self._sonando = []
        self._oido_al_sonar = None
        self._eco = _ReferenciaDeEco()
        self._veredictos = deque(maxlen=VEREDICTOS_GUARDADOS)
        self._encima_seguidas = 0
        self._cuentas = _cuentas_nuevas()
        self._t_descolgo = self._t_saludo = 0.0
        self._saludo_dicho = ""
        self._sin_contestar = []
        try:
            self.cerebro.parte = None
        except Exception:
            pass
        voz = getattr(self.cerebro, "voz", None)
        encender = getattr(voz, "encender", None)
        if callable(encender):
            encender()
        instrucciones = getattr(self.cerebro, "instrucciones", None)
        if callable(instrucciones):
            _por_detras(instrucciones)
        oreja = getattr(self, "_oreja_de_corte", None)
        if oreja:
            oreja.reiniciar()
        elif oreja is None and not getattr(self, "_oreja_cargando", False):
            self._oreja_cargando = True
            _por_detras(self._preparar_oreja)

    def _preparar_oreja(self) -> None:
        """Carga el detector de voz de la llamada. Se ejecuta en un hilo aparte."""
        try:
            from core.vad import DetectorDeVoz
            detector = DetectorDeVoz()
            self._oreja_de_corte = detector if detector.preparar() else False
        except Exception:
            self._oreja_de_corte = False
        finally:
            self._oreja_cargando = False

    def _contar_el_cierre(self, texto: str, borrador) -> None:
        """Registra cada cierre de turno: ventana usada, segundos tras la última palabra y si la
        respuesta ya estaba hecha.
        """
        t = self.turno
        ahora = time.monotonic()
        if borrador is None or not borrador.vale_para(texto or ""):
            listo = "nuevo"                 # no había nada aprovechable
        elif borrador.t_1a_voz is not None:
            listo = "con voz"               # ya hay audio hecho esperando
        elif borrador.texto_listo:
            listo = "listo"                 # el modelo acabó; falta sintetizar
        else:
            listo = "en camino"             # sigue escribiendo
        retenido = max(0.0, (ahora - t.ultimo_sonido) * 1000 - t.ventana_ms)
        print(f"  {_reloj()} cierre: ventana {t.ventana_ms} ms ({t.cual_ventana})"
              f" · texto hace {(ahora - t.t_texto) * 1000:.0f} ms"
              f" · retenido {retenido:.0f} ms · respuesta {listo}")

    def _resumen(self) -> str:
        """Lo que se cuenta al colgar para poder leer la llamada después."""
        c = self._cuentas
        huecos = sorted(c["huecos"])
        mediana = f"{huecos[len(huecos) // 2] * 1000:.0f} ms" if huecos else "-"
        # Veredictos (eco, otro, dudoso) solo mientras suena Atlas; en silencio, dudoso.
        # El detector de quien llama cuenta aparte, en segundos.
        return (f"      adelantadas {c['adelantadas']} (usadas {c['usadas']}"
                f" · tiradas {c['tiradas']}) · mientras sonaba Atlas:"
                f" eco {c['eco']} / otro {c['otro']} / dudoso {c['dudoso']}"
                f" · su voz {c.get('su_voz', 0) * SEGUNDOS_POR_PAQUETE:.1f} s"
                f" · cortes {c['cortes']} · hueco tras ella {mediana}")

    def _descolgaron(self) -> None:
        """Marca el descolgar (el `<accept>` del otro si llamamos nosotros, el nuestro si nos
        llaman). La hora se guarda solo la primera vez.
        """
        self.contesto = True
        if not getattr(self, "_t_descolgo", 0.0):
            self._t_descolgo = time.monotonic()

    def _apuntar_sin_contestar(self, texto: str) -> None:
        """Guarda lo que dijo quien llama sin contestarse (un «¿aló?» encima del saludo). Si cuelga
        sin más, es lo único que queda.
        """
        texto = " ".join(str(texto or "").split())
        if texto:
            lista = self.__dict__.setdefault("_sin_contestar", [])
            lista.append(texto)
            del lista[:-6]

    def _dejar_el_parte(self) -> None:
        """Deja al colgar en `cerebro.parte`: `descolgo`, `saludo`, `saludo_a_los` (s, None si no
        sonó), `su_voz` (s), `dijo` (sin contestar) y `duro` (s desde descolgar). El saludo va
        aquí: no entra en la conversación.
        """
        ahora = time.monotonic()
        descolgo = getattr(self, "_t_descolgo", 0.0)
        saludo_en = getattr(self, "_t_saludo", 0.0)
        if saludo_en > ahora:
            saludo_en = 0.0          # colgaron en el respiro: no llegó a sonar
        cuentas = getattr(self, "_cuentas", None) or {}
        dijo = list(getattr(self, "_sin_contestar", None) or [])
        # Lo que decía quien llama al colgar: el turno a medias, sin el eco de
        # Atlas. Lo dicho antes de sonar Atlas se queda (`_quitar_lo_suyo`).
        try:
            turno = getattr(self, "turno", None)
            portero = getattr(self, "portero", None)
            if turno is not None and turno.hablo and portero is not None:
                pendiente = " ".join((portero.texto() or "").split())
                if pendiente:
                    suyo, _ = self._quitar_lo_suyo(pendiente, self._lo_que_va_diciendo(),
                                                   self._veredicto_del_turno())
                    if suyo:
                        dijo.append(suyo)
        except Exception:
            pass
        parte = {
            "descolgo": bool(descolgo),
            "saludo": getattr(self, "_saludo_dicho", "") if saludo_en else "",
            "saludo_a_los": round(max(0.0, saludo_en - descolgo), 1) if descolgo and saludo_en else None,
            "su_voz": round(cuentas.get("su_voz", 0) * SEGUNDOS_POR_PAQUETE, 1),
            "dijo": " / ".join(dict.fromkeys(dijo)),
            "duro": round(ahora - descolgo, 1) if descolgo else 0.0,
        }
        try:
            self.cerebro.parte = parte
        except Exception:
            pass

    def _traducir(self, m: dict):
        """Traduce el motivo de corte a texto legible.

        `reason="timeout"` (no lo oyó) y `reason="rejected"` (lo rechazó) piden acciones
        distintas. Lo desconocido se devuelve tal cual.
        """
        que = m.get("que", "")
        motivo = m.get("motivo", "")

        if que == "preaccept":
            print("  ))) LE ESTÁ SONANDO EL TELÉFONO")
            self.le_suena = True
        elif que == "accept":
            print(f"  {_reloj()} ))) CONTESTÓ")
            self._descolgaron()
            self._parar_vigilante()
            asyncio.create_task(self._saludar_si_toca())
        elif que == "reject":
            print("  ))) TE COLGÓ (rechazó la llamada)")
            self._parar_vigilante()
        elif que == "offer":
            pass                                   # ya se anuncia como "LLAMA"
        elif que == "terminate":
            print(f"  ))) SE CORTÓ: {PORQUE_SE_CORTAN.get(motivo, motivo or 'sin motivo')}")
        elif que not in ("transport", "ack", "receipt"):
            print(f"  ))) {que}{' ' + motivo if motivo else ''}")

    def _contar_lo_que_dice_el_motor(self, m: dict):
        """Decide si hubo llamada con el resumen del motor (evento 38). `bytes_received` > 0 es
        llamada; solo `bytes_sent` > 0 es hablar sin descolgar. Con `connect_time` a cero, nunca
        se estableció.
        """
        datos = m.get("datos") or ""
        if not datos:
            return
        try:
            d = json.loads(datos)
        except (json.JSONDecodeError, TypeError):
            return
        if d.get("event_type") != 38:
            return

        enviados = d.get("bytes_sent", 0)
        recibidos = d.get("bytes_received", 0)
        conecto = d.get("connect_time", 0)
        duracion = (d.get("end_time", 0) - conecto) if conecto else 0

        print("\n  --- PARTE DEL MOTOR ---")
        print(f"    ¿se estableció?  {'SÍ, ' + str(duracion) + 's' if conecto else 'NO'}")
        print(f"    audio enviado    {enviados} bytes")
        print(f"    audio recibido   {recibidos} bytes")
        print(f"    resultado        {d.get('result')}")
        if recibidos > 0:
            print("    -> LLEGÓ AUDIO DEL OTRO LADO. La llamada fue real.")
        elif enviados > 0:
            print("    -> se habló al vacío: no descolgó nadie o no hubo camino.")
        else:
            print("    -> no se movió un solo byte de audio.")
        print()


def _b64(datos: bytes) -> str:
    import base64
    return base64.b64encode(datos).decode("ascii")


def _revisar() -> str:
    """Lo que tiene que estar antes de arrancar. Devuelve el motivo si falta algo."""
    from modulos.whatsapp import motor_llamadas
    if not os.path.isfile(PUENTE):
        # Usar `./whatsapp`, no `./atlas`: es una copia antigua del motor que arranca sin error.
        # Vigente: `motor_llamadas._resolver_comando_motor`.
        return (f"falta el motor: {PUENTE}" + chr(10) +
                f"      compilalo con: cd {os.path.dirname(PUENTE)} && "
                f"go run ./whatsapp -servidor")
    # Consulta la tabla de sesiones, no el fichero: tras desvincular, `meow.db` queda con cero
    # dispositivos.
    if not motor_llamadas.hay_sesion_guardada():
        return ("el motor no tiene vinculacion propia -- arrancalo suelto una "
                "vez y escanea su QR")
    return ""


async def simular() -> int:
    """Simulación completa por micrófono y altavoz con la tubería real de Atlas."""
    try:
        import pyaudio
    except ImportError:
        print("  Falta pyaudio para simular: pip install pyaudio")
        return 1

    solo_texto = "--solo-texto" in sys.argv or "--sin-voz" in sys.argv
    pa = pyaudio.PyAudio()
    atendedora = Atendedora("")
    ok, motivo = atendedora.cerebro.disponible()
    if not ok:
        print(f"  No se puede: {motivo}")
        pa.terminate()
        return 1

    print(f"Atlas - Simulación interactiva por micrófono ({'SOLO TEXTO' if solo_texto else 'CON VOZ'})")
    print("=" * 62)

    altavoz = None
    if not solo_texto:
        print("  Sintetizando saludo...")
        tarda = await atendedora.cerebro.preparar(saliente=True, aviso=lambda t: print(f"    {t}", flush=True))
        print(f"    listo en {tarda:.2f}s")
        saludo = atendedora.cerebro.saludo_pcm(saliente=True)
        altavoz = pa.open(format=pyaudio.paInt16, channels=1, rate=FRECUENCIA, output=True)

    micro = pa.open(format=pyaudio.paInt16, channels=1, rate=FRECUENCIA, input=True,
                    frames_per_buffer=FRECUENCIA * 100 // 1000)

    nombre_micro = pa.get_default_input_device_info().get("name", "por defecto")
    print(f"\n  Micrófono: {nombre_micro}")
    print("  Habla libremente. Ctrl+C para salir.\n" + "-" * 62)

    await _en_el_hilo_del_oido(atendedora.portero.abrir)
    atendedora.en_llamada = True
    atendedora.contesto = True

    # Saludo inicial
    print(f"  ATLAS > {atendedora.cerebro.saludo}")
    if altavoz and saludo:
        await asyncio.to_thread(altavoz.write, saludo)
    atendedora.turno.reiniciar()

    bucle = asyncio.get_running_loop()
    cola: asyncio.Queue = asyncio.Queue()
    parar = False

    def lector_micro():
        while not parar:
            try:
                pcm = micro.read(FRECUENCIA * 100 // 1000, exception_on_overflow=False)
            except Exception:
                break
            bucle.call_soon_threadsafe(cola.put_nowait, pcm)

    tarea_lector = asyncio.create_task(asyncio.to_thread(lector_micro))

    async def reproducir_respuesta(texto: str):
        atendedora.hablando = True
        print(f'  DICE   > "{texto}"')
        t0 = time.perf_counter()
        
        if solo_texto:
            try:
                # Modo solo texto: piensa con `_pensar`, quita la marca de colgar y anota el turno
                # para la siguiente respuesta.
                cerebro = atendedora.cerebro
                crudo = await cerebro._pensar(texto)
                dicho = cerebro._separar_el_colgar(crudo, al_final=True)[0].strip()
                cerebro.turnos.extend(cerebro._turnos_de_la_respuesta(texto, dicho))
                print(f"  ATLAS > {dicho}")
                pensar = time.perf_counter() - t0
                print(f"          pensar {pensar:.2f}s (sin síntesis de voz)\n")
            except Exception as e:
                print(f"  [!] el cerebro falló: {e}")
            finally:
                atendedora.hablando = False
                atendedora.turno.reiniciar()
            return

        dicho = ""
        pcm = b""
        t_primero = None
        try:
            dicho, pcm = await atendedora.cerebro.responder_completo(texto)
            t_primero = time.perf_counter() - t0
            if dicho:
                print(f"  ATLAS > {dicho}")
            if pcm and altavoz:
                await asyncio.to_thread(altavoz.write, pcm)
        except Exception as e:
            print(f"  [!] el cerebro falló: {e}")
        finally:
            t_1a_palabra = t_primero if t_primero is not None else (time.perf_counter() - t0)
            pensar = atendedora.cerebro.demora_pensar
            sintetizar = max(0.0, t_1a_palabra - pensar)
            duracion = len(pcm) / 2 / FRECUENCIA
            print(f"          pensar {pensar:.2f}s · sintetizar {sintetizar:.2f}s · 1a palabra: {t_1a_palabra:.2f}s · habló {duracion:.1f}s\n")
            # Vaciar el micrófono del eco recogido mientras Atlas hablaba por los altavoces
            while not cola.empty():
                try:
                    cola.get_nowait()
                except Exception:
                    break
            atendedora.portero.reiniciar()
            atendedora.turno.reiniciar()
            atendedora.hablando = False

    try:
        while True:
            pcm = await cola.get()
            if atendedora.hablando:
                continue

            cerrado = atendedora.turno.oir(pcm)
            if atendedora.turno.hablo and not atendedora.venia_hablando:
                atendedora.venia_hablando = True
                charla("  ‹ te oigo")

            if atendedora.turno.hablo:
                texto = atendedora.portero.texto()
                if texto and texto != atendedora.ultimo_parcial_mostrado:
                    atendedora.ultimo_parcial_mostrado = texto
                    atendedora.turno.frase_cerrada = atendedora.portero.frase_cerrada
                    charla(f'  ... "{texto}"{"" if atendedora.turno.frase_cerrada else "  (sigue)"}')

            if cerrado:
                texto_final = atendedora.portero.texto()
                oido = atendedora.turno.lo_dicho()
                charla(f"  (oyó {len(oido)/2/FRECUENCIA:.1f}s · cortó por "
                      f"{'punto final' if atendedora.turno.frase_cerrada else 'silencio'})")
                atendedora.ultimo_parcial_mostrado = ""
                atendedora.venia_hablando = False
                atendedora.turno.reiniciar()
                if texto_final and not atendedora._es_rebote(texto_final):
                    asyncio.create_task(reproducir_respuesta(texto_final))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        parar = True
        tarea_lector.cancel()
        atendedora.portero.cerrar()
        for c in (micro, altavoz):
            try:
                c.stop_stream()
                c.close()
            except Exception:
                pass
        pa.terminate()
        print("\n  Simulación finalizada.")
    return 0


async def main() -> int:
    from modulos.whatsapp import motor_llamadas
    if "--simular" in sys.argv or "--micro" in sys.argv:
        return await simular()

    print("Atlas contesta el teléfono\n" + "=" * 62)

    falta = _revisar()
    if falta:
        print(f"  No se puede: {falta}")
        return 1

    llamar_a = ""
    if "--llamar" in sys.argv:
        i = sys.argv.index("--llamar")
        if i + 1 >= len(sys.argv):
            print("  Falta el número:")
            print("  python -m modulos.whatsapp.llamadas_nucleo --llamar 573001234567")
            return 1
        llamar_a = "".join(c for c in sys.argv[i + 1] if c.isdigit())

    atendedora = Atendedora(llamar_a)
    ok, motivo = atendedora.cerebro.disponible()
    if not ok:
        print(f"  No se puede: {motivo}")
        return 1

    saliente = True if llamar_a else False
    print("  Sintetizando las frases fijas (el oído no carga nada)...")
    tarda = await atendedora.cerebro.preparar(
        saliente=saliente,
        aviso=lambda t: print(f"    {t}", flush=True))
    print(f"    listo en {tarda:.2f}s")
    if atendedora.cerebro.sin_precocinar:
        print(f"    [!] Edge TTS no pudo con {len(atendedora.cerebro.sin_precocinar)} "
              f"frase(s); se dirán en vivo (más lentas, pero funcionan)")
    saludo = atendedora.cerebro.saludo_pcm(saliente=saliente)
    print(f"    saludo precocinado: {len(saludo)/2/FRECUENCIA:.1f}s, sale en 0 ms")

    print("  Arrancando el motor de audio...")
    # Con `SIN_CABEZA=1` la cabeza es este proceso. El motor no abre la puerta del audio: la tiene
    # la Atendedora y dos puertas se pisan.
    entorno = motor_llamadas._entorno_del_motor(empotrado=True)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    atendedora.puente = await asyncio.create_subprocess_exec(
        # `-empotrado`: la cabeza es Atlas y se habla por esta tuberia, no por
        # un puerto. Sin la bandera el nombre del binario decidiria por el.
        PUENTE, "-empotrado",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=None,
        cwd=os.path.dirname(PUENTE),
        env=entorno,
        creationflags=flags,
    )

    try:
        while True:
            linea = await atendedora.puente.stdout.readline()
            if not linea:
                await atendedora.puente.wait()
                print(f"  <<< EL PUENTE SE MURIÓ (código {atendedora.puente.returncode})")
                print("      Lo de arriba, en rojo o no, es el motivo.")
                break
            try:
                mensaje = json.loads(linea)
            except json.JSONDecodeError:
                continue
            await atendedora.atender_mensaje(mensaje)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        print("\n  Cerrando...")
        await _cerrar_el_puente(atendedora)
    return 0


async def _cerrar_el_puente(atendedora: "Atendedora"):
    """Cierra el puente en orden: colgar, cerrar la entrada y matar solo si sigue vivo.

    Con `terminate()` directo, en Windows el bucle se cierra antes que las tuberías: salen `Event
    loop is closed`.
    """
    puente = atendedora.puente
    if not puente:
        return
    try:
        await atendedora.mandar({"t": "colgar"})
        await asyncio.sleep(0.3)
    except Exception:
        pass

    for cerrar in (lambda: puente.stdin.close(), puente.terminate):
        try:
            if puente.returncode is None:
                cerrar()
        except Exception:
            pass

    # Espera a que el proceso muera antes de soltar el bucle; si no, la tubería queda abierta y en
    # Windows salta `Event loop is closed`.
    try:
        puente._transport.close()
    except Exception:
        pass
    try:
        await asyncio.wait_for(puente.wait(), timeout=3)
    except (asyncio.TimeoutError, Exception):
        try:
            puente.kill()
        except Exception:
            pass


if __name__ == "__main__":
    # En Windows, el bucle por defecto (Proactor). Con `WindowsSelectorEventLoopPolicy`,
    # `create_subprocess_exec` lanza `NotImplementedError`.
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("\n  Interrumpido.")
        sys.exit(0)
    except Exception:
        # Un fallo al arrancar sale con código 1 y muestra el traceback; con cero no se
        # distinguiría de una salida normal.
        import traceback
        print("\n  [!] El programa falló antes de tiempo:\n", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)
