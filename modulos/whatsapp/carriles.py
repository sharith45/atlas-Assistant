# -*- coding: utf-8 -*-
"""Reparte los mensajes del canal entre dos carriles: llamadas (`t`) y chats (`type`).

Un manejador que bloquee el event loop retrasa a los dos.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Optional
from modulos.whatsapp.ruido import charla

# Un manejador más lento que `AVISO_MS` (250 ms) se avisa en voz alta: a ese ritmo
# ya se nota en una llamada de voz.
AVISO_MS = 250

# Cola a partir de la cual se avisa. Con audio a 25 paquetes por segundo, 50 encolados
# son dos segundos de retraso.
AVISO_COLA = 50

# Tope de la cola de un carril en tiempo real. Por encima se descarta el audio más viejo, nunca las
# órdenes: el audio atrasado solo añade retraso.
TOPE_TIEMPO_REAL = 200

# Si el carril se ahoga, solo se descarta audio.
DESECHABLES = ("oigo",)


class Carril:
    """Una cola con su consumidor. Lo que pase aqui no espera a nadie mas."""

    def __init__(self, nombre: str,
                 atender: Callable[[dict], Awaitable[Any]],
                 *, tope: int = 0, tiempo_real: bool = False):
        self.nombre = nombre
        self.atender = atender
        self.tope = tope
        self.tiempo_real = tiempo_real
        self.cola: asyncio.Queue = asyncio.Queue()
        self._tarea: Optional[asyncio.Task] = None

        # Contadores siempre activos, baratos, para ver por qué un carril va lento.
        self.recibidos = 0
        self.atendidos = 0
        self.descartados = 0
        self.fallos = 0
        self.pico_cola = 0
        self.peor_tiempo = 0.0
        self.peor_tipo = ""
        self.tiempo_total = 0.0
        self._ultimo_aviso_cola = 0.0

    def arrancar(self) -> None:
        if self._tarea is not None and not self._tarea.done():
            return
        self._tarea = asyncio.create_task(self._consumir(), name=f"carril-{self.nombre}")

    async def parar(self) -> None:
        if self._tarea is None:
            return
        self._tarea.cancel()
        try:
            await self._tarea
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        self._tarea = None

    def entregar(self, mensaje: dict) -> bool:
        """Deja un mensaje en la cola sin esperar.

        Devuelve False si lo descartó: solo pasa en un carril de tiempo real saturado.
        """
        self.recibidos += 1
        if self.tope and self.cola.qsize() >= self.tope:
            if not self._hacer_sitio():
                self.descartados += 1
                return False
        self.cola.put_nowait(mensaje)
        hay = self.cola.qsize()
        if hay > self.pico_cola:
            self.pico_cola = hay
        if hay >= AVISO_COLA:
            ahora = time.monotonic()
            # Limita el aviso de cola atascada: sin límite, un aviso por mensaje taparía lo
            # importante.
            if ahora - self._ultimo_aviso_cola > 5.0:
                self._ultimo_aviso_cola = ahora
                charla(f"  [carril:{self.nombre}] {hay} mensajes esperando "
                      f"-- este carril va por detras del canal")
        return True

    def _hacer_sitio(self) -> bool:
        """Descarta el audio más viejo. Las órdenes nunca se descartan: sin `contestada` o
        `fin` la llamada quedaría colgada.
        """
        guardados = []
        tirado = False
        while not self.cola.empty():
            m = self.cola.get_nowait()
            if not tirado and m.get("t") in DESECHABLES:
                tirado = True
                self.descartados += 1
                continue
            guardados.append(m)
        for m in guardados:
            self.cola.put_nowait(m)
        return tirado

    async def _consumir(self) -> None:
        while True:
            try:
                mensaje = await self.cola.get()
            except asyncio.CancelledError:
                return
            tipo = str(mensaje.get("t") or mensaje.get("type") or "?")
            t0 = time.perf_counter()
            try:
                await self.atender(mensaje)
            except asyncio.CancelledError:
                return
            except Exception as e:
                # Un mensaje malo no debe parar el carril: el error se registra y el consumidor
                # sigue.
                self.fallos += 1
                print(f"  [carril:{self.nombre}] fallo atendiendo '{tipo}': "
                      f"{type(e).__name__}: {e}")
            finally:
                tardo = time.perf_counter() - t0
                self.atendidos += 1
                self.tiempo_total += tardo
                if tardo > self.peor_tiempo:
                    self.peor_tiempo = tardo
                    self.peor_tipo = tipo
                if tardo * 1000 >= AVISO_MS:
                    charla(f"  [carril:{self.nombre}] '{tipo}' tardo "
                           f"{tardo*1000:.0f} ms en atenderse")

    def parte(self) -> str:
        media = (self.tiempo_total / self.atendidos * 1000) if self.atendidos else 0.0
        linea = (f"{self.nombre}: {self.atendidos}/{self.recibidos} atendidos, "
                 f"media {media:.0f} ms, pico de cola {self.pico_cola}")
        if self.peor_tiempo:
            linea += f", lo peor '{self.peor_tipo}' {self.peor_tiempo*1000:.0f} ms"
        if self.descartados:
            linea += f", {self.descartados} paquete(s) de audio tirados"
        if self.fallos:
            linea += f", {self.fallos} fallo(s)"
        return linea


class Reparto:
    """Reparte cada mensaje a su carril según el vocabulario: `t` para llamadas y `type` para chats.
    """

    def __init__(self, atender: Callable[[dict], Awaitable[Any]]):
        self.llamadas = Carril("llamadas", atender,
                               tope=TOPE_TIEMPO_REAL, tiempo_real=True)
        self.chats = Carril("chats", atender)

    def arrancar(self) -> None:
        self.llamadas.arrancar()
        self.chats.arrancar()

    async def parar(self) -> None:
        await self.llamadas.parar()
        await self.chats.parar()

    def carril_de(self, mensaje: dict) -> Carril:
        return self.chats if "type" in mensaje else self.llamadas

    def entregar(self, mensaje: dict) -> bool:
        return self.carril_de(mensaje).entregar(mensaje)

    def parte(self) -> str:
        return "  [carriles] " + " | ".join(
            (self.llamadas.parte(), self.chats.parte()))
