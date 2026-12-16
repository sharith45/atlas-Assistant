"""Configuración de roles, proveedores y modelos, con su lectura y guardado."""

import os
import json
import logging
from typing import Optional, Any
from dotenv import load_dotenv

from core.paths import env_path

# Carga el .env junto a la app, no el que se encuentre subiendo desde el
# cwd (ver core/paths.env_path). Sobrescribe las variables ya definidas.
load_dotenv(dotenv_path=env_path(), override=True)

logger = logging.getLogger("AtlasConfig")

from core.models import (
    ModelConfig,
    MODEL_REGISTRY,
    Models,
    NVIDIA_MODELS,
    get_model_config,
    has_reasoning_support,
    get_model_context_window
)

REASONING_EFFORT_MAP = {
    "alto": "high",
    "intermedio": "medium",
    "bajo": "low",
    "ninguno": "none",
    "high": "high",
    "medium": "medium",
    "low": "low",
    "none": "none"
}

def nombre_del_usuario() -> str:
    """Devuelve el nombre del usuario: el de `USER_NAME` en el .env o, si no está, el de la cuenta
    de esta máquina.

    Es el único sitio que lo resuelve.
    """
    puesto = (os.getenv("USER_NAME") or "").strip()
    if puesto:
        return puesto
    try:
        import getpass
        del_sistema = (getpass.getuser() or "").strip()
    except Exception:
        del_sistema = ""
    if not del_sistema:
        return "el usuario"
    # Pone en mayúscula la inicial: los nombres de cuenta suelen ir en
    # minúsculas y se leen mal dentro de una frase.
    return del_sistema[:1].upper() + del_sistema[1:]


def load_opencode_config():
    """Busca opencode.json o openatlas.json en CWD, padres o el HOME del usuario."""
    search_paths = []
    
    try:
        search_paths.append(os.getcwd())
    except Exception:
        pass
        
    try:
        curr = os.getcwd()
        while True:
            parent = os.path.dirname(curr)
            if parent == curr:
                break
            search_paths.append(parent)
            curr = parent
    except Exception:
        pass
        
    search_paths.append(os.path.expanduser("~"))
    
    if os.environ.get("USERPROFILE"):
        search_paths.append(os.environ.get("USERPROFILE"))
        
    # Raíz de la aplicación: la carpeta del .exe si Atlas va empaquetado, o la
    # raíz del repo si corre como script (ver core/paths.py).
    from core.paths import app_root
    root_dir = app_root()
    search_paths.append(root_dir)
    search_paths.append(os.path.join(root_dir, "core"))
    
    for path in search_paths:
        for filename in ["opencode.json", "openatlas.json"]:
            config_file = os.path.join(path, filename)
            if os.path.exists(config_file):
                try:
                    with open(config_file, "r", encoding="utf-8") as f:
                        config = json.load(f)
                    
                    model_str = config.get("model")
                    if model_str:
                        if "/" in model_str:
                            provider_id, model_name = model_str.split("/", 1)
                            provider_config = config.get("provider", {}).get(provider_id, {})
                            options = provider_config.get("options", {})
                            
                            return {
                                "model": model_name,
                                "api_key": options.get("apiKey"),
                                "base_url": options.get("baseURL"),
                                "provider_name": provider_config.get("name", provider_id),
                                "config_path": config_file
                            }
                        else:
                            return {
                                "model": model_str,
                                "api_key": None,
                                "base_url": None,
                                "provider_name": "NVIDIA NIM",
                                "config_path": config_file
                            }
                except Exception as e:
                    logger.warning(f"Error al leer configuración en {config_file}: {e}")
                    
    return None

_json_cfg = load_opencode_config()

# Última lectura de cada fichero de configuración, con su firma (fecha de
# modificación y tamaño) en ese momento. Ver `_json_leido`.
_LEIDOS = {}


def _json_leido(ruta: str):
    """Devuelve el JSON de `ruta`, releyendo solo si cambió la fecha o el tamaño.

    Cada llamada devuelve un objeto nuevo: modificarlo no toca la caché. Lanza lo mismo que
    `open` y `json.loads`.
    """
    st = os.stat(ruta)
    firma = (st.st_mtime_ns, st.st_size)
    leido = _LEIDOS.get(ruta)
    if leido is None or leido[0] != firma:
        with open(ruta, "r", encoding="utf-8") as f:
            leido = _LEIDOS[ruta] = (firma, f.read())
    return json.loads(leido[1])

def get_nvidia_api_key() -> str:
    """Resuelve la API Key de NVIDIA buscando en .env y luego en opencode.json/openatlas.json."""
    key = os.getenv("nvidia") or os.getenv("NVIDIA_API_KEY")
    if not key and _json_cfg:
        key = _json_cfg.get("api_key")
    return key

def get_nvidia_model() -> str:
    """Último recurso para un rol sin entrada: opencode.json/openatlas.json, luego el conversacional
    del usuario, y el default duro solo si no hay nada.

    El default duro es un modelo ya retirado por el proveedor.
    """
    model = _json_cfg.get("model") if _json_cfg else None
    if not model:
        try:
            model = (_role_entry("conversational") or {}).get("model")
        except Exception:
            model = None
    # Último recurso al que cae todo lo demás, así que no puede ser un modelo
    # que no conversa: si `es_system_one` lo marca, se descarta.
    if model and es_system_one(model):
        model = None
    return model or Models.Mistral.MISTRAL_SMALL_4_119B.id

def get_nvidia_base_url() -> str:
    """Resuelve el baseURL buscando en .env y luego en opencode.json/openatlas.json."""
    base_url = os.getenv("NVIDIA_BASE_URL")
    if not base_url and _json_cfg:
        base_url = _json_cfg.get("base_url")
    return base_url or "https://integrate.api.nvidia.com/v1/"

# Modelo y proveedor salen del `role` de `NvidiaAPI`.
#
# La asignación va en agent_providers.json; el .env es solo para secretos.
_VALID_ROLES = {"conversational", "os_agent", "navigate", "fast_search", "memory_cortex",
                "whatsapp_contacts", "search_cortex", "desktop", "desktop_hands", "desktop_critic"}

# Default por rol sin nada guardado. memory_cortex usa un modelo chico a propósito; el resto cae al
# global (NVIDIA_MODEL).
_ROLE_DEFAULT_MODEL = {
    # Conversacional: primero de la cadena de relevo (ver `construir_cadena_fallback`).
    # Lo que se elija en Configuración lo sustituye.
    "conversational": "gemini-3.8-flash-high",
    "memory_cortex": "openai/gpt-oss-20b",
    "whatsapp_contacts": "openai/gpt-oss-20b",
    # Escritorio: pensamiento bajo (ver `_ROLE_DEFAULT_REASONING`). No usar el modelo de
    # navegación: repite turnos.
    "desktop": "gemini-3.8-flash-high",
    # Revisor de diseño del escritorio: necesita un modelo que vea imágenes.
    #
    # Sin ese modelo, o con `ATLAS_CRITICO_DEL_ESCRITORIO=off`, no revisa.
    "desktop_critic": "gemini-3.8-flash-high",
}

# Pensamiento por defecto del rol si Ajustes no lo fija. Gana al global del .env
# (`NVIDIA_REASONING_EFFORT`).
_ROLE_DEFAULT_REASONING = {
    "desktop": "low",
    # El revisor de diseño piensa más que el que actúa: juzga lo que se ve y hace como mucho
    # dos llamadas por misión.
    "desktop_critic": "medium",
}

# Roles con modelo System One (no genera texto): su código debe preguntar con `state` y
# `questions`. fast_search no entra: también redacta texto.
_ROLES_SYSTEM_ONE = {"memory_cortex", "search_cortex", "desktop_hands"}


# Un rol sin fila propia hereda la de otro; sin herencia caería al global.
#
# Si forma un ciclo, se descarta el enlace que lo cierra, con aviso.
def _herencia_sin_ciclos(mapa: dict) -> dict:
    limpio = {}
    for rol in mapa:
        visto, actual = {rol}, mapa[rol]
        while actual in mapa and actual not in visto:
            visto.add(actual)
            actual = mapa[actual]
        if actual in visto:
            logger.warning(
                f"_ROL_HEREDA_DE encadena un ciclo en '{rol}'; se ignora esa herencia "
                f"para que la resolucion de modelo por rol no se quede sin fondo."
            )
        else:
            limpio[rol] = mapa[rol]
    return limpio


_ROL_HEREDA_DE = _herencia_sin_ciclos({"search_cortex": "fast_search"})


def rol_acepta_system_one(role: str) -> bool:
    """Indica si el rol acepta un modelo System One (que no genera texto).

    El panel lo recibe ya resuelto desde core/web_server.py; la lista de roles vive en un solo
    sitio.
    """
    return role in _ROLES_SYSTEM_ONE


def modelo_valido_para_rol(model_name: str, role: str) -> bool:
    """Indica si el rol puede usar este modelo.

    Un modelo de chat vale para cualquier rol; uno que no genera texto, solo para
    `_ROLES_SYSTEM_ONE`. Se comprueba al guardar y al leer, porque se edita a mano.
    """
    if not model_name:
        return True
    from core.models import MODEL_REGISTRY
    cfg = MODEL_REGISTRY.get(model_name)
    # Un modelo fuera del catálogo se deja pasar, igual que en get_provider_for_model:
    # el catálogo no es exhaustivo.
    if cfg is None or getattr(cfg, "supports_chat", True):
        return True
    return role in _ROLES_SYSTEM_ONE


def es_system_one(model_name: str) -> bool:
    """Si a este modelo se le pregunta con `state` + `questions` y no con mensajes."""
    from core.models import MODEL_REGISTRY
    cfg = MODEL_REGISTRY.get(model_name or "")
    return cfg is not None and not getattr(cfg, "supports_chat", True)


def modelo_de_texto_para_rol(role: str) -> str:
    """Modelo de chat de respaldo para un rol System One cuando jev no contesta.

    No es el default del rol, que puede no estar configurado: usa el del rol del que hereda, o el
    conversacional.
    """
    modelo = get_model_for_role(role)
    if not es_system_one(modelo):
        return modelo
    # Para un rol fuera de `_ROLES_SYSTEM_ONE`, el modelo devuelto siempre genera texto:
    # lo filtra `modelo_valido_para_rol`.
    return get_model_for_role(_ROL_HEREDA_DE.get(role) or _RESPALDO_SIN_HERENCIA.get(role) or "conversational")


# Sin jev, el elemento que nombran las manos lo elige el modelo del escritorio por su número.
_RESPALDO_SIN_HERENCIA = {"desktop_hands": "desktop"}

# Ruta de agent_providers.json, en `datos/`. El barrido del compilador la excluye de los builds
# para no repartir claves.
from core.paths import dato
_AGENT_PROVIDERS_FILE = dato("agent_providers.json")

# Configuración de fábrica en el código; se escribe en `datos/` solo si el fichero no existe.
#
# search_cortex no tiene fila: hereda la de fast_search.
_CONFIG_DE_FABRICA = {
    "conversational":    {"model": "gemini-flash-lite-latest", "provider": "google",   "context": "1000000"},
    "fast_search":       {"model": "gemini-flash-lite-latest", "provider": "google",   "context": "1000000"},
    "memory_cortex":     {"model": "gemini-flash-lite-latest", "provider": "google",   "context": "50000"},
    "navigate":          {"model": "gemini-flash-lite-latest", "provider": "google",   "context": "1000000"},
    # El escritorio usa el flash entero de Google, no el lite. Sin fila, manda
    # `_ROLE_DEFAULT_MODEL`.
    "desktop":           {"model": "gemini-flash-latest",      "provider": "google",   "context": "1000000"},
    # El revisor de diseño usa el flash entero de Google, no el lite: necesita ver imágenes. Usa la
    # clave de Google de la configuración de fábrica.
    "desktop_critic":    {"model": "gemini-flash-latest",      "provider": "google",   "context": "1000000"},
    "whatsapp_contacts": {"model": "gemini-flash-lite-latest", "provider": "google",   "context": "1000000"},
    "os_agent":          {"model": "gemini-flash-latest",      "provider": "google",
                          "context": "1000000", "reasoning": "high"},
}


def _sembrar_si_falta() -> None:
    """Escribe la configuración de fábrica en `datos/` si agent_providers.json no existe.

    Así Ajustes edita siempre el mismo fichero, no las constantes.
    """
    if os.path.exists(_AGENT_PROVIDERS_FILE):
        return
    try:
        import json as _json
        with open(_AGENT_PROVIDERS_FILE, "w", encoding="utf-8") as f:
            _json.dump(_CONFIG_DE_FABRICA, f, ensure_ascii=False, indent=2, sort_keys=True)
    except OSError as e:
        logger.debug(f"No se pudo sembrar la configuración de agentes: {e}")


def _load_agent_providers_config() -> dict:
    _sembrar_si_falta()
    if not os.path.exists(_AGENT_PROVIDERS_FILE):
        return {}
    try:
        data = _json_leido(_AGENT_PROVIDERS_FILE)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        logger.warning(f"No se pudo leer agent_providers.json: {e}")
        return {}

def _role_entry(role: Optional[str]) -> dict:
    """Devuelve la entrada de un rol como dict, con `model`, `reasoning` y `context`; acepta también
    el formato de solo el nombre del modelo.

    Normaliza ambos formatos aquí.
    """
    if role not in _VALID_ROLES:
        return {}
    raw = _load_agent_providers_config().get(role)
    if isinstance(raw, str):
        return {"model": raw}
    return raw if isinstance(raw, dict) else {}

def save_agent_role_config(role: str, model: str = None, reasoning: str = None,
                           context: str = None) -> None:
    """Guarda la configuración de un rol en agent_providers.json, nunca en .env.

    Los campos son opcionales: solo se escriben los pasados. `reasoning` o `context` vacíos
    borran el campo.
    """
    if role not in _VALID_ROLES:
        return
    if model and not modelo_valido_para_rol(model, role):
        # Se rechaza sin guardar: un modelo que no genera texto dejaría el rol sin poder contestar.
        logger.warning(
            f"'{model}' no genera texto y el rol '{role}' lo necesita; no se guarda. "
            f"Los modelos System One solo valen para: {', '.join(sorted(_ROLES_SYSTEM_ONE))}."
        )
        return
    data = _load_agent_providers_config()
    entry = data.get(role)
    if isinstance(entry, str):
        entry = {"model": entry}
    elif not isinstance(entry, dict):
        entry = {}

    if model:
        entry["model"] = model
    for campo, valor in (("reasoning", reasoning), ("context", context)):
        if valor is None:
            continue
        if str(valor).strip() == "":
            entry.pop(campo, None)
        else:
            entry[campo] = valor

    data[role] = entry

    # Normaliza todas las entradas a la forma dict completa, no solo la que se acaba de tocar.
    for r, e in list(data.items()):
        if isinstance(e, str):
            e = {"model": e}
        if not isinstance(e, dict):
            continue
        modelo_r = e.get("model")
        if modelo_r:
            # `provider` se guarda solo como referencia legible: nadie lo lee.
            # El proveedor se deduce siempre del modelo (ver get_provider_for_model).
            e["provider"] = get_provider_for_model(modelo_r)
        data[r] = e

    try:
        import json as _json
        with open(_AGENT_PROVIDERS_FILE, "w", encoding="utf-8") as f:
            _json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write("\n")
    except Exception as e:
        logger.warning(f"No se pudo guardar agent_providers.json: {e}")
    # Invalida la caché de lectura: lo recién guardado se lee en la siguiente consulta
    # aunque la fecha del fichero no haya cambiado (ver `_json_leido`).
    _LEIDOS.pop(_AGENT_PROVIDERS_FILE, None)

def save_agent_provider_model(role: str, model: str) -> None:
    """Compatibilidad: guardar solo el modelo de un rol."""
    save_agent_role_config(role, model=model)

def set_model_for_role(role: str, model: str) -> None:
    """Asigna el modelo para un rol en agent_providers.json."""
    save_agent_role_config(role, model=model)

def set_reasoning_effort_for_model(model_or_default: str, reasoning: str, role: Optional[str] = None) -> None:
    """Asigna el esfuerzo de razonamiento para un rol o modelo en agent_providers.json."""
    if role:
        save_agent_role_config(role, reasoning=reasoning)

def set_nvidia_max_context(model_or_default: str, context: Any, role: Optional[str] = None) -> None:
    """Asigna la ventana de contexto máxima para un rol en agent_providers.json."""
    if role:
        save_agent_role_config(role, context=str(context))

# Sin fila, el rol cae al conversacional si su proveedor por defecto no se usa aquí. No aplica a
# System One ni a los roles que heredan.
_ROLES_CAIDOS_AL_CONVERSACIONAL = set()


def proveedor_en_uso(proveedor: str) -> bool:
    """Indica si la instalación usa `proveedor`: lo usa un rol, el chat o una clave o URL propia.

    Antigravity devuelve siempre una clave de relleno: solo cuentan `ANTIGRAVITY_API_KEY` y
    `ANTIGRAVITY_BASE_URL`.
    """
    for rol in sorted(_VALID_ROLES):
        modelo = _role_entry(rol).get("model")
        if isinstance(modelo, str) and modelo and get_provider_for_model(modelo) == proveedor:
            return True
    # Modelo con el que conversa de verdad, tenga fila o no.
    # No hay recursión: `get_model_for_role` no pregunta aquí por el conversacional.
    if get_provider_for_model(get_model_for_role("conversational")) == proveedor:
        return True
    if proveedor == "antigravity":
        return bool(os.getenv("ANTIGRAVITY_API_KEY") or os.getenv("ANTIGRAVITY_BASE_URL"))
    meta = PROVIDERS.get(proveedor)
    if meta is None:
        return True
    if get_api_key_for_provider(proveedor):
        return True
    return bool(os.getenv(meta["env_key"].replace("_API_KEY", "") + "_BASE_URL"))


def get_model_for_role(role: Optional[str]) -> str:
    """Modelo activo de un rol: su fila, la del rol del que hereda, su default (si su proveedor se
    usa aquí; si no, el del conversacional) y, por último, el global.
    """
    if role not in _VALID_ROLES:
        return get_nvidia_model()
    model = _role_entry(role).get("model")
    if model and not modelo_valido_para_rol(model, role):
        # Un modelo sin texto asignado a un rol que lo necesita se ignora: el rol usa su default.
        # El JSON se edita a mano, así que aquí está la protección.
        logger.warning(
            f"agent_providers.json asigna '{model}' al rol '{role}', pero ese modelo no "
            f"genera texto. Se ignora y se usa el modelo por defecto del rol."
        )
        model = None
    if model:
        return model
    # Antes del default global se mira la fila del rol del que se hereda.
    # Así un rol nuevo no puede cambiar el proveedor de otro (ver `_ROL_HEREDA_DE`).
    heredado = _ROL_HEREDA_DE.get(role)
    if heredado:
        return get_model_for_role(heredado)
    defecto = _ROLE_DEFAULT_MODEL.get(role)
    proveedor = _proveedor_del_defecto_sin_uso(role)
    if proveedor:
        # Usa el modelo conversacional, no `get_nvidia_model()`.
        # Sin recursión: el conversacional no entra en esta rama.
        modelo = get_model_for_role("conversational")
        if role not in _ROLES_CAIDOS_AL_CONVERSACIONAL:
            _ROLES_CAIDOS_AL_CONVERSACIONAL.add(role)
            logger.warning(
                f"El rol '{role}' no tiene modelo en agent_providers.json y el suyo por defecto ('{defecto}') "
                f"va por '{proveedor}', que esta instalación no usa: se usa el de conversar ('{modelo}'). "
                f"Para elegir otro, Ajustes -> Modelos."
            )
        return modelo
    return defecto or get_nvidia_model()


def _proveedor_del_defecto_sin_uso(role: Optional[str]) -> str:
    """Proveedor del default de `role` si la instalación no lo usa (`proveedor_en_uso`); si no, "".

    Devuelve "" para el conversacional, los System One y los roles que heredan.
    """
    defecto = _ROLE_DEFAULT_MODEL.get(role)
    if not defecto or role == "conversational" or role in _ROLES_SYSTEM_ONE or _ROL_HEREDA_DE.get(role):
        return ""
    proveedor = get_provider_for_model(defecto)
    return "" if proveedor_en_uso(proveedor) else proveedor


def aviso_de_proveedor_del_rol(role: Optional[str]) -> str:
    """Aviso de Ajustes si un rol usa el modelo de conversar porque su proveedor por defecto no se
    usa aquí; si no, "".

    Sin él, el panel lo mostraría como elección del rol.
    """
    if role not in _VALID_ROLES:
        return ""
    modelo = _role_entry(role).get("model")
    if modelo and modelo_valido_para_rol(modelo, role):
        return ""
    if not _proveedor_del_defecto_sin_uso(role):
        return ""
    return ("Su modelo por defecto es de un proveedor que no usas, así que usa el de conversar: elige uno en esta "
            "fila.")


# Interruptor del revisor de diseño del escritorio. Lo leen el agente
# (escritorio/agente.py::_critico_encendido) y Ajustes (core/web_server.py).
INTERRUPTOR_DEL_CRITICO = "ATLAS_CRITICO_DEL_ESCRITORIO"


def critico_del_escritorio_encendido() -> bool:
    """Revisor de diseño del escritorio encendido: sí, salvo que `ATLAS_CRITICO_DEL_ESCRITORIO`
    valga «off», «0», «no» o «false».
    """
    return str(os.environ.get(INTERRUPTOR_DEL_CRITICO) or "").strip().lower() not in ("off", "0", "no", "false")

# Resolución multi-proveedor: las funciones de arriba son de NVIDIA por nombre; las de abajo
# resuelven key y base_url a partir del ID del modelo.
from core.models import PROVIDERS

def get_provider_for_model(model_name: str) -> str:
    """Proveedor de un modelo según MODEL_REGISTRY. Si no está, se asigna al vuelo ("nvidia" salvo
    gemini/claude/gpt-oss).

    Consultarlo lo registra: el resultado no depende del orden.
    """
    if not model_name:
        return "nvidia"
    cfg = MODEL_REGISTRY.get(model_name) or get_model_config(model_name)
    return getattr(cfg, "provider", "nvidia")

def get_api_key_for_provider(provider_id: str) -> Optional[str]:
    """Resuelve la API key de un proveedor por la variable de `PROVIDERS[provider_id]['env_key']`,
    con el mismo respaldo de opencode.json/openatlas.json que `get_nvidia_api_key`.
    """
    if provider_id == "antigravity":
        return os.getenv("ANTIGRAVITY_API_KEY") or "antigravity-local"
    meta = PROVIDERS.get(provider_id, PROVIDERS["nvidia"])
    if provider_id == "nvidia":
        return get_nvidia_api_key()
    key = os.getenv(meta["env_key"])
    if not key and _json_cfg and (_json_cfg.get("provider_name") or "").lower() == provider_id:
        key = _json_cfg.get("api_key")
    return key

def get_base_url_for_provider(provider_id: str) -> str:
    """Base URL de un proveedor: `<PROVEEDOR>_BASE_URL` del entorno, o el default de PROVIDERS."""
    if provider_id == "antigravity":
        return os.getenv("ANTIGRAVITY_BASE_URL") or PROVIDERS.get("antigravity", {}).get("base_url", "http://127.0.0.1:8088/v1/")
    if provider_id == "nvidia":
        return get_nvidia_base_url()
    meta = PROVIDERS.get(provider_id, PROVIDERS["nvidia"])
    env_prefix = meta["env_key"].replace("_API_KEY", "")
    return os.getenv(f"{env_prefix}_BASE_URL") or meta["base_url"]

def get_configured_reasoning_effort() -> str:
    """Obtiene el esfuerzo de razonamiento configurado en .env o en opencode.json/openatlas.json."""
    effort = os.getenv("NVIDIA_REASONING_EFFORT")
    if not effort and _json_cfg:
        effort = _json_cfg.get("reasoning_effort")
    effort_str = (effort or "high").lower()
    return REASONING_EFFORT_MAP.get(effort_str, "high")



def _normalizar_esfuerzo(valor) -> Optional[str]:
    """Pasa un esfuerzo ('Alto', 'high'...) a su valor canónico de la API.

    Devuelve None si no se reconoce, también con None o cadena vacía.
    """
    if not valor:
        return None
    return REASONING_EFFORT_MAP.get(str(valor).strip().lower())


def get_reasoning_effort_for_model(model_name: str, disable_thinking: bool = False,
                                   role: Optional[str] = None) -> str:
    """Calcula el reasoning_effort de un modelo. Prioridad: override del rol >
    `disable_thinking` > .env global > default del modelo.

    `reasoning_effort="none"` en `chat_completion` gana al rol.
    """
    role_effort = ((_normalizar_esfuerzo(_role_entry(role).get("reasoning"))
                    or _normalizar_esfuerzo(_ROLE_DEFAULT_REASONING.get(role))) if role else None)

    if role_effort is not None:
        efecto = role_effort
    elif disable_thinking:
        return "none"
    else:
        efecto = _normalizar_esfuerzo(os.getenv("NVIDIA_REASONING_EFFORT"))

    cfg = get_model_config(model_name)

    model_has_reasoning = cfg.has_reasoning or (efecto is not None and efecto != "none")

    if not model_has_reasoning:
        return None

    if efecto is not None:
        return efecto

    return cfg.default_effort

def current_model_supports_reasoning(role: Optional[str] = None) -> bool:
    """Indica si el modelo de un rol razonará en su próxima llamada.

    Con `role` mira el modelo y el esfuerzo de ese rol; sin él, los globales del .env.
    """
    try:
        model = get_model_for_role(role) if role else get_nvidia_model()

        # Un esfuerzo configurado explícitamente manda: decide en los dos
        # sentidos, incluido apagar el razonamiento de un modelo que sí razona.
        efecto = _normalizar_esfuerzo(_role_entry(role).get("reasoning")) if role else None
        if efecto is None:
            efecto = _normalizar_esfuerzo(os.getenv("NVIDIA_REASONING_EFFORT"))
        if efecto is not None:
            return efecto != "none"

        return has_reasoning_support(model)
    except Exception:
        return True



def get_web_turn_timeout() -> float:
    """Segundos de espera para la acción de un turno de navegación.

    Con razonamiento alto, decenas de segundos. Incluye el reintento de api_client.
    Se ajusta con WEB_TURN_TIMEOUT en .env.
    """
    valor = os.getenv("WEB_TURN_TIMEOUT")
    if valor:
        try:
            return float(valor)
        except ValueError:
            pass
    return 240.0


def get_nvidia_max_context(model_name: str = None, role: Optional[str] = None) -> int:
    """Contexto efectivo: override del rol > global del .env > ventana real.

    Los dos primeros se acotan a la ventana real si el modelo está en el registro;
    fuera de él, manda el valor a mano.
    """
    if not model_name:
        model_name = get_model_for_role(role) if role else get_nvidia_model()

    ventana = get_model_context_window(model_name)
    acotar = model_name in MODEL_REGISTRY

    def _resolver(valor) -> Optional[int]:
        try:
            n = int(str(valor).strip())
        except (TypeError, ValueError):
            return None
        if n <= 0:
            return None
        return max(1024, min(n, ventana)) if acotar else n

    if role:
        propio = _resolver(_role_entry(role).get("context"))
        if propio:
            return propio

    global_env = _resolver(os.getenv("NVIDIA_MAX_CONTEXT"))
    if global_env:
        return global_env

    return ventana

def get_role_overrides(role: Optional[str]) -> dict:
    """Valores fijados a mano para un rol en Ajustes, sin defaults ni fallbacks.
    Distingue un override de un valor heredado; la GUI lo muestra.
    """
    entry = _role_entry(role)
    return {
        "reasoning": entry.get("reasoning"),
        "context": entry.get("context"),
    }

def estimate_tokens(messages_list) -> int:
    """Estimación rápida de tokens de un texto o una lista de mensajes.

    Es la única cuenta cuando no hay `usage`. Incluye los `tool_calls` serializados:
    sin ellos api_client reparte mal entrada y salida.
    """
    if not messages_list:
        return 0
    if isinstance(messages_list, str):
        return int(len(messages_list) / 3.3)
    total_chars = 0
    for msg in messages_list:
        if not isinstance(msg, dict):
            total_chars += len(str(msg))
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    total_chars += len(str(block.get("text") or ""))
                    if block.get("type") == "image_url":
                        total_chars += 5000  # ~1.500 tokens de visión por imagen; pueden quedar varias.
                elif isinstance(block, str):
                    total_chars += len(block)
        tool_calls = msg.get("tool_calls")
        if tool_calls:
            try:
                total_chars += len(json.dumps(tool_calls, ensure_ascii=False, default=str))
            except Exception:
                total_chars += len(str(tool_calls))
    # 3.3 caracteres por token en promedio (estimación conservadora para español y código)
    return int(total_chars / 3.3)

def get_opencode_json() -> dict:
    """Devuelve el opencode.json o openatlas.json que encontró el arranque (`_json_cfg`),
    o {} si no hubo. Se relee solo si cambia.

    Todos los lectores de límites usan este fichero: apagar `_json_cfg` los apaga todos.
    """
    ruta = _json_cfg.get("config_path") if _json_cfg else None
    if not ruta:
        return {}
    try:
        config = _json_leido(ruta)
    except OSError:
        return {}  # Fichero borrado tras el arranque: como si no existiera
    return config if isinstance(config, dict) else {}

def get_opencode_model_limits(model_name: str) -> dict:
    """Límites personalizados del modelo en opencode.json o openatlas.json: diccionario con
    'context', 'input' y 'output' si existen.
    """
    try:
        config = get_opencode_json()
        if config:
            models_cfg = config.get("models", {})
            resolved_limits = {}
            for name, val in models_cfg.items():
                if name.lower() in model_name.lower() or model_name.lower() in name.lower():
                    limit_node = val.get("limit", {})
                    if limit_node:
                        if "context" in limit_node:
                            resolved_limits["context"] = int(limit_node["context"])
                        if "input" in limit_node:
                            resolved_limits["input"] = int(limit_node["input"])
                        if "output" in limit_node:
                            resolved_limits["output"] = int(limit_node["output"])
                        return resolved_limits
    except Exception as e:
        logger.warning(f"Error al leer límites de modelo desde la configuración: {e}")
    return {}

def get_opencode_compaction_reserved() -> int:
    """Obtiene el valor 'compaction.reserved' de opencode.json o openatlas.json si está configurado, si no None."""
    try:
        config = get_opencode_json()
        if config:
            return config.get("compaction", {}).get("reserved")
    except Exception as e:
        logger.warning(f"Error al leer compaction reserved de la configuración: {e}")
    return None

def get_global_output_token_max() -> Optional[int]:
    """Techo global de tokens de salida: OUTPUT_TOKEN_MAX del .env o `output_token_max` de
    opencode.json; None si no está. Con None, cada modelo usa su max_output_tokens.
    """
    env_limit = os.getenv("OUTPUT_TOKEN_MAX")
    if env_limit:
        try:
            return int(env_limit)
        except ValueError:
            pass
    try:
        config = get_opencode_json()
        if config:
            val = config.get("output_token_max")
            if val is not None:
                return int(val)
    except Exception:
        pass
    return None  # Sin techo global → cada modelo usa su propio límite
