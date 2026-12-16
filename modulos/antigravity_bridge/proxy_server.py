"""Proxy local compatible con OpenAI (puerto 8088) que da acceso a Google Antigravity."""
import time
import uuid
import json
import hmac
import base64
import asyncio
import secrets
import threading
import collections
import html as _html
from urllib.parse import urlparse
import requests
import aiohttp
from aiohttp import web
from aiohttp.abc import AbstractAccessLogger
from typing import Optional, Dict, Any, List, Tuple

import sys
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

def _log_proxy(msg: str):
    try:
        print(msg)
    except Exception:
        try:
            print(msg.encode("ascii", errors="replace").decode("ascii"))
        except Exception:
            pass

try:
    from .client import (
        AntigravityClient, resolver_limites_modelo, resolver_nombre_backend, generar_imagen_async,
        MODELOS_RETIRADOS, _piensa_siempre, listar_modelos_disponibles, probar_cuenta_nueva,
        _mensaje_de_cuenta_deshabilitada, probar_cuenta_guardada, _segundos_hasta_reinicio,
        _FIN_QUE_NO_ES_SILENCIO, construir_cadena_fallback, PRIORIDAD_DE_RELEVO, olvidar_sin_cuota_por_lectura,
        _MARCAS_DE_CAPACIDAD,
    )
    from . import oauth_auth as _oauth
    from .oauth_auth import (
        SinSesionDeGoogle,
        listar_cuentas,
        seleccionar_cuenta_activa,
        rotar_cuenta_siguiente,
        estado_de_las_cuentas,
        quitar_cuenta,
        cargar_archivo_tokens,
        empezar_vinculacion,
        canjear_vinculacion,
        cancelar_vinculacion,
        vinculaciones_en_curso,
        huella_del_state,
        VinculacionRechazada,
        correo_tapado,
        quitar_sin_capacidad,
    )
except (ImportError, ValueError):
    from pathlib import Path
    _raiz = Path(__file__).resolve().parent.parent.parent
    if str(_raiz) not in sys.path:
        sys.path.insert(0, str(_raiz))
    from modulos.antigravity_bridge.client import (
        AntigravityClient, resolver_limites_modelo, resolver_nombre_backend, generar_imagen_async,
        MODELOS_RETIRADOS, _piensa_siempre, listar_modelos_disponibles, probar_cuenta_nueva,
        _mensaje_de_cuenta_deshabilitada, probar_cuenta_guardada, _segundos_hasta_reinicio,
        _FIN_QUE_NO_ES_SILENCIO, construir_cadena_fallback, PRIORIDAD_DE_RELEVO, olvidar_sin_cuota_por_lectura,
        _MARCAS_DE_CAPACIDAD,
    )
    from modulos.antigravity_bridge import oauth_auth as _oauth
    from modulos.antigravity_bridge.oauth_auth import (
        SinSesionDeGoogle,
        listar_cuentas,
        seleccionar_cuenta_activa,
        rotar_cuenta_siguiente,
        estado_de_las_cuentas,
        quitar_cuenta,
        cargar_archivo_tokens,
        empezar_vinculacion,
        canjear_vinculacion,
        cancelar_vinculacion,
        vinculaciones_en_curso,
        huella_del_state,
        VinculacionRechazada,
        correo_tapado,
        quitar_sin_capacidad,
    )

# Debe ir después del bloque que añade la raíz del proyecto a sys.path.
from core.models import MODEL_REGISTRY  # noqa: E402

PROXY_PORT = 8088

def _format_fc_arguments(raw_args: Any) -> str:
    """Garantiza que los argumentos de la herramienta viajen siempre como un JSON válido."""
    if isinstance(raw_args, dict):
        return json.dumps(raw_args, ensure_ascii=False)
    if isinstance(raw_args, str):
        try:
            json.loads(raw_args)
            return raw_args
        except Exception:
            return json.dumps({"content": raw_args}, ensure_ascii=False)
    return json.dumps({"content": str(raw_args)}, ensure_ascii=False)


def _clean_error_message(e: Exception) -> Tuple[int, str]:
    """Devuelve un mensaje de error limpio, sin tracebacks ni JSON crudo.

    Comprueba antes `client.NingunaCuentaPuede` por su marca, no por el código.
    """
    if getattr(e, "ninguna_cuenta", False):
        return 503, str(e).strip()[:500]
    e_str = str(e).lower()
    if "429" in e_str or "resource_exhausted" in e_str or "quota" in e_str:
        return 429, "Cuota diaria agotada en Google Antigravity (429 RESOURCE_EXHAUSTED). Espera unos minutos o cambia de modelo/cuenta."
    if "404" in e_str:
        return 404, f"Modelo no disponible o no encontrado en el backend de Google ({str(e)[:120]})."
    if "400" in e_str:
        return 400, f"Petición rechazada por el backend ({str(e)[:120]})."
    if "503" in e_str:
        return 503, "El servicio de Google Antigravity está temporalmente saturado (503 Service Unavailable)."
    # Error genérico, sin JSON anidado.
    clean = str(e).strip()
    if len(clean) > 200:
        clean = clean[:197] + "..."
    return 500, clean


def _tipo_de_error(e: Exception) -> str:
    """Devuelve el `type` del JSON de error. Todos salen con 500; con él
    `core/api_client` no reintenta.

    «antigravity_deshabilitadas» se reconoce por `_mensaje_de_cuenta_deshabilitada`;
    una cuenta apartada no cuenta.
    """
    if isinstance(e, SinSesionDeGoogle):
        return "antigravity_sin_cuentas"
    if str(e).strip() == _mensaje_de_cuenta_deshabilitada(False):
        return "antigravity_deshabilitadas"
    if getattr(e, "ninguna_cuenta", False):
        return "antigravity_ninguna_cuenta"
    if getattr(e, "cadena_agotada", False):
        return "antigravity_cadena_agotada"
    return "antigravity_error"


# Errores que repetir la misma petición no arregla: cuentas, cadena o rechazo de Google.
_TIPOS_QUE_NO_SE_REINTENTAN = ("antigravity_sin_cuentas", "antigravity_deshabilitadas", "antigravity_ninguna_cuenta",
                               "antigravity_cadena_agotada")


def _cuerpo_de_error(e: Exception, codigo: int, mensaje: str, id_peticion: str) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Devuelve el JSON de error y sus cabeceras; `error.retry_after` va en segundos.

    `retryable` es falso para `_TIPOS_QUE_NO_SE_REINTENTAN` y los 400, 401,
    403 y 404 de Google.
    """
    import math
    import re as _re
    tipo = _tipo_de_error(e)
    texto = str(e)
    de_google = _re.search(r"Error (\d{3}) desde Antigravity", texto)
    rechazo = de_google is not None and int(de_google.group(1)) in (400, 401, 403, 404)
    reintentable = tipo not in _TIPOS_QUE_NO_SE_REINTENTAN and not rechazo and codigo not in (400, 404)
    error: Dict[str, Any] = {"message": mensaje, "type": tipo, "code": codigo, "retryable": reintentable,
                             "request_id": id_peticion}
    cabeceras = {"X-Request-Id": id_peticion}
    espera = _segundos_hasta_reinicio(texto) if codigo in (429, 503) else None
    if espera:
        error["retry_after"] = int(math.ceil(espera))
        cabeceras["Retry-After"] = str(error["retry_after"])
    return {"error": error}, cabeceras


# Modelos declarados en `core/models.py`. Los que entran al registro sobre la
# marcha (`al_vuelo`) no aparecen aquí.
MODELOS_INFO: Dict[str, Dict[str, Any]] = {
    m_id: {
        "family": cfg.family,
        "context_window": cfg.context_window,
        "max_output_tokens": cfg.max_output_tokens,
        "has_reasoning": cfg.has_reasoning,
    }
    for m_id, cfg in MODEL_REGISTRY.items()
    if cfg.provider == "antigravity" and not getattr(cfg, "al_vuelo", False)
}


async def handle_models(request: web.Request) -> web.Response:
    """Devuelve el catálogo de modelos con contexto y tokens en formato estándar OpenAI."""
    data = [
        {
            "id": m_id,
            "object": "model",
            "created": int(time.time()),
            "owned_by": "google-antigravity",
            "context_window": meta["context_window"],
            "max_output_tokens": meta["max_output_tokens"],
            "has_reasoning": meta["has_reasoning"],
            "family": meta["family"],
        }
        for m_id, meta in MODELOS_INFO.items()
    ]
    return web.json_response({"object": "list", "data": data})


def _uso_para_openai(cliente, messages, texto: str = "", pensamiento: str = "") -> Dict[str, Any]:
    """Traduce `usageMetadata` de Google al bloque `usage` de OpenAI; si no llegó,
    estima por caracteres.

    `completion_tokens` incluye el pensamiento (`reasoning_tokens`), como se factura.
    """
    uso = getattr(cliente, "ultimo_uso", None)
    if isinstance(uso, dict) and uso:
        entrada = int(uso.get("promptTokenCount") or 0)
        salida = int(uso.get("candidatesTokenCount") or 0)
        # El pensamiento se factura como salida: se suma a la salida para que el total cuadre.
        pensados = int(uso.get("thoughtsTokenCount") or 0)
        salida += pensados
        total = int(uso.get("totalTokenCount") or 0) or (entrada + salida)
        if entrada or salida:
            # Caché del prompt (`cachedContentTokenCount`) en dos nombres:
            # `prompt_cache_hit_tokens`, que lee Atlas, y `prompt_tokens_details.cached_tokens`.
            en_cache = int(uso.get("cachedContentTokenCount") or 0)
            return {
                "prompt_tokens": entrada,
                "completion_tokens": salida,
                "total_tokens": total,
                "prompt_tokens_details": {"cached_tokens": en_cache},
                "prompt_cache_hit_tokens": en_cache,
                "completion_tokens_details": {"reasoning_tokens": pensados},
            }
    entrada = len(str(messages)) // 4
    salida = (len(texto) + len(pensamiento)) // 4
    return {
        "prompt_tokens": entrada,
        "completion_tokens": salida,
        "total_tokens": entrada + salida,
        "completion_tokens_details": {"reasoning_tokens": len(pensamiento) // 4},
    }


def _fin_para_openai(cliente, con_herramientas: bool) -> str:
    """Traduce el fin de Google a `finish_reason`: «tool_calls», «length» (MAX_TOKENS),
    «content_filter» (bloqueo) o «stop».

    Usa `getattr`: hay dobles del cliente que solo tienen `ultimo_uso`.
    """
    if con_herramientas:
        return "tool_calls"
    fin = str(getattr(cliente, "ultimo_fin", None) or "").upper()
    if fin == "MAX_TOKENS":
        return "length"
    if fin in _FIN_QUE_NO_ES_SILENCIO:
        return "content_filter"
    return "stop"


def _nota_modelo_real(model: str, thinking_level: Optional[str], real: Optional[str]) -> str:
    """Devuelve el aviso de modelo distinto del pedido.

    Se compara con el nombre de backend, no con `model`: «gemini-3.8-flash» con
    pensamiento alto no es relevo. Los retirados (`MODELOS_RETIRADOS`) se indican.
    """
    pedido_backend = resolver_nombre_backend(model, override_level=thinking_level)[0]
    if thinking_level == "none" and _piensa_siempre(pedido_backend):
        # «none» en Gemini 3.8 se pide como low: es lo pedido, no un relevo.
        pedido_backend = resolver_nombre_backend(model, override_level="low")[0]
    if real and real != pedido_backend:
        return f" (modelo real: {real})"
    pedido = (model or "").lower().strip()
    if real and any(pedido.startswith(r) for r in MODELOS_RETIRADOS):
        return f" (retirado por Google: lo sirve {real})"
    return ""


def _modelo_real_para_atlas(cliente: Any, model: str) -> Dict[str, Any]:
    """Devuelve el modelo de reserva que contestó y la huella de la petición,
    como campos extra.

    `core/api_client` renueva la caché contra ese modelo: el elegido sin cuota da
    429. No incluye datos de la cuenta.
    """
    return {"atlas_modelo_real": str(getattr(cliente, "modelo_activo_real", None) or model)[:80],
            "atlas_relevo": int(getattr(cliente, "indice_que_contesto", 0) or 0) > 0,
            "atlas_huella_cache": str(getattr(cliente, "huella_de_cache", "") or "")[:64]}


async def handle_chat_completions(request: web.Request) -> web.StreamResponse:
    """Endpoint POST /v1/chat/completions compatible con AsyncOpenAI de Atlas.
    Transmite `reasoning_content` y `content` al instante.
    """
    try:
        body = await request.json()
    except Exception as e:
        _log_proxy(f"[ANTIGRAVITY PROXY] Error leyendo JSON ({type(e).__name__}): {e}")
        return web.Response(status=400, text=f"JSON inválido: {e}")

    model = body.get("model", "gemini-3.8-flash")
    messages = body.get("messages", [])
    stream = body.get("stream", False)
    # OpenAI pide el bloque de uso con esta bandera; Atlas la envía al abrir un
    # stream (ver core/api_client.py).
    incluir_uso = bool((body.get("stream_options") or {}).get("include_usage"))
    temperature = body.get("temperature", 0.7)
    tools = body.get("tools")
    
    max_tokens = body.get("max_tokens") or body.get("max_completion_tokens")
    if not max_tokens or max_tokens <= 0:
        _, max_tokens = resolver_limites_modelo(model)

    cliente = AntigravityClient()
    req_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    # Id de la petición: va en X-Request-Id, en el error y en el registro de la petición.
    id_peticion = uuid.uuid4().hex[:8]
    creado = int(time.time())
    t_req_0 = time.time()
    hora = time.strftime('%H:%M:%S')

    # Resolver esfuerzo de razonamiento ("high", "medium", "low", "none")
    reasoning_effort = (
        body.get("reasoning_effort")
        or (body.get("extra_body") or {}).get("reasoning_effort")
        or (body.get("extra_body") or {}).get("thinking_level")
    )
    enable_thinking = True
    thinking_level = None
    if reasoning_effort is not None:
        r_str = str(reasoning_effort).strip().lower()
        if r_str in ("none", "false", "off", "0"):
            enable_thinking = False
            thinking_level = "none"
        elif r_str in ("low", "medium", "high"):
            enable_thinking = True
            thinking_level = r_str

    th_str = f"pensamiento={thinking_level or 'auto'} (activo={enable_thinking})"
    if thinking_level == "none" and _piensa_siempre(resolver_nombre_backend(model)[0]):
        # Este Gemini no deja de pensar: con «none» se le pide lo mínimo (low).
        th_str = "pensamiento=none → low (este Gemini no deja de pensar: se le pide lo mínimo)"
    tools_str = f" | Tools: {len(tools)}" if tools else ""
    # Renovación de caché (`X-Atlas-Renovacion`): 1 token de salida y sin margen
    # para pensar; con margen, cada renovación pensaba de más.
    renovacion = request.headers.get("X-Atlas-Renovacion") == "1"
    # Huella del turno. Con relevo, el cliente comprueba que el cuerpo sea el mismo
    # o no manda la renovación (`client.RenovacionDistinta`).
    if renovacion and request.headers.get("X-Atlas-Huella"):
        cliente._huella_esperada = str(request.headers.get("X-Atlas-Huella"))[:64]
    # Plazo de Atlas: 120 s con alguien delante, 360 s en el Agente OS.
    # La cadena de relevo dura menos (`client.PLAZO_DE_LA_CADENA_SEG`).
    try:
        plazo_de_atlas = float(request.headers.get("X-Atlas-Plazo") or 0) or None
    except (TypeError, ValueError):
        plazo_de_atlas = None
    rol_de_atlas = (request.headers.get("X-Atlas-Rol") or "").strip()[:40] or None
    if not renovacion:
        _log_proxy(f"\n[{hora}] [ANTIGRAVITY PROXY] [{id_peticion}] Petición | Modelo: {model} | {th_str}{tools_str} | "
                   f"Stream: {stream}")

    # Modo streaming (SSE)
    if stream:
        chars_pensamiento = 0
        chars_contenido = 0
        # Instante del primer trozo de Google, contado desde que entra la petición.
        # Sin él no se separa la espera del tiempo de escritura.
        t_primer_trozo = None
        response = None
        prepared = False
        tool_call_index = 0
        has_tool_calls = False
        # Con el trozo de fin ya enviado, un fallo posterior no corta la respuesta.
        fin_enviado = False

        try:
            async for chunk_texto, es_pensamiento, function_call in cliente.stream_generate_async(
                messages=messages,
                model=model,
                enable_thinking=enable_thinking,
                thinking_level=thinking_level,
                max_output_tokens=max_tokens,
                temperature=temperature,
                tools=tools,
                # Cada trozo sale ya hacia Atlas: el plazo de la cadena cuenta desde el último.
                plazo_de_quien_llama=plazo_de_atlas,
                reloj_por_trozo=True,
                rol=rol_de_atlas,
            ):
                if t_primer_trozo is None:
                    t_primer_trozo = time.time() - t_req_0
                if not prepared:
                    response = web.StreamResponse(
                        status=200,
                        reason="OK",
                        headers={
                            "Content-Type": "text/event-stream; charset=utf-8",
                            "Cache-Control": "no-cache",
                            "Connection": "keep-alive",
                            "X-Accel-Buffering": "no",
                            "X-Request-Id": id_peticion,
                            # El modelo que contesta de verdad queda decidido al llegar el primer
                            # trozo.
                            "X-Atlas-Modelo-Real": str(getattr(cliente, "modelo_activo_real", None) or model)[:80],
                        },
                    )
                    await response.prepare(request)
                    prepared = True

                delta_payload: Dict[str, Any] = {}
                if function_call:
                    fc_id = function_call.get("id") or f"call_{uuid.uuid4().hex[:12]}"
                    fc_name = function_call.get("name", "")
                    fc_args = _format_fc_arguments(function_call.get("args", {}))
                    delta_payload = {
                        "tool_calls": [
                            {
                                "index": tool_call_index,
                                "id": fc_id,
                                "type": "function",
                                "function": {
                                    "name": fc_name,
                                    "arguments": fc_args,
                                },
                            }
                        ]
                    }
                    tool_call_index += 1
                    has_tool_calls = True
                elif es_pensamiento:
                    chars_pensamiento += len(chunk_texto)
                    delta_payload = {
                        "reasoning_content": chunk_texto,
                        "thought": chunk_texto,
                        "thinking": chunk_texto,
                    }
                else:
                    chars_contenido += len(chunk_texto)
                    delta_payload = {"content": chunk_texto}

                chunk_data = {
                    "id": req_id,
                    "object": "chat.completion.chunk",
                    "created": creado,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": delta_payload,
                            "finish_reason": None,
                        }
                    ],
                }
                # Envío directo al socket. No se llama a `drain()`: `write()` ya espera al socket
                # y en aiohttp 3.x esa llamada está obsoleta.
                await response.write(f"data: {json.dumps(chunk_data, ensure_ascii=False)}\n\n".encode("utf-8"))

            if not prepared:
                response = web.StreamResponse(
                    status=200,
                    reason="OK",
                    headers={"Content-Type": "text/event-stream; charset=utf-8", "X-Request-Id": id_peticion},
                )
                await response.prepare(request)

            fin_reason = _fin_para_openai(cliente, has_tool_calls)
            fin_data = {
                "id": req_id,
                "object": "chat.completion.chunk",
                "created": creado,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {},
                        "finish_reason": fin_reason,
                    }
                ],
            }
            await response.write(f"data: {json.dumps(fin_data, ensure_ascii=False)}\n\n".encode("utf-8"))
            fin_enviado = True

            # Trozo de uso de `include_usage`, tras el de finalización y antes de [DONE].
            # Sin él, `core/api_client.py` cuenta `prompt_tokens` en 0.
            if incluir_uso:
                uso_data = {
                    "id": req_id,
                    "object": "chat.completion.chunk",
                    "created": creado,
                    "model": model,
                    "choices": [],
                    "usage": _uso_para_openai(cliente, messages),
                    **_modelo_real_para_atlas(cliente, model),
                }
                await response.write(
                    f"data: {json.dumps(uso_data, ensure_ascii=False)}\n\n".encode("utf-8")
                )

            await response.write(b"data: [DONE]\n\n")

            dur = time.time() - t_req_0
            hora_fin = time.strftime('%H:%M:%S')
            tc_msg = f", {tool_call_index} tool_calls" if has_tool_calls else ""
            modelo_real_str = _nota_modelo_real(model, thinking_level, cliente.modelo_activo_real)
            primero_str = f", primer trozo a los {t_primer_trozo:.2f}s" if t_primer_trozo is not None else ""
            tope_str = ", acabó por el tope de tokens" if fin_reason == "length" else ""
            _log_proxy(f"[{hora_fin}] [ANTIGRAVITY PROXY] [{id_peticion}] Stream completado en {dur:.2f}s{primero_str} (~{chars_pensamiento//4} tokens pensamiento, ~{chars_contenido//4} tokens respuesta{tc_msg}{tope_str}){modelo_real_str}")

        except asyncio.CancelledError:
            # No se traga la cancelación: aiohttp la lanza si quien pidió se fue.
            # Devolver None sin respuesta preparada daría error.
            raise
        except (ConnectionResetError, aiohttp.ClientConnectionResetError):
            # El cliente desconectó o cerró el socket tras recibir los datos
            return response
        except Exception as e:
            hora_err = time.strftime('%H:%M:%S')
            status_code, clean_msg = _clean_error_message(e)
            _log_proxy(f"[{hora_err}] [ANTIGRAVITY PROXY] [{id_peticion}] Error ({status_code}): {clean_msg}")
            cuerpo_error, cabeceras_error = _cuerpo_de_error(e, status_code, clean_msg, id_peticion)

            if not prepared or response is None:
                return web.json_response(cuerpo_error, status=status_code, headers=cabeceras_error)
            else:
                try:
                    # Si el cliente ya recibió algo no se reintenta; se cierra con
                    # `finish_reason: "length"` para que sepa que la respuesta está incompleta.
                    if not fin_enviado:
                        corte_data = {
                            "id": req_id,
                            "object": "chat.completion.chunk",
                            "created": creado,
                            "model": model,
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "length"}],
                        }
                        await response.write(f"data: {json.dumps(corte_data, ensure_ascii=False)}\n\n".encode("utf-8"))
                    await response.write(f"data: {json.dumps(cuerpo_error)}\n\n".encode("utf-8"))
                except Exception:
                    pass

        try:
            if prepared and response is not None:
                await response.write_eof()
        except Exception:
            pass
        return response

    # Modo normal (sin streaming)
    else:
        partes_pensamiento: List[str] = []
        partes_contenido: List[str] = []
        tool_calls_list: List[Dict[str, Any]] = []
        t_primer_trozo = None
        try:
            async for chunk_texto, es_pensamiento, function_call in cliente.stream_generate_async(
                messages=messages,
                model=model,
                enable_thinking=enable_thinking,
                thinking_level=thinking_level,
                max_output_tokens=max_tokens,
                temperature=temperature,
                tools=tools,
                sin_relevo=renovacion,
                renovacion=renovacion,
                # Aquí Atlas no ve nada hasta el final: el plazo cuenta desde el principio.
                plazo_de_quien_llama=plazo_de_atlas,
                rol=rol_de_atlas,
            ):
                if t_primer_trozo is None:
                    t_primer_trozo = time.time() - t_req_0
                if function_call:
                    fc_id = function_call.get("id") or f"call_{uuid.uuid4().hex[:12]}"
                    fc_name = function_call.get("name", "")
                    fc_args = _format_fc_arguments(function_call.get("args", {}))
                    tool_calls_list.append({
                        "id": fc_id,
                        "type": "function",
                        "function": {
                            "name": fc_name,
                            "arguments": fc_args,
                        },
                    })
                elif es_pensamiento:
                    partes_pensamiento.append(chunk_texto)
                else:
                    partes_contenido.append(chunk_texto)

            texto_final = "".join(partes_contenido)
            pensamiento_final = "".join(partes_pensamiento)
            # Motivo real de `_fin_para_openai`. Una renovación de caché acaba en «length»
            # a propósito (tope de 1 token); nadie lee ese motivo.
            fin_reason = _fin_para_openai(cliente, bool(tool_calls_list))

            message_payload: Dict[str, Any] = {
                "role": "assistant",
                "content": texto_final if (texto_final or not tool_calls_list) else None,
            }
            if pensamiento_final:
                message_payload["reasoning_content"] = pensamiento_final
            if tool_calls_list:
                message_payload["tool_calls"] = tool_calls_list

            resp_payload = {
                "id": req_id,
                "object": "chat.completion",
                "created": creado,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": message_payload,
                        "finish_reason": fin_reason,
                    }
                ],
                "usage": _uso_para_openai(cliente, messages, texto_final, pensamiento_final),
                **_modelo_real_para_atlas(cliente, model),
            }
            # Sin streaming se registra también el fin: duración, primer trozo y tool_calls. Las
            # renovaciones de caché no se registran.
            if not renovacion:
                dur = time.time() - t_req_0
                primero_str = f", primer trozo a los {t_primer_trozo:.2f}s" if t_primer_trozo is not None else ""
                tc_msg = f", {len(tool_calls_list)} tool_calls" if tool_calls_list else ""
                tope_str = ", acabó por el tope de tokens" if fin_reason == "length" else ""
                _log_proxy(
                    f"[{time.strftime('%H:%M:%S')}] [ANTIGRAVITY PROXY] [{id_peticion}] Respuesta completada en "
                    f"{dur:.2f}s{primero_str} "
                    f"(~{len(pensamiento_final)//4} tokens pensamiento, ~{len(texto_final)//4} tokens respuesta{tc_msg}"
                    f"{tope_str})"
                    f"{_nota_modelo_real(model, thinking_level, cliente.modelo_activo_real)}"
                )
            return web.json_response(resp_payload, headers={
                "X-Request-Id": id_peticion,
                "X-Atlas-Modelo-Real": str(getattr(cliente, "modelo_activo_real", None) or model)[:80]})
        except Exception as e:
            status_code, clean_msg = _clean_error_message(e)
            if not renovacion:
                _log_proxy(f"[{time.strftime('%H:%M:%S')}] [ANTIGRAVITY PROXY] [{id_peticion}] Error ({status_code}): "
                           f"{clean_msg}")
            cuerpo_error, cabeceras_error = _cuerpo_de_error(e, status_code, clean_msg, id_peticion)
            motivo = ""
            if renovacion:
                cuerpo_error["error"]["capacidad"] = _sin_capacidad_de_google(e, status_code)
                motivo = (f"Google sin capacidad para {model}" if cuerpo_error["error"]["capacidad"]
                          else clean_msg[:120])
                cuerpo_error["error"]["motivo"] = motivo
            respuesta = web.json_response(cuerpo_error, status=status_code, headers=cabeceras_error)
            if motivo:
                # La línea de acceso (`_AccesosSoloSiFallan`) lo añade: la renovación no escribe otra.
                try:
                    respuesta[_MOTIVO_EN_EL_ACCESO] = f"renovación de caché: {motivo}"
                except TypeError:
                    pass
            return respuesta


def _sin_capacidad_de_google(e: Exception, codigo: int) -> bool:
    """Indica si el fallo es un 503 de capacidad de Google, que puede pasar en segundos.

    No lo es «ninguna cuenta puede», la cadena agotada (capacidad ya apuntada) ni la cuota.
    """
    if codigo != 503 or getattr(e, "ninguna_cuenta", False) or getattr(e, "cadena_agotada", False):
        return False
    return any(marca in str(e) for marca in _MARCAS_DE_CAPACIDAD)


_MOTIVO_EN_EL_ACCESO = "atlas_motivo"


# Rotar, elegir y guardar cuentas toman el candado de `oauth_auth.py`, que puede
# tardar 15 s; por eso van en un hilo aparte.
async def _en_un_hilo(funcion, *args):
    try:
        return await asyncio.to_thread(funcion, *args), None
    except RuntimeError as e:
        _log_proxy(f"[ANTIGRAVITY PROXY] Cuentas: {e}")
        return None, web.json_response({"error": str(e)}, status=500)


async def handle_auth_accounts(request: web.Request) -> web.Response:
    """Devuelve las cuentas vinculadas y la activa, sin tokens ni llamadas a Google.

    Solo atiende desde esta máquina: la dirección de verificación no debe salir de aquí.
    """
    estado, fallo = await _en_un_hilo(estado_de_las_cuentas)
    if fallo is not None:
        return fallo
    return web.json_response({
        "activa": estado["activa"],
        "total": len(estado["cuentas"]),
        "cuentas": estado["cuentas"],
        "ninguna_puede": estado.get("ninguna_puede") or "",
        # Modelo que contestó el último turno del conversacional: lo muestra la tarjeta.
        "contesta": _quien_contesta("conversational"),
    })


async def handle_auth_switch(request: web.Request) -> web.Response:
    """Cambia la cuenta activa en caliente, sin reiniciar el proxy ni Atlas.

    Con `"exacta": true` solo vale el id entero. Una cuenta deshabilitada por Google
    da 409 con su motivo, no 404.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "JSON inválido"}, status=400)

    account = body.get("account") or body.get("email") or body.get("id")
    if not account:
        return web.json_response({"error": "Parámetro 'account' o 'email' requerido"}, status=400)

    nueva_activa, fallo = await _en_un_hilo(seleccionar_cuenta_activa, str(account), bool(body.get("exacta")))
    if fallo is not None:
        return fallo
    if not nueva_activa:
        cuentas, _ = await _en_un_hilo(listar_cuentas)
        esa = next((c for c in cuentas or [] if c.get("id") == str(account)), None)
        if esa is not None and esa.get("deshabilitada"):
            return web.json_response(
                {"error": f"Google deshabilitó '{account}' ({esa.get('motivo_deshabilitada') or 'sin motivo'}): "
                          f"no se puede usar"},
                status=409,
            )
        if esa is not None and esa.get("por_verificar"):
            # Sin forzar: al verificarla, «Ya la verifiqué: probar ahora» la prueba y la devuelve
            # sola.
            return web.json_response(
                {"error": f"Google pide verificar '{account}': verifícala («Verificar en Google») y pulsa «Ya la "
                          f"verifiqué: probar ahora»; hasta entonces no se puede usar"},
                status=409,
            )
        return web.json_response(
            {"error": f"No se encontró ninguna cuenta que coincida con '{account}' "
                      f"(las deshabilitadas por Google no se eligen: ver /v1/auth/accounts)"},
            status=404,
        )

    _log_proxy(f"[ANTIGRAVITY PROXY] Cuenta activa cambiada en caliente a: {nueva_activa}")
    return web.json_response({
        "success": True,
        "activa": nueva_activa,
        "message": f"Cuenta activa cambiada en caliente a {nueva_activa}",
    })


async def handle_auth_rotate(request: web.Request) -> web.Response:
    """Rota a la siguiente cuenta de Google configurada en caliente."""
    nueva_activa, fallo = await _en_un_hilo(rotar_cuenta_siguiente)
    if fallo is not None:
        return fallo
    if not nueva_activa:
        return web.json_response({
            "success": False,
            "message": ("Solo hay 1 cuenta vinculada, o no queda otra viva (las deshabilitadas por Google se saltan). "
                        "Vincula otra en Ajustes → Proxy de Antigravity."),
        })

    _log_proxy(f"[ANTIGRAVITY PROXY] Rotación en caliente completada. Cuenta activa: {nueva_activa}")
    return web.json_response({
        "success": True,
        "activa": nueva_activa,
        "message": f"Rotado en caliente a {nueva_activa}",
    })


async def handle_auth_quitar(request: web.Request) -> web.Response:
    """Quita una cuenta con copia de seguridad antes; solo acepta el id entero.

    No quita la activa ni la última viva sin `ultima_confirmada`
    (`oauth_auth.porque_no_se_quita`).
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "JSON inválido"}, status=400)
    account = str(body.get("account") or "").strip()
    if not account:
        return web.json_response({"error": "Parámetro 'account' requerido"}, status=400)
    r, fallo = await _en_un_hilo(quitar_cuenta, account, bool(body.get("ultima_confirmada")))
    if fallo is not None:
        return fallo
    if not r.get("ok"):
        return web.json_response({"success": False, "error": r.get("motivo") or "no se pudo quitar",
                                  "falta_confirmar_ultima": bool(r.get("falta_confirmar_ultima"))}, status=409)
    with _CUOTA_CANDADO:
        _CUOTA_LEIDA.pop(account, None)
        # Una lectura de cuota ya en marcha no guarda su resultado (ver `_leer_cuota_de`).
        _CUOTA_QUITADA[account] = _CUOTA_QUITADA.get(account, 0) + 1
    _log_proxy(f"[ANTIGRAVITY PROXY] Cuenta quitada desde el panel: {account} (copia en {r.get('copia')})")
    return web.json_response({"success": True, "quitada": account, "copia": r.get("copia"),
                              "message": f"Cuenta {account} quitada; su copia de seguridad queda en datos/"})


# Cuota por cuenta, con caché de `_CUOTA_TTL_SEG`. Solo un POST consulta a Google:
# un GET, que puede lanzar un `<img>`, solo lee lo guardado.
_CUOTA_TTL_SEG = 90.0
_CUOTA_MINIMO_SEG = 15.0
_CUOTA_PLAZO_SEG = 8.0
_CUOTA_LEIDA: Dict[str, Dict[str, Any]] = {}
# Cuenta cuántas veces se ha quitado cada cuenta. Una lectura que empezó antes
# de quitarla no guarda lo que trae.
_CUOTA_QUITADA: Dict[str, int] = {}
_CUOTA_CANDADO = threading.Lock()
_CUOTA_POR_CUENTA: Dict[str, threading.Lock] = {}
_CUOTA_HILOS = None

# Prueba de vida de las reservas: Google da 200 aunque la cuenta esté bloqueada
# por TOS; solo generar lo destapa. Como mucho cada `_VIDA_CADA_SEG`.
_VIDA_CADA_SEG = 600.0
_VIDA_PROBADA: Dict[str, float] = {}


def _hilos_de_cuota():
    global _CUOTA_HILOS
    with _CUOTA_CANDADO:
        if _CUOTA_HILOS is None:
            from concurrent.futures import ThreadPoolExecutor
            _CUOTA_HILOS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="proxy-cuota")
        return _CUOTA_HILOS


def _familia_del_modelo(nombre: str) -> str:
    n = (nombre or "").lower()
    if n.startswith("gemini"):
        return "gemini"
    if "claude" in n:
        return "claude"
    if "gpt-oss" in n:
        return "gpt-oss"
    return "otros"


def cuota_por_familia(modelos: Dict[str, Dict[str, Any]], preferido: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Devuelve {familia: {"fraccion", "reinicio", "modelo"}} de los modelos de una cuenta.

    La fracción es la de `preferido` si es de su familia; si no, la menor.
    `None` es «sin dato», nunca 0.
    """
    familias: Dict[str, Dict[str, Any]] = {}
    for nombre, m in (modelos or {}).items():
        fam = _familia_del_modelo(nombre)
        cuota, reinicio = m.get("cuota"), m.get("reinicio")
        actual = familias.get(fam)
        if nombre == preferido:
            familias[fam] = {"fraccion": cuota, "reinicio": reinicio, "modelo": nombre, "fija": True}
        elif actual is None or (not actual.get("fija") and cuota is not None
                                and (actual["fraccion"] is None or cuota < actual["fraccion"])):
            familias[fam] = {"fraccion": cuota, "reinicio": reinicio, "modelo": nombre, "fija": False}
    for fam in familias.values():
        fam.pop("fija", None)
    return familias


def _cuota_sabida(cuenta_id: str, modelo: str) -> Optional[float]:
    """Fracción de cuota restante para la familia de `modelo`, según lo ya leído; sin red.
    `None` si no se sabe o Google la renovó después.

    Proveedor de `oauth_auth.CUOTA_SABIDA`.
    """
    leida = _CUOTA_LEIDA.get(str(cuenta_id))
    if not isinstance(leida, dict) or not leida.get("ok"):
        return None
    fam = cuota_por_familia(leida.get("modelos") or {}, modelo).get(_familia_del_modelo(modelo))
    if not isinstance(fam, dict) or not isinstance(fam.get("fraccion"), (int, float)):
        return None
    if fam.get("reinicio"):
        from datetime import datetime
        try:
            vuelve = datetime.fromisoformat(str(fam["reinicio"]).strip().replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError, OverflowError):
            vuelve = None
        if vuelve is not None and float(leida.get("t") or 0.0) < vuelve <= time.time():
            return None
    return float(fam["fraccion"])


# La elección de cuenta (`oauth_auth`, en este proceso) ve la cuota que el proxy ya leyó.
_oauth.CUOTA_SABIDA = _cuota_sabida


def _probar_la_de_reserva(cuenta_id: str, forzar: bool = False) -> Optional[Dict[str, Any]]:
    """Prueba de vida de una cuenta de reserva; None si no le toca. Si revienta, da
    «sin_respuesta».

    `forzar` ignora `_VIDA_CADA_SEG`. Corre con el candado de la cuenta cogido.
    """
    with _CUOTA_CANDADO:
        if not forzar and time.time() - _VIDA_PROBADA.get(cuenta_id, 0.0) < _VIDA_CADA_SEG:
            return None
    try:
        vida = probar_cuenta_guardada(cuenta_id)
    except Exception as e:
        vida = {"estado": "sin_respuesta", "motivo": type(e).__name__, "marcada": False}
    if vida.get("estado") in ("viva", "deshabilitada", "por_verificar"):
        with _CUOTA_CANDADO:
            _VIDA_PROBADA[cuenta_id] = time.time()
    if vida.get("verificada"):
        _log_proxy(f"[ANTIGRAVITY PROXY] ✅ {correo_tapado(cuenta_id)} vuelve a generar: Google ya no pide "
                   f"verificarla. Vuelve a usarse.")
    elif vida.get("por_verificar_nueva"):
        _log_proxy(f"[ANTIGRAVITY PROXY] 🔐 Google pide verificar la cuenta {correo_tapado(cuenta_id)} "
                   f"({str(vida.get('motivo') or '')[:120]}): queda apartada hasta que la verifiques (Ajustes → "
                   f"Modelos).")
    if vida.get("marcada"):
        _log_proxy(f"[ANTIGRAVITY PROXY] 🚫 Google tiene bloqueada la cuenta de reserva {correo_tapado(cuenta_id)} "
                   f"({str(vida.get('motivo') or '')[:120]}): al generar da 403 aunque su cuota contestaba. Queda "
                   f"marcada y apartada.")
    elif vida.get("estado") == "sin_respuesta":
        _log_proxy(f"[ANTIGRAVITY PROXY] ⚠️ La prueba de vida de la cuenta de reserva {correo_tapado(cuenta_id)} no "
                   f"pudo generar ({str(vida.get('motivo') or 'sin motivo')[:240]}): sin comprobar si Google la tiene "
                   f"bloqueada.")
    return vida


# Vigilancia de capacidad en segundo plano. Sin pares apuntados no va a Google.
# Con 200 el par se desapunta; con 429 sigue apuntado.
_CAPACIDAD_PASO_SEG = 60.0
_CAPACIDAD_CADA_SEG = 600.0
_CAPACIDAD_CADUCA_SEG = 6 * 3600.0
# Cada cuánto se vuelve a probar sola una cuenta que pide verificación.
# «Ya la verifiqué: probar ahora» la prueba en el acto.
_VERIFICACION_CADA_SEG = 3600.0
# Última comprobación de cada (cuenta, modelo) en este arranque.
# Con modelo «» es la prueba de verificación.
_CAPACIDAD_PROBADA: Dict[Tuple[str, str], float] = {}


def _pares_sin_capacidad() -> List[Tuple[str, str, float]]:
    """Devuelve (cuenta, modelo de backend, desde) de los pares sin capacidad de las
    cuentas vivas.

    No incluye las cuentas por verificar: su capacidad no dice nada
    (`_cuentas_por_verificar`).
    """
    pares = []
    for fila in listar_cuentas():
        if not isinstance(fila, dict) or not fila.get("id") or fila.get("deshabilitada") or fila.get("por_verificar"):
            continue
        for s in fila.get("sin_capacidad") or []:
            if isinstance(s, dict) and s.get("modelo"):
                try:
                    desde = float(s.get("desde") or 0.0)
                except (TypeError, ValueError):
                    desde = 0.0
                pares.append((str(fila["id"]), str(s["modelo"]), desde))
    return pares


def _cuentas_por_verificar() -> List[Tuple[str, float]]:
    """(cuenta, desde) de las cuentas que Google pide verificar."""
    fuera = []
    for fila in listar_cuentas():
        if isinstance(fila, dict) and fila.get("id") and fila.get("por_verificar") and not fila.get("deshabilitada"):
            try:
                desde = float(fila.get("por_verificar_desde") or 0.0)
            except (TypeError, ValueError):
                desde = 0.0
            fuera.append((str(fila["id"]), desde))
    return fuera


def _comprobar_capacidad_una_vez(ahora: Optional[float] = None) -> List[Dict[str, Any]]:
    """Una vuelta de la comprobación de fondo: devuelve el resultado de cada par. Cada par se prueba
    cada `_CAPACIDAD_CADA_SEG`. Pedir verificar una cuenta no es falta de capacidad.
    """
    ahora = time.time() if ahora is None else ahora
    try:
        pares = _pares_sin_capacidad()
        por_verificar = _cuentas_por_verificar()
    except Exception as e:
        _log_proxy(f"[ANTIGRAVITY PROXY] Capacidad: no se pudo leer lo apuntado ({type(e).__name__}).")
        return []
    hechos = []
    for cuenta, desde in por_verificar:
        with _CUOTA_CANDADO:
            if ahora - max(desde, _CAPACIDAD_PROBADA.get((cuenta, ""), 0.0)) < _VERIFICACION_CADA_SEG:
                continue
            _CAPACIDAD_PROBADA[(cuenta, "")] = ahora
        try:
            r = probar_cuenta_guardada(cuenta)
        except Exception as e:
            r = {"estado": "sin_respuesta", "motivo": type(e).__name__, "marcada": False}
        if r.get("verificada"):
            _log_proxy(f"[ANTIGRAVITY PROXY] ✅ {correo_tapado(cuenta)} vuelve a generar: Google ya no pide "
                       f"verificarla. Vuelve a usarse.")
        elif r.get("marcada"):
            _log_proxy(f"[ANTIGRAVITY PROXY] 🚫 Google tiene bloqueada {correo_tapado(cuenta)} "
                       f"({str(r.get('motivo') or '')[:120]}): queda marcada y apartada.")
        hechos.append({"cuenta": cuenta, "modelo": None, "estado": r.get("estado"),
                       "verificada": bool(r.get("verificada")), "marcada": bool(r.get("marcada"))})
    verificar_ya = set()
    for cuenta, modelo, desde in pares:
        if cuenta in verificar_ya:
            continue
        tapada = correo_tapado(cuenta)
        if desde and ahora - desde >= _CAPACIDAD_CADUCA_SEG:
            # Una marca caducada se quita sin gastar nada; el turno siguiente la prueba de verdad.
            try:
                quitada = quitar_sin_capacidad(cuenta, modelo)
            except Exception as e:
                _log_proxy(f"[ANTIGRAVITY PROXY] Capacidad: no se pudo quitar la marca vieja de {tapada} "
                           f"({type(e).__name__}).")
                continue
            if quitada:
                _log_proxy(f"[ANTIGRAVITY PROXY] ⌛ {tapada} llevaba {(ahora - desde) / 3600:.0f} h apuntada sin "
                           f"capacidad para '{modelo}': la marca caduca y el próximo turno lo prueba de verdad.")
            hechos.append({"cuenta": cuenta, "modelo": modelo, "estado": "caducada",
                           "desapuntada": bool(quitada), "marcada": False})
            continue
        with _CUOTA_CANDADO:
            if ahora - max(desde, _CAPACIDAD_PROBADA.get((cuenta, modelo), 0.0)) < _CAPACIDAD_CADA_SEG:
                continue
            _CAPACIDAD_PROBADA[(cuenta, modelo)] = ahora
        try:
            r = probar_cuenta_guardada(cuenta, modelo)
        except Exception as e:
            r = {"estado": "sin_respuesta", "motivo": type(e).__name__, "marcada": False}
        if r.get("desapuntada"):
            _log_proxy(f"[ANTIGRAVITY PROXY] ✅ {tapada} vuelve a tener capacidad para '{modelo}' (generó): "
                       f"desapuntada, el próximo turno lo usa.")
        elif r.get("marcada"):
            _log_proxy(f"[ANTIGRAVITY PROXY] 🚫 Google tiene bloqueada {tapada} ({str(r.get('motivo') or '')[:120]}): "
                       f"queda marcada y apartada.")
        elif r.get("por_verificar"):
            # No es falta de capacidad: la cuenta queda por verificar, sin sus marcas de capacidad.
            verificar_ya.add(cuenta)
            if r.get("por_verificar_nueva"):
                _log_proxy(f"[ANTIGRAVITY PROXY] 🔐 Google pide verificar {tapada} ({str(r.get('motivo') or '')[:120]})"
                           f": no es falta de capacidad. Queda apartada, sin sus marcas de capacidad, y se vuelve a "
                           f"probar sola cada {_VERIFICACION_CADA_SEG / 3600:.0f} h; se verifica en Ajustes → Modelos.")
        else:
            _log_proxy(f"[ANTIGRAVITY PROXY] 📒 {tapada} sigue sin capacidad para '{modelo}' "
                       f"({str(r.get('motivo') or 'sin motivo')[:160]}): vuelvo a mirar en "
                       f"{_CAPACIDAD_CADA_SEG / 60:.0f} min.")
        hechos.append({"cuenta": cuenta, "modelo": modelo, "estado": r.get("estado"),
                       "desapuntada": bool(r.get("desapuntada")), "marcada": bool(r.get("marcada")),
                       "por_verificar": bool(r.get("por_verificar"))})
    return hechos


async def _vigilar_capacidad() -> None:
    """Bucle de fondo de la comprobación de capacidad. Lo arranca y lo para la app (`crear_app`)."""
    bucle = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(_CAPACIDAD_PASO_SEG)
        try:
            await bucle.run_in_executor(_hilos_de_cuota(), _comprobar_capacidad_una_vez)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _log_proxy(f"[ANTIGRAVITY PROXY] Capacidad: la comprobación de fondo siguió tras un fallo "
                       f"({type(e).__name__}).")


def _leer_cuota_de(cuenta_id: str, refrescar: bool, frescura_seg: float,
                   probar_vida: bool = False, forzar_vida: bool = False) -> Dict[str, Any]:
    """Devuelve la cuota guardada; si es más vieja que `frescura_seg`, la pide a Google.
    `cargar_tokens` devuelve la primera cuenta si el id no existe: comprobar antes que
    sigue vinculada.
    """
    with _CUOTA_CANDADO:
        candado = _CUOTA_POR_CUENTA.setdefault(cuenta_id, threading.Lock())
    with candado:
        with _CUOTA_CANDADO:
            antes = _CUOTA_LEIDA.get(cuenta_id)
            quitada = _CUOTA_QUITADA.get(cuenta_id, 0)
        if antes is not None and time.time() - antes["t"] < frescura_seg and not forzar_vida:
            return antes
        try:
            vinculada = cuenta_id in (cargar_archivo_tokens().get("cuentas") or {})
        except RuntimeError:
            vinculada = False
        if not vinculada:
            return {"t": time.time(), "ok": False, "motivo": "ya no está vinculada", "modelos": {}}
        try:
            r = listar_modelos_disponibles(cuenta_id=cuenta_id, refrescar=refrescar, timeout=_CUOTA_PLAZO_SEG)
        except Exception as e:
            r = {"ok": False, "motivo": f"{type(e).__name__}: {str(e)[:160]}", "modelos": {}}
        if not r.get("ok") and not refrescar and "caducado" in str(r.get("motivo") or "") and antes is not None:
            return antes
        # La prueba de vida también se hace si la cuota da 403: el cuerpo no se guarda y no se
        # reconoce TOS_VIOLATION. Sin token ni red no se hace.
        probar = probar_vida and (r.get("ok") or str(r.get("motivo") or "").startswith("HTTP 403"))
        vida = _probar_la_de_reserva(cuenta_id, forzar_vida) if probar else None
        nueva = {
            "t": time.time(),
            "ok": bool(r.get("ok")),
            "motivo": "" if r.get("ok") else str(r.get("motivo") or "sin respuesta")[:200],
            "modelos": {
                nombre: {"cuota": m.get("cuota"), "reinicio": m.get("reinicio"),
                         "nombre": str(m.get("nombre_visible") or "")[:80]}
                for nombre, m in (r.get("modelos") or {}).items()
                if isinstance(m, dict) and not m.get("interno") and not m.get("desactivado")
            },
        }
        if vida is not None and vida.get("marcada"):
            nueva.update(ok=False, modelos={}, motivo="Google tiene bloqueada esta cuenta (TOS_VIOLATION): no deja "
                                                      "generar con ella aunque su cuota conteste. Queda apartada.")
        with _CUOTA_CANDADO:
            if _CUOTA_QUITADA.get(cuenta_id, 0) == quitada:
                _CUOTA_LEIDA[cuenta_id] = nueva
        if nueva["ok"]:
            # Si Google da cuota a un modelo apuntado sin capacidad, se desapunta y se vuelve a
            # pedir en el acto.
            try:
                quitados = olvidar_sin_cuota_por_lectura(cuenta_id, {n: m.get("cuota")
                                                                     for n, m in nueva["modelos"].items()})
            except Exception:
                quitados = []
            if quitados:
                _log_proxy(f"[ANTIGRAVITY PROXY] ✅ {correo_tapado(cuenta_id)} vuelve a tener cuota para "
                           f"{', '.join(quitados)} (lo dice la lectura de cuota): se le vuelve a pedir.")
        return nueva


# La tarjeta muestra la cuota por modelo tal como la da Google (`quotaInfo`), sin total por cuenta.
# Nada de esto consulta a Google.

def _cadena_de_la_cuenta(preferido: Optional[str]) -> List[str]:
    """Modelos de backend que Atlas pide con una cuenta: primero `preferido` (con nombre de Atlas) y
    luego la cadena de relevo (`construir_cadena_fallback`), sin repetir. Sin `preferido`, solo
    la cadena.
    """
    try:
        nombres = construir_cadena_fallback(preferido) if preferido else list(PRIORIDAD_DE_RELEVO)
    except Exception:
        nombres = list(PRIORIDAD_DE_RELEVO)
    cadena: List[str] = []
    for nombre in nombres:
        try:
            backend = resolver_nombre_backend(str(nombre))[0]
        except Exception:
            backend = str(nombre)
        if backend and backend not in cadena:
            cadena.append(backend)
    return cadena


def _cuota_por_modelo(modelos: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Cuota de cada modelo de una cuenta: {modelo de backend: {"fraccion", "reinicio", "nombre"}}.
    `fraccion` None significa «sin dato». `nombre` es el de Google, o «» si no lo da.
    """
    return {
        str(n): {"fraccion": m.get("cuota"), "reinicio": m.get("reinicio"), "nombre": str(m.get("nombre") or "")}
        for n, m in (modelos or {}).items() if isinstance(m, dict)
    }


def _por_que_relevo(motivo: str) -> str:
    """Motivo del relevo para la tarjeta, en una palabra: «cuota», «capacidad» u «otro».
    Sin códigos de Google: el texto de `client._modelo_de_relevo` es para el registro.
    """
    m = str(motivo or "").lower()
    if "cuota" in m:
        return "cuota"
    if "capacidad" in m or "servidor" in m or "dejó de responder" in m:
        return "capacidad"
    return "otro"


def _quien_contesta(rol: str = "conversational") -> Optional[Dict[str, Any]]:
    """Último modelo que contestó a ese rol y hace cuánto (`hace_s`) de `client.ULTIMA_RESPUESTA`;
    None si ninguno contestó desde el arranque. No caduca aquí: quien lo pinta decide si es
    viejo.
    """
    modulo = sys.modules.get(getattr(AntigravityClient, "__module__", "") or "")
    r = (getattr(modulo, "ULTIMA_RESPUESTA", None) or {}).get(rol)
    if not isinstance(r, dict) or not r.get("modelo"):
        return None
    try:
        hace = round(max(0.0, time.time() - float(r.get("t") or 0.0)), 1)
    except (TypeError, ValueError):
        return None
    relevo = int(r.get("indice") or 0) > 0
    return {"modelo": str(r["modelo"]), "elegido": str(r.get("elegido") or r["modelo"]), "relevo": relevo,
            "por": _por_que_relevo(r.get("motivo")) if relevo else "", "hace_s": hace}


async def handle_auth_cuota(request: web.Request) -> web.Response:
    """GET o POST /v1/auth/cuota?leer=nada|activa|todas&forzar=1&preferido=<modelo>: cuota en caché
    de las cuentas vivas.

    Por GET solo vale `leer=nada`; consultar a Google exige POST en JSON.
    """
    leer = (request.query.get("leer") or "nada").strip().lower()
    if request.method != "POST" and leer != "nada":
        return web.json_response({"error": "Leer la cuota en Google va por POST; un GET solo lee lo guardado "
                                           "(leer=nada)."}, status=405)
    forzar = request.query.get("forzar") in ("1", "true", "si")
    preferido = (request.query.get("preferido") or "").strip()
    # La cadena se calcula con el nombre de Atlas de `preferido`, antes de pasarlo al nombre
    # de backend.
    cadena = _cadena_de_la_cuenta(preferido)
    try:
        preferido = resolver_nombre_backend(preferido)[0] if preferido else None
    except Exception:
        preferido = None
    estado, fallo = await _en_un_hilo(estado_de_las_cuentas)
    if fallo is not None:
        return fallo
    activa = estado["activa"]
    vivas = [c["id"] for c in estado["cuentas"] if not c.get("deshabilitada")]
    if leer == "todas":
        objetivo = sorted(vivas, key=lambda c: c != activa)
    elif leer == "activa":
        objetivo = [activa] if activa in vivas else []
    else:
        objetivo = []
    frescura = _CUOTA_MINIMO_SEG if forzar else _CUOTA_TTL_SEG
    # Con `leer=todas` y `forzar`, prueba las reservas y marca las bloqueadas.
    # La activa no se prueba, salvo si Google pide verificarla.
    probar_vida = leer == "todas" and forzar
    por_verificar = {c["id"] for c in estado["cuentas"] if c.get("por_verificar")}
    bucle = asyncio.get_running_loop()
    for cuenta_id in objetivo:
        await bucle.run_in_executor(_hilos_de_cuota(), _leer_cuota_de, cuenta_id, True, frescura,
                                    probar_vida and (cuenta_id != activa or cuenta_id in por_verificar),
                                    probar_vida and cuenta_id in por_verificar)
    ahora = time.time()
    with _CUOTA_CANDADO:
        leidas = {c: dict(v) for c, v in _CUOTA_LEIDA.items() if c in vivas}
    return web.json_response({
        "activa": activa,
        "principal": _familia_del_modelo(preferido) if preferido else "gemini",
        # Modelos que Atlas pide con cada cuenta, en su orden (el elegido y el relevo).
        "cadena": cadena,
        "cuentas": {
            c: {"ok": v["ok"], "motivo": v["motivo"], "leida_hace_s": round(ahora - v["t"], 1),
                "familias": cuota_por_familia(v["modelos"], preferido),
                # Cuota de cada modelo tal como la da Google. `familias` se conserva para quien ya
                # la usa.
                "modelos": _cuota_por_modelo(v["modelos"])}
            for c, v in leidas.items()
        },
    })


async def handle_auth_login(request: web.Request) -> web.Response:
    """Retirado: responde 410 y remite a la página /vincular y a /v1/auth/vincular.

    El proxy nunca abre un navegador: solo escucha el 51121 cuando lo pide su página.
    """
    return web.json_response({
        "success": False,
        "error": ("Ya no se vincula así: el proxy no abre navegadores. "
                  f"{_oauth.como_vincular_sin_atlas(_puerto_local(request) or PROXY_PORT)} Con Atlas: Ajustes → "
                  "Proxy de Antigravity → «Vincular cuenta de Google» (POST /v1/auth/vincular), o --login en una "
                  "máquina con navegador."),
    }, status=410)


# Vincula desde la PC con las dos mitades de `oauth_auth`. El verifier no sale de aquí.
# Solo JSON; el code no se registra.
def _activar_de_la_peticion(valor: Any) -> Any:
    """Valor de `activar`: «si_hace_falta» (de reserva, salvo que no quede una activa viva), True o
    False.
    """
    if valor is None or valor == "si_hace_falta":
        return "si_hace_falta"
    if isinstance(valor, bool):
        return valor
    return None


async def handle_auth_vincular(request: web.Request) -> web.Response:
    """POST /v1/auth/vincular {destino, activar?, login_hint?} → {ok, state, url, caduca_en,
    plazo_seg, puerto, ruta}.

    `destino` recoge el code y solo él lo canjea. 429 si hay tres pendientes.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "JSON inválido"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "JSON inválido"}, status=400)
    activar = _activar_de_la_peticion(body.get("activar"))
    if activar is None:
        return web.json_response({"ok": False, "codigo": "activar",
                                  "error": "activar tiene que ser «si_hace_falta», true o false."}, status=400)
    try:
        inicio = empezar_vinculacion(str(body.get("destino") or ""), activar, body.get("login_hint"))
    except VinculacionRechazada as e:
        return web.json_response({"ok": False, "codigo": e.codigo, "error": str(e)},
                                 status=429 if e.codigo == "demasiadas" else 400)
    # Al log no van la URL ni el state: solo el destino y la huella.
    _log_proxy(f"[ANTIGRAVITY PROXY] Vinculación de Google {huella_del_state(inicio['state'])} empezada para "
               f"{str(body.get('destino'))[:64]} (caduca en {int(inicio['plazo_seg'] // 60)} min).")
    return web.json_response(dict(inicio, ok=True))


def _canjear_sin_traza(state: str, destino: str, code: Optional[str], error: Optional[str]) -> Dict[str, Any]:
    """Canjea con `canjear_vinculacion` y la prueba de vida; los errores salen con su nombre,
    sin traza.

    Si la cuenta ya existía, su cuota anterior se olvida y la nueva se pide en segundo plano.
    """
    try:
        r = canjear_vinculacion(state, destino, code=code, error=error, probar=probar_cuenta_nueva)
    except Exception as e:
        return {"ok": False, "codigo": "interno", "motivo": f"El canje falló dentro del proxy ({type(e).__name__}).",
                "cuenta": ""}
    cuenta = r.get("cuenta")
    if cuenta and r.get("codigo") in ("vinculada", "deshabilitada"):
        with _CUOTA_CANDADO:
            _CUOTA_LEIDA.pop(cuenta, None)
        if r.get("ok"):
            try:
                _hilos_de_cuota().submit(_leer_cuota_de, cuenta, False, 0.0)
            except RuntimeError:
                pass
    return r


async def handle_auth_vincular_canjear(request: web.Request) -> web.Response:
    """POST /v1/auth/vincular/canjear {state, destino, code | error} → resultado sin tokens.

    Corre en un hilo (hasta ~40 s). Si quien pidió no espera, queda en GET /v1/auth/vincular.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "JSON inválido"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "JSON inválido"}, status=400)
    code, error = body.get("code"), body.get("error")
    r = await asyncio.to_thread(_canjear_sin_traza, str(body.get("state") or ""), str(body.get("destino") or ""),
                                code if isinstance(code, str) else None, error if isinstance(error, str) else None)
    estado = {"state": 400, "desconocida": 404, "otro_destino": 403}.get(r.get("codigo"), 200)
    # El correo de la cuenta se tapa en el registro; nunca va entero.
    _log_proxy(f"[ANTIGRAVITY PROXY] Vinculación de Google {r.get('huella') or '-'}: {r.get('codigo')}"
               f"{' (' + correo_tapado(r['cuenta']) + ')' if r.get('cuenta') else ''}")
    return web.json_response(r, status=estado)


async def handle_auth_vincular_cancelar(request: web.Request) -> web.Response:
    """POST /v1/auth/vincular/cancelar {state | destino} → {ok, canceladas}."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "JSON inválido"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "JSON inválido"}, status=400)
    state = str(body.get("state") or "") or None
    destino = str(body.get("destino") or "").strip() or None
    if not state and not destino:
        return web.json_response({"ok": False, "error": "Hace falta state o destino."}, status=400)
    return web.json_response({"ok": True, "canceladas": cancelar_vinculacion(state, destino)})


async def handle_auth_vincular_estado(request: web.Request) -> web.Response:
    """GET /v1/auth/vincular → {pendientes, ultimas}: sin state, code ni tokens."""
    return web.json_response(vinculaciones_en_curso())


async def handle_image_generations(request: web.Request) -> web.Response:
    """Compatible con OpenAI: POST /v1/images/generations. Atlas no lo usa;
    llama a `generar_imagen_async`.

    Solo lee `prompt` y devuelve 1024x1024 en `b64_json`.
    `n`, `size` y `response_format` se ignoran.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": {"message": "Invalid JSON", "type": "invalid_request_error"}}, status=400)

    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return web.json_response({"error": {"message": "prompt is required", "type": "invalid_request_error"}}, status=400)

    ok, img_bytes, mime_o_err = await generar_imagen_async(prompt=prompt)
    if not ok or not img_bytes:
        return web.json_response({"error": {"message": f"Error generando imagen: {mime_o_err}", "type": "image_generation_error"}}, status=500)

    return web.json_response({
        "created": int(time.time()),
        "data": [
            {
                "b64_json": base64.b64encode(img_bytes).decode("utf-8"),
                "revised_prompt": prompt,
            }
        ],
    })


# Las cuentas solo se tocan desde Atlas: /v1/auth/ rechaza `Origin` y `Sec-Fetch-Site`,
# que mandan los navegadores. Sus POST deben ser JSON.
def _porque_no_se_atiende(request) -> str:
    """Devuelve '' si la petición a /v1/auth/* puede seguir; si no, el motivo."""
    sitio = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if request.headers.get("Origin") or (sitio and sitio != "none"):
        return ("Las cuentas del proxy no se tocan desde una página web: solo desde Atlas "
                "(Ajustes del panel) o a mano en esta máquina (curl, python).")
    if request.method == "POST" and request.content_type != "application/json":
        return "Las órdenes de /v1/auth/ van en JSON (Content-Type: application/json)."
    return ""


@web.middleware
async def _cuentas_solo_desde_esta_maquina(request, handler):
    if request.path.startswith("/v1/auth/"):
        motivo = _porque_no_se_atiende(request)
        if motivo:
            return web.json_response({"error": motivo}, status=403)
    return await handler(request)


# Página /vincular: vincula sin Atlas desde un navegador de esta máquina. Cualquier web abierta en
# ese navegador puede empujarlo a pedirle cosas: todo lo que cambia algo es POST, y cada POST pide
# el Host del proxy, un Origin (o Referer) del mismo origen y el testigo de la página.
_RUTA_DE_LA_PAGINA = _oauth.RUTA_DE_LA_PAGINA
_TESTIGOS_DE_LA_PAGINA: "collections.OrderedDict[str, float]" = collections.OrderedDict()
_TESTIGOS_MAX = 64
_TESTIGO_VIVE_SEG = 3600.0
_CANDADO_TESTIGOS = threading.Lock()
# La vinculación que lleva la página (state y escucha del 51121), una a la vez. Su candado solo se
# toma en hilos: `parar` puede esperar a la escucha.
_VINCULACION_DE_LA_PAGINA: Dict[str, Any] = {"state": None, "escucha": None}
_CANDADO_VINCULACION_DE_LA_PAGINA = threading.Lock()
_CUERPO_MAX_DE_LA_PAGINA = 16 * 1024


def _puerto_local(request) -> Optional[int]:
    """Puerto en el que escucha el proxy, leído del socket de la petición; None si no se sabe."""
    transporte = getattr(request, "transport", None)
    try:
        return int(transporte.get_extra_info("sockname")[1])
    except (AttributeError, TypeError, IndexError, ValueError):
        return None


def _hosts_de_la_pagina(puerto: Optional[int]) -> Tuple[str, ...]:
    return (f"127.0.0.1:{puerto}", f"localhost:{puerto}") if puerto else ()


def _nuevo_testigo() -> str:
    testigo = secrets.token_urlsafe(32)
    ahora = time.time()
    with _CANDADO_TESTIGOS:
        for viejo in [t for t, caduca in _TESTIGOS_DE_LA_PAGINA.items() if caduca <= ahora]:
            del _TESTIGOS_DE_LA_PAGINA[viejo]
        _TESTIGOS_DE_LA_PAGINA[testigo] = ahora + _TESTIGO_VIVE_SEG
        while len(_TESTIGOS_DE_LA_PAGINA) > _TESTIGOS_MAX:
            _TESTIGOS_DE_LA_PAGINA.popitem(last=False)
    return testigo


def _testigo_valido(testigo: Any) -> bool:
    """Compara con todos los testigos vivos en tiempo constante: no sale antes en el que acierta."""
    if not isinstance(testigo, str) or not testigo:
        return False
    ahora = time.time()
    with _CANDADO_TESTIGOS:
        vivos = [t for t, caduca in _TESTIGOS_DE_LA_PAGINA.items() if caduca > ahora]
    dado, vale = testigo.encode("utf-8"), False
    for t in vivos:
        vale |= hmac.compare_digest(dado, t.encode("utf-8"))
    return vale


def _origen_de_la_pagina_valido(request, host: str) -> bool:
    """El POST viene de la propia página: Origin (o, sin él, Referer) igual a http://<host>."""
    esperado = f"http://{host}"
    sitio = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sitio and sitio != "same-origin":
        return False
    origen = request.headers.get("Origin")
    if origen is not None:
        return origen.strip().lower() == esperado
    referer = urlparse(request.headers.get("Referer") or "")
    return f"{referer.scheme}://{referer.netloc}".lower() == esperado


def _cabeceras_de_la_pagina(nonce: str = "") -> Dict[str, str]:
    # `same-origin` y no `no-referrer`: con `no-referrer` el navegador manda `Origin: null` en los
    # POST y no se podría saber que vienen de la página. A Google no le llega nada igualmente.
    estilo = f"'nonce-{nonce}'" if nonce else "'none'"
    return {
        "Content-Security-Policy": (f"default-src 'none'; style-src {estilo}; base-uri 'none'; "
                                    f"form-action 'self' https://accounts.google.com; frame-ancestors 'none'"),
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "same-origin",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }


_ESTILO_DE_LA_PAGINA = (
    "body{margin:0;font-family:system-ui,-apple-system,sans-serif;background:#0b0f19;color:#f8fafc;"
    "padding:48px 16px}"
    "main{max-width:560px;margin:0 auto;background:#1e293b;border:1px solid #334155;border-radius:12px;"
    "padding:28px 32px}"
    "h1{color:#8b5cf6;font-size:22px;margin:0 0 8px}"
    "h2{color:#f8fafc;font-size:16px;margin:24px 0 8px}"
    "p{color:#94a3b8;font-size:15px;line-height:1.6;margin:8px 0}"
    "ul{list-style:none;padding:0;margin:8px 0}"
    "li{display:flex;justify-content:space-between;gap:12px;padding:10px 0;border-top:1px solid #334155;"
    "font-size:15px}"
    ".estado{color:#94a3b8;font-size:14px;text-align:right}"
    ".activa{color:#c4b5fd;font-weight:600}"
    ".apartada{color:#fbbf24}"
    ".caja{border:1px solid #334155;border-radius:8px;padding:12px 14px;margin:16px 0}"
    ".caja.bien{border-color:#8b5cf6}.caja.mal{border-color:#f87171}"
    ".caja p{margin:4px 0}"
    "form{margin:12px 0}"
    "button{background:#8b5cf6;color:#fff;border:0;border-radius:8px;padding:10px 18px;font-size:15px;"
    "cursor:pointer}"
    "button.secundario{background:transparent;color:#94a3b8;border:1px solid #334155}"
    "input[type=text],input[type=password]{width:100%;box-sizing:border-box;background:#0b0f19;color:#f8fafc;border:1px solid #334155;"
    "border-radius:8px;padding:10px;font-size:14px;margin:6px 0 10px}"
    "label{color:#94a3b8;font-size:14px}"
    "a{color:#8b5cf6}"
)


def _documento_de_la_pagina(nonce: str, cuerpo: str) -> str:
    return ("<!doctype html><html lang=\"es\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>Proxy de Antigravity · cuentas</title>"
            f"<style nonce=\"{nonce}\">{_ESTILO_DE_LA_PAGINA}</style></head><body><main>{cuerpo}</main></body></html>")


def _respuesta_de_la_pagina(cuerpo: str, estado: int = 200) -> web.Response:
    nonce = secrets.token_urlsafe(16)
    return web.Response(text=_documento_de_la_pagina(nonce, cuerpo), status=estado, content_type="text/html",
                        charset="utf-8", headers=_cabeceras_de_la_pagina(nonce))


def _rechazo_de_la_pagina(motivo: str) -> web.Response:
    respuesta = _respuesta_de_la_pagina(
        f"<h1>No se atiende</h1><p>{_html.escape(motivo)}</p>"
        f"<p><a href=\"{_RUTA_DE_LA_PAGINA}\">Abrir la página de las cuentas</a></p>", 403)
    respuesta[_MOTIVO_EN_EL_ACCESO] = motivo[:120]
    return respuesta


async def _porque_no_es_de_la_pagina(request) -> str:
    """'' si la petición a /vincular puede seguir; si no, el motivo. Lee el formulario de los POST."""
    puerto = _puerto_local(request)
    host = (request.headers.get("Host") or "").strip().lower()
    if host not in _hosts_de_la_pagina(puerto):
        return (f"Esta página solo se abre como http://127.0.0.1:{puerto or PROXY_PORT}{_RUTA_DE_LA_PAGINA} o "
                f"http://localhost:{puerto or PROXY_PORT}{_RUTA_DE_LA_PAGINA} (por un túnel SSH, con el mismo "
                f"puerto a los dos lados).")
    if request.method != "POST":
        return ""
    if not _origen_de_la_pagina_valido(request, host):
        return "Esta orden no viene de la propia página del proxy: no se atiende."
    largo = request.content_length
    if largo is None or largo > _CUERPO_MAX_DE_LA_PAGINA:
        return "La orden no dice su tamaño o es demasiado grande."
    if request.content_type != "application/x-www-form-urlencoded":
        return "Las órdenes de esta página van como formulario."
    formulario = await request.post()
    if not _testigo_valido(formulario.get("testigo")):
        return "La página caducó o es de antes de reiniciar el proxy: vuelve a abrirla y repite."
    return ""


@web.middleware
async def _pagina_de_vincular_solo_de_si_misma(request, handler):
    if request.path == _RUTA_DE_LA_PAGINA or request.path.startswith(_RUTA_DE_LA_PAGINA + "/"):
        motivo = await _porque_no_es_de_la_pagina(request)
        if motivo:
            return _rechazo_de_la_pagina(motivo)
    return await handler(request)


def _canjear_desde_la_pagina(state: str, code: Optional[str], error: Optional[str]) -> Dict[str, Any]:
    """Canjea la vinculación de la página (vuelta al 51121 o dirección pegada) y la da por acabada."""
    r = _canjear_sin_traza(state, _oauth.DESTINO_ESTA_MAQUINA, code, error)
    escucha = None
    with _CANDADO_VINCULACION_DE_LA_PAGINA:
        if _VINCULACION_DE_LA_PAGINA["state"] == state:
            escucha = _VINCULACION_DE_LA_PAGINA["escucha"]
            _VINCULACION_DE_LA_PAGINA.update(state=None, escucha=None)
    if escucha is not None:
        escucha.parar()
    _log_proxy(f"[ANTIGRAVITY PROXY] Vinculación de Google {r.get('huella') or '-'} desde la página: "
               f"{r.get('codigo')}{' (' + correo_tapado(r['cuenta']) + ')' if r.get('cuenta') else ''}")
    return r


def _cancelar_desde_la_pagina() -> int:
    with _CANDADO_VINCULACION_DE_LA_PAGINA:
        state, escucha = _VINCULACION_DE_LA_PAGINA["state"], _VINCULACION_DE_LA_PAGINA["escucha"]
        _VINCULACION_DE_LA_PAGINA.update(state=None, escucha=None)
    if escucha is not None:
        escucha.parar()
    return cancelar_vinculacion(state) if state else 0


def _empezar_desde_la_pagina(activar: Any, volver_a: str) -> Dict[str, Any]:
    """Abre la escucha del 51121 y empieza la vinculación de esta máquina; {"url"} o {"codigo", "motivo"}.

    El puerto se abre ANTES de empezar: si otra vinculación lo usa, no se toca nada.
    """
    try:
        _oauth.credenciales_oauth()
    except _oauth.SinCredencialesOAuth as e:
        return {"codigo": "credenciales", "motivo": str(e)}
    _cancelar_desde_la_pagina()
    with _CANDADO_VINCULACION_DE_LA_PAGINA:
        try:
            escucha = _oauth.EscuchaDeLaVuelta(_oauth.PLAZO_LOGIN_SEG, volver_a)
        except OSError as e:
            return {"codigo": "ocupado",
                    "motivo": f"El puerto {_oauth.PORT} de esta máquina ya lo usa otra vinculación (Atlas Sentinel o "
                              f"--login) u otro programa ({type(e).__name__}): no se pisa. Espera a que acabe y "
                              f"vuelve a probar."}
        try:
            inicio = empezar_vinculacion(_oauth.DESTINO_ESTA_MAQUINA, activar)
        except VinculacionRechazada as e:
            escucha.parar()
            return {"codigo": e.codigo, "motivo": str(e)}
        state = inicio["state"]
        escucha.empezar(state, lambda recibido: _canjear_desde_la_pagina(
            state, recibido.get("code"), recibido.get("error")))
        _VINCULACION_DE_LA_PAGINA.update(state=state, escucha=escucha)
    # Al log no van la URL ni el state: solo la huella.
    _log_proxy(f"[ANTIGRAVITY PROXY] Vinculación de Google {huella_del_state(state)} empezada desde la página "
               f"(escucha en el {escucha.puerto} durante {int(escucha.plazo_seg // 60)} min).")
    return {"codigo": "empezada", "url": inicio["url"]}


def _pegar_desde_la_pagina(texto: str) -> Dict[str, Any]:
    with _CANDADO_VINCULACION_DE_LA_PAGINA:
        state = _VINCULACION_DE_LA_PAGINA["state"]
    if not state:
        return {"ok": False, "codigo": "sin_vinculacion", "cuenta": "",
                "motivo": "No hay ninguna vinculación en curso desde esta página: pulsa el botón de vincular "
                          "primero."}
    return _oauth.canjear_lo_pegado(state, texto, canjear=_canjear_desde_la_pagina)


def _datos_de_la_pagina() -> Dict[str, Any]:
    """Lo que pinta la página, sin tokens, code, state ni direcciones de verificación; correos tapados."""
    datos: Dict[str, Any] = {"cuentas": [], "error_cuentas": "", "sin_credenciales": "", "faltan": [],
                             "en_curso": None, "ultima": None}
    try:
        _oauth.credenciales_oauth()
    except _oauth.SinCredencialesOAuth as e:
        datos["sin_credenciales"], datos["faltan"] = str(e), _credenciales_que_faltan()
    try:
        filas = listar_cuentas()
    except _oauth.TokensIlegibles as e:
        filas, datos["error_cuentas"] = [], str(e)
    except Exception as e:
        filas, datos["error_cuentas"] = [], f"No se pudieron leer las cuentas ({type(e).__name__})."
    for fila in filas:
        porque = _oauth.por_que_no_contesta(fila)
        if not porque and fila.get("sin_cuota_por_modelo"):
            porque = "sin cuota para algún modelo"
        datos["cuentas"].append({"correo": correo_tapado(fila.get("id") or fila.get("email")),
                                 "activa": bool(fila.get("activa")), "estado": porque})
    curso = vinculaciones_en_curso()
    with _CANDADO_VINCULACION_DE_LA_PAGINA:
        state, escucha = _VINCULACION_DE_LA_PAGINA["state"], _VINCULACION_DE_LA_PAGINA["escucha"]
    if state and any(p.get("huella") == huella_del_state(state) for p in curso["pendientes"]):
        datos["en_curso"] = {"escuchando": bool(escucha is not None and escucha.abierta()),
                             "puerto": _oauth.PORT,
                             "minutos": max(1, int(((escucha.fin if escucha else time.time()) - time.time()) // 60) + 1)}
    for fila in reversed(curso["ultimas"]):
        if fila.get("destino") == _oauth.DESTINO_ESTA_MAQUINA:
            datos["ultima"] = {"ok": bool(fila.get("ok")), "motivo": str(fila.get("motivo") or ""),
                               "correo": correo_tapado(fila["cuenta"]) if fila.get("cuenta") else ""}
            break
    return datos


def _html_de_la_pagina(datos: Dict[str, Any], aviso: Optional[Dict[str, Any]] = None) -> str:
    e = _html.escape
    testigo = e(_nuevo_testigo())
    partes = ["<h1>Cuentas de Google del proxy</h1>",
              "<p>Las cuentas con las que contesta este proxy de Antigravity.</p>"]

    def caja(bien: bool, texto: str) -> str:
        return f"<div class=\"caja {'bien' if bien else 'mal'}\"><p>{e(texto)}</p></div>"

    if aviso:
        partes.append(caja(bool(aviso.get("ok")), str(aviso.get("texto") or "")))
    elif datos.get("ultima") and not datos.get("en_curso"):
        u = datos["ultima"]
        partes.append(caja(u["ok"], (f"{u['correo']}: " if u["correo"] else "") + "Última vinculación: " + u["motivo"]))
    if datos.get("error_cuentas"):
        partes.append(caja(False, datos["error_cuentas"]))
    elif datos.get("cuentas"):
        filas = []
        for c in datos["cuentas"]:
            estado = c["estado"] or "lista"
            clase = "apartada" if c["estado"] else ""
            activa = " <span class=\"activa\">· activa</span>" if c["activa"] else ""
            filas.append(f"<li><span>{e(c['correo'])}{activa}</span>"
                         f"<span class=\"estado {clase}\">{e(estado)}</span></li>")
        partes.append("<ul>" + "".join(filas) + "</ul>")
    elif datos.get("sin_credenciales"):
        partes.append("<p>Todavía no hay ninguna cuenta vinculada.</p>")
    else:
        partes.append("<p>Todavía no hay ninguna cuenta vinculada. Vincula la primera.</p>")

    if datos.get("sin_credenciales"):
        partes.append(caja(False, datos["sin_credenciales"]))
        # Nunca se rellenan con lo enviado: el valor no vuelve al HTML.
        campos = "".join(
            f"<label for=\"{e(n)}\">{e(n)}</label>"
            f"<input type=\"{'password' if n.endswith('_SECRET') else 'text'}\" id=\"{e(n)}\" name=\"{e(n)}\" "
            "autocomplete=\"off\" spellcheck=\"false\" maxlength=\"512\" required>"
            for n in datos.get("faltan") or _CREDENCIALES)
        partes.append(
            "<h2>Credenciales del cliente OAuth</h2>"
            "<p>Sin ellas no se puede vincular ninguna cuenta. Se guardan en el .env del proxy y valen al momento, "
            "sin reiniciar; lo que ya esté puesto no se toca.</p>"
            f"<form method=\"post\" action=\"{_RUTA_DE_LA_PAGINA}/credenciales\">"
            f"<input type=\"hidden\" name=\"testigo\" value=\"{testigo}\">{campos}"
            "<button type=\"submit\">Guardar</button></form>")
        return "".join(partes)
    curso = datos.get("en_curso")
    if curso:
        escucha = (f"Este proxy escucha la vuelta de Google en el puerto {curso['puerto']} de su máquina "
                   f"{curso['minutos']} min más.") if curso["escuchando"] else ""
        partes.append(
            "<h2>Vinculación en curso</h2>"
            f"<p>{e(escucha)} Si el navegador está en otra máquina, Google te deja en una dirección "
            f"http://localhost:{e(str(curso['puerto']))}/oauth-callback?… que no carga: cópiala entera y pégala "
            "aquí.</p>"
            f"<form method=\"post\" action=\"{_RUTA_DE_LA_PAGINA}/pegar\">"
            f"<input type=\"hidden\" name=\"testigo\" value=\"{testigo}\">"
            "<label for=\"vuelta\">Pega aquí la dirección a la que te devolvió Google</label>"
            "<input type=\"text\" id=\"vuelta\" name=\"vuelta\" autocomplete=\"off\" spellcheck=\"false\" "
            "maxlength=\"8192\" required><button type=\"submit\">Canjear</button></form>"
            f"<form method=\"post\" action=\"{_RUTA_DE_LA_PAGINA}/cancelar\">"
            f"<input type=\"hidden\" name=\"testigo\" value=\"{testigo}\">"
            "<button type=\"submit\" class=\"secundario\">Cancelar</button></form>")
    boton = ("Empezar otra vez" if curso else "Vincular otra cuenta" if datos.get("cuentas")
             else "Vincular cuenta de Google")
    partes.append(
        f"<form method=\"post\" action=\"{_RUTA_DE_LA_PAGINA}/empezar\">"
        f"<input type=\"hidden\" name=\"testigo\" value=\"{testigo}\">"
        f"<p><label><input type=\"checkbox\" name=\"activar\" value=\"si\"> Usarla ya como activa</label></p>"
        f"<button type=\"submit\">{boton}</button></form>"
        f"<p>Te lleva a Google para elegir la cuenta; mientras, el proxy escucha un rato en el puerto "
        f"{e(str(_oauth.PORT))} de su máquina para recoger la vuelta.</p>")
    return "".join(partes)


async def _pintar_la_pagina(aviso: Optional[Dict[str, Any]] = None, estado: int = 200) -> web.Response:
    datos = await asyncio.to_thread(_datos_de_la_pagina)
    return _respuesta_de_la_pagina(_html_de_la_pagina(datos, aviso), estado)


async def handle_pagina_vincular(request: web.Request) -> web.Response:
    """GET /vincular: las cuentas (correos tapados) y el botón para vincular otra. No cambia nada."""
    return await _pintar_la_pagina()


async def handle_pagina_vincular_empezar(request: web.Request) -> web.Response:
    """POST /vincular/empezar: abre la escucha del 51121 y manda el navegador a Google (303)."""
    formulario = await request.post()
    activar = True if formulario.get("activar") == "si" else "si_hace_falta"
    volver_a = f"http://{request.headers.get('Host', '').strip().lower()}{_RUTA_DE_LA_PAGINA}"
    r = await asyncio.to_thread(_empezar_desde_la_pagina, activar, volver_a)
    if r.get("url"):
        return web.Response(status=303, headers=dict(_cabeceras_de_la_pagina(), Location=r["url"]))
    estado = {"ocupado": 409, "demasiadas": 429, "credenciales": 503}.get(r.get("codigo"), 400)
    return await _pintar_la_pagina({"ok": False, "texto": r.get("motivo") or "No se pudo empezar."}, estado)


async def handle_pagina_vincular_pegar(request: web.Request) -> web.Response:
    """POST /vincular/pegar: canjea la dirección de vuelta pegada (o solo el code). No va al registro."""
    formulario = await request.post()
    vuelta = formulario.get("vuelta")
    r = await asyncio.to_thread(_pegar_desde_la_pagina, vuelta if isinstance(vuelta, str) else "")
    texto = (f"{correo_tapado(r['cuenta'])}: " if r.get("cuenta") else "") + str(r.get("motivo") or "")
    estado = 200 if r.get("ok") else (409 if r.get("codigo") == "sin_vinculacion" else 400)
    return await _pintar_la_pagina({"ok": bool(r.get("ok")), "texto": texto}, estado)


async def handle_pagina_vincular_cancelar(request: web.Request) -> web.Response:
    """POST /vincular/cancelar: cierra la escucha del 51121 y quita la vinculación de la página."""
    quitadas = await asyncio.to_thread(_cancelar_desde_la_pagina)
    texto = ("Cancelada: no se ha vinculado nada." if quitadas
             else "No había ninguna vinculación en curso desde esta página.")
    return await _pintar_la_pagina({"ok": True, "texto": texto})


async def handle_pagina_vincular_credenciales(request: web.Request) -> web.Response:
    """POST /vincular/credenciales: guarda en el `.env` las credenciales OAuth que falten (303 a la página)."""
    formulario = await request.post()
    valores = {n: formulario.get(n) for n in _CREDENCIALES if n in formulario}
    try:
        nombres = await asyncio.to_thread(_oauth.guardar_credenciales_oauth, valores)
    except _oauth.CredencialesOAuthYaDefinidas as e:
        return await _pintar_la_pagina({"ok": False, "texto": str(e)}, 409)
    except _oauth.CredencialesOAuthNoValidas as e:
        return await _pintar_la_pagina({"ok": False, "texto": f"No se guardó nada: {e}"}, 400)
    except OSError as e:
        return await _pintar_la_pagina({"ok": False, "texto": f"No se pudo escribir el .env ({type(e).__name__})."},
                                       500)
    _log_proxy(f"[ANTIGRAVITY PROXY] Guardadas en el .env desde la página: {', '.join(nombres)}.")
    return web.Response(status=303, headers=dict(_cabeceras_de_la_pagina(), Location=_RUTA_DE_LA_PAGINA))


def crear_app():
    # Permitir payloads de hasta 100MB para soportar imágenes multimodales de alta resolución en base64
    app = web.Application(client_max_size=100 * 1024 * 1024,
                          middlewares=[_cuentas_solo_desde_esta_maquina, _pagina_de_vincular_solo_de_si_misma])
    app.router.add_get("/v1/models", handle_models)
    app.router.add_post("/v1/chat/completions", handle_chat_completions)
    app.router.add_post("/v1/images/generations", handle_image_generations)
    app.router.add_get("/v1/auth/accounts", handle_auth_accounts)
    app.router.add_post("/v1/auth/switch", handle_auth_switch)
    app.router.add_post("/v1/auth/rotate", handle_auth_rotate)
    app.router.add_post("/v1/auth/login", handle_auth_login)
    app.router.add_post("/v1/auth/vincular", handle_auth_vincular)
    app.router.add_get("/v1/auth/vincular", handle_auth_vincular_estado)
    app.router.add_post("/v1/auth/vincular/canjear", handle_auth_vincular_canjear)
    app.router.add_post("/v1/auth/vincular/cancelar", handle_auth_vincular_cancelar)
    # La cuota por GET solo devuelve lo guardado; preguntar a Google es un POST
    # (ver `handle_auth_cuota`).
    app.router.add_get("/v1/auth/cuota", handle_auth_cuota)
    app.router.add_post("/v1/auth/cuota", handle_auth_cuota)
    app.router.add_post("/v1/auth/quitar", handle_auth_quitar)
    app.router.add_get(_RUTA_DE_LA_PAGINA, handle_pagina_vincular)
    app.router.add_post(_RUTA_DE_LA_PAGINA + "/empezar", handle_pagina_vincular_empezar)
    app.router.add_post(_RUTA_DE_LA_PAGINA + "/pegar", handle_pagina_vincular_pegar)
    app.router.add_post(_RUTA_DE_LA_PAGINA + "/cancelar", handle_pagina_vincular_cancelar)
    app.router.add_post(_RUTA_DE_LA_PAGINA + "/credenciales", handle_pagina_vincular_credenciales)
    vigias: List[asyncio.Future] = []

    async def _arrancar_vigia(_app):
        vigias.append(asyncio.ensure_future(_vigilar_capacidad()))

    async def _parar_vigia(_app):
        for tarea in vigias:
            tarea.cancel()

    # Al apagar el proxy, el 51121 no se queda abierto.
    async def _cerrar_la_escucha_de_la_pagina(_app):
        await asyncio.to_thread(_cancelar_desde_la_pagina)

    app.on_startup.append(_arrancar_vigia)
    app.on_cleanup.append(_parar_vigia)
    app.on_cleanup.append(_cerrar_la_escucha_de_la_pagina)
    return app


_servidor_iniciado = False
_servidor_lock = threading.Lock()


class _AccesosSoloSiFallan(AbstractAccessLogger):
    """Registro de aiohttp: solo escribe las respuestas 4xx y 5xx.

    El supervisor consulta /v1/models cada 30 s y no debe llenar el log.
    """

    def log(self, request, response, duracion):
        if response.status >= 400:
            # Incluye el X-Request-Id de la respuesta, si lo trae, para relacionar las
            # líneas de una misma petición.
            ident = (getattr(response, "headers", None) or {}).get("X-Request-Id")
            try:
                motivo = response.get(_MOTIVO_EN_EL_ACCESO) or ""
            except Exception:
                motivo = ""
            _log_proxy(f"[ANTIGRAVITY PROXY]{f' [{ident}]' if ident else ''} {request.method} {request.path} -> "
                       f"{response.status} ({duracion:.2f}s){f' · {motivo}' if motivo else ''}")


# `handler_cancellation` corta la petición a Google si el cliente se va; aiohttp lo trae apagado.
# Sin él, un reintento gasta cuota.
_OPCIONES_SERVIDOR: Dict[str, Any] = {
    "access_log_class": _AccesosSoloSiFallan,
    "handler_cancellation": True,
}


_ARTE = ("▄▀█ ▀█▀ █   ▄▀█ █▀   █▀█ █▀█ █▀█ ▀▄▀ █▄█",
         "█▀█  █  █▄▄ █▀█ ▄█   █▀▀ █▀▄ █▄█ █ █  █")
_VIOLETA, _LILA, _MORADO, _BLANCO = (139, 92, 246), (167, 139, 250), (124, 58, 237), (255, 255, 255)
_CREDENCIALES = ("ANTIGRAVITY_CLIENT_ID", "ANTIGRAVITY_CLIENT_SECRET")


def _credenciales_que_faltan() -> List[str]:
    """Las variables del cliente OAuth vacías en el entorno; las dos si no se sabe cuál."""
    import os
    return [n for n in _CREDENCIALES if not (os.getenv(n) or "").strip()] or list(_CREDENCIALES)


def _admite_color(salida) -> bool:
    import os
    if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb":
        return False
    try:
        if not salida.isatty():
            return False
        if os.name != "nt":
            return True
        import ctypes
        import msvcrt
        kernel32 = ctypes.windll.kernel32
        manejador = ctypes.c_void_p(msvcrt.get_osfhandle(salida.fileno()))
        modo = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(manejador, ctypes.byref(modo)):
            return False
        # 0x0004 = ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return bool(modo.value & 0x0004) or bool(kernel32.SetConsoleMode(manejador, modo.value | 0x0004))
    except Exception:
        return False


def _estado_del_banner() -> Dict[str, Any]:
    """{"cuentas": n o None si el fichero no se lee, "activa": correo tapado, "faltan": [variables]}."""
    import io
    import contextlib
    estado: Dict[str, Any] = {"cuentas": None, "activa": "", "faltan": []}
    try:
        cuentas = listar_cuentas()
        estado["cuentas"] = len(cuentas)
        activa = next((c for c in cuentas if c.get("activa")), None)
        estado["activa"] = correo_tapado(activa.get("email")) if activa else ""
    except Exception:
        pass
    try:
        # Su propio aviso lo sustituye el banner.
        with contextlib.redirect_stdout(io.StringIO()):
            _oauth.credenciales_oauth()
    except _oauth.SinCredencialesOAuth:
        estado["faltan"] = _credenciales_que_faltan()
    except Exception:
        pass
    return estado


def _a_ascii(texto: str) -> str:
    import unicodedata
    for raro, llano in (("…", "..."), ("·", "-"), ("─", "-")):
        texto = texto.replace(raro, llano)
    texto = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return texto.encode("ascii", "replace").decode("ascii")


def _texto_del_banner(puerto: int, estado: Dict[str, Any], compacto: bool = False, color: bool = False,
                      unicode: bool = True, ancho: int = 80) -> str:
    """Banner del arranque. El compacto es para dentro de Atlas: sin nombre grande, sin color."""
    import os
    color = color and not compacto

    def pintar(texto: str, rgb: tuple, negrita: bool = False) -> str:
        if not color or not texto:
            return texto
        return f"\033[{'1;' if negrita else ''}38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{texto}\033[0m"

    def fila(etiqueta: str, valor: str, rgb: Optional[tuple] = None) -> str:
        etiqueta = f"{etiqueta:<{9 if compacto else 10}}"
        return "  " + pintar(etiqueta, _VIOLETA) + (pintar(valor, rgb, True) if rgb else valor)

    base = f"http://127.0.0.1:{puerto}"
    n, faltan = estado.get("cuentas"), estado.get("faltan") or []
    if n is None:
        situacion = "no se pudo leer el fichero de tokens"
    elif not n:
        situacion = "ninguna cuenta; vincúlala en Cuentas" if compacto else "ninguna cuenta vinculada"
    else:
        situacion = f"{n} vinculada{'s' if n != 1 else ''}"
        situacion += f" · activa {estado['activa']}" if estado.get("activa") else ", ninguna activa"

    if compacto:
        lineas = [f"[ANTIGRAVITY PROXY] Escuchando en {base}/v1",
                  fila("Modelos", f"{base}/v1/models"),
                  fila("Cuentas", f"{base}{_RUTA_DE_LA_PAGINA}"),
                  fila("Estado", situacion)]
        if faltan:
            varias = len(faltan) > 1
            lineas.append(fila("Aviso", f"falta{'n' if varias else ''} {faltan[0]}{' y _SECRET' if varias else ''}: "
                                        f"pon{'las' if varias else 'la'} en Cuentas"))
    else:
        regla = "  " + pintar(("─" if unicode else "-") * max(10, min(ancho - 4, 56)), _MORADO)
        if unicode and ancho >= 44:
            cabecera = ["  " + pintar(_ARTE[0], _LILA, True), "  " + pintar(_ARTE[1], _MORADO, True)]
        else:
            cabecera = ["  " + pintar("A T L A S   P R O X Y", _LILA, True)]
        lineas = ["", *cabecera,
                  "  " + pintar("servidor local compatible con la API de OpenAI", _LILA),
                  regla,
                  fila("API", f"{base}/v1", _BLANCO),
                  fila("Modelos", f"{base}/v1/models", _BLANCO),
                  fila("Cuentas", f"{base}{_RUTA_DE_LA_PAGINA}", _BLANCO),
                  "",
                  fila("Estado", situacion)]
        if n == 0:
            # Lanzado por el proxy.py de la carpeta suelta, la orden es la suya.
            suelto = os.path.basename(sys.argv[0] if sys.argv else "") == "proxy.py"
            orden = "python proxy.py cuentas --login" if suelto else "python oauth_auth.py --login"
            lineas += [fila("Vincular", "en la página de Cuentas, o con:"), fila("", orden)]
        if faltan:
            varias = len(faltan) > 1
            lineas.append(fila("Aviso", "faltan las credenciales OAuth:" if varias else "falta una credencial OAuth:"))
            lineas += [fila("", nombre) for nombre in faltan]
            lineas.append(fila("", f"pon{'las' if varias else 'la'} en la página de Cuentas"))
        lineas += [regla, "  " + pintar("Ctrl+C para pararlo.", _LILA), ""]
    texto = "\n".join(lineas)
    return texto if unicode else _a_ascii(texto)


def _pintar_banner(puerto: int, compacto: bool = False) -> None:
    # Nunca impide arrancar: si algo falla, el proxy sale sin banner.
    try:
        import shutil
        salida = sys.stdout
        estado = _estado_del_banner()
        ancho = shutil.get_terminal_size((80, 24)).columns
        color = _admite_color(salida)
        texto = _texto_del_banner(puerto, estado, compacto, color, True, ancho)
        try:
            # Sin codificación (un StringIO, la captura del panel) guarda texto: vale todo.
            texto.encode(getattr(salida, "encoding", None) or "utf-8")
        except (UnicodeError, LookupError):
            texto = _texto_del_banner(puerto, estado, compacto, color, False, ancho)
        print(texto, flush=True)
    except Exception:
        pass


def _correr_servidor_en_hilo(puerto: int = PROXY_PORT):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    app = crear_app()
    runner = web.AppRunner(app, **_OPCIONES_SERVIDOR)
    loop.run_until_complete(runner.setup())
    site = web.TCPSite(runner, "127.0.0.1", puerto)
    loop.run_until_complete(site.start())
    loop.run_forever()


def asegurar_proxy_activo(puerto: int = PROXY_PORT) -> bool:
    """Levanta el proxy en un hilo daemon si no responde en el puerto; True cuando está listo."""
    global _servidor_iniciado
    with _servidor_lock:
        try:
            r = requests.get(f"http://127.0.0.1:{puerto}/v1/models", timeout=0.8)
            if r.status_code == 200:
                _servidor_iniciado = True
                return True
        except Exception:
            pass

        t = threading.Thread(target=_correr_servidor_en_hilo, args=(puerto,), daemon=True)
        t.start()

        for _ in range(30):
            time.sleep(0.1)
            try:
                r = requests.get(f"http://127.0.0.1:{puerto}/v1/models", timeout=0.5)
                if r.status_code == 200:
                    _servidor_iniciado = True
                    _pintar_banner(puerto, compacto=True)
                    return True
            except Exception:
                pass
        return False


def iniciar_servidor_proxy(puerto: int = PROXY_PORT):
    """Inicia el servidor proxy HTTP en localhost de forma síncrona."""
    try:
        r = requests.get(f"http://127.0.0.1:{puerto}/v1/models", timeout=0.8)
        if r.status_code == 200:
            print(f"\n[ANTIGRAVITY PROXY] Ya hay una instancia activa respondiendo en http://127.0.0.1:{puerto}/v1")
            print("El proxy ya está listo para recibir peticiones de ATLAS.")
            return
    except Exception:
        pass

    app = crear_app()
    _pintar_banner(puerto)
    web.run_app(app, host="127.0.0.1", port=puerto, **_OPCIONES_SERVIDOR)


if __name__ == "__main__":
    iniciar_servidor_proxy()
