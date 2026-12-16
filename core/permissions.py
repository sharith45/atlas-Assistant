"""Permisos de usuario; cada decisión queda en datos/permisos.json y no se vuelve a pedir salvo
revocación.

Un permiso nuevo va en KNOWN_PERMISSIONS.
"""
import json
import logging
import os
import time
from typing import Optional

from core.paths import dato, escribir_entero
_PERMISSIONS_PATH = dato("permisos.json")

logger = logging.getLogger("AtlasPermisos")

# Permisos conocidos: id -> texto que se muestra al usuario la primera vez que hace falta.
KNOWN_PERMISSIONS = {
    "location": (
        "usar tu ubicación real, resuelta por los servicios de ubicación del "
        "sistema (no por la IP de tu conexión) para trazar rutas, buscar "
        "lugares cercanos o calcular tiempos de viaje"
    ),
    # Permiso de micrófono: lo usa core/listen.py en el modo de voz.
    "microphone": (
        "escucharte por el micrófono de este equipo cuando activas el modo de voz"
    ),
}


def _avisar_si_desconocido(name: str) -> None:
    """Avisa si el permiso no está en KNOWN_PERMISSIONS, sin rechazarlo: no debe romper a quien lo
    añada sin registrar.
    """
    if name not in KNOWN_PERMISSIONS:
        logger.warning("[Permisos] '%s' no esta en KNOWN_PERMISSIONS (core/permissions.py): "
                       "se guarda igual, pero revisa el nombre o apuntalo en el catalogo.", name)


def _load() -> dict:
    if not os.path.exists(_PERMISSIONS_PATH):
        return {}
    try:
        with open(_PERMISSIONS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: dict):
    try:
        # Escritura atómica con escribir_entero: un corte a mitad no deja el JSON truncado, porque
        # un JSON roto se leería como ningún permiso concedido.
        escribir_entero(_PERMISSIONS_PATH, json.dumps(data, ensure_ascii=False, indent=2))
    except Exception as e:
        # Si no se puede guardar solo se avisa, sin excepción; se volverá a pedir al arrancar.
        logger.warning("[Permisos] No se pudo guardar %s: %s. La decision no queda "
                       "recordada y se volvera a preguntar.", _PERMISSIONS_PATH, e)


def has_permission(name: str) -> bool:
    """True solo si el usuario ya otorgó explícitamente este permiso antes."""
    return _load().get(name, {}).get("granted") is True


def permission_status(name: str) -> Optional[bool]:
    """True=otorgado, False=denegado, None=nunca se le ha preguntado."""
    entry = _load().get(name)
    if entry is None:
        return None
    return entry.get("granted")


def grant_permission(name: str):
    _avisar_si_desconocido(name)
    data = _load()
    data[name] = {"granted": True, "decided_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _save(data)


def deny_permission(name: str):
    _avisar_si_desconocido(name)
    data = _load()
    data[name] = {"granted": False, "decided_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _save(data)


def revoke_permission(name: str):
    """Devuelve el permiso a «nunca preguntado»: la próxima vez que haga falta se volverá a pedir.
    """
    data = _load()
    data.pop(name, None)
    _save(data)
