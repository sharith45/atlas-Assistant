# -*- coding: utf-8 -*-
"""Convierte a texto notas de voz, stickers e imágenes de WhatsApp.

No van por la tabla de roles de `core/config.py`: exigen un modelo multimodal.
"""
import asyncio
import os
import re
import time
from collections import deque
from typing import Optional

# Modelo que oye y mira; por defecto, el mismo modelo rápido de Google que conversa, cambiable por
# variable de entorno.
_MODELO_POR_DEFECTO = "gemini-flash-lite-latest"

# Las notas de voz las transcribe `core/oido.py` (ver `transcribir`), no este módulo.

# Para los stickers se pide la intención de quien lo manda (reírse, saludar,
# decir que sí, quejarse), no un inventario de lo que se ve.
_INSTRUCCION_STICKER = (
    "Alguien te mandó esto como sticker en una conversación de WhatsApp. "
    "En UNA frase corta, en español, di qué se ve y sobre todo qué quiere "
    "decir con él (saludar, reírse, decir que sí, quejarse, lo que sea). "
    "Responde SOLO con esa frase, sin comillas ni preámbulo. Si no se "
    "distingue nada, responde exactamente: (no se distingue)"
)

# Para las fotos se pide el contenido útil (lugar, recibo, texto legible), no la
# intención.
_INSTRUCCION_IMAGEN = (
    "Alguien te mandó esta imagen en una conversación de WhatsApp. "
    "Descríbela en una o dos frases cortas, en español, quedándote con lo "
    "que de verdad importaría para contestarle: qué se ve, y si hay texto "
    "legible (un recibo, una captura, un cartel), qué dice. Responde SOLO "
    "con esa descripción. Si no se distingue nada, responde exactamente: "
    "(no se distingue)"
)


def _modelo() -> str:
    """Devuelve el modelo de visión, que describe imágenes y stickers; las notas de voz van por
    `core/oido.py`.

    Acepta también la variable `..._TRANSCRIPTION_MODEL` por compatibilidad.
    """
    return (os.getenv("ATLAS_WHATSAPP_VISION_MODEL")
            or os.getenv("ATLAS_WHATSAPP_TRANSCRIPTION_MODEL")
            or _MODELO_POR_DEFECTO)


def disponible() -> bool:
    """Indica si se pueden describir imágenes y stickers (necesita `GOOGLE_API_KEY`).

    El audio tiene su propio `disponible()` y su clave (`VOZ_ATLAS`) en `core/oido.py`.
    """
    if not os.getenv("GOOGLE_API_KEY"):
        return False
    try:
        import google.genai  # noqa: F401
        return True
    except Exception:
        return False


# Respuestas del modelo que significan que no pudo con el archivo. Se tratan como
# vacías, no como una descripción válida.
_RESPUESTAS_VACIAS = {"(inaudible)", "(no se distingue)"}


def _leer_medio(ruta: str, mimetype: str, instruccion: str,
                datos: bytes = b"") -> Optional[str]:
    """Llamada síncrona al modelo: los métodos públicos la ejecutan en un hilo.

    `datos` sustituye al archivo si ya se leyó y se borró.
    """
    from google import genai
    from google.genai import types

    if not datos:
        with open(ruta, "rb") as f:
            datos = f.read()
    if not datos:
        return None

    cliente = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
    respuesta = cliente.models.generate_content(
        model=_modelo(),
        contents=[instruccion, types.Part.from_bytes(data=datos, mime_type=mimetype)],
    )
    texto = (getattr(respuesta, "text", "") or "").strip()
    if not texto or texto in _RESPUESTAS_VACIAS:
        return None
    return texto


# Intentos y esperas antes de cada uno. Rendirse al primero pierde la nota: quien llama borra el
# archivo enseguida (`medios.limpiar`).
_INTENTOS = (0.0, 4.0, 10.0)

# Segundos que espera el turno del chat del usuario a la descripción de su foto. Sin ella el turno
# sale igual; no debe quedarse parado.
SEGUNDOS_PARA_LA_FOTO_DEL_DUENO = 10.0


# Lecturas de fondo de una en una y con techo por minuto, para no agotar la cuota compartida con la
# conversación. Se ajusta en el `.env`.
def _cuantos(clave: str, por_defecto: int) -> int:
    try:
        from modulos.whatsapp.rutas import leer_del_env
        return max(1, int(leer_del_env(clave) or por_defecto))
    except (TypeError, ValueError, ImportError):
        return por_defecto


# Lecturas simultáneas: una, son llamadas de fondo.
MEDIOS_A_LA_VEZ = _cuantos("ATLAS_MEDIOS_A_LA_VEZ", 1)
# Lecturas por minuto sobre el total de la clave. Por defecto son 6; el resto
# queda para la conversación.
MEDIOS_POR_MINUTO = _cuantos("ATLAS_MEDIOS_POR_MINUTO", 6)

_torno = None
_ultimas: "deque" = deque()


def _el_torno():
    """Crea el semáforo en la primera llamada: al importar no hay bucle."""
    global _torno
    if _torno is None:
        _torno = asyncio.Semaphore(MEDIOS_A_LA_VEZ)
    return _torno


async def _pedir_turno() -> None:
    """Espera hasta que haya hueco dentro del límite por minuto.

    El semáforo solo limita la concurrencia: el límite por minuto guarda los arranques recientes.
    """
    while True:
        ahora = time.monotonic()
        while _ultimas and ahora - _ultimas[0] >= 60.0:
            _ultimas.popleft()
        if len(_ultimas) < MEDIOS_POR_MINUTO:
            _ultimas.append(ahora)
            return
        espera = 60.0 - (ahora - _ultimas[0])
        print(f"[WhatsApp/Medios] {len(_ultimas)} lecturas en el último minuto; "
              f"esta espera {espera:.0f}s para no quitarle cuota a la conversación.")
        await asyncio.sleep(max(0.5, espera))


def _es_pasajero(error: Exception) -> bool:
    """Indica si el error merece reintento: saturación o corte de red, sí; clave inválida o archivo
    rechazado, no.
    """
    detalle = str(error).lower()
    return any(p in detalle for p in (
        "503", "429", "500", "502", "504", "unavailable", "overloaded",
        "high demand", "rate limit", "resource_exhausted", "timeout",
        "deadline", "connection", "temporarily",
    ))


async def _en_hilo(ruta: str, mimetype: str, instruccion: str, etiqueta: str,
                   segundos: float, datos: bytes = b"",
                   sin_cola: bool = False) -> Optional[str]:
    """Llamada en un hilo (el SDK es síncrono) con tope de tiempo contra cuelgues de red.
    `sin_cola` hace un solo intento, sin torno ni límite por minuto.
    """
    if not datos and (not ruta or not os.path.isfile(ruta)):
        return None
    if not disponible():
        print(f"[WhatsApp/{etiqueta}] Llegó algo que no es texto pero no hay GOOGLE_API_KEY para leerlo.")
        return None

    if sin_cola:
        # Con `sin_cola`, la foto del usuario se describe antes de su turno; si tarda, va sin
        # descripción.
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(_leer_medio, ruta, mimetype, instruccion, datos),
                timeout=segundos,
            )
        except Exception as e:
            print(f"[WhatsApp/{etiqueta}] Sin descripción ({type(e).__name__}: "
                  f"{str(e)[:80]}); el turno sigue sin ella.")
            return None

    for intento, espera in enumerate(_INTENTOS, start=1):
        if espera:
            await asyncio.sleep(espera)
        try:
            # El turno se pide en cada intento, no una vez por archivo: un reintento también
            # gasta cuota.
            async with _el_torno():
                await _pedir_turno()
                return await asyncio.wait_for(
                    asyncio.to_thread(_leer_medio, ruta, mimetype, instruccion, datos),
                    timeout=segundos,
                )
        except Exception as e:
            if intento == len(_INTENTOS) or not _es_pasajero(e):
                print(f"[WhatsApp/{etiqueta}] No se pudo procesar el archivo: {e}")
                return None
            print(f"[WhatsApp/{etiqueta}] Fallo pasajero ({str(e)[:80]}); "
                  f"reintento {intento + 1} de {len(_INTENTOS)}.")
    return None


async def transcribir(ruta: str, mimetype: str = "") -> Optional[str]:
    """Devuelve el texto de una nota de voz, o `None` si no se entendió nada.

    Usa el reconocedor del micrófono (`core/oido.py`): solo transcribe, no interpreta, y no gasta
    cuota del modelo de chat.
    """
    if not ruta or not os.path.isfile(ruta):
        return None
    try:
        from core import oido
    except Exception as e:
        print(f"[WhatsApp/Voz] No hay con qué oír: {e}")
        return None

    ok, motivo = oido.disponible()
    if not ok:
        print(f"[WhatsApp/Voz] Llegó una nota de voz y no puedo oírla: {motivo}")
        return None

    # Con `ATLAS_LOGS=1` muestra por dónde se transcribe; sin él no se expone la URL del servicio.
    from core.registro import logs_tecnicos as _logs_tecnicos
    if _logs_tecnicos():
        print(f"[WhatsApp/Voz] {os.path.basename(ruta)} -> {oido.donde_se_oye()}")
    else:
        print(f"[WhatsApp/Voz] transcribiendo {os.path.basename(ruta)}...")
    t0 = time.monotonic()
    try:
        # El tope es generoso: una nota larga tarda, y cortarla a medias es peor que esperar.
        texto = await asyncio.wait_for(
            asyncio.to_thread(oido.a_texto, ruta), timeout=180.0)
    except asyncio.TimeoutError:
        print("[WhatsApp/Voz] La nota de voz tardó demasiado en transcribirse.")
        return None
    except Exception as e:
        print(f"[WhatsApp/Voz] No se pudo transcribir: {e}")
        return None

    texto = (texto or "").strip()
    print(f'[WhatsApp/Voz] {time.monotonic() - t0:.1f}s -> '
          f'{texto if texto else "(no se entendió nada)"}')
    return texto or None


async def describir_imagen(ruta: str, mimetype: str = "", es_sticker: bool = False,
                           datos: bytes = b"", del_dueno: bool = False) -> Optional[str]:
    """Describe una foto o un sticker en una frase, o `None` si no se pudo; de un sticker, lo que
    quiere decir.

    `del_dueno`: un intento, sin cola, con `SEGUNDOS_PARA_LA_FOTO_DEL_DUENO`.
    """
    instruccion = _INSTRUCCION_STICKER if es_sticker else _INSTRUCCION_IMAGEN
    etiqueta = "Sticker" if es_sticker else "Imagen"
    return await _en_hilo(ruta, mimetype or "image/webp", instruccion, etiqueta,
                          SEGUNDOS_PARA_LA_FOTO_DEL_DUENO if del_dueno else 60.0,
                          datos=datos, sin_cola=del_dueno)


# Antigüedad a partir de la cual un medio del motor se da por abandonado: una hora,
# muy por encima de cualquier tope de transcripción.
_HORAS_ANTES_DE_BARRER = 1

# Solo se barren los medios del motor de Go (`audio-`, `imagen-`, `sticker-`, `doc-`, `<nano>_`).
# El guion importa: `imagen_` es de Atlas.
_NOMBRES_DEL_MOTOR = re.compile(r"^(?:audio|imagen|sticker|doc)-\d{10,}\.|^\d{10,}_")


def barrer_huerfanos() -> int:
    """Borra los medios del motor que quedaron sin procesar en un arranque anterior.

    Solo toca los nombres de `_NOMBRES_DEL_MOTOR`. Se ejecuta al arrancar el módulo.
    """
    import time as _time
    from modulos.whatsapp import rutas
    limite = _time.time() - _HORAS_ANTES_DE_BARRER * 3600
    barridos = 0
    try:
        carpeta = rutas.medios_dir()
        for nombre in os.listdir(carpeta):
            if not _NOMBRES_DEL_MOTOR.match(nombre):
                continue
            ruta = os.path.join(carpeta, nombre)
            try:
                if os.path.isfile(ruta) and os.path.getmtime(ruta) < limite:
                    os.remove(ruta)
                    barridos += 1
            except OSError:
                continue
    except OSError:
        return 0
    if barridos:
        print(f"[WhatsApp/Medios] {barridos} archivo(s) a medio procesar de un arranque "
              f"anterior; se borran.")
    return barridos


def limpiar(ruta: str) -> None:
    """Borra el archivo una vez convertido a texto: lo que se guarda es el texto (ver
    `modulos/whatsapp/almacen.py`).
    """
    try:
        if ruta and os.path.isfile(ruta):
            os.remove(ruta)
    except OSError:
        pass
