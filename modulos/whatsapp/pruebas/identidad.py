# -*- coding: utf-8 -*-
"""Banco de pruebas de la identidad de los chats de WhatsApp.

El número sale de `pnJid`, `sender_pn` o los participantes de los grupos, en ese orden.
"""
import json
import os
import shutil
import sys
import tempfile
import time

if __name__ == "__main__" and __package__ is None:      # ejecutable a pelo
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))

from modulos.whatsapp import almacen, rutas


# Andamio: libreta de prueba.

class _LibretaDePrueba:
    """Redirige la libreta a una carpeta temporal.

    Vaciar los cachés de `almacen` entre casos: si no, una prueba hereda el estado de la
    anterior.
    """

    def __enter__(self):
        self.carpeta = tempfile.mkdtemp(prefix="atlas_wa_identidad_")
        self._almacen_real, self._mensajes_real = rutas.almacen_dir, rutas.mensajes_dir
        mensajes = os.path.join(self.carpeta, "chats")
        os.makedirs(mensajes, exist_ok=True)
        rutas.almacen_dir = lambda: self.carpeta
        rutas.mensajes_dir = lambda: mensajes
        self.limpiar()
        return self

    def limpiar(self):
        # La libreta escribe en diferido: bajarla a disco antes de borrar. Si no, un `.tmp` abierto
        # en Windows deja ficheros que reaparecen.
        almacen.bajar_a_disco()
        almacen._contactos_cache = None
        almacen._chats_cache = None
        almacen._historiales_cache.clear()
        for archivo in os.listdir(self.carpeta):
            ruta = os.path.join(self.carpeta, archivo)
            if os.path.isfile(ruta):
                os.remove(ruta)
        carpeta_chats = rutas.mensajes_dir()
        for archivo in os.listdir(carpeta_chats):
            os.remove(os.path.join(carpeta_chats, archivo))

    def archivos(self):
        # Listar la carpeta exige bajar antes lo pendiente a disco (`almacen.bajar_a_disco`);
        # si no, se lee un estado anterior.
        almacen.bajar_a_disco()
        return sorted(os.listdir(rutas.mensajes_dir()))

    def __exit__(self, *_):
        rutas.almacen_dir, rutas.mensajes_dir = self._almacen_real, self._mensajes_real
        almacen._contactos_cache = None
        almacen._chats_cache = None
        almacen._historiales_cache.clear()
        shutil.rmtree(self.carpeta, ignore_errors=True)


# Eventos tal como los manda el puente.

def _llega_un_chat(chat_id, nombre=None, telefono=None, lid=None):
    """Lo que hace `router._ev_chats` con un chat del historial."""
    if nombre:
        almacen.registrar_contacto(chat_id, nombre)
    if telefono:
        almacen.emparejar_identidades([{
            "jid": telefono,
            "lid": lid or (chat_id if chat_id.endswith("@lid") else ""),
            "nombre": nombre or "",
        }])


def _llega_un_mensaje(chat_id, texto, sender_name=None, sender_phone=None):
    """Lo que hace `router._aprender_quien_escribio` y luego la anotación."""
    if sender_phone and chat_id.endswith("@lid"):
        almacen.emparejar_identidades([
            {"jid": sender_phone, "lid": chat_id, "nombre": (sender_name or "").strip()}
        ])
    if almacen.anotar_pushname(chat_id, (sender_name or "").strip()):
        almacen.migrar_nombres_de_historiales()
    almacen.anotar_mensaje(chat_id, almacen.AUTOR_CONTACTO, texto,
                           message_id=f"ID{int(time.time() * 1000) % 10 ** 8}",
                           ts=time.time())


# Casos de prueba.

_CASOS = []


def caso(titulo):
    def envoltura(f):
        _CASOS.append((titulo, f))
        return f
    return envoltura


@caso("Chat por LID con el teléfono del historial (lo que llega al vincular el QR)")
def _(libreta):
    chat = "274534393462999@lid"
    _llega_un_chat(chat, telefono="573001234567@s.whatsapp.net")
    _llega_un_mensaje(chat, "hola")
    return "+573001234567.json" in libreta.archivos(), libreta.archivos()


@caso("Chat por LID con el nombre que la persona se puso (pushName del mensaje)")
def _(libreta):
    chat = "14027983966214@lid"
    _llega_un_mensaje(chat, "No me deja", sender_name="Kevin Restrepo")
    return "Kevin Restrepo.json" in libreta.archivos(), libreta.archivos()


@caso("El teléfono viaja en el sobre del mensaje (sender_pn), sin historial")
def _(libreta):
    chat = "100837342843064@lid"
    _llega_un_mensaje(chat, "buenas", sender_phone="573118889900@s.whatsapp.net")
    return "+573118889900.json" in libreta.archivos(), libreta.archivos()


@caso("El nombre de la agenda le gana al que la persona se puso")
def _(libreta):
    chat = "153983184277751@lid"
    _llega_un_mensaje(chat, "hola", sender_name="ᴱˡ ᴶᵉᶠᵉ 😎")
    almacen.guardar_agenda([{"jid": "573000007004@s.whatsapp.net", "lid": chat,
                             "nombre": "Mauricio"}])
    almacen.migrar_nombres_de_historiales()
    return "Mauricio.json" in libreta.archivos(), libreta.archivos()


@caso("Un nombre le gana al número: el número solo entra si no hay nombre")
def _(libreta):
    chat = "185839090958492@lid"
    _llega_un_chat(chat, nombre="Jaqueline Manjarres González",
                   telefono="573145556677@s.whatsapp.net")
    _llega_un_mensaje(chat, "listo")
    return "Jaqueline Manjarres González.json" in libreta.archivos(), libreta.archivos()


@caso("Sin nombre y sin teléfono queda 'Contacto (...)' -- y eso está bien")
def _(libreta):
    # Sin nombre ni teléfono, el chat queda como `Contacto (id)` hasta que llegue uno de los dos.
    chat = "231336216391865@lid"
    _llega_un_mensaje(chat, "?")
    return "Contacto (231336216391865).json" in libreta.archivos(), libreta.archivos()


@caso("Un chat que ya existía se RENOMBRA cuando se aprende quién es")
def _(libreta):
    chat = "62955764858923@lid"
    _llega_un_mensaje(chat, "hola")
    antes = libreta.archivos()
    _llega_un_mensaje(chat, "soy yo", sender_phone="573209998877@s.whatsapp.net")
    despues = libreta.archivos()
    ok = (antes == ["Contacto (62955764858923).json"]
          and despues == ["+573209998877.json"])
    # Renombrar conserva el historial de mensajes.
    ok = ok and len(almacen.historial(chat)) == 2
    return ok, f"antes={antes} despues={despues} mensajes={len(almacen.historial(chat))}"


@caso("Un chat por teléfono normal sigue saliendo con su número")
def _(libreta):
    chat = "13135550002@s.whatsapp.net"
    _llega_un_mensaje(chat, "hola")
    return "+13135550002.json" in libreta.archivos(), libreta.archivos()


@caso("Los pares de los grupos entran sin nombre y sin marcarse como agenda")
def _(libreta):
    # Los pares de grupo no van a la agenda: marcados, el pushName no corregiría su nombre.
    chat = "103641922973777@lid"
    almacen.emparejar_identidades([{"jid": "573000007002@s.whatsapp.net", "lid": chat}])
    _llega_un_mensaje(chat, "buenas", sender_name="Carabalí Calzado")
    entrada = almacen.contactos().get(chat) or {}
    ok = (not entrada.get("de_la_agenda")
          and entrada.get("jid") == "573000007002@s.whatsapp.net"
          and "Carabalí Calzado.json" in libreta.archivos())
    return ok, f"{entrada} {libreta.archivos()}"


@caso("El historial trae el nombre pegado a los mensajes viejos")
def _(libreta):
    # `Conversation.name` solo llega para agendados; el `pushName` cubre a quien no lo está.
    from modulos.whatsapp.router import RouterDeWhatsApp

    class _Armazon:
        _sync_termino_en = 0.0
        _identidades_del_historial = 0
        # Usa el método real de `RouterDeWhatsApp`, no una copia: si deja de aprender,
        # la prueba falla.
        _aprender_del_historial = RouterDeWhatsApp._aprender_del_historial

        class agente:
            @staticmethod
            def anotar_actividad_de_sincronizacion():
                pass

        def _sumar_al_progreso(self, cuantas):
            return False

    armazon = _Armazon()
    chat = "1130281091199@lid"
    RouterDeWhatsApp._ev_chat_history(armazon, {
        "chat": chat, "nombre": "Tía Lucila", "telefono": "",
        "messages": [{"from_me": False, "text": "buenas", "message_id": "A1",
                      "timestamp": time.time()}],
    })
    ok = ("Tía Lucila.json" in libreta.archivos()
          and armazon._identidades_del_historial == 1)
    return ok, f"{libreta.archivos()} aprendidas={armazon._identidades_del_historial}"


@caso("Renombrar UN chat no toca los demás archivos")
def _(libreta):
    # `migrar_nombres_de_historiales` recorre toda la carpeta; para un solo mensaje es
    # un coste inútil.
    _llega_un_mensaje("100837342843064@lid", "hola")
    _llega_un_mensaje("101172551667900@lid", "hey")
    antes = libreta.archivos()
    almacen.emparejar_identidades(
        [{"jid": "573001234567@s.whatsapp.net", "lid": "100837342843064@lid"}],
        renombrar=False)
    sin_renombrar = libreta.archivos()
    almacen.renombrar_historial("100837342843064@lid")
    despues = libreta.archivos()
    ok = (antes == sin_renombrar
          and "+573001234567.json" in despues
          and "Contacto (101172551667900).json" in despues
          and len(despues) == 2
          and len(almacen.historial("100837342843064@lid")) == 1)
    return ok, f"antes={antes} despues={despues}"


@caso("Se sabe exactamente a cuántos les falta identidad, y quiénes son")
def _(libreta):
    _llega_un_mensaje("100837342843064@lid", "hola")                     # anónimo
    _llega_un_mensaje("101172551667900@lid", "hey", sender_name="Ana")
    _llega_un_mensaje("13135550002@s.whatsapp.net", "hi")
    sueltos = almacen.chats_sin_identificar()
    return sueltos == ["100837342843064@lid"], f"{sueltos} / {libreta.archivos()}"


@caso("El router de verdad hace lo mismo que simulan los casos de arriba")
def _(libreta):
    # Los casos de arriba no detectarían un router desconectado del almacén. Aquí se usan los
    # métodos reales sobre un armazón mínimo.
    from modulos.whatsapp.router import RouterDeWhatsApp

    class _Armazon:
        _pedidos = []

        class agente:
            @staticmethod
            def anotar_actividad_de_sincronizacion():
                pass

        def _sumar_al_progreso(self, cuantas):
            return False

        def _pedir_historial(self, chat_id):
            self._pedidos.append(chat_id)

    armazon = _Armazon()
    chat_del_qr = "205725158662376@lid"
    chat_del_mensaje = "180724254654545@lid"

    RouterDeWhatsApp._ev_chats(armazon, {"chats": [{
        "id": chat_del_qr, "telefono": "573007776655@s.whatsapp.net",
        "timestamp": time.time(), "sin_leer": 0,
    }]})
    RouterDeWhatsApp._aprender_quien_escribio(armazon, {
        "chat": chat_del_mensaje, "text": "hola",
        "sender_name": "Andrea", "sender_phone": "573001112233@s.whatsapp.net",
    })
    # Un mensaje propio (`from_me`) no puede poner su nombre al chat.
    RouterDeWhatsApp._aprender_quien_escribio(armazon, {
        "chat": "116402354679850@lid", "text": "voy", "from_me": True,
        "sender_name": "Sharith", "sender_phone": "573000009999@s.whatsapp.net",
    })

    del_qr = almacen.contactos().get(chat_del_qr) or {}
    del_mensaje = almacen.contactos().get(chat_del_mensaje) or {}
    ok = (del_qr.get("jid") == "573007776655@s.whatsapp.net"
          and del_mensaje.get("jid") == "573001112233@s.whatsapp.net"
          and del_mensaje.get("pushname") == "Andrea"
          and not almacen.contactos().get("116402354679850@lid"))
    return ok, f"qr={del_qr} mensaje={del_mensaje} propio={almacen.contactos().get('116402354679850@lid')}"


# El bloqueo es de la persona, no de uno de sus identificadores: vive en `contactos.json`, y el LID
# y el teléfono lo comparten.

@caso("Bloqueado por su LID, sigue bloqueado cuando escribe por su teléfono")
def _(libreta):
    # Comprueba que `almacen._claves_de_la_persona` devuelve solo la clave pedida.
    lid, jid = "666666666666666@lid", "573001118888@s.whatsapp.net"
    almacen.emparejar_identidades([{"jid": jid, "lid": lid, "nombre": "Acosador"}])
    almacen.marcar_bloqueado(lid, True, por="atlas")
    almacen.bajar_a_disco()
    almacen.recargar()                                  # como si Atlas reiniciara
    # El bloqueo por LID sigue valiendo cuando después aparece el número.
    otro_lid, otro_jid = "777777777777777@lid", "573001119999@s.whatsapp.net"
    almacen.marcar_bloqueado(otro_lid, True, por="usuario")
    almacen.emparejar_identidades([{"jid": otro_jid, "lid": otro_lid}], renombrar=False)
    ok = (almacen.esta_bloqueado(jid) and almacen.esta_bloqueado(lid)
          and almacen.esta_bloqueado("573001118888:12@s.whatsapp.net")   # otro dispositivo
          and almacen.esta_bloqueado(otro_jid)
          and not almacen.esta_bloqueado("573001110000@s.whatsapp.net"))
    return ok, (f"jid={almacen.esta_bloqueado(jid)} lid={almacen.esta_bloqueado(lid)} "
                f"par tardío={almacen.esta_bloqueado(otro_jid)}")


@caso("La lista de WhatsApp manda: quien no viene en la lista entera, desbloqueado")
def _(libreta):
    # El teléfono manda: una lista completa desbloquea a quien no aparece, pero sin `bloqueados` se
    # ignora.
    from modulos.whatsapp.router import RouterDeWhatsApp
    lid, jid = "888888888888888@lid", "573001112222@s.whatsapp.net"
    viejo = "573001113333@s.whatsapp.net"
    almacen.marcar_bloqueado(viejo, True, por="atlas")
    RouterDeWhatsApp._ev_blocklist(object(), {"type": "blocklist", "completa": True,
                                              "bloqueados": [{"jid": lid, "alt": jid}]})
    tras_la_lista = (almacen.esta_bloqueado(lid), almacen.esta_bloqueado(jid),
                     almacen.esta_bloqueado(viejo))
    RouterDeWhatsApp._ev_blocklist(object(), {"type": "blocklist", "completa": True})
    tras_la_rota = almacen.esta_bloqueado(lid)
    RouterDeWhatsApp._ev_blocklist(object(), {"type": "blocklist", "completa": False, "cambios": [
        {"jid": jid, "alt": "", "action": "unblock"}]})
    tras_el_cambio = (almacen.esta_bloqueado(lid), almacen.esta_bloqueado(jid))
    ok = (tras_la_lista == (True, True, False) and tras_la_rota
          and tras_el_cambio == (False, False))
    return ok, (f"lista entera (lid, jid, viejo)={tras_la_lista} · tras una lista sin "
                f"lista={tras_la_rota} · tras desbloquear por su número={tras_el_cambio}")


@caso("Bloqueado desde el teléfono: sale de lo que Atlas tenía en marcha con esa persona")
def _(libreta):
    # Un bloqueo desde el teléfono cancela lo pendiente con esa persona. Llega desde el hilo del
    # motor: pasa por el bucle del agente.
    from modulos.whatsapp.agente import AgenteDeContactos
    from modulos.whatsapp.router import RouterDeWhatsApp

    class _BucleAquiMismo:
        def __init__(self):
            self.llamadas = 0

        def call_soon_threadsafe(self, fn, *args):
            self.llamadas += 1
            fn(*args)

    class _Gui:
        agent_loop = _BucleAquiMismo()

    class _Armazon:
        gui = _Gui()
        agente = AgenteDeContactos(gui=None)

    armazon = _Armazon()
    lid, jid = "888888888888801@lid", "573001118801@s.whatsapp.net"
    otro, sigue = "573001118802@s.whatsapp.net", "573001118803@s.whatsapp.net"
    for chat, nombre in ((jid, "Acosador"), (otro, "Otro"), (sigue, "Gabriel")):
        armazon.agente._pendientes[chat] = {"nombre": nombre, "nota": "x", "ts": 0}
    RouterDeWhatsApp._ev_blocklist(armazon, {"type": "blocklist", "completa": True,
                                             "bloqueados": [{"jid": lid, "alt": jid}]})
    RouterDeWhatsApp._ev_blocklist(armazon, {"type": "blocklist", "completa": False, "cambios": [
        {"jid": otro, "alt": "", "action": "block"},
        {"jid": sigue, "alt": "", "action": "unblock"}]})
    quedan = sorted(armazon.agente._pendientes)
    return (quedan == [sigue] and armazon.gui.agent_loop.llamadas >= 2,
            f"quedan en espera: {quedan} · por el bucle: {armazon.gui.agent_loop.llamadas}")


# Casos sobre el campo `chat` de la cabecera del historial, no sobre el nombre del
# archivo.

def _historial_a_mano(archivo, chat, nombre, mensajes):
    """Escribe un historial en la carpeta sin pasar por el almacén.

    Sirve para reproducir archivos rotos: las funciones normales ya no pueden crearlos.
    """
    with open(os.path.join(rutas.mensajes_dir(), archivo), "w", encoding="utf-8") as f:
        json.dump({"chat": chat, "nombre": nombre, "tu": "Sharith",
                   "mensajes": mensajes}, f, ensure_ascii=False, indent=2)
    almacen.recargar()
    almacen._historiales_cache.clear()


def _cabecera(archivo):
    almacen.bajar_a_disco()
    with open(os.path.join(rutas.mensajes_dir(), archivo), encoding="utf-8") as f:
        return json.load(f)


@caso("Dos personas que se llaman igual NO comparten el archivo de la otra")
def _(libreta):
    # Dos contactos con el mismo nombre no comparten archivo: el nombre no es la clave
    # de la ruta.
    a, b = "111111111111111@lid", "222222222222222@lid"
    almacen.registrar_contacto(a, "Jessica")
    almacen.registrar_contacto(b, "Jessica")
    almacen.anotar_mensaje(a, almacen.AUTOR_CONTACTO, "soy la primera", ts=1000.0, message_id="J1")
    almacen.anotar_mensaje(b, almacen.AUTOR_CONTACTO, "soy la segunda", ts=2000.0, message_id="J2")
    almacen.recargar()                                  # como si Atlas reiniciara
    almacen._historiales_cache.clear()
    de_a = [m.get("texto") for m in almacen.historial(a)]
    de_b = [m.get("texto") for m in almacen.historial(b)]
    ok = (de_a == ["soy la primera"] and de_b == ["soy la segunda"]
          and len(libreta.archivos()) == 2)
    return ok, f"A={de_a} B={de_b} {libreta.archivos()}"


@caso("Una misma persona por sus DOS identificadores NO se parte en dos archivos")
def _(libreta):
    # Una persona con LID y número usa un solo archivo: se compara la identidad, no el texto.
    lid, jid = "555555555555555@lid", "573001119999@s.whatsapp.net"
    almacen.emparejar_identidades([{"jid": jid, "lid": lid, "nombre": "Kenia"}])
    almacen.anotar_mensaje(lid, almacen.AUTOR_CONTACTO, "voy saliendo", ts=1000.0, message_id="K1")
    almacen.anotar_mensaje(jid, almacen.AUTOR_CONTACTO, "ya llegué", ts=2000.0, message_id="K2")
    almacen.recargar()                                  # como si Atlas reiniciara
    almacen._historiales_cache.clear()
    por_lid = [m.get("texto") for m in almacen.historial(lid)]
    por_jid = [m.get("texto") for m in almacen.historial(jid)]
    ok = (libreta.archivos() == ["Kenia.json"]
          and por_lid == ["voy saliendo", "ya llegué"] == por_jid)
    return ok, f"lid={por_lid} jid={por_jid} {libreta.archivos()}"


@caso("Repasar los nombres guardados no puede borrar el identificador del chat")
def _(libreta):
    # `revisar_nombres_guardados` busca por el identificador del chat, no por el nombre del
    # archivo. No deja el campo `chat` con el nombre.
    chat = "333333333333333@lid"
    almacen.registrar_contacto(chat, "Jessica")
    almacen.anotar_mensaje(chat, almacen.AUTOR_CONTACTO, "hola", ts=1000.0, message_id="J1")
    almacen.revisar_nombres_guardados()
    datos = _cabecera("Jessica.json")
    ok = (datos["chat"] == chat and datos["nombre"] == "Jessica"
          and [m.get("de") for m in datos["mensajes"]] == ["Jessica"]
          and [k for k in almacen.chats() if "@" not in k] == [])
    return ok, (f"chat={datos['chat']} nombre={datos['nombre']} "
                f"de={[m.get('de') for m in datos['mensajes']]} indice={sorted(almacen.chats())}")


@caso("Un historial de dueño desconocido no se renombra a 'este contacto.json'")
def _(libreta):
    # `como_llamar_al_chat` devuelve "este contacto" si no sabe quién es. Ese valor no
    # sirve como nombre de archivo: el historial no se renombra.
    _historial_a_mano("Abanico.json", "Abanico", "Abanico",
                      [{"de": "Abanico", "texto": "hola", "ts": 1000.0, "message_id": "A1"}])
    migrados = almacen.migrar_nombres_de_historiales()
    ok = (migrados == 0
          and libreta.archivos() == ["Abanico.json"]
          and [m.get("texto") for m in almacen.historial("Abanico")] == ["hola"]
          and "Abanico" not in almacen.chats())
    return ok, f"migrados={migrados} {libreta.archivos()} indice={sorted(almacen.chats())}"


@caso("La reparación devuelve el identificador perdido, y no inventa el que no sabe")
def _(libreta):
    # Reparación de historiales ya rotos. Si el nombre empata en la libreta, desempata
    # el índice, que solo conoce el LID.
    almacen.guardar_agenda([{"jid": "573001110001@s.whatsapp.net",
                             "lid": "111111111111111@lid", "nombre": "Jessica"},
                            {"jid": "573001110002@s.whatsapp.net",
                             "lid": "222222222222222@lid", "nombre": "Abanico"}])
    almacen.chats().update({
        "111111111111111@lid": {"id": "111111111111111@lid", "ultimo_texto": "ya llego",
                                "ultimo_ts": 2000.0, "ultimo_message_id": "J2"},
        "222222222222222@lid": {"id": "222222222222222@lid", "ultimo_texto": "hola",
                                "ultimo_ts": 1000.0, "ultimo_message_id": "A1"},
        "Jessica": {"id": "Jessica", "ultimo_ts": 2000.0},          # la entrada fantasma
    })
    almacen._guardar_chats(forzar=True)
    _historial_a_mano("Jessica.json", "Jessica", "este contacto",
                      [{"de": "este contacto", "texto": "ya llego", "ts": 2000.0, "message_id": "J2"}])
    # El nombre real solo está en la cabecera del historial.
    _historial_a_mano("este contacto.json", "Abanico", "este contacto",
                      [{"de": "este contacto", "texto": "hola", "ts": 1000.0, "message_id": "A1"}])
    # Un historial sin ningún dato del dueño se deja tal cual: no se inventa el nombre.
    _historial_a_mano("Fantasma.json", "Fantasma", "este contacto",
                      [{"de": "este contacto", "texto": "eh", "ts": 300.0, "message_id": "F1"}])

    reparados = almacen.reparar_historiales_sin_identificador()
    jessica, abanico, fantasma = (_cabecera("Jessica.json"), _cabecera("Abanico.json"),
                                  _cabecera("Fantasma.json"))
    ok = (reparados == 2
          and jessica["chat"] == "111111111111111@lid" and jessica["nombre"] == "Jessica"
          and [m.get("de") for m in jessica["mensajes"]] == ["Jessica"]
          and abanico["chat"] == "222222222222222@lid" and abanico["nombre"] == "Abanico"
          and "este contacto.json" not in libreta.archivos()
          and fantasma["chat"] == "Fantasma"                   # intacto: no se adivina
          and [k for k in almacen.chats() if "@" not in k] == []
          # Una segunda reparación no toca nada.
          and almacen.reparar_historiales_sin_identificador() == 0)
    return ok, (f"reparados={reparados} {libreta.archivos()} "
                f"jessica={jessica['chat']} abanico={abanico['chat']} fantasma={fantasma['chat']}")


@caso("La reparación funde los dos archivos de un mismo chat sin perder ni repetir")
def _(libreta):
    # Un chat puede tener dos archivos (el roto y uno nuevo). Se funden: es la única
    # forma de no perder mensajes.
    chat = "444444444444444@lid"
    almacen.registrar_contacto(chat, "Marvin")
    _historial_a_mano(f"Marvin - {chat}.json", "Marvin", "este contacto", [
        {"de": "este contacto", "texto": "el viejo", "ts": 1000.0, "message_id": "M1"},
        {"de": "este contacto", "texto": "el de en medio", "ts": 2000.0, "message_id": "M2"},
    ])
    _historial_a_mano("Marvin.json", chat, "Marvin", [
        {"de": "Marvin", "texto": "el de en medio", "ts": 2000.0, "message_id": "M2"},
        {"de": "Marvin", "texto": "el nuevo", "ts": 3000.0, "message_id": "M3"},
    ])
    almacen.reparar_historiales_sin_identificador()
    textos = [m.get("texto") for m in almacen.historial(chat)]
    ok = (libreta.archivos() == ["Marvin.json"]
          and textos == ["el viejo", "el de en medio", "el nuevo"])
    return ok, f"{libreta.archivos()} {textos}"


def _radiografia_de_la_libreta_real():
    """Cuántos chats reales pueden decir quiénes son, hoy, sin tocar nada."""
    carpeta = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "datos", "almacen")
    archivo_chats = os.path.join(carpeta, "chats.json")
    archivo_contactos = os.path.join(carpeta, "contactos.json")
    if not (os.path.isfile(archivo_chats) and os.path.isfile(archivo_contactos)):
        print("\n(no hay libreta real en esta máquina: nada que radiografiar)")
        return
    with open(archivo_chats, encoding="utf-8") as f:
        chats = json.load(f)
    with open(archivo_contactos, encoding="utf-8") as f:
        contactos = json.load(f)

    def _reparto(ids):
        con_nombre = con_numero = anonimos = 0
        for chat_id in ids:
            entrada = contactos.get(chat_id) or {}
            nombre = (entrada.get("nombre") or "").strip()
            if nombre and nombre != "un contacto":
                con_nombre += 1
            elif chat_id.endswith("@s.whatsapp.net") or (entrada.get("jid") or "").endswith("@s.whatsapp.net"):
                con_numero += 1
            else:
                anonimos += 1
        return con_nombre, con_numero, anonimos

    def _imprimir(titulo, ids):
        con_nombre, con_numero, anonimos = _reparto(ids)
        total = len(ids) or 1
        print(f"\n── {titulo} ({len(ids)}) ──")
        print(f"  con nombre  : {con_nombre:5d}  ({100 * con_nombre // total}%)")
        print(f"  con número  : {con_numero:5d}  ({100 * con_numero // total}%)")
        print(f"  sin ninguno : {anonimos:5d}  ({100 * anonimos // total}%)"
              "   <- salen como 'Contacto (...)'")
        return anonimos

    # Cuenta solo los chats que tienen archivo en la carpeta: el índice conoce más
    # conversaciones que las guardadas.
    carpeta_chats = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "datos", "almacen", "chats")
    con_archivo = []
    for archivo in sorted(os.listdir(carpeta_chats)) if os.path.isdir(carpeta_chats) else []:
        if not archivo.endswith(".json"):
            continue
        try:
            with open(os.path.join(carpeta_chats, archivo), encoding="utf-8") as f:
                con_archivo.append(json.load(f).get("chat") or "")
        except Exception:
            pass

    anonimos = _imprimir("Conversaciones guardadas (los archivos de la carpeta)", con_archivo)
    _imprimir("El índice entero", list(chats))
    if anonimos:
        print("\n  De esos, WhatsApp todavía no ha soltado ni nombre ni número.")
        print("  Lo hará en cuanto: escriban (el sobre del mensaje trae las dos")
        print("  cosas), compartan un grupo, o se vuelva a vincular el QR -- el")
        print("  historial del emparejamiento trae el teléfono de cada chat.")


@caso("La misma persona bajo su LID sin teléfono sigue siendo UNA: 'J-Daniel' sale único")
def _(libreta):
    # Número y LID de una persona cuentan como uno, aunque el `jid` del LID sea ese mismo LID.
    # Sin `pares`, `agenda._identidad` los separa.
    import asyncio
    from modulos.whatsapp import agenda
    tabla = almacen.contactos()
    tabla["573000007001@s.whatsapp.net"] = {
        "nombre": "J-Daniel", "jid": "573000007001@s.whatsapp.net",
        "lid": "178353181053054@lid", "de_la_agenda": True}
    tabla["178353181053054@lid"] = {
        "nombre": "J-Daniel", "pushname": "J-Daniel", "jid": "178353181053054@lid",
        "lid": "178353181053054@lid", "de_la_agenda": True}
    tabla["573000007003@s.whatsapp.net"] = {
        "nombre": "Daniel", "jid": "573000007003@s.whatsapp.net", "de_la_agenda": True}
    exacto = agenda.buscar("J-Daniel")
    sin_guion = asyncio.run(agenda.resolver("j Daniel"))
    ok = (len(exacto) == 1 and exacto[0][0] == "178353181053054@lid"
          and sin_guion.get("estado") == "uno" and sin_guion.get("chat") == "178353181053054@lid")
    return ok, f"buscar={exacto} · resolver('j Daniel')={sin_guion}"


def main() -> int:
    print("Banco de pruebas: el nombre de cada chat\n" + "=" * 42)
    fallos = 0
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
                fallos += 1
                print(f"        -> {detalle}")

    print(f"\n{len(_CASOS) - fallos}/{len(_CASOS)} casos bien.")
    _radiografia_de_la_libreta_real()
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
