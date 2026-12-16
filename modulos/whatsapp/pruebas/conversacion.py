# -*- coding: utf-8 -*-
"""Comprueba la conversación: presentación única, no interrumpir al escribir y mensajes en espera.

Uso: python -m modulos.whatsapp.pruebas.conversacion
"""
import asyncio
import os
import shutil
import sys
import tempfile
import time

if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))

from modulos.whatsapp import almacen, rutas
from modulos.whatsapp.agente import (
    AgenteDeContactos, _turnos_del_chat, _SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO,
    _SEGUNDOS_PARA_LLAMARLO_ATRASADO,
)


class _LibretaDePrueba:
    def __enter__(self):
        self.carpeta = tempfile.mkdtemp(prefix="atlas_wa_conversa_")
        self._reales = (rutas.almacen_dir, rutas.mensajes_dir)
        mensajes = os.path.join(self.carpeta, "chats")
        os.makedirs(mensajes, exist_ok=True)
        rutas.almacen_dir = lambda: self.carpeta
        rutas.mensajes_dir = lambda: mensajes
        self.limpiar()
        return self

    def limpiar(self):
        # Volcar la libreta antes de borrar: escribe en diferido (`almacen.bajar_a_disco`); si no,
        # lo guardado baja a disco después del borrado.
        almacen.bajar_a_disco()
        almacen._contactos_cache = None
        almacen._chats_cache = None
        almacen._historiales_cache.clear()
        for carpeta in (self.carpeta, rutas.mensajes_dir()):
            for archivo in os.listdir(carpeta):
                ruta = os.path.join(carpeta, archivo)
                if os.path.isfile(ruta):
                    os.remove(ruta)

    def __exit__(self, *_):
        almacen.bajar_a_disco()
        rutas.almacen_dir, rutas.mensajes_dir = self._reales
        almacen._contactos_cache = None
        almacen._chats_cache = None
        almacen._historiales_cache.clear()
        shutil.rmtree(self.carpeta, ignore_errors=True)


def _agente():
    """Agente sin GUI: basta para estas pruebas."""
    return AgenteDeContactos(gui=None)


def _dice(chat, quien, texto, hace_segundos=0.0):
    almacen.anotar_mensaje(chat, quien, texto, ts=time.time() - hace_segundos,
                           message_id=f"M{int(time.time() * 1000) % 10 ** 9}")


def _armazon_admin(bucle=None):
    """Router de mentira con los métodos reales colgados: son las mismas funciones, no copias.

    Sin `bucle`, lo encolado se ejecuta en el acto; con uno real se mide el orden de llegada de
    los turnos.
    """
    from modulos.whatsapp.router import RouterDeWhatsApp

    class _BucleAquiMismo:
        @staticmethod
        def call_soon_threadsafe(fn, arg):
            fn(arg)

    class _Cola:
        def __init__(self):
            self.turnos = []

        def put_nowait(self, mensaje):
            self.turnos.append(mensaje)

    class _Gui:
        def __init__(self):
            self.agent_loop = bucle or _BucleAquiMismo()
            self.input_queue = _Cola()
            self.whatsapp_imagenes_pendientes = []
            self.burbujas = []

        def mostrar_burbuja(self, quien, html):
            self.burbujas.append(html)

    class _Armazon:
        _apagado_a_proposito = False
        puente = object()               # basta con que no sea None
        _ev_message = RouterDeWhatsApp._ev_message
        _en_orden = RouterDeWhatsApp._en_orden
        _en_el_bucle = RouterDeWhatsApp._en_el_bucle
        _resolver_medio = RouterDeWhatsApp._resolver_medio
        _repartir = RouterDeWhatsApp._repartir
        _al_canal_admin = RouterDeWhatsApp._al_canal_admin
        _al_agente_del_chat = RouterDeWhatsApp._al_agente_del_chat
        _aprender_quien_escribio = RouterDeWhatsApp._aprender_quien_escribio
        _es_mensaje_antiguo_admin = RouterDeWhatsApp._es_mensaje_antiguo_admin

        def __init__(self):
            self.gui = _Gui()
            self.agente = AgenteDeContactos(gui=None)
            self._orden_admin = asyncio.Lock()
            self._admin_en_vuelo = set()
            # Simula un arranque hace un minuto: lo que llegue ahora no es historial
            # (ver `_es_mensaje_antiguo_admin`).
            self._arranque = time.time() - 60.0

    return _Armazon()


def _texto_del_turno(mensaje):
    """Lo que el bucle conversacional recibe tras partir el sentinel."""
    from core.conversational_loop import WHATSAPP_ADMIN_SEP
    return mensaje.split(WHATSAPP_ADMIN_SEP, 1)[1]


def _con_imagen(texto, marca):
    """El evento tal y como lo deja `_guardar_imagen_para_el_conversacional`."""
    return {
        "chat": CHAT, "text": texto, "timestamp": time.time(),
        "is_self_chat": True, "message_id": f"IMG-{marca}",
        "image_b64": marca, "image_mime": "image/png",
        "imagen_para_el_modelo": {
            "b64": marca, "mime": "image/png", "is_sticker": False,
            "ruta": "", "nota": "[IMAGEN/STICKER ADJUNTO]",
        },
    }


_CASOS = []


def caso(titulo):
    def envoltura(f):
        _CASOS.append((titulo, f))
        return f
    return envoltura


CHAT = "178353181053054@lid"


@caso("La primera vez SÍ se le pide que se presente")
def _(libreta):
    _dice(CHAT, almacen.AUTOR_CONTACTO, "quien habla?")
    orden = _agente()._instruccion_del_turno(
        transmitiendo=False, primera_vez=not almacen.cuando_se_presento_atlas(CHAT))
    return "PRIMERA vez" in orden and "YA TE PRESENTASTE" not in orden, orden[-160:]


@caso("Si ya contestó una vez, se le dice que NO se vuelva a presentar")
def _(libreta):
    _dice(CHAT, almacen.AUTOR_CONTACTO, "quien habla?", hace_segundos=2400)
    _dice(CHAT, almacen.AUTOR_ATLAS, "soy Atlas, la asistente de Sharith", hace_segundos=2340)
    _dice(CHAT, almacen.AUTOR_CONTACTO, "y eso corre en tu pc?")
    presentada = almacen.cuando_se_presento_atlas(CHAT)
    orden = _agente()._instruccion_del_turno(
        transmitiendo=False, primera_vez=not presentada,
        se_presento_hace=time.time() - presentada)
    ok = ("YA TE PRESENTASTE" in orden and "PRIMERA vez" not in orden
          and "39 minutos" in orden)  # la orden indica cuánto hace, no solo que ya se presentó
    return ok, orden[-220:]


@caso("ESTE es el bug real: la presentación sobrevive al recorte del historial")
def _(libreta):
    # El estado de presentación debe sobrevivir al recorte: si sale de la ventana de
    # TOPE_HISTORIAL, Atlas vuelve a presentarse.
    _dice(CHAT, almacen.AUTOR_CONTACTO, "hola", hace_segundos=600)
    _dice(CHAT, almacen.AUTOR_ATLAS, "hola, soy Atlas", hace_segundos=590)
    for i in range(almacen.TOPE_HISTORIAL + 5):
        _dice(CHAT, almacen.AUTOR_CONTACTO, f"cosa {i}", hace_segundos=500 - i * 20)
    quedan = [m for m in almacen.historial(CHAT)
              if almacen.autor_normalizado(m.get("quien")) == almacen.AUTOR_ATLAS]
    # Aun así tiene que saber que ya se presentó, y cuándo.
    hace = time.time() - almacen.cuando_se_presento_atlas(CHAT)
    orden = _agente()._instruccion_del_turno(transmitiendo=False, primera_vez=False,
                                             se_presento_hace=hace)
    ok = (not quedan and 580 < hace < 600 and "YA TE PRESENTASTE" in orden)
    return ok, f"atlas en historial={len(quedan)} hace={hace:.0f}s"


@caso("Si el mensaje lleva rato esperando, se le pide que lo reconozca")
def _(libreta):
    _dice(CHAT, almacen.AUTOR_CONTACTO, "hola?", hace_segundos=900)
    agente = _agente()
    espera = agente._cuanto_lleva_esperando(CHAT)
    orden = agente._instruccion_del_turno(transmitiendo=False, primera_vez=True,
                                          lleva_esperando=espera)
    ok = espera >= _SEGUNDOS_PARA_LLAMARLO_ATRASADO and "esperando respuesta" in orden
    return ok, f"{espera:.0f}s -> {orden[-150:]}"


@caso("Si contesta enseguida, no se inventa una disculpa")
def _(libreta):
    _dice(CHAT, almacen.AUTOR_CONTACTO, "hola?", hace_segundos=8)
    agente = _agente()
    orden = agente._instruccion_del_turno(
        transmitiendo=False, primera_vez=True,
        lleva_esperando=agente._cuanto_lleva_esperando(CHAT))
    return "esperando respuesta" not in orden, orden[-120:]


@caso("El reloj de espera se mide AHORA, no cuando entró el mensaje")
def _(libreta):
    # La espera se mide al consultarla: la marca `demora` se fija al entrar el mensaje,
    # antes de la cortesía de cinco minutos y de la cola del arranque.
    _dice(CHAT, almacen.AUTOR_CONTACTO, "oye", hace_segundos=420)
    espera = _agente()._cuanto_lleva_esperando(CHAT)
    return 410 < espera < 430, f"{espera:.0f}s"


@caso("Si el usuario acaba de escribir, Atlas no se mete")
def _(libreta):
    _dice(CHAT, almacen.AUTOR_USUARIO_DIRECTO, "jajaja naa este es mi asistente", hace_segundos=20)
    _dice(CHAT, almacen.AUTOR_CONTACTO, "como hago eso mano", hace_segundos=5)
    falta = _SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO - (
        time.time() - almacen.cuando_hablo_el_usuario(CHAT))
    return 270 < falta < 285, f"faltan {falta:.0f}s de cortesía"


@caso("Pasados los cinco minutos, Atlas ya puede contestar")
def _(libreta):
    _dice(CHAT, almacen.AUTOR_USUARIO_DIRECTO, "ya vuelvo", hace_segundos=400)
    _dice(CHAT, almacen.AUTOR_CONTACTO, "sigues ahi?", hace_segundos=30)
    falta = _SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO - (
        time.time() - almacen.cuando_hablo_el_usuario(CHAT))
    return falta <= 0, f"faltan {falta:.0f}s (debería ser <= 0)"


@caso("Una instrucción del usuario para Atlas también cuenta como que él está ahí")
def _(libreta):
    _dice(CHAT, almacen.AUTOR_USUARIO_INSTRUCCION, "dile que ya voy", hace_segundos=10)
    falta = _SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO - (
        time.time() - almacen.cuando_hablo_el_usuario(CHAT))
    return falta > 280, f"faltan {falta:.0f}s"


@caso("Un contacto muy hablador no puede empujar al usuario fuera de la ventana")
def _(libreta):
    # Un contacto muy hablador no debe sacar del historial lo que escribió el usuario:
    # Atlas podría meterse justo cuando el usuario está escribiendo.
    _dice(CHAT, almacen.AUTOR_USUARIO_DIRECTO, "espérame que ya te digo", hace_segundos=20)
    for i in range(almacen.TOPE_HISTORIAL + 5):
        _dice(CHAT, almacen.AUTOR_CONTACTO, f"globo {i}", hace_segundos=15 - i * 0.5)
    del_usuario = [m for m in almacen.historial(CHAT)
                   if almacen.autor_normalizado(m.get("quien")) == almacen.AUTOR_USUARIO_DIRECTO]
    falta = _SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO - (
        time.time() - almacen.cuando_hablo_el_usuario(CHAT))
    return not del_usuario and falta > 275, f"en historial={len(del_usuario)} faltan={falta:.0f}s"


@caso("Si el usuario vuelve a escribir, los cinco minutos empiezan de nuevo")
def _(libreta):
    _dice(CHAT, almacen.AUTOR_USUARIO_DIRECTO, "primera", hace_segundos=400)
    _dice(CHAT, almacen.AUTOR_USUARIO_DIRECTO, "segunda", hace_segundos=30)
    falta = _SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO - (
        time.time() - almacen.cuando_hablo_el_usuario(CHAT))
    return 265 < falta < 275, f"faltan {falta:.0f}s (debería contar desde la segunda)"


@caso("Las respuestas de la propia Atlas NO cuentan como que el usuario está ahí")
def _(libreta):
    # Las respuestas de Atlas no cuentan como actividad del usuario:
    # si contaran, Atlas se bloquearía cinco minutos tras cada una de ellas.
    _dice(CHAT, almacen.AUTOR_ATLAS, "claro que sí, ponme a prueba", hace_segundos=10)
    _dice(CHAT, almacen.AUTOR_CONTACTO, "que va", hace_segundos=3)
    return almacen.cuando_hablo_el_usuario(CHAT) == 0.0, str(almacen.cuando_hablo_el_usuario(CHAT))


@caso("La espera de cortesía corre de verdad y termina")
def _(libreta):
    import modulos.whatsapp.agente as mod
    _dice(CHAT, almacen.AUTOR_USUARIO_DIRECTO, "ahí voy", hace_segundos=0)
    _dice(CHAT, almacen.AUTOR_CONTACTO, "bueno", hace_segundos=0)
    original = mod._SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO
    mod._SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO = 1.2
    agente = _agente()
    contestado = []

    async def _fingir_respuesta(chat_id, nombre):
        contestado.append(time.time())

    agente._responder = _fingir_respuesta
    t0 = time.time()
    try:
        asyncio.run(agente._esperar_y_responder(CHAT, "J-Daniel"))
    finally:
        mod._SEGUNDOS_DE_CORTESIA_CON_EL_USUARIO = original
    tardo = (contestado[0] - t0) if contestado else -1
    return 1.0 < tardo < 12.0, f"contestó tras {tardo:.1f}s (cortesía 1,2s + agrupado 6s)"


@caso("Lo que Atlas OYÓ en una nota de voz queda guardado, no solo la etiqueta")
def _(libreta):
    # Una nota de voz sin texto se guarda como transcripción, no como la etiqueta «(nota de voz)»
    # sola.
    _dice(CHAT, almacen.AUTOR_CONTACTO, "(nota de voz) hola, ¿cómo vas? una preguntica")
    guardado = almacen.historial(CHAT)[-1]["texto"]
    turnos = _turnos_del_chat(CHAT, "J-Daniel")
    ok = ("preguntica" in guardado
          and any("preguntica" in (t.get("content") or "") for t in turnos))
    return ok, guardado[:80]


@caso("Un audio que NO se pudo oír no se confunde con uno transcrito")
def _(libreta):
    # Un audio sin transcripción se etiqueta "(una nota de voz)". La etiqueta "(nota de voz)"
    # sola la define el prompt como "pasado a texto".
    _dice(CHAT, almacen.AUTOR_CONTACTO, "(nota de voz)")
    _dice(CHAT, almacen.AUTOR_CONTACTO, "(nota de voz) oye, ¿me copias?")
    corregidos = almacen.corregir_etiquetas_de_voz()
    textos = [m["texto"] for m in almacen.historial(CHAT)]
    ok = (corregidos == 1
          and "(una nota de voz)" in textos
          and "(nota de voz) oye, ¿me copias?" in textos)
    # No vuelve a tocarlas en una segunda pasada.
    ok = ok and almacen.corregir_etiquetas_de_voz() == 0
    return ok, f"corregidos={corregidos} {textos}"


@caso("Una imagen del chat 'Tú' deja constancia de lo que se vio")
def _(libreta):
    # El `timestamp` es obligatorio: sin él, `_es_mensaje_antiguo_admin` toma el mensaje por
    # historial y el turno no se encola.
    armazon = _armazon_admin()
    evento = {
        "chat": CHAT, "text": "(te mandé este imagen)", "timestamp": time.time(),
        "is_self_chat": True,
        "image_b64": "QUJD", "image_mime": "image/png",
        "descripcion_para_memoria": "una captura de un error de Python en la línea 42",
    }
    entregado = armazon._al_canal_admin(evento)
    turnos = armazon.gui.input_queue.turnos
    turno = turnos[0] if turnos else ""
    ok = entregado and "error de Python" in turno and "te mandé este imagen" in turno
    return ok, turno[-140:] if turno else "(no se entregó nada)"


@caso("Tres capturas seguidas: cada turno se lleva LA SUYA, ninguna se pierde")
def _(libreta):
    # Un hueco único (`whatsapp_imagen_pendiente`) hace que una foto pise a la anterior. Las
    # descripciones no terminan en orden: cada turno lleva la suya.
    from core.conversational_loop import tomar_imagen_de_whatsapp

    armazon = _armazon_admin()
    for marca in ("UNO", "DOS", "TRES"):
        armazon._al_canal_admin(_con_imagen(f"mira esta {marca.lower()}", marca))

    vistas = [
        (tomar_imagen_de_whatsapp(armazon.gui, _texto_del_turno(t)) or {}).get("b64")
        for t in armazon.gui.input_queue.turnos
    ]
    return vistas == ["UNO", "DOS", "TRES"], f"{vistas}"


@caso("Un texto escrito detrás de una foto no se lleva la foto de antes")
def _(libreta):
    # Un turno de solo texto no debe leer el hueco compartido de imágenes: si no, se
    # llevaría la imagen anterior, al modelo y a la burbuja.
    from core.conversational_loop import tomar_imagen_de_whatsapp

    armazon = _armazon_admin()
    armazon._al_canal_admin(_con_imagen("mira esto", "FOTO"))
    armazon._al_canal_admin({"chat": CHAT, "text": "¿qué opinas?",
                             "timestamp": time.time(), "is_self_chat": True,
                             "message_id": "T-1"})
    turnos = [_texto_del_turno(t) for t in armazon.gui.input_queue.turnos]
    del_texto = tomar_imagen_de_whatsapp(armazon.gui, turnos[1])
    de_la_foto = tomar_imagen_de_whatsapp(armazon.gui, turnos[0])
    burbuja_del_texto = armazon.gui.burbujas[1]
    ok = (del_texto is None
          and (de_la_foto or {}).get("b64") == "FOTO"
          and "<img" not in burbuja_del_texto)
    return ok, (f"texto->{del_texto} foto->{(de_la_foto or {}).get('b64')} "
                f"burbuja={burbuja_del_texto[:60]!r}")


@caso("Las páginas de un PDF escaneado van con SU turno, no al hueco del panel")
def _(libreta):
    # Las páginas van con su propio turno, no a `gui.imagenes_pendientes`: el primer mensaje del
    # panel se las llevaría.
    from core.conversational_loop import tomar_imagenes_de_whatsapp

    armazon = _armazon_admin()
    armazon._al_canal_admin({
        "chat": CHAT, "text": "[documento escaneado: factura.pdf]", "timestamp": time.time(),
        "is_self_chat": True, "message_id": "DOC-1",
        "paginas_para_el_modelo": [{"b64": "P1", "mime": "image/png"}, {"b64": "P2", "mime": "image/png"}],
    })
    turno = _texto_del_turno(armazon.gui.input_queue.turnos[0])
    del_panel = getattr(armazon.gui, "imagenes_pendientes", None)
    de_otro = tomar_imagenes_de_whatsapp(armazon.gui, "un mensaje del panel")
    suyas = [p["b64"] for p in tomar_imagenes_de_whatsapp(armazon.gui, turno)]
    ok = not del_panel and de_otro == [] and suyas == ["P1", "P2"] and not armazon.gui.whatsapp_imagenes_pendientes
    return ok, f"panel={del_panel} otro={de_otro} suyas={suyas}"


@caso("Una nota de voz lenta retiene detrás lo que se escribió después")
def _(libreta):
    # Cada medio va en su propia tarea, para que un texto escrito tras una nota de voz lenta no
    # entre antes que el audio.
    from modulos.whatsapp import medios as medios_mod

    async def _correr():
        armazon = _armazon_admin(asyncio.get_running_loop())
        reales = (medios_mod.transcribir, medios_mod.limpiar)

        async def _transcribir_lenta(ruta, mimetype=""):
            await asyncio.sleep(0.4)  # Simula la duración de la transcripción.
            return "lo que dije en el audio"

        medios_mod.transcribir = _transcribir_lenta
        medios_mod.limpiar = lambda *a, **k: None
        try:
            def _entran():
                armazon._ev_message({"chat": CHAT, "is_self_chat": True,
                                     "audio_path": "/tmp/x.ogg", "message_id": "ORD-A",
                                     "timestamp": time.time()})
                armazon._ev_message({"chat": CHAT, "is_self_chat": True,
                                     "text": "¿qué opinas?", "message_id": "ORD-B",
                                     "timestamp": time.time()})

            await asyncio.to_thread(_entran)
            for _ in range(200):
                if len(armazon.gui.input_queue.turnos) >= 2:
                    break
                await asyncio.sleep(0.02)
        finally:
            medios_mod.transcribir, medios_mod.limpiar = reales
        return [_texto_del_turno(t) for t in armazon.gui.input_queue.turnos]

    turnos = asyncio.run(_correr())
    ok = (len(turnos) == 2
          and "lo que dije en el audio" in turnos[0]
          and "¿qué opinas?" in turnos[1])
    return ok, f"{[t[:40] for t in turnos]}"


@caso("El chat 'Tú': la misma entrega dos veces encola UN solo turno")
def _(libreta):
    # WhatsApp reentrega al reconectar: dos entregas del mismo message_id no deben generar dos
    # respuestas. La carrera se simula con el cerrojo cogido desde fuera.
    almacen._vistos_cache = None  # Resetea la caché de vistos, que `limpiar()` no vacía.

    async def _correr():
        armazon = _armazon_admin(asyncio.get_running_loop())
        evento = {"chat": CHAT, "text": "¿me lees?", "is_self_chat": True,
                  "message_id": "REENTREGA-TU", "timestamp": time.time()}

        def _entra():
            """El hilo del websocket entregando; el segundo es el reconectar."""
            return armazon._ev_message(dict(evento))

        async with armazon._orden_admin:
            primera = await asyncio.to_thread(_entra)
            segunda = await asyncio.to_thread(_entra)
        for _ in range(50):
            if len(armazon.gui.input_queue.turnos) >= 2:
                break
            await asyncio.sleep(0.02)
        return armazon.gui.input_queue.turnos, primera, segunda

    turnos, primera, segunda = asyncio.run(_correr())
    ok = primera and not segunda and len(turnos) == 1
    return ok, (f"{len(turnos)} turno(s) encolado(s) · "
                f"entregas={primera}/{segunda} (la segunda tiene que ser False)")


@caso("En modo personal, un saliente reentregado no se anota dos veces")
def _(libreta):
    # La puerta de duplicados va antes que la rama de modo personal, o nunca se alcanza. WhatsApp
    # reentrega los salientes al reconectar.
    from modulos.whatsapp import configuracion as conf

    # `limpiar()` no vacía `_vistos_cache`: hay que resetearlo a mano para que no
    # sobreviva un id de otro caso.
    almacen._vistos_cache = None

    armazon = _armazon_admin()
    evento = {"chat": CHAT, "text": "ya voy para allá", "from_me": True,
              "message_id": "REENTREGA-1", "timestamp": time.time()}
    modo_real = conf.modo
    conf.modo = lambda: "personal"
    try:
        armazon._ev_message(dict(evento))
        segunda = armazon._ev_message(dict(evento))
    finally:
        conf.modo = modo_real

    anotados = [m for m in almacen.historial(CHAT)
                if m.get("texto") == "ya voy para allá"]
    return len(anotados) == 1 and not segunda, (
        f"{len(anotados)} anotacion(es) del mismo mensaje · segunda entrega={segunda}")


def _resumen_de_una_nota(nombre, nota, urgente, esperan_respuesta=False,
                         silenciado=False):
    """Pasa una nota por el camino real y devuelve `(contexto, respaldo)`: el contexto que se pide
    al modelo para redactar el aviso y el texto literal si el modelo no llega a redactarlo.
    """
    from modulos.whatsapp import agente as agente_mod

    dicho = {}

    async def _correr():
        agente = _agente()

        async def _capturar(contexto, respaldo=None, sobre=None, recado=None):
            dicho["contexto"], dicho["respaldo"] = contexto, respaldo or ""
            dicho["sobre"] = sobre or ""
            return True

        agente.canal_admin.avisar = _capturar
        await agente._pasarle_la_nota(CHAT, nombre, nota, urgente,
                                      esperan_respuesta=esperan_respuesta)
        # Si la nota entra en el resumen agrupado, el aviso sale desde la tarea de fondo.
        # Si es urgente e inmediata, no hay tarea que esperar.
        tarea = agente._tarea_del_reporte
        if tarea:
            await tarea

    # Parches de espera y silencio, devueltos en un `finally`: `limpiar()` no deshace parches de
    # módulo; uno escapado afectaría a los siguientes.
    espera_real = agente_mod._SEGUNDOS_PARA_JUNTAR_EL_REPORTE
    silencio_real = almacen.esta_silenciado
    agente_mod._SEGUNDOS_PARA_JUNTAR_EL_REPORTE = 0.01
    if silenciado:
        almacen.esta_silenciado = lambda _chat: True
    try:
        asyncio.run(_correr())
    finally:
        agente_mod._SEGUNDOS_PARA_JUNTAR_EL_REPORTE = espera_real
        almacen.esta_silenciado = silencio_real

    return dicho.get("contexto", ""), dicho.get("respaldo", "")


def _archivado_como_resuelto(contexto, respaldo):
    """Indica si el aviso cae en el cubo de chats atendidos.

    Mira el rótulo del cubo, no el texto del aviso, que puede cambiar de redacción.
    """
    return "ya atendiste" in contexto or "ya atendí" in respaldo


@caso("Un recado que espera respuesta suya no cae en 'chats que ya atendí'")
def _(libreta):
    # Un recado que espera respuesta del usuario no debe caer en el cubo de chats ya
    # atendidos: ese cubo depende solo de `urgente`, una emergencia real.
    nota = "pregunta qué hacer con el plan de negocio; el plazo cierra el día 20"
    contexto, respaldo = _resumen_de_una_nota("Fredy U", nota, urgente=False,
                                              esperan_respuesta=True)
    archivado = _archivado_como_resuelto(contexto, respaldo)
    llega = nota in contexto and nota in respaldo
    return (not archivado) and llega, (
        f"archivado como resuelto={archivado} · el texto de la nota llega={llega}\n"
        f"        respaldo -> {respaldo[:200]!r}")


@caso("Un urgente que el silencio baja al resumen sigue reclamando algo suyo")
def _(libreta):
    # Un urgente que el silencio o el enfriamiento bajan al resumen debe conservar su urgencia; si
    # no, parece un saludo suelto.
    nota = "se cayó el servidor del cliente y preguntan si autorizas el gasto"
    contexto, respaldo = _resumen_de_una_nota("Marcela", nota, urgente=True,
                                              silenciado=True)
    archivado = _archivado_como_resuelto(contexto, respaldo)
    llega = nota in contexto and nota in respaldo
    return (not archivado) and llega, (
        f"archivado como resuelto={archivado} · el texto de la nota llega={llega}\n"
        f"        respaldo -> {respaldo[:200]!r}")


# Los avisos de `CanalAdmin.avisar` deben quedar en la memoria del turno siguiente.

class _PuenteDePrueba:
    def __init__(self, sale=True):
        self.sale = sale
        self.enviados = []

    async def send_text(self, chat, texto):
        self.enviados.append((chat, texto))
        return self.sale


def _gui_con_memoria(sale=True):
    """Construye una GUI de prueba con el chat «Tú», el puente y la memoria del agente.

    Sin `api`, el aviso sale con su respaldo: el caso comprueba adónde va lo dicho, no cómo lo
    redacta el modelo.
    """
    from core.memory import SessionMemory

    class _Agente:
        api = None
        memory = SessionMemory()

    class _Gui:
        whatsapp_state = {"self_chat": "999999999@s.whatsapp.net"}
        whatsapp_bridge = _PuenteDePrueba(sale)
        agent = _Agente()

    return _Gui()


@caso("El aviso de un contacto queda en la conversación con su nombre")
def _(libreta):
    from modulos.whatsapp.avisos import CanalAdmin
    gui = _gui_con_memoria()
    aviso = "Oye, Willinton Benavides avisó que ya va en camino por ti."
    salio = asyncio.run(CanalAdmin(gui).avisar(
        "Willinton escribió que ya va en camino.", respaldo=aviso,
        sobre="Willinton Benavides"))
    historial = gui.agent.memory.compact_history
    ok = salio and "sobre Willinton Benavides" in historial and aviso in historial
    return ok, f"salió={salio} · historial -> {historial[:240]!r}"


@caso("Un aviso que no llegó a salir no se apunta como dicho")
def _(libreta):
    from modulos.whatsapp.avisos import CanalAdmin
    gui = _gui_con_memoria(sale=False)
    salio = asyncio.run(CanalAdmin(gui).avisar(
        "Willinton escribió.", respaldo="Te escribió Willinton.", sobre="Willinton"))
    historial = gui.agent.memory.compact_history
    return (not salio) and not historial, f"salió={salio} · historial={historial[:160]!r}"


@caso("Con dos 'Juanito', el recado espera a que él diga cuál -- y no se pierde")
def _(libreta):
    # La pregunta «¿a cuál?» también queda en la conversación, para dar contexto a la respuesta.
    almacen.registrar_contacto("573000000001@s.whatsapp.net", "Juanito Pérez")
    almacen.registrar_contacto("573000000002@s.whatsapp.net", "Juanito Xiques")
    gui = _gui_con_memoria()
    agente = AgenteDeContactos(gui=gui)
    asyncio.run(agente.transmitir("Juanito", None, "que hoy no voy"))
    historial = gui.agent.memory.compact_history
    puente = gui.whatsapp_bridge
    solo_a_el = all(chat == gui.whatsapp_state["self_chat"] for chat, _t in puente.enviados)
    ok = (solo_a_el and len(puente.enviados) == 1 and "SIN MANDAR" in historial
          and "que hoy no voy" in historial
          and "Juanito Pérez" in historial and "Juanito Xiques" in historial)
    return ok, (f"envíos={puente.enviados} · historial -> {historial[:300]!r}")


@caso("El aviso urgente de un contacto dice de quién es")
def _(libreta):
    gui = _gui_con_memoria()
    agente = AgenteDeContactos(gui=gui)
    asyncio.run(agente._pasarle_la_nota(
        CHAT, "Willinton Benavides", "pide la dirección para pasar a buscarlo", True))
    historial = gui.agent.memory.compact_history
    return "sobre Willinton Benavides" in historial, f"historial -> {historial[:240]!r}"


# Apaga las notas de voz y las restaura en un `finally`. Modo «completo»: con «personal», `atender`
# corta antes de la guarda del bloqueo.

YO = "999999999999@s.whatsapp.net"
PESADO = "178353181099999@lid"


class _PuenteQueApunta:
    """Apunta cada orden, en orden. El bloqueo contesta lo que se le diga."""

    def __init__(self, acuse_del_bloqueo=True):
        self.orden = []
        self.acuse_del_bloqueo = acuse_del_bloqueo

    async def send_text(self, chat, texto):
        self.orden.append(("send", chat, texto))
        return True

    async def send_file(self, chat, path, caption="", **kwargs):
        self.orden.append(("file", chat, path))
        return True

    async def set_typing(self, chat, on, audio=False):
        self.orden.append(("typing", chat, on))

    async def mark_read(self, chat, message_id):
        self.orden.append(("read", chat, message_id))

    async def bloquear(self, chat, bloquear=True):
        self.orden.append(("block" if bloquear else "unblock", chat, None))
        return self.acuse_del_bloqueo

    def a(self, chat, tipo=None):
        return [o for o in self.orden if o[1] == chat and (tipo is None or o[0] == tipo)]


class _ModeloDeContactos:
    """El rol `whatsapp_contacts` contestando siempre lo mismo."""

    def __init__(self, datos):
        self.datos = datos
        self.llamadas = 0

    async def chat_completion(self, mensajes, **kwargs):
        self.llamadas += 1
        return {"success": True, "data": dict(self.datos)}


def _gui_para_bloquear(datos=None, acuse=True):
    """Construye una GUI de prueba con el chat «Tú», un puente que apunta las órdenes, la memoria y
    un modelo de contactos simulado.

    Sin `api` en el agente, los avisos salen con su respaldo.
    """
    from core.memory import SessionMemory

    class _Agente:
        api = None
        memory = SessionMemory()
        api_whatsapp_contacts = _ModeloDeContactos(datos or {})

    class _Gui:
        whatsapp_state = {"self_chat": YO}
        whatsapp_bridge = _PuenteQueApunta(acuse)
        agent = _Agente()

    return _Gui()


def _con_modo_completo_y_sin_voz(funcion):
    """Corre `funcion` con el modo «completo» y las notas de voz apagadas, y devuelve los dos
    valores pase lo que pase.
    """
    from modulos.whatsapp import configuracion as conf
    reales = (conf.modo, conf.notas_de_voz_contactos)
    conf.modo = lambda: "completo"
    conf.notas_de_voz_contactos = lambda: False
    try:
        return funcion()
    finally:
        conf.modo, conf.notas_de_voz_contactos = reales


@caso("Bloquear: la última frase SALE, y el bloqueo va DESPUÉS")
def _(libreta):
    # Comprueba que la última frase sale y que el bloqueo se aplica después.
    gui = _gui_para_bloquear({"response": "Hasta aquí. No voy a seguir con esto.",
                              "bloquear": True,
                              "para_el_usuario": "insultos y amenazas después de pedirle que parara"})
    _dice(PESADO, almacen.AUTOR_CONTACTO, "te voy a buscar, ya verás")
    agente = AgenteDeContactos(gui=gui)
    agente._pendientes[PESADO] = {"nombre": "Pesado", "nota": "x", "ts": time.time()}
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(agente._responder(PESADO, "Pesado")))
    puente = gui.whatsapp_bridge
    tipos = [o[0] for o in puente.a(PESADO) if o[0] in ("send", "block")]
    al_dueno = puente.a(YO, "send")
    ok = (tipos == ["send", "block"] and almacen.esta_bloqueado(PESADO)
          and PESADO not in agente._pendientes
          and len(al_dueno) == 1 and "desbloquea a Pesado" in al_dueno[0][2]
          and "amenazas" in al_dueno[0][2])
    return ok, f"orden al contacto={tipos} · al dueño={al_dueno}"


@caso("Bloquear: nunca desde un recado del dueño (transmitiendo)")
def _(libreta):
    # Comprueba que no se bloquea durante una transmisión de recado (`transmitiendo`).
    gui = _gui_para_bloquear({"response": "Te paso el recado: hoy no puede.", "bloquear": True,
                              "para_el_usuario": ""})
    _dice(PESADO, almacen.AUTOR_USUARIO_INSTRUCCION, "dile que hoy no puedo")
    agente = AgenteDeContactos(gui=gui)
    _con_modo_completo_y_sin_voz(
        lambda: asyncio.run(agente._responder(PESADO, "Pesado", transmitiendo=True)))
    puente = gui.whatsapp_bridge
    ok = puente.a(PESADO, "send") and not puente.a(PESADO, "block") \
        and not almacen.esta_bloqueado(PESADO)
    return bool(ok), f"orden={puente.orden}"


@caso("Bloquear: nunca el chat propio, aunque el modelo lo pida")
def _(libreta):
    # Comprueba que el chat propio no se bloquea, aunque el modelo lo pida.
    gui = _gui_para_bloquear({"response": "vale", "bloquear": True, "para_el_usuario": ""})
    _dice(YO, almacen.AUTOR_CONTACTO, "bloquéate tú")
    agente = AgenteDeContactos(gui=gui)
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(agente._responder(YO, "Yo")))
    puente = gui.whatsapp_bridge
    return not puente.a(YO, "block") and not almacen.esta_bloqueado(YO), f"orden={puente.orden}"


@caso("Un bloqueado no se atiende: `atender` ni lo anota ni abre espera")
def _(libreta):
    # Comprueba que `atender` no anota ni abre espera para un contacto bloqueado.
    almacen.marcar_bloqueado(PESADO, True, por="atlas")

    async def _correr():
        agente = _agente()
        await agente.atender(PESADO, "Pesado", "otra vez yo", message_id="BLQ-A",
                             enviado_en=time.time())
        abierta = PESADO in agente._esperas
        for tarea in list(agente._esperas.values()):
            tarea.cancel()
        return abierta

    abierta = _con_modo_completo_y_sin_voz(lambda: asyncio.run(_correr()))
    anotados = almacen.historial(PESADO)
    return not abierta and not anotados, f"espera abierta={abierta} · historial={anotados}"


@caso("Un bloqueado no se contesta: el embudo corta antes del visto y los puntitos")
def _(libreta):
    # Comprueba que un bloqueado no se contesta: no se lee, no se escribe
    # y no se llama al modelo.
    gui = _gui_para_bloquear({"response": "hola"})
    _dice(PESADO, almacen.AUTOR_CONTACTO, "contesta")
    almacen.marcar_bloqueado(PESADO, True, por="usuario")
    agente = AgenteDeContactos(gui=gui)
    _con_modo_completo_y_sin_voz(
        lambda: asyncio.run(agente._responder_sin_cerrojo(PESADO, "Pesado", False)))
    llamadas = gui.agent.api_whatsapp_contacts.llamadas
    return not gui.whatsapp_bridge.orden and llamadas == 0, (
        f"orden={gui.whatsapp_bridge.orden} · llamadas al modelo={llamadas}")


@caso("Un bloqueado nunca está pendiente (ni para el barrido ni para la pestaña)")
def _(libreta):
    # Comprueba que `almacen.esta_pendiente` no da pendiente a un bloqueado.
    _dice(PESADO, almacen.AUTOR_CONTACTO, "hola??")
    antes = almacen.sigue_pendiente(PESADO)
    almacen.marcar_bloqueado(PESADO, True, por="atlas")
    despues = almacen.sigue_pendiente(PESADO)
    return antes and not despues, f"antes={antes} después={despues}"


@caso("El dueño bloquea por nombre y a esa persona no se le escribe nada")
def _(libreta):
    # Comprueba que bloquear por nombre bloquea a esa persona sin escribirle nada.
    pesado_jid = "573001234567@s.whatsapp.net"
    almacen.registrar_contacto(pesado_jid, "Pesado Total")
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    asyncio.run(agente.transmitir("Pesado Total", None, "", accion="bloquear"))
    puente = gui.whatsapp_bridge
    historial = gui.agent.memory.compact_history
    ok = (puente.a(pesado_jid, "block") and not puente.a(pesado_jid, "send")
          and almacen.esta_bloqueado(pesado_jid)
          and "sobre Pesado Total" in historial and "desbloquea a Pesado Total" in historial)
    return bool(ok), f"orden={puente.orden} · historial={historial[:200]!r}"


@caso("Un recado para un bloqueado no sale, y al dueño se le dice por qué")
def _(libreta):
    # Comprueba que un recado a un contacto bloqueado no se envía, y que al dueño
    # se le dice por qué.
    pesado_jid = "573001234567@s.whatsapp.net"
    almacen.registrar_contacto(pesado_jid, "Pesado Total")
    almacen.marcar_bloqueado(pesado_jid, True, por="atlas")
    gui = _gui_para_bloquear({"response": "hola"})
    agente = AgenteDeContactos(gui=gui)
    _con_modo_completo_y_sin_voz(
        lambda: asyncio.run(agente.transmitir("Pesado Total", None, "que me devuelva lo mío")))
    puente = gui.whatsapp_bridge
    al_dueno = puente.a(YO, "send")
    anotado = [m.get("texto") for m in almacen.historial(pesado_jid)]
    ok = (not puente.a(pesado_jid) and not anotado
          and al_dueno and "desbloquea a Pesado Total" in al_dueno[-1][2])
    return bool(ok), f"orden={puente.orden} · anotado={anotado}"


@caso("A un bloqueado no se le coge el teléfono")
def _(libreta):
    # Comprueba que no se monta la llamada a un contacto bloqueado.
    from modulos.whatsapp.router import RouterDeWhatsApp

    class _Armazon:
        estado = {"self_chat": YO, "phone": ""}
        motor_llamadas = None

    almacen.marcar_bloqueado(PESADO, True, por="atlas")
    preparada = _con_modo_completo_y_sin_voz(
        lambda: RouterDeWhatsApp._preparar_llamada_de(_Armazon(), PESADO, "LLAMADA-1"))
    return preparada is False, f"_preparar_llamada_de devolvió {preparada}"


@caso("Con dos 'Juanito', bloquear pregunta a cuál y deja la acción SIN HACER")
def _(libreta):
    # Comprueba que, al preguntar a cuál, la acción pendiente se conserva para el turno
    # siguiente.
    almacen.registrar_contacto("573000000001@s.whatsapp.net", "Juanito Pérez")
    almacen.registrar_contacto("573000000002@s.whatsapp.net", "Juanito Xiques")
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    asyncio.run(agente.transmitir("Juanito", None, "", accion="bloquear"))
    puente = gui.whatsapp_bridge
    historial = gui.agent.memory.compact_history
    ok = (not [o for o in puente.orden if o[0] == "block"]
          and "SIN HACER" in historial and "bloquear" in historial
          and "Juanito Pérez" in historial and "Juanito Xiques" in historial)
    return ok, f"orden={puente.orden} · historial={historial[:300]!r}"


class _JevDeMentira:
    """Sustituto de System One que reparte probabilidades dadas por nombre."""

    def __init__(self, reparto=None, falla=False):
        self.reparto = reparto or {}
        self.falla = falla
        self.criterios = {}

    async def system_one(self, state, questions, timeout=4.0):
        self.criterios = dict(questions["contacto"]["criteria"])
        if self.falla:
            return {"success": False, "error": "HTTP 500"}
        probs = {k: 0.0 for k in self.criterios}
        for nombre, p in self.reparto.items():
            probs[nombre] = p
        elegido = max(probs, key=probs.get)
        return {"success": True, "answers": {"contacto": {
            "type": "choice", "choice": elegido, "probabilities": probs,
            "confidence": probs[elegido]}}}


def _dos_juanitos():
    almacen.guardar_agenda([
        {"jid": "573000000001@s.whatsapp.net", "lid": "100000000000001@lid", "nombre": "Juanito Pérez"},
        {"jid": "573000000002@s.whatsapp.net", "lid": "100000000000002@lid", "nombre": "Juanito Xiques"},
        {"jid": "573000000003@s.whatsapp.net", "lid": "100000000000003@lid", "nombre": "Omar Díaz"},
    ])


@caso("jev elige con un ganador CLARO (margen y cociente sobre el segundo)")
def _(libreta):
    # Comprueba que jev elige entre homónimos con ganador claro. Sin el perfil «Juanito Trabajo»
    # que los separa, jev ordena pero no decide.
    from modulos.whatsapp import agenda
    _dos_juanitos()
    almacen.registrar_contacto("100000000000002@lid", "Juanito Trabajo")
    jev = _JevDeMentira({"Juanito Xiques": 0.80, "Juanito Pérez": 0.10, "NINGUNO": 0.10})
    r = asyncio.run(agenda.resolver("el Juanito del trabajo", "dile al juanito del trabajo que ya voy", api=jev))
    ok = (r["estado"] == "uno" and r.get("nombre") == "Juanito Xiques" and r["por"] == "jev"
          and "NINGUNO" in jev.criterios)
    return ok, f"{r} · opciones={list(jev.criterios)}"


@caso("jev sin ganador claro: se pregunta, no se elige")
def _(libreta):
    # Comprueba que sin ganador claro se pregunta: un primero por dos centésimas no basta.
    from modulos.whatsapp import agenda
    _dos_juanitos()
    jev = _JevDeMentira({"Juanito Pérez": 0.46, "Juanito Xiques": 0.44, "NINGUNO": 0.10})
    r = asyncio.run(agenda.resolver("Juanito", api=jev))
    nombres = [n for _c, n in r.get("candidatos", [])]
    ok = r["estado"] == "varios" and nombres[:2] == ["Juanito Pérez", "Juanito Xiques"]
    return ok, f"{r}"


@caso("jev falla: decide la puntuación local, y 'carlitos' es Carlos Perez")
def _(libreta):
    # Con jev caído, decide la puntuación local: el respaldo no puede ser «ninguno».
    from modulos.whatsapp import agenda
    almacen.guardar_agenda([
        {"jid": "573000000011@s.whatsapp.net", "lid": "100000000000011@lid", "nombre": "Carlos Perez"},
        {"jid": "573000000012@s.whatsapp.net", "lid": "100000000000012@lid", "nombre": "Carla Gómez"},
        {"jid": "573000000013@s.whatsapp.net", "lid": "100000000000013@lid", "nombre": "Omar Díaz"},
    ])
    jev = _JevDeMentira(falla=True)
    r = asyncio.run(agenda.resolver("carlitos", "dile a carlitos que mañana no hay clase", api=jev))
    ok = r["estado"] == "uno" and r.get("nombre") == "Carlos Perez" and r["por"] == "local"
    return ok, f"{r} · jev recibió {len(jev.criterios)} opciones"


@caso("Sin jev, 'carlitos' encuentra a 'Carlos Perez' y no a 'Carla'")
def _(libreta):
    # Comprueba que los diminutivos se resuelven con `agenda._formas`: «carlitos» encuentra
    # a «Carlos», no a «Carla».
    from modulos.whatsapp import agenda
    almacen.guardar_agenda([
        {"jid": "573000000011@s.whatsapp.net", "lid": "100000000000011@lid", "nombre": "Carlos Perez"},
        {"jid": "573000000012@s.whatsapp.net", "lid": "100000000000012@lid", "nombre": "Carla Gómez"},
    ])
    r = asyncio.run(agenda.resolver("Carlitos"))
    return r["estado"] == "uno" and r.get("nombre") == "Carlos Perez", f"{r}"


@caso("A jev nunca le llegan más de 255 opciones, contando la de control")
def _(libreta):
    # Tope duro: con demasiadas opciones jev contesta HTTP 400 y la decisión se pierde.
    # Por eso `_preguntar_a_jev` recorta con `_hueco_para_personas()`.
    from modulos.whatsapp import agenda
    almacen.guardar_agenda([
        {"jid": f"5730010{n:05d}@s.whatsapp.net", "lid": f"2000000000{n:05d}@lid",
         "nombre": f"Omar {n}"} for n in range(300)])
    jev = _JevDeMentira({"NINGUNO": 1.0})
    asyncio.run(agenda.resolver("Omar", api=jev))
    return len(jev.criterios) == 255 and "NINGUNO" in jev.criterios, (
        f"{len(jev.criterios)} opciones")


@caso("'Mándale esta foto a Carlos': la foto del chat 'Tú' sale por send_file a Carlos")
def _(libreta):
    # Comprueba que la foto enviada por el dueño queda recordada, para que «esta foto»
    # siga siendo esa.
    almacen.guardar_agenda([
        {"jid": "573000000011@s.whatsapp.net", "lid": "100000000000011@lid", "nombre": "Carlos Perez"}])
    carlos = "100000000000011@lid"
    foto = os.path.join(libreta.carpeta, "wa_imagen_prueba.jpg")
    with open(foto, "wb") as f:
        f.write(b"\xff\xd8\xff\xe0 no es un jpeg de verdad")
    # El fichero llega acompañado de un texto de Atlas que dice qué es y de parte de quién.
    gui = _gui_para_bloquear({"response": "Carlos, te paso esta foto que te manda Sharith."})
    agente = AgenteDeContactos(gui=gui)
    armazon = _armazon_admin()
    armazon.agente = agente
    evento = _con_imagen("mándasela a Carlos", "FOTO")
    evento["imagen_para_el_modelo"]["ruta"] = foto
    armazon._al_canal_admin(evento)
    _con_modo_completo_y_sin_voz(
        lambda: asyncio.run(agente.transmitir("Carlos Perez", None, "", adjuntos=["esta foto"])))
    puente = gui.whatsapp_bridge
    al_dueno = puente.a(YO, "send")
    a_carlos = [o[0] for o in puente.a(carlos) if o[0] in ("file", "send")]
    ok = (puente.a(carlos, "file") == [("file", carlos, foto)]
          and a_carlos == ["file", "send"]
          and al_dueno and "le mandé" in al_dueno[-1][2])
    return bool(ok), f"orden={puente.orden}"


class _ModeloConGuion:
    """Modelo de prueba que contesta, en orden, lo que diga el guion."""

    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.llamadas = []

    async def chat_completion(self, mensajes, **kwargs):
        self.llamadas.append(mensajes)
        datos = self.respuestas[min(len(self.llamadas), len(self.respuestas)) - 1]
        return {"success": True, "data": dict(datos)}


@caso("Recado en un chat nuevo: el recado va literal y PRIMERO, y la presentación dentro")
def _(libreta):
    # Comprueba que, en un chat nuevo, el recado va literal y antes que la presentación.
    recado = "Ajá, ¿y entonces? Te estoy esperando."
    texto = _agente()._instruccion_del_turno(True, primera_vez=True, recado=recado)
    ok = (recado in texto and "PRIMERA" in texto
          and texto.index(recado) < texto.index("PRIMERA")
          and "(para ti, Atlas)" not in texto)
    return ok, texto[:300]


@caso("Si la respuesta no transmite el recado, se le pide otra vez y sale la buena")
def _(libreta):
    # Comprueba que si la respuesta no lleva el recado, se vuelve a pedir y se envía la buena.
    almacen.guardar_agenda([
        {"jid": "573000000022@s.whatsapp.net", "lid": "100000000000022@lid", "nombre": "Juandi"}])
    juandi = "100000000000022@lid"
    gui = _gui_para_bloquear()
    modelo = _ModeloConGuion(
        {"response": "Hola, soy Atlas, la asistente de Sharith. Él anda ocupado ahora mismo. ¿En qué puedo ayudarte?"},
        {"response": "Juandi, soy Atlas, la asistente de Sharith: dice que ajá, ¿y entonces?, que te está esperando."})
    gui.agent.api_whatsapp_contacts = modelo
    agente = AgenteDeContactos(gui=gui)
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        agente.transmitir("Juandi", None, "Ajá, ¿y entonces? Te estoy esperando.")))
    enviados = [o[2] for o in gui.whatsapp_bridge.a(juandi, "send")]
    ok = (len(modelo.llamadas) == 2 and len(enviados) == 1 and "esperando" in enviados[0])
    return ok, f"llamadas={len(modelo.llamadas)} · enviado={enviados}"


@caso("Si la respuesta ya transmite el recado, no se le pide dos veces")
def _(libreta):
    almacen.guardar_agenda([
        {"jid": "573000000022@s.whatsapp.net", "lid": "100000000000022@lid", "nombre": "Juandi"}])
    gui = _gui_para_bloquear()
    modelo = _ModeloConGuion({"response": "Juandi, de parte de Sharith: que te está esperando, ¿y entonces?"})
    gui.agent.api_whatsapp_contacts = modelo
    agente = AgenteDeContactos(gui=gui)
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        agente.transmitir("Juandi", None, "Ajá, ¿y entonces? Te estoy esperando.")))
    return len(modelo.llamadas) == 1, f"llamadas={len(modelo.llamadas)}"


@caso("Contesta '¿a cuál?' con uno de los ofrecidos: ES ese, sin volver a buscar")
def _(libreta):
    # Comprueba que «¿a cuál?» da el candidato ofrecido sin volver a buscar; si solo se ofreció
    # uno, es ese.
    almacen.guardar_agenda([
        {"jid": "573000000031@s.whatsapp.net", "lid": "100000000000031@lid", "nombre": "Juanito Pérez"},
        {"jid": "573000000032@s.whatsapp.net", "lid": "100000000000032@lid", "nombre": "Juanito Xiques"},
        {"jid": "573000000033@s.whatsapp.net", "lid": "100000000000033@lid", "nombre": "Carlos Xiques"}])
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    agente._ofrecidos = ("Juanito", [("100000000000031@lid", "Juanito Pérez"),
                                     ("100000000000032@lid", "Juanito Xiques")])
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        agente.transmitir("Xiques", None, "", accion="bloquear")))
    puente = gui.whatsapp_bridge
    bloqueos = [o[1] for o in puente.orden if o[0] == "block"]
    ok = bloqueos == ["100000000000032@lid"] and agente._ofrecidos == ("", [])
    return ok, f"orden={puente.orden} · ofrecidos={agente._ofrecidos}"


@caso("Lo ya resuelto no se vuelve a buscar, ni tras un reinicio: ni lo elegido ni lo preguntado")
def _(libreta):
    # Comprueba que lo ya resuelto no se vuelve a buscar, ni tras reiniciar.
    # `almacen.anotar_encargo` guarda esa elección para eso.
    almacen.guardar_agenda([
        {"jid": "573000000031@s.whatsapp.net", "lid": "100000000000031@lid", "nombre": "Juanito Pérez"},
        {"jid": "573000000032@s.whatsapp.net", "lid": "100000000000032@lid", "nombre": "Juanito Xiques"},
        {"jid": "573000000033@s.whatsapp.net", "lid": "100000000000033@lid", "nombre": "Carlos Xiques"}])
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    agente._ofrecidos = ("Juanito", [("100000000000031@lid", "Juanito Pérez"),
                                     ("100000000000032@lid", "Juanito Xiques")])
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        agente.transmitir("Xiques", None, "", accion="bloquear")))
    almacen.bajar_a_disco()
    almacen._contactos_cache = None
    reiniciada = AgenteDeContactos(gui=gui)
    reiniciada.jev = _JevDeMentira(falla=True)

    def _despues():
        asyncio.run(reiniciada.transmitir("Xiques", None, "", accion="desbloquear"))
        asyncio.run(reiniciada.transmitir("Juanito", None, "", accion="bloquear"))

    _con_modo_completo_y_sin_voz(_despues)
    orden = [(o[0], o[1]) for o in gui.whatsapp_bridge.orden if o[0] in ("block", "unblock")]
    ok = (orden == [("block", "100000000000032@lid"), ("unblock", "100000000000032@lid"),
                    ("block", "100000000000032@lid")]
          and not reiniciada.jev.criterios)
    return ok, f"orden={orden} · jev consultado={bool(reiniciada.jev.criterios)}"


@caso("Un mes después, reiniciada, 'mándale a Juanito' va directo: sin reloj y sin jev")
def _(libreta):
    # Un nombre aprendido se resuelve sin preguntar ni consultar a jev, también tras reiniciar.
    # Lo hace `_ya_lo_nombro` de `agenda.resolver`.
    from modulos.whatsapp import agenda
    almacen.guardar_agenda([
        {"jid": "573000000041@s.whatsapp.net", "lid": "100000000000041@lid", "nombre": "Juan Diego Pérez"},
        {"jid": "573000000042@s.whatsapp.net", "lid": "100000000000042@lid", "nombre": "Juan David Ríos"}])
    diego = "100000000000041@lid"
    gui = _gui_para_bloquear({"response": "Juan Diego, de parte de Sharith: que ya va para allá."})
    agente = AgenteDeContactos(gui=gui)
    agente.jev = _JevDeMentira({"Juan Diego Pérez": 0.9, "Juan David Ríos": 0.05, "NINGUNO": 0.05})

    def _primera_vez():
        asyncio.run(agente.transmitir("Juanito", None, "ya voy para allá"))
        asyncio.run(agente.transmitir("Juan Diego", None, "ya voy para allá"))

    _con_modo_completo_y_sin_voz(_primera_vez)
    hace_un_mes = time.time() - 30 * 86400
    for entrada in almacen.contactos().values():
        if isinstance(entrada, dict) and entrada.get("encargo_ts"):
            entrada["encargo_ts"] = hace_un_mes
    almacen._guardar_contactos()
    almacen.bajar_a_disco()
    almacen._contactos_cache = None
    reiniciada = AgenteDeContactos(gui=gui)
    reiniciada.jev = _JevDeMentira(falla=True)
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        reiniciada.transmitir("Juanito", None, "ya llegué")))
    a_diego = [o for o in gui.whatsapp_bridge.a(diego, "send")]
    r = asyncio.run(agenda.resolver("juanito", api=_JevDeMentira(falla=True)))
    ok = len(a_diego) == 2 and not reiniciada.jev.criterios and r.get("chat") == diego
    return ok, f"a Juan Diego={len(a_diego)} · jev consultado={bool(reiniciada.jev.criterios)} · {r}"


@caso("Los contactos con encargo le salen a Atlas en el prompt, con cómo los llama él, tras reiniciar")
def _(libreta):
    # El bloque «QUE YA TIENES A MANO» de `resumen_pendientes` lista los contactos con
    # encargo. Sale de la libreta, así que sobrevive a un reinicio.
    almacen.guardar_agenda([
        {"jid": "573000007001@s.whatsapp.net", "lid": "178353181053054@lid", "nombre": "J-Daniel"},
        {"jid": "573000000041@s.whatsapp.net", "lid": "100000000000041@lid", "nombre": "Juan Diego Pérez"}])
    gui = _gui_para_bloquear({"response": "Hola, de parte de Sharith: que ya va para allá."})
    agente = AgenteDeContactos(gui=gui)
    agente.jev = _JevDeMentira({"Juan Diego Pérez": 0.9, "NINGUNO": 0.1})

    def _dos_encargos():
        asyncio.run(agente.transmitir("J-Daniel", None, "ya voy para allá"))
        asyncio.run(agente.transmitir("Juanito", None, "ya voy para allá"))

    _con_modo_completo_y_sin_voz(_dos_encargos)
    almacen.bajar_a_disco()
    almacen._contactos_cache = None
    resumen = AgenteDeContactos(gui=gui).resumen_pendientes()
    ok = ("QUE YA TIENES A MANO" in resumen and "**J-Daniel**" in resumen
          and "**Juan Diego Pérez** (le dices «juanito»" in resumen
          and resumen.index("Juan Diego") < resumen.index("J-Daniel")
          and "178353181053054" not in resumen and "573000007001" not in resumen)
    return ok, resumen


@caso("Un nombre aprendido es de UNA persona: si se usa para otra, deja de ser de la anterior")
def _(libreta):
    # Un nombre aprendido pertenece a una sola persona: `almacen.anotar_encargo` lo quita
    # de los demás. Si no, quedarían dos y se volvería a preguntar.
    from modulos.whatsapp import agenda
    almacen.guardar_agenda([
        {"jid": "573000007001@s.whatsapp.net", "lid": "178353181053054@lid", "nombre": "J-Daniel"},
        {"jid": "573000000051@s.whatsapp.net", "lid": "100000000000051@lid", "nombre": "Daniel Ruiz"}])
    almacen.anotar_encargo("178353181053054@lid", ["dani"])
    antes = agenda._ya_lo_nombro("Dani")
    almacen.anotar_encargo("100000000000051@lid", ["dani"])
    despues = agenda._ya_lo_nombro("Dani")
    ok = bool(antes and antes[0] == "178353181053054@lid"
              and despues and despues[0] == "100000000000051@lid")
    return ok, f"antes={antes} · después={despues}"


@caso("Si al desbloquear resulta que no estaba bloqueado, ese nombre NO se aprende")
def _(libreta):
    # Un nombre solo se aprende si la persona estaba bloqueada al desbloquearla. Si no,
    # es otra y el nombre no se guarda.
    from modulos.whatsapp import agenda
    almacen.guardar_agenda([
        {"jid": "573000007001@s.whatsapp.net", "lid": "178353181053054@lid", "nombre": "J-Daniel"},
        {"jid": "573000000051@s.whatsapp.net", "lid": "100000000000051@lid", "nombre": "Daniel Ruiz"}])
    almacen.marcar_bloqueado("178353181053054@lid", True, por="usuario")
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    agente.jev = _JevDeMentira({"Daniel Ruiz": 0.9, "J-Daniel": 0.05, "NINGUNO": 0.05})
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        agente.transmitir("Dani", None, "", accion="desbloquear")))
    orden = [o for o in gui.whatsapp_bridge.orden if o[0] == "unblock"]
    return not orden and agenda._ya_lo_nombro("Dani") is None, f"orden={orden}"


@caso("Lo que acompaña a un adjunto dice QUÉ es, no el nombre del fichero")
def _(libreta):
    texto = AgenteDeContactos._recado_de_lo_que_le_llega(
        ["/x/archivos/medios/imagen_20260929_155410_309.jpg", "informe.pdf"],
        "genera una imagen de goku y envíasela a juandi")
    ok = ("una imagen" in texto and "un PDF" in texto and "goku" in texto
          and "imagen_20260929" not in texto)
    return ok, texto


@caso("Un bloqueado no le cuesta oído a nadie: su nota de voz no se transcribe")
def _(libreta):
    # Un bloqueado no se transcribe: `router._ev_message` lo corta antes.
    from modulos.whatsapp import medios as medios_mod
    almacen._vistos_cache = None
    almacen.marcar_bloqueado(PESADO, True, por="atlas")
    oidas = []

    async def _correr():
        armazon = _armazon_admin(asyncio.get_running_loop())
        reales = (medios_mod.transcribir, medios_mod.limpiar)

        async def _transcribir(ruta, mimetype=""):
            oidas.append(ruta)
            return "te voy a seguir escribiendo"

        medios_mod.transcribir = _transcribir
        medios_mod.limpiar = lambda *a, **k: None
        try:
            await asyncio.to_thread(armazon._ev_message, {
                "chat": PESADO, "audio_path": "/tmp/acoso.ogg", "message_id": "BLQ-AUDIO",
                "timestamp": time.time()})
            await asyncio.sleep(0.3)
        finally:
            medios_mod.transcribir, medios_mod.limpiar = reales

    _con_modo_completo_y_sin_voz(lambda: asyncio.run(_correr()))
    return not oidas, f"transcritas={oidas}"


# Casos de «a quién» y «qué» que acaban en un tercero: bloquear a la persona equivocada,
# mandar un fichero que no era o dar por hecho algo que no pasó.

@caso("jev entre homónimos sin nada que los separe: se pregunta, en el orden de jev")
def _(libreta):
    # Con homónimos sin nada que los separe se pregunta: jev no decide por quien escribió hoy
    # ni por la última vez que se supo.
    from modulos.whatsapp import agenda
    almacen.guardar_agenda([
        {"jid": "573000000021@s.whatsapp.net", "lid": "100000000000021@lid", "nombre": "Omar Díaz"},
        {"jid": "573000000022@s.whatsapp.net", "lid": "100000000000022@lid", "nombre": "Omar Pérez"},
    ])
    tabla = almacen.contactos()
    for clave in ("573000000021@s.whatsapp.net", "100000000000021@lid"):
        tabla[clave]["ultimo_visto"] = time.time()
    for clave in ("573000000022@s.whatsapp.net", "100000000000022@lid"):
        tabla[clave]["ultimo_visto"] = time.time() - 40 * 86400
    jev = _JevDeMentira({"Omar Díaz": 0.85, "Omar Pérez": 0.10, "NINGUNO": 0.05})
    r = asyncio.run(agenda.resolver("Omar", "dile a Omar que no voy", api=jev))
    nombres = [n for _c, n in r.get("candidatos", [])]
    sin_fecha = not any("última vez" in c for c in jev.criterios.values())
    ok = r["estado"] == "varios" and nombres == ["Omar Díaz", "Omar Pérez"] and sin_fecha
    return ok, f"{r} · opciones={jev.criterios}"


@caso("Con Luisa esperando, 'bloquea a Luis' bloquea a Luis y no a Luisa")
def _(libreta):
    # Comprueba que `_pendiente_por_nombre` compara palabras enteras: «Luis» no es «Luisa».
    luisa, luis = "573001110001@s.whatsapp.net", "573002220002@s.whatsapp.net"
    almacen.registrar_contacto(luisa, "Luisa")
    almacen.registrar_contacto(luis, "Luis Acosador")
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    agente._pendientes[luisa] = {"nombre": "Luisa", "nota": "espera tu dirección", "ts": time.time()}
    asyncio.run(agente.transmitir("Luis", None, "", accion="bloquear"))
    puente = gui.whatsapp_bridge
    historial = gui.agent.memory.compact_history
    ok = (puente.a(luis, "block") and not puente.a(luisa, "block")
          and almacen.esta_bloqueado(luis) and not almacen.esta_bloqueado(luisa)
          and luisa in agente._pendientes and "Luis Acosador" in historial)
    return bool(ok), f"orden={puente.orden} · historial={historial[:200]!r}"


@caso("La lista de espera se busca por palabras enteras, sin tildes, y solo si es UNA persona")
def _(libreta):
    # Busca por palabras enteras y sin tildes: «Ana» no encuentra a «Mariana».
    agente = _agente()
    agente._pendientes = {
        "100000000000031@lid": {"nombre": "Mariana", "nota": "x", "ts": 0},
        "100000000000032@lid": {"nombre": "Juan", "nota": "x", "ts": 0},
        "100000000000033@lid": {"nombre": "Gabriel Arcángel", "nota": "x", "ts": 0},
        "100000000000034@lid": {"nombre": "Pedro Pérez", "nota": "x", "ts": 0},
        "100000000000035@lid": {"nombre": "Pedro Gómez", "nota": "x", "ts": 0},
    }
    esperado = {"Ana": None, "Juan Carlos": None, "Mari": None, "Pedro": None,
                "juan": "100000000000032@lid", "MARIANA": "100000000000031@lid",
                "gabriel arcangel": "100000000000033@lid", "Gabriel": "100000000000033@lid"}
    salio = {q: agente._pendiente_por_nombre(q) for q in esperado}
    return salio == esperado, f"{salio}"


@caso("Resuelto por la lista de espera, el aviso dice a QUIÉN se le hizo")
def _(libreta):
    # Comprueba que el aviso dice a quién se bloqueó (el nombre resuelto), no el de la consulta.
    gabriel = "573001110033@s.whatsapp.net"
    almacen.registrar_contacto(gabriel, "Gabriel Arcángel")
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    agente._pendientes[gabriel] = {"nombre": "Gabriel Arcángel", "nota": "x", "ts": time.time()}
    asyncio.run(agente.transmitir("gabriel", None, "", accion="bloquear"))
    historial = gui.agent.memory.compact_history
    ok = gui.whatsapp_bridge.a(gabriel, "block") and "bloqueé a Gabriel Arcángel" in historial
    return bool(ok), f"historial={historial[:200]!r}"


@caso("Un bloqueado no espera nada: ni sale en 'esperando tu dirección' ni se resuelve por ahí")
def _(libreta):
    # Comprueba que un bloqueado no figura como pendiente en `resumen_pendientes` ni en
    # `_pendiente_por_nombre`.
    agente = _agente()
    agente._pendientes = {
        PESADO: {"nombre": "Pesado", "nota": "insiste", "ts": 0},
        CHAT: {"nombre": "Gabriel", "nota": "pregunta la hora", "ts": 0},
    }
    almacen.marcar_bloqueado(PESADO, True, por="whatsapp")
    resumen = agente.resumen_pendientes()
    ok = ("Gabriel" in resumen and "Pesado" not in resumen
          and agente._pendiente_por_nombre("Pesado") is None)
    return ok, f"resumen={resumen[:200]!r}"


@caso("'La foto' es solo algo genérico y reciente; 'la presentación de ventas' va a la entrega")
def _(libreta):
    # Comprueba que «la foto» cuenta como referencia genérica y reciente, y que «la presentación de
    # ventas» no se busca por subcadena.
    foto = os.path.join(libreta.carpeta, "wa_imagen_privada.jpg")
    pdf = os.path.join(libreta.carpeta, "cedula.pdf")
    for ruta in (foto, pdf):
        with open(ruta, "wb") as f:
            f.write(b"x")
    agente = _agente()
    ahora = time.time()
    agente._lo_que_mando_el_dueno = [
        {"ruta": foto, "tipo": "imagen", "ts": ahora - 60, "nombre": "wa_imagen_privada.jpg"},
        {"ruta": pdf, "tipo": "documento", "ts": ahora - 30, "nombre": "cedula.pdf"},
    ]

    def _nombres(r):
        return None if r is None else [x["nombre"] for x in r]

    esperado = {
        "la foto": ["wa_imagen_privada.jpg"], "esta imagen": ["wa_imagen_privada.jpg"],
        "las fotos": ["wa_imagen_privada.jpg"], "el pdf que te mandé": ["cedula.pdf"],
        "el documento": ["cedula.pdf"],
        "la presentación de ventas": None, "el pdf del contrato": None,
        "la imagen generada": None, "la captura del error": None, "informe.pdf": None,
    }
    recientes = {ref: _nombres(agente._lo_ultimo_del_dueno(ref)) for ref in esperado}
    for x in agente._lo_que_mando_el_dueno:
        x["ts"] -= 3 * 86400
    viejas = {ref: _nombres(agente._lo_ultimo_del_dueno(ref)) for ref in ("la foto", "el pdf")}
    ok = recientes == esperado and viejas == {"la foto": [], "el pdf": []}
    return ok, f"recientes={recientes} · de hace 3 días={viejas}"


@caso("Lo que sale para un contacto se le confirma al dueño con su nombre de verdad")
def _(libreta):
    # Comprueba que la confirmación al dueño nombra el fichero y el contacto reales, no «la foto».
    almacen.guardar_agenda([
        {"jid": "573000000011@s.whatsapp.net", "lid": "100000000000011@lid", "nombre": "Carlos Perez"}])
    foto = os.path.join(libreta.carpeta, "boda_2026.jpg")
    with open(foto, "wb") as f:
        f.write(b"\xff\xd8\xff\xe0 no es un jpeg de verdad")
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    agente.recordar_lo_que_mando_el_dueno(foto, "imagen")
    asyncio.run(agente.transmitir("Carlos Perez", None, "", adjuntos=["la foto"]))
    al_dueno = gui.whatsapp_bridge.a(YO, "send")
    ok = al_dueno and "boda_2026.jpg" in al_dueno[-1][2]
    return bool(ok), f"al dueño={al_dueno}"


@caso("'La foto' que le llega a un contacto es la de ESE mensaje, no una que él mandó mientras tanto")
def _(libreta):
    # Comprueba que `_mandar_adjuntos` toma la foto del mensaje concreto (`momento`).
    almacen.guardar_agenda([
        {"jid": "573000000011@s.whatsapp.net", "lid": "100000000000011@lid", "nombre": "Carlos Perez"}])
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    ahora = time.time()
    for nombre, hace in (("la_del_mensaje.jpg", 20), ("otra_privada.jpg", 5)):
        ruta = os.path.join(libreta.carpeta, nombre)
        with open(ruta, "wb") as f:
            f.write(b"\xff\xd8\xff\xe0 no es un jpeg de verdad")
        agente.recordar_lo_que_mando_el_dueno(ruta, "imagen")
        agente._lo_que_mando_el_dueno[-1]["ts"] = ahora - hace
    asyncio.run(agente.transmitir("Carlos Perez", None, "", adjuntos=["la foto"], momento={
        "llego": ahora - 10, "mensaje": "mándale la foto a Carlos", "canal": "whatsapp"}))
    al_dueno = gui.whatsapp_bridge.a(YO, "send")
    ok = al_dueno and "la_del_mensaje.jpg" in al_dueno[-1][2] and "otra_privada" not in str(al_dueno)
    return bool(ok), f"al dueño={al_dueno}"


@caso("'La foto' no sale si justo después de pedirla llegó otra pegada: se le pregunta cuál")
def _(libreta):
    # Si llega otra foto justo después de la pedida, no se envía a Carlos la que no es.
    almacen.guardar_agenda([
        {"jid": "573000000011@s.whatsapp.net", "lid": "100000000000011@lid", "nombre": "Carlos Perez"}])
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    ahora = time.time()
    for nombre, hace, pie in (("la_de_antes.jpg", 300, "mira esto"), ("la_pegada.jpg", 5, "")):
        ruta = os.path.join(libreta.carpeta, nombre)
        with open(ruta, "wb") as f:
            f.write(b"\xff\xd8\xff\xe0 no es un jpeg de verdad")
        agente.recordar_lo_que_mando_el_dueno(ruta, "imagen", pie=pie, con=nombre)
        agente._lo_que_mando_el_dueno[-1]["ts"] = ahora - hace
    asyncio.run(agente.transmitir("Carlos Perez", None, "", adjuntos=["la foto"], momento={
        "llego": ahora - 10, "mensaje": "mándale la foto a Carlos", "canal": "whatsapp"}))
    al_dueno = gui.whatsapp_bridge.a(YO, "send")
    ficheros = [o for o in gui.whatsapp_bridge.orden if o[0] == "file"]
    # Comprueba que al usuario se le avisa de la foto que llegó justo después.
    ok = not ficheros and al_dueno and "me llegó una foto" in al_dueno[-1][2]
    return bool(ok), f"ficheros={ficheros} · al dueño={al_dueno}"


@caso("'Mándale este documento' y el documento detrás, aún entrando: se espera a que entre y sale ESE")
def _(libreta):
    # Con un documento aún entrando, se espera a que llegue y se envía ese, no uno anterior.
    almacen.guardar_agenda([
        {"jid": "573000000011@s.whatsapp.net", "lid": "100000000000011@lid", "nombre": "Carlos Perez"}])
    gui = _gui_para_bloquear()
    ruta = os.path.join(libreta.carpeta, "contrato_nuevo.pdf")
    with open(ruta, "wb") as f:
        f.write(b"%PDF-1.4 no es un pdf de verdad")
    esperas = []

    class _Router:
        async def esperar_lo_que_entra(self):
            # Mientras tanto el documento termina de leerse y se registra, sin texto.
            esperas.append(1)
            await asyncio.sleep(0.05)
            agente.recordar_lo_que_mando_el_dueno(ruta, "documento", pie="", con="(el documento)")
            return 0

    agente = AgenteDeContactos(gui=gui, router=_Router())
    asyncio.run(agente.transmitir("Carlos Perez", None, "", adjuntos=["el documento"], momento={
        "llego": time.time(), "mensaje": "mándale este documento a Carlos", "canal": "whatsapp"}))
    al_dueno = gui.whatsapp_bridge.a(YO, "send")
    ficheros = [o for o in gui.whatsapp_bridge.orden if o[0] == "file"]
    ok = esperas == [1] and len(ficheros) == 1 and al_dueno and "contrato_nuevo.pdf" in al_dueno[-1][2]
    return bool(ok), f"esperas={esperas} · ficheros={ficheros} · al dueño={al_dueno}"


@caso("Si lo que mandó detrás sigue entrando cuando se rinde la espera, no sale el documento de antes: se le dice")
def _(libreta):
    # Si la espera se rinde con el documento aún leyéndose, no se envía el anterior.
    almacen.guardar_agenda([
        {"jid": "573000000011@s.whatsapp.net", "lid": "100000000000011@lid", "nombre": "Carlos Perez"}])
    gui = _gui_para_bloquear()
    vieja = os.path.join(libreta.carpeta, "nomina.pdf")
    with open(vieja, "wb") as f:
        f.write(b"%PDF-1.4 la nomina, no es un pdf de verdad")

    class _Router:
        async def esperar_lo_que_entra(self):
            return 1  # Se rinde la espera aunque el documento siga leyéndose.

    agente = AgenteDeContactos(gui=gui, router=_Router())
    agente.recordar_lo_que_mando_el_dueno(vieja, "documento", pie="", con="(la nómina)")
    agente._lo_que_mando_el_dueno[-1]["ts"] -= 900
    asyncio.run(agente.transmitir("Carlos Perez", None, "", adjuntos=["el documento"], momento={
        "llego": time.time(), "mensaje": "mándale este documento a Carlos", "canal": "whatsapp"}))
    al_dueno = gui.whatsapp_bridge.a(YO, "send")
    ficheros = [o for o in gui.whatsapp_bridge.orden if o[0] == "file"]
    ok = not ficheros and al_dueno and "todavía me está entrando" in al_dueno[-1][2]
    return bool(ok), f"ficheros={ficheros} · al dueño={al_dueno}"


@caso("'Dile X y bloquéalo': si el recado no sale, no se bloquea y lo decide él")
def _(libreta):
    # Si el recado no sale, no se bloquea: lo decide el usuario.
    pesado_jid = "573001234567@s.whatsapp.net"
    almacen.registrar_contacto(pesado_jid, "Pesado Total")
    gui = _gui_para_bloquear({"response": "Te dejo el recado: que no le escribas más."})
    agente = AgenteDeContactos(gui=gui)
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        agente.transmitir("Pesado Total", None, "que no me escriba más", accion="bloquear")))
    tipos = [o[0] for o in gui.whatsapp_bridge.a(pesado_jid) if o[0] in ("send", "block")]
    almacen.marcar_bloqueado(pesado_jid, False)
    # Si el modelo no devuelve frase, no sale nada y no se bloquea.
    gui2 = _gui_para_bloquear({"response": ""})
    agente2 = AgenteDeContactos(gui=gui2)
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        agente2.transmitir("Pesado Total", None, "que no me escriba más", accion="bloquear")))
    historial = gui2.agent.memory.compact_history
    ok = (tipos == ["send", "block"]
          and not gui2.whatsapp_bridge.a(pesado_jid, "block")
          and not almacen.esta_bloqueado(pesado_jid)
          and "SIN MANDAR" in historial and "que no me escriba más" in historial
          and "SIN HACER" in historial)
    return ok, f"con frase={tipos} · sin frase={gui2.whatsapp_bridge.orden} · historial={historial[:240]!r}"


@caso("Un bloqueo de Atlas que falló no se repite: ni otra orden ni otro aviso")
def _(libreta):
    # Si un bloqueo falla, no se reintenta ni se vuelve a avisar al usuario.
    # Tras un fallo reciente, no se envía otra despedida al contacto.
    gui = _gui_para_bloquear({"response": "Hasta aquí.", "bloquear": True, "urgente": False,
                              "para_el_usuario": "insultos después de pedirle que parara"},
                             acuse=False)
    agente = AgenteDeContactos(gui=gui)

    async def _dos_veces():
        _dice(PESADO, almacen.AUTOR_CONTACTO, "te voy a buscar")
        await agente._responder(PESADO, "Pesado")
        _dice(PESADO, almacen.AUTOR_CONTACTO, "y otra vez")
        await agente._responder(PESADO, "Pesado")

    _con_modo_completo_y_sin_voz(lambda: asyncio.run(_dos_veces()))
    puente = gui.whatsapp_bridge
    ordenes = puente.a(PESADO, "block")
    al_dueno = puente.a(YO, "send")
    al_pesado = puente.a(PESADO, "send")
    nota = (agente._pendientes.get(PESADO) or {}).get("nota", "")
    ok = (len(ordenes) == 1 and len(al_dueno) == 1 and len(al_pesado) == 1
          and not almacen.esta_bloqueado(PESADO) and "SIN bloquear" in nota)
    return ok, (f"órdenes={ordenes} · avisos al dueño={al_dueno} · "
                f"al acosador={len(al_pesado)} · nota={nota!r}")


@caso("Desbloquear a quien no está bloqueado no manda la orden: se le dice al dueño")
def _(libreta):
    # Desbloquear a un contacto que no está bloqueado no envía la orden; se avisa al usuario.
    luis = "573002220002@s.whatsapp.net"
    almacen.registrar_contacto(luis, "Luis Acosador")
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    asyncio.run(agente.transmitir("Luis Acosador", None, "", accion="desbloquear"))
    historial = gui.agent.memory.compact_history
    ok = not gui.whatsapp_bridge.a(luis, "unblock") and "no figura como bloqueado" in historial
    return ok, f"orden={gui.whatsapp_bridge.orden} · historial={historial[:200]!r}"


@caso("Si el encargo revienta por dentro, al dueño se le dice (no muere en silencio)")
def _(libreta):
    # transmitir captura cualquier excepción y avisa al usuario.
    # Sin eso, la tarea moriría en silencio.
    from modulos.whatsapp import agenda

    async def _revienta(*_a, **_k):
        raise RuntimeError("dictionary changed size during iteration")

    real = agenda.resolver
    agenda.resolver = _revienta
    try:
        gui = _gui_para_bloquear()
        agente = AgenteDeContactos(gui=gui)
        asyncio.run(agente.transmitir("Alguien Nuevo", None, "que ya voy"))
    finally:
        agenda.resolver = real
    al_dueno = gui.whatsapp_bridge.a(YO, "send")
    return len(al_dueno) == 1 and "Alguien Nuevo" in al_dueno[0][2], f"al dueño={al_dueno}"


@caso("La agenda se recorre sobre una COPIA: un contacto que entra a mitad no la tumba")
def _(libreta):
    # Recorre una copia de `almacen.contactos()`: iterarla en vivo falla si cambia de tamaño, y
    # puntuar añade claves la primera vez.
    from modulos.whatsapp import agenda
    almacen.guardar_agenda([
        {"jid": f"57300009{n:04d}@s.whatsapp.net", "lid": f"30000000{n:07d}@lid",
         "nombre": f"Persona {n}"} for n in range(40)])
    reales = (agenda._parecido_de_nombre, agenda.sin_tildes)
    metidos = []

    def _mete_uno():
        if len(metidos) < 2:
            clave = f"57311111{len(metidos):04d}@s.whatsapp.net"
            metidos.append(clave)
            almacen.registrar_contacto(clave, "Recién llegado")

    def _parecido(*a):
        _mete_uno()
        return reales[0](*a)

    def _sin_tildes(texto):
        _mete_uno()
        return reales[1](texto)

    fallo = ""
    try:
        agenda._parecido_de_nombre = _parecido
        agenda._puntuar_la_agenda("Persona")
        metidos.clear()
        agenda.sin_tildes = _sin_tildes
        agenda._coincidencias("Persona 7")
    except RuntimeError as e:
        fallo = str(e)
    finally:
        agenda._parecido_de_nombre, agenda.sin_tildes = reales
    return not fallo, fallo or "sin RuntimeError"


@caso("El córtex recuerda al contacto que él nombra por una palabra, con sus encargos y nada más")
def _(libreta):
    # Solo recuerda al contacto con encargos, y solo lo que el usuario le encargó para él:
    # ni sus mensajes, ni lo que Atlas le envió, ni lo que contestó.
    daisy = "100000000000061@lid"
    almacen.guardar_agenda([
        {"jid": "573000000061@s.whatsapp.net", "lid": daisy, "nombre": "Daisy Rosario"},
        {"jid": "573000000062@s.whatsapp.net", "lid": "100000000000062@lid", "nombre": "Carla Méndez"}])
    almacen.anotar_encargo(daisy, ["daisy rosario"])
    _dice(daisy, almacen.AUTOR_USUARIO_INSTRUCCION, "dile que me hable", hace_segundos=120)
    _dice(daisy, almacen.AUTOR_ATLAS, "Me dice Sharith que le hables, que te necesita", hace_segundos=110)
    _dice(daisy, almacen.AUTOR_CONTACTO, "ya voy, dame cinco minutos", hace_segundos=60)
    _dice(daisy, almacen.AUTOR_USUARIO_DIRECTO, "jajaja tranquila", hace_segundos=30)
    bloque, nombres = _agente().recuerdo_de_contactos("atlas dile a daisy que deje lo que esta haciendo")
    nada, nadie = _agente().recuerdo_de_contactos("prende la luz del cuarto y dile a carla que venga")
    ok = (nombres == ["Daisy Rosario"] and "**Daisy Rosario**" in bloque
          and "te encargó para esta persona" in bloque and "«dile que me hable»" in bloque
          and "Me dice Sharith" not in bloque and "ya voy" not in bloque and "jajaja" not in bloque
          and "100000000000061" not in bloque and "573000000061" not in bloque
          and not nada and nadie == [])
    return ok, f"{nombres} · sin encargo={nadie}\n{bloque}"


@caso("Con dos que casan en el córtex gana el nombre entero o el suyo; con uno suelto, salen los dos")
def _(libreta):
    diego, david = "100000000000041@lid", "100000000000042@lid"
    almacen.guardar_agenda([
        {"jid": "573000000041@s.whatsapp.net", "lid": diego, "nombre": "Juan Diego Pérez"},
        {"jid": "573000000042@s.whatsapp.net", "lid": david, "nombre": "Juan David Ríos"}])
    almacen.anotar_encargo(diego, ["juanito"])
    almacen.anotar_encargo(david, ["juan david rios"])
    _, por_apodo = _agente().recuerdo_de_contactos("mándale esto a juanito")
    _, entero = _agente().recuerdo_de_contactos("y a Juan David Ríos dile que sí")
    varios, sueltos = _agente().recuerdo_de_contactos("dile a juan que ya llegué")
    ok = (por_apodo == ["Juan Diego Pérez"] and entero == ["Juan David Ríos"]
          and sorted(sueltos) == ["Juan David Ríos", "Juan Diego Pérez"] and "Casan varios" in varios)
    return ok, f"apodo={por_apodo} · entero={entero} · suelto={sueltos}"


@caso("La línea del córtex dice a quién recuerda de WhatsApp en vez de «Sin memoria necesaria»")
def _(libreta):
    # El nombre va escapado: con corchetes, rich se lo comía como estilo.
    import io
    from rich.console import Console
    from core import obsidian_memory
    cortex = object.__new__(obsidian_memory.ObsidianMemoryManager)
    cortex._decide_system_one = lambda: True

    async def _sin_notas_del_wiki(*_a, **_k):
        return {"notas": [], "ms": 1}

    cortex._decidir_con_system_one = _sin_notas_del_wiki
    real, lineas = obsidian_memory.console, []
    for recordados in (["Daisy [Rosario]"], []):
        salida = io.StringIO()
        obsidian_memory.console = Console(file=salida, width=200)
        try:
            asyncio.run(cortex.load_background_context("dile a daisy", "", None, recordados=recordados))
        finally:
            obsidian_memory.console = real
        lineas.append(salida.getvalue())
    ok = ("de WhatsApp recuerda a Daisy [Rosario]" in lineas[0] and "Sin memoria necesaria" not in lineas[0]
          and "Sin memoria necesaria" in lineas[1])
    return ok, " | ".join(linea.strip() for linea in lineas)


# Recados de llamada del agente de contactos.

class _RouterConRecado:
    """Router de prueba para un recado de llamada abierto: qué darle a la persona y a quién contarle
    lo que contesta.
    """

    def __init__(self, chat, texto):
        self.chat, self.texto, self.dados = chat, texto, []

    def recado_para_el_agente(self, chat_id):
        return self.texto if chat_id == self.chat else ""

    def recado_dado_por_escrito(self, chat_id, texto):
        self.dados.append((chat_id, texto))
        return True

    def olvidar_la_entrega_fallida(self, chat_id):
        pass


@caso("Modo completo con un recado de llamada abierto: el agente de su chat lo lleva en su instrucción, y lo que "
      "contesta va al recado")
def _(libreta):
    # Con un recado de llamada abierto, el agente contesta sabiendo que tiene algo que dar; lo
    # marca el bloque de `_redactar_y_enviar`.
    daya = "100000000000077@lid"
    gui = _gui_para_bloquear()
    modelo = _ModeloConGuion({"response": "Hola, sí: te llamaba para decirte que ya te envió lo que pediste."})
    gui.agent.api_whatsapp_contacts = modelo
    agente = AgenteDeContactos(gui=gui)
    agente.router = _RouterConRecado(daya, "Te pidieron hacerle llegar esto: «ya le envié lo que pidió». Dáselo.")
    _dice(daya, almacen.AUTOR_CONTACTO, "hola, ¿me llamabas?")
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(agente._responder(daya, "Daya")))
    instruccion = modelo.llamadas[0][-1]["content"] if modelo.llamadas else ""
    enviados = [o[2] for o in gui.whatsapp_bridge.a(daya, "send")]
    ok = ("«ya le envié lo que pidió»" in instruccion and len(enviados) == 1
          and agente.router.dados == [(daya, enviados[0])])
    return ok, f"instrucción={instruccion[-200:]!r} · enviados={enviados} · al recado={agente.router.dados}"


@caso("transmitir dice si salió: «envíale esto y luego llámala» lo espera antes de marcar")
def _(libreta):
    # `transmitir` devuelve si el envío salió: la llamada solo afirma que ya se envió si es verdad.
    almacen.guardar_agenda([
        {"jid": "573000000078@s.whatsapp.net", "lid": "100000000000078@lid", "nombre": "Daya"}])
    gui = _gui_para_bloquear()
    gui.agent.api_whatsapp_contacts = _ModeloConGuion(
        {"response": "Daya, te escribo de su parte: ya te mandó lo que pediste."})
    agente = AgenteDeContactos(gui=gui)
    salio = _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        agente.transmitir("Daya", None, "ya te mandó lo que pediste")))
    nadie = _con_modo_completo_y_sin_voz(lambda: asyncio.run(
        agente.transmitir("Nadie Inexistente Xyz", None, "hola")))
    return salio is True and nadie is False, f"salió={salio!r} · a nadie={nadie!r}"


@caso("El susurro entra solo en la llamada DESCOLGADA, y con la misma persona aunque cambie el aparato")
def _(libreta):
    # El susurro solo entra en una llamada descolgada, y reconoce a la persona aunque cambie el
    # aparato (`:12`) o su identificador (teléfono o @lid).
    from types import SimpleNamespace as NS
    cabeza = NS(chat_id="100000000000079:12@lid", turnos=[])
    sonando = AgenteDeContactos(gui=NS(whatsapp=NS(_llamada_en_curso=cabeza, _atendedora=NS(contesto=False))))
    en_linea = AgenteDeContactos(gui=NS(whatsapp=NS(_llamada_en_curso=cabeza, _atendedora=NS(contesto=True))))
    a = sonando._susurrar_en_la_llamada("100000000000079@lid", "que ya salgo", "Daya")
    b = en_linea._susurrar_en_la_llamada("100000000000079@lid", "que ya salgo", "Daya")
    c = en_linea._susurrar_en_la_llamada("100000000000080@lid", "otra cosa", "Otro")
    ok = a is False and b is True and c is False and len(cabeza.turnos) == 1
    return ok, f"sonando={a} · descolgada={b} · otra persona={c} · turnos={len(cabeza.turnos)}"


# Envíos a contactos.

DAYA = "100000000000081@lid"


def _con_daya_y_juandi():
    almacen.guardar_agenda([
        {"jid": "573000000081@s.whatsapp.net", "lid": DAYA, "nombre": "Daya"},
        {"jid": "573000000082@s.whatsapp.net", "lid": "100000000000082@lid", "nombre": "Juandi"}])


def _fichero(carpeta, nombre, contenido=b"\xff\xd8\xff\xe0 no es de verdad"):
    ruta = os.path.join(carpeta, nombre)
    with open(ruta, "wb") as f:
        f.write(contenido)
    return ruta


class _BucleQueReleva:
    """Bucle mínimo que usa `_relevar_a_whatsapp`; el agente de WhatsApp anota los pedidos que
    recibe.
    """

    def __init__(self, carpeta, **turno):
        from types import SimpleNamespace as NS
        from modulos.whatsapp.avisos import pedido_desde_el_panel
        self.pedidos, self.avisos = [], []
        pedidos, avisos = self.pedidos, self.avisos

        async def _avisar(contexto, **k):
            # Argumentos de `avisar`: `sobre`, si también va al panel, el contexto y `respaldo`.
            avisos.append((k.get("sobre"), pedido_desde_el_panel.get(), contexto, k.get("respaldo")))
            return True

        class _AgenteWA:
            _lo_que_mando_el_dueno = []
            canal_admin = NS(avisar=_avisar)

            def _lo_ultimo_del_dueno(self, referencia, *a, **k):
                return AgenteDeContactos._lo_ultimo_del_dueno(self, referencia, *a, **k)

            async def transmitir(self, nombre, chat_id, instruccion, **k):
                pedidos.append((nombre, instruccion, k.get("adjuntos"), k.get("rutas_suyas"), k.get("al_panel")))
                return True

        self._envios_whatsapp = set()
        self.memory = NS(compact_history="")
        self.agent = NS(gui=NS(whatsapp_agente=_AgenteWA()))
        self._obtener_directorio_trabajo_activo = lambda: carpeta
        for k, v in turno.items():
            setattr(self, k, v)


def _relevar(yo, datos, texto, **k):
    from core.conversational_loop import ConversationalLoop

    async def _correr():
        ConversationalLoop._relevar_a_whatsapp(yo, datos, texto, **k)
        await asyncio.sleep(0.02)

    asyncio.run(_correr())


@caso("Varias personas en un envío: cada una sale por su cuenta y con SU guarda")
def _(libreta):
    # Cada persona de `to` sale en su propia orden, con su propia guarda.
    # Una lista en `send_whatsapp` también se reparte por persona.
    yo = _BucleQueReleva(libreta.carpeta)
    _relevar(yo, {"response": "Va.", "send_whatsapp": {"to": ["Daya", "Juandi"], "message": "los archivos",
                                                        "adjuntos": ["estos"]}}, "envíale estos archivos a Daya y a Juandi")
    a_los_dos = [p[0] for p in yo.pedidos]
    tareas = [para for para, _t in yo._envios_del_turno]
    yo2 = _BucleQueReleva(libreta.carpeta)
    pedido = "genera la foto y mándasela a Daya"
    _relevar(yo2, {"send_whatsapp": [{"to": "Daya", "message": "la foto", "adjuntos": ["C:/w/imagen_1.png"]},
                                     {"to": "Pedro", "message": "la foto", "adjuntos": ["C:/w/imagen_1.png"]}]},
             pedido, peticion_del_dueno=pedido)
    ok = (a_los_dos == ["Daya", "Juandi"] and tareas == ["Daya", "Juandi"]
          and [p[0] for p in yo2.pedidos] == ["Daya"] and "«Pedro»" in yo2.memory.compact_history)
    return ok, f"a los dos={yo.pedidos} · desde la síntesis={yo2.pedidos} · {yo2.memory.compact_history[-200:]!r}"


@caso("Una respuesta en piezas sin orden no sale como texto: se junta y le llega a cada una")
def _(libreta):
    # Las piezas sin orden se juntan y van cada una a su destinatario, nunca como texto. Con una
    # orden al lado, el `send_whatsapp` suelto se conserva.
    from core.conversational_loop import envios_a_contactos, partir_delegaciones
    junta, resto = partir_delegaciones([
        {"response": "Va, se lo mando a las dos.", "send_whatsapp": {"to": "Daya", "message": "x"}},
        {"send_whatsapp": {"to": "Juandi", "message": "x"}}])
    con_orden, resto2 = partir_delegaciones([
        {"response": "Se lo mando y luego la llamo.", "send_whatsapp": {"to": "Daya", "adjuntos": ["esto"]}},
        {"command": "llamar", "a_quien": "Daya", "encargo": "que ya se lo mandé", "tras_enviar": True}])
    # Con otra orden delante, el envío va con la llamada que lo espera: los dos salen en el mismo paso.
    busca, resto3 = partir_delegaciones([
        {"agent": "fast_search", "task": "precio del dólar"},
        {"command": "llamar", "a_quien": "Daya", "encargo": "que ya se lo mandé", "tras_enviar": True},
        {"response": "Busco eso, se lo mando y la llamo.", "send_whatsapp": {"to": "Daya", "adjuntos": ["esto"]}}])
    ok = (isinstance(junta, dict) and resto == [] and junta.get("response") == "Va, se lo mando a las dos."
          and [e["to"] for e in envios_a_contactos(junta)] == ["Daya", "Juandi"]
          and con_orden.get("command") == "llamar" and resto2 == []
          and [e["to"] for e in envios_a_contactos(con_orden)] == ["Daya"]
          and not envios_a_contactos(busca) and len(resto3) == 1
          and [e["to"] for e in envios_a_contactos(resto3)] == ["Daya"])
    return ok, f"junta={junta} · con orden={con_orden} · con otra delante={busca} / {resto3}"


@caso("'Envíale esto a Daya': sale lo que vino con su mensaje; y 'los archivos' lleva también sus fotos")
def _(libreta):
    # «Esto» sale con lo que vino en su mensaje, y «los archivos» lleva también sus fotos.
    _con_daya_y_juandi()
    salidos = []
    for referencia, pedido in (("esto", "envíale esto a Daya"), ("los archivos", "envíale los archivos a Daya")):
        gui = _gui_para_bloquear()
        agente = AgenteDeContactos(gui=gui)
        privada = _fichero(libreta.carpeta, "privada.jpg")
        agente.recordar_lo_que_mando_el_dueno(privada, "imagen", pie="mira", con="mira")
        agente._lo_que_mando_el_dueno[-1]["ts"] -= 60
        pdf = _fichero(libreta.carpeta, "cuentas.pdf", b"%PDF-1.4 no es de verdad")
        foto = _fichero(libreta.carpeta, "recibo.jpg")
        agente.recordar_lo_que_mando_el_dueno(pdf, "documento", pie=pedido, con=pedido)
        agente.recordar_lo_que_mando_el_dueno(foto, "imagen", pie="", con=pedido)
        _con_modo_completo_y_sin_voz(lambda: asyncio.run(agente.transmitir(
            "Daya", None, "", adjuntos=[referencia],
            momento={"llego": time.time(), "mensaje": pedido, "canal": "whatsapp"})))
        salidos.append(sorted(os.path.basename(o[2]) for o in gui.whatsapp_bridge.a(DAYA, "file")))
    ok = salidos == [["cuentas.pdf", "recibo.jpg"], ["cuentas.pdf", "recibo.jpg"]]
    return ok, f"esto={salidos[0]} · los archivos={salidos[1] if len(salidos) > 1 else None}"


@caso("'Los archivos' con una foto suya de antes: sale el documento y la confirmación dice qué quedó fuera")
def _(libreta):
    # «Los archivos» a otra persona van sin fotos; la confirmación lo dice.
    _con_daya_y_juandi()
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    ahora = time.time()
    for nombre, hace, tipo in (("selfie_de_antes.jpg", 60, "imagen"), ("presupuesto.pdf", 30, "documento")):
        agente.recordar_lo_que_mando_el_dueno(_fichero(libreta.carpeta, nombre), tipo, pie="", con=nombre)
        agente._lo_que_mando_el_dueno[-1]["ts"] = ahora - hace
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(agente.transmitir(
        "Daya", None, "", adjuntos=["los archivos"],
        momento={"llego": ahora, "mensaje": "envíale los archivos a Daya", "canal": "whatsapp"})))
    ficheros = [os.path.basename(o[2]) for o in gui.whatsapp_bridge.a(DAYA, "file")]
    al_dueno = gui.whatsapp_bridge.a(YO, "send")
    ok = (ficheros == ["presupuesto.pdf"] and al_dueno
          and "No le mandé «selfie_de_antes.jpg»" in al_dueno[-1][2])
    return bool(ok), f"ficheros={ficheros} · al dueño={al_dueno}"


@caso("Su ruta exacta sale aunque pasara la media hora, y la de una programada a su hora; por carpeta, nada")
def _(libreta):
    # La ruta exacta sale aunque caduque el plazo; nunca se envía por carpeta.
    from core import entrega
    _con_daya_y_juandi()
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    suya = _fichero(libreta.carpeta, "wa_imagen_suya.jpg")
    agente.recordar_lo_que_mando_el_dueno(suya, "imagen", pie="", con="(foto)")
    agente._lo_que_mando_el_dueno[-1]["ts"] -= 2 * 3600
    de_un_contacto = _fichero(libreta.carpeta, "wa_imagen_de_otro.jpg")
    de_la_programada = _fichero(libreta.carpeta, "wa_imagen_programada.jpg")
    a_la_entrega = []

    async def _a_peticion(self, que, base, nombre="", node_id=""):
        a_la_entrega.append(os.path.basename(str(que)))
        return {"ok": False}

    real = entrega.Entregador.a_peticion
    entrega.Entregador.a_peticion = _a_peticion
    momento = {"llego": time.time(), "mensaje": "mándasela a Daya", "canal": "whatsapp"}
    try:
        for adjuntos, k in (([suya], {"momento": momento}), ([de_un_contacto], {"momento": momento}),
                            ([de_la_programada], {"rutas_suyas": [de_la_programada]}),
                            ([suya], {})):
            _con_modo_completo_y_sin_voz(lambda: asyncio.run(agente.transmitir(
                "Daya", None, "", adjuntos=adjuntos, **k)))
    finally:
        entrega.Entregador.a_peticion = real
    salieron = [os.path.basename(o[2]) for o in gui.whatsapp_bridge.a(DAYA, "file")]
    ok = (salieron == ["wa_imagen_suya.jpg", "wa_imagen_programada.jpg"]
          and a_la_entrega == ["wa_imagen_de_otro.jpg", "wa_imagen_suya.jpg"])
    return ok, f"salieron={salieron} · a la entrega={a_la_entrega}"


@caso("Desde la síntesis 'esto' no sale; en una programada su ruta va con `rutas_suyas`; del panel, `al_panel`")
def _(libreta):
    # Desde la síntesis, «esto» no es lo último enviado. Las rutas de una programada salen de
    # `agente._de_la_programada`; el panel pasa `al_panel`.
    from types import SimpleNamespace as NS
    pedido = "mañana a las 8 envíale esta foto a Daya"
    ruta = "archivos/medios/wa_imagen_1.jpg"
    yo = _BucleQueReleva(libreta.carpeta, _programada_del_turno="p1", turno_origen={"channel": "gui"},
                         programadas=NS(ficheros_de=lambda pid: [ruta] if pid == "p1" else []))
    _relevar(yo, {"send_whatsapp": {"to": "Daya", "message": "la foto", "adjuntos": ["esto", ruta]}},
             pedido, peticion_del_dueno=pedido)
    sintesis = "genera el informe y mándaselo a Daya"
    yo2 = _BucleQueReleva(libreta.carpeta)
    _relevar(yo2, {"send_whatsapp": {"to": "Daya", "message": "el informe", "adjuntos": ["esto", "C:/w/informe.pdf"]}},
             sintesis, peticion_del_dueno=sintesis)
    ok = (yo.pedidos == [("Daya", "la foto", ["esto", ruta], [ruta], True)]
          and "NO se le mandó" not in yo.memory.compact_history
          and yo2.pedidos == [("Daya", "el informe", ["C:/w/informe.pdf"], None, None)]
          and "«esto» NO se le mandó" in yo2.memory.compact_history)
    return ok, f"{yo.pedidos} / {yo2.pedidos} · {yo2.memory.compact_history[-200:]!r}"


class _SenalDelPanel:
    def __init__(self):
        self.dichos = []

    def emit(self, quien, texto):
        self.dichos.append((quien, texto))


@caso("Pedido desde el panel: la confirmación llega también al panel, y sin WhatsApp no se pierde")
def _(libreta):
    # Desde el panel (`al_panel`), la confirmación también llega al panel.
    # Desde WhatsApp, el panel no recibe nada; sin WhatsApp vinculado no se pierde.
    _con_daya_y_juandi()
    resultados = []
    for al_panel, con_whatsapp in ((True, True), (True, False), (False, True)):
        gui = _gui_para_bloquear()
        gui.append_chat_signal = _SenalDelPanel()
        if not con_whatsapp:
            gui.whatsapp_state = {}
        agente = AgenteDeContactos(gui=gui)
        agente.recordar_lo_que_mando_el_dueno(_fichero(libreta.carpeta, "plano.jpg"), "imagen")
        _con_modo_completo_y_sin_voz(lambda: asyncio.run(agente.transmitir(
            "Daya", None, "", adjuntos=["la foto"], al_panel=al_panel)))
        resultados.append((len(gui.whatsapp_bridge.a(YO, "send")),
                           [t for _q, t in gui.append_chat_signal.dichos if "plano.jpg" in t],
                           gui.agent.memory.compact_history))
    (wa1, panel1, hist1), (wa2, panel2, hist2), (wa3, panel3, _h3) = resultados
    ok = (wa1 >= 1 and len(panel1) == 1 and "POR SU WHATSAPP Y EL PANEL" in hist1
          and wa2 == 0 and len(panel2) == 1 and "AVISO QUE LE MANDASTE POR EL PANEL" in hist2
          and wa3 >= 1 and not panel3)
    return ok, f"{[(r[0], r[1]) for r in resultados]} · {hist2[-200:]!r}"


@caso("«Envíale esto a los dos y luego llama a Daya»: la llamada espera el envío a Daya, no el último")
def _(libreta):
    # `tras_enviar` espera el envío a ese destinatario, no al último envío del turno.
    from types import SimpleNamespace as NS
    from core.conversational_loop import ConversationalLoop
    esperadas = []

    class _Router:
        async def llamar_por_encargo(self, a_quien, **k):
            esperadas.append(k.get("antes"))
            return True, "La estoy llamando.", ""

    async def _correr():
        a_daya, a_juandi = asyncio.sleep(0), asyncio.sleep(0)
        yo = NS(agent=NS(gui=NS(whatsapp=_Router())), _recado_del_turno="", _programada_del_turno="",
                _es_evento_del_sistema=False, turno_origen=None,
                _envios_del_turno=[("Daya", a_daya), ("Juandi", a_juandi)], _envio_del_turno=a_juandi)
        datos = {"command": "llamar", "a_quien": "Daya", "encargo": "que ya se lo mandé", "tras_enviar": True,
                 "send_whatsapp": {"to": ["Daya", "Juandi"], "adjuntos": ["esto"]}}
        await ConversationalLoop._pedir_la_llamada(yo, datos, "envíale esto a Daya y a Juandi y luego llama a Daya")
        for c in (a_daya, a_juandi):
            c.close()
        return a_daya

    a_daya = asyncio.run(_correr())
    ok = len(esperadas) == 1 and esperadas[0] is a_daya
    return ok, f"esperó={esperadas}"


@caso("Un destinatario declarado con una coma en el nombre vuelve entero, no partido en dos")
def _(libreta):
    # Un destinatario con coma en el nombre vuelve entero, no partido.
    from core import conversational_loop as CL
    uno = _BucleQueReleva(libreta.carpeta)
    _relevar(uno, {"response": "Va.", "send_whatsapp": {"to": "Daya, la de la tienda"}},
             "genera el informe y mándaselo a Daya, la de la tienda")
    dos = _BucleQueReleva(libreta.carpeta)
    _relevar(dos, {"response": "Va.", "send_whatsapp": [{"to": "Daya"}, {"to": "Juandi"}]},
             "genera el informe y mándaselo a Daya y a Juandi")
    declarados = (getattr(uno, "_para_whatsapp_del_turno", ""), getattr(dos, "_para_whatsapp_del_turno", ""))
    partir = getattr(CL, "_los_declarados", None) or (lambda d: [n.strip() for n in str(d).split(", ") if n.strip()])
    ok = (partir(declarados[0]) == ["Daya, la de la tienda"] and partir(declarados[1]) == ["Daya", "Juandi"]
          and not uno.pedidos and not dos.pedidos)
    return ok, f"declarados={declarados} · partidos={[partir(d) for d in declarados]}"


@caso("A otra persona, 'eso' sin nada en su mensaje no es lo último que mandó: solo lo de justo antes, sin texto")
def _(libreta):
    # Comprueba que «eso» sin texto propio solo apunta al envío justo anterior, no a la media hora.
    _con_daya_y_juandi()
    ahora = time.time()
    resultados = []
    for nombre, pie, hace in (("examen.jpg", "¿qué dice este examen?", 1200), ("recibo.jpg", "", 10)):
        gui = _gui_para_bloquear()
        agente = AgenteDeContactos(gui=gui)
        agente.recordar_lo_que_mando_el_dueno(_fichero(libreta.carpeta, nombre), "imagen", pie=pie,
                                              con=pie or "(te mandé una imagen)")
        agente._lo_que_mando_el_dueno[-1]["ts"] = ahora - hace
        _con_modo_completo_y_sin_voz(lambda: asyncio.run(agente.transmitir(
            "Daya", None, "", adjuntos=["eso"],
            momento={"llego": ahora, "mensaje": "mándale eso a Daya", "canal": "whatsapp"})))
        resultados.append(([os.path.basename(o[2]) for o in gui.whatsapp_bridge.a(DAYA, "file")],
                           " ".join(o[2] for o in gui.whatsapp_bridge.a(YO, "send"))))
    (de_antes, al_dueno), (pegada, _al_dueno2) = resultados
    ok = de_antes == [] and "con ese mensaje no me llegó nada" in al_dueno and pegada == ["recibo.jpg"]
    return ok, f"de hace 20 min: {de_antes} · al dueño={al_dueno[-220:]!r} · justo antes: {pegada}"


@caso("Lo que solo dice para quién es un resultado no se cuelga de una tarea cualquiera entre varias")
def _(libreta):
    # Una pieza solo con destinatario va con la tarea si es la única;
    # las que llevan contenido salen con la primera.
    from core.conversational_loop import envios_a_contactos, partir_delegaciones
    hechos = []
    script, resto = partir_delegaciones([
        {"agent": "os_developer", "task": "script de mis gastos"}, {"agent": "fast_search", "task": "precio del dólar"},
        {"response": "Va.", "send_whatsapp": {"to": "Daya"}}], anotar=hechos.append)
    una, resto2 = partir_delegaciones([{"agent": "fast_search", "task": "precio del dólar"},
                                       {"send_whatsapp": {"to": "Daya"}}], anotar=hechos.append)
    con_algo, resto3 = partir_delegaciones([
        {"agent": "os_developer", "task": "script"}, {"agent": "fast_search", "task": "dólar"},
        {"send_whatsapp": {"to": "Juandi", "message": "ya voy"}}], anotar=hechos.append)
    ok = (not envios_a_contactos(script) and not envios_a_contactos(resto) and len(hechos) == 1
          and "«Daya»" in hechos[0] and [e["to"] for e in envios_a_contactos(una)] == ["Daya"] and resto2 == []
          and [e["to"] for e in envios_a_contactos(con_algo)] == ["Juandi"] and not envios_a_contactos(resto3))
    return ok, f"varias={script} / {resto} · hechos={hechos} · una={una} · con algo={con_algo}"


@caso("Las piezas de un mismo turno ven lo que ya salió en las de antes («envíales el PDF y llámalas a las dos»)")
def _(libreta):
    # Comprueba que `tras_enviar` ve los envíos de piezas anteriores del turno.
    from core.conversational_loop import ConversationalLoop
    vistas = []
    cl = object.__new__(ConversationalLoop)
    cl._delegaciones_pendientes = []

    async def run_step(text, recursion_level=0, data_previa=None):
        vistas.append(getattr(cl, "_misma_vuelta", False))
        if data_previa is None:
            cl._delegaciones_pendientes = [{"command": "llamar", "a_quien": "Juandi", "tras_enviar": True}]

    cl.run_step = run_step
    asyncio.run(ConversationalLoop.process_conversational(cl, "envíales el PDF a las dos y llámalas"))
    yo = _BucleQueReleva(libreta.carpeta)
    _relevar(yo, {"send_whatsapp": {"to": ["Daya", "Juandi"], "message": "el PDF"}}, "envíales el PDF")
    yo._misma_vuelta = True
    _relevar(yo, {"command": "llamar", "a_quien": "Juandi"}, "envíales el PDF")
    ok = (vistas == [False, True] and getattr(cl, "_misma_vuelta", False) is False
          and [p for p, _t in getattr(yo, "_envios_del_turno", [])] == ["Daya", "Juandi"])
    return ok, f"vistas={vistas} · envíos del turno={getattr(yo, '_envios_del_turno', None)}"


@caso("A la hora de una programada 'esta foto' es la que guardó ella; al contar un resultado no sale el mensaje solo")
def _(libreta):
    # «Esta foto» en programadas es la guardada, no la última; un resultado no envía solo.
    from types import SimpleNamespace as NS
    _con_daya_y_juandi()
    gui = _gui_para_bloquear()
    agente = AgenteDeContactos(gui=gui)
    agente.recordar_lo_que_mando_el_dueno(_fichero(libreta.carpeta, "wa_imagen_de_ahora.jpg"), "imagen", pie="",
                                          con="(te mandé una imagen)")
    guardada = _fichero(libreta.carpeta, "wa_imagen_programada.jpg")
    _con_modo_completo_y_sin_voz(lambda: asyncio.run(agente.transmitir(
        "Daya", None, "la foto que te manda", adjuntos=["esta foto"], rutas_suyas=[guardada])))
    salieron = [os.path.basename(o[2]) for o in gui.whatsapp_bridge.a(DAYA, "file")]
    pedido = "mañana a las 8 envíale esta foto a Daya"
    yo = _BucleQueReleva(libreta.carpeta, _programada_del_turno="p1",
                         programadas=NS(ficheros_de=lambda pid: [guardada]))
    _relevar(yo, {"send_whatsapp": {"to": "Daya", "message": "la foto", "adjuntos": ["esta foto"]}},
             pedido, peticion_del_dueno=pedido)
    sintesis = "genera una foto de un gato y mándasela a Daya"
    yo2 = _BucleQueReleva(libreta.carpeta)
    _relevar(yo2, {"send_whatsapp": {"to": "Daya", "message": "te mando la foto", "adjuntos": ["esto"]}},
             sintesis, peticion_del_dueno=sintesis)
    ok = (salieron == ["wa_imagen_programada.jpg"]
          and yo.pedidos == [("Daya", "la foto", ["esta foto"], [guardada], None)]
          and yo2.pedidos == [] and [a[0] for a in yo2.avisos] == ["Daya"] and "«esto»" in yo2.avisos[0][2])
    return ok, f"salieron={salieron} · programada={yo.pedidos} · síntesis={yo2.pedidos} avisos={yo2.avisos}"


@caso("Dos envíos a la misma persona en un turno salen en uno: su recado no se pisa")
def _(libreta):
    # Dos envíos a una persona en un turno salen en uno, sin pisar recados.
    from core.conversational_loop import envios_a_contactos
    envios = envios_a_contactos({"send_whatsapp": [
        {"to": ["Daya", "Juandi"], "message": "los archivos", "adjuntos": ["estos"]},
        {"to": "daya", "message": "que mañana la ve"}, {"to": "Daya"}]})
    a_daya = [e for e in envios if str(e.get("to")).lower() == "daya"]
    ok = (len(envios) == 3 and len(a_daya) == 2 and a_daya[0].get("message") == "los archivos; que mañana la ve"
          and a_daya[0].get("adjuntos") == ["estos"] and a_daya[1] == {"to": "Daya"})
    return ok, f"envíos={envios}"


@caso("El aviso de lo que no salió hacia un contacto llega también al panel si lo pidió desde ahí")
def _(libreta):
    # Un envío no hecho avisa también al panel si se pidió desde allí.
    pedido = "genera una imagen de Goku"
    datos = {"send_whatsapp": {"to": "Juandi", "message": "la imagen de Goku", "adjuntos": ["C:/w/goku.png"]}}
    yo = _BucleQueReleva(libreta.carpeta, turno_origen={"channel": "gui"})
    _relevar(yo, dict(datos), pedido, peticion_del_dueno=pedido)
    yo2 = _BucleQueReleva(libreta.carpeta, turno_origen={"channel": "whatsapp", "chat_id": YO})
    _relevar(yo2, dict(datos), pedido, peticion_del_dueno=pedido)
    ok = ([(a[0], a[1]) for a in yo.avisos] == [("Juandi", True)]
          and [(a[0], a[1]) for a in yo2.avisos] == [("Juandi", False)] and not yo.pedidos)
    return ok, f"del panel={[(a[0], a[1]) for a in yo.avisos]} · de WhatsApp={[(a[0], a[1]) for a in yo2.avisos]}"


@caso("Una lista de nombres fuera de su turno: un solo aviso, y como mucho el tope de personas")
def _(libreta):
    # Una lista fuera de turno da un solo aviso, y como mucho el tope de personas.
    from core import conversational_loop as CL
    nombres = [f"Persona {i}" for i in range(15)]
    datos = {"send_whatsapp": {"to": nombres, "message": "mira esto"}}
    yo = _BucleQueReleva(libreta.carpeta)
    _relevar(yo, dict(datos), "[EVENTO DEL SISTEMA: PARTE DE UNA BÚSQUEDA]\nescríbeles a todos", peticion_del_dueno="")
    pedido = "cuando termines mándaselo a " + ", ".join(nombres)
    yo2 = _BucleQueReleva(libreta.carpeta)
    _relevar(yo2, dict(datos), pedido, peticion_del_dueno=pedido)
    tope = getattr(CL, "_TOPE_DE_PERSONAS_POR_TURNO", None)
    ok = (len(yo.avisos) == 1 and not yo.pedidos and tope is not None and len(yo2.pedidos) == tope
          and len(yo2.avisos) == 1 and f"como mucho {tope} personas" in yo2.memory.compact_history)
    return ok, f"avisos del evento={len(yo.avisos)} · salieron={len(yo2.pedidos)} · avisos={len(yo2.avisos)}"


@caso("La etiqueta de voz de una pieza que no habla no hace sonar la respuesta de otra")
def _(libreta):
    # Una pieza muda con etiqueta de voz no hace hablar a las demás.
    from core.conversational_loop import _etiqueta_de, _juntar_piezas
    muda = _juntar_piezas([{"send_whatsapp": {"to": "Daya", "message": "x"}, "etiqueta": "voz"},
                           {"response": "Listo, ya se lo mandé."}])
    hablada = _juntar_piezas([{"response": "Uno.", "etiqueta": "voz"}, {"response": "Dos.", "etiqueta": "voz"},
                              {"send_whatsapp": {"to": "Juandi", "message": "y"}, "etiqueta": "whatsapp"}])
    mezcla = _juntar_piezas([{"response": "Uno.", "etiqueta": "voz"}, {"response": "Dos."}])
    ok = _etiqueta_de(muda) is None and _etiqueta_de(hablada) is True and _etiqueta_de(mezcla) is None
    return ok, f"muda={muda} · hablada={hablada} · mezcla={mezcla}"


def main() -> int:
    print("Banco de pruebas: cómo conversa Atlas\n" + "=" * 38)
    fallos = 0
    # Apaga jev en todo el banco y lo restaura al salir: no consulta `search_cortex` ni sale a la
    # red. Los casos pasan un doble por `api`.
    import core.api_client as _api_client
    rol_real = _api_client.rol_decide_tipado
    _api_client.rol_decide_tipado = lambda _rol: False
    try:
        with _LibretaDePrueba() as libreta:
            for titulo, prueba in _CASOS:
                libreta.limpiar()
                try:
                    resultado = prueba(libreta)
                    ok, detalle = resultado if isinstance(resultado, tuple) else (resultado, "")
                except Exception as e:
                    ok, detalle = False, f"{type(e).__name__}: {e}"
                print(f"  [{'OK ' if ok else 'MAL'}] {titulo}")
                if not ok:
                    print(f"        -> {detalle}")
                    fallos += 1
    finally:
        _api_client.rol_decide_tipado = rol_real
    print(f"\n{len(_CASOS) - fallos}/{len(_CASOS)} casos bien.")
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
