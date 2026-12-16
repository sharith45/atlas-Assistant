# -*- coding: utf-8 -*-
"""Decisiones de primera vez: qué clave de API pedir, qué proveedor usar y qué decir.

Sin dependencias de Qt ni de HTML, para probarlo sin abrir la interfaz.
"""

# El audio no se cachea: se sintetiza en cada aviso.
# Una caché tendría que invalidarse al cambiar de voz.


def proveedor_principal() -> str:
    """Devuelve el proveedor del rol conversacional; sin él Atlas no puede hablar.

    Los demás roles caen en este si no tienen configuración propia.
    """
    from core.config import get_model_for_role, get_provider_for_model
    return get_provider_for_model(get_model_for_role("conversational"))


def hace_falta_configurar() -> bool:
    """Indica si falta configurar un proveedor de modelos para que Atlas funcione."""
    from core.config import get_api_key_for_provider
    try:
        return not (get_api_key_for_provider(proveedor_principal()) or "").strip()
    except Exception:
        # Si la configuración no se puede leer, devuelve False: un fallo aquí no debe impedir
        # escribir en el chat.
        return False


def nombre_del_proveedor() -> str:
    from core.models import PROVIDERS
    pid = proveedor_principal()
    return PROVIDERS.get(pid, {}).get("name", pid)


# No se nombra un proveedor: el usuario puede tener cualquiera de los tres y no debe
# creer que tiene que darse de alta en uno.

def lo_que_dice() -> str:
    """Frase que Atlas dice en voz alta cuando falta la clave.

    Sin rutas ni nombres de variables: indica dónde ir con las palabras de la ventana («Ajustes»,
    «Modelos»).
    """
    return ("Todavía no puedo pensar: me falta la clave de un modelo. Entra en "
            "Ajustes, en la sección Modelos, y pega ahí la del proveedor que "
            "quieras usar. Te la estoy señalando.")


def lo_que_escribe() -> str:
    """Texto del mismo aviso para el chat: un aviso solo hablado se pierde si el volumen está bajo.
    """
    return ("Me falta la clave de un modelo para poder pensar. Está en "
            "**Ajustes → Modelos**: sirve la de cualquiera de los proveedores "
            "de la lista.")


# Estado de la instalación, no configuración: se guarda en `datos/` y no en el `.env`.
# Borrar el archivo hace que la visita guiada vuelva a mostrarse.
_ARCHIVO_INTERFAZ = "interfaz.json"


def _leer_interfaz() -> dict:
    import json
    from core.paths import dato
    try:
        with open(dato(_ARCHIVO_INTERFAZ), "r", encoding="utf-8") as f:
            datos = json.load(f)
        return datos if isinstance(datos, dict) else {}
    except Exception:
        return {}


def guia_vista() -> bool:
    """Indica si ya se mostró la visita guiada a esta instalación."""
    return bool(_leer_interfaz().get("guia_vista"))


def barra_encogida() -> bool:
    """Indica si la barra lateral está en modo solo iconos."""
    return bool(_leer_interfaz().get("barra_encogida"))


def guardar_barra_encogida(encogida: bool) -> None:
    """Guarda el estado de la barra lateral, que se conserva entre arranques."""
    _guardar_interfaz("barra_encogida", bool(encogida))


def _guardar_interfaz(clave: str, valor) -> None:
    """Guarda una clave del archivo de interfaz sin pisar las demás.

    Reescribe el archivo entero: tiene pocas claves.
    """
    import json
    from core.paths import dato
    datos = _leer_interfaz()
    datos[clave] = valor
    try:
        with open(dato(_ARCHIVO_INTERFAZ), "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=2)
    except OSError:
        # Si no se puede escribir el archivo, la preferencia solo dura hasta cerrar la aplicación.
        pass


def marcar_guia_vista() -> None:
    """Marca la visita guiada como vista, también si el usuario la saltó; no vuelve a salir sola."""
    _guardar_interfaz("guia_vista", True)
