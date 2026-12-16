# -*- coding: utf-8 -*-
"""Expone el navegador de la PC como endpoint CDP local. Dos bucles en dos hilos: cruzar solo con
call_soon_threadsafe; si no, la trama no llega, sin error.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from aiohttp import WSMsgType, web
from rich.console import Console

# MOTIVO_EJECUTABLE_ANTERIOR y _nodo_sabe_navegar se definen en core/entorno.py: no duplicarlos
# aquí.
from core.entorno import MOTIVO_EJECUTABLE_ANTERIOR, _nodo_sabe_navegar
from core.registro import logs_tecnicos

console = Console()

# Una captura viaja en una sola trama CDP (base64), de ahí el techo alto de la trama.
TAMANO_MAXIMO_TRAMA = 64 * 1024 * 1024

# El primer arranque de Chrome tarda más (perfil nuevo, antivirus revisando el binario).
PLAZO_BROWSER_START = 45.0
PLAZO_CDP_OPEN = 20.0
PLAZO_BROWSER_STOP = 15.0

# Motivo para el usuario si el Sentinel no declara `browser` en el handshake: un Sentinel anterior
# descarta en silencio los mensajes que no conoce.

# Motivo de cierre al caer el túnel. El navegador sigue en la PC;
# WebController.reenganchar_tras_corte vuelve a él al reconectar.
MOTIVO_PC_DESCONECTADA = "la PC se desconectó"

#: Nombre del binario que encontró el Sentinel → nombre para el usuario.
_NOMBRES_NAVEGADOR = {
    "chrome": "Chrome",
    "google-chrome": "Chrome",
    "msedge": "Edge",
    "microsoft-edge": "Edge",
    "chromium": "Chromium",
    "chromium-browser": "Chromium",
}


class NavegadorRemotoNoDisponible(Exception):
    """La PC no pudo abrir el navegador; el mensaje es el motivo para el usuario."""


class _Cierre:
    """Marca de cierre en la cola de salida de una sesión: el escritor cierra el WebSocket de
    Playwright al llegar a ella, tras entregar las tramas anteriores.
    """

    __slots__ = ("motivo",)

    def __init__(self, motivo: str):
        self.motivo = motivo


@dataclass
class _Sesion:
    navegador: "NavegadorRemoto"
    ws_playwright: web.WebSocketResponse
    loop: asyncio.AbstractEventLoop
    cola: "asyncio.Queue[Any]"


# Sesiones CDP vivas: id → destino de lo que llega del túnel.
# Lo escribe el relé y lo lee uvicorn; el candado evita recorrerlas a medias.
_SESIONES: Dict[str, _Sesion] = {}
_CANDADO = threading.Lock()


def _gestor():
    """Devuelve el NodeManager, importado tarde: importarlo arriba cerraría un ciclo y impediría los
    dobles de prueba.
    """
    from core.node_manager import node_manager
    return node_manager


def _log(texto: str, estilo: str = "dim cyan") -> None:
    console.print(f"[{estilo}][NavegadorRemoto] {texto}[/{estilo}]")


def _encolar(sesion: str, item: Any) -> bool:
    """Deja `item` en la cola de salida de la sesión, desde cualquier hilo. Usa
    `call_soon_threadsafe` para conservar el orden: una respuesta CDP no llega antes que su
    evento.
    """
    with _CANDADO:
        s = _SESIONES.get(sesion)
    if s is None:
        return False
    try:
        s.loop.call_soon_threadsafe(s.cola.put_nowait, item)
    except RuntimeError:
        # Si el bucle del relé ya se cerró, la sesión se está apagando sola.
        return False
    return True


# Llamadas desde tunnel_server, en el bucle de uvicorn.

def entregar_trama(sesion: str, texto: str) -> None:
    """Una trama CDP que el Sentinel leyó del navegador: a Playwright."""
    _encolar(sesion, texto)


def sesion_cerrada(sesion: str, motivo: str) -> None:
    """Cierra el lado de Playwright cuando el Sentinel pierde el WebSocket del navegador de la
    sesión (ventana cerrada o navegador muerto).
    """
    _encolar(sesion, _Cierre(motivo or "el Sentinel cerró la sesión"))


def nodo_desconectado(node_id: str) -> None:
    """Cierra todas las sesiones de la PC al caer el túnel. El navegador sigue vivo en la PC,
    pero sin túnel no hay por dónde hablarle.
    """
    with _CANDADO:
        afectadas = [sid for sid, s in _SESIONES.items() if s.navegador.nodo.node_id == node_id]
    for sid in afectadas:
        _encolar(sid, _Cierre(MOTIVO_PC_DESCONECTADA))


# Relé CDP.

class NavegadorRemoto:
    """Navegador de la PC expuesto como URL local de CDP.

    `abrir` arranca el navegador y el relé; `cerrar` los apaga. Una instancia por navegador,
    creada por `web_controller`.
    """

    def __init__(self, nodo):
        self.nodo = nodo
        self.url: Optional[str] = None
        self.navegador: str = ""      # "chrome" | "msedge" | … lo que encontró el Sentinel
        self.puerto_en_pc: int = 0
        self.pid_en_pc: int = 0
        self.ya_estaba: bool = False
        self.tramas_ida: int = 0      # Playwright → PC
        self.tramas_vuelta: int = 0   # PC → Playwright
        self._runner: Optional[web.AppRunner] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._navegador_abierto = False
        # Motivo del último cierre CDP. Lo fija el escritor al consumir la marca;
        # Playwright solo diría "target closed".
        self.ultimo_cierre: str = ""

    @property
    def descripcion(self) -> str:
        nombre = _NOMBRES_NAVEGADOR.get(self.navegador.lower(), self.navegador or "Navegador")
        return f"{nombre} en la PC del usuario ({self.nodo.name})"

    @property
    def perdio_el_tunel(self) -> bool:
        """Indica si la última sesión se cerró por caída del túnel, y no porque el navegador muriera
        o Atlas la cerrara.
        """
        return self.ultimo_cierre == MOTIVO_PC_DESCONECTADA

    def _sabe_abrir_navegador(self) -> bool:
        return _nodo_sabe_navegar(self.nodo, _gestor())

    def _motivo_de_fallo(self, respuesta: Any) -> str:
        if not self._sabe_abrir_navegador():
            return MOTIVO_EJECUTABLE_ANTERIOR
        error = respuesta.get("error") if isinstance(respuesta, dict) else None
        return str(error or "la PC no contestó a la orden de abrir el navegador")

    async def abrir(self, headless: bool) -> str:
        """Abre el navegador en la PC y levanta el relé. Devuelve la URL para `connect_over_cdp` de
        Playwright.
        """
        gestor = _gestor()
        respuesta = await gestor.despachar_llamada_remota(
            "browser_start", {"headless": bool(headless)},
            timeout=PLAZO_BROWSER_START, node_id=self.nodo.node_id,
        )
        if not isinstance(respuesta, dict) or not respuesta.get("ok"):
            raise NavegadorRemotoNoDisponible(self._motivo_de_fallo(respuesta))
        self._navegador_abierto = True
        self.navegador = str(respuesta.get("browser") or "")
        self.puerto_en_pc = int(respuesta.get("port") or 0)
        self.pid_en_pc = int(respuesta.get("pid") or 0)
        self.ya_estaba = bool(respuesta.get("ya_estaba"))

        # El relé vive en el bucle que llama a `abrir`, el mismo donde correrá Playwright.
        # `cerrar` debe volver a ese bucle.
        self._loop = asyncio.get_running_loop()
        app = web.Application()
        app.router.add_get("/cdp", self._relay)
        # Espera máxima de 5 s al apagar: para entonces `cerrar` ya cerró las sesiones
        # y los handlers han terminado.
        runner = web.AppRunner(app, shutdown_timeout=5.0)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        puerto = runner.addresses[0][1]
        self._runner = runner
        self.url = f"ws://127.0.0.1:{puerto}/cdp"
        _log(
            f"🌐 {self.descripcion}: {'ya estaba abierto' if self.ya_estaba else 'abierto'} "
            f"(pid {self.pid_en_pc}); relé en {self.url}"
        )
        return self.url

    async def _relay(self, request: web.Request) -> web.WebSocketResponse:
        """Una conexión de Playwright equivale a una sesión CDP en la PC.

        Sin compresión: Playwright no la pide por CDP, y comprimir las capturas solo añadiría
        latencia.
        """
        ws_pw = web.WebSocketResponse(max_msg_size=TAMANO_MAXIMO_TRAMA, compress=False)
        await ws_pw.prepare(request)
        sesion = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        cola: "asyncio.Queue[Any]" = asyncio.Queue()
        with _CANDADO:
            _SESIONES[sesion] = _Sesion(self, ws_pw, loop, cola)
        gestor = _gestor()
        escritor = asyncio.create_task(self._escribir_en_playwright(ws_pw, cola))
        try:
            respuesta = await gestor.despachar_llamada_remota(
                "cdp_open", {"session": sesion}, timeout=PLAZO_CDP_OPEN, node_id=self.nodo.node_id,
            )
            if not isinstance(respuesta, dict) or not respuesta.get("ok"):
                error = respuesta.get("error") if isinstance(respuesta, dict) else respuesta
                _log(f"la PC no abrió la sesión CDP {sesion[:8]}: {error}", "dim yellow")
                return ws_pw
            if logs_tecnicos():
                _log(f"sesión CDP {sesion[:8]} abierta con {self.nodo.name}")
            async for m in ws_pw:
                if m.type == WSMsgType.TEXT:
                    self.tramas_ida += 1
                    enviado = gestor.enviar_al_nodo(
                        self.nodo, {"type": "cdp_frame", "call_id": sesion, "message": m.data}
                    )
                    if not enviado:
                        # Sin socket ni bucle, la PC no está: no hay a quién hablar.
                        break
                elif m.type == WSMsgType.BINARY:
                    # CDP es texto. Una trama binaria no viene de Playwright.
                    continue
                else:
                    break
        finally:
            with _CANDADO:
                _SESIONES.pop(sesion, None)
            try:
                gestor.enviar_al_nodo(self.nodo, {"type": "cdp_close", "call_id": sesion})
            except Exception:
                pass
            # El escritor cierra el socket al llegar a la marca. Cancelarlo a secas podría dejar el
            # transporte colgado.
            cola.put_nowait(_Cierre("fin de la sesión"))
            try:
                await asyncio.wait_for(escritor, timeout=10.0)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                escritor.cancel()
            if not ws_pw.closed:
                try:
                    await ws_pw.close()
                except Exception:
                    pass
            if logs_tecnicos():
                _log(f"sesión CDP {sesion[:8]} cerrada ({self.tramas_ida} tramas de ida, {self.tramas_vuelta} de vuelta)")
        return ws_pw

    async def _escribir_en_playwright(self, ws_pw: web.WebSocketResponse, cola: "asyncio.Queue[Any]") -> None:
        """El único que escribe en el WebSocket de Playwright para esta sesión."""
        while True:
            item = await cola.get()
            if isinstance(item, _Cierre):
                # Guarda siempre el motivo: ante un cierre del navegador, Playwright solo dice
                # "target closed" y `WebController` explica la causa con esto.
                self.ultimo_cierre = item.motivo
                if not ws_pw.closed:
                    if item.motivo != "fin de la sesión":
                        _log(f"🌐 {self.descripcion}: sesión cerrada — {item.motivo}", "yellow")
                    elif logs_tecnicos():
                        _log(f"cierro el lado de Playwright: {item.motivo}", "dim yellow")
                    try:
                        await ws_pw.close()
                    except Exception:
                        pass
                return
            try:
                await ws_pw.send_str(item)
            except Exception:
                # Si la escritura a Playwright falla, se cierra su socket para que el lector
                # lo note y termine la sesión.
                try:
                    await ws_pw.close()
                except Exception:
                    pass
                return
            self.tramas_vuelta += 1

    async def cerrar(self, dejar_abierto: bool = False) -> None:
        """Apaga el relé y pide a la PC que cierre el navegador; es idempotente.

        Con `dejar_abierto` solo se apaga el relé (al caer el túnel el navegador sigue vivo en la
        PC).
        """
        runner, self._runner = self._runner, None
        if runner is not None:
            # Primero las sesiones: con ellas cerradas los handlers terminan
            # solos y `cleanup` no tiene a quién esperar.
            with _CANDADO:
                mias = [sid for sid, s in _SESIONES.items() if s.navegador is self]
            for sid in mias:
                _encolar(sid, _Cierre("Atlas cerró el navegador"))
            try:
                actual = asyncio.get_running_loop()
            except RuntimeError:
                actual = None
            try:
                if self._loop is None or self._loop is actual or self._loop.is_closed():
                    await runner.cleanup()
                else:
                    # `stop` corre en el mismo bucle que `start`; el servidor solo se apaga desde
                    # su propio bucle.
                    cf = asyncio.run_coroutine_threadsafe(runner.cleanup(), self._loop)
                    await asyncio.wrap_future(cf)
            except Exception as e:
                _log(f"el relé no se apagó del todo: {e}", "dim yellow")
        self.url = None
        if self._navegador_abierto:
            self._navegador_abierto = False
            if dejar_abierto:
                _log(f"🌐 {self.descripcion}: relé apagado; el navegador sigue abierto en la PC")
                return
            # Si la PC ya no está, el navegador queda allí abierto; el error de
            # `browser_stop` no aporta.
            try:
                await _gestor().despachar_llamada_remota(
                    "browser_stop", {}, timeout=PLAZO_BROWSER_STOP, node_id=self.nodo.node_id,
                )
            except Exception:
                pass
            _log(f"🌐 {self.descripcion}: cerrado")
