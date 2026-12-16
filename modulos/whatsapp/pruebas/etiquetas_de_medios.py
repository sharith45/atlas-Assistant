# -*- coding: utf-8 -*-
"""Banco de pruebas de las etiquetas de medios y del barrido de `archivos/medios/`.

Sin llamar al modelo; `rutas` va a una carpeta temporal.
"""
import asyncio
import io
import os
import shutil
import sys
import tempfile
import time

if __name__ == "__main__" and __package__ is None:      # ejecutable a pelo
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))

from modulos.whatsapp import almacen, medios, rutas
from modulos.whatsapp.router import RouterDeWhatsApp

CHAT = "67311549579268@lid"


class _LibretaDePrueba:
    """Libreta de prueba aislada en una carpeta temporal."""

    def __enter__(self):
        self.carpeta = tempfile.mkdtemp(prefix="atlas_wa_etiquetas_")
        self._reales = (rutas.almacen_dir, rutas.mensajes_dir)
        mensajes = os.path.join(self.carpeta, "chats")
        os.makedirs(mensajes, exist_ok=True)
        rutas.almacen_dir = lambda: self.carpeta
        rutas.mensajes_dir = lambda: mensajes
        self.limpiar()
        return self

    def limpiar(self):
        # La libreta escribe en diferido: hay que bajarla a disco antes de borrar,
        # o lo pendiente reaparece después.
        almacen.bajar_a_disco()
        almacen._contactos_cache = None
        almacen._chats_cache = None
        almacen._historiales_cache.clear()

    def __exit__(self, *_):
        almacen.bajar_a_disco()
        rutas.almacen_dir, rutas.mensajes_dir = self._reales
        shutil.rmtree(self.carpeta, ignore_errors=True)


class _Recogido:
    """Lo que salió del router, sin agente ni modelo detrás."""

    def __init__(self):
        self.para_el_agente = None       # lo que se le manda a `atender`
        self.como_propio = None          # lo que se guarda de `from_me`


def _armazon(recogido: _Recogido, bucle):
    """Router falso con los métodos reales colgados: no son copias, así que si `_resolver_medio` o
    `_repartir` fallan, la prueba falla.
    """
    caja = recogido

    class _Agente:
        @staticmethod
        async def atender(chat_id, nombre, texto, **kw):
            caja.para_el_agente = texto

        @staticmethod
        def registrar_mensaje_propio(chat_id, texto, **kw):
            caja.como_propio = texto

    class _Gui:
        agent_loop = bucle

    class _Armazon:
        _apagado_a_proposito = False
        gui = _Gui()
        agente = _Agente()
        puente = object()               # basta con que no sea None
        _resolver_medio = RouterDeWhatsApp._resolver_medio
        _repartir = RouterDeWhatsApp._repartir
        _al_agente_del_chat = RouterDeWhatsApp._al_agente_del_chat
        # Hay que colgar `_en_el_bucle`: `_al_agente_del_chat` despacha por él, y una excepción de
        # `atender` no se pierde en silencio.
        _en_el_bucle = RouterDeWhatsApp._en_el_bucle

        def _aprender_quien_escribio(self, evento):
            pass                        # se prueba en `identidad.py`

        def _al_canal_admin(self, evento):
            return True

        async def _guardar_imagen_para_el_conversacional(self, evento):
            pass

    return _Armazon()


async def _pasar_por_el_router(evento, transcripcion=None, descripcion=None):
    """Mete el evento por el camino real y devuelve lo que salió."""
    recogido = _Recogido()
    armazon = _armazon(recogido, asyncio.get_running_loop())

    reales = (medios.transcribir, medios.describir_imagen, medios.limpiar)
    async def _transcribir(*a, **k):
        return transcripcion
    async def _describir(*a, **k):
        return descripcion
    medios.transcribir, medios.describir_imagen = _transcribir, _describir
    medios.limpiar = lambda *a, **k: None
    try:
        await RouterDeWhatsApp._resolver_medio(armazon, evento)
        # `_al_agente_del_chat` despacha con `run_coroutine_threadsafe`: ceder el turno al bucle.
        for _ in range(3):
            await asyncio.sleep(0)
    finally:
        medios.transcribir, medios.describir_imagen, medios.limpiar = reales
    return recogido


def _veces(texto, etiqueta):
    return (texto or "").count(etiqueta)


# Casos de prueba.

_CASOS = []


def caso(titulo):
    def envoltura(f):
        _CASOS.append((titulo, f))
        return f
    return envoltura


@caso("Un sticker de un contacto lleva UNA etiqueta, no dos")
async def _():
    r = await _pasar_por_el_router(
        {"chat": CHAT, "image_path": "/tmp/x.webp", "is_sticker": True,
         "message_id": "S1", "timestamp": time.time()},
        descripcion="Un gatito saltando fuera de su arenera")
    texto = r.para_el_agente
    ok = _veces(texto, "(sticker)") == 1 and "gatito" in (texto or "")
    return ok, repr(texto)


@caso("Una nota de voz lleva UNA etiqueta, y la transcripción entera detrás")
async def _():
    r = await _pasar_por_el_router(
        {"chat": CHAT, "audio_path": "/tmp/x.ogg",
         "message_id": "A1", "timestamp": time.time()},
        transcripcion="hola, ¿cómo vas? una preguntica")
    texto = r.para_el_agente
    ok = (_veces(texto, "(nota de voz)") == 1
          and "una preguntica" in (texto or ""))
    return ok, repr(texto)


@caso("Una imagen CON pie: la etiqueta, lo que escribió la persona, y cómo se ve")
async def _():
    r = await _pasar_por_el_router(
        {"chat": CHAT, "image_path": "/tmp/x.jpg", "text": "¿esto cuánto te salió?",
         "message_id": "I1", "timestamp": time.time()},
        descripcion="un recibo de la tienda")
    texto = r.para_el_agente
    ok = (_veces(texto, "(imagen)") == 1
          and "¿esto cuánto te salió?" in (texto or "")
          and "un recibo" in (texto or ""))
    return ok, repr(texto)


@caso("El sticker que manda el USUARIO desde su teléfono también llega etiquetado")
async def _():
    # `registrar_mensaje_propio` guarda el texto tal cual, sin etiqueta: quien la pone es la
    # fuente, no el historial.
    r = await _pasar_por_el_router(
        {"chat": CHAT, "image_path": "/tmp/x.webp", "is_sticker": True,
         "from_me": True, "message_id": "S2", "timestamp": time.time()},
        descripcion="Un pulgar arriba")
    texto = r.como_propio
    ok = _veces(texto, "(sticker)") == 1 and "pulgar" in (texto or "")
    return ok, repr(texto)


@caso("Un sticker que no se pudo mirar se cuenta, y sin etiqueta de más")
async def _():
    r = await _pasar_por_el_router(
        {"chat": CHAT, "image_path": "/tmp/x.webp", "is_sticker": True,
         "sticker_emoji": "😹", "message_id": "S3", "timestamp": time.time()},
        descripcion=None)
    texto = r.para_el_agente or ""
    ok = "no se pudo ver" in texto and "sticker" in texto
    return ok, repr(texto)


@caso("Nadie fuera de `_resolver_medio` vuelve a etiquetar (las banderas siguen muertas)")
async def _():
    # Si reaparece una bandera (`transcrito_de_voz`, `descrito_de_imagen`, `era_sticker`), alguien
    # etiqueta fuera de la fuente.
    ruta = os.path.join(os.path.dirname(__file__), "..", "router.py")
    fuente = io.open(os.path.abspath(ruta), encoding="utf-8").read()
    revividas = [b for b in ("transcrito_de_voz", "descrito_de_imagen", "era_sticker")
                 if b in fuente]
    return not revividas, f"banderas revividas: {revividas}"


# Nombres reales que conviven en `archivos/medios/`.
# Los del motor de Go son de paso; los demás son de Atlas o de quien le habla.
_DEL_MOTOR = [
    "audio-1757900000000000.ogg",              # bajar(), prefijo "audio"
    "imagen-1757900000000001.jpg",             # bajar(), prefijo "imagen"
    "sticker-1757900000000002.webp",           # bajar(), prefijo "sticker"
    "doc-1757900000000003.pdf",                # bajarDocumento(), sin nombre
    "1757900000000004_Manejo de Objeciones.pdf",   # bajarDocumento(), con nombre
]
_DE_ATLAS = [
    "imagen_20260915_185703_309.jpg",          # core/image_service.py
    "wa_imagen_20260917_144613_373.jpg",  # copia del chat Tú
    "adjunto_20260917_0_123.png",              # core/conversational_loop.py
    "front_20260917_captura.png",              # core/web_server.py
]
# Del motor, recién bajado: se está procesando ahora mismo.
_RECIEN_BAJADO = "audio-1757999999999999.ogg"


@caso("El barrido se lleva lo del motor y NO toca lo que generó Atlas")
async def _():
    # `barrer_huerfanos` borra por fecha lo que lista `os.listdir`, sin mirar el origen:
    # `medios_dir()` también recoge lo que genera Atlas.
    carpeta = tempfile.mkdtemp(prefix="atlas_wa_barrido_")
    real = rutas.medios_dir
    rutas.medios_dir = lambda: carpeta
    try:
        viejo = time.time() - 2 * 3600
        for nombre in _DEL_MOTOR + _DE_ATLAS:
            ruta = os.path.join(carpeta, nombre)
            io.open(ruta, "wb").write(b"x")
            os.utime(ruta, (viejo, viejo))
        io.open(os.path.join(carpeta, _RECIEN_BAJADO), "wb").write(b"x")

        barridos = medios.barrer_huerfanos()
        quedan = set(os.listdir(carpeta))

        # Comprueba que se borre lo temporal y nada más; si no, el disco crece.
        sobrevivio_del_motor = sorted(quedan & set(_DEL_MOTOR))
        desaparecio_de_atlas = sorted(set(_DE_ATLAS) - quedan)
        ok = (barridos == len(_DEL_MOTOR)
              and not sobrevivio_del_motor
              and not desaparecio_de_atlas
              and _RECIEN_BAJADO in quedan)
        return ok, (f"barridos={barridos} · del motor sin barrer="
                    f"{sobrevivio_del_motor} · de Atlas borrados="
                    f"{desaparecio_de_atlas} · recién bajado="
                    f"{'sigue' if _RECIEN_BAJADO in quedan else 'BORRADO'}")
    finally:
        rutas.medios_dir = real
        shutil.rmtree(carpeta, ignore_errors=True)


async def _correr():
    print("Banco de pruebas: la etiqueta de los medios\n" + "=" * 44)
    fallos = 0
    with _LibretaDePrueba() as libreta:
        for titulo, prueba in _CASOS:
            libreta.limpiar()
            try:
                ok, detalle = await prueba()
            except Exception as e:
                ok, detalle = False, f"{type(e).__name__}: {e}"
            print(f"  [{'OK ' if ok else 'MAL'}] {titulo}")
            if not ok:
                fallos += 1
                print(f"        -> {detalle}")
    print(f"\n{len(_CASOS) - fallos}/{len(_CASOS)} casos bien.")
    return 1 if fallos else 0


def main() -> int:
    return asyncio.run(_correr())


if __name__ == "__main__":
    sys.exit(main())
