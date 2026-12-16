# -*- coding: utf-8 -*-
"""Cambio a un proveedor alternativo cuando el actual está saturado.

Los suplentes salen de agent_providers.json, nunca del catálogo.
"""
from __future__ import annotations

import time
from typing import List, Optional, Tuple

# Segundos que un proveedor saturado queda apartado. Muy corto repite la espera
# en cada turno; muy largo castiga al proveedor tras recuperarse.
SEGUNDOS_TOCADO = 120

# Errores de saturación. Los de red no cuentan (van de la conexión, se reintentan);
# una clave mala (401/403) no se arregla cambiando de modelo.
_SEÑALES = (
    "503", "502", "504",
    "unavailable", "overloaded", "high demand", "capacity",
    "429", "rate limit", "resource_exhausted", "resource exhausted",
    "quota", "too many requests",
)

# Orden en que se prueban los suplentes: Google antes que DeepSeek.
# NVIDIA queda fuera a propósito.
ORDEN_DE_SUPLENTES = ("google", "deepseek")

# Modelo de cada proveedor si el usuario no tiene ninguno asignado a un rol.
MODELO_POR_DEFECTO = {
    "deepseek": "deepseek-v4-flash",
    "google": "gemini-flash-lite-latest",
}

# Proveedor -> momento en que deja de estar apartado.
_TOCADOS: dict = {}


def es_saturacion(error: str) -> bool:
    """Indica si el error de un proveedor es saturación: no puede atender ahora."""
    e = (error or "").lower()
    return any(s in e for s in _SEÑALES)


def apuntar_tocado(proveedor: str) -> bool:
    """Aparta un proveedor saturado durante un rato.

    Devuelve si la marca es nueva, para avisar una sola vez.
    """
    if not proveedor or proveedor.lower() == "antigravity":
        return False
    nuevo = not esta_tocado(proveedor)
    _TOCADOS[proveedor] = time.monotonic() + SEGUNDOS_TOCADO
    return nuevo


def esta_tocado(proveedor: str) -> bool:
    """Indica si el proveedor sigue apartado. Limpia la marca vencida al consultar."""
    hasta = _TOCADOS.get(proveedor)
    if hasta is None:
        return False
    if time.monotonic() >= hasta:
        del _TOCADOS[proveedor]
        return False
    return True


def olvidar_todo() -> None:
    """Quita la marca de apartado de todos los proveedores. Se usa al reconfigurar."""
    _TOCADOS.clear()


def _modelos_configurados() -> List[str]:
    """Los modelos que el usuario eligió para sus agentes, sin repetir."""
    try:
        from core.config import _load_agent_providers_config
        config = _load_agent_providers_config() or {}
    except Exception:
        return []
    vistos, salida = set(), []
    for datos in config.values():
        modelo = (datos or {}).get("model")
        if modelo and modelo not in vistos:
            vistos.add(modelo)
            salida.append(modelo)
    return salida


def suplentes(modelo_actual: str, incluir_tocados: bool = False) -> List[Tuple[str, str]]:
    """Modelos de otros proveedores que pueden sustituir al actual: `[(modelo, proveedor)]`.

    Sigue `ORDEN_DE_SUPLENTES`; solo proveedores con clave y no apartados.
    NVIDIA nunca entra.
    """
    try:
        from core.config import get_provider_for_model, get_api_key_for_provider
    except Exception:
        return []

    actual = get_provider_for_model(modelo_actual)
    if actual == "antigravity":
        # Antigravity rota sus cuentas de Google por dentro: no se releva a otro proveedor;
        # se espera o se reintenta.
        return []

    # Modelo elegido por el usuario para cada proveedor. Gana el primero que aparezca,
    # para no probar varias veces el mismo proveedor.
    suyos = {}
    for modelo in _modelos_configurados():
        p = get_provider_for_model(modelo)
        if p and p not in suyos:
            suyos[p] = modelo

    # Primero los de `ORDEN_DE_SUPLENTES` y luego cualquier otro proveedor con modelo
    # configurado, para que uno nuevo no quede fuera.
    candidatos = list(ORDEN_DE_SUPLENTES)
    candidatos += [p for p in suyos if p not in candidatos]

    salida = []
    for proveedor in candidatos:
        if not proveedor or proveedor == actual or proveedor in ("nvidia", "antigravity"):
            continue
        if not incluir_tocados and esta_tocado(proveedor):
            continue
        try:
            if not (get_api_key_for_provider(proveedor) or "").strip():
                continue
        except Exception:
            continue
        modelo = suyos.get(proveedor) or MODELO_POR_DEFECTO.get(proveedor)
        if modelo:
            salida.append((modelo, proveedor))
    return salida


def suplente_para(modelo_actual: str) -> Optional[Tuple[str, str]]:
    """El primer suplente disponible, o None. `(modelo, proveedor)`."""
    disponibles = suplentes(modelo_actual)
    return disponibles[0] if disponibles else None


def por_donde_empezar(modelo_pedido: str) -> Optional[Tuple[str, str]]:
    """Devuelve el suplente si el proveedor del modelo pedido está apartado, o None si
    no hace falta cambiar.
    """
    try:
        from core.config import get_provider_for_model
        proveedor = get_provider_for_model(modelo_pedido)
    except Exception:
        return None
    if not proveedor or proveedor == "antigravity" or not esta_tocado(proveedor):
        return None
    return suplente_para(modelo_pedido)
