# -*- coding: utf-8 -*-
"""Vigilante del bucle de eventos: mide el tiempo que el bucle pasa sin poder atender a nadie."""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
import traceback
from collections import deque

# Intervalo de muestreo en ms: lo bastante corto para ver bloqueos de cientos de ms, y lo bastante
# largo para no notarse en un perfil.
CADA_MS = 50

# Umbral de aviso en ms: a partir de este retraso se avisa solo.
# Es el punto en que una llamada de voz ya se nota.
AVISO_MS = 250

# Muestras guardadas para mirar atrás: 1200 a 50 ms son 60 s.
MUESTRAS = 1200

# Con `ATLAS_BUCLE_DEBUG=1` se imprime cada bloqueo. La medición se hace siempre.
from core.registro import _encendido
CANTA = _encendido("ATLAS_BUCLE_DEBUG", False)


class VigilanteDelBucle:
    """Mide cuánto tiempo pasa el event loop sin poder atender a nadie."""

    def __init__(self, nombre: str = "bucle", cada_ms: int = CADA_MS,
                 aviso_ms: int = AVISO_MS):
        self.nombre = nombre
        self.cada = cada_ms / 1000.0
        self.aviso = aviso_ms / 1000.0
        # Cada muestra es (momento en que terminó, retraso en segundos).
        self._muestras: deque = deque(maxlen=MUESTRAS)
        self._tarea: asyncio.Task | None = None
        # Estadística de todo el proceso, usada en el resumen final.
        self.peor = 0.0
        self.cuando_lo_peor = 0.0
        self.avisos = 0
        # Latido: el bucle lo refresca en cada vuelta. Si deja de cambiar, el bucle está bloqueado,
        # y el hilo que acecha puede ver en qué punto.
        self._latido = 0.0
        self._tid_bucle = None
        self._hilo = None
        self._ya_contado = 0.0

    # Encender y apagar

    def arrancar(self) -> None:
        """Empieza a medir. Idempotente: llamarlo dos veces no crea dos."""
        if self._tarea is not None and not self._tarea.done():
            return
        try:
            self._tarea = asyncio.create_task(self._medir(), name=f"vigilante-{self.nombre}")
        except RuntimeError:
            # Sin bucle en ejecución no hay nada que vigilar. No es un error: aún no toca arrancar.
            self._tarea = None
            return
        # El acechador corre en un hilo aparte, no en una tarea del mismo bucle:
        # una tarea se pararía con el bucle, justo cuando hace falta.
        self._tid_bucle = threading.get_ident()
        self._latido = time.perf_counter()
        if self._hilo is None:
            self._hilo = threading.Thread(target=self._acechar, daemon=True,
                                          name=f"acecho-{self.nombre}")
            self._hilo.start()

    def parar(self) -> None:
        if self._tarea is not None:
            self._tarea.cancel()
            self._tarea = None

    # Medición

    async def _medir(self) -> None:
        while True:
            pedido = self.cada
            t0 = time.perf_counter()
            self._latido = t0
            try:
                await asyncio.sleep(pedido)
            except asyncio.CancelledError:
                return
            fin = time.perf_counter()
            self._latido = fin
            retraso = max(0.0, (fin - t0) - pedido)
            self._muestras.append((fin, retraso))
            if retraso > self.peor:
                self.peor = retraso
                self.cuando_lo_peor = fin
            if retraso >= self.aviso:
                self.avisos += 1
                # Avisa en el momento del bloqueo, para relacionarlo con lo que pasaba. Solo si
                # `CANTA` está activo; la medición se hace siempre.
                if CANTA:
                    print(f"  [bucle] {self.nombre}: {retraso*1000:.0f} ms sin atender a nadie")

    # Acecho desde fuera: dónde está parado el bucle

    def _acechar(self) -> None:
        """Mira el latido desde otro hilo y, si no se mueve, captura la pila del bucle.

        Debe ser un hilo: con el bucle bloqueado, sus tareas, también la que mide, están paradas.
        """
        while True:
            time.sleep(self.cada)
            latido = self._latido
            if not latido or self._tid_bucle is None:
                continue
            parado = time.perf_counter() - latido
            if parado < self.aviso:
                self._ya_contado = 0.0
                continue
            # Un solo aviso por bloqueo: se repite solo si el retraso se duplica.
            if self._ya_contado and parado < self._ya_contado * 2:
                continue
            self._ya_contado = parado
            if not CANTA:
                continue
            donde = self._donde_esta_el_bucle()
            if donde:
                print(f"  [bucle] {self.nombre}: {parado*1000:.0f} ms parado en {donde}")

    def _donde_esta_el_bucle(self) -> str:
        """Devuelve la pila del hilo del bucle, solo con los marcos de ATLAS; la última línea es la
        que interesa.
        """
        try:
            pila = sys._current_frames().get(self._tid_bucle)
            if pila is None:
                return ""
            marcos = traceback.extract_stack(pila)
        except Exception:
            return ""
        nuestros = [m for m in marcos
                    if ("site-packages" not in m.filename
                        and "\\lib\\" not in m.filename.lower()
                        and "/lib/" not in m.filename.lower()
                        and "asyncio" not in m.filename)]
        elegidos = (nuestros or marcos)[-3:]
        return " <- ".join(
            f"{os.path.basename(m.filename)}:{m.lineno} ({m.name})"
            for m in reversed(elegidos))

    # Consultas del retraso

    def retraso_maximo(self, desde: float) -> float:
        """Devuelve en segundos el peor retraso medido desde `desde` (un `time.perf_counter()`)."""
        peor = 0.0
        for cuando, retraso in self._muestras:
            if cuando >= desde and retraso > peor:
                peor = retraso
        return peor

    def retraso_total(self, desde: float) -> float:
        """Devuelve en segundos el tiempo total parado desde `desde`; a diferencia del máximo, suma
        bloqueos pequeños.
        """
        return sum(r for cuando, r in self._muestras if cuando >= desde)

    def veredicto(self, desde: float, tardo: float) -> str:
        """Frase que reparte los `tardo` segundos de espera entre el bucle y el mundo exterior,
        según el retraso desde `desde`.
        """
        maximo = self.retraso_maximo(desde)
        total = self.retraso_total(desde)
        if tardo <= 0:
            return ""
        parte = min(1.0, total / tardo)
        if maximo < 0.05:
            return f"el bucle iba suelto (peor parón {maximo*1000:.0f} ms): no fue esperar turno"
        return (f"el bucle estuvo parado {total:.2f}s de esos {tardo:.2f}s "
                f"({parte*100:.0f}%), peor parón {maximo*1000:.0f} ms")


# Vigilante del bucle del agente, compartido por chats, llamadas y conversación.
# Hay uno solo: dos midiendo lo mismo darían números distintos.
_del_agente: VigilanteDelBucle | None = None


def vigilante_del_agente() -> VigilanteDelBucle:
    global _del_agente
    if _del_agente is None:
        _del_agente = VigilanteDelBucle("agente")
    return _del_agente


def encender_en_este_bucle(nombre: str = "agente") -> VigilanteDelBucle:
    """Arranca el vigilante en el bucle que esté corriendo.

    Con `ATLAS_BUCLE_LENTO=1` activa también el modo depuración de asyncio: es caro, guarda la
    traza de cada tarea.
    """
    v = vigilante_del_agente()
    v.nombre = nombre
    v.arrancar()
    if os.getenv("ATLAS_BUCLE_LENTO") == "1":
        try:
            bucle = asyncio.get_running_loop()
            bucle.set_debug(True)
            bucle.slow_callback_duration = AVISO_MS / 1000.0
            print(f"  [bucle] modo lento encendido: se dira que funcion pasa de {AVISO_MS} ms")
        except RuntimeError:
            pass
    return v
