# -*- coding: utf-8 -*-
"""Ejecuta corrutinas desde código síncrono.

Cerrar con loop.shutdown_asyncgens(); si un flujo queda a medias, edge_tts deja la conexión
abierta.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Optional

logger = logging.getLogger("AtlasBucles")


def hay_bucle_corriendo() -> bool:
    """Indica si el hilo actual ya tiene un event loop en marcha."""
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def correr(corrutina, plazo: Optional[float] = None) -> Any:
    """Ejecuta `corrutina` desde código síncrono.

    Con un bucle ya en marcha, corre en otro hilo: un segundo bucle en el mismo hilo lanza
    RuntimeError. `plazo` en segundos, solo para ese hilo.
    """
    if hay_bucle_corriendo():
        resultado: list = []
        fallo: list = []

        def _en_otro_hilo():
            try:
                resultado.append(_correr_aqui(corrutina))
            except BaseException as e:      # noqa: BLE001 - se re-lanza abajo
                fallo.append(e)

        h = threading.Thread(target=_en_otro_hilo, daemon=True)
        h.start()
        h.join(timeout=plazo)
        if fallo:
            raise fallo[0]
        return resultado[0] if resultado else None
    return _correr_aqui(corrutina)


def _correr_aqui(corrutina) -> Any:
    bucle = asyncio.new_event_loop()
    try:
        return bucle.run_until_complete(corrutina)
    finally:
        # Sin apagar los generadores asíncronos, un async for abandonado antes de tiempo
        # deja su conexión abierta.
        try:
            bucle.run_until_complete(bucle.shutdown_asyncgens())
        except Exception as e:
            logger.debug(f"Al apagar los generadores: {e}")
        bucle.close()
