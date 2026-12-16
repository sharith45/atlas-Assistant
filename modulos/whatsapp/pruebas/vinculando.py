# -*- coding: utf-8 -*-
"""Banco de la vinculación de WhatsApp: comprueba que la pestaña muestra el estado real."""
from __future__ import annotations

import ast
import asyncio
import contextlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from modulos.whatsapp import (agente as _agente, almacen,   # noqa: E402
                              router as _router, rutas)
from modulos.whatsapp.router import RouterDeWhatsApp   # noqa: E402

bien = 0
mal = 0


def comprobar(nombre: str, condicion: bool, detalle: str = "") -> None:
    global bien, mal
    if condicion:
        bien += 1
        print(f"  [OK ] {nombre}" + (f" -> {detalle}" if detalle else ""))
    else:
        mal += 1
        print(f"  [MAL] {nombre}")
        if detalle:
            print(f"        -> {detalle}")


class _Estado:
    """Lo justo del estado real: guardar y devolver."""

    def __init__(self, **arranque):
        self.datos = dict(arranque)

    def update(self, **kw):
        self.datos.update(kw)

    def get(self, clave, defecto=None):
        return self.datos.get(clave, defecto)


class _Armazon:
    """Router sin GUI ni motor: llama a los métodos reales, sin copiarlos."""

    def __init__(self):
        self.estado = _Estado(status="connecting", sync_estado=None)
        self.orden = []
        # Valores residuales de una sesión anterior: la barra no debe arrancar de ellos.
        self._sync_unidades = 4321
        self._pct_al_organizar = 90
        self._pct_crudo_inicial = 80.0
        self._sync_termino_en = 1.0
        self._anuncio_conectado_mostrado = True
        # El armazón debe tener `puente`: `_ev_status` comprueba si falta para rehacerlo (ver
        # `_la_sesion_se_cierra_y_vuelve`).
        self.puente = object()
        self.motor_llamadas = None

    class gui:
        @staticmethod
        def mostrar_en_terminal(_):
            pass

    def _precalentar_las_llamadas(self):
        self.orden.append("precalentar")

    def _avisar_modo_al_motor(self, _personal):
        # `_ev_status` llama a `_avisar_modo_al_motor` en cada `connected`; el armazón debe
        # tenerlo.
        self.orden.append("modo")

    def _retomar_pendientes(self):
        # Al ejecutarse, el estado ya debe estar puesto: así la barra sale en el acto.
        self.orden.append(("retomar", self.estado.get("sync_estado")))


def _conectar():
    armazon = _Armazon()
    RouterDeWhatsApp._ev_status(armazon, {
        "state": "connected", "phone": "573000009999",
        "nombre": ".", "self_chat": "104166563262675@lid",
        "own_jid": "573000009999@s.whatsapp.net",
        "own_lid": "104166563262675@lid",
    })
    return armazon


# Final de la carga con un router real, con los eventos del motor de Go.


def _llama_a(nodos, nombre: str) -> bool:
    """Indica si alguna de estas ramas llama a `nombre`, directa o indirectamente."""
    llamados = set()
    for nodo in nodos:
        for hijo in ast.walk(nodo):
            if isinstance(hijo, ast.Attribute):
                llamados.add(hijo.attr)
    return nombre in llamados


def _marca_el_final(arbol, tipo, rama: str) -> bool:
    """Indica si esa rama marca el final de la sincronización. Lo decide un método del agente, que
    el `finally` llama.
    """
    metodos = {n.name: n for n in ast.walk(arbol)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, tipo):
            continue
        ramas = getattr(nodo, rama, None)
        if not ramas:
            continue
        if _llama_a(ramas, "marcar_sincronizacion_completada"):
            return True
        for nombre, cuerpo in metodos.items():
            if _llama_a(ramas, nombre) and _llama_a(
                    cuerpo.body, "marcar_sincronizacion_completada"):
                return True
    return False


class _LibretaTemporal:
    """Libreta de prueba en una carpeta temporal que se borra al terminar; no toca la real."""

    def __enter__(self):
        self.carpeta = tempfile.mkdtemp(prefix="atlas_wa_vinculando_")
        mensajes = os.path.join(self.carpeta, "chats")
        os.makedirs(mensajes, exist_ok=True)
        self._reales = (rutas.almacen_dir, rutas.mensajes_dir, rutas.medios_dir)
        rutas.almacen_dir = lambda: self.carpeta
        rutas.mensajes_dir = lambda: mensajes
        rutas.medios_dir = lambda: self.carpeta
        self._vaciar_cache()
        return self

    def _vaciar_cache(self):
        almacen.bajar_a_disco()
        almacen._contactos_cache = None
        almacen._chats_cache = None
        almacen._historiales_cache.clear()

    def __exit__(self, *_):
        self._vaciar_cache()
        rutas.almacen_dir, rutas.mensajes_dir, rutas.medios_dir = self._reales
        self._vaciar_cache()
        shutil.rmtree(self.carpeta, ignore_errors=True)


class _Puente:
    """Puente de prueba del motor: anota lo enviado y puede rechazar envíos."""

    def __init__(self):
        self.falla = False
        self.intentos = []
        self.enviados = []

    async def send_text(self, chat, texto):
        self.intentos.append((chat, texto))
        if self.falla:
            raise RuntimeError("websocket not connected")
        self.enviados.append((chat, texto))
        return True

    def stop(self):
        # No hace nada, como `puente_go.PuenteSobreElMotor.stop`: el motor no se para desde aquí.
        # `_ev_status` lo llama en la rama `logged_out`.
        return None


class _Pestana:
    """Lo poquito de la ventana que el router toca."""

    def __init__(self, bucle):
        self.agent_loop = bucle

    def mostrar_en_terminal(self, _texto):
        pass

    def update_whatsapp_view(self):
        pass

    def schedule_whatsapp_view_update(self, _ms=250):
        pass



def _connected(router, **extra):
    """Traduce `events.Connected` (`wa_sesion.go`) a `status: connected`. `extra` son los campos del
    evento. Usa `conectado` (`wa.IsConnected()`), no `vinculado` (`meow.db`).
    """
    evento = {
        "type": "status", "state": "connected", "phone": "573000009999",
        "nombre": ".", "self_chat": "104166563262675@lid",
        "own_jid": "573000009999@s.whatsapp.net",
        "own_lid": "104166563262675@lid",
    }
    evento.update(extra)
    router.procesar(evento)


def _sincronizacion_lista(router):
    """Traduce a `sync: listo`; se emite en cada conexión, también en las reconexiones."""
    router.procesar({"type": "sync", "estado": "listo"})


def _esperar_el_100(router, segundos=12.0) -> bool:
    limite = time.time() + segundos
    while time.time() < limite:
        if router.estado.get("sync_estado") == "listo":
            return True
        time.sleep(0.1)
    return False


def _barra_y_saludo() -> None:
    print()
    print("  El final de la carga: que la barra llegue y el aviso salga una vez")

    with _LibretaTemporal():
        bucle = asyncio.new_event_loop()
        hilo = threading.Thread(target=bucle.run_forever, daemon=True)
        hilo.start()
        puente = _Puente()
        router = RouterDeWhatsApp(_Pestana(bucle))
        router.puente = puente
        # Ni motor de llamadas ni HTTP: este banco mide la barra y el aviso.
        router._precalentar_las_llamadas = lambda: None
        router._avisar_modo_al_motor = lambda *a, **k: None

        # Reduce el tope y el silencio tras sincronizar; esta parte no mide la espera, que
        # comprueba `_el_barrido_espera_a_que_pare_el_chorro`.
        tope = _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION
        silencio = _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR
        _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = 0.0
        _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = 0.5
        try:
            _connected(router)
            router.procesar({"type": "contacts", "contacts": [
                {"jid": f"57300000000{i}@s.whatsapp.net", "nombre": f"Prueba {i}"}
                for i in range(3)]})
            _sincronizacion_lista(router)
            llego = _esperar_el_100(router)
            comprobar("La sincronizacion normal cierra la barra en el 100 %",
                      llego and router._porcentaje_de_sincronizacion() == 100,
                      f"sync_estado={router.estado.get('sync_estado')!r} "
                      f"pct={router._porcentaje_de_sincronizacion()}")
            time.sleep(0.5)
            comprobar("Y sale exactamente un aviso de 'ya estoy aqui'",
                      len(puente.enviados) == 1,
                      f"{len(puente.enviados)} enviado(s)")
            comprobar("Los contadores son los que de verdad hay en la libreta",
                      router.estado.get("sync_contactos") == 3,
                      f"sync_contactos={router.estado.get('sync_contactos')}")

            # Reconexión del puente con todo ya cargado: la barra también debe cerrarse.
            router.procesar({"type": "status", "state": "disconnected"})
            _connected(router)
            _sincronizacion_lista(router)
            llego = _esperar_el_100(router)
            comprobar("La SEGUNDA conexion tambien cierra la barra",
                      llego and router._porcentaje_de_sincronizacion() == 100,
                      f"sync_estado={router.estado.get('sync_estado')!r} "
                      f"pct={router._porcentaje_de_sincronizacion()}")
            time.sleep(0.5)
            comprobar("Y NO manda un segundo saludo por reconectar",
                      len(puente.enviados) == 1,
                      f"{len(puente.enviados)} enviado(s) en total")

            # Espera cancelada a mitad, por apagado o por relevo.
            _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = 300.0
            router.procesar({"type": "status", "state": "disconnected"})
            _connected(router)
            _sincronizacion_lista(router)
            time.sleep(1.5)
            tarea = getattr(router, "_cierre_de_sync", None)
            if tarea is not None:
                tarea.cancel()
            else:
                # La tarea no se guarda en ninguna parte: se cancela lo que haya vivo,
                # como al apagar Atlas.
                bucle.call_soon_threadsafe(
                    lambda: [t.cancel() for t in asyncio.all_tasks()])
            comprobar("Una espera cancelada a mitad tambien cierra la barra",
                      _esperar_el_100(router, 6.0),
                      f"sync_estado={router.estado.get('sync_estado')!r}")
            _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = 0.0

            # El aviso que no sale no se pierde ni se da por enviado.
            router._saludo_pendiente = True
            puente.falla = True
            antes = len(puente.enviados)
            intentos_antes = len(puente.intentos)
            apuntado = io.StringIO()
            router.procesar({"type": "status", "state": "disconnected"})
            with contextlib.redirect_stdout(apuntado):
                _connected(router)
                _sincronizacion_lista(router)
                _esperar_el_100(router)
                time.sleep(0.7)
            registro = apuntado.getvalue()
            comprobar("Si el aviso no sale, queda dicho en el log",
                      "NO salio" in registro or "NO salió" in registro,
                      (registro.strip().splitlines() or ["(el log no dijo nada)"])[-1])
            # Exige que se haya intentado enviar. Si no, el caso pasa en verde por el motivo
            # equivocado: sin intentos, la bandera sigue pendiente igual.
            comprobar("...y sigue pendiente en vez de darse por mandado",
                      len(puente.intentos) > intentos_antes
                      and router._saludo_pendiente
                      and len(puente.enviados) == antes,
                      f"intentos={len(puente.intentos) - intentos_antes} "
                      f"pendiente={router._saludo_pendiente} "
                      f"enviados={len(puente.enviados)}")

            puente.falla = False
            router.procesar({"type": "status", "state": "disconnected"})
            _connected(router)
            _sincronizacion_lista(router)
            _esperar_el_100(router)
            time.sleep(0.7)
            comprobar("En la siguiente conexion buena, el aviso SI sale",
                      len(puente.enviados) == antes + 1,
                      f"{len(puente.enviados) - antes} aviso(s) en el reintento")

            # El saludo se reintenta por reloj (`_ESPERA_ENTRE_SALUDOS_S`, router.py): sin él
            # depende de otro `connected`. Aquí baja a 1 s.
            espera_real = _router._ESPERA_ENTRE_SALUDOS_S
            _router._ESPERA_ENTRE_SALUDOS_S = 1.0
            try:
                # Cancela antes de medir el reloj que deja el caso anterior: si no, se mediría ese
                # reloj y no el de este bloque.
                if router._reloj_del_saludo:
                    router._reloj_del_saludo.cancel()
                router._reloj_del_saludo = None
                router._saludo_pendiente = True
                router._reintentos_del_saludo = 0
                puente.falla = True
                router.procesar({"type": "status", "state": "disconnected"})
                _connected(router)
                _sincronizacion_lista(router)
                _esperar_el_100(router)
                time.sleep(0.5)      # le da tiempo a fallar y a armar el reloj
                antes_reloj = len(puente.enviados)
                # `_reintentos_del_saludo == 1` prueba que el reloj es el de
                # ESTE bloque: ese contador solo sube al armarlo.
                comprobar("Tras fallar, queda un reloj armado para reintentarlo",
                          router._saludo_pendiente
                          and router._reintentos_del_saludo == 1
                          and bool(router._reloj_del_saludo
                                   and router._reloj_del_saludo.is_alive()),
                          f"pendiente={router._saludo_pendiente} "
                          f"reintentos={router._reintentos_del_saludo}")
                # El canal vuelve solo, sin otro `connected`: el motor repone su websocket con
                # WhatsApp y el canal con Atlas no llegó a caerse.
                puente.falla = False
                limite = time.time() + 5.0
                while time.time() < limite and len(puente.enviados) == antes_reloj:
                    time.sleep(0.1)
                comprobar("...y el aviso sale SIN que haya otra conexion",
                          len(puente.enviados) == antes_reloj + 1
                          and not router._saludo_pendiente,
                          f"{len(puente.enviados) - antes_reloj} aviso(s) "
                          f"pendiente={router._saludo_pendiente}")
            finally:
                # Restaura la constante del módulo: el caso corre en otro hilo y dejarla cambiada
                # afecta a los `Timer` posteriores.
                _router._ESPERA_ENTRE_SALUDOS_S = espera_real
                if router._reloj_del_saludo:
                    router._reloj_del_saludo.cancel()
                router._reloj_del_saludo = None
                router._reintentos_del_saludo = 0
                router._saludo_pendiente = False

            # Vincular pide saludo y barrido. No cancelar el vigilante anterior: cerraría la barra
            # al escanear el QR y el saludo iría con la libreta vacía.
            _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = 300.0
            router.procesar({"type": "status", "state": "disconnected"})
            _connected(router)
            _sincronizacion_lista(router)
            time.sleep(1.5)
            # Un vigilante esperando se ve sin mirar dentro del router: empuja el avance,
            # y por eso la barra muestra «procesando».
            esperando = router.estado.get("sync_estado") == "procesando"
            antes_qr = len(puente.enviados)
            router.procesar({"type": "qr", "data": "un QR nuevo"})
            _connected(router)
            time.sleep(1.5)
            comprobar("Un QR nuevo con el vigilante esperando no salta al 100 %",
                      esperando and router.estado.get("sync_estado") != "listo",
                      f"vigilante esperando={esperando} "
                      f"sync_estado={router.estado.get('sync_estado')!r} "
                      f"pct={router._porcentaje_de_sincronizacion()}")
            comprobar("...ni manda el aviso antes de que la carga nueva acabe",
                      len(puente.enviados) == antes_qr,
                      f"{len(puente.enviados) - antes_qr} aviso(s) de mas")
            router.procesar({"type": "contacts", "contacts": [
                {"jid": "573000000099@s.whatsapp.net", "nombre": "Prueba QR"}]})
            llego = _esperar_el_100(router, 25.0)
            time.sleep(0.7)
            comprobar("Cuando la carga del QR termina, cierra y sale UN aviso",
                      llego and len(puente.enviados) == antes_qr + 1,
                      f"sync_estado={router.estado.get('sync_estado')!r} "
                      f"{len(puente.enviados) - antes_qr} aviso(s)")
            comprobar("Y el barrido de pendientes que pidio el QR se hizo",
                      not router._barrido_pendiente,
                      f"barrido_pendiente={router._barrido_pendiente}")
        finally:
            _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = tope
            _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = silencio
            bucle.call_soon_threadsafe(bucle.stop)
            hilo.join(timeout=5)


class _MotorEnPie:
    """Motor de llamadas que sobrevive a `logged_out`: el canal lo mantiene y un QR nuevo entra sin
    pulsar «Vincular».
    """

    encendido = True

    async def orden_al_motor(self, _m):
        return True


def _la_sesion_se_cierra_y_vuelve() -> None:
    """Tras `logged_out` y un QR nuevo debe haber puente: `_ev_status` lo deja en None y solo
    `conectar()` lo crea. Sin él, `_al_agente_del_chat` devuelve False para todos los contactos.
    """
    print()
    print("  Cierran la sesion y vuelve: la pestana no puede decir conectado sin puente")

    with _LibretaTemporal():
        bucle = asyncio.new_event_loop()
        hilo = threading.Thread(target=bucle.run_forever, daemon=True)
        hilo.start()
        # La sesión va a un directorio temporal: `logged_out` la borra (eso es desvincular)
        # y el banco no debe tocar la vinculación real.
        sesion = tempfile.mkdtemp(prefix="atlas_wa_sesion_")
        sesion_real = rutas.sesion_dir
        rutas.sesion_dir = lambda: sesion
        try:
            motor = _MotorEnPie()
            router = RouterDeWhatsApp(_Pestana(bucle))
            router.motor_llamadas = motor
            router.puente = _Puente()
            router._precalentar_las_llamadas = lambda: None
            router._avisar_modo_al_motor = lambda *a, **k: None
            router._retomar_pendientes = lambda: None

            router.procesar({"type": "status", "state": "logged_out"})
            se_quedo_sin_puente = router.puente is None
            _connected(router)
            comprobar("Tras cerrar la sesion y volver a conectar, hay puente otra vez",
                      se_quedo_sin_puente and router.puente is not None,
                      f"logged_out lo quito={se_quedo_sin_puente} · "
                      f"connected lo repuso={router.puente is not None}")
            comprobar("Y es un puente sobre el motor que nunca se cayo",
                      getattr(router.puente, "motor", None) is motor,
                      "no se enciende un motor nuevo: eso abriria una segunda cabeza")
            comprobar("La pestana dice conectado y esta vez es verdad",
                      router.estado.get("status") == "connected"
                      and router.puente is not None,
                      f"status={router.estado.get('status')!r}")

            # `conectado` (`wa.IsConnected()`) es el que cuenta: `vinculado` viene del disco y no
            # detecta un socket caído.
            _connected(router, conectado=False)
            comprobar("Con el cable caido, la pestana NO dice conectado",
                      router.estado.get("status") != "connected",
                      f"status={router.estado.get('status')!r}")

            # Sin el campo `conectado`, el valor None significa «no se sabe» y no degrada el
            # estado; así vale un motor viejo.
            _connected(router)
            comprobar("Y un motor viejo, que no manda el campo, sigue valiendo",
                      router.estado.get("status") == "connected",
                      f"status={router.estado.get('status')!r}")

            router.motor_llamadas = None
            router.puente = None
            _connected(router)
            comprobar("Pero sin motor no se inventa un puente",
                      router.puente is None,
                      "tras `desvincular()` no queda motor que envolver")
        finally:
            rutas.sesion_dir = sesion_real
            shutil.rmtree(sesion, ignore_errors=True)
            bucle.call_soon_threadsafe(bucle.stop)
            hilo.join(timeout=5)


def _el_barrido_espera_a_que_pare_el_chorro() -> None:
    """Espera a que pare el historial antes de decidir; el silencio lo marca
    `_SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR`.
    """
    print()
    print("  El barrido no decide con la sincronizacion todavia entrando")

    with _LibretaTemporal():
        bucle = asyncio.new_event_loop()
        hilo = threading.Thread(target=bucle.run_forever, daemon=True)
        hilo.start()
        tope = _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION
        silencio = _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR
        _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = 300.0
        _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = 30.0
        try:
            router = RouterDeWhatsApp(_Pestana(bucle))
            router.puente = _Puente()
            router._precalentar_las_llamadas = lambda: None
            router._avisar_modo_al_motor = lambda *a, **k: None

            _connected(router)
            _sincronizacion_lista(router)
            # Una tanda de sincronizacion: a partir de aqui empieza a contar el
            # silencio (ver `agente.anotar_actividad_de_sincronizacion`).
            router.procesar({"type": "contacts", "contacts": [
                {"jid": "573000000123@s.whatsapp.net", "nombre": "Prueba"}]})
            cerro_pronto = _esperar_el_100(router, 13.0)
            comprobar("El barrido no decide mientras el chorro siga entrando",
                      not cerro_pronto,
                      f"a los 13 s sync_estado={router.estado.get('sync_estado')!r} "
                      f"(con el umbral de 6 s muerto ya habria decidido a los 10)")

            _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = 0.1
            comprobar("...y en cuanto la constante dice que basta, cierra",
                      _esperar_el_100(router, 6.0),
                      f"sync_estado={router.estado.get('sync_estado')!r} "
                      f"-- quien manda es la constante, no un numero suelto")
        finally:
            _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = tope
            _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = silencio
            bucle.call_soon_threadsafe(bucle.stop)
            hilo.join(timeout=5)


def _el_historial_del_qr_no_engana_a_la_barra() -> None:
    """La barra no se cierra antes del historial reciente ni se reabre después.

    WhatsApp envía el historial del QR en tandas: el silencio entre ellas no basta mientras falte
    RECENT.
    """
    print()
    print("  El historial de un QR nuevo: la barra ni cierra antes ni se reabre despues")

    with _LibretaTemporal():
        bucle = asyncio.new_event_loop()
        hilo = threading.Thread(target=bucle.run_forever, daemon=True)
        hilo.start()
        tope = _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION
        silencio = _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR
        _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = 300.0
        _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = 0.5
        try:
            router = RouterDeWhatsApp(_Pestana(bucle))
            router.puente = _Puente()
            router._precalentar_las_llamadas = lambda: None
            router._avisar_modo_al_motor = lambda *a, **k: None

            def tanda(tipo, pct):
                router.procesar({"type": "sync", "estado": "descargando",
                                 "hechas": pct, "total": 100, "tipo": tipo})

            def estado():
                return f"sync_estado={router.estado.get('sync_estado')!r}"

            _connected(router)
            tanda("INITIAL_BOOTSTRAP", 0)
            tanda("ON_DEMAND", 100)
            cerro = _esperar_el_100(router, 13.0)
            comprobar("Con el historial reciente sin llegar, la barra NO se cierra",
                      not cerro, f"a los 13 s, con silencio de sobra: {estado()}")
            comprobar("...ni dice 'ya llego todo' mientras tanto",
                      router.estado.get("sync_estado") not in ("procesando", "listo"), estado())

            for pct in (16, 33, 50, 67, 84):
                tanda("RECENT", pct)
            comprobar("Las tandas RECENT mueven la barra y no la cierran",
                      router.estado.get("sync_estado") == "descargando"
                      and router.estado.get("sync_hechas") == 84, estado())

            tanda("RECENT", 100)
            comprobar("Con el RECENT al 100 %, la barra cierra",
                      _esperar_el_100(router, 20.0), estado())

            tanda("FULL", 41)
            _sincronizacion_lista(router)
            tanda("ON_DEMAND", 100)
            time.sleep(1.0)
            comprobar("Lo que llega DESPUES (FULL, un 'listo' tardio, ON_DEMAND) no la reabre",
                      router.estado.get("sync_estado") == "listo", estado())

            router.procesar({"type": "status", "state": "disconnected"})
            _connected(router)
            comprobar("Una conexion nueva si la vuelve a abrir",
                      router.estado.get("sync_estado") == "conectando", estado())
            _sincronizacion_lista(router)
            comprobar("...y la cierra sola, sin esperar ningun historial",
                      _esperar_el_100(router, 20.0), estado())
        finally:
            _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = tope
            _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = silencio
            bucle.call_soon_threadsafe(bucle.stop)
            hilo.join(timeout=5)


def _el_barrido_respeta_el_modo_personal() -> None:
    """En modo personal, el barrido de `revisar_al_conectar` debe pasar por la misma puerta que
    `atender()`, que ignora los mensajes en vivo.
    """
    print()
    print("  Al conectar en modo personal no se le escribe a ningun contacto")

    from modulos.whatsapp import configuracion
    modo_real = configuracion.modo
    tope = _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION
    silencio = _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR
    _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = 0.0
    _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = 0.5
    try:
        for modo in ("personal", "completo"):
            configuracion.modo = lambda modo=modo: modo
            with _LibretaTemporal():
                bucle = asyncio.new_event_loop()
                hilo = threading.Thread(target=bucle.run_forever, daemon=True)
                hilo.start()
                try:
                    router = RouterDeWhatsApp(_Pestana(bucle))
                    router.puente = _Puente()
                    router._precalentar_las_llamadas = lambda: None
                    router._avisar_modo_al_motor = lambda *a, **k: None
                    atendidos = []

                    async def _responder_de_mentira(chat_id, nombre, transmitiendo=False):
                        atendidos.append(chat_id)

                    router.agente._responder = _responder_de_mentira
                    router.procesar({"type": "chat_ultimo", "chat": "573000000555@s.whatsapp.net",
                                     "from_me": False, "message_id": "PRUEBA-PERSONAL",
                                     "timestamp": int(time.time()) - 120,
                                     "text": "Cualquiera de esos"})
                    esperando = len(almacen.chats_sin_responder())
                    with contextlib.redirect_stdout(io.StringIO()):
                        _connected(router)
                        _sincronizacion_lista(router)
                        _esperar_el_100(router)
                        # El barrido va después de cerrar la barra: se espera hasta 5 s a que
                        # atienda los chats pendientes.
                        limite = time.time() + 5.0
                        while time.time() < limite and not atendidos:
                            time.sleep(0.1)
                    detalle = f"{esperando} chat(s) sin responder; {len(atendidos)} atendido(s)"
                    if modo == "personal":
                        comprobar("En modo personal, al conectar no se le escribe a nadie",
                                  esperando >= 1 and not atendidos, detalle)
                    else:
                        comprobar("En modo completo el mismo chat SI se atiende (el barrido sigue vivo)",
                                  esperando >= 1 and len(atendidos) == 1, detalle)
                finally:
                    bucle.call_soon_threadsafe(bucle.stop)
                    hilo.join(timeout=5)
    finally:
        configuracion.modo = modo_real
        _agente._MAX_SEGUNDOS_ESPERANDO_LA_SINCRONIZACION = tope
        _agente._SEGUNDOS_DE_SILENCIO_TRAS_SINCRONIZAR = silencio


def _el_historial_no_se_pide_en_modo_personal() -> None:
    """En modo personal no se pide el historial de un contacto que Atlas no va a contestar: cada
    `fetch_history` extra es otro escritor (SQLITE_BUSY).
    """
    print()
    print("  En modo personal no se pide historial de contactos")

    from modulos.whatsapp import configuracion
    modo_real = configuracion.modo
    ancla_real = almacen.ancla_para_historial
    almacen.ancla_para_historial = lambda chat_id: {"message_id": "ANCLA", "from_me": False, "timestamp": 1}
    try:
        for modo in ("personal", "completo"):
            configuracion.modo = lambda modo=modo: modo
            with _LibretaTemporal():
                bucle = asyncio.new_event_loop()
                hilo = threading.Thread(target=bucle.run_forever, daemon=True)
                hilo.start()
                try:
                    router = RouterDeWhatsApp(_Pestana(bucle))
                    puente = _Puente()
                    pedidos = []

                    async def _fetch_history(chat, message_id, from_me=False, timestamp=0, **k):
                        pedidos.append(chat)

                    puente.fetch_history = _fetch_history
                    router.puente = puente
                    if isinstance(router.estado, dict):
                        router.estado["self_chat"] = "573000000001@s.whatsapp.net"
                    router._pedir_historial("573000000555@s.whatsapp.net")
                    limite = time.time() + 2.0
                    while time.time() < limite and not pedidos:
                        time.sleep(0.05)
                    if modo == "personal":
                        comprobar("En modo personal, _pedir_historial no manda fetch_history",
                                  not pedidos, f"{len(pedidos)} pedido(s)")
                    else:
                        comprobar("En modo completo el mismo chat SI pide historial",
                                  pedidos == ["573000000555@s.whatsapp.net"], f"{len(pedidos)} pedido(s)")
                finally:
                    bucle.call_soon_threadsafe(bucle.stop)
                    hilo.join(timeout=5)
    finally:
        configuracion.modo = modo_real
        almacen.ancla_para_historial = ancla_real


def main() -> int:
    print("\nBanco de la vinculacion: la pestana no miente ni al empezar ni al acabar")
    print("=" * 72)

    a = _conectar()
    d = a.estado.datos

    comprobar("Al conectar NO se queda sin estado de carga",
              d.get("sync_estado") is not None,
              f"sync_estado={d.get('sync_estado')!r}")

    comprobar("Y ese estado no es 'listo' (que pintaria 'WhatsApp conectado')",
              d.get("sync_estado") != "listo",
              f"sync_estado={d.get('sync_estado')!r}")

    comprobar("La barra tiene con que dibujarse desde el primer repintado",
              d.get("sync_hechas") is not None and d.get("sync_total"),
              f"hechas={d.get('sync_hechas')} total={d.get('sync_total')}")

    # El estado se pone antes de arrancar el barrido: si se pusiera después,
    # la pestaña tendría un hueco.
    retomar = [p for p in a.orden if isinstance(p, tuple) and p[0] == "retomar"]
    comprobar("El estado se pone ANTES de arrancar el barrido",
              bool(retomar) and retomar[0][1] == "conectando",
              f"al retomar, sync_estado={retomar[0][1]!r}" if retomar else "no se llamo a _retomar_pendientes")

    comprobar("Una sesion anterior no deja la barra empezando por el 90%",
              a._sync_unidades == 0 and a._pct_al_organizar == 0
              and a._pct_crudo_inicial is None,
              f"unidades={a._sync_unidades} organizar={a._pct_al_organizar} crudo={a._pct_crudo_inicial}")

    comprobar("Sigue marcando conectado para el resto del sistema",
              d.get("status") == "connected", f"status={d.get('status')!r}")

    # La pestaña pinta la fase «conectando» en `web/panel.html`.
    with open(os.path.join(RAIZ, "web", "panel.html"), encoding="utf-8") as f:
        gui = f.read()

    comprobar("La pestana reconoce la fase 'conectando'",
              "state.sync_estado === 'conectando'" in gui,
              f"{gui.count(chr(115) + 'tate.sync_estado === ' + chr(39) + 'conectando' + chr(39))} sitio(s)")

    comprobar("Hay un titulo distinto para cada fase",
              "tituloSync" in gui and "Vinculando con WhatsApp" in gui
              and "Organizando tus conversaciones" in gui)

    comprobar("Y un subtitulo que avisa de que aun falta",
              "subtituloSync" in gui and "Faltan los chats y la agenda" in gui)

    # Cuenta solo el título pintado: el fichero también menciona el texto en
    # un comentario.
    titulos = gui.count("WhatsApp conectado</h3>")
    comprobar("'WhatsApp conectado' se pinta en un solo sitio, el de 'listo'",
              titulos == 1 and "estaSincronizando" in gui,
              f"{titulos} titulo(s) pintados")

    # Final de la carga: se marca siempre.
    with open(os.path.join(RAIZ, "modulos", "whatsapp", "agente.py"), encoding="utf-8") as f:
        arbol = ast.parse(f.read())

    comprobar("El final de la carga se marca aunque el repaso falle",
              _marca_el_final(arbol, ast.Try, "finalbody"),
              "si no, un fallo dejaria la pestana diciendo 'vinculando' para siempre")

    # La espera también se cancela al apagar Atlas o al relevar al vigilante.
    # Ese camino tiene que cerrar la barra igualmente.
    comprobar("...y aunque la espera se cancele a mitad",
              _marca_el_final(arbol, ast.ExceptHandler, "body"),
              "el `except CancelledError` salia sin cerrar la barra")

    _barra_y_saludo()
    _la_sesion_se_cierra_y_vuelve()
    _el_barrido_espera_a_que_pare_el_chorro()
    _el_historial_del_qr_no_engana_a_la_barra()
    _el_barrido_respeta_el_modo_personal()
    _el_historial_no_se_pide_en_modo_personal()

    print()
    print(f"{bien}/{bien + mal} bien.")
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(main())
