# -*- coding: utf-8 -*-
"""Notas de voz con la voz de Atlas, troceadas y mandadas una tras otra.

`send_file` pasa a Go una ruta: con motor remoto (`ATLAS_WHATSAPP_URL`) no existe.
"""
from __future__ import annotations

import asyncio
import io
import os
import re
import shutil
import tempfile

from modulos.whatsapp import rutas

# La duración solo se estima antes de sintetizar, y varía mucho según el estilo. Por eso los tramos
# se cortan con la tasa más lenta.
CARACTERES_POR_SEGUNDO_LENTO = 10.2

# Ritmo medio, solo para estimar en pantalla la duración de algo.
# No decide los cortes.
CARACTERES_POR_SEGUNDO = 14.5

# Duración máxima de cada nota de voz. Una nota muy larga nadie la abre;
# troceada, se oye a ratos.
TRAMO_SEGUNDOS = 55.0

# Número máximo de notas por respuesta. Evita decenas de notas seguidas;
# pasado el tope, el texto sale escrito.
TOPE_DE_TRAMOS = 8

# Un último tramo más corto que esto se une al anterior, para no mandar
# una nota de dos segundos que parece un error de envío.
TRAMO_HUERFANO = 90

# MIME que WhatsApp necesita para mostrar el audio como nota de voz y no como adjunto.
MIMETYPE = "audio/ogg; codecs=opus"

# Síntesis pedidas a la vez. Más de tres no acorta nada: el tiempo es el viaje
# al servicio de voz, no la síntesis.
SINTESIS_A_LA_VEZ = 3

# Tiempo máximo por tramo con Edge TTS. No es el de `llamadas_voz`: un tramo es más largo. Pasado,
# la respuesta sale escrita.
SEGUNDOS_MAXIMOS_POR_TRAMO = 45.0

# Debe coincidir con lo que filtra `llamadas_voz.limpiar_para_voz`: si cambia uno,
# cambia el otro, o un enlace deja de decirse y de mandarse.
_ENLACE = re.compile(r"(?:https?://|\bwww\.)\S+")
_TABLA = re.compile(r"^\s*\|.*\|.*$", re.MULTILINE)
_PARRAFO = re.compile(r"\n\s*\n")
_FIN_DE_FRASE = re.compile("(?<=[.!?…])[\"'»)\\]]?\\s+")

# Valla de código. Se arma en ejecución: así el fichero no tiene tres tildes seguidas,
# que los visores de markdown leen como inicio de bloque.
_VALLA = "`" * 3

# Separador de párrafos. Se arma con `chr` porque algunas herramientas de edición pierden las
# barras invertidas de un literal.
PARRAFO_APARTE = chr(10) + chr(10)


# Ajustes

def _ajuste(clave: str, defecto: float) -> float:
    """Número del `.env`; si falta o está mal, el valor por defecto.

    Se lee en cada envío, no al importar: los topes se cambian sin reiniciar Atlas.
    """
    try:
        crudo = (rutas.leer_del_env(clave) or "").strip()
        return float(crudo) if crudo else defecto
    except (ValueError, TypeError):
        return defecto


def activadas() -> bool:
    """`WA_VOZ_NOTAS=0` en el `.env` las apaga del todo."""
    return (rutas.leer_del_env("WA_VOZ_NOTAS") or "1").strip() not in ("0", "no", "off")


def tope_de_tramo() -> int:
    """Tope de cada nota, contado con el ritmo lento.

    Con el ritmo rápido, un texto de frases cortas daría notas del doble de las pedidas.
    """
    return int(_ajuste("WA_VOZ_TRAMO_SEG", TRAMO_SEGUNDOS)
               * CARACTERES_POR_SEGUNDO_LENTO)


def tope_de_tramos() -> int:
    return int(_ajuste("WA_VOZ_TRAMOS", TOPE_DE_TRAMOS))


# Decidir

def _limpiar(texto: str) -> str:
    """Texto tal como se dice: sin markdown, emojis ni viñetas, con el limpiador de las llamadas.

    `llamadas_voz` se importa dentro porque carga edge_tts, que es lento al importarse.
    """
    from modulos.whatsapp.llamadas_voz import limpiar_para_voz
    return limpiar_para_voz(texto or "")


def _lo_que_no_se_dice(texto: str) -> str:
    """Motivo por el que el texto no puede ir hablado; cadena vacía si puede.

    Bloques de código y tablas se pierden al decirlos: el código dictado no se pega en una
    terminal.
    """
    t = texto or ""
    if t.count(_VALLA) >= 2:
        return "lleva un bloque de codigo"
    if len(_TABLA.findall(t)) >= 2:
        return "lleva una tabla"
    return ""


def enlaces_de(texto: str) -> list:
    """Las direcciones del texto, sin repetir y en orden de aparición.

    Se mandan aparte: `limpiar_para_voz` las quita del texto hablado, y si solo se dice, el
    enlace se pierde.
    """
    # De `[texto](dirección)` se toma la dirección, no el texto, que puede ser un `www.`.
    texto = re.sub(r"\[[^\]\n]{0,300}\]\(((?:https?://|www\.)[^)\s]+)\)", r" \1 ", texto or "")
    vistos, salida = set(), []
    for u in _ENLACE.findall(texto):
        u = u.rstrip(".,;:!?…)]}>\"'»”*`")
        if u not in vistos:
            vistos.add(u)
            salida.append(u)
    return salida


def como_pedido(valor):
    """Convierte el `voz` del JSON del modelo en True, False o None (no dijo nada).

    Acepta «true», «si», «voz», «audio», «nota» y sus contrarios; lo que no se entiende da None,
    y sale escrita.
    """
    if isinstance(valor, bool):
        return valor
    t = str(valor or "").strip().lower()
    if t in ("true", "si", "sí", "1", "voz", "audio", "nota", "nota de voz", "hablado", "hablada"):
        return True
    if t in ("false", "no", "0", "texto", "escrito", "escrita", "whatsapp", "mensaje", "chat"):
        return False
    return None


def etiqueta_de(datos):
    """Convierte la `etiqueta` del JSON en True (voz), False (escrito) o None (no hay etiqueta).

    Sin `etiqueta` se lee `voz` (true/false).
    """
    if not isinstance(datos, dict):
        return None
    pedido = como_pedido(datos.get("etiqueta"))
    return pedido if pedido is not None else como_pedido(datos.get("voz"))


def decidir(texto: str, pedido=None):
    """Decide si la respuesta sale en notas de voz. Devuelve `(se_dice, motivo)`.

    Lo decide `pedido` del JSON (su `etiqueta`), no el largo. Código y tablas no se dicen;
    `WA_VOZ_NOTAS=0` lo apaga todo.
    """
    if not (texto or "").strip():
        return False, "no hay texto"
    if pedido is None:
        return False, "Atlas no pidió voz para esta"
    if not pedido:
        return False, "Atlas la eligió escrita"
    if not activadas():
        return False, "apagadas en el .env (WA_VOZ_NOTAS)"
    estorbo = _lo_que_no_se_dice(texto)
    if estorbo:
        return False, estorbo
    # Si al limpiar el texto no queda nada que decir (solo un enlace, un emoji o signos),
    # sale escrito sin intentar la voz.
    if not any(c.isalnum() for c in _limpiar(texto)):
        return False, "no queda nada que decir"
    tramos = partir_en_tramos(texto)
    if len(tramos) > tope_de_tramos():
        return False, f"saldrian {len(tramos)} notas y el tope son {tope_de_tramos()}"
    por = "la pidió Atlas" if pedido else "él pidió hablar con notas de voz"
    return True, f"{len(tramos)} nota(s), {por}"


# Trocear

def partir_en_tramos(texto: str, tope: int = 0) -> list:
    """Tramos que se puedan decir de una tirada.

    Corta por párrafos, frases, comas y espacios; nunca dentro de una palabra.

    Trocea el texto crudo: `limpiar_para_voz` convierte los saltos y perdería los párrafos.
    """
    tope = tope or tope_de_tramo()
    crudo = (texto or "").strip()
    if not crudo:
        return []

    piezas = [p.strip() for p in _PARRAFO.split(crudo) if p.strip()]
    if not piezas:
        piezas = [crudo]

    # Un párrafo que no cabe se parte antes de juntar piezas; si no, se pasaría del tope.
    sueltas = []
    for p in piezas:
        sueltas.extend(_partir_uno(p, tope))

    # Reparte el texto parejo entre el número de notas que fija el tope, en vez de llenar
    # la primera y dejar la última con las sobras.
    total = len(_limpiar(crudo))
    cuantas = max(1, -(-total // tope))
    objetivo = max(1, -(-total // cuantas))

    # Gana el reparto con menos notas: el parejo o el llenado con el tope.
    # Un párrafo que pasa el objetivo por poco puede abrir una nota de más.
    parejo = _juntar(sueltas, objetivo)
    holgado = _juntar(sueltas, tope)
    tramos = parejo if len(parejo) <= len(holgado) else holgado

    # Un tramo final muy corto se junta con el anterior solo si el resultado
    # no pasa del tope.
    if len(tramos) >= 2 and len(_limpiar(tramos[-1])) < TRAMO_HUERFANO:
        junto = tramos[-2] + "\n\n" + tramos[-1]
        # Se compara con el tope exacto, sin margen: así ninguna nota se pasa.
        if len(_limpiar(junto)) <= tope:
            tramos[-2:] = [junto]

    return tramos


def _juntar(piezas: list, limite: int) -> list:
    """Pega piezas seguidas mientras quepan bajo `limite`."""
    tramos = []
    for pieza in piezas:
        if tramos and len(_limpiar(tramos[-1] + " " + pieza)) <= limite:
            tramos[-1] = tramos[-1] + PARRAFO_APARTE + pieza
        else:
            tramos.append(pieza)
    return tramos


def _partir_uno(parrafo: str, tope: int) -> list:
    """Un parrafo en trozos que quepan, bajando de frase a coma a espacio."""
    if len(_limpiar(parrafo)) <= tope:
        return [parrafo]

    frases = [f for f in _FIN_DE_FRASE.split(parrafo) if f and f.strip()]
    if len(frases) <= 1:
        return _partir_a_lo_bruto(parrafo, tope)

    salida, actual = [], ""
    for f in frases:
        candidato = (actual + " " + f).strip() if actual else f
        if actual and len(_limpiar(candidato)) > tope:
            salida.append(actual)
            actual = f
        else:
            actual = candidato
        # Una frase más larga que el tope se parte sola, y lo que sobre sigue acumulándose.
        if len(_limpiar(actual)) > tope:
            trozos = _partir_a_lo_bruto(actual, tope)
            salida.extend(trozos[:-1])
            actual = trozos[-1]
    if actual.strip():
        salida.append(actual)
    return salida


def _partir_a_lo_bruto(texto: str, tope: int) -> list:
    """Último recurso: corta por comas o, sin ellas, por espacios; nunca dentro de una palabra."""
    salida, resto = [], texto.strip()
    while len(_limpiar(resto)) > tope:
        corte = _corte_que_quepa(resto, tope)
        salida.append(resto[:corte].strip())
        resto = resto[corte:].strip()
    if resto:
        salida.append(resto)
    return salida


def _corte_que_quepa(resto: str, tope: int) -> int:
    """Dónde cortar el texto crudo para que el limpio no pase del tope.

    El tope se mide sobre el limpio, y el crudo es igual o más largo. Si aún no cabe, la ventana
    se estrecha y se prueba otra vez.
    """
    limpio = max(1, len(_limpiar(resto)))
    ventana = min(len(resto), max(1, int(tope * (len(resto) / limpio))))
    corte = ventana
    for _ in range(8):
        corte = resto.rfind(", ", int(ventana * 0.5), ventana)
        if corte > 0:
            corte += 2
        else:
            corte = resto.rfind(" ", int(ventana * 0.5), ventana)
            if corte <= 0:
                # Si no hay coma ni espacio en la mitad de la ventana (una dirección larga, por
                # ejemplo), se corta por donde sea.
                return ventana
            corte += 1
        if len(_limpiar(resto[:corte])) <= tope:
            return corte
        ventana = max(1, int(ventana * 0.85))
    return corte



# Sintetizar

async def sintetizar(texto: str):
    """Sintetiza el tramo en Ogg/Opus. Devuelve (ogg, segundos, rayitas).

    `rayitas` es la forma de onda de la burbuja. Se calculan aquí, donde están las muestras: el
    motor de Go recibe el fichero cerrado.
    """
    from core.voice import voz_caida  # Ya cargado por `llamadas_voz`.
    from modulos.whatsapp import llamadas_voz

    hablado = _limpiar(texto)
    if not hablado:
        return b"", 0.0, b""

    # `llamadas_voz` ya reintenta los fallos de Microsoft.
    # La etiqueta `grabando` reintenta sin conexión de reserva por tramo: nadie espera al teléfono.
    voz = llamadas_voz.VozParaLlamada(
        llamadas_voz.VOZ, llamadas_voz.VELOCIDAD, llamadas_voz.TONO)
    puede, motivo = voz.disponible()
    if not puede:
        # Una librería que falta también cuenta como fallo de voz. Sin esta anotación, el
        # supervisor creería que la voz funciona.
        llamadas_voz.anotar_sintesis(RuntimeError(motivo))
        raise RuntimeError(motivo)
    import numpy as np
    import soundfile as sf
    # Con la voz caída se sigue intentando, con tope corto: cada nota que sale
    # confirma que la voz volvió. Los trozos largos topan en 20 s.
    tope = SEGUNDOS_MAXIMOS_POR_TRAMO
    if voz_caida():
        tope = (llamadas_voz.SEGUNDOS_MAXIMOS_SINTESIS if len(hablado) <= llamadas_voz.LARGO_TROZO
                else min(20.0, SEGUNDOS_MAXIMOS_POR_TRAMO))
    mp3 = await voz._mp3(hablado, etiqueta="grabando", tope=tope)
    if not mp3:
        return b"", 0.0, b""

    muestras, frecuencia = sf.read(io.BytesIO(bytes(mp3)), dtype="float32",
                                   always_2d=False)
    if getattr(muestras, "ndim", 1) > 1:
        muestras = muestras.mean(axis=1)

    salida = io.BytesIO()
    # Escribe a la frecuencia nativa: Opus admite 8/12/16/24/48 kHz y Edge da 24.
    # Con 48 no remuestrea y suena al doble de rápido.
    sf.write(salida, muestras, int(frecuencia), format="OGG", subtype="OPUS")
    return (salida.getvalue(),
            len(muestras) / float(frecuencia),
            _rayitas(muestras, np))


def _rayitas(muestras, np) -> bytes:
    """Devuelve las 64 barras de la burbuja, cada una de 0 a 100.

    Cada barra es el RMS de una de 64 ventanas iguales, normalizado al pico.
    Se usa RMS y no el máximo: un chasquido aplastaría las demás barras.
    """
    if int(getattr(muestras, "size", 0)) <= 0:
        return bytes(64)
    trozos = np.array_split(muestras, 64)
    niveles = np.array([float(np.sqrt(np.mean(np.square(t)))) if t.size else 0.0
                        for t in trozos])
    pico = float(niveles.max()) if niveles.size else 0.0
    if pico <= 0:
        return bytes(64)
    return bytes((niveles / pico * 100).clip(0, 100).astype("uint8").tolist())


# Mandar

def por_que_no(error) -> str:
    """Explica en palabras por qué no salió una nota, para la consola y el registro.

    La explicación sale de `core.voice.explicar_fallo`, que no carga nada nuevo:
    quien intentó sintetizar ya la tiene cargada.
    """
    try:
        from core.voice import explicar_fallo
        return explicar_fallo(error)
    except Exception:
        return str(error)


async def mandar_o_escribir(puente, chat: str, texto: str, pedido=None) -> tuple:
    """Manda la nota hablada o, si no se puede, escrita. Devuelve `(hablado, salio)`.

    `salio` es False solo si `send_text` da False: un None puede haber llegado.
    Las excepciones de `send_text` no se capturan.
    """
    hablarlo, motivo = decidir(texto, pedido)
    if hablarlo:
        print(f"[WhatsApp/Voz] sale hablado: {motivo}.")
        try:
            if await mandar(puente, chat, texto):
                return True, True
        except Exception as e:
            # Es el contrato del envío, no el envío: un fallo del servicio de voz
            # no puede dejar un mensaje sin entregar.
            print(f"[WhatsApp/Voz] no se pudo mandar hablado ({por_que_no(e)}); va escrito.")
    resultado = await puente.send_text(chat, texto)
    return False, resultado is not False


async def mandar(puente, chat: str, texto: str) -> bool:
    """Manda el texto como notas de voz. Devuelve True solo si salen todas.

    False: hay que mandar el texto escrito entero; no hay éxito parcial.
    Los enlaces van después, en un mensaje corto aparte.
    """
    tramos = partir_en_tramos(texto)
    if not tramos:
        return False

    # Muestra "grabando audio" mientras se sintetiza.
    # Si el puente no admite este estado, el fallo se registra: es un cambio de contrato.
    await puente.set_typing(chat, True, audio=True)

    carpeta = tempfile.mkdtemp(prefix="atlas-nota-", dir=rutas.temporales_dir())
    try:
        # Sintetiza en paralelo y envía en orden:
        # la última nota no espera a las anteriores.
        limite = asyncio.Semaphore(SINTESIS_A_LA_VEZ)

        async def _uno(t):
            async with limite:
                return await sintetizar(t)

        tareas = [asyncio.ensure_future(_uno(t)) for t in tramos]
        try:
            for i, tarea in enumerate(tareas, start=1):
                ogg, segundos, rayitas = await tarea
                if not ogg:
                    print(f"[WhatsApp/Voz] el tramo {i}/{len(tramos)} no se pudo "
                          f"sintetizar; la respuesta sale escrita.")
                    return False
                ruta = os.path.join(carpeta, f"nota-{i:02d}.ogg")
                with open(ruta, "wb") as f:
                    f.write(ogg)
                salio = await puente.send_file(
                    chat, ruta, mimetype=MIMETYPE, ptt=True,
                    seconds=int(round(segundos)), waveform=rayitas)
                # `None` significa que salió sin acuse (ver `puente_go._con_acuse`).
                # No se reintenta, porque la nota se duplicaría: se da por buena, como el texto.
                if salio is False:
                    print(f"[WhatsApp/Voz] la nota {i}/{len(tramos)} no salio; "
                          f"la respuesta sale escrita.")
                    return False
                print(f"[WhatsApp/Voz] nota {i}/{len(tramos)} enviada "
                      f"({segundos:.0f}s, {len(ogg) >> 10} KB).")
        finally:
            for tarea in tareas:
                if not tarea.done():
                    tarea.cancel()
                elif not tarea.cancelled() and tarea.exception() is not None:
                    # Consultar la excepción evita el aviso "Task exception was never
                    # retrieved" cuando el recolector descarta la tarea fallida.
                    pass

        enlaces = enlaces_de(texto)
        if enlaces:
            # Si los enlaces no salen, devuelve False: la voz calla las direcciones
            # y este mensaje es su única salida.
            # Un None se da por bueno.
            if (await puente.send_text(chat, "\n".join(enlaces))) is False:
                print("[WhatsApp/Voz] los enlaces no salieron; "
                      "la respuesta sale escrita.")
                return False
        return True
    finally:
        shutil.rmtree(carpeta, ignore_errors=True)
        # Apaga el indicador de grabación al terminar, aunque el envío falle.
        # WhatsApp lo caduca solo, pero si se dejara encendido nadie más lo apagaría.
        try:
            await puente.set_typing(chat, False)
        except Exception:
            pass
