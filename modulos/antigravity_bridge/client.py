"""Cliente de streaming de Google Antigravity: emite el pensamiento y la respuesta según llegan."""
import sys
import re
import uuid
import json
import time
import asyncio
import threading

# Último relevo de modelo: {de, a, motivo, t}. Lo lee el conversacional para avisar.
ULTIMO_RELEVO: dict = {}
# Relevos por petición, con el `rol` de quien pidió.
# `ULTIMO_RELEVO` puede ser de otra petición: no sirve para avisar del turno.
RELEVOS_RECIENTES: list = []
_RELEVOS_QUE_SE_GUARDAN = 20
# Última respuesta por rol: {rol: {"modelo", "elegido", "indice", "motivo", "t"}}. Solo para
# mostrar: un 200 del elegido la pisa con `indice` 0.
ULTIMA_RESPUESTA: dict = {}
import platform
import requests
import aiohttp
import logging
from typing import AsyncGenerator, Generator, Optional, Tuple, List, Dict, Any

logger = logging.getLogger("AntigravityClient")

try:
    from .oauth_auth import obtener_access_token_valido, rotar_cuenta_siguiente
except (ImportError, ValueError):
    from pathlib import Path
    _raiz = Path(__file__).resolve().parent.parent.parent
    if str(_raiz) not in sys.path:
        sys.path.insert(0, str(_raiz))
    from modulos.antigravity_bridge.oauth_auth import obtener_access_token_valido, rotar_cuenta_siguiente

ENDPOINTS = [
    "https://daily-cloudcode-pa.googleapis.com",
    "https://daily-cloudcode-pa.sandbox.googleapis.com",
]

# Endpoint de las cuentas con condiciones de Google Cloud (`usesGcpTos`). Fuera de la rotación:
# `endpoints_de_la_cuenta` lo asigna o van los «daily».
ENDPOINT_GCP_TOS = "https://cloudcode-pa.googleapis.com"

# Resultado de `loadCodeAssist` por cuenta en este arranque: (usa_gcp_tos, hora). None si no
# contestó; se reintenta tras `_ESPERA_CONDICIONES_SEG`.
_CONDICIONES_PREGUNTADAS: Dict[str, Tuple[Optional[bool], float]] = {}
_ESPERA_CONDICIONES_SEG = 600.0


def endpoints_de_la_cuenta(cuenta: Optional[Dict[str, Any]]) -> List[str]:
    """Los endpoints que le tocan a una cuenta, en el orden en que se prueban (ver `ENDPOINT_GCP_TOS`)."""
    if (cuenta or {}).get("usa_gcp_tos") is True:
        return [ENDPOINT_GCP_TOS]
    return list(ENDPOINTS)


def condiciones_de_google(token: str, timeout: float = 5.0) -> Optional[bool]:
    """Si la cuenta tiene condiciones de Google Cloud, según `loadCodeAssist`.

    Devuelve True/False como el IDE (`r.paidTier?.usesGcpTos ?? false`) o None si no contesta
    nadie. No refresca ni escribe nada.
    """
    return probar_cuenta_nueva(token, timeout, generar=False)["usa_gcp_tos"]


def probar_cuenta_nueva(token: str, timeout: float = 4.0, generar: bool = True) -> Dict[str, Any]:
    """Prueba de vida de una cuenta vinculada: {"estado": "viva" | "deshabilitada" |
    "sin_respuesta", "usa_gcp_tos", "motivo"}.

    `loadCodeAssist` no detecta un bloqueo: solo la generación da el 403 TOS_VIOLATION.
    """
    cabeceras = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                 "User-Agent": CLI_USER_AGENT}
    dicho: Dict[str, Any] = {"estado": "sin_respuesta", "usa_gcp_tos": None, "motivo": ""}
    for endpoint in ENDPOINTS + [ENDPOINT_GCP_TOS]:
        try:
            r = requests.post(f"{endpoint}/v1internal:loadCodeAssist", headers=cabeceras, timeout=timeout,
                              json={"metadata": {"ideType": "ANTIGRAVITY", "pluginType": "GEMINI"}})
            if r.status_code != 200:
                motivo = _motivo_de_cuenta_deshabilitada(r.status_code, getattr(r, "text", "") or "")
                if motivo:
                    return {"estado": "deshabilitada", "usa_gcp_tos": None, "motivo": motivo}
                continue
            datos = r.json()
        except (requests.exceptions.RequestException, OSError, ValueError):
            continue
        nivel = (datos.get("paidTier") if isinstance(datos, dict) else None) or {}
        dicho = {"estado": "viva", "usa_gcp_tos": bool(nivel.get("usesGcpTos")) if isinstance(nivel, dict) else False,
                 "motivo": ""}
        break
    if not generar:
        return dicho
    return dict(probar_que_genera(token, dicho["usa_gcp_tos"]), usa_gcp_tos=dicho["usa_gcp_tos"])


# La prueba de vida tiene que generar: `loadCodeAssist` da 200 también a cuentas bloqueadas. Pide
# lo mínimo, por el camino del proxy.
MODELO_DE_LA_PRUEBA_DE_VIDA = "gemini-3.1-flash-lite"
PLAZO_DE_LA_PRUEBA_DE_VIDA_SEG = 8.0
# Plazo de la comprobación de capacidad; no es el de la prueba de vida, porque un modelo con
# capacidad puede tardar más de 8 s en las cabeceras.
PLAZO_DE_LA_PRUEBA_DE_CAPACIDAD_SEG = 30.0


def probar_que_genera(token: str, usa_gcp_tos: Optional[bool] = None,
                      plazo: float = PLAZO_DE_LA_PRUEBA_DE_VIDA_SEG,
                      modelo_exacto: Optional[str] = None, con_url: bool = False) -> Dict[str, Any]:
    """Generación mínima de la prueba de vida: {"estado": "viva" | "deshabilitada" | "por_verificar"
    | "sin_respuesta", "motivo"}. Solo el 403 de cuenta deshabilitada es bloqueo; el 429 no, la
    cuota es de la cuenta.
    """
    cliente = AntigravityClient()
    cliente._token_de_prueba, cliente._gcp_de_prueba = token, usa_gcp_tos
    fin = time.time() + max(0.5, float(plazo))
    if modelo_exacto:
        modelos = [modelo_exacto]
    else:
        # Solo se prueba el primer Gemini de la cadena tras el Flash-Lite. Probar toda la cadena
        # alargaría la prueba sin aportar nada.
        modelos = [MODELO_DE_LA_PRUEBA_DE_VIDA] + [m for m in PRIORIDAD_DE_RELEVO
                                                     if m.startswith("gemini") and m != MODELO_DE_LA_PRUEBA_DE_VIDA][:1]
    pensar, nivel = _nivel_para_probar(modelo_exacto) if modelo_exacto else (False, "none")
    dichos: List[str] = []
    ultimo_estado = 0
    for modelo in modelos:
        if fin - time.time() <= 0.2:
            break
        motivo, otro_modelo = "no contestó", False
        endpoints = endpoints_de_la_cuenta({"usa_gcp_tos": usa_gcp_tos})
        for n, _ in enumerate(endpoints):
            restante = fin - time.time()
            if restante <= 0.2:
                break
            # Con `modelo_exacto`, cada endpoint recibe su parte del tiempo restante: si uno
            # consumiera todo el plazo, el otro no llegaría a probarse.
            por_endpoint = restante / (len(endpoints) - n) if modelo_exacto else restante
            _, _, _, cabeceras, url, cuerpo = cliente._preparar_peticion(
                "hola", None, None, modelo, pensar, nivel, 1, 0.0, None, [modelo], renovacion=bool(modelo_exacto))
            try:
                r = requests.post(url, headers=cabeceras, json=cuerpo, stream=True, timeout=por_endpoint)
            except (requests.exceptions.RequestException, OSError) as e:
                motivo = f"sin red ({type(e).__name__})"
                cliente.rotar_endpoint_siguiente()
                continue
            try:
                estado = int(getattr(r, "status_code", 0) or 0)
                texto = "" if estado == 200 else str(getattr(r, "text", "") or "")
            except (requests.exceptions.RequestException, OSError, ValueError) as e:
                estado, texto = 0, type(e).__name__
            finally:
                # Con un 200 basta el estado: la respuesta no se lee y la conexión se cierra.
                cerrar = getattr(r, "close", None)
                if callable(cerrar):
                    cerrar()
            ultimo_estado = estado
            if estado == 200:
                return dict({"estado": "viva", "motivo": ""}, **({"http": 200} if modelo_exacto else {}))
            bloqueo = _motivo_de_cuenta_deshabilitada(estado, texto)
            if bloqueo:
                return dict({"estado": "deshabilitada", "motivo": bloqueo},
                            **({"http": estado} if modelo_exacto else {}))
            # Un error de verificación de Google es de la cuenta: no se prueba otro modelo.
            # Con `con_url` se pide la URL de verificación, solo si se va a guardar.
            verificar = _motivo_de_cuenta_por_verificar(estado, texto)
            if verificar:
                return dict({"estado": "por_verificar", "motivo": verificar["motivo"]},
                            **({"http": estado} if modelo_exacto else {}),
                            **({"_url": verificar["url"]} if con_url else {}))
            motivo = f"HTTP {estado}" + (f" ({_texto_limpio(_lo_que_dijo_google(texto), 70)})" if texto else "")
            if estado in (400, 403, 404):
                # Un 400, 403 o 404 apunta al modelo: se prueba el siguiente. Solo la capacidad
                # cambia de endpoint; un 429 no, la cuota es de la cuenta.
                otro_modelo = True
                break
            if estado == 429 or _clase_de_fallo(estado, texto) != "capacidad":
                break
            cliente.rotar_endpoint_siguiente()
        dichos.append(f"al generar con {modelo}: {motivo}")
        if not otro_modelo:
            break
    fuera = {"estado": "sin_respuesta", "motivo": _texto_limpio("; ".join(dichos) or "no contestó al generar", 240)}
    if modelo_exacto:
        fuera["http"] = ultimo_estado
    return fuera


def probar_cuenta_guardada(cuenta_id: str, modelo: Optional[str] = None) -> Dict[str, Any]:
    """Genera lo mínimo con una cuenta guardada y la marca si Google la bloquea: {"estado",
    "motivo", "marcada"}.

    Sin `usa_gcp_tos` lo pregunta antes: los «daily» dan errores ajenos al bloqueo.
    """
    from .oauth_auth import (anotar_en_la_cuenta, cargar_archivo_tokens, esta_deshabilitada,
                             marcar_cuenta_deshabilitada, quitar_sin_capacidad, marcar_por_verificar,
                             quitar_por_verificar, esta_por_verificar)
    cuenta = (cargar_archivo_tokens().get("cuentas") or {}).get(cuenta_id)
    if not isinstance(cuenta, dict) or esta_deshabilitada(cuenta):
        return {"estado": "sin_respuesta", "motivo": "no está vinculada, o ya está apartada", "marcada": False}
    try:
        token = obtener_access_token_valido(cuenta_id=cuenta_id)
    except Exception as e:
        # Sin sesión, o sin red al refrescar el token, la cuenta queda sin comprobar, como con un
        # 429.
        return {"estado": "sin_respuesta", "motivo": f"sin token ({type(e).__name__})", "marcada": False}
    gcp = cuenta.get("usa_gcp_tos")
    if gcp is None:
        gcp = condiciones_de_google(token, timeout=4.0)
        if gcp is not None:
            try:
                anotar_en_la_cuenta(cuenta_id, usa_gcp_tos=gcp)
            except Exception:
                # Guardar `usa_gcp_tos` sirve para la próxima vez; esta prueba ya lo usa.
                pass
    dicho = (probar_que_genera(token, gcp, plazo=PLAZO_DE_LA_PRUEBA_DE_CAPACIDAD_SEG, modelo_exacto=modelo,
                               con_url=True) if modelo
             else probar_que_genera(token, gcp, con_url=True))
    url = dicho.pop("_url", "")
    dicho["marcada"] = bool(dicho["estado"] == "deshabilitada"
                            and marcar_cuenta_deshabilitada(cuenta_id, dicho["motivo"]))
    dicho["por_verificar"] = dicho["estado"] == "por_verificar"
    dicho["por_verificar_nueva"] = bool(dicho["por_verificar"] and marcar_por_verificar(cuenta_id, dicho["motivo"], url))
    dicho["verificada"] = bool(dicho["estado"] == "viva" and esta_por_verificar(cuenta)
                               and quitar_por_verificar(cuenta_id))
    if modelo:
        dicho["desapuntada"] = bool(dicho["estado"] == "viva" and quitar_sin_capacidad(cuenta_id, modelo))
        if dicho.get("http") == 429:
            _apuntar_sin_cuota(cuenta_id, modelo=modelo)
    return dicho

DEFAULT_PROJECT_ID = "aicode-consumers"


def _so_y_arquitectura() -> Tuple[str, str]:
    """Sistema y arquitectura tal como los escribe el cliente oficial en su User-Agent: `win32` pasa
    a `windows` y `x64` a `amd64`.
    """
    so = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    maquina = (platform.machine() or "").lower()
    arquitectura = {"x86_64": "amd64", "amd64": "amd64", "x64": "amd64", "aarch64": "arm64",
                    "arm64": "arm64", "i386": "386", "i686": "386", "x86": "386"}.get(maquina, maquina or "amd64")
    return so, arquitectura


# Google filtra `fetchAvailableModels` por la versión del User-Agent; una versión vieja da menos
# modelos. El `cl` no influye.
CLI_VERSION = "1.4.12"
CLI_CL = "1007378935"
CLI_USER_AGENT = (
    "antigravity/cli/{v} (aidev_client; os_type={so}; arch={arq}; cl={cl}; auth_method=consumer)".format(
        v=CLI_VERSION, so=_so_y_arquitectura()[0], arq=_so_y_arquitectura()[1], cl=CLI_CL)
)

# Modelos retirados por Google; siguen en el catálogo para no romper a quien los tenga elegidos. Un
# 404 o un texto fijo de aviso no es respuesta.
MODELOS_RETIRADOS = ("gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.1-pro", "gemini-pro-agent",
                     "gemini-3.5-flash-low", "gemini-3.5-flash-extra-low", "gemini-3-flash-agent",
                     "gemini-3.8-flash-low", "gemini-3.8-flash-medium", "gemini-3.8-flash-high")

# Los 3.8 Flash low/medium/high ya no existen. Se sirven con el tiered: con topes cortos, Hydrogen
# sale vacío. Un 404 debe relevar a otro.
SUCESOR_DEL_3_8 = "gemini-3.8-flash-tiered"


def _nivel_de_hydrogen(m: str, lvl: Optional[str]) -> Tuple[str, str]:
    """Devuelve (nombre de backend, nivel) de un «Gemini 4 Hydrogen».

    El nivel va en el nombre (`-low`…`-xhigh`) y cambia cuánto piensa. `-xhigh` no tiene
    `thinking_level` propio: se pide «high».
    """
    if "tiered" in m or "sonar" in m:
        return m, lvl or ("low" if "sonar" in m else "high")
    del_nombre = next((n for n in ("xhigh", "high", "medium", "low") if m.endswith("-" + n)), None)
    if del_nombre == "xhigh" and lvl in (None, "high"):
        return "gemini-4-hydrogen-xhigh", "high"
    if lvl:
        return f"gemini-4-hydrogen-{lvl}", lvl
    nivel = del_nombre or "high"
    return f"gemini-4-hydrogen-{nivel}", nivel


def resolver_nombre_backend(model: str, override_level: Optional[str] = None) -> Tuple[str, str, bool]:
    """Mapea el modelo al identificador del backend, su nivel de pensamiento y si acepta
    `thinkingConfig`. Retorna (backend_model, thinking_level, accepts_thinking_config).
    """
    m = model.lower().strip()
    ov = (override_level or "").strip().lower()

    if ov in ("none", "off", "0", "false"):
        accepts_cfg = False
    else:
        accepts_cfg = True

    lvl = ov if ov in ("low", "medium", "high") else None

    # Gemini 3.8 Flash «tiered», el que usa el IDE. Por defecto piensa alto. Debe ir antes que el
    # 3.8 normal, que lo atraparía.
    if "3.8-flash-tiered" in m:
        return "gemini-3.8-flash-tiered", lvl or "high", accepts_cfg

    # «Gemini 4 Hydrogen»: lo que Google ofrece en lugar del 3.8 Flash, con el nivel
    # en el nombre (ver `_nivel_de_hydrogen`).
    if "gemini-4-hydrogen" in m:
        nombre, nivel = _nivel_de_hydrogen(m, lvl)
        return nombre, nivel, accepts_cfg

    # Nombres que la cuenta puede no tener (404). No caen en una regla general:
    # `claude-sonnet-5-5-high` no es `claude-sonnet`.
    if "gemini-4-argon" in m:
        return (f"gemini-4-argon-{lvl}" if lvl else m), lvl or ("low" if "low" in m else "high" if "high" in m else "medium"), accepts_cfg
    if "claude-opus-5-5" in m or "claude-sonnet-5-5" in m:
        familia = "claude-opus-5-5" if "opus" in m else "claude-sonnet-5-5"
        return (f"{familia}-{lvl}" if lvl else m), lvl or "high", False
    if "3.8-flash-lite" in m:
        return "gemini-3.8-flash-lite", lvl or ("medium" if "medium" in m else "high" if "high" in m else "low"), accepts_cfg

    # Gemini 3.8 Flash, retirado por Google. Se sirve con el tiered (`SUCESOR_DEL_3_8`),
    # conservando el nivel pedido.
    if "gemini-3.8" in m or "3.8-flash" in m:
        target_lvl = lvl or ("low" if "low" in m else "medium" if "medium" in m else "high")
        return SUCESOR_DEL_3_8, target_lvl, accepts_cfg

    # Gemini 3.7 y 3.6 Flash, retirados. Se sirven con el tiered (`SUCESOR_DEL_3_8`) y
    # conservan su nivel: medium si el nombre no indica otro.
    if "gemini-3.7" in m or "3.7-flash" in m or "gemini-3.6" in m or "3.6-flash" in m:
        target_lvl = lvl or ("low" if "low" in m else "high" if "high" in m else "medium")
        return SUCESOR_DEL_3_8, target_lvl, accepts_cfg

    # Gemini 3.1 Pro, retirado. Se sirve con el tiered (`SUCESOR_DEL_3_8`), con el mismo
    # nivel; sin nivel en el nombre, low.
    if "gemini-3.1-pro" in m:
        target_lvl = lvl or ("high" if "high" in m else "low")
        return SUCESOR_DEL_3_8, target_lvl, accepts_cfg

    # Claude Models (Anthropic Thinking en Google Cloud Code requiere thinking_budget)
    if "claude-opus" in m:
        target_lvl = lvl or "high"
        return "claude-opus-4-6-thinking", target_lvl, accepts_cfg
    if "claude-sonnet" in m:
        target_lvl = lvl or "high"
        return "claude-sonnet-4-6", target_lvl, False

    # GPT-OSS 120B (razonamiento nativo sin thinkingConfig)
    if "gpt-oss" in m:
        return "gpt-oss-120b-medium", "medium", False

    # Gemini 3.5 Flash-Lite, que piensa como el 3.1 Flash-Lite. Debe ir antes de la regla de
    # «gemini-3.5», que lo tomaría por un modelo retirado.
    if "3.5-flash-lite" in m:
        return "gemini-3.5-flash-lite", lvl or ("medium" if "medium" in m else "high" if "high" in m else "low"), accepts_cfg

    # Gemini 3.5 Flash (low / extra-low) está retirado: Google responde 200 con un texto de aviso.
    # Se sirve con el sucesor del 3.8 (`SUCESOR_DEL_3_8`).
    if "gemini-3.5" in m or "3.5-flash" in m:
        target_lvl = lvl or ("medium" if "medium" in m else "low")
        return SUCESOR_DEL_3_8, target_lvl, accepts_cfg

    # Modelos especializados: Imagen y Flash-Lite
    if "flash-image" in m or "3.1-flash-image" in m:
        return "gemini-3.1-flash-image", "low", False
    if "flash-lite" in m or "3.1-flash-lite" in m:
        target_lvl = lvl or ("low" if "low" in m else "medium" if "medium" in m else "low")
        return "gemini-3.1-flash-lite", target_lvl, accepts_cfg

    # Modelos agentes y legados
    if "gemini-pro-agent" in m:
        # gemini-pro-agent está retirado (Google responde 404). Se sirve con `SUCESOR_DEL_3_8`.
        return SUCESOR_DEL_3_8, lvl or "high", accepts_cfg
    if "gemini-3-flash" in m:
        # «gemini-3-flash-agent» está retirado: responde 200 con un texto fijo. «gemini-3-flash»
        # sigue vigente (`commandModelIds`).
        return "gemini-3-flash", lvl or "high", accepts_cfg
    if "gemini-2.5-pro" in m or "2.5-pro" in m:
        # "gemini-2.5-pro" va con su nombre de Google. Techo de salida 65.535; aquí 32.768.
        # Sin `thinkingConfig`: piensa por `thinkingBudget: 1024`.
        return "gemini-2.5-pro", lvl or "high", False
    if "gemini-2.5-flash" in m or "2.5-flash" in m:
        return "gemini-3.1-flash-lite", "low", accepts_cfg

    return m, lvl or "high", accepts_cfg


def resolver_limites_modelo(model: str) -> Tuple[int, int]:
    """Devuelve (context_window, max_output_tokens) del backend: 1,048,576 / 65,536 en Gemini 3.8 y
    3 Flash; 1,048,576 / 32,768 en 2.5 Pro.

    El 3.1 Flash-Lite se queda en 8,192 de salida aunque admita 65,535.
    """
    m = resolver_nombre_backend(model)[0]
    if "flash-image" in m:
        return 65_536, 65_536
    elif "3.5-flash-lite" in m:
        return 1_048_576, 65_535
    elif "flash-lite" in m:
        return 1_048_576, 8_192
    elif "gemini-2.5" in m or "2.5" in m:
        return 1_048_576, 32_768
    elif "gemini" in m:
        return 1_048_576, 65_536
    elif "claude" in m:
        return 250_000, 64_000
    elif "gpt-oss" in m:
        return 131_072, 32_768
    return 131_072, 16_384


def _piensa_siempre(backend_model: str) -> bool:
    """Indica si el modelo de backend piensa siempre (3.8 Flash, Hydrogen, 3 Flash). Sin
    `thinkingConfig` piensan mucho, así que «ninguno» se les pide como `low`.
    """
    return bool(re.fullmatch(r"gemini-3\.8-flash-(?:low|medium|high|tiered)|gemini-4-hydrogen-[a-z-]+|gemini-3-flash",
                             str(backend_model or "").lower()))


# Motivos por los que una respuesta sin texto no es silencio: el tope de tokens o un bloqueo.
_FIN_QUE_NO_ES_SILENCIO = frozenset({"MAX_TOKENS", "SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII",
                                     "IMAGE_SAFETY", "LANGUAGE"})

# El modelo elegido va siempre primero, luego `PRIORIDAD_DE_RELEVO`. Sin `thinking_level`, el nivel
# es alto si el modelo piensa y lo mínimo si no.
PRIORIDAD_DE_RELEVO = (SUCESOR_DEL_3_8, "gemini-3-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite")


def _puesto_en_el_relevo(nombre: str) -> int:
    """Posición en `PRIORIDAD_DE_RELEVO` del modelo de backend que contesta; -1 si no está (elegido
    a mano, como Hydrogen, o retirado).
    """
    contesta = resolver_nombre_backend(str(nombre or ""))[0]
    return next((i for i, m in enumerate(PRIORIDAD_DE_RELEVO) if resolver_nombre_backend(m)[0] == contesta), -1)


def razona_menos(de: str, a: str) -> bool:
    """Indica si `a` razona menos que `de`, según el puesto en la cadena de relevo."""
    return _puesto_en_el_relevo(a) > _puesto_en_el_relevo(de)


class CadenaAgotada(RuntimeError):
    """Cadena de relevo agotada: se recorrió entera o pasó `PLAZO_DE_LA_CADENA_SEG`. No se
    reintenta; el mensaje conserva el código de Google del último fallo.
    """
    cadena_agotada = True


class _SinCabeceras(asyncio.TimeoutError):
    """Google no envió las cabeceras dentro del plazo del intento."""


# Plazo para que algún modelo empiece a contestar. Debe quedar bajo los 120 s que espera
# `core/api_client`, o un reintento repetiría la cadena.
PLAZO_DE_LA_CADENA_SEG = 90.0
_MARGEN_ANTES_DE_QUIEN_LLAMA_SEG = 30.0
# Tras un trozo, la cadena tiene `PLAZO_TRAS_UN_TROZO_SEG`: el silencio que tolera el stream
# (`_SILENCIO_MAX_STREAM`, 45 s) menos 10 s.
PLAZO_TRAS_UN_TROZO_SEG = 35.0
# Tiempo mínimo para que un intento empiece a contestar, reservado a cada modelo detrás del
# elegido: los callados no agotan la cadena.
_PLAZO_MINIMO_DE_CABECERAS_SEG = 8.0
# Por debajo de este plazo no se empieza otro intento: se lanza `CadenaAgotada`.
_MINIMO_PARA_UN_INTENTO_SEG = 1.0


def _plazo_de_la_cadena_para(plazo_de_quien_llama: Optional[float]) -> float:
    """Duración máxima de la cadena en segundos: `plazo_de_quien_llama` (cabecera «X-Atlas-Plazo»)
    o, sin ese dato, `PLAZO_DE_LA_CADENA_SEG`.
    """
    try:
        plazo = float(plazo_de_quien_llama) if plazo_de_quien_llama is not None else 0.0
    except (TypeError, ValueError):
        plazo = 0.0
    if plazo <= 0:
        return PLAZO_DE_LA_CADENA_SEG
    return max(10.0, plazo - _MARGEN_ANTES_DE_QUIEN_LLAMA_SEG)
# Espera a que Google empiece a contestar. Un prompt grande tarda más: suma
# `_PLAZO_DE_CABECERAS_POR_100K_SEG` por cada 100.000 tokens.
PLAZO_DE_CABECERAS_SEG = 30.0
_PLAZO_DE_CABECERAS_POR_100K_SEG = 15.0


def _plazo_de_cabeceras(cuerpo: Any) -> float:
    """`PLAZO_DE_CABECERAS_SEG` más lo que le toca por su tamaño a la petición (≈ 4 caracteres por token)."""
    try:
        tokens = len(json.dumps(cuerpo, ensure_ascii=False)) / 4.0
    except (TypeError, ValueError):
        tokens = 0.0
    return PLAZO_DE_CABECERAS_SEG + _PLAZO_DE_CABECERAS_POR_100K_SEG * tokens / 100_000.0


def _plazo_del_intento(por_tamano: float, queda: float, restantes: int, elegido: bool, escala: float) -> float:
    """Plazo de cabeceras de un intento: `por_tamano` escalado por `escala`.

    El elegido lo usa si deja `_PLAZO_MINIMO_DE_CABECERAS_SEG` a cada modelo de detrás; un
    relevo, su parte de lo que queda.
    """
    base = por_tamano * max(1.0, escala)
    minimo = _PLAZO_MINIMO_DE_CABECERAS_SEG
    detras = max(0, restantes - 1)
    if elegido:
        plazo = min(base, max(minimo, queda - detras * minimo))
    else:
        plazo = min(base, max(minimo, queda / max(1, restantes)))
    return max(0.0, min(plazo, queda))


class _ConPlazoDeCabeceras:
    """Tope solo para la primera espera de una petición aiohttp; al pasarlo lanza `_SinCabeceras`.
    No cubre los trozos: aiohttp usa el mismo `sock_read` y el modelo puede callar al pensar.
    """

    def __init__(self, peticion: Any, plazo: Optional[float]):
        self._peticion, self._plazo = peticion, plazo

    async def __aenter__(self):
        tarea = asyncio.ensure_future(self._peticion.__aenter__())
        try:
            hecho, _ = await asyncio.wait({tarea}, timeout=self._plazo)
        except BaseException:
            # Quien pidió se fue (el proxy cancela su tarea): la petición a Google se cancela con ella.
            tarea.cancel()
            raise
        if not hecho:
            tarea.cancel()
            try:
                await tarea
            except (asyncio.CancelledError, Exception):
                pass
            raise _SinCabeceras(f"Google no empezó a contestar en {self._plazo:.0f} s")
        return tarea.result()

    async def __aexit__(self, *exc):
        return await self._peticion.__aexit__(*exc)


# Marcas de falta de cuota por (cuenta, modelo). Duran hasta la hora de Google, con tope
# `_SIN_CUOTA_TOPE_SEG`; sin hora, `_SIN_CUOTA_RECUERDO_SEG`.
_SIN_CUOTA_HASTA: Dict[Tuple[str, str], float] = {}
# Instantes en que se apuntó cada marca (`_SIN_CUOTA_DESDE`, para el registro) y de la última
# comprobación (`_SIN_CUOTA_COMPROBADO`).
_SIN_CUOTA_DESDE: Dict[Tuple[str, str], float] = {}
_SIN_CUOTA_COMPROBADO: Dict[Tuple[str, str], float] = {}
_SIN_CUOTA_RECUERDO_SEG = 900.0
_SIN_CUOTA_TOPE_SEG = 7 * 24 * 3600.0
_SIN_CUOTA_COMPROBAR_CADA_SEG = 900.0
_TODA_LA_CUENTA = "*"


def _clave_sin_cuota(cuenta_id: Any, modelo: Optional[str]) -> Tuple[str, str]:
    return str(cuenta_id or ""), str(modelo or _TODA_LA_CUENTA)


def _apuntar_sin_cuota(cuenta_id: Optional[str], texto: str = "", modelo: Optional[str] = None) -> None:
    """Marca la cuenta sin cuota, y el modelo si se conoce, hasta lo que diga Google en `texto`, o
    15 min si no lo dice. Sin modelo, marca la cuenta entera.

    Escribe el fichero en un hilo aparte.
    """
    if not cuenta_id:
        return
    ahora = time.time()
    dice = _segundos_hasta_reinicio(texto)
    hasta = ahora + (min(dice, _SIN_CUOTA_TOPE_SEG) if dice else _SIN_CUOTA_RECUERDO_SEG)
    clave = _clave_sin_cuota(cuenta_id, modelo)
    if _SIN_CUOTA_HASTA.get(clave, 0.0) <= ahora:
        _SIN_CUOTA_DESDE[clave] = ahora
    _SIN_CUOTA_HASTA[clave] = max(_SIN_CUOTA_HASTA.get(clave, 0.0), hasta)
    # Un 429 cuenta como comprobación; la siguiente se hace tras `_SIN_CUOTA_COMPROBAR_CADA_SEG`.
    _SIN_CUOTA_COMPROBADO[clave] = ahora
    try:
        from .oauth_auth import anotar_sin_cuota
        anotar_sin_cuota(str(cuenta_id), clave[1], hasta)
    except Exception as e:
        # Se guarda para sobrevivir a un reinicio; la memoria del proceso ya lo sabe.
        logger.warning(f"⚠️ [Antigravity] No se pudo guardar hasta cuándo no tiene cuota una cuenta "
                       f"({type(e).__name__}).")


def _hasta_sin_cuota(cuenta_id: Optional[str], fila: Any = None, modelo: Optional[str] = None) -> Tuple[float, float]:
    """Devuelve (hasta, desde) de la falta de cuota conocida de la cuenta para el modelo (o la
    entera), de este proceso o de `fila`; (0, 0) si no hay nada.
    """
    ahora = time.time()
    mejor = (0.0, 0.0)
    for clave in {_clave_sin_cuota(cuenta_id, modelo), _clave_sin_cuota(cuenta_id, None)}:
        hasta = _SIN_CUOTA_HASTA.get(clave, 0.0)
        if hasta > max(ahora, mejor[0]):
            mejor = (hasta, _SIN_CUOTA_DESDE.get(clave, 0.0))
    if fila is not None:
        from .oauth_auth import sin_cuota_por_modelo_de
        for m, v in sin_cuota_por_modelo_de(fila).items():
            if m in (str(modelo or _TODA_LA_CUENTA), _TODA_LA_CUENTA) and v["hasta"] > max(ahora, mejor[0]):
                mejor = (v["hasta"], v["desde"])
    return mejor


def _sin_cuota_ahora(cuenta_id: Optional[str], fila: Any = None, modelo: Optional[str] = None) -> bool:
    """Indica si se sabe que la cuenta no tiene cuota ahora. Con `modelo`, solo para ese modelo; sin
    él, la cuenta entera.

    Mira este proceso y `fila` (de `listar_cuentas` o del fichero).
    """
    if modelo is not None:
        return _hasta_sin_cuota(cuenta_id, fila, modelo)[0] > 0
    if _hasta_sin_cuota(cuenta_id, fila, None)[0] > 0:
        return True
    cadena = _modelos_de_la_cadena()
    if cadena and all(_hasta_sin_cuota(cuenta_id, None, m)[0] > 0 for m in cadena):
        return True
    if fila is None:
        return False
    from .oauth_auth import sin_cuota_hasta_de
    return sin_cuota_hasta_de(fila) > time.time()


def _con_cuota_otra_vez(cuenta_id: Optional[str], guardada: bool, modelo: Optional[str] = None) -> None:
    """Un 200 borra la falta de cuota de ese modelo y la de cuenta entera; no dice nada de otros
    modelos.

    `guardada`: si había algo en el fichero, se quita en un hilo.
    """
    if not cuenta_id:
        return
    for clave in {_clave_sin_cuota(cuenta_id, modelo), _clave_sin_cuota(cuenta_id, None)}:
        _SIN_CUOTA_HASTA.pop(clave, None)
        _SIN_CUOTA_DESDE.pop(clave, None)
        _SIN_CUOTA_COMPROBADO.pop(clave, None)
    if guardada:
        try:
            from .oauth_auth import anotar_sin_cuota
            anotar_sin_cuota(str(cuenta_id), modelo or _TODA_LA_CUENTA, None)
        except Exception:
            # Si no se pudo, la marca caduca sola a su hora.
            pass


def olvidar_sin_cuota_por_lectura(cuenta_id: str, modelos: Dict[str, Any]) -> List[str]:
    """Borra la marca de los modelos que `fetchAvailableModels` dice que tienen cuota; devuelve los
    desapuntados.

    `modelos` es {modelo: fracción}. Escribe el fichero en un hilo.
    """
    quitados = []
    try:
        from .oauth_auth import cargar_archivo_tokens, sin_cuota_por_modelo_de
        guardadas = sin_cuota_por_modelo_de((cargar_archivo_tokens().get("cuentas") or {}).get(cuenta_id))
    except Exception:
        guardadas = {}
    for modelo, fraccion in (modelos or {}).items():
        if not isinstance(fraccion, (int, float)) or isinstance(fraccion, bool) or fraccion <= 0:
            continue
        if _clave_sin_cuota(cuenta_id, modelo) in _SIN_CUOTA_HASTA or modelo in guardadas:
            _con_cuota_otra_vez(cuenta_id, modelo in guardadas, modelo)
            quitados.append(str(modelo))
    return quitados


def se_sabe_sin_cuota(modelo: str) -> bool:
    """Indica si ninguna cuenta usable tiene cuota para ese modelo, según lo apuntado; no va a la
    red. Lo usa la renovación de caché.
    """
    try:
        from .oauth_auth import listar_cuentas, esta_apartada
        filas = [f for f in listar_cuentas() if isinstance(f, dict) and f.get("id") and not esta_apartada(f)]
    except Exception:
        return False
    return bool(filas) and all(_hasta_sin_cuota(str(f["id"]), f, modelo)[0] > 0 for f in filas)


def _modelos_de_la_cadena() -> List[str]:
    """Devuelve los modelos que se piden con una cuenta, en orden: el elegido del conversacional y
    el relevo, sin repetir. Si todos están sin cuota, la cuenta entera lo está.
    """
    cadena: List[str] = []
    for nombre in [_ELEGIDO_QUE_MANDA.get("conversational")] + list(PRIORIDAD_DE_RELEVO):
        if not nombre:
            continue
        backend = resolver_nombre_backend(str(nombre))[0]
        if backend not in cadena:
            cadena.append(backend)
    return cadena


def _hora_utc(epoch: float) -> str:
    """Hora UTC para el registro, con fecha si hace falta.
    Atlas corre en UTC; la hora del usuario la pone el panel.
    """
    hoy = time.strftime("%d/%m", time.gmtime())
    dia = time.strftime("%d/%m", time.gmtime(epoch))
    return ("" if dia == hoy else dia + " ") + time.strftime("%H:%M UTC", time.gmtime(epoch))


# Avisos de cuenta apartada aún no dichos: van en `RELEVOS_RECIENTES` con `tipo: "cuenta"`; los
# dice `_avisar_si_hubo_relevo`.
def _anotar_cuenta_apartada(cuenta: str, motivo: str, desde: Any, rol: Optional[str]) -> None:
    from .oauth_auth import correo_tapado
    # La cuenta completa se guarda solo en memoria; lo que se muestra va tapado.
    RELEVOS_RECIENTES.append({"tipo": "cuenta", "cuenta": cuenta, "de": correo_tapado(cuenta), "a": None,
                              "motivo": motivo, "episodio": desde, "t": time.time(), "contesto": False, "rol": rol})
    del RELEVOS_RECIENTES[:-_RELEVOS_QUE_SE_GUARDAN]


def _cuenta_contesta(cuenta: Optional[str]) -> None:
    """Una petición contestó con `cuenta`: los avisos de cuenta apartada pendientes dicen con cuál se sigue."""
    if not cuenta:
        return
    pendientes = [r for r in RELEVOS_RECIENTES
                  if r.get("tipo") == "cuenta" and not r.get("contesto") and r.get("cuenta") != cuenta]
    if not pendientes:
        return
    from .oauth_auth import correo_tapado
    for r in pendientes:
        r["a"], r["contesto"] = correo_tapado(cuenta), True


def _fallo_de_cuenta_sin_conocer(estado: int, backend_model: str) -> bool:
    """Indica si un fallo desconocido puede ser de la cuenta: un 401, o un 403 que no sea TOS ni
    verificación (ya apartados antes). Un 400 nunca lo es; un 403 de modelo fuera del plan es del
    modelo.
    """
    de_terceros = any(f in str(backend_model or "").lower() for f in ("claude", "gpt-oss"))
    return estado == 401 or (estado == 403 and not de_terceros)


# Cuentas sin capacidad por (cuenta, modelo), guardadas en antigravity_tokens.json. El último de la
# cadena siempre se prueba con alguna cuenta.

# El modelo elegido del conversacional (nombre de backend) decide la cuenta activa; otro rol no la
# cambia, o turno y córtex se la quitarían.
_ELEGIDO_QUE_MANDA: Dict[str, str] = {}


class _SinCapacidadSabida(RuntimeError):
    """Ninguna cuenta puede pedir este modelo con capacidad, según lo apuntado: se pasa al siguiente
    sin mandar nada. Lo lanza `_preparar_peticion`; lo recogen los `stream_generate_*`.
    """

    def __init__(self, backend: str, cadena: List[str]):
        super().__init__(f"ninguna cuenta con capacidad apuntada para {backend}")
        self.backend, self.cadena = backend, cadena


class RenovacionDistinta(RuntimeError):
    """Renovación de caché cuyo cuerpo no coincide con el de la petición del turno, así que no se
    manda. La recoge `core/cache_del_prompt.renovar`.
    """
    renovacion_distinta = True


def _huella_de_cache(body: Dict[str, Any]) -> str:
    """Huella sha1 corta de lo que decide el reaprovechamiento de caché: modelo, mensajes, sistema,
    herramientas y `thinkingConfig`. No incluye tope de salida, proyecto ni `requestId`.
    """
    import hashlib
    req = (body or {}).get("request") or {}
    clave = {"model": (body or {}).get("model"), "contents": req.get("contents"),
             "systemInstruction": req.get("systemInstruction"), "tools": req.get("tools"),
             "thinkingConfig": (req.get("generationConfig") or {}).get("thinkingConfig")}
    return hashlib.sha1(json.dumps(clave, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


class _SinCuotaSabida(_SinCapacidadSabida):
    """Ninguna cuenta puede pedir este modelo con cuota, según lo apuntado: se pasa al siguiente sin
    mandar nada. Hereda de `_SinCapacidadSabida`: quien la recoge recoge también esta. Trae
    `hasta` y `desde`.
    """

    def __init__(self, backend: str, cadena: List[str], hasta: float = 0.0, desde: float = 0.0):
        super().__init__(backend, cadena)
        self.hasta, self.desde = hasta, desde


def _apuntado_para(fila: Any, backend: str) -> bool:
    """Indica si la fila de `listar_cuentas` tiene el modelo apuntado sin capacidad."""
    marcas = fila.get("sin_capacidad") if isinstance(fila, dict) else None
    return any(isinstance(s, dict) and s.get("modelo") == backend for s in (marcas or []))


def _hace(desde: Any) -> str:
    """Texto «hace N min» para el registro."""
    try:
        segundos = max(0.0, time.time() - float(desde))
    except (TypeError, ValueError):
        return "hace un rato"
    return f"hace {segundos / 60:.0f} min" if segundos >= 60 else f"hace {segundos:.0f} s"


def _nivel_para_probar(modelo: str) -> Tuple[bool, str]:
    """Devuelve (pensar, nivel) para la generación mínima del modelo.

    Un Hydrogen se pide con el nivel de su nombre. Los demás, «ninguno»; los que no saben no
    pensar, `low`.
    """
    m = str(modelo or "").lower()
    if m.startswith("gemini-4-hydrogen"):
        if m.endswith("-xhigh"):
            return True, "high"
        nivel = next((n for n in ("low", "medium", "high") if m.endswith("-" + n)), None)
        if nivel:
            return True, nivel
    return False, "none"


def construir_cadena_fallback(
    modelo_inicial: str,
    enable_thinking: bool = True,
    thinking_level: Optional[str] = None,
) -> List[str]:
    """Cadena de relevo desde el modelo elegido, sin repetirlo, por `PRIORIDAD_DE_RELEVO`. Ante
    falta de capacidad, prueba el mismo modelo con otras cuentas antes de relevar. El 3.8 de
    relevo usa el nivel pedido.
    """
    nivel = (thinking_level or "").lower()
    if nivel not in ("low", "medium", "high"):
        nivel = "high" if enable_thinking else "low"

    def _modelo_que_contesta(nombre: str) -> str:
        # Compara por el modelo que contesta, no por el nombre: un nombre retirado que sirve el 3.8
        # no se repite, y low/medium/high del 3.8 cuentan como uno.
        b = resolver_nombre_backend(nombre)[0].lower()
        return "gemini-3.8-flash" if re.fullmatch(r"gemini-3\.8-flash-(?:low|medium|high)", b) else b

    cadena, vistos = [modelo_inicial], {_modelo_que_contesta(modelo_inicial)}
    for siguiente in PRIORIDAD_DE_RELEVO:
        siguiente = siguiente.replace("{nivel}", nivel)
        b = _modelo_que_contesta(siguiente)
        if b not in vistos:
            cadena.append(siguiente)
            vistos.add(b)
    return cadena


# Marcas de capacidad del servidor de Google, no de cuota de la cuenta. Las leen también las
# imágenes: una sola lista para que no se separen.
_MARCAS_DE_CAPACIDAD = ("MODEL_CAPACITY_EXHAUSTED", "No capacity available", "PREFILL_QUEUE_OVERLOADED",
                        "PREFILL_QUEUE_PREEMPTED")


def _clase_de_fallo(estado: int, texto: str) -> str:
    """Un no-200 de Google es "capacidad", "cuota" u "otro".

    "capacidad": 503 MODEL_CAPACITY_EXHAUSTED, 500, 502, 504 y colas de prellenado; depende de la
    cuenta. "cuota": 429 y 503 sin motivo de capacidad.
    """
    if any(marca in texto for marca in _MARCAS_DE_CAPACIDAD):
        return "capacidad"
    # Un 500, 502 o 504 cuenta como capacidad: otro endpoint con la misma cuenta, luego el relevo.
    # La cuenta activa no cambia.
    if estado in (500, 502, 504):
        return "capacidad"
    if estado in (429, 503) or "RESOURCE_EXHAUSTED" in texto or "UNAVAILABLE" in texto:
        return "cuota"
    return "otro"


def _motivo_de_cuenta_deshabilitada(estado: int, texto: str) -> Optional[str]:
    """Motivo corto si Google dice que la cuenta está deshabilitada (403 PERMISSION_DENIED, `reason`
    "TOS_VIOLATION"); si no, None. Un 403 de modelo fuera del plan no es esto.
    """
    texto = str(texto or "")
    if estado != 403 or not ("TOS_VIOLATION" in texto or "has been disabled in this account" in texto.lower()):
        return None
    dicho = _lo_que_dijo_google(texto)
    return dicho if ("TOS_VIOLATION" in dicho or "TOS_VIOLATION" not in texto) else f"TOS_VIOLATION · {dicho}"


def _motivo_de_cuenta_por_verificar(estado: int, texto: str) -> Optional[Dict[str, str]]:
    """Devuelve {"motivo", "url"} si Google pide verificar la cuenta (403 PERMISSION_DENIED,
    `reason` "VALIDATION_REQUIRED"); si no, None.

    `url` lleva un token: no va a los registros.
    """
    texto = str(texto or "")
    if estado not in (401, 403) or ("VALIDATION_REQUIRED" not in texto and "verify your account" not in texto.lower()):
        return None
    por_su_razon, url = False, ""
    try:
        datos = json.loads(texto)
        if isinstance(datos, list) and datos:
            datos = datos[0]
        error = datos.get("error") if isinstance(datos, dict) else None
        for detalle in (error.get("details") or []) if isinstance(error, dict) else []:
            if isinstance(detalle, dict) and detalle.get("reason") == "VALIDATION_REQUIRED":
                por_su_razon = True
                meta = detalle.get("metadata") if isinstance(detalle.get("metadata"), dict) else {}
                url = str(meta.get("validation_url") or "")
                break
    except (ValueError, TypeError, AttributeError):
        pass
    if not por_su_razon and estado != 403:
        return None
    try:
        from urllib.parse import urlparse
        sitio = urlparse(url)
        de_google = sitio.scheme == "https" and (sitio.hostname or "").endswith(".google.com")
    except ValueError:
        de_google = False
    return {"motivo": f"VALIDATION_REQUIRED · {_lo_que_dijo_google(texto)}", "url": url if de_google else ""}


# Patrón de la espera que Google indica en un 429: «Resets in 143h6m21s», «retryDelay» o
# «retry in 12s».
_REINICIO_DE_GOOGLE = re.compile(r"[Rr]esets? (?:in|after) ((?:\d+(?:\.\d+)?[hms])+)")


def _segundos_hasta_reinicio(texto: Any) -> Optional[float]:
    """Segundos que Google dice que faltan para volver a pedir; None si no lo dice. Lo usan
    `_apuntar_sin_cuota` y el `retry_after` del proxy.
    """
    t = str(texto or "")
    hallado = _REINICIO_DE_GOOGLE.search(t)
    if hallado:
        unidades = {"h": 3600.0, "m": 60.0, "s": 1.0}
        total = sum(float(n) * unidades[u] for n, u in re.findall(r"(\d+(?:\.\d+)?)([hms])", hallado.group(1)))
        return total if total > 0 else None
    hallado = (re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', t)
               or re.search(r"retry in (\d+(?:\.\d+)?)\s*s", t, re.IGNORECASE))
    return float(hallado.group(1)) if hallado and float(hallado.group(1)) > 0 else None


class NingunaCuentaPuede(RuntimeError):
    """Ninguna cuenta vinculada puede contestar y alguna pide verificación. El proxy lo marca
    `retryable: false`, sin números que lea como otro estado.
    """
    ninguna_cuenta = True

    def __init__(self, resumen: str):
        super().__init__(f"Ninguna cuenta de Google del proxy puede contestar: {resumen}. Se verifica en Ajustes → "
                         f"Modelos (tarjeta del proxy, «Verificar en Google»).")
        self.resumen = resumen


def _ninguna_cuenta_puede() -> Optional[NingunaCuentaPuede]:
    """Devuelve `NingunaCuentaPuede` si ninguna cuenta puede contestar y alguna pide verificar; si
    no, None. Lee el fichero de tokens: llamar en un hilo.
    """
    from .oauth_auth import listar_cuentas, resumen_de_las_que_no_contestan, esta_por_verificar
    try:
        filas = [c for c in listar_cuentas() if isinstance(c, dict)]
    except Exception:
        return None
    resumen = resumen_de_las_que_no_contestan(filas)
    if resumen and any(esta_por_verificar(c) for c in filas):
        return NingunaCuentaPuede(resumen)
    return None


def _mensaje_de_cuenta_deshabilitada(renovacion: bool, sin_marcar: bool = False, por_verificar: bool = False) -> str:
    """Error de una petición sin cuenta viva, bajo 200 caracteres y sin códigos que el proxy lea
    como otro estado (400, 404, 429, 503, «quota»). `sin_marcar`: la cuenta no se apartó; no se
    prueba otra.
    """
    que = ("Google pide verificar la cuenta de esta petición (VALIDATION_REQUIRED)" if por_verificar
           else "Google deshabilitó la cuenta de esta petición (TOS_VIOLATION)")
    if sin_marcar:
        return (f"Error 403 desde Antigravity: {que} y no se pudo apartar en antigravity_tokens.json; las demás no "
                f"se han probado.")
    if renovacion:
        return f"Error 403 desde Antigravity: {que}. Queda marcada; una renovación de caché no cambia de cuenta."
    # Vincular otra cuenta desde la tarjeta del panel; «--login» es la otra vía.
    return ("Error 403 desde Antigravity: Google ha deshabilitado las cuentas vinculadas (TOS_VIOLATION) y no queda "
            "ninguna viva. Vincula otra en Ajustes → Proxy de Antigravity (o con --login).")


def _aviso_de_retirada(payload: Dict[str, Any]) -> Optional[str]:
    """Texto si el trozo es el aviso de Google por modelo retirado; si no, None. Sin `modelVersion`,
    `responseId` ni `traceId`, que traen las respuestas reales; así una frase igual no basta.
    """
    try:
        resp = payload.get("response") if isinstance(payload.get("response"), dict) else payload
        if resp.get("modelVersion") or resp.get("responseId") or payload.get("traceId"):
            return None
        texto = " ".join(
            str(p.get("text", ""))
            for c in (resp.get("candidates") or []) if isinstance(c, dict)
            for p in ((c.get("content") or {}).get("parts") or []) if isinstance(p, dict)
        ).strip()
        return texto if "no longer available" in texto.lower() else None
    except Exception:
        # Mirar si es un aviso no puede tumbar una respuesta de verdad.
        return None


def _cuota_restante(info: Optional[Dict[str, Any]]) -> Optional[float]:
    """Fracción de cuota que queda según `quotaInfo`; None si no hay datos.

    Solo `resetTime` significa 0 %: proto3 omite el cero. Lleno, trae `remainingFraction: 1`.
    """
    if not isinstance(info, dict) or not info:
        return None
    if "remainingFraction" in info:
        try:
            return float(info["remainingFraction"])
        except (TypeError, ValueError):
            return None
    return 0.0 if info.get("resetTime") else None


def listar_modelos_disponibles(cuenta_id: Optional[str] = None, refrescar: bool = False,
                               timeout: float = 30.0) -> Dict[str, Any]:
    """Lo que ofrece Google a una cuenta, con el User-Agent de `CLI_USER_AGENT`. Devuelve {"ok",
    "motivo", "cuenta", "por_defecto", "modelos"}; no refresca el token salvo `refrescar=True`.
    """
    from .oauth_auth import cargar_tokens
    fuera: Dict[str, Any] = {"ok": False, "motivo": "", "cuenta": cuenta_id, "por_defecto": None, "modelos": {}}
    tokens = cargar_tokens(cuenta_id=cuenta_id) or {}
    fuera["cuenta"] = tokens.get("email") or cuenta_id
    if not tokens.get("access_token"):
        fuera["motivo"] = "no hay sesión guardada para esa cuenta"
        return fuera
    restante = tokens.get("guardado_en", 0) + tokens.get("expires_in", 3600) - time.time()
    if restante < 60:
        if not refrescar:
            fuera["motivo"] = "token caducado: no se refresca (refrescar=True para hacerlo)"
            return fuera
        token = obtener_access_token_valido(cuenta_id=cuenta_id)
    else:
        token = tokens["access_token"]
    cabeceras = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                 "User-Agent": CLI_USER_AGENT}
    ultimo_error = ""
    for endpoint in endpoints_de_la_cuenta(tokens):
        try:
            # El proyecto se obtiene de `loadCodeAssist`; es el que espera `fetchAvailableModels`,
            # como hace el IDE.
            r = requests.post(f"{endpoint}/v1internal:loadCodeAssist", headers=cabeceras, timeout=timeout,
                              json={"metadata": {"ideType": "ANTIGRAVITY", "pluginType": "GEMINI"}})
            proyecto = r.json().get("cloudaicompanionProject") if r.status_code == 200 else None
            r = requests.post(f"{endpoint}/v1internal:fetchAvailableModels", headers=cabeceras, timeout=timeout,
                              json={"project": proyecto} if proyecto else {})
        except (requests.exceptions.RequestException, OSError, ValueError) as e:
            ultimo_error = f"{type(e).__name__} en {endpoint}"
            continue
        if r.status_code != 200:
            ultimo_error = f"HTTP {r.status_code} en {endpoint}"
            continue
        datos = r.json()
        for nombre, m in (datos.get("models") or {}).items():
            if not isinstance(m, dict):
                continue
            nivel = m.get("thinkingLevel")
            fuera["modelos"][nombre] = {
                "nombre_visible": m.get("displayName") or "",
                "contexto": m.get("maxTokens"),
                "salida": m.get("maxOutputTokens"),
                "piensa": bool(m.get("supportsThinking")),
                "nivel_pensamiento": {1: "low", 2: "medium", 3: "high"}.get(nivel, nivel),
                "presupuesto_pensamiento": m.get("thinkingBudget"),
                "proveedor": m.get("modelProvider"),
                "cuota": _cuota_restante(m.get("quotaInfo")),
                "reinicio": (m.get("quotaInfo") or {}).get("resetTime"),
                "desactivado": bool(m.get("disabled")),
                "aviso": m.get("tagDescription") or "",
                "interno": bool(m.get("isInternal")) or nombre.startswith(("tab_", "chat_")),
            }
        fuera["por_defecto"] = datos.get("defaultAgentModelId")
        fuera["ok"] = True
        return fuera
    fuera["motivo"] = ultimo_error or "sin respuesta"
    return fuera


# Clave que marca dónde puede partirse un mensaje en turnos
# (`core/cache_del_prompt.py::CLAVE_DE_CORTES`). Este módulo no importa de core.
CLAVE_DE_CORTES = "cortes_de_cache"

# Acuse entre dos tramos de un mensaje partido, en JSON. No debe parecer una respuesta: si el
# modelo lo imita al final, se reintenta la respuesta.
ACUSE_DE_TRAMO = '{"anotado": true}'


def _repartir_en_turnos(contents: List[Dict[str, Any]], cur_parts: List[Dict[str, Any]],
                        cortes: Any) -> List[Dict[str, Any]]:
    """Saca de `contents` los tramos congelados de un mensaje de usuario, cada uno con su
    acuse del modelo detrás.

    La caché solo reaprovecha mensajes enteros: cada corte necesita un turno del modelo
    detrás.
    """
    if not cortes or not cur_parts or not isinstance(cur_parts[0].get("text"), str):
        return cur_parts
    texto = cur_parts[0]["text"]
    try:
        validos = sorted({c for c in cortes
                          if isinstance(c, int) and not isinstance(c, bool) and 0 < c < len(texto)})
    except TypeError:
        return cur_parts
    inicio = 0
    for corte in validos:
        tramo = {"text": texto[inicio:corte]}
        if contents and contents[-1]["role"] == "user":
            contents[-1]["parts"].append(tramo)
        else:
            contents.append({"role": "user", "parts": [tramo]})
        contents.append({"role": "model", "parts": [{"text": ACUSE_DE_TRAMO}]})
        inicio = corte
    if not inicio:
        return cur_parts
    return [{"text": texto[inicio:]}] + cur_parts[1:]


def convertir_mensajes_a_gemini(
    messages: Optional[List[Dict[str, Any]]] = None,
    prompt: Optional[str] = None,
    system_instruction: Optional[str] = None,
    partir: bool = False,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Convierte mensajes OpenAI o un prompt al formato multi-turno de Antigravity, con
    alternancia válida.

    Con `partir` (solo Gemini), los mensajes con `cortes_de_cache` salen en turnos.
    """
    sys_parts: List[str] = []
    if system_instruction:
        sys_parts.append(system_instruction)

    contents: List[Dict[str, Any]] = []

    if messages:
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            cur_parts: List[Dict[str, Any]] = []

            if isinstance(content, list):
                for p in content:
                    if isinstance(p, dict):
                        p_type = p.get("type", "")
                        if p_type == "text":
                            t_val = p.get("text", "")
                            if t_val:
                                cur_parts.append({"text": t_val})
                        elif p_type in ("image_url", "image"):
                            img_obj = p.get("image_url") or p.get("image") or ""
                            url_str = img_obj.get("url", "") if isinstance(img_obj, dict) else str(img_obj)
                            if url_str.startswith("data:"):
                                header, _, b64_data = url_str.partition(",")
                                mime_type = header.replace("data:", "").replace(";base64", "").strip() or "image/jpeg"
                                cur_parts.append({
                                    "inlineData": {
                                        "mimeType": mime_type,
                                        "data": b64_data.strip()
                                    }
                                })
                            elif url_str:
                                cur_parts.append({"text": f"[Imagen: {url_str}]"})
                    elif isinstance(p, str) and p:
                        cur_parts.append({"text": p})
            elif content:
                cur_parts.append({"text": str(content)})

            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                llamadas_txt = []
                for tc in tool_calls:
                    fn = tc.get("function") or {}
                    fn_name = fn.get("name", "tool")
                    fn_args = fn.get("arguments", "{}")
                    llamadas_txt.append(f"Action: {fn_name}({fn_args})")
                cur_parts.append({"text": "\n".join(llamadas_txt)})

            if role == "tool":
                tool_name = msg.get("name") or "tool"
                t_str = " ".join(p.get("text", "") for p in cur_parts if "text" in p)
                cur_parts = [{"text": f"Tool Result [{tool_name}]: {t_str}"}]

            if not cur_parts:
                continue

            if partir and role not in ("system", "assistant", "model", "tool"):
                cur_parts = _repartir_en_turnos(contents, cur_parts, msg.get(CLAVE_DE_CORTES))

            # Solo los mensajes de sistema del principio van a `systemInstruction`: uno que
            # cambie cada pocos turnos invalidaría la caché del historial.
            if role == "system" and not contents:
                for cp in cur_parts:
                    if "text" in cp and cp["text"]:
                        sys_parts.append(cp["text"])
            elif role == "system":
                texto_sistema = "\n".join(cp["text"] for cp in cur_parts if cp.get("text"))
                if texto_sistema:
                    nota = [{"text": "[Instrucción del sistema]\n" + texto_sistema}]
                    if contents and contents[-1]["role"] == "user":
                        contents[-1]["parts"].extend(nota)
                    else:
                        contents.append({"role": "user", "parts": nota})
            elif role in ("assistant", "model"):
                if contents and contents[-1]["role"] == "model":
                    contents[-1]["parts"].extend(cur_parts)
                else:
                    contents.append({"role": "model", "parts": cur_parts})
            else:
                if contents and contents[-1]["role"] == "user":
                    contents[-1]["parts"].extend(cur_parts)
                else:
                    contents.append({"role": "user", "parts": cur_parts})
    elif prompt:
        contents.append({"role": "user", "parts": [{"text": str(prompt)}]})

    if not contents:
        contents.append({"role": "user", "parts": [{"text": "Hola"}]})

    # La API de Google exige que el primer turno en `contents` sea del rol "user"
    if contents[0]["role"] == "model":
        contents.insert(0, {"role": "user", "parts": [{"text": "Hola"}]})

    sys_inst = None
    if sys_parts:
        sys_inst = {
            "role": "user",
            "parts": [{"text": "\n\n".join(sys_parts)}]
        }

    return contents, sys_inst


class AntigravityClient:
    """Cliente para interactuar en tiempo real con la API de Google Antigravity."""

    def __init__(self, project_id: Optional[str] = None):
        self._project_id = project_id
        self._active_endpoint = ENDPOINTS[0]
        # Último `usageMetadata` de Google (tokens gastados), para el bloque `usage` del proxy.
        # Dura una sola llamada: cada petición crea su cliente.
        self.ultimo_uso: Optional[Dict[str, Any]] = None
        # Último `finishReason` de Google, que el proxy traduce a `finish_reason`. Los tokens no
        # sirven para ver si se cortó: incluyen el pensamiento.
        self.ultimo_fin: Optional[str] = None
        # Modelo que contestó de verdad. Tras un relevo por falta de cuota (ver
        # `construir_cadena_fallback`) no es el pedido; el proxy lo anota al cierre.
        self.modelo_activo_real: Optional[str] = None

    def _capturar_uso(self, payload: Dict[str, Any]) -> None:
        """Guarda el `usageMetadata` del trozo, si lo trae; puede venir anidado bajo `response`.

        Google lo manda casi siempre en el último trozo del stream: se queda el último visto.
        """
        try:
            envoltorio = payload.get("response")
            uso = None
            if isinstance(envoltorio, dict):
                uso = envoltorio.get("usageMetadata")
            if not isinstance(uso, dict):
                uso = payload.get("usageMetadata")
            if isinstance(uso, dict) and uso:
                self.ultimo_uso = uso
        except Exception:
            # Contar tokens no puede tumbar una respuesta que ya está llegando.
            pass

    def _lista_de_endpoints(self) -> List[str]:
        """Endpoints de la cuenta con que se pide; los "daily" hasta conocerla.

        Usa `getattr`: los dobles de prueba no pasan por `__init__`.
        """
        return getattr(self, "_endpoints", None) or ENDPOINTS

    def _usar_endpoints_de(self, cuenta: Dict[str, Any], token: str) -> None:
        """Elige el endpoint activo de los que le tocan a `cuenta` (`ENDPOINT_GCP_TOS`).

        La clase de la cuenta se pregunta a `loadCodeAssist` una vez y se guarda.
        Corre en un hilo.
        """
        cuenta_id = cuenta.get("email") or ""
        gcp = cuenta.get("usa_gcp_tos")
        if gcp is None and cuenta_id and token:
            sabido, cuando = _CONDICIONES_PREGUNTADAS.get(cuenta_id, (None, 0.0))
            if sabido is not None:
                gcp = sabido
            elif time.time() - cuando >= _ESPERA_CONDICIONES_SEG:
                gcp = condiciones_de_google(token)
                _CONDICIONES_PREGUNTADAS[cuenta_id] = (gcp, time.time())
                if gcp is not None:
                    try:
                        from .oauth_auth import anotar_en_la_cuenta
                        anotar_en_la_cuenta(cuenta_id, usa_gcp_tos=gcp)
                    except Exception as e:
                        logger.warning(f"⚠️ [Antigravity] No se pudo guardar la clase de '{cuenta_id}': {e}")
                    logger.info(f"🌐 [Antigravity] '{cuenta_id}': "
                                f"{'Google Cloud (cloudcode-pa)' if gcp else 'de consumo (daily)'}.")
        self._endpoints = endpoints_de_la_cuenta({"usa_gcp_tos": gcp})
        if self._active_endpoint not in self._endpoints:
            self._active_endpoint = self._endpoints[0]

    def rotar_endpoint_siguiente(self) -> str:
        lista = self._lista_de_endpoints()
        try:
            idx = lista.index(self._active_endpoint)
        except ValueError:
            idx = 0
        self._active_endpoint = lista[(idx + 1) % len(lista)]
        logger.warning(f"🌐 [Antigravity] Rotando endpoint activo a '{self._active_endpoint}'...")
        return self._active_endpoint

    def _reintentar_mismo_modelo(self, clase: str, intentos: int, estado: int, backend_model: str,
                                 texto: str = "") -> bool:
        """Tras un no-200 de cuota o capacidad, prepara la rotación. Devuelve True si se
        reintenta el mismo modelo; False si toca el relevo.

        Cuota: otra cuenta, no otro endpoint. Usa el candado de tokens.
        """
        cruzada = getattr(self, "_cuenta_pedida", None)
        if clase == "cuota":
            # Esta cuenta no tiene cuota para este modelo: el reintento por capacidad ya no la
            # vuelve a probar. La cuota es por modelo, no por cuenta.
            _apuntar_sin_cuota(getattr(self, "_cuenta_en_uso", None) or cruzada, texto, backend_model)
            if cruzada:
                # Si la cuenta prestada no tiene cuota, el fallo de fondo sigue siendo la capacidad
                # de la activa (`_fallo_de_fondo`).
                self._prestadas_sin_cuota = getattr(self, "_prestadas_sin_cuota", 0) + 1
                return self._probar_otra_cuenta(intentos + 1, estado, backend_model, "sin cuota")
        if clase == "capacidad":
            tope = len(self._lista_de_endpoints())
            if intentos - getattr(self, "_base_de_intentos", 0) >= tope - 1:
                return self._probar_otra_cuenta(intentos + 1, estado, backend_model, "sin capacidad")
        else:
            from .oauth_auth import listar_cuentas, esta_apartada
            # Solo cuentas vivas: la rotación salta las deshabilitadas y las que Google pide
            # verificar.
            tope = max(1, sum(1 for c in listar_cuentas() if not esta_apartada(c)))
            if intentos >= tope - 1:
                return False
        self.rotar_endpoint_siguiente()
        if clase == "capacidad":
            logger.warning(
                f"🔄 [Antigravity] {estado} sin capacidad para '{backend_model}'. "
                f"Probando endpoint '{self._active_endpoint}' con la misma cuenta "
                f"(intento {intentos + 2 - getattr(self, '_base_de_intentos', 0)}/{tope})..."
            )
            return True
        # Salta las cuentas apuntadas sin capacidad para este modelo. Un doble de prueba sin
        # ese argumento (`lambda:`) se llama sin él.
        try:
            otra_cuenta = rotar_cuenta_siguiente(evitar_sin_capacidad_para=backend_model)
        except TypeError:
            otra_cuenta = rotar_cuenta_siguiente()
        from .oauth_auth import correo_tapado
        if not otra_cuenta:
            from .oauth_auth import cargar_archivo_tokens
            otra_cuenta = cargar_archivo_tokens().get("activa", "actual")
        # Si la rotación cae en una cuenta apuntada sin capacidad, no se reintenta:
        # `_preparar_peticion` vuelve a elegir (`_elegir_cuenta_por_capacidad`).
        logger.warning(
            f"🔄 [Antigravity] {estado} cuota agotada. "
            f"Probando endpoint '{self._active_endpoint}' con cuenta '{correo_tapado(otra_cuenta)}' (intento {intentos + 2}/{tope}) para '{backend_model}'..."
        )
        return True

    def _probar_otra_cuenta(self, intentos_siguientes: int, estado: int, backend_model: str, porque: str,
                            clase: str = "capacidad") -> bool:
        """Prueba otras cuentas vinculadas con el mismo modelo: True si una contesta, False si hay
        que relevar.

        La capacidad depende de la cuenta; la activa cambia solo si la otra contesta.
        """
        from .oauth_auth import listar_cuentas, cargar_archivo_tokens, correo_tapado, ordenar_candidatas
        probadas = self.__dict__.setdefault("_cuentas_probadas", set())
        actual = getattr(self, "_cuenta_pedida", None) or getattr(self, "_cuenta_en_uso", None)
        try:
            filas = [c for c in listar_cuentas() if isinstance(c, dict)]
            if not actual:
                actual = (next((c.get("id") or c.get("email") for c in filas if c.get("activa")), None)
                          or cargar_archivo_tokens().get("activa"))
        except Exception as e:
            logger.warning(f"⚠️ [Antigravity] No se pudieron leer las cuentas para probar otra: {type(e).__name__}")
            return False
        if actual:
            probadas.add(str(actual))
        if not getattr(self, "_cuenta_pedida", None) and getattr(self, "_fallo_de_la_activa", None) is None:
            # El aviso y el error final describen el fallo de la cuenta activa, aunque las cuentas
            # prestadas fallen por otra causa (un 429).
            self._fallo_de_la_activa = (estado, clase)
            if (porque == "sin capacidad" or clase == "otro") and actual:
                self._activa_sin_capacidad = str(actual)
                self._porque_falla_la_activa = (f"no contestó a '{backend_model}' ({estado})" if clase == "otro"
                                                else f"no tiene capacidad para '{backend_model}'")
        ids = [str(c.get("id") or c.get("email") or "") for c in filas]
        desde = ids.index(str(actual)) + 1 if str(actual) in ids else 0
        por_id = dict(zip(ids, filas))
        for cid in ordenar_candidatas(ids[desde:] + ids[:desde], por_id, backend_model):
            cuenta = por_id[cid]
            # Las cuentas apuntadas sin capacidad para este modelo se saltan sin esperar, porque se
            # sabe que no tienen. Cuentan para el aviso de relevo.
            if not cid or cid in probadas:
                continue
            if _apuntado_para(cuenta, backend_model):
                self.__dict__.setdefault("_saltadas_apuntadas", set()).add(cid)
                continue
            if _sin_cuota_ahora(cid, cuenta, backend_model):
                continue
            probadas.add(cid)
            try:
                # Renueva el token antes, para que `_get_headers(cid)` no falle al preparar la
                # petición.
                obtener_access_token_valido(cuenta_id=cid)
            except Exception as e:
                logger.warning(f"⚠️ [Antigravity] La cuenta {correo_tapado(cid)} se salta: no se pudo renovar su "
                               f"sesión ({type(e).__name__}).")
                continue
            self._cuenta_pedida = cid
            self._base_de_intentos = intentos_siguientes
            # Desde el primer endpoint de la cuenta nueva (`_usar_endpoints_de` lo ajusta a su clase).
            self._active_endpoint = self._lista_de_endpoints()[0]
            logger.warning(
                f"🔄 [Antigravity] {estado} {porque} para '{backend_model}' con la cuenta {correo_tapado(actual)}. "
                f"Lo pido con {correo_tapado(cid)}, sin cambiar la activa ({len(probadas)}.ª cuenta con este modelo)..."
            )
            return True
        return False

    def _apartar_cuenta_deshabilitada(self, motivo: str, reintentar: bool,
                                      url_de_verificacion: Optional[str] = None,
                                      por_verificar: bool = False) -> Optional[str]:
        """Marca la cuenta en uso si Google la deshabilita o pide verificarla. Devuelve None si se
        reintenta, o el error con el que fallar.

        No rota la cuenta: el reintento pasa por `_get_headers`.
        """
        from .oauth_auth import (cargar_archivo_tokens, marcar_cuenta_deshabilitada, correo_tapado,
                                 marcar_por_verificar)
        try:
            raw = cargar_archivo_tokens()
            cuenta = getattr(self, "_cuenta_en_uso", None) or raw.get("activa")
            if por_verificar:
                marcada = marcar_por_verificar(cuenta, motivo, url_de_verificacion) if cuenta else None
            else:
                marcada = marcar_cuenta_deshabilitada(cuenta, motivo) if cuenta else None
        except Exception as e:
            logger.warning(f"⚠️ [Antigravity] Google {'pide verificar' if por_verificar else 'deshabilitó'} la cuenta "
                           f"de esta petición y no se pudo marcar: {type(e).__name__}: {e}")
            return _mensaje_de_cuenta_deshabilitada(not reintentar, sin_marcar=True, por_verificar=por_verificar)
        if marcada and por_verificar:
            logger.warning(
                f"🔐 [Antigravity] Google pide verificar la cuenta '{correo_tapado(cuenta)}' ({motivo}). Queda apartada "
                f"en antigravity_tokens.json y sigo con otra; se verifica en Ajustes → Modelos, y la comprobación de "
                f"fondo la vuelve a probar sola cada hora."
            )
            _anotar_cuenta_apartada(str(cuenta), "Google pide verificarla", time.time(), getattr(self, "_rol", None))
        elif marcada is None and por_verificar:
            logger.warning(f"⚠️ [Antigravity] Google pide verificar la cuenta de esta petición ('{correo_tapado(cuenta)}'"
                           f"), pero no está en antigravity_tokens.json: no se puede apartar.")
            return _mensaje_de_cuenta_deshabilitada(not reintentar, sin_marcar=True, por_verificar=True)
        elif por_verificar:
            # Si la cuenta ya estaba marcada, se aparta igual, sin repetir el aviso.
            pass
        elif marcada:
            # En el registro, el correo de la cuenta va tapado.
            logger.warning(
                f"🚫 [Antigravity] Google ha deshabilitado la cuenta '{correo_tapado(cuenta)}' ({motivo}). Queda marcada en "
                f"antigravity_tokens.json y no se vuelve a usar; ni ella ni sus tokens se borran (una apelación puede "
                f"devolverla, y al volver a vincularla desde Ajustes o con --login se desmarca)."
            )
        elif marcada is None:
            logger.warning(f"⚠️ [Antigravity] Google deshabilitó la cuenta de esta petición ('{correo_tapado(cuenta)}', {motivo}), "
                           f"pero no está en antigravity_tokens.json: no se puede apartar.")
            return _mensaje_de_cuenta_deshabilitada(not reintentar, sin_marcar=True)
        self._cuentas_apartadas = getattr(self, "_cuentas_apartadas", 0) + 1
        if reintentar and self._cuentas_apartadas <= max(1, len(raw.get("cuentas") or {})):
            return None
        if por_verificar and reintentar:
            return ("Error 403 desde Antigravity: Google pide verificar la cuenta de esta petición y no queda otra con "
                    "la que pedir.")
        return _mensaje_de_cuenta_deshabilitada(not reintentar, por_verificar=por_verificar)

    def _modelo_de_relevo(self, estado: int, sin_cuota: bool, backend_model: str,
                          cadena: List[str], indice: int, retirado: bool = False,
                          clase: str = "cuota") -> Optional[str]:
        """Devuelve el siguiente modelo de la cadena, o None si no queda ninguno.

        Un 400 del modelo pedido es fallo de la petición y no releva. Un 404 siempre releva; un
        403 de un modelo de terceros, también.
        """
        if sin_cuota and clase == "cuota":
            # Una cuenta prestada sin cuota no cambia el fallo registrado de la activa.
            estado, clase = self._fallo_de_fondo(estado, clase)
            if clase == "otro":
                # Si el fallo de fondo es de clase «otro» (401 o 403 de la activa), el relevo se
                # decide con él, no con la cuota de la cuenta prestada.
                sin_cuota = False
        de_terceros = any(f in (backend_model or "").lower() for f in ("claude", "gpt-oss"))
        fuera_del_plan = estado == 403 and de_terceros
        por_venir = any(f in (backend_model or "").lower()
                        for f in ("gemini-4-argon", "claude-opus-5-5", "claude-sonnet-5-5", "3.8-flash-lite"))
        no_existe = estado == 404 and not por_venir
        rechazo_de_relevo = estado in (400, 403, 404) and (indice > 0 or fuera_del_plan or no_existe)
        if not (sin_cuota or rechazo_de_relevo or retirado) or indice + 1 >= len(cadena):
            return None
        siguiente = cadena[indice + 1]
        if retirado:
            motivo = "Google lo retiró (contestó con su aviso de retirada)"
        elif clase == "sin_cuota_sabida":
            # Modelo saltado sin pedirlo: sin cuota en las cuentas usables.
            # Se avisa en una línea, sin contarlo como fallo (`_saltar_sin_cuota`).
            _, hasta, desde = getattr(self, "_saltados_sin_cuota", None) or ([], 0.0, 0.0)
            motivo = "sin cuota" + (f" hasta las {_hora_utc(hasta)}" if hasta else "") + \
                (f", apuntado {_hace(desde)}" if desde else "") + ": no se le pide"
            logger.warning(f"⏭️ [Antigravity] '{backend_model}': {motivo}. Pido '{siguiente}' "
                           f"({indice + 2}/{len(cadena)}).")
        elif clase == "sabida":
            # Capacidad apuntada en la cuenta activa: el aviso lo dice así, no como un 503
            # MODEL_CAPACITY_EXHAUSTED que Google no devolvió en este turno.
            desde = getattr(self, "_apuntado_desde", None)
            cuando = f" {_hace(desde)}" if desde else ""
            a = len(getattr(self, "_saltadas_apuntadas", None) or ())
            k = len(getattr(self, "_saltadas_sin_cuota", None) or ()) + getattr(self, "_prestadas_sin_cuota", 0)
            con = "con la cuenta activa" + ("" if not a else " ni con otra" if a == 1 else f" ni con otras {a}")
            resto = ("" if not k else "; la otra cuenta, sin cuota" if k == 1 and not a
                     else "; otra, sin cuota" if k == 1 else f"; otras {k}, sin cuota")
            motivo = f"sin capacidad {con} (apuntado{cuando}: no se le pide, sin esperar){resto}"
        elif not sin_cuota and no_existe:
            motivo = "Google no lo encuentra (404: retirado, o la cuenta ya no lo tiene)"
        elif sin_cuota and clase == "capacidad":
            # Cuenta las cuentas probadas, porque la capacidad depende de cada una. Las prestadas
            # con 429 van aparte: no les faltó capacidad.
            n = len(getattr(self, "_cuentas_probadas", None) or ()) or 1
            k = min(getattr(self, "_prestadas_sin_cuota", 0), n - 1)
            resto = ""
            if n == 1:
                con = "con la cuenta activa"
            elif k == 0:
                con = f"con ninguna de las {n} cuentas que podían pedirlo"
            else:
                sin_cap = n - 1 - k
                con = "con la cuenta activa" + ("" if not sin_cap else " ni con otra" if sin_cap == 1
                                                else f" ni con otras {sin_cap}")
                resto = ("; la otra cuenta, sin cuota" if k == 1 and not sin_cap
                         else "; otra, sin cuota" if k == 1 else f"; otras {k}, sin cuota")
            motivo = (f"sin capacidad {con} (503 MODEL_CAPACITY_EXHAUSTED){resto}" if estado == 503
                      else f"error del servidor ({estado}) {con}{resto}")
        elif clase == "silencio":
            motivo = "dejó de responder (sin un solo byte en el plazo, o sin conexión)"
        elif clase == "vacia":
            motivo = "contestó vacío (ni texto ni llamada)"
        elif not sin_cuota and fuera_del_plan:
            motivo = "el plan de la cuenta ya no incluye este modelo de terceros (403)"
        else:
            motivo = "cuota agotada en todas las cuentas" if sin_cuota else f"rechazó la petición ({estado})"
        if clase != "sin_cuota_sabida":
            logger.warning(
                f"🔀 [Antigravity Failover] '{backend_model}': {motivo}. "
                f"Cambiando de forma transparente al modelo de respaldo '{siguiente}' ({indice + 2}/{len(cadena)})..."
            )
        # Se anota el relevo para que Atlas pueda decirlo en la conversación.
        global ULTIMO_RELEVO
        # El origen es el modelo elegido, el primero de la cadena: así un relevo encadenado tras un
        # silencio largo no pierde el modelo pedido.
        origen = cadena[0] if cadena else backend_model
        # Cada petición tiene su relevo (`_mi_relevo`); `ULTIMO_RELEVO` queda solo por
        # compatibilidad. `contesto` pasa a True solo cuando el relevo contesta.
        ULTIMO_RELEVO = {"de": origen, "a": siguiente, "motivo": motivo, "t": time.time(), "contesto": False,
                         "razona_menos": razona_menos(origen, siguiente), "rol": getattr(self, "_rol", None)}
        self._mi_relevo = ULTIMO_RELEVO
        RELEVOS_RECIENTES.append(ULTIMO_RELEVO)
        del RELEVOS_RECIENTES[:-_RELEVOS_QUE_SE_GUARDAN]
        return siguiente

    def _fallo_de_fondo(self, estado: int, clase: str) -> Tuple[int, str]:
        """Devuelve `(estado, clase)` del fallo a mostrar: el de la cuenta activa si el modelo se
        pedía con otra (`_cuenta_pedida`).

        Un 429 de cuenta prestada no es cuota agotada: la activa puede tenerla.
        """
        if getattr(self, "_cuenta_pedida", None) and getattr(self, "_fallo_de_la_activa", None):
            return self._fallo_de_la_activa
        return estado, clase

    def _error_final(self, estado: int, clase: str, url: str, texto: str) -> str:
        """Mensaje final: el de Google, salvo si el último fallo fue de cuenta prestada sin cuota.

        En ese caso, el de la activa (`_fallo_de_fondo`), sin el 429: el proxy lo leería como
        cuota diaria.
        """
        de_fondo = self._fallo_de_fondo(estado, clase) if clase == "cuota" else (estado, clase)
        if de_fondo != (estado, clase):
            # Un fallo apuntado sin capacidad se dice como tal: en este turno no se pidió nada
            # a la activa. Un fallo «otro» dice que la activa no contestó.
            activa = ("la cuenta activa, apuntada sin capacidad" if de_fondo[1] == "sabida"
                      else f"la cuenta activa no contestó ({de_fondo[0]})" if de_fondo[1] == "otro"
                      else "sin capacidad con la cuenta activa")
            return (f"Error {de_fondo[0]} desde Antigravity ({url}): {activa}; las otras "
                    f"cuentas, sin cuota o deshabilitadas")
        return f"Error {estado} desde Antigravity ({url}): {texto}"

    def _anotar_que_contesta(self, cadena: Optional[List[str]], indice: int) -> None:
        """Marca como contestado el relevo de esta petición, en su primer 200 del modelo de reserva.
        Se anota por petición: otra que releve a la vez no se toca.
        """
        if indice <= 0 or not cadena or indice >= len(cadena):
            return
        r = getattr(self, "_mi_relevo", None)
        if r is None:
            r = ULTIMO_RELEVO
        if r.get("a") == cadena[indice] and r.get("de") == cadena[0]:
            r["contesto"] = True

    def _anotar_ultima_respuesta(self, backend_model: str, cadena: Optional[List[str]], indice: int) -> None:
        """Apunta en `ULTIMA_RESPUESTA`, por rol, qué modelo contestó esta petición.

        Un fallo aquí no debe tumbar una respuesta en curso: solo lo lee la tarjeta del proxy.
        """
        try:
            primero = (cadena or [backend_model])[0]
            elegido = resolver_nombre_backend(str(primero))[0] if indice > 0 else backend_model
            motivo = str((getattr(self, "_mi_relevo", None) or {}).get("motivo") or "") if indice > 0 else ""
            ULTIMA_RESPUESTA[str(getattr(self, "_rol", None) or "")] = {
                "modelo": str(backend_model), "elegido": str(elegido), "indice": int(indice),
                "motivo": motivo[:200], "t": time.time()}
        except Exception:
            pass

    def _elegir_cuenta_por_capacidad(self, backend_model: str, model: str, cadena: Optional[List[str]],
                                     renovacion: bool) -> None:
        """Elige la cuenta según la capacidad apuntada.

        Si la activa no la tiene, usa otra viva y sin apuntar. Sin ninguna lanza
        `_SinCapacidadSabida`, salvo en el último modelo. Una renovación no cambia de cuenta.
        """
        if getattr(self, "_token_de_prueba", None) or getattr(self, "_cuenta_pedida", None):
            return
        from .oauth_auth import listar_cuentas, correo_tapado, cuenta_activa_viva, esta_apartada, ordenar_candidatas
        try:
            filas = [c for c in listar_cuentas() if isinstance(c, dict) and c.get("id")]
        except Exception:
            # Si no se pueden leer los apuntes del fichero de tokens, se usa la cuenta activa.
            return
        activa = next((c for c in filas if c.get("activa")), None)
        if activa is not None and esta_apartada(activa):
            if renovacion:
                # Una renovación no cambia la cuenta activa: `_get_headers` falla con el motivo.
                return
            try:
                cuenta_activa_viva(evitar_sin_capacidad_para=backend_model)
                filas = [c for c in listar_cuentas() if isinstance(c, dict) and c.get("id")]
            except Exception:
                return
            activa = next((c for c in filas if c.get("activa")), None)
        if activa is None or esta_apartada(activa):
            # Sin ninguna cuenta viva, `_get_headers` falla con el motivo.
            return
        aid = str(activa["id"])
        # Lo apuntado sin capacidad tiene prioridad; si no lo hay, se mira la cuota sabida
        # (`_sin_cuota_sabida`). Una renovación nunca comprueba.
        capacidad = _apuntado_para(activa, backend_model)
        cuota = None if capacidad else self._sin_cuota_sabida(backend_model, aid, activa, comprobar=not renovacion)
        if not capacidad and cuota is None:
            return
        desde = (next((s.get("desde") for s in activa.get("sin_capacidad") or []
                       if isinstance(s, dict) and s.get("modelo") == backend_model), None)
                 if capacidad else cuota[1])
        if renovacion:
            que = "capacidad" if capacidad else "cuota"
            raise RuntimeError(f"Antigravity: la cuenta activa no tiene {que} para '{backend_model}' (apuntado "
                               f"{_hace(desde)}); una renovación de caché no se manda ni cambia de cuenta.")
        probadas = self.__dict__.setdefault("_cuentas_probadas", set())
        probadas.add(aid)
        self._apuntado_desde = desde
        apuntadas = self.__dict__.setdefault("_saltadas_apuntadas", set())
        sin_cuota = self.__dict__.setdefault("_saltadas_sin_cuota", set())
        i = filas.index(activa)
        por_id = {str(f["id"]): f for f in filas}
        for cid in ordenar_candidatas([str(f["id"]) for f in filas[i + 1:] + filas[:i]], por_id, backend_model):
            fila = por_id[cid]
            if cid in probadas:
                continue
            if _apuntado_para(fila, backend_model):
                apuntadas.add(cid)
                continue
            if _sin_cuota_ahora(cid, fila, backend_model):
                sin_cuota.add(cid)
                continue
            probadas.add(cid)
            try:
                obtener_access_token_valido(cuenta_id=cid)
            except Exception as e:
                logger.warning(f"⚠️ [Antigravity] La cuenta {correo_tapado(cid)} se salta: no se pudo renovar su "
                               f"sesión ({type(e).__name__}).")
                continue
            self._cuenta_pedida, self._activa_sin_capacidad = cid, aid
            if getattr(self, "_fallo_de_la_activa", None) is None:
                # Lo apuntado, no un 503 de este turno: el aviso lo indica (`_fallo_de_fondo`).
                # Sin cuota sabida, el fallo es un 429.
                self._fallo_de_la_activa = (503, "sabida") if capacidad else (429, "cuota")
            if capacidad:
                logger.warning(f"📒 [Antigravity] {correo_tapado(aid)} no tiene capacidad para '{backend_model}' "
                               f"(apuntado {_hace(desde)}): no la espero; lo pido con {correo_tapado(cid)}.")
            else:
                # Si la otra cuenta genera el modelo elegido, pasa a ser la activa, como tras un
                # 429.
                self._porque_falla_la_activa = f"no tiene cuota para '{backend_model}'"
                logger.warning(f"📒 [Antigravity] {correo_tapado(aid)} sin cuota para '{backend_model}' hasta las "
                               f"{_hora_utc(cuota[0])} (apuntado {_hace(desde)}): no se le pide; lo pido con "
                               f"{correo_tapado(cid)}.")
            return
        if cadena and model == cadena[-1]:
            logger.warning(f"📒 [Antigravity] Ninguna cuenta tiene {'capacidad' if capacidad else 'cuota'} apuntada "
                           f"para '{backend_model}', pero es el último de la cadena: lo pruebo igual con la activa.")
            return
        if capacidad:
            raise _SinCapacidadSabida(backend_model, list(cadena or [model]))
        raise _SinCuotaSabida(backend_model, list(cadena or [model]), cuota[0], cuota[1])

    def _sin_cuota_sabida(self, backend_model: str, cuenta_id: str, fila: Any,
                          comprobar: bool = True) -> Optional[Tuple[float, float]]:
        """Devuelve (hasta, desde) si la cuenta no tiene cuota para el modelo; None si hay que
        pedirlo.

        Con hora lejana, una comprobación cada `_SIN_CUOTA_COMPROBAR_CADA_SEG`.
        `comprobar=False` solo consulta.
        """
        hasta, desde = _hasta_sin_cuota(cuenta_id, fila, backend_model)
        if not hasta:
            return None
        ahora = time.time()
        clave = _clave_sin_cuota(cuenta_id, backend_model)
        ultima = _SIN_CUOTA_COMPROBADO.get(clave) or desde or ahora
        if ahora - ultima >= _SIN_CUOTA_COMPROBAR_CADA_SEG:
            if comprobar:
                _SIN_CUOTA_COMPROBADO[clave] = ahora
                logger.warning(f"🔎 [Antigravity] '{backend_model}' sin cuota hasta las {_hora_utc(hasta)} (apuntado "
                               f"{_hace(desde)}): toca comprobarlo, se le pide esta vez.")
            return None
        return hasta, desde

    def _siguiente_tras_un_salto(self, salto: "_SinCapacidadSabida", indice: int) -> Tuple[Optional[str], int]:
        """Devuelve (modelo, índice) tras un modelo saltado: el siguiente, si fue por capacidad;
        el primero sin cuota sabida, si fue por cuota.
        """
        if isinstance(salto, _SinCuotaSabida):
            hecho = self._saltar_sin_cuota(salto, indice)
            return hecho if hecho else (None, indice + 1)
        return self._modelo_de_relevo(503, True, salto.backend, salto.cadena, indice, False, "sabida"), indice + 1

    def _saltar_sin_cuota(self, salto: "_SinCuotaSabida", indice: int) -> Optional[Tuple[str, int]]:
        """Devuelve (modelo, índice) con que seguir tras un modelo sin cuota en las cuentas usables;
        None si no queda ninguno.

        Salta de una vez los siguientes sin cuota y lo anota en el registro.
        """
        cadena = list(salto.cadena or [])
        saltados = [salto.backend]
        j = indice + 1
        try:
            from .oauth_auth import listar_cuentas, esta_apartada
            filas = [f for f in listar_cuentas() if isinstance(f, dict) and f.get("id") and not esta_apartada(f)]
        except Exception:
            filas = []
        while filas and j < len(cadena) - 1:
            backend = resolver_nombre_backend(str(cadena[j]))[0]
            if not all(self._sin_cuota_sabida(backend, str(f["id"]), f, comprobar=False) for f in filas):
                break
            saltados.append(backend)
            j += 1
        if j >= len(cadena):
            return None
        self._saltados_sin_cuota = (saltados, salto.hasta, salto.desde)
        siguiente = self._modelo_de_relevo(429, True, ", ".join(saltados), cadena, j - 1, False, "sin_cuota_sabida")
        return (siguiente, j) if siguiente else None

    def _capacidad_de_un_endpoint(self, backend_model: str, url: str, texto: str) -> None:
        """Anota la cuenta como sin capacidad si todos sus endpoints fallan con marca de capacidad
        (`_MARCAS_DE_CAPACIDAD`).

        Un 500 suelto no cuenta. Corre en un hilo: escribe el fichero.
        """
        if not any(marca in (texto or "") for marca in _MARCAS_DE_CAPACIDAD):
            return
        cuenta = getattr(self, "_cuenta_en_uso", None)
        if not cuenta:
            return
        vistos = self.__dict__.setdefault("_endpoints_sin_capacidad", {}).setdefault((cuenta, backend_model), set())
        vistos.add(str(url or "").split("/v1internal")[0])
        if len(vistos) >= len(self._lista_de_endpoints()):
            self._apuntar_sin_capacidad(cuenta, backend_model, "503 de capacidad en todos sus endpoints")

    def _apuntar_sin_capacidad(self, cuenta: Optional[str], backend_model: str, porque: str) -> None:
        """Apunta (cuenta, modelo) sin capacidad en el fichero de tokens y avisa una vez.
        Corre en un hilo.
        """
        if not cuenta or not backend_model:
            return
        from .oauth_auth import anotar_sin_capacidad, correo_tapado
        try:
            nueva = anotar_sin_capacidad(str(cuenta), backend_model)
        except Exception as e:
            logger.warning(f"⚠️ [Antigravity] No se pudo apuntar que {correo_tapado(cuenta)} no tiene capacidad para "
                           f"'{backend_model}' ({type(e).__name__}).")
            return
        if nueva:
            logger.warning(f"📒 [Antigravity] {correo_tapado(cuenta)} no tiene capacidad para '{backend_model}' "
                           f"({porque}): queda apuntado y no se le vuelve a pedir hasta que la comprobación de fondo "
                           f"vea que genera.")

    def _decide_la_activa(self, backend_model: str) -> bool:
        """Indica si la petición puede cambiar la cuenta activa.

        Lo puede si el modelo es el elegido del conversacional o de otro rol con el mismo modelo.
        Sin conversacional conocido, o sin rol, sí.
        """
        if getattr(self, "_rol", None) == "conversational":
            return True
        del_turno = _ELEGIDO_QUE_MANDA.get("conversational")
        return del_turno is None or del_turno == backend_model

    def _quedarse_con_la_que_contesta(self, backend_model: str) -> None:
        """Si otra cuenta contesta el modelo elegido porque la activa falla (sin capacidad, 401 o
        403 ajeno a TOS y verificación), esa pasa a activa si la fallida lo sigue siendo. Motivo:
        `_porque_falla_la_activa`.
        """
        de, a = getattr(self, "_activa_sin_capacidad", None), getattr(self, "_cuenta_pedida", None)
        self._activa_sin_capacidad = None
        if not de or not a or de == a or not self._decide_la_activa(backend_model):
            return
        from .oauth_auth import seleccionar_cuenta_activa, correo_tapado
        try:
            hecho = seleccionar_cuenta_activa(a, exacta=True, solo_si_activa=de)
        except Exception as e:
            logger.warning(f"⚠️ [Antigravity] No se pudo pasar la activa a {correo_tapado(a)} ({type(e).__name__}).")
            return
        if hecho:
            porque = getattr(self, "_porque_falla_la_activa", None) or f"no tiene capacidad para '{backend_model}'"
            logger.warning(f"📌 [Antigravity] {correo_tapado(de)} {porque}: paso a {correo_tapado(a)} y me quedo "
                           f"con ella.")

    def _get_headers(self, cuenta_id: Optional[str] = None) -> dict:
        """Devuelve cabeceras y endpoint de la cuenta activa, o de `cuenta_id`; con `cuenta_id` no
        cambia la activa.

        Puede consultar a Google: nunca desde el bucle del proxy. Sin cuenta viva falla con el
        motivo.
        """
        token_de_prueba = getattr(self, "_token_de_prueba", None)
        if token_de_prueba:
            cuenta, token = {"usa_gcp_tos": getattr(self, "_gcp_de_prueba", None)}, token_de_prueba
            self._cuenta_en_uso = None
        else:
            from .oauth_auth import cargar_tokens, esta_apartada, esta_por_verificar
            cuenta = (cargar_tokens(cuenta_id=cuenta_id) if cuenta_id else cargar_tokens()) or {}
            if cuenta_id and esta_apartada(cuenta):
                # Una cuenta apartada (deshabilitada o pendiente de verificar) no se sirve ni
                # pedida por ID. El mensaje de error no incluye el correo.
                raise RuntimeError("Antigravity: la cuenta pedida está apartada (deshabilitada o por verificar): no "
                                   "se usa.")
            # Apartada: deshabilitada o con Google pidiendo verificarla.
            if not cuenta_id and esta_apartada(cuenta):
                from .oauth_auth import cuenta_activa_viva
                renovacion = getattr(self, "_renovacion", False)
                otra = None if renovacion else cuenta_activa_viva(
                    evitar_sin_capacidad_para=getattr(self, "_backend_de_las_cuentas", None))
                if not otra:
                    # Si alguna espera verificación, el error lo dice cuenta por cuenta; si todas
                    # son TOS, el de cuenta deshabilitada.
                    ninguna = None if renovacion else _ninguna_cuenta_puede()
                    if ninguna is not None:
                        raise ninguna
                    raise RuntimeError(_mensaje_de_cuenta_deshabilitada(
                        renovacion, por_verificar=renovacion and esta_por_verificar(cuenta)))
                cuenta = cargar_tokens(cuenta_id=otra) or {}
            self._cuenta_en_uso = cuenta_id or cuenta.get("email") or None
            # Un 200 quita la hora guardada de falta de cuota (`_con_cuota_otra_vez`), solo para
            # ese modelo. Los modelos apuntados se leen del fichero.
            from .oauth_auth import sin_cuota_por_modelo_de
            self._sin_cuota_guardada = set(sin_cuota_por_modelo_de(cuenta))
            token = obtener_access_token_valido(cuenta_id=cuenta_id or cuenta.get("email") or None)
        self._usar_endpoints_de(cuenta, token)
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": CLI_USER_AGENT,
            "Accept": "text/event-stream",
        }

    def resolver_proyecto(self) -> str:
        if self._project_id:
            return self._project_id
        self._project_id = DEFAULT_PROJECT_ID
        return self._project_id

    def _preparar_peticion(
        self,
        prompt: Optional[str],
        messages: Optional[List[Dict[str, Any]]],
        system_instruction: Optional[str],
        model: str,
        enable_thinking: bool,
        thinking_level: Optional[str],
        max_output_tokens: Optional[int],
        temperature: float,
        tools: Optional[List[Dict[str, Any]]],
        _cadena_modelos: Optional[List[str]],
        renovacion: bool = False,
    ) -> Tuple[List[str], bool, str, dict, str, Dict[str, Any]]:
        """Devuelve (cadena de relevo, enable_thinking, modelo de backend, cabeceras, url, cuerpo).

        `enable_thinking` sale apagado con nivel «none». Una renovación de caché usa el mismo
        modelo, sin margen de Hydrogen.
        """
        # `_get_headers` lo lee: una renovación no cambia la cuenta activa.
        self._renovacion = renovacion
        project_id = self.resolver_proyecto()
        # Cada intento lleva su conteo; en reintentos por 429 vale el de la llamada que respondió,
        # y tras un relevo el motivo del modelo que contestó.
        self.ultimo_uso = None
        self.ultimo_fin = None
        if _cadena_modelos is None:
            _cadena_modelos = construir_cadena_fallback(model, enable_thinking=enable_thinking, thinking_level=thinking_level)
        if thinking_level in ("none", "off", "0", "false") or not enable_thinking:
            enable_thinking = False

        backend_model, effective_level, accepts_thinking_config = resolver_nombre_backend(
            model, override_level=thinking_level
        )
        # «Ninguno» en un modelo que siempre piensa usa `low` (no su valor por defecto,
        # `_piensa_siempre`). `enable_thinking` sigue apagado para los reintentos.
        lo_minimo = not enable_thinking and _piensa_siempre(backend_model)
        if lo_minimo:
            backend_model, effective_level, _ = resolver_nombre_backend(model, override_level="low")
        # Con otro modelo se empieza de cero: una cuenta sin capacidad para el anterior puede
        # tenerla para este. Con el mismo, va la de `_probar_otra_cuenta`.
        if getattr(self, "_modelo_de_las_cuentas", None) != model:
            self._modelo_de_las_cuentas = model
            self._cuenta_pedida, self._cuentas_probadas, self._base_de_intentos = None, set(), 0
            self._prestadas_sin_cuota, self._fallo_de_la_activa, self._activa_sin_capacidad = 0, None, None
            self._apuntado_desde, self._saltadas_apuntadas, self._saltadas_sin_cuota = None, set(), set()
            self._porque_falla_la_activa = None
            if getattr(self, "_rol", None) == "conversational" and _cadena_modelos and model == _cadena_modelos[0]:
                _ELEGIDO_QUE_MANDA["conversational"] = backend_model
        # El modelo de backend del intento. `_get_headers` evita las cuentas sin capacidad para él.
        self._backend_de_las_cuentas = backend_model
        # Lo apuntado decide con qué cuenta se pide o si se salta el modelo. Se decide en cada
        # intento: la activa pudo cambiar desde el anterior (un 429).
        self._elegir_cuenta_por_capacidad(backend_model, model, _cadena_modelos, renovacion)
        headers = None
        while getattr(self, "_cuenta_pedida", None):
            cuenta_pedida = self._cuenta_pedida
            try:
                headers = self._get_headers(cuenta_pedida)
                break
            except Exception as e:
                # No se vuelve a la activa sin más: si está sin capacidad para este modelo se busca
                # otra, y sin ninguna se pasa al siguiente (`_SinCapacidadSabida`).
                from .oauth_auth import correo_tapado
                logger.warning(f"⚠️ [Antigravity] La otra cuenta ({correo_tapado(cuenta_pedida)}) no se pudo usar "
                               f"({type(e).__name__}): miro con cuál pedirlo.")
                self._cuenta_pedida = None
                self.__dict__.setdefault("_cuentas_probadas", set()).add(cuenta_pedida)
                self._elegir_cuenta_por_capacidad(backend_model, model, _cadena_modelos, renovacion)
        if headers is None:
            headers = self._get_headers()

        # `tope_salida` acota lo pedido a la capacidad real del modelo. No se recorta
        # `max_output_tokens`: viaja a reintentos y relevos, con techos distintos.
        _, real_max_out = resolver_limites_modelo(model)
        if max_output_tokens is None or max_output_tokens <= 0:
            tope_salida = real_max_out
        else:
            tope_salida = min(max_output_tokens, real_max_out)

        contents, sys_inst = convertir_mensajes_a_gemini(
            messages=messages,
            prompt=prompt,
            system_instruction=system_instruction,
            # Solo Gemini: la caché va por turnos.
            partir="gemini" in str(backend_model).lower(),
        )

        gen_config: Dict[str, Any] = {
            "maxOutputTokens": tope_salida,
            "temperature": temperature,
        }
        if lo_minimo:
            gen_config["thinkingConfig"] = {"include_thoughts": True, "thinking_level": "low"}
        elif enable_thinking and accepts_thinking_config:
            th_cfg: Dict[str, Any] = {"include_thoughts": True}
            if "claude" in backend_model:
                if effective_level == "low":
                    th_cfg["thinking_budget"] = 1024
                elif effective_level == "high":
                    th_cfg["thinking_budget"] = 8192
                else:
                    th_cfg["thinking_budget"] = 4096
                # En Claude el pensamiento se descuenta de `maxOutputTokens`; un presupuesto que no
                # quepa da 400. Por eso se suma a lo pedido, sin pasar del techo.
                gen_config["maxOutputTokens"] = min(tope_salida + th_cfg["thinking_budget"], real_max_out)
            elif "flash-lite" in backend_model:
                if effective_level == "low":
                    th_cfg["thinking_budget"] = 1024
                elif effective_level == "high":
                    th_cfg["thinking_level"] = "high"
                else:
                    th_cfg["thinking_level"] = "medium"
            else:
                th_cfg["thinking_level"] = effective_level
            gen_config["thinkingConfig"] = th_cfg
        # En gemini-4-hydrogen y gemini-3-flash el pensamiento cuenta en el tope; sin margen la
        # respuesta puede quedar vacía. Las renovaciones no llevan margen.
        if (re.match(r"gemini-4-hydrogen|gemini-3-flash$", str(backend_model)) and "thinkingConfig" in gen_config
                and not renovacion):
            margen = {"low": 1024, "medium": 2048}.get(gen_config["thinkingConfig"].get("thinking_level"), 4096)
            gen_config["maxOutputTokens"] = min(tope_salida + margen, real_max_out)

        req_inner: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_config,
        }
        if sys_inst:
            req_inner["systemInstruction"] = sys_inst

        if tools:
            tools_declarations = []
            for t in tools:
                if t.get("type") == "function" and t.get("function"):
                    tools_declarations.append(t["function"])
                elif "functionDeclarations" in t:
                    tools_declarations.extend(t["functionDeclarations"])
                elif "name" in t:
                    tools_declarations.append(t)
            if tools_declarations:
                req_inner["tools"] = [{"functionDeclarations": tools_declarations}]

        body = {
            "project": project_id,
            "model": backend_model,
            "requestType": "agent",
            "userAgent": "antigravity",
            "requestId": f"agent-{uuid.uuid4().hex}",
            "request": req_inner,
        }

        # Tras un relevo, la renovación de caché va al modelo que contestó. Solo se manda si sale
        # el mismo cuerpo del turno (`_huella_esperada`).
        self.huella_de_cache = _huella_de_cache(body)
        esperada = getattr(self, "_huella_esperada", None)
        if renovacion and esperada and esperada != self.huella_de_cache:
            raise RenovacionDistinta(f"Antigravity: la renovación de caché con '{backend_model}' no saldría igual que "
                                     f"la petición del turno; no se manda.")

        url = f"{self._active_endpoint}/v1internal:streamGenerateContent?alt=sse"
        return _cadena_modelos, enable_thinking, backend_model, headers, url, body

    def stream_generate_sync(
        self,
        prompt: Optional[str] = None,
        messages: Optional[List[Dict[str, Any]]] = None,
        system_instruction: Optional[str] = None,
        model: str = "gemini-3.8-flash",
        enable_thinking: bool = True,
        thinking_level: Optional[str] = None,
        max_output_tokens: Optional[int] = None,
        temperature: float = 0.7,
        tools: Optional[List[Dict[str, Any]]] = None,
        _intentos_cuentas: int = 0,
        _cadena_modelos: Optional[List[str]] = None,
        _indice_modelo: int = 0,
    ) -> Generator[Tuple[str, bool, Optional[Dict[str, Any]]], None, None]:
        """Emite tuplas (chunk_texto, es_pensamiento, function_call) en tiempo real.

        `es_pensamiento` marca el razonamiento interno; `function_call` trae la llamada a
        herramienta, si la hubo.
        """
        try:
            _cadena_modelos, enable_thinking, backend_model, headers, url, body = self._preparar_peticion(
                prompt, messages, system_instruction, model, enable_thinking, thinking_level,
                max_output_tokens, temperature, tools, _cadena_modelos,
            )
        except _SinCapacidadSabida as salto:
            # Ninguna cuenta tiene capacidad apuntada para este modelo, o cuota sabida:
            # pasa al siguiente modelo sin pedir nada.
            siguiente_modelo, indice_siguiente = self._siguiente_tras_un_salto(salto, _indice_modelo)
            if not siguiente_modelo:
                raise CadenaAgotada(f"Error {429 if isinstance(salto, _SinCuotaSabida) else 503} desde Antigravity: "
                                    f"ninguna cuenta con capacidad o cuota para {salto.backend}")
            yield from self.stream_generate_sync(
                prompt=prompt, messages=messages, system_instruction=system_instruction,
                model=siguiente_modelo, enable_thinking=enable_thinking, thinking_level=thinking_level,
                max_output_tokens=max_output_tokens, temperature=temperature, tools=tools,
                _cadena_modelos=salto.cadena, _indice_modelo=indice_siguiente,
            )
            return
        try:
            resp = requests.post(url, headers=headers, json=body, stream=True, timeout=90)
        except (requests.exceptions.RequestException, OSError) as e_net:
            from .oauth_auth import listar_cuentas
            total_cuentas = max(1, len(listar_cuentas()))
            max_intentos = total_cuentas * len(self._lista_de_endpoints())
            if _intentos_cuentas < (max_intentos - 1):
                self.rotar_endpoint_siguiente()
                logger.warning(
                    f"⚠️ [Antigravity] Fallo de conexión o timeout en endpoint '{url}': {e_net}. "
                    f"Reintentando en '{self._active_endpoint}'..."
                )
                yield from self.stream_generate_sync(
                    prompt=prompt,
                    messages=messages,
                    system_instruction=system_instruction,
                    model=model,
                    enable_thinking=enable_thinking,
                    thinking_level=thinking_level,
                    max_output_tokens=max_output_tokens,
                    temperature=temperature,
                    tools=tools,
                    _intentos_cuentas=_intentos_cuentas + 1,
                    _cadena_modelos=_cadena_modelos,
                    _indice_modelo=_indice_modelo,
                )
                return
            siguiente_modelo = self._modelo_de_relevo(
                504, True, backend_model, _cadena_modelos, _indice_modelo, False, "silencio"
            )
            if siguiente_modelo:
                yield from self.stream_generate_sync(
                    prompt=prompt, messages=messages, system_instruction=system_instruction,
                    model=siguiente_modelo, enable_thinking=enable_thinking, thinking_level=thinking_level,
                    max_output_tokens=max_output_tokens, temperature=temperature, tools=tools,
                    _cadena_modelos=_cadena_modelos, _indice_modelo=_indice_modelo + 1,
                )
                return
            raise RuntimeError(f"Error de red persistente conectando a Antigravity ({url}): {e_net}")
        if resp.status_code != 200:
            err_text = resp.text
            deshabilitada = _motivo_de_cuenta_deshabilitada(resp.status_code, err_text)
            verificar = None if deshabilitada else _motivo_de_cuenta_por_verificar(resp.status_code, err_text)
            if deshabilitada or verificar:
                cruzada = getattr(self, "_cuenta_pedida", None)
                no_sigue = self._apartar_cuenta_deshabilitada(deshabilitada or verificar["motivo"], True,
                                                              (verificar or {}).get("url"), bool(verificar))
                if no_sigue:
                    raise RuntimeError(no_sigue)
                if cruzada and not self._probar_otra_cuenta(
                        _intentos_cuentas, 503, backend_model,
                        "deshabilitada por Google" if deshabilitada else "Google pide verificarla"):
                    siguiente_modelo = self._modelo_de_relevo(503, True, backend_model, _cadena_modelos,
                                                              _indice_modelo, False, "capacidad")
                    if not siguiente_modelo:
                        raise CadenaAgotada(f"Error 503 desde Antigravity ({url}): ninguna cuenta con capacidad")
                    yield from self.stream_generate_sync(
                        prompt=prompt, messages=messages, system_instruction=system_instruction,
                        model=siguiente_modelo, enable_thinking=enable_thinking, thinking_level=thinking_level,
                        max_output_tokens=max_output_tokens, temperature=temperature, tools=tools,
                        _cadena_modelos=_cadena_modelos, _indice_modelo=_indice_modelo + 1,
                    )
                    return
                yield from self.stream_generate_sync(
                    prompt=prompt, messages=messages, system_instruction=system_instruction,
                    model=model, enable_thinking=enable_thinking, thinking_level=thinking_level,
                    max_output_tokens=max_output_tokens, temperature=temperature, tools=tools,
                    _intentos_cuentas=_intentos_cuentas, _cadena_modelos=_cadena_modelos,
                    _indice_modelo=_indice_modelo,
                )
                return
            clase = _clase_de_fallo(resp.status_code, err_text)
            sin_cuota = clase != "otro"
            if clase == "capacidad":
                self._capacidad_de_un_endpoint(backend_model, url, err_text)
            if sin_cuota and self._reintentar_mismo_modelo(clase, _intentos_cuentas, resp.status_code, backend_model,
                                                           err_text):
                yield from self.stream_generate_sync(
                    prompt=prompt,
                    messages=messages,
                    system_instruction=system_instruction,
                    model=model,
                    enable_thinking=enable_thinking,
                    thinking_level=thinking_level,
                    max_output_tokens=max_output_tokens,
                    temperature=temperature,
                    tools=tools,
                    _intentos_cuentas=_intentos_cuentas + 1,
                    _cadena_modelos=_cadena_modelos,
                    _indice_modelo=_indice_modelo,
                )
                return
            # Llamar en posición, no por nombre: los dobles de test lo sustituyen por
            # `lambda *a`.
            siguiente_modelo = self._modelo_de_relevo(
                resp.status_code, sin_cuota, backend_model, _cadena_modelos, _indice_modelo, False, clase
            )
            if siguiente_modelo:
                yield from self.stream_generate_sync(
                    prompt=prompt,
                    messages=messages,
                    system_instruction=system_instruction,
                    model=siguiente_modelo,
                    enable_thinking=enable_thinking,
                    thinking_level=thinking_level,
                    max_output_tokens=max_output_tokens,
                    temperature=temperature,
                    tools=tools,
                    _cadena_modelos=_cadena_modelos,
                    _indice_modelo=_indice_modelo + 1,
                )
                return
            # Sin cuota ni capacidad en toda la cadena: `CadenaAgotada`, que Atlas no reintenta. Si
            # alguna cuenta espera verificación: `NingunaCuentaPuede`.
            ninguna = _ninguna_cuenta_puede() if sin_cuota else None
            if ninguna is not None:
                raise ninguna
            raise (CadenaAgotada if sin_cuota else RuntimeError)(
                self._error_final(resp.status_code, clase, url, err_text))

        self.modelo_activo_real = backend_model
        self._anotar_que_contesta(_cadena_modelos, _indice_modelo)
        if _indice_modelo == 0 and getattr(self, "_activa_sin_capacidad", None) and getattr(self, "_cuenta_pedida", None):
            self._quedarse_con_la_que_contesta(backend_model)
        primer_trozo = True
        for raw_line in resp.iter_lines():
            if not raw_line:
                continue
            line = raw_line.decode("utf-8")
            if line.startswith("data:"):
                json_str = line[len("data:"):].strip()
                if not json_str:
                    continue
                try:
                    payload = json.loads(json_str)
                except json.JSONDecodeError:
                    continue
                if primer_trozo:
                    primer_trozo = False
                    aviso = _aviso_de_retirada(payload)
                    if aviso is not None:
                        siguiente_modelo = self._modelo_de_relevo(
                            404, False, backend_model, _cadena_modelos, _indice_modelo, True
                        )
                        if siguiente_modelo:
                            yield from self.stream_generate_sync(
                                prompt=prompt,
                                messages=messages,
                                system_instruction=system_instruction,
                                model=siguiente_modelo,
                                enable_thinking=enable_thinking,
                                thinking_level=thinking_level,
                                max_output_tokens=max_output_tokens,
                                temperature=temperature,
                                tools=tools,
                                _cadena_modelos=_cadena_modelos,
                                _indice_modelo=_indice_modelo + 1,
                            )
                            return
                        raise RuntimeError(f"Error 404 desde Antigravity ({url}): '{backend_model}' está retirado: {aviso[:160]}")
                try:
                    self._capturar_uso(payload)
                    candidates = payload.get("response", {}).get("candidates") or payload.get("candidates") or []
                    for c in candidates:
                        self.ultimo_fin = c.get("finishReason") or self.ultimo_fin
                        parts = c.get("content", {}).get("parts", [])
                        for part in parts:
                            if "functionCall" in part:
                                fc = part["functionCall"]
                                yield ("", False, fc)
                            elif "text" in part:
                                texto = part.get("text", "")
                                if not texto:
                                    continue
                                es_pensamiento = bool(part.get("thought", False))
                                yield (texto, es_pensamiento, None)
                except json.JSONDecodeError:
                    continue

    async def stream_generate_async(
        self,
        prompt: Optional[str] = None,
        messages: Optional[List[Dict[str, Any]]] = None,
        system_instruction: Optional[str] = None,
        model: str = "gemini-3.8-flash",
        enable_thinking: bool = True,
        thinking_level: Optional[str] = None,
        max_output_tokens: Optional[int] = None,
        temperature: float = 0.7,
        tools: Optional[List[Dict[str, Any]]] = None,
        _intentos_cuentas: int = 0,
        _cadena_modelos: Optional[List[str]] = None,
        _indice_modelo: int = 0,
        sin_relevo: bool = False,
        renovacion: bool = False,
        plazo_de_quien_llama: Optional[float] = None,
        reloj_por_trozo: bool = False,
        rol: Optional[str] = None,
    ) -> AsyncGenerator[Tuple[str, bool, Optional[Dict[str, Any]]], None]:
        """Emite tuplas (chunk_texto, es_pensamiento, function_call) en tiempo real, sin búfer.

        `sin_relevo` no rota endpoint, cuenta ni modelo; `renovacion` implica `sin_relevo` y no
        añade margen de pensamiento.
        """
        sin_relevo = sin_relevo or renovacion
        # El reloj de la cadena arranca con la petición, no con cada intento ni cada relevo.
        if _cadena_modelos is None or getattr(self, "_inicio_de_la_cadena", None) is None:
            self._inicio_de_la_cadena = time.monotonic()
            self._ultimo_trozo = None
            self._plazo_de_quien_llama, self._reloj_por_trozo = plazo_de_quien_llama, bool(reloj_por_trozo)
            self._rol = rol
        # Se prepara en un hilo: refrescar el token OAuth puede tardar hasta 15 s
        # (requests.post) y, en el bucle del proxy, bloquearía el resto de peticiones.
        try:
            _cadena_modelos, enable_thinking, backend_model, headers, url, body = await asyncio.to_thread(
                self._preparar_peticion,
                prompt, messages, system_instruction, model, enable_thinking, thinking_level,
                max_output_tokens, temperature, tools, _cadena_modelos, renovacion=renovacion,
            )
        except _SinCapacidadSabida as salto:
            # Sin llamar a Google ni gastar el plazo de la cadena: si ninguna cuenta tiene
            # capacidad apuntada, se pasa al siguiente modelo.
            siguiente_modelo, indice_siguiente = ((None, 0) if sin_relevo
                                                  else self._siguiente_tras_un_salto(salto, _indice_modelo))
            if not siguiente_modelo:
                raise CadenaAgotada(f"Error {429 if isinstance(salto, _SinCuotaSabida) else 503} desde Antigravity: "
                                    f"ninguna cuenta con capacidad o cuota para {salto.backend}")
            async for chunk in self.stream_generate_async(
                prompt=prompt, messages=messages, system_instruction=system_instruction,
                model=siguiente_modelo, enable_thinking=enable_thinking, thinking_level=thinking_level,
                max_output_tokens=max_output_tokens, temperature=temperature, tools=tools,
                _cadena_modelos=salto.cadena, _indice_modelo=indice_siguiente,
            ):
                yield chunk
            return

        # El plazo es por silencio, no por duración: `sock_read=180` (180 s sin recibir
        # bytes) y `sock_connect=30` para abrir la conexión.
        plazo = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=180)
        # Espera las cabeceras de Google, como mucho `PLAZO_DE_LA_CADENA_SEG` si se puede relevar.
        # Sin tiempo para otro intento, `CadenaAgotada`.
        plazo_cabeceras = _plazo_de_cabeceras(body)
        plazo_entero = plazo_cabeceras
        if not sin_relevo:
            # La cadena dura lo que espera quien llama. Si ya salió algún trozo, el reloj
            # es el del silencio desde ese trozo (`PLAZO_DE_LA_CADENA_SEG`).
            plazo_cadena = _plazo_de_la_cadena_para(getattr(self, "_plazo_de_quien_llama", None))
            ultimo = getattr(self, "_ultimo_trozo", None)
            if getattr(self, "_reloj_por_trozo", False) and ultimo is not None:
                plazo_reloj, queda = PLAZO_TRAS_UN_TROZO_SEG, PLAZO_TRAS_UN_TROZO_SEG - (time.monotonic() - ultimo)
            else:
                plazo_reloj = plazo_cadena
                queda = plazo_cadena - (time.monotonic() - self._inicio_de_la_cadena)
            if queda <= _MINIMO_PARA_UN_INTENTO_SEG:
                logger.warning(f"⏱️ [Antigravity] {plazo_reloj:.0f} s sin que ningún modelo de la cadena "
                               f"empezara a contestar: no pruebo '{backend_model}' ({_indice_modelo + 1}/"
                               f"{len(_cadena_modelos)}).")
                raise CadenaAgotada(
                    f"Antigravity no pudo contestar a tiempo: en {plazo_reloj:.0f} s ningún modelo de la "
                    f"cadena de relevo empezó a responder (iba por {backend_model}).")
            escala = plazo_cadena / PLAZO_DE_LA_CADENA_SEG if PLAZO_DE_LA_CADENA_SEG > 0 else 1.0
            # Plazo por tamaño, sin el recorte de la cadena. Un silencio solo apunta la cuenta si
            # el intento tuvo el plazo entero (ver `_SinCabeceras`).
            plazo_entero = plazo_cabeceras * max(1.0, escala)
            plazo_cabeceras = _plazo_del_intento(
                plazo_cabeceras, queda, len(_cadena_modelos) - _indice_modelo, _indice_modelo == 0, escala)
        # Si ya salió algún trozo, el corte no se reintenta: repetiría texto y cada functionCall ya
        # enviados. Un corte con solo pensamiento sí se reintenta.
        emitido = False
        vacia_siguiente = None
        fin = None

        try:
            async with aiohttp.ClientSession() as session:
                async with _ConPlazoDeCabeceras(session.post(url, headers=headers, json=body, timeout=plazo),
                                                plazo_cabeceras) as resp:
                    if resp.status != 200:
                        text_err = await resp.text()
                        # Un 403 TOS_VIOLATION deshabilita la cuenta, también en una renovación (va
                        # antes de `sin_relevo`); si no lo es, se reintenta con otra viva.
                        deshabilitada = _motivo_de_cuenta_deshabilitada(resp.status, text_err)
                        # Un 403 VALIDATION_REQUIRED pide verificar la cuenta, no el modelo: se
                        # aparta ya, con marca recuperable, y la activa pasa a la mejor sana.
                        verificar = None if deshabilitada else _motivo_de_cuenta_por_verificar(resp.status, text_err)
                        if deshabilitada or verificar:
                            cruzada = getattr(self, "_cuenta_pedida", None)
                            no_sigue = await asyncio.to_thread(
                                self._apartar_cuenta_deshabilitada, deshabilitada or verificar["motivo"],
                                not sin_relevo, (verificar or {}).get("url"), bool(verificar))
                            if no_sigue:
                                raise RuntimeError(no_sigue)
                            if cruzada and not await asyncio.to_thread(
                                    self._probar_otra_cuenta, _intentos_cuentas, 503, backend_model,
                                    "deshabilitada por Google" if deshabilitada else "Google pide verificarla"):
                                # Si no queda ninguna otra cuenta para este modelo, se releva. La
                                # activa ya se probó.
                                siguiente_modelo = self._modelo_de_relevo(
                                    503, True, backend_model, _cadena_modelos, _indice_modelo, False, "capacidad")
                                if not siguiente_modelo:
                                    raise CadenaAgotada(
                                        f"Error 503 desde Antigravity ({url}): ninguna cuenta con capacidad")
                                async for chunk in self.stream_generate_async(
                                    prompt=prompt, messages=messages, system_instruction=system_instruction,
                                    model=siguiente_modelo, enable_thinking=enable_thinking,
                                    thinking_level=thinking_level, max_output_tokens=max_output_tokens,
                                    temperature=temperature, tools=tools, _cadena_modelos=_cadena_modelos,
                                    _indice_modelo=_indice_modelo + 1,
                                ):
                                    emitido = emitido or not chunk[1]
                                    yield chunk
                                return
                            async for chunk in self.stream_generate_async(
                                prompt=prompt, messages=messages, system_instruction=system_instruction,
                                model=model, enable_thinking=enable_thinking, thinking_level=thinking_level,
                                max_output_tokens=max_output_tokens, temperature=temperature, tools=tools,
                                _intentos_cuentas=_intentos_cuentas, _cadena_modelos=_cadena_modelos,
                                _indice_modelo=_indice_modelo,
                            ):
                                emitido = emitido or not chunk[1]
                                yield chunk
                            return
                        if sin_relevo:
                            raise RuntimeError(f"Error {resp.status} desde Antigravity ({url}): {text_err}")
                        clase = _clase_de_fallo(resp.status, text_err)
                        sin_cuota = clase != "otro"
                        if clase == "capacidad":
                            await asyncio.to_thread(self._capacidad_de_un_endpoint, backend_model, url, text_err)
                        # Rotar la cuenta va en un hilo: el candado de tokens puede estar cogido
                        # hasta 15 s por un refresco.
                        if sin_cuota and await asyncio.to_thread(
                                self._reintentar_mismo_modelo, clase, _intentos_cuentas, resp.status, backend_model,
                                text_err):
                            async for chunk in self.stream_generate_async(
                                prompt=prompt,
                                messages=messages,
                                system_instruction=system_instruction,
                                model=model,
                                enable_thinking=enable_thinking,
                                thinking_level=thinking_level,
                                max_output_tokens=max_output_tokens,
                                temperature=temperature,
                                tools=tools,
                                _intentos_cuentas=_intentos_cuentas + 1,
                                _cadena_modelos=_cadena_modelos,
                                _indice_modelo=_indice_modelo,
                            ):
                                emitido = emitido or not chunk[1]
                                yield chunk
                            return
                        # Ante un 401 o 403 sin clasificar, prueba el modelo con otra cuenta sana;
                        # si contesta, esa pasa a activa. Solo después se baja de modelo.
                        if (not sin_cuota and _fallo_de_cuenta_sin_conocer(resp.status, backend_model)
                                and await asyncio.to_thread(
                                    self._probar_otra_cuenta, _intentos_cuentas, resp.status, backend_model,
                                    f"no contestó ({resp.status})", "otro")):
                            async for chunk in self.stream_generate_async(
                                prompt=prompt, messages=messages, system_instruction=system_instruction,
                                model=model, enable_thinking=enable_thinking, thinking_level=thinking_level,
                                max_output_tokens=max_output_tokens, temperature=temperature, tools=tools,
                                _intentos_cuentas=_intentos_cuentas, _cadena_modelos=_cadena_modelos,
                                _indice_modelo=_indice_modelo,
                            ):
                                emitido = emitido or not chunk[1]
                                yield chunk
                            return
                        # Llamar en posición, no por nombre: los dobles de test lo sustituyen por
                        # `lambda *a`.
                        siguiente_modelo = self._modelo_de_relevo(
                            resp.status, sin_cuota, backend_model, _cadena_modelos, _indice_modelo, False, clase
                        )
                        if siguiente_modelo:
                            async for chunk in self.stream_generate_async(
                                prompt=prompt,
                                messages=messages,
                                system_instruction=system_instruction,
                                model=siguiente_modelo,
                                enable_thinking=enable_thinking,
                                thinking_level=thinking_level,
                                max_output_tokens=max_output_tokens,
                                temperature=temperature,
                                tools=tools,
                                _cadena_modelos=_cadena_modelos,
                                _indice_modelo=_indice_modelo + 1,
                            ):
                                emitido = emitido or not chunk[1]
                                yield chunk
                            return
                        # Sin cuota ni capacidad en toda la cadena: `CadenaAgotada`, que Atlas no
                        # repite. Si ninguna puede y alguna pide verificación:
                        # `NingunaCuentaPuede`.
                        if sin_cuota:
                            ninguna = await asyncio.to_thread(_ninguna_cuenta_puede)
                            if ninguna is not None:
                                raise ninguna
                        raise (CadenaAgotada if sin_cuota else RuntimeError)(
                            self._error_final(resp.status, clase, url, text_err))

                    self.modelo_activo_real = backend_model
                    # Si contestó un modelo de reserva, el proxy se lo comunica a Atlas
                    # para renovar la caché con él.
                    self.indice_que_contesto = _indice_modelo
                    self._anotar_que_contesta(_cadena_modelos, _indice_modelo)
                    if not sin_relevo:
                        # Una renovación de caché no cuenta: no contesta a nadie.
                        self._anotar_ultima_respuesta(backend_model, _cadena_modelos, _indice_modelo)
                    if (_indice_modelo == 0 and not sin_relevo and getattr(self, "_activa_sin_capacidad", None)
                            and getattr(self, "_cuenta_pedida", None)):
                        # Si el elegido lo contesta otra cuenta y la activa no tenía capacidad
                        # (o dio un fallo de cuenta no clasificado), esa otra pasa a ser la activa.
                        await asyncio.to_thread(self._quedarse_con_la_que_contesta, backend_model)
                    # El aviso de una cuenta apartada por verificación indica con cuál se sigue.
                    cuenta_ok = getattr(self, "_cuenta_en_uso", None)
                    _cuenta_contesta(cuenta_ok)
                    # Solo vale lo sin cuota de este modelo o de la cuenta entera;
                    # el 200 de una reserva no dice nada del elegido.
                    guardadas = getattr(self, "_sin_cuota_guardada", None) or set()
                    guardadas = guardadas if isinstance(guardadas, set) else set()
                    en_fichero = bool(guardadas & {str(backend_model), _TODA_LA_CUENTA})
                    if cuenta_ok and (en_fichero or _clave_sin_cuota(cuenta_ok, backend_model) in _SIN_CUOTA_HASTA
                                      or _clave_sin_cuota(cuenta_ok, None) in _SIN_CUOTA_HASTA):
                        await asyncio.to_thread(_con_cuota_otra_vez, cuenta_ok, en_fichero, backend_model)
                        self._sin_cuota_guardada = guardadas - {str(backend_model), _TODA_LA_CUENTA}
                    primer_trozo = True
                    async for raw_line in resp.content:
                        line = raw_line.decode("utf-8").strip()
                        if line.startswith("data:"):
                            json_str = line[len("data:"):].strip()
                            if not json_str:
                                continue
                            try:
                                payload = json.loads(json_str)
                            except json.JSONDecodeError:
                                continue
                            if primer_trozo:
                                primer_trozo = False
                                aviso = _aviso_de_retirada(payload)
                                if aviso is not None:
                                    # Un aviso de modelo retirado no se entrega a Atlas como
                                    # respuesta (ver `_aviso_de_retirada`).
                                    siguiente_modelo = None if sin_relevo else self._modelo_de_relevo(
                                        404, False, backend_model, _cadena_modelos, _indice_modelo, True
                                    )
                                    if siguiente_modelo:
                                        async for chunk in self.stream_generate_async(
                                            prompt=prompt,
                                            messages=messages,
                                            system_instruction=system_instruction,
                                            model=siguiente_modelo,
                                            enable_thinking=enable_thinking,
                                            thinking_level=thinking_level,
                                            max_output_tokens=max_output_tokens,
                                            temperature=temperature,
                                            tools=tools,
                                            _cadena_modelos=_cadena_modelos,
                                            _indice_modelo=_indice_modelo + 1,
                                        ):
                                            emitido = emitido or not chunk[1]
                                            yield chunk
                                        return
                                    raise RuntimeError(
                                        f"Error 404 desde Antigravity ({url}): '{backend_model}' está retirado: {aviso[:160]}"
                                    )
                            try:
                                self._capturar_uso(payload)
                                candidates = payload.get("response", {}).get("candidates") or payload.get("candidates") or []
                                for c in candidates:
                                    fin = c.get("finishReason") or fin
                                    self.ultimo_fin = fin
                                    parts = c.get("content", {}).get("parts", [])
                                    for part in parts:
                                        if "functionCall" in part:
                                            fc = part["functionCall"]
                                            emitido = True
                                            self._ultimo_trozo = time.monotonic()
                                            yield ("", False, fc)
                                        elif "text" in part:
                                            texto = part.get("text", "")
                                            if not texto:
                                                continue
                                            es_pensamiento = bool(part.get("thought", False))
                                            emitido = emitido or not es_pensamiento
                                            # El reloj de la cadena empieza a contar aquí.
                                            self._ultimo_trozo = time.monotonic()
                                            yield (texto, es_pensamiento, None)
                            except json.JSONDecodeError:
                                continue
                    # Sin texto ni llamada pasa al siguiente modelo, salvo corte por tope o
                    # seguridad: otro modelo no arregla un `max_tokens` pequeño.
                    vacia_siguiente = None if (emitido or sin_relevo or fin in _FIN_QUE_NO_ES_SILENCIO) else self._modelo_de_relevo(
                        200, True, backend_model, _cadena_modelos, _indice_modelo, False, "vacia"
                    )
            if vacia_siguiente:
                async for chunk in self.stream_generate_async(
                    prompt=prompt, messages=messages, system_instruction=system_instruction,
                    model=vacia_siguiente, enable_thinking=enable_thinking, thinking_level=thinking_level,
                    max_output_tokens=max_output_tokens, temperature=temperature, tools=tools,
                    _cadena_modelos=_cadena_modelos, _indice_modelo=_indice_modelo + 1,
                ):
                    emitido = emitido or not chunk[1]
                    yield chunk
                return
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e_conn:
            if emitido:
                # El mensaje lleva solo el tipo del error: el proxy busca códigos de estado en él,
                # y así un corte de red no parece un 400.
                logger.warning(f"⚠️ [Antigravity] Stream cortado a mitad de la respuesta en '{url}': {e_conn}")
                raise RuntimeError(
                    f"El stream de Antigravity se cortó a mitad de la respuesta "
                    f"({type(e_conn).__name__}). Lo ya emitido no se repite."
                )
            from .oauth_auth import listar_cuentas
            # Se ejecuta en un hilo: leer los tokens puede reintentar ~1 s si el fichero
            # no se deja leer.
            total_cuentas = max(1, len(await asyncio.to_thread(listar_cuentas)))
            max_intentos = total_cuentas * len(self._lista_de_endpoints())
            # Un silencio de 180 s sin ningún byte se atribuye al modelo, no a la red:
            # se reintenta una vez y luego se pasa al siguiente de la cadena.
            if isinstance(e_conn, asyncio.TimeoutError):
                max_intentos = min(max_intentos, 2)
            # Sin cabeceras en plazo se pasa al siguiente modelo sin repetirlo. Cada modelo tiene
            # su parte (`_plazo_del_intento`) para que la cola se pruebe.
            if isinstance(e_conn, _SinCabeceras):
                logger.warning(f"⏱️ [Antigravity] '{backend_model}' no empezó a contestar en {plazo_cabeceras:.0f} s "
                               f"('{url}'): paso al siguiente de la cadena.")
                max_intentos = 0
                if not sin_relevo:
                    self.rotar_endpoint_siguiente()
                    # Solo se marca la cuenta como sin capacidad si el modelo tuvo su plazo entero:
                    # un plazo recortado por la cadena no dice nada de la cuenta.
                    if plazo_cabeceras >= plazo_entero - 1e-6:
                        await asyncio.to_thread(self._apuntar_sin_capacidad, getattr(self, "_cuenta_en_uso", None),
                                                backend_model, f"sin mandar ni las cabeceras en {plazo_cabeceras:.0f} s")
            if _intentos_cuentas < (max_intentos - 1) and not sin_relevo:
                self.rotar_endpoint_siguiente()
                logger.warning(
                    f"⚠️ [Antigravity] Fallo de conexión o timeout en endpoint '{url}': {e_conn}. "
                    f"Reintentando con endpoint '{self._active_endpoint}'..."
                )
                async for chunk in self.stream_generate_async(
                    prompt=prompt,
                    messages=messages,
                    system_instruction=system_instruction,
                    model=model,
                    enable_thinking=enable_thinking,
                    thinking_level=thinking_level,
                    max_output_tokens=max_output_tokens,
                    temperature=temperature,
                    tools=tools,
                    _intentos_cuentas=_intentos_cuentas + 1,
                    _cadena_modelos=_cadena_modelos,
                    _indice_modelo=_indice_modelo,
                ):
                    yield chunk
                return
            siguiente_modelo = None if sin_relevo else self._modelo_de_relevo(
                504, True, backend_model, _cadena_modelos, _indice_modelo, False, "silencio"
            )
            if siguiente_modelo:
                async for chunk in self.stream_generate_async(
                    prompt=prompt, messages=messages, system_instruction=system_instruction,
                    model=siguiente_modelo, enable_thinking=enable_thinking, thinking_level=thinking_level,
                    max_output_tokens=max_output_tokens, temperature=temperature, tools=tools,
                    _cadena_modelos=_cadena_modelos, _indice_modelo=_indice_modelo + 1,
                ):
                    yield chunk
                return
            # Al final de la cadena lanza `CadenaAgotada`; en una renovación (sin relevo),
            # `RuntimeError`.
            raise (RuntimeError if sin_relevo else CadenaAgotada)(
                f"Error de red persistente conectando a Antigravity ({url}): {e_conn}")


# Proporciones con nombre para imágenes de documento: «horizontal» es el ancho de una
# página o diapositiva; las demás, como «16:9», se dan en número.
_PROPORCIONES_CON_NOMBRE = {"horizontal": (16, 9), "apaisada": (16, 9), "panoramica": (21, 9), "vertical": (9, 16),
                            "retrato": (3, 4), "cuadrada": (1, 1), "cuadrado": (1, 1)}


def medidas_de_proporcion(proporcion: Optional[str], lado: int = 1280) -> Optional[Tuple[int, int]]:
    """`(ancho, alto)` en píxeles para una proporción («16:9», «4x3», «horizontal»), con el lado
    mayor en `lado` y múltiplos de 16; None si no se entiende o pasa de 3:1.
    """
    import unicodedata
    texto = unicodedata.normalize("NFD", str(proporcion or "").strip().lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    if not texto:
        return None
    par = _PROPORCIONES_CON_NOMBRE.get(texto)
    if par is None:
        hallado = re.fullmatch(r"(\d{1,2}(?:[.,]\d{1,2})?)\s*[:x×/]\s*(\d{1,2}(?:[.,]\d{1,2})?)", texto)
        if not hallado:
            return None
        par = (float(hallado.group(1).replace(",", ".")), float(hallado.group(2).replace(",", ".")))
    a, b = float(par[0]), float(par[1])
    if a <= 0 or b <= 0 or max(a, b) / min(a, b) > 3.0:
        return None
    if a >= b:
        return int(lado), max(16, int(round(lado * b / a / 16.0)) * 16)
    return max(16, int(round(lado * a / b / 16.0)) * 16), int(lado)


# Cada cuenta se prueba con su token y su endpoint, sin cambiar la activa. Todo el proceso queda
# dentro de `_TOPE_DE_GOOGLE_IMAGEN_SEG`.

# Tope total del motor de Google, entre todos sus intentos y pausas. Un intento en marcha no se
# corta: su plazo de 12 s por lectura sigue igual.
_TOPE_DE_GOOGLE_IMAGEN_SEG = 90.0
# Pausa antes de repetir tras un fallo pasajero. Corre en el hilo del executor
# (`generar_imagen_async`): `time.sleep` no para la conversación.
_PAUSA_DE_REINTENTO_IMAGEN_SEG = 2.5
# Errores del servidor de Google que se tratan como pasajeros, no como cuota agotada.
_ESTADOS_PASAJEROS_IMAGEN = (500, 502, 503, 504)

# Pollinations: límite gratis de una imagen cada 45 s por IP. Si una petición lo supera o falla, la
# siguiente espera 46 s.
_POLLINATIONS_MOTOR = "flux"
_POLLINATIONS_PLAZO_SEG = 45
_POLLINATIONS_ESPACIO_SEG = 46.0
# Instante (`time.monotonic`) de la última petición a Pollinations, con respuesta o fallo, de esta
# generación o de otra. None si no hubo.
_POLLINATIONS_ULTIMA: Optional[float] = None
_CANDADO_POLLINATIONS = threading.Lock()

_CORREO = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _texto_limpio(texto: Any, tope: Optional[int] = None) -> str:
    """Texto de una línea, sin llaves ni correos y recortado a `tope`; va al registro, a la tarjeta
    y a Atlas.
    """
    limpio = _CORREO.sub("<cuenta>", str(texto or ""))
    limpio = " ".join(limpio.replace("{", " ").replace("}", " ").split())
    if tope and len(limpio) > tope:
        limpio = limpio[: tope - 1].rstrip() + "…"
    return limpio


def _y(trozos: List[str]) -> str:
    """«a», «a y b», «a, b y c»."""
    trozos = [t for t in trozos if t]
    return trozos[0] if len(trozos) == 1 else (", ".join(trozos[:-1]) + " y " + trozos[-1]) if trozos else ""


def _lo_que_dijo_google(texto: str) -> str:
    """Devuelve el `error.status` y el `error.message` del JSON de un error de Google; si no es
    JSON, sus primeros 160 caracteres.
    """
    try:
        datos = json.loads(texto)
        if isinstance(datos, list) and datos:
            datos = datos[0]
        error = datos.get("error") if isinstance(datos, dict) else None
        if isinstance(error, dict):
            corto = ": ".join(str(error.get(k)).strip() for k in ("status", "message") if error.get(k))
            if corto:
                return _texto_limpio(corto, 160)
    except (ValueError, TypeError, AttributeError):
        pass
    return _texto_limpio(texto, 160)


def _cuentas_para_imagen(cuentas: Any) -> List[Optional[str]]:
    """Cuentas para pedir una imagen: la activa primero y el resto en orden de
    `rotar_cuenta_siguiente`; `[None]` sin ids, `[]` si todas se excluyen. Excluye deshabilitadas
    y apartadas (`esta_apartada`).
    """
    from .oauth_auth import esta_apartada
    todas = list(cuentas or [])
    lista = [c for c in todas if isinstance(c, dict) and c.get("id")]
    if len(lista) <= 1 or len(lista) != len(todas):
        return [] if len(lista) == len(todas) == 1 and esta_apartada(lista[0]) else [None]
    activa = next((i for i, c in enumerate(lista) if c.get("activa")), 0)
    ids = [str(c["id"]) for c in lista[activa:] + lista[:activa] if not esta_apartada(c)]
    return ids


def _un_intento_de_imagen(cliente: "AntigravityClient", cabeceras: dict, body: dict, plazo: float,
                          intento: int) -> Dict[str, Any]:
    """Devuelve `{clase, estado, detalle}`: «imagen», «sin_imagen», «cuota» (429), «pasajero» (5xx),
    «corte» o «corte_a_mitad», «sesion» (401), «permiso» (403), «peticion» (400), «otro» o
    «excepcion».
    """
    import base64
    t0 = None
    primer_data = None
    url = f"{cliente._active_endpoint}/v1internal:streamGenerateContent?alt=sse"
    try:
        t0 = time.monotonic()
        resp = requests.post(url, headers=cabeceras, json=body, stream=True, timeout=plazo)
        estado = resp.status_code
        logger.info(f"[Antigravity Image] cabeceras a los {time.monotonic() - t0:.1f} s "
                    f"(intento {intento}, estado {estado})")
        if estado == 200:
            # Texto del stream, sin pensamientos. No se usa `resp.text`: el stream ya se consumió y
            # requests lanza «content already consumed».
            dichos, final = [], ""
            for raw_line in resp.iter_lines():
                if not raw_line or not raw_line.startswith(b"data:"):
                    continue
                if primer_data is None:
                    primer_data = time.monotonic() - t0
                line = raw_line.decode("utf-8")[5:].strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                    respuesta = payload.get("response") if isinstance(payload.get("response"), dict) else payload
                    bloqueo = (respuesta.get("promptFeedback") or {}).get("blockReason")
                    if bloqueo:
                        final = str(bloqueo)
                    for c in respuesta.get("candidates") or payload.get("candidates") or []:
                        for p in (c.get("content") or {}).get("parts") or []:
                            if "inlineData" in p:
                                inline = p["inlineData"]
                                img_bytes = base64.b64decode(inline.get("data", ""))
                                logger.info(f"[Antigravity Image] primer trozo a los {primer_data:.1f} s "
                                            f"(intento {intento}); la imagen, a los {time.monotonic() - t0:.1f} s")
                                return {"clase": "imagen", "estado": 200, "bytes": img_bytes,
                                        "mime": inline.get("mimeType", "image/jpeg")}
                            if p.get("text") and not p.get("thought"):
                                dichos.append(str(p["text"]))
                        if c.get("finishReason") and c.get("finishReason") != "STOP":
                            final = str(c.get("finishReason"))
                except Exception:
                    continue
            logger.info(f"[Antigravity Image] sin imagen a los {time.monotonic() - t0:.1f} s (intento {intento}, "
                        + (f"primer trozo a los {primer_data:.1f} s)" if primer_data is not None
                           else "sin ningún «data:»)"))
            # Los trozos se unen sin separador: Google corta por tokens y cada uno trae sus
            # espacios. `_texto_limpio` reduce los dobles.
            dijo = _texto_limpio("".join(dichos), 300)
            if not dijo and final:
                dijo = f"terminó con el motivo {final}"
            return {"clase": "sin_imagen", "estado": 200, "dijo": dijo, "detalle": dijo}
        try:
            texto = resp.text or ""
        except Exception:
            texto = ""
        # 429 o 503 con RESOURCE_EXHAUSTED, MODEL_CAPACITY_EXHAUSTED o «No capacity available»
        # es del servidor, no de la cuenta: se mira antes que la cuota.
        if any(marca in texto for marca in _MARCAS_DE_CAPACIDAD):
            clase = "pasajero"
        elif estado == 429 or "RESOURCE_EXHAUSTED" in texto:
            clase = "cuota"
        elif estado in _ESTADOS_PASAJEROS_IMAGEN:
            clase = "pasajero"
        elif estado == 401:
            clase = "sesion"
        elif estado == 403:
            # Un 403 se trata como falta de permiso, no como sesión caducada: se pasa a la cuenta
            # siguiente sin repetir, y no se afirma la causa.
            clase = "permiso"
        elif estado == 400:
            clase = "peticion"
        else:
            clase = "otro"
        # El motivo de TOS_VIOLATION está en `error.details`: se mira en el cuerpo entero,
        # no en `detalle`, que solo guarda `status` y `message`.
        return {"clase": clase, "estado": estado, "detalle": _lo_que_dijo_google(texto),
                "deshabilitada": _motivo_de_cuenta_deshabilitada(estado, texto)}
    except (requests.exceptions.RequestException, OSError) as e_net:
        cliente.rotar_endpoint_siguiente()
        # Un ReadTimeout sin ningún `data:` es un corte antes del primer byte.
        if t0 is None:
            cuando = "antes de mandar la petición"
        else:
            cuando = (f"a los {time.monotonic() - t0:.1f} s (intento {intento}, "
                      + (f"primer trozo a los {primer_data:.1f} s)" if primer_data is not None
                         else "sin ningún «data:»)"))
        logger.warning(f"⚠️ [Antigravity Image] Fallo de red o timeout en {url} {cuando}: {e_net}. Rotando endpoint a "
                       f"'{cliente._active_endpoint}'...")
        # Leyendo un stream, requests da el plazo como ConnectionError("Read timed out."): se mira también el texto.
        sin_respuesta = (isinstance(e_net, requests.exceptions.Timeout) or "timed out" in str(e_net).lower())
        detalle = f"sin respuesta en {plazo:.0f} s" if sin_respuesta else "se cortó la conexión"
        return {"clase": "corte" if primer_data is None else "corte_a_mitad", "estado": None, "detalle": detalle}
    except Exception as e_int:
        return {"clase": "excepcion", "estado": None, "detalle": _texto_limpio(f"{type(e_int).__name__}: {e_int}", 160)}


def _describir_intento(r: Dict[str, Any]) -> str:
    """Describe un intento fallido para el registro. «cuota agotada» solo para un 429 o
    RESOURCE_EXHAUSTED; un 503 no es cuota.
    """
    clase, estado, detalle = r.get("clase"), r.get("estado"), r.get("detalle") or ""
    dicho = f"{estado}: {detalle}" if detalle and estado else str(estado or detalle)
    if clase == "cuota":
        return f"cuota agotada ({dicho})"
    if clase == "pasajero":
        return f"error pasajero de Google ({dicho})"
    if clase == "corte":
        return detalle
    if clase == "corte_a_mitad":
        return f"{detalle} con la respuesta ya empezada"
    if clase == "sesion":
        return f"Google no aceptó la sesión de esa cuenta ({dicho})"
    if clase == "permiso":
        return f"Google no dejó usar el modelo de imágenes con esa cuenta ({dicho})"
    if clase == "peticion":
        return f"Google rechazó la petición ({dicho})"
    if clase == "sin_imagen":
        return "contestó sin imagen" + (f": «{r.get('dijo')}»" if r.get("dijo") else ", sin decir por qué")
    if clase == "excepcion":
        return f"fallo inesperado ({detalle})"
    return f"error de Google ({dicho})"


def _imagen_de_google(prompt: str, imagen_base_b64: Optional[str], imagen_base_mime: Optional[str],
                      timeout: int) -> Tuple[Optional[bytes], str, Dict[str, Any]]:
    """Devuelve `(bytes, mime, fallo)`, con `bytes` None sin imagen. Prueba las cuentas desde la
    activa, sin cambiarla. 429, 401/403 o corte a mitad pasan a la siguiente; 400 o 200 sin
    imagen paran.
    """
    from .oauth_auth import listar_cuentas
    fallo: Dict[str, Any] = {"cuentas": 1, "por_cuenta": [], "parada": None, "detalle": "", "dijo": ""}
    inicio = time.monotonic()
    try:
        cliente = AntigravityClient()
        ids = _cuentas_para_imagen(listar_cuentas())
    except Exception as e:
        fallo.update(parada="excepcion", detalle=_texto_limpio(f"{type(e).__name__}: {e}", 160))
        logger.warning(f"⚠️ [Antigravity Image] No se pudo preparar el motor de Google: {fallo['detalle']}")
        return None, "", fallo
    if not ids:
        fallo.update(parada="excepcion", detalle="Google deshabilitó todas las cuentas vinculadas (TOS_VIOLATION)")
        logger.warning(f"⚠️ [Antigravity Image] No se pide a Google: {fallo['detalle']}.")
        return None, "", fallo
    total = fallo["cuentas"] = len(ids)
    parts = []
    if imagen_base_b64:
        parts.append({"inlineData": {"mimeType": imagen_base_mime or "image/jpeg", "data": imagen_base_b64}})
    parts.append({"text": prompt})
    # Plazo máximo de 12 s por lectura. En `requests` es el silencio entre lecturas, no el total.
    plazo = min(timeout, 12)
    intento = 0

    def _sin_tiempo() -> bool:
        if not intento or time.monotonic() - inicio < _TOPE_DE_GOOGLE_IMAGEN_SEG:
            return False
        logger.warning(f"⏱️ [Antigravity Image] {_TOPE_DE_GOOGLE_IMAGEN_SEG:.0f} s con el motor de Google sin imagen: no "
                       f"pruebo más ({len(fallo['por_cuenta'])} de {total} cuentas vistas).")
        fallo["parada"] = "tope"
        return True

    for n, cuenta_id in enumerate(ids, 1):
        quien = f"cuenta {n} de {total}"
        # Se comprueba el plazo antes de renovar la sesión, que también hace una petición a Google.
        if _sin_tiempo():
            return None, "", fallo
        try:
            cabeceras = cliente._get_headers(cuenta_id) if cuenta_id else cliente._get_headers()
            proyecto = cliente.resolver_proyecto()
        except Exception as e_ses:
            motivo = _texto_limpio(f"{type(e_ses).__name__}: {e_ses}", 160)
            logger.warning(f"⚠️ [Antigravity Image] La {quien} se salta: no se pudo renovar su sesión ({motivo}).")
            fallo["por_cuenta"].append({"clase": "sesion", "estados": [], "detalle": motivo})
            continue
        vistos = []
        for vez in (1, 2):
            if _sin_tiempo():
                return None, "", fallo
            intento += 1
            body = {
                "project": proyecto,
                "model": "gemini-3.1-flash-image",
                "requestType": "agent",
                "userAgent": "antigravity",
                "requestId": f"img-{uuid.uuid4().hex}",
                "request": {
                    "contents": [{"role": "user", "parts": parts}],
                    "generationConfig": {"temperature": 0.4}
                }
            }
            r = _un_intento_de_imagen(cliente, cabeceras, body, plazo, intento)
            clase = r["clase"]
            if r.get("deshabilitada"):
                # Si Google deshabilitó esta cuenta, queda marcada para todas las peticiones. La
                # activa no se toca.
                cliente._apartar_cuenta_deshabilitada(r["deshabilitada"], False)
            if clase == "imagen":
                logger.info(f"[Antigravity Image] Intento {intento}, {quien}: imagen recibida.")
                return r["bytes"], r["mime"], fallo
            # Los códigos registrados son los de la clase final: un 503 seguido de un 429 cuenta
            # como cuota (429).
            vistos.append((clase, r.get("estado")))
            r["estados"] = [e for c, e in vistos if c == clase and e]
            descripcion = _texto_limpio(_describir_intento(r), 400)
            if clase in ("pasajero", "corte") and vez == 1:
                if time.monotonic() - inicio + _PAUSA_DE_REINTENTO_IMAGEN_SEG < _TOPE_DE_GOOGLE_IMAGEN_SEG:
                    logger.warning(f"⚠️ [Antigravity Image] Intento {intento}, {quien}: {descripcion}. Repito en la "
                                   f"misma cuenta en {_PAUSA_DE_REINTENTO_IMAGEN_SEG:g} s.")
                    time.sleep(_PAUSA_DE_REINTENTO_IMAGEN_SEG)
                    continue
                logger.warning(f"⚠️ [Antigravity Image] Intento {intento}, {quien}: {descripcion}. Sin tiempo para "
                               f"repetir: van {time.monotonic() - inicio:.0f} s de {_TOPE_DE_GOOGLE_IMAGEN_SEG:.0f}.")
                fallo["por_cuenta"].append(r)
                fallo["parada"] = "tope"
                return None, "", fallo
            fallo["por_cuenta"].append(r)
            if clase in ("peticion", "sin_imagen", "excepcion"):
                porque = ("con otra cuenta fallaría igual" if clase == "peticion"
                          else "es la respuesta del modelo" if clase == "sin_imagen" else "no se sabe repetir")
                logger.warning(f"⚠️ [Antigravity Image] Intento {intento}, {quien}: {descripcion}. Paro: {porque}.")
                fallo.update(parada=clase, dijo=r.get("dijo") or "",
                             detalle=(f"{r['estado']}: {r['detalle']}" if r.get("estado") and r.get("detalle")
                                      else str(r.get("estado") or r.get("detalle") or "")))
                return None, "", fallo
            siguiente = ("Paso a la cuenta siguiente." if n < total
                         else "No quedan más cuentas." if total > 1 else "")
            logger.warning(f"⚠️ [Antigravity Image] Intento {intento}, {quien}: {descripcion}. {siguiente}".rstrip())
            break
    return None, "", fallo


def _contar_fallo_de_google(fallo: Dict[str, Any]) -> Tuple[str, bool]:
    """Devuelve `(frase, pasajero)`: el fallo de Google en español llano, sin punto final.
    `pasajero` es True solo con un 5xx o un corte. La frase no inventa porcentajes de cuota ni
    plazos.
    """
    parada = fallo.get("parada")
    detalle = _texto_limpio(fallo.get("detalle"), 160)
    if parada == "peticion":
        return f"rechazó la petición ({detalle}) y con otra cuenta fallaría igual", False
    if parada == "sin_imagen":
        dijo = fallo.get("dijo")
        return (f"contestó sin imagen y dijo «{dijo}»" if dijo else "contestó sin imagen y sin decir por qué"), False
    if parada == "excepcion":
        return f"no se pudo usar ({detalle or 'sin más datos'})", False
    total = int(fallo.get("cuentas") or 1)
    por_cuenta = fallo.get("por_cuenta") or []
    grupos: Dict[str, List[Dict[str, Any]]] = {}
    for r in por_cuenta:
        grupos.setdefault("corte" if r.get("clase") == "corte_a_mitad" else r.get("clase") or "otro", []).append(r)
    trozos = []
    for clase in ("pasajero", "corte", "cuota", "sesion", "permiso", "otro"):
        rs = grupos.get(clase)
        if not rs:
            continue
        codigos = _y([str(e) for e in dict.fromkeys(e for r in rs for e in (r.get("estados") or []))])
        if clase == "pasajero":
            desc = f"un error pasajero de su servidor ({codigos})"
        elif clase == "corte":
            desc = rs[-1].get("detalle") or "sin respuesta"
        elif clase == "cuota":
            desc = f"sin cuota de imágenes ({codigos})"
        elif clase == "sesion":
            desc = "sin una sesión válida" + (f" ({codigos})" if codigos else "")
        elif clase == "permiso":
            # Un 403 se describe como «sin permiso de Google»: no se afirma que la sesión no sea
            # válida.
            desc = "sin permiso de Google" + (f" ({codigos})" if codigos else "")
        else:
            desc = f"un error {codigos}" if codigos else "un error"
        trozos.append((desc, len(rs)))
    if not trozos:
        frase = "no dio imagen"
    elif total == 1:
        frase = _y([d for d, _k in trozos])
    elif len(trozos) == 1 and len(por_cuenta) == total:
        frase = f"{trozos[0][0]} en las {total} cuentas"
    else:
        frase = _y([f"{d} en {k} {'cuenta' if k == 1 else 'cuentas'}" for d, k in trozos])
    if parada == "tope":
        frase += f", y se dejó de probar a los {_TOPE_DE_GOOGLE_IMAGEN_SEG:.0f} s"
    return frase, bool(grupos.get("pasajero") or grupos.get("corte"))


def _pedir_a_pollinations(url: str):
    """Petición a Pollinations, espaciada al menos 46 s de la anterior (límite gratis: 45 s por IP).
    La hora es global y se fija al volver, con respuesta o fallo, dentro del cerrojo.
    """
    global _POLLINATIONS_ULTIMA
    with _CANDADO_POLLINATIONS:
        if _POLLINATIONS_ULTIMA is not None:
            falta = _POLLINATIONS_ESPACIO_SEG - (time.monotonic() - _POLLINATIONS_ULTIMA)
            if falta > 0:
                logger.info(f"⏳ [Antigravity Image] Espero {falta:.0f} s antes de pedir al respaldo (Pollinations): "
                            f"da una imagen cada 45 s.")
                time.sleep(falta)
        try:
            return requests.get(url, timeout=_POLLINATIONS_PLAZO_SEG)
        finally:
            _POLLINATIONS_ULTIMA = time.monotonic()


def _imagen_de_pollinations(prompt: str, medidas: Optional[Tuple[int, int]]) -> Tuple[Optional[bytes], List[str]]:
    """Respaldo con Pollinations, solo con el texto. Devuelve `(bytes, fallos)`, un fallo por
    intento. Ante 402, 429 o 5xx reintenta una vez, tras 46 s desde la anterior.
    """
    import random
    import urllib.parse
    encoded = urllib.parse.quote(prompt)
    ancho_px, alto_px = medidas or (1024, 1024)
    fallos: List[str] = []
    for vez in (1, 2):
        url_motor = (f"https://image.pollinations.ai/prompt/{encoded}?width={ancho_px}&height={alto_px}&nologo=true"
                     f"&seed={random.randint(1000, 999999)}&model={_POLLINATIONS_MOTOR}")
        logger.info(f"🎨 [Antigravity Image] Generando con el respaldo (Pollinations, '{_POLLINATIONS_MOTOR}'), "
                    f"intento {vez}...")
        try:
            resp = _pedir_a_pollinations(url_motor)
        except Exception as e_motor:
            sin_respuesta = "timed out" in str(e_motor).lower() or "timeout" in type(e_motor).__name__.lower()
            fallos.append(f"sin respuesta en {_POLLINATIONS_PLAZO_SEG} s" if sin_respuesta else "sin conexión")
            logger.warning(f"⚠️ [Antigravity Image] Respaldo (Pollinations), intento {vez}: {fallos[-1]} "
                           f"({_texto_limpio(e_motor, 160)}).")
            break
        estado = getattr(resp, "status_code", 0)
        if estado == 200 and len(resp.content or b"") > 5000:
            return resp.content, fallos
        if estado in (402, 429):
            fallos.append(f"{estado} (su límite gratis: una imagen cada 45 s)")
        elif 500 <= estado < 600:
            fallos.append(f"{estado} (un fallo de su servidor)")
        elif estado == 200:
            fallos.append("una respuesta demasiado pequeña para ser una imagen")
        else:
            fallos.append(f"error {estado}")
        repetir = vez == 1 and (estado in (402, 429) or 500 <= estado < 600)
        logger.warning(f"⚠️ [Antigravity Image] Respaldo (Pollinations), intento {vez}: {fallos[-1]}."
                       + (" Reintento una vez cuando pasen 46 s desde la petición anterior." if repetir else ""))
        if not repetir:
            break
    return None, fallos


def generar_imagen(
    prompt: str,
    timeout: int = 60,
    imagen_base_b64: Optional[str] = None,
    imagen_base_mime: Optional[str] = None,
    ruta_imagen_base: Optional[str] = None,
    proporcion: Optional[str] = None,
    sin_respaldo_si_hay_base: bool = False,
) -> Tuple[bool, Optional[bytes], str]:
    """Genera con Google y, si no da imagen, con Pollinations (solo sin referencia). Devuelve
    `(éxito, bytes, mime_o_error)`. `proporcion` la respeta el respaldo; el resto se recorta al
    centro.
    """
    import base64

    medidas = medidas_de_proporcion(proporcion) if proporcion else None
    if medidas:
        forma = "horizontal" if medidas[0] > medidas[1] else "vertical" if medidas[1] > medidas[0] else "cuadrada"
        prompt = f"{prompt}\n\n(Formato de la imagen: {forma}, con la proporción de {medidas[0]} × {medidas[1]} píxeles.)"

    if not imagen_base_b64 and ruta_imagen_base and str(ruta_imagen_base).strip():
        # Si la foto de referencia no se puede leer, no se llama ni a Google ni al respaldo. En el
        # registro solo va el nombre: la ruta incluye el usuario.
        nombre_base = _texto_limpio(str(ruta_imagen_base).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1], 120)
        _bytes_b, porque = b"", "está vacía"
        try:
            with open(ruta_imagen_base, "rb") as _f_base:
                _bytes_b = _f_base.read()
        except Exception as e_base:
            porque = ("no existe" if isinstance(e_base, FileNotFoundError)
                      else f"no se puede abrir ({type(e_base).__name__})")
        if not _bytes_b:
            logger.warning(f"⚠️ [Antigravity Image] La foto de referencia «{nombre_base}» {porque}: no se hace la "
                           f"imagen (ni con Google ni con el respaldo).")
            return False, None, f"No se pudo leer la foto de referencia («{nombre_base}»), así que no se hizo la imagen."
        imagen_base_b64 = base64.b64encode(_bytes_b).decode("utf-8")
        if not imagen_base_mime:
            imagen_base_mime = "image/png" if str(ruta_imagen_base).lower().endswith(".png") else "image/jpeg"

    img_bytes, mime, fallo = _imagen_de_google(prompt, imagen_base_b64, imagen_base_mime, timeout)
    if img_bytes:
        return True, img_bytes, mime
    frase, pasajero = _contar_fallo_de_google(fallo)
    otra_vez = "; como el fallo de Google fue pasajero, se puede pedir otra vez en un momento" if pasajero else ""
    if imagen_base_b64:
        # Pollinations no recibe la foto de referencia: lo que devuelva no sería la foto retocada.
        logger.warning(f"⚠️ [Antigravity Image] Sin imagen del motor de Google ({_texto_limpio(frase, 400)}) y con una "
                       f"foto de referencia: no se pasa al respaldo (Pollinations), que solo recibe el texto.")
        # No se afirma que se pidiera un retoque: la foto de referencia puede ser la última de la
        # conversación, de un pedido anterior de solo texto.
        return False, None, _texto_limpio(
            f"No se pudo hacer la imagen a partir de la foto de referencia porque el motor que mira fotos, el de Google, "
            f"falló: {frase}. El respaldo (Pollinations) solo recibe el texto y no mira fotos, así que no se usó{otra_vez}.")
    logger.warning(f"⚠️ [Antigravity Image] Sin imagen del motor de Google ({_texto_limpio(frase, 400)}). Paso al "
                   f"respaldo (Pollinations)...")
    img_respaldo, fallos = _imagen_de_pollinations(prompt, medidas)
    if img_respaldo:
        return True, img_respaldo, "image/jpeg"
    respaldo = (fallos[0] + (f" y, al reintentar, {_y(fallos[1:])}" if len(fallos) > 1 else "")) if fallos else "sin datos"
    return False, None, _texto_limpio(
        f"El motor de imágenes de Google falló: {frase}. El respaldo (Pollinations) tampoco la dio: {respaldo}{otra_vez}.")


async def generar_imagen_async(
    prompt: str,
    timeout: int = 60,
    imagen_base_b64: Optional[str] = None,
    imagen_base_mime: Optional[str] = None,
    ruta_imagen_base: Optional[str] = None,
    proporcion: Optional[str] = None,
    sin_respaldo_si_hay_base: bool = False,
) -> Tuple[bool, Optional[bytes], str]:
    """Versión asíncrona de generar_imagen, en un executor para no bloquear el bucle de eventos."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: generar_imagen(
        prompt,
        timeout=timeout,
        imagen_base_b64=imagen_base_b64,
        imagen_base_mime=imagen_base_mime,
        ruta_imagen_base=ruta_imagen_base,
        proporcion=proporcion,
        sin_respaldo_si_hay_base=sin_respaldo_si_hay_base,
    ))


# `oauth_auth` necesita la lista de modelos; sin ninguno, la cuenta no tiene cuota.
# El módulo se localiza por una función, así sirve cualquier import.
try:
    sys.modules[obtener_access_token_valido.__module__].MODELOS_DE_LA_CADENA = _modelos_de_la_cadena
except Exception:
    pass
