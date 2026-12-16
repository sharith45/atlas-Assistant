"""Cliente de NVIDIA NIM (cliente OpenAI)."""
import os
import re
import json
import time
import asyncio
import logging
# `openai` se importa al pedir el primer cliente, no al arrancar.
# `atlas.py` lo precarga en un hilo aparte.
def _AsyncOpenAI(*args, **kwargs):
    """Crea un `AsyncOpenAI`, importando `openai` la primera vez que se usa."""
    global _openai_asyncopenai
    if _openai_asyncopenai is None:
        from openai import AsyncOpenAI as _AO
        _openai_asyncopenai = _AO
    return _openai_asyncopenai(*args, **kwargs)


_openai_asyncopenai = None


def calentar_openai() -> None:
    """Importa `openai` sin bloquear, sin abrir conexiones ni hacer peticiones.

    Para pagar la primera petición, ver `calentar_el_modelo()`.
    """
    global _openai_asyncopenai
    if _openai_asyncopenai is None:
        try:
            from openai import AsyncOpenAI as _AO
            _openai_asyncopenai = _AO
        except Exception:
            pass


# Ya pagado el coste de la primera petición. Una vez por proceso.
_MODELO_CALIENTE = False


def calentar_el_modelo(role: str = "conversational") -> float:
    """Calienta el modelo con una petición mínima. Devuelve los segundos que costó, o 0.0 si
    ya estaba caliente.

    Si falla, el modelo no queda marcado como caliente.
    """
    global _MODELO_CALIENTE
    if _MODELO_CALIENTE:
        return 0.0
    _MODELO_CALIENTE = True  # Se marca antes de esperar, para que no entren dos a la vez.
    import asyncio
    import time as _time
    t0 = _time.perf_counter()

    async def _una_de_mentira():
        api = NvidiaAPI(role=role)
        # Sin clave no se calienta: la petición daría 400 y ensuciaría la consola al arrancar.
        if not getattr(api, "api_key", None):
            await api.cerrar()
            return
        try:
            # Respuesta corta, solo para abrir el camino. El límite es 200, no 16: un modelo que
            # razona gasta tokens pensando y puede dejar la respuesta vacía.
            await api.chat_completion(
                [{"role": "user", "content": "Responde solo: ok"}],
                parse_json=False, max_tokens=200,
                bypass_tracker=True, agent_source=role)
        finally:
            # Cierra el cliente en el bucle que lo creó: si no, sus conexiones quedan atadas a un
            # bucle cerrado. Ver `NvidiaAPI.cerrar`.
            await api.cerrar()

    # Usa `core.bucles.correr`: con un bucle ya activo en el hilo, crea otro propio (si no,
    # RuntimeError) y apaga los generadores antes de cerrar.
    try:
        from core.bucles import correr
        correr(_una_de_mentira(), plazo=60)
    except Exception as e:
        logger.debug(f"El calentamiento del modelo falló: {e}")
        _MODELO_CALIENTE = False
    return _time.perf_counter() - t0
from dotenv import load_dotenv

from utils.metrics import TokenTracker
from utils.logger import DebugLogger
from core.paths import env_path
from core.config import (
    has_reasoning_support,
    get_configured_reasoning_effort,
    get_reasoning_effort_for_model,
    get_nvidia_max_context,
    estimate_tokens,
    get_model_config
)

logger = logging.getLogger("NvidiaAPI")
load_dotenv(dotenv_path=env_path(), override=True)

TOOL_NAMES = [
    "write_file", "edit_file_patch", "read_file", "list_directory", 
    "execute_command", "grep", "glob", "webfetch", "websearch", 
    "question", "todo_write", "todo", "apply_patch", "done",
    "skill", "mcp_call", "append_file", "create_workspace",
    "compile_html_to_pdf", "compile_json_to_docx", "compile_docx_to_pdf", "compile_json_to_xlsx", "compile_yaml_to_pptx",
    "compile_json_to_project", "comando",
]

def extract_balanced_json(text: str) -> str:
    idx = text.find('{')
    if idx == -1:
        return ""
    
    bracket_stack = []
    in_string = False
    escape_next = False
    
    for i in range(idx, len(text)):
        char = text[i]
        
        if escape_next:
            escape_next = False
            continue
            
        if char == '\\':
            if in_string:
                escape_next = True
            continue
            
        if char == '"':
            in_string = not in_string
            continue
            
        if not in_string:
            if char == '{':
                bracket_stack.append('}')
            elif char == '[':
                bracket_stack.append(']')
            elif char in ('}', ']'):
                if bracket_stack and bracket_stack[-1] == char:
                    bracket_stack.pop()
                    if not bracket_stack:
                        return text[idx:i+1]
                else:
                    pass
    return ""

def infer_tool_name_from_args(args: dict) -> str:
    if not args:
        return "done"
    keys = args.keys()
    # Con argumentos ilegibles se devuelve `write_file`, nunca `done`, que cierra la misión.
    if "__argumentos_ilegibles__" in keys:
        return "write_file"
    if "todos" in keys:
        return "todo_write"
    if "command" in keys:
        return "execute_command"
    if "find_content" in keys or "replace_content" in keys:
        return "edit_file_patch"
    if "patch" in keys:
        return "apply_patch"
    if "start_line" in keys or "end_line" in keys:
        return "read_file"
    if "pattern" in keys:
        if "include" in keys or "path" not in keys:
            return "grep"
        return "glob"
    if "url" in keys or "format" in keys:
        return "webfetch"
    if "query" in keys:
        return "websearch"
    if "text" in keys:
        return "question"
    if "action" in keys:
        return "todo"
    if "summary" in keys:
        return "done"
    if "content" in keys and "target" in keys:
        return "write_file"
    if "content" in keys:
        return "write_file"
    if "target" in keys:
        target = args.get("target", "")
        if target.endswith((".md", ".txt", ".py", ".js", ".html", ".css", ".json", ".env")):
            return "read_file"
        return "list_directory"
    if "skill" in keys or "skill_name" in keys:
        return "skill"
    return "done"

def _nombres_ofrecidos(tools) -> set:
    """Nombres que el modelo puede llamar: las herramientas enviadas y, si va `comando`, sus
    comandos diferidos del `enum`. El Agente OS acepta también el nombre directo del comando.
    """
    nombres = set()
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        f = t.get("function") if isinstance(t.get("function"), dict) else t
        nombre = f.get("name")
        if not nombre:
            continue
        nombres.add(nombre)
        if nombre == "comando":
            nombre_prop = ((f.get("parameters") or {}).get("properties") or {}).get("nombre") or {}
            nombres.update(str(n) for n in (nombre_prop.get("enum") or []))
    return nombres


def _con_nombre_de_comando(name: str, parsed_args, texto: str):
    """Saca `nombre` de un `comando(nombre=..., argumentos='{...}')` escrito como texto; la
    primera llave es la de dentro.

    Devuelve {nombre, argumentos}; cualquier otro caso, tal cual.
    """
    if name == "comando" and isinstance(parsed_args, dict) and "argumentos" not in parsed_args:
        # Busca `nombre=` como palabra suelta: no `sobrenombre=` ni `--nombre=`.
        m_nombre = re.search(r"(?<![\w\-\"'])nombre\s*=\s*[\"']([\w\-]+)[\"']", texto)
        if m_nombre:
            return {"nombre": m_nombre.group(1), "argumentos": parsed_args}
    return parsed_args


def parse_text_tool_call(content: str, ofrecidas=None) -> dict:
    """Devuelve la llamada escrita como texto, o None. `ofrecidas` limita los nombres
    (`_nombres_ofrecidos`); con filtro, palabras como comando, todo o done solo cuentan si se
    ofrecieron.
    """
    import time

    # Formato explícito: `[Llamada a herramienta: nombre(...)]`,
    # `Action: nombre(...)` o `[Tool Call: ...]`.
    llamada_match = re.search(
        r"(?:\[(?:Llamada a herramienta|Tool Call):\s*|(?:\bAction|\bTool Call):\s*)([a-zA-Z0-9_-]+)\s*(?:[\(:]|\s*\{)(.*?)(?:\]|\n\n|\Z)",
        content,
        re.DOTALL | re.IGNORECASE
    )
    if llamada_match and (ofrecidas is None or llamada_match.group(1).strip() in ofrecidas):
        fn_name = llamada_match.group(1).strip()
        raw_body = llamada_match.group(2).strip()
        json_candidate = extract_balanced_json(raw_body) or extract_balanced_json("{" + raw_body)
        if not json_candidate and raw_body.endswith(")"):
            json_candidate = extract_balanced_json(raw_body[:-1].strip())
        if json_candidate:
            try:
                parsed_args = _con_nombre_de_comando(fn_name, _repair_and_parse_json(json_candidate), raw_body)
                if parsed_args:
                    return {
                        "id": "text_call_" + str(int(time.time() * 1000)),
                        "name": fn_name,
                        "data": parsed_args
                    }
            except Exception:
                pass

    for name in TOOL_NAMES:
        if ofrecidas is not None and name not in ofrecidas:
            continue
        pattern = r"\b" + re.escape(name) + r"\s*([\(\{\s].*)"
        match = re.search(pattern, content, re.DOTALL)
        if match:
            args_part = match.group(1).strip()
            
            if not args_part or args_part[0] not in ("{", "("):
                continue
                
            json_candidate = extract_balanced_json(args_part)
            if json_candidate:
                try:
                    parsed_args = _con_nombre_de_comando(name, _repair_and_parse_json(json_candidate), args_part)
                    if parsed_args:
                        return {
                            "id": "text_call_" + str(int(time.time() * 1000)),
                            "name": name,
                            "data": parsed_args
                        }
                except Exception:
                    pass
            
            # Si no hay JSON utilizable (o no hay `{}`), se usa la lectura sin formato JSON.
            temp_args = args_part
            if temp_args.startswith("(") and temp_args.endswith(")"):
                temp_args = temp_args[1:-1].strip()
            elif temp_args.startswith("("):
                if temp_args.endswith(")"):
                    temp_args = temp_args[1:-1].strip()
                else:
                    temp_args = temp_args[1:].strip()
            
            try:
                parsed_args = _repair_and_parse_json(temp_args)
                if parsed_args:
                    return {
                        "id": "text_call_" + str(int(time.time() * 1000)),
                        "name": name,
                        "data": parsed_args
                    }
            except Exception:
                pass
    return None

# Solo se descarta lo que explica un corte (`_ESCAPE_A_MEDIAS`, `_es_un_par_a_medias`).
# Si hay que tirar más, estaba roto: no se devuelve nada parcial.
_ESCAPE_A_MEDIAS = re.compile(r'\\(?:u[0-9a-fA-F]{0,3})?')
_TRAMO_DE_CADENA = re.compile(r'[^"\\]*(?:\\.[^"\\]*)*', re.DOTALL)
_CADENA_JSON = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*(?:"|\\)?', re.DOTALL)
_LITERAL_A_MEDIAS = re.compile(r'[-+.\w]*')
# Una coma colgante (`[1, 2,]`) no es un corte: se quita antes de leer el JSON.
# Las cadenas se saltan enteras (grupo 1 de `_COMA_COLGANTE`).
_COMA_COLGANTE = re.compile('(' + _CADENA_JSON.pattern + r')|,(?=\s*[}\]])', re.DOTALL)
# Un corte real se resuelve en menos de diez intentos. El tope de
# `_TOPE_DE_INTENTOS_DE_REPARACION` es para lo que no es un corte.
_TOPE_DE_INTENTOS_DE_REPARACION = 64


def _es_un_par_a_medias(cola: str) -> bool:
    """Indica si lo que queda tras el corte es como mucho una coma, una clave, dos
    puntos y un literal a medias.

    Se comprueba por pasos, no con una regex: una cola larga que no casa se
    reintentaría de muchas formas.
    """
    resto = cola.strip()
    if resto.startswith(","):
        resto = resto[1:].lstrip()
    if resto.startswith('"'):
        resto = resto[_CADENA_JSON.match(resto).end():].lstrip()
    if resto.startswith(":"):
        resto = resto[1:].lstrip()
    return _LITERAL_A_MEDIAS.fullmatch(resto) is not None


def _repair_and_parse_json(raw: str) -> dict:
    """Devuelve el primer objeto JSON del texto, también dentro de un bloque markdown,
    reparando lo cortado. Lanza ValueError si no sale un objeto con datos o si está roto por
    dentro.
    """
    cleaned = raw.strip()
    if not cleaned:
        return {}

    # Se parsea primero sin tocar el texto, porque comillas y backticks pueden ser contenido.
    # `strict=False` admite saltos y tabuladores crudos.
    try:
        parsed = json.loads(cleaned, strict=False)
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            return {"items": parsed}
    except Exception:
        pass

    # Solo si todo el mensaje va envuelto en un bloque Markdown ```json ... ```.
    if cleaned.startswith("```"):
        c_block = cleaned
        if "```json" in c_block:
            parts = c_block.split("```json", 1)
            if len(parts) > 1:
                c_block = parts[1].split("```", 1)[0].strip()
        else:
            parts = c_block.split("```", 1)
            if len(parts) > 1:
                c_block = parts[1].split("```", 1)[0].strip()
        try:
            parsed = json.loads(c_block, strict=False)
            if isinstance(parsed, dict):
                return parsed
            if isinstance(parsed, list):
                return {"items": parsed}
        except Exception:
            pass

    start = cleaned.find('{')
    if start == -1:
        start_list = cleaned.find('[')
        if start_list != -1:
            start = start_list
        else:
            raise ValueError(f"No se encontró ningún objeto JSON en: {cleaned[:120]}")

    # Decodifica el primer valor completo, ignorando lo que haya detrás.
    texto = _COMA_COLGANTE.sub(lambda m: m.group(1) or "", cleaned[start:])
    try:
        parsed, _ = json.JSONDecoder(strict=False).raw_decode(texto)
    except ValueError:
        pass
    else:
        if isinstance(parsed, dict) and parsed:
            return parsed
        # Un `{}` vacío o una cita como `[1]` en prosa no es el JSON de nadie: se rechaza.
        raise ValueError(f"Lo único con forma de JSON no es un objeto con datos: {cleaned[start:start + 120]}")

    # Una sola pasada: por carácter, si está en cadena y qué cierres quedan.
    # La pila es una lista enlazada: guardarla en cada posición no copia nada.
    total = len(texto)
    en_cadena = bytearray(total + 1)
    cierres = [None] * (total + 1)
    pila = None
    in_string = False
    escape = False
    valido_hasta = total
    i = 0
    while i < total:
        char = texto[i]
        if escape:
            escape = False
        elif char == '\\':
            escape = True
        elif char == '"':
            in_string = not in_string
        elif in_string:
            # Dentro de una cadena no hay nada que mirar hasta la comilla de cierre: el
            # tramo entero, con sus escapes, se marca de una vez.
            j = _TRAMO_DE_CADENA.match(texto, i).end()
            en_cadena[i + 1:j + 1] = b"\x01" * (j - i)
            cierres[i + 1:j + 1] = [pila] * (j - i)
            i = j
            continue
        elif char == '{':
            pila = ('}', pila)
        elif char == '[':
            pila = (']', pila)
        elif char in ('}', ']'):
            if pila is None or pila[0] != char:
                # Al encontrar un cierre que no casa, se corta ahí: nada más largo se puede cerrar.
                valido_hasta = i
                break
            pila = pila[1]
        en_cadena[i + 1] = in_string
        cierres[i + 1] = pila
        i += 1

    largo = valido_hasta
    intentos = 0
    while largo > 0 and intentos < _TOPE_DE_INTENTOS_DE_REPARACION:
        # No se corta tras una barra suelta al final (número impar de barras) ni tras un blanco
        # fuera de cadena.
        barras = largo
        while barras > 0 and texto[barras - 1] == '\\':
            barras -= 1
        if (largo - barras) % 2 or (not en_cadena[largo] and texto[largo - 1].isspace()):
            largo -= 1
            continue
        intentos += 1
        candidato = [texto[:largo], '"' if en_cadena[largo] else '']
        pila = cierres[largo]
        while pila is not None:
            candidato.append(pila[0])
            pila = pila[1]
        try:
            parsed = json.loads("".join(candidato), strict=False)
        except json.JSONDecodeError as e:
            if e.pos < largo:
                largo = e.pos
            elif en_cadena[largo]:
                # Si la cadena sobrante está bien cerrada (una clave sin valor), se corta antes de
                # abrirla.
                largo = en_cadena.rfind(0, 0, largo)
            else:
                largo -= 1
            continue
        cola = texto[largo:]
        if cola and not (_ESCAPE_A_MEDIAS.fullmatch(cola) if en_cadena[largo] else _es_un_par_a_medias(cola)):
            raise ValueError(f"El JSON no está cortado sino roto por dentro: solo se lee hasta el "
                             f"carácter {largo} de {total} y detrás queda: {cola[:80]}")
        if isinstance(parsed, dict) and parsed:
            return parsed
        break

    raise ValueError("No se pudo extraer ni reparar un objeto JSON válido del texto.")


def _argumentos_de_llamada(crudo, finish_reason: str = "", cortado: bool = False) -> dict:
    """Devuelve los argumentos de una llamada nativa ya leídos; marca si no se pueden ejecutar.

    `cortado`: el stream murió sin `finish_reason`.
    """
    crudo = crudo or ""
    if not crudo.strip():
        return {}
    # Se intenta el JSON tal cual antes de repararlo: necesitar reparación ya es una señal,
    # porque los argumentos bien formados siempre cierran con `}`.
    try:
        args = json.loads(crudo, strict=False)
        reparado = False
    except Exception:
        reparado = True
        try:
            args = _repair_and_parse_json(crudo)
        except Exception:
            args = {}
    if args is None:
        args = {}  # `null`: una llamada sin parámetros, dicha de otra forma
    elif not isinstance(args, dict):
        args, reparado = {}, True  # una lista o un literal no son argumentos
    # Una llamada cortada no se puede ejecutar, aunque el reparador devuelva algo válido.
    # Por longitud o stream muerto se marca aunque cierre con `}`.
    se_corto = finish_reason == "length" or cortado
    if reparado and (se_corto or not crudo.rstrip().endswith("}")):
        args["__llamada_truncada__"] = {
            "recibido": len(crudo),
            "motivo": "longitud" if finish_reason == "length" else "argumentos incompletos",
        }
    # Un JSON con texto que no da argumentos es una llamada rota, no una sin parámetros.
    # Un `{}` escrito tal cual sí es una llamada sin parámetros.
    if reparado and not args:
        args = {
            "__argumentos_ilegibles__": {
                "recibido": len(crudo),
                "truncado": se_corto,
                "muestra_final": crudo[-160:],
            }
        }
    return args

def merge_system_messages(messages_list):
    new_messages = []
    system_contents = []
    for msg in messages_list:
        if msg.get("role") == "system":
            system_contents.append(msg.get("content", ""))
        else:
            # Clonar el mensaje para no mutar el original en el historial
            new_messages.append(dict(msg))
            
    if system_contents:
        system_text = "\n\n".join(system_contents)
        user_idx = -1
        for idx, msg in enumerate(new_messages):
            if msg.get("role") == "user":
                user_idx = idx
                break
                
        if user_idx != -1:
            user_msg = new_messages[user_idx]
            if isinstance(user_msg.get("content"), list):
                user_msg["content"] = list(user_msg["content"])
                injected = False
                for block_idx, block in enumerate(user_msg["content"]):
                    if block.get("type") == "text":
                        new_block = dict(block)
                        new_block["text"] = f"[SYSTEM INSTRUCTION]\n{system_text}\n[END SYSTEM INSTRUCTION]\n\n" + new_block["text"]
                        user_msg["content"][block_idx] = new_block
                        injected = True
                        break
                if not injected:
                    user_msg["content"].insert(0, {"type": "text", "text": system_text})
            else:
                user_msg["content"] = f"[SYSTEM INSTRUCTION]\n{system_text}\n[END SYSTEM INSTRUCTION]\n\n" + str(user_msg.get("content", ""))
        else:
            # Sin mensajes de usuario en el historial, la instrucción del sistema pasa a ser el
            # primer mensaje de usuario.
            new_messages.insert(0, {"role": "user", "content": system_text})
            
    return new_messages

def sanear_surrogates(obj):
    """Sanea strings, listas o diccionarios: cambia los surrogates aislados (U+D800 a U+DFFF)
    por U+FFFD.

    Un escape de surrogate en esta docstring va con contrabarra doble; con una sola, el módulo no
    importa.
    """
    if isinstance(obj, str):
        return obj.encode('utf-8', 'replace').decode('utf-8')
    elif isinstance(obj, list):
        return [sanear_surrogates(x) for x in obj]
    elif isinstance(obj, tuple):
        return tuple(sanear_surrogates(x) for x in obj)
    elif isinstance(obj, dict):
        return {sanear_surrogates(k): sanear_surrogates(v) for k, v in obj.items()}
    return obj
            
def _diagnostico_de_vacio(response, es_stream: bool, razonamiento: str,
                          salida_permitida: int) -> str:
    """Devuelve una línea con los datos que explican por qué el turno salió vacío.

    Se calcula en el momento del fallo; después la respuesta se descarta.
    """
    datos = [f"stream={es_stream}", f"salida_permitida={salida_permitida}"]
    try:
        opcion = (getattr(response, "choices", None) or [None])[0]
        datos.append(f"finish_reason={getattr(opcion, 'finish_reason', None)!r}")
        mensaje = getattr(opcion, "message", None)
        if mensaje is not None:
            razonamiento = razonamiento or (
                getattr(mensaje, "reasoning_content", None) or getattr(mensaje, "reasoning", None) or ""
            )
            herramientas = getattr(mensaje, "tool_calls", None)
            datos.append(f"tool_calls={0 if herramientas is None else len(herramientas)}")
        uso = getattr(response, "usage", None)
        if uso is not None:
            datos.append(f"tokens_generados={getattr(uso, 'completion_tokens', None)}")
            datos.append(f"tokens_prompt={getattr(uso, 'prompt_tokens', None)}")
    except Exception as e:
        datos.append(f"(no se pudo inspeccionar: {type(e).__name__})")
    datos.append(f"razonamiento={len(razonamiento or '')} chars")
    return " · ".join(datos)


# Ante una generación vacía esperar no sirve: pocos reintentos y cortos.
# La política vive en el cliente y la comparten todos los agentes.
_MAX_VACIAS = 3
_ESPERA_VACIA = 2.0

# Antes de apagar el streaming, dos reintentos: apagarlo quita la vista en vivo.
# Con los remedios de `response_format` y `reasoning_effort`.
_MAX_VACIAS_STREAMING = 2

# Segundos sin bytes tras los que un stream se da por muerto.
# El reloj se reinicia con cada chunk: un turno largo que sigue llegando no lo dispara.
_SILENCIO_MAX_STREAM = 45.0

# Techo de la espera entre reintentos de transporte (429, 5xx, timeout, gateway).
# Sin él, `base_delay * 2**intento` crece demasiado.
_MAX_ESPERA_REINTENTO = 30.0

# Con el proxy sin cuentas vivas, el 500 no se reintenta: esperar no lo arregla.
# Lo marca su `type` (`proxy_server._tipo_de_error`).
_TIPOS_SIN_CUENTA_VIVA = {"antigravity_sin_cuentas": "sin_cuentas",
                          "antigravity_deshabilitadas": "deshabilitadas",
                          "antigravity_ninguna_cuenta": "ninguna_cuenta"}


def _sin_cuenta_viva(e) -> str:
    """«sin_cuentas», «deshabilitadas» o «ninguna_cuenta» si el proxy no tiene cuentas con que
    contestar; «» si es otro error.

    Lee `e.type` o, si no viene, el texto del error.
    """
    tipo = getattr(e, "type", None)
    if isinstance(tipo, str) and tipo in _TIPOS_SIN_CUENTA_VIVA:
        return _TIPOS_SIN_CUENTA_VIVA[tipo]
    texto = str(e)
    return next((motivo for clave, motivo in _TIPOS_SIN_CUENTA_VIVA.items() if clave in texto), "")


# Cadena de relevo agotada (`antigravity_cadena_agotada`): repetir la llamada no sirve.
# Se sale a la primera con el error original.
_TIPO_CADENA_AGOTADA = "antigravity_cadena_agotada"


def _cuerpo_del_error(e) -> dict:
    """El `error` del JSON que devolvió el servidor (el SDK de OpenAI lo deja en `e.body`); {} si no lo hay."""
    cuerpo = getattr(e, "body", None)
    if isinstance(cuerpo, dict) and isinstance(cuerpo.get("error"), dict):
        cuerpo = cuerpo["error"]
    return cuerpo if isinstance(cuerpo, dict) else {}


# El proxy marca cada error con `retryable`, y `retry_after` si Google dice cuándo.
# Con `retryable: false` el error no se repite tal cual.
def _cadena_agotada(e) -> bool:
    """Indica si un error no se debe repetir tal cual: cadena agotada del proxy, o `retryable:
    false`.
    """
    tipo = getattr(e, "type", None)
    if tipo == _TIPO_CADENA_AGOTADA or _TIPO_CADENA_AGOTADA in str(e):
        return True
    if _cuerpo_del_error(e).get("retryable") is False:
        return True
    return bool(re.search(r"['\"]retryable['\"]\s*:\s*(False|false)\b", str(e)))


def _espera_que_pide(e) -> float:
    """Los segundos que el servidor pide esperar antes de repetir (`retry_after`); 0 si no lo dice.
    """
    valor = _cuerpo_del_error(e).get("retry_after")
    if valor is None:
        hallado = re.search(r"['\"]retry_after['\"]\s*:\s*(\d+(?:\.\d+)?)", str(e))
        valor = hallado.group(1) if hallado else None
    try:
        return max(0.0, float(valor)) if valor is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _generacion_vacia(response, es_stream: bool, contenido_stream: str,
                      herramienta_stream: str, args_stream: str) -> bool:
    """Indica si el turno acabó sin texto ni llamada a herramienta; el razonamiento no cuenta.

    En streaming mira lo acumulado; sin streaming, `choices[0].message`.
    """
    if es_stream:
        return not ((contenido_stream and contenido_stream.strip()) or herramienta_stream or args_stream)

    opciones = getattr(response, "choices", None)
    if not opciones:
        return True
    mensaje = getattr(opciones[0], "message", None)
    if mensaje is None:
        return True
    texto = (getattr(mensaje, "content", None) or "").strip()
    herramientas = getattr(mensaje, "tool_calls", None) or []
    return not texto and len(herramientas) == 0


def tokens_en_cache(uso) -> int:
    """Tokens servidos de caché: `prompt_tokens_details.cached_tokens` (OpenAI),
    `prompt_cache_hit_tokens` (DeepSeek), `cache_read_input_tokens` (Anthropic),
    `cachedContentTokenCount` (Gemini); 0 si ninguno.
    """
    if not uso:
        return 0

    def leer(obj, clave):
        if isinstance(obj, dict):
            return obj.get(clave)
        return getattr(obj, clave, None)

    mejor = 0
    for valor in (leer(leer(uso, "prompt_tokens_details"), "cached_tokens"),
                  leer(uso, "prompt_cache_hit_tokens"),
                  leer(uso, "cache_read_input_tokens"),
                  leer(uso, "cachedContentTokenCount"),
                  leer(uso, "cached_content_token_count")):
        try:
            mejor = max(mejor, int(valor or 0))
        except (TypeError, ValueError):
            pass
    return mejor


def tokens_de_pensamiento(uso):
    """Tokens de salida que fueron pensamiento, o None si el proveedor no lo dice.

    Se lee de `completion_tokens_details.reasoning_tokens`. `completion_tokens` lo incluye: sin
    este dato contaría como texto.
    """
    if not uso:
        return None
    detalles = uso.get("completion_tokens_details") if isinstance(uso, dict) else getattr(
        uso, "completion_tokens_details", None)
    if not detalles:
        return None
    valor = detalles.get("reasoning_tokens") if isinstance(detalles, dict) else getattr(
        detalles, "reasoning_tokens", None)
    try:
        return None if valor is None else int(valor)
    except (TypeError, ValueError):
        return None


def _quien_contesto(respuesta) -> dict:
    """`modelo_real`, `relevo` y `huella` de una respuesta (o trozo del gasto) del proxy de
    Antigravity, para `cache_del_prompt.anotar`.

    `{}` si no lo dice (otro proveedor o un proxy anterior).
    """
    real = getattr(respuesta, "atlas_modelo_real", None)
    if not isinstance(real, str) or not real:
        return {}
    huella = getattr(respuesta, "atlas_huella_cache", None)
    return {"modelo_real": real[:80], "relevo": getattr(respuesta, "atlas_relevo", None) is True,
            "huella": huella[:64] if isinstance(huella, str) else ""}


def _uso_como_dict(uso) -> dict:
    """Devuelve el `usage` de `_chat_completion_raw` como dict, con y sin streaming.

    Incluye `reasoning_tokens` (None si el proveedor no lo dice); `completion_tokens` sigue
    incluyendo el pensamiento.
    """
    return {
        "prompt_tokens": getattr(uso, "prompt_tokens", 0),
        "completion_tokens": getattr(uso, "completion_tokens", 0),
        "total_tokens": getattr(uso, "total_tokens", 0),
        "prompt_cache_hit_tokens": tokens_en_cache(uso),
        "reasoning_tokens": tokens_de_pensamiento(uso),
    }


class TypeSafeAPI:
    """Cliente de preguntas tipadas de System One de TypeSafe (`jev-*`), no de chat.

    Un `noul` no trae `confidence` y varía ±0,03 entre llamadas: ningún umbral a menos de 0,05.
    Compara fechas mal.
    """

    _clientes = {}

    def __init__(self, role: str = None, model: str = None):
        from core.config import (
            get_model_for_role, get_api_key_for_provider, get_base_url_for_provider,
            es_system_one,
        )
        load_dotenv(dotenv_path=env_path(), override=True)

        self.role = role
        elegido = model or (get_model_for_role(role) if role else "")
        # Si el rol tiene un System One en Ajustes, se pregunta por ese.
        # Con un modelo de chat se cae al alias; aquí solo se pregunta de forma tipada.
        self.model = elegido if es_system_one(elegido) else "jev-latest"
        self.provider = "typesafe"
        self.api_key = get_api_key_for_provider(self.provider)
        base = get_base_url_for_provider(self.provider) or "https://api.typesafe.ai/v1/"
        self.endpoint = base.rstrip("/") + "/systemone"

    @classmethod
    def _cliente(cls):
        import httpx
        bucle = asyncio.get_running_loop()
        cliente = cls._clientes.get(bucle)
        if cliente is None or cliente.is_closed:
            # Descarta los clientes de bucles ya cerrados; si no, cada `asyncio.run` dejaría un
            # cliente colgado para siempre.
            for viejo in [b for b in cls._clientes if b.is_closed()]:
                cls._clientes.pop(viejo, None)
            cliente = cls._clientes[bucle] = httpx.AsyncClient()
        return cliente

    async def system_one(self, state, questions: dict, timeout: float = 4.0,
                         intentos: int = 2) -> dict:
        """Evalúa `questions` contra `state`; devuelve siempre un dict con `success` y nunca lanza.

        Reintenta solo los 429 y 529 (`intentos`, respeta `retry-after`); otro fallo se devuelve
        en el primer intento.
        """
        if not self.api_key:
            return {"success": False, "error": "Falta TYPESAFE_API_KEY en el .env"}
        if not questions:
            return {"success": False, "error": "No se paso ninguna pregunta"}
        res = await self._preguntar(state, questions, timeout, intentos)
        _anotar_system_one(bool(res.get("success")), str(res.get("error") or ""))
        return res

    async def _preguntar(self, state, questions: dict, timeout: float, intentos: int) -> dict:
        cuerpo = {"model": self.model, "state": state, "questions": questions}
        cabeceras = {"Authorization": f"Bearer {self.api_key}",
                     "Content-Type": "application/json"}
        intento = 0
        while True:
            t0 = time.perf_counter()
            try:
                resp = await self._cliente().post(self.endpoint, json=cuerpo,
                                                  headers=cabeceras, timeout=timeout)
                if resp.status_code == 200:
                    datos = resp.json()
                    respuestas = datos.get("answers")
                    if not isinstance(respuestas, dict):
                        return {"success": False, "error": "Respuesta sin `answers`"}
                    return {"success": True, "answers": respuestas,
                            "model": datos.get("model"), "usage": datos.get("usage", {}),
                            "ms": (time.perf_counter() - t0) * 1000}
                intento += 1
                # Solo los 429 y 529 reintentan: un 4xx no se arregla repitiendo la petición.
                if resp.status_code not in (429, 529) or intento >= intentos:
                    return {"success": False,
                            "error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
                try:
                    espera = float(resp.headers.get("retry-after") or 1.0)
                except ValueError:
                    espera = 1.0
            except Exception as e:
                # Red, plazo o conexión cortada: no se reintenta, porque repetir doblaría el plazo.
                # Se devuelve `success: False`, nunca una excepción.
                return {"success": False, "error": repr(e)[:200]}
            await asyncio.sleep(min(espera, 2.0))


# Único punto que pregunta a System One (jev). Cualquier fallo cae al camino de texto.
# `None` significa que decide el modelo de chat.

# Tope de opciones de un `choice`: 255 (`_TOPE_OPCIONES_CHOICE`).
# Con más opciones el servidor contesta HTTP 400 y la decisión se pierde tras el viaje.
_TOPE_OPCIONES_CHOICE = 255


# Tras `_FALLOS_PARA_APARTAR` fallos seguidos del servicio, System One se aparta
# `_SEGUNDOS_APARTADO` y deciden los modelos de chat sin pagar el plazo. Vive en memoria, por proceso.
_FALLOS_PARA_APARTAR = 3
_SEGUNDOS_APARTADO = 300.0
_reloj = time.monotonic
_so_salud = {"fallos": 0, "hasta": 0.0, "probando": False}


def _hay_clave_de_system_one() -> bool:
    try:
        from core.config import get_api_key_for_provider
        return bool(get_api_key_for_provider("typesafe"))
    except Exception:
        return False


def _system_one_apartado() -> bool:
    hasta = _so_salud["hasta"]
    if not hasta:
        return False
    if _reloj() < hasta:
        return True
    # Pasado el tiempo, la siguiente llamada es de prueba: si falla, se vuelve a apartar sin
    # esperar a otros `_FALLOS_PARA_APARTAR` plazos.
    _so_salud.update(hasta=0.0, probando=True)
    return False


def _anotar_system_one(ok: bool, error: str = "") -> None:
    """Cuenta el resultado de un viaje a TypeSafe para el apartado por fallos."""
    s = _so_salud
    if s["hasta"] and _reloj() < s["hasta"]:
        # Llamadas que salieron antes de apartarlo: no cuentan dos veces.
        return
    if ok:
        if s["probando"]:
            logger.warning("System One vuelve a contestar: decide otra vez él.")
        s.update(fallos=0, probando=False)
        return
    s["fallos"] += 1
    if not s["probando"] and s["fallos"] < _FALLOS_PARA_APARTAR:
        return
    minutos = round(_SEGUNDOS_APARTADO / 60)
    if s["probando"]:
        logger.warning(f"System One sigue sin contestar ({error[:120]}); se aparta otros {minutos} min "
                       f"y deciden los modelos de chat.")
    else:
        logger.warning(f"System One falló {s['fallos']} veces seguidas (la última: {error[:120]}); se aparta "
                       f"{minutos} min y mientras tanto deciden los modelos de chat.")
    s.update(fallos=0, probando=False, hasta=_reloj() + _SEGUNDOS_APARTADO)


def estado_system_one(role: str) -> dict:
    """Dice si System One decide hoy por `role` y, si no, por qué y qué modelo de chat decide.

    `{"system_one", "activo", "motivo", "respaldo", "vuelve_en_s"}`. `system_one` es si el rol tiene
    un System One en Ajustes; `activo`, si además hay clave y no está apartado por fallos. `motivo`
    es "", "sin_modelo", "sin_clave" o "apartado".
    """
    try:
        from core.config import get_model_for_role, es_system_one, modelo_de_texto_para_rol
        tiene = es_system_one(get_model_for_role(role))
        respaldo = modelo_de_texto_para_rol(role) if tiene else ""
    except Exception:
        tiene, respaldo = False, ""
    estado = {"system_one": tiene, "activo": False, "motivo": "", "respaldo": respaldo, "vuelve_en_s": 0}
    if not tiene:
        estado["motivo"] = "sin_modelo"
    elif not _hay_clave_de_system_one():
        estado["motivo"] = "sin_clave"
    elif _system_one_apartado():
        estado["motivo"] = "apartado"
        estado["vuelve_en_s"] = max(0, int(_so_salud["hasta"] - _reloj()))
    else:
        estado["activo"] = True
    return estado


def system_one_activo(role: str) -> bool:
    """Indica si System One decide hoy por `role`: modelo System One, clave y servicio no apartado."""
    try:
        from core.config import get_model_for_role, es_system_one
        if not es_system_one(get_model_for_role(role)):
            return False
    except Exception:
        return False
    return _hay_clave_de_system_one() and not _system_one_apartado()


def rol_decide_tipado(role: str) -> bool:
    """Indica si las decisiones de `role` las toma hoy un System One (`system_one_activo`).

    Se consulta en cada turno, así que un cambio en el panel surte efecto sin reiniciar.
    """
    return system_one_activo(role)


def _choice_utilizable(respuesta, criterios) -> bool:
    """Indica si una respuesta `choice` es ejecutable: la etiqueta está entre las ofrecidas, y
    `probabilities` (si viene) suma 1 ±0,02 y da el máximo a la elegida.

    El umbral de confianza lo decide cada sitio.
    """
    if not isinstance(respuesta, dict):
        return False
    elegido = respuesta.get("choice")
    if elegido is None:
        # Sin elección no hay nada que contrastar: los llamadores ya degradan solos
        # (`sin_referencia`, `GENERAL`, un modo vacío).
        return True
    if criterios and elegido not in criterios:
        return False
    reparto = respuesta.get("probabilities")
    numeros = []
    if reparto is not None:
        if not isinstance(reparto, dict) or elegido not in reparto:
            return False
        numeros += list(reparto.values())
    if respuesta.get("confidence") is not None:
        numeros.append(respuesta["confidence"])
    for n in numeros:
        # `0 <= n <= 1` descarta ya NaN e infinitos, que comparan siempre como False.
        # Un bool es un int en Python y no se admite como medida.
        if isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 <= n <= 1:
            return False
    if reparto:
        if abs(sum(reparto.values()) - 1) > 0.02:
            return False
        if reparto[elegido] < max(reparto.values()) - 1e-6:
            return False
    return True


async def decidir_tipado(role: str, state, questions: dict, timeout: float = 4.0):
    """Devuelve `answers` y `ms` de lo que System One decide para `role`; `None` si toca el camino
    de texto.

    `None` cubre cualquier fallo, y las excepciones no se capturan aquí.
    """
    if not rol_decide_tipado(role):
        return None
    for nombre, pregunta in (questions or {}).items():
        if (pregunta or {}).get("type") != "choice":
            continue
        opciones = len((pregunta or {}).get("criteria") or {})
        if opciones > _TOPE_OPCIONES_CHOICE:
            logger.warning(
                f"System One: la pregunta '{nombre}' ofrece {opciones} opciones y el "
                f"tope son {_TOPE_OPCIONES_CHOICE}; el servidor devolveria HTTP 400, "
                f"asi que se decide por el camino de texto.")
            return None

    res = await TypeSafeAPI(role=role).system_one(state, questions, timeout=timeout)
    if not res.get("success"):
        return None
    answers = res.get("answers") or {}
    for nombre, pregunta in (questions or {}).items():
        if (pregunta or {}).get("type") != "choice":
            continue
        if not _choice_utilizable(answers.get(nombre), (pregunta or {}).get("criteria") or {}):
            logger.warning(
                f"System One: la respuesta de '{nombre}' no se puede usar "
                f"({answers.get(nombre)!r}); se decide por el camino de texto.")
            return None
    return {"answers": answers, "ms": res.get("ms") or 0}


def _estadisticas_del_proceso(cliente) -> list:
    """Estadísticas (`TokenTracker.get_stats`) de los clientes del proceso, una entrada por
    contador.

    Se agrupa por contador: dos clientes que comparten `TokenTracker` no se cuentan dos veces.
    """
    bucle = getattr(getattr(getattr(cliente, "gui", None), "agent", None), "loop", None)
    clientes = [cliente]
    try:
        clientes += [c for _nombre, c in (bucle._clientes_por_agente() if bucle is not None else [])]
    except Exception:
        pass
    salida, vistos = [], set()
    for c in clientes:
        contador = getattr(c, "tracker", None)
        if contador is None or id(contador) in vistos:
            continue
        vistos.add(id(contador))
        try:
            salida.append(contador.get_stats())
        except Exception:
            continue
    return salida


class NvidiaAPI:
    """Cliente asíncrono usando la librería oficial de OpenAI."""

    # Roles con alguien esperando: plazo corto, porque el bucle atiende de uno en uno.
    # `os_agent` y `navigate`: plazo largo, encadenan herramientas.
    _ROLES_CON_ALGUIEN_ESPERANDO = frozenset({
        "conversational", "whatsapp_contacts", "memory_cortex", "fast_search",
        "search_cortex",
    })

    @property
    def client(self):
        """El `AsyncOpenAI`, construido la primera vez que se pide."""
        if self._cliente is None:
            if getattr(self, "provider", None) == "antigravity":
                try:
                    from modulos.antigravity_bridge.proxy_server import asegurar_proxy_activo
                    asegurar_proxy_activo()
                except Exception as e:
                    logger.warning(f"No se pudo verificar el proxy de Antigravity: {e}")
            # Plazo por intento: 120 s para `_ROLES_CON_ALGUIEN_ESPERANDO`, 360 s para el resto.
            # Los reintentos no cambian, solo el plazo de cada uno.
            _plazo = 120.0 if getattr(self, "role", None) in self._ROLES_CON_ALGUIEN_ESPERANDO else 360.0
            self._cliente = _AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=_plazo,
                # `max_retries=0`: los reintentos los hace `_chat_completion_raw`; sumarlos los
                # multiplicaría. Ese bucle distingue un 503 de una salida vacía.
                max_retries=0,
                **self._cabeceras_del_proxy(getattr(self, "provider", None), _plazo),
            )
        return self._cliente

    def _cabeceras_del_proxy(self, proveedor, plazo) -> dict:
        """Cabeceras para el proxy de Antigravity: plazo de espera y rol de la petición; solo van al
        proxy.

        Su tope de relevo debe seguir al plazo del rol: uno fijo cortaría las peticiones largas.
        """
        if proveedor != "antigravity":
            return {}
        return {"default_headers": {"X-Atlas-Plazo": str(int(plazo)),
                                    "X-Atlas-Rol": str(getattr(self, "role", None) or "")}}

    @client.setter
    def client(self, valor):
        self._cliente = valor

    async def cerrar(self) -> None:
        """Cierra las conexiones del cliente; debe llamarse desde su propio bucle de eventos.

        Si no, el recolector lo intenta con el bucle ya cerrado y falla con `RuntimeError('Event
        loop is closed')`.
        """
        cliente, self._cliente = self._cliente, None
        por_proveedor = getattr(self, "_clientes_por_proveedor", None) or {}
        self._clientes_por_proveedor = {}
        for c in [cliente] + list(por_proveedor.values()):
            if c is None:
                continue
            try:
                await c.close()
            except Exception as e:
                logger.debug(f"Al cerrar el cliente de la API: {e}")

    # Clientes de los componentes que hablan con el modelo en segundo plano: uno por (clase, rol,
    # bucle). Ver `compartido`.
    _compartidos: dict = {}

    @classmethod
    def compartido(cls, role: str, model: str = None) -> "NvidiaAPI":
        """Devuelve el cliente del rol en este bucle, uno por (clase, rol, bucle): httpx no sirve
        desde otro bucle.

        La clave va con `or ""`: sin clave no hereda la anterior. No usa el cubo por minuto.
        """
        from core.config import (get_api_key_for_provider, get_base_url_for_provider,
                                 get_model_for_role, get_provider_for_model)
        modelo = model or get_model_for_role(role)
        try:
            bucle = asyncio.get_running_loop()
        except RuntimeError:
            bucle = None
        if bucle is None:
            # Sin bucle al que atar las conexiones: el cliente es de usar y tirar.
            api = cls(role=role)
            if modelo and api.model != modelo:
                api.reconfigure(model=modelo)
            return api
        # Sobre una copia: otro hilo puede estar añadiendo el suyo.
        for vieja in [k for k in list(cls._compartidos) if k[2].is_closed()]:
            cls._compartidos.pop(vieja, None)
        # La clase va en la clave: una subclase nunca recibe el cliente de otra.
        # El modelo no: un cambio en Ajustes reconfigura el cliente existente.
        clave = (cls, role, bucle)
        api = cls._compartidos.get(clave)
        if api is None:
            api = cls(role=role)
            api._sin_cubo = True
            cls._compartidos[clave] = api
        proveedor = get_provider_for_model(modelo)
        api.reconfigure(model=modelo, api_key=get_api_key_for_provider(proveedor) or "",
                        base_url=get_base_url_for_provider(proveedor) or None)
        return api

    def __init__(self, role: str = None):
        """Cliente de un rol: "conversational", "os_agent" o "navigate". `None`, el modelo global.

        Cada rol usa su modelo y proveedor si define su variable (CONVERSATIONAL_MODEL,
        OS_AGENT_MODEL, NAVIGATE_MODEL).
        """
        from dotenv import load_dotenv
        load_dotenv(dotenv_path=env_path(), override=True)

        from core.config import (
            _json_cfg, get_nvidia_model,
            get_provider_for_model, get_api_key_for_provider, get_base_url_for_provider,
            get_model_for_role,
        )

        # Configuración que leyó el arranque (opencode.json); de ella salen el modelo y la clave.
        # No se vuelve a buscar en cada cliente que se construye.
        config = _json_cfg
        self.role = role
        self.model = get_model_for_role(role) if role else get_nvidia_model()
        # El modelo puede ser de otro proveedor (`ModelConfig.provider` en core/models.py): la
        # clave y la URL base se resuelven para ese proveedor.
        self.provider = get_provider_for_model(self.model)
        self.api_key = get_api_key_for_provider(self.provider)
        self.base_url = get_base_url_for_provider(self.provider)

        if config:
            self.provider_name = config.get("provider_name", "NVIDIA NIM")
            self.config_path = config.get("config_path")
        else:
            self.provider_name = "NVIDIA NIM"
            self.config_path = None
            
        if self.base_url and not self.base_url.endswith("/"):
            self.base_url += "/"
            
        self.tracker  = TokenTracker()
        self.max_conversational_prompt_tokens = 0
        self.cumulative_os_prompt_tokens = 0
        self.gui = None
        
        if not self.api_key:
            # Aviso de clave que falta; solo con logs técnicos, porque la GUI ya muestra su
            # ventana. Nombra el proveedor real del modelo, no NVIDIA.
            from core.registro import logs_tecnicos
            if logs_tecnicos():
                from core.models import PROVIDERS
                _nombre_proveedor = PROVIDERS.get(self.provider, {}).get("name", self.provider)
                _rol_txt = f" (rol: {self.role})" if getattr(self, "role", None) else ""
                logger.warning(
                    f"⚠️  No se encontró la API key de '{_nombre_proveedor}'{_rol_txt} en el .env "
                    "ni en el archivo de configuración."
                )
        
        # El cliente se crea en el primer uso, no al arrancar: importar `openai` retrasa el
        # arranque.
        self._cliente = None
        
        # Limitador de tasa local (token bucket).
        self.requests_per_minute = 10 # Ajustar según límites reales de NVIDIA NIM
        self.tokens = self.requests_per_minute
        self.last_refill = time.time()

    def _cliente_para(self, modelo: str):
        """Devuelve el cliente HTTP del proveedor del modelo indicado.

        El proveedor se deriva del modelo: cambiar solo el nombre llevaría la petición a un
        endpoint que no lo atiende.
        """
        from core.config import (get_api_key_for_provider, get_base_url_for_provider,
                                 get_provider_for_model)
        proveedor = get_provider_for_model(modelo)
        if not proveedor or proveedor == self.provider:
            return self.client
        cache = getattr(self, "_clientes_por_proveedor", None)
        if cache is None:
            cache = self._clientes_por_proveedor = {}
        if proveedor not in cache:
            key = get_api_key_for_provider(proveedor)
            url = get_base_url_for_provider(proveedor)
            if not key or not url:
                # Sin credenciales para el proveedor no se lanza una excepción aquí: se sigue por
                # el camino habitual y la API devuelve el error.
                return self.client
            if proveedor == "antigravity":
                try:
                    from modulos.antigravity_bridge.proxy_server import asegurar_proxy_activo
                    asegurar_proxy_activo()
                except Exception as e:
                    logger.warning(f"No se pudo verificar el proxy de Antigravity: {e}")
            # Mismo plazo por rol que en `client`. Si una persona espera la respuesta en
            # pantalla, sigue siendo así aunque la petición salga por el relevo.
            _plazo_p = 120.0 if getattr(self, "role", None) in self._ROLES_CON_ALGUIEN_ESPERANDO else 360.0
            cache[proveedor] = _AsyncOpenAI(
                api_key=key, base_url=url, max_retries=0, timeout=_plazo_p,
                **self._cabeceras_del_proxy(proveedor, _plazo_p))
            logger.info(f"Cliente adicional para {proveedor} (lo pidió el modelo '{modelo}').")
        return cache[proveedor]

    def reconfigure(self, model=None, api_key=None, base_url=None):
        """Reconfigura modelo, API key y URL base, recreando el cliente si hace falta.

        Una key o URL pasada explícitamente tiene prioridad sobre las derivadas del modelo nuevo.
        """
        from core.config import (get_api_key_for_provider, get_base_url_for_provider,
                                 get_provider_for_model)

        changed = False
        if model is not None and model != self.model:
            self.model = model
            proveedor_nuevo = get_provider_for_model(model)
            if proveedor_nuevo != self.provider:
                self.provider = proveedor_nuevo
                try:
                    from core.models import PROVIDERS
                    self.provider_name = PROVIDERS.get(proveedor_nuevo, {}).get(
                        "name", proveedor_nuevo)
                except Exception:
                    pass
                # Rellena solo lo que el llamador no pasó, y solo si el proveedor nuevo tiene
                # valor: una key vacía borraría la que funciona.
                if api_key is None:
                    api_key = get_api_key_for_provider(proveedor_nuevo) or None
                if base_url is None:
                    base_url = get_base_url_for_provider(proveedor_nuevo) or None
            changed = True
        if api_key is not None and api_key != self.api_key:
            self.api_key = api_key
            changed = True
        if base_url is not None:
            if not base_url.endswith("/"):
                base_url += "/"
            if base_url != self.base_url:
                self.base_url = base_url
                changed = True
                
        if changed:
            # Descarta el cliente actual; se construye de nuevo cuando alguien lo pida.
            self._cliente = None
            logger.info(f"Cliente API reconfigurado con modelo: {self.model}, base_url: {self.base_url}")

    def reset_conversational_context_peak(self, new_tokens: int = 0):
        """Reinicia la marca de pico al compactar el historial de verdad."""
        self.max_conversational_prompt_tokens = new_tokens
        if getattr(self, "gui", None):
            try:
                from core.config import get_nvidia_max_context
                max_ctx = get_nvidia_max_context(self.model, role=getattr(self, "role", None))
                self.gui.update_context_signal.emit(new_tokens, max_ctx)
            except Exception:
                pass

    async def _wait_for_token(self):
        """Implementa un limitador de tasa proactivo."""
        now = time.time()
        elapsed = now - self.last_refill
        self.tokens = min(self.requests_per_minute, self.tokens + elapsed * (self.requests_per_minute / 60.0))
        self.last_refill = now
        
        if self.tokens < 1:
            wait_time = (1 - self.tokens) * (60.0 / self.requests_per_minute)
            logger.info(f"⏳ Rate limiter: Esperando {wait_time:.2f}s para el próximo turno...")
            await asyncio.sleep(wait_time)
            self.tokens = 0
        else:
            self.tokens -= 1

    async def chat_completion(self, messages: list, model: str = None, temperature: float = 0.2, top_p: float = 1.0, max_tokens: int = None, repetition_penalty: float = 1.1, parse_json: bool = True, tools: list = None, tool_choice=None, streaming_callback=None, content_streaming_callback=None, tool_delta_callback=None, stream_restart_callback=None, disable_thinking: bool = False, bypass_tracker: bool = False, agent_source: str = None, reasoning_effort: str = None, voice_call: bool = False, mantener_cache: bool = False):
        """Llama al modelo.

        Con agent_source "os_agent", emitir update_os_context_signal(0, 0) al terminar; None no
        toca la GUI. `mantener_cache` solo en la petición principal: una lateral pisa la caché.
        """
        # Clave de caché a mantener: la que pasa quien llama o, con True, el rol.
        # Mientras la petición está en curso, el vigía de caché no renueva esa clave.
        clave_cache = None
        if mantener_cache:
            clave_cache = (mantener_cache if isinstance(mantener_cache, str)
                           else (agent_source or getattr(self, "role", None)))
        if clave_cache:
            # Si esto fallara, la llamada sigue como siempre: sin renovación.
            try:
                from core import cache_del_prompt
                cache_del_prompt.empieza(clave_cache)
            except Exception:
                clave_cache = None
        try:
            res = await self._chat_completion_raw(
                messages=messages, model=model, temperature=temperature, top_p=top_p,
                max_tokens=max_tokens, repetition_penalty=repetition_penalty,
                parse_json=parse_json, tools=tools, tool_choice=tool_choice,
                streaming_callback=streaming_callback, content_streaming_callback=content_streaming_callback,
                tool_delta_callback=tool_delta_callback,
                stream_restart_callback=stream_restart_callback,
                disable_thinking=disable_thinking,
                reasoning_effort=reasoning_effort,
                bypass_tracker=bypass_tracker,
                agent_source=agent_source,
                voice_call=voice_call,
                mantener_cache=clave_cache,
            )
        finally:
            if clave_cache:
                cache_del_prompt.termina(clave_cache)
        try:
            from utils.logger import DebugLogger
            DebugLogger.save_response(res)
        except Exception:
            pass
        # Con logs técnicos, una línea por llamada: tokens de entrada, caché y salida.
        # Una caída de caché se ve ahí, sin abrir `logs/debug_turnos.txt`.
        try:
            from core.registro import logs_tecnicos
            if logs_tecnicos():
                from utils.logger import linea_de_tokens
                tokens = linea_de_tokens(res.get("usage"))
                if tokens:
                    print(f"[Tokens] {agent_source or getattr(self, 'role', None) or 'sin rol'} · {tokens}")
        except Exception:
            pass

        if res.get("success") and getattr(self, "gui", None) and not bypass_tracker:
            try:
                target_model = model if model else self.model
                from core.config import get_nvidia_max_context
                # El círculo de contexto se llena contra el techo que el usuario fija para este
                # agente en Ajustes, no contra la ventana completa del modelo.
                max_context = get_nvidia_max_context(target_model, role=agent_source or getattr(self, "role", None))

                usage = res.get("usage") or {}
                # prompt_tokens del turno actual (para el círculo OS y logs internos)
                prompt_tokens = usage.get("prompt_tokens", 0)

                if agent_source == "conversational":
                    if prompt_tokens > self.max_conversational_prompt_tokens:
                        self.max_conversational_prompt_tokens = prompt_tokens
                    self.gui.update_context_signal.emit(prompt_tokens, max_context)

                elif agent_source == "os_agent":
                    # Círculo del OS: solo el prompt del turno actual. El historial ya va dentro en
                    # cada llamada; sumar turnos pasaría del 100 %.
                    if hasattr(self.gui, "update_os_context_signal"):
                        self.gui.update_os_context_signal.emit(prompt_tokens, max_context)

                elif agent_source in ("navigate", "desktop"):
                    # Círculo de navegación: prompt del turno actual, sin suma acumulada.
                    if hasattr(self.gui, "update_navigate_context_signal"):
                        self.gui.update_navigate_context_signal.emit(prompt_tokens, max_context)

                # Estadísticas de sesión (archivos, comandos, búsquedas) de todos los agentes del
                # proceso; ver `resumen_del_dia`.
                files, commands, searches = self.resumen_del_dia()
                self.gui.update_day_summary_signal.emit(files, commands, searches)

                # Contador de la cabecera, con la misma lista que `resumen_del_dia`. Va aquí porque
                # todas las llamadas pasan por este punto.
                try:
                    from core.thinking_view import update_session_counters
                    update_session_counters(self.gui, 0, self.tokens_del_dia())
                except Exception:
                    pass

                if agent_source == "conversational":
                    self.gui.update_active_memory_widget()
            except Exception as e_gui_upd:
                logger.debug(f"Error updating context UI: {e_gui_upd}")

        return res

    def resumen_del_dia(self) -> tuple:
        """Devuelve (archivos, comandos, búsquedas) del día, sumando los agentes del proceso.

        Clientes de `ConversationalLoop._clientes_por_agente`, sin repetir. Los
        `documents_written` cuentan como archivos.
        """
        archivos = comandos = busquedas = 0
        for st in _estadisticas_del_proceso(self):
            archivos += int(st.get("files_written", 0) or 0) + int(st.get("documents_written", 0) or 0)
            comandos += int(st.get("commands_run", 0) or 0)
            busquedas += int(st.get("web_searches", 0) or 0)
        return archivos, comandos, busquedas

    def tokens_del_dia(self) -> int:
        """Tokens de la cabecera del chat: la suma de los clientes del proceso, igual que
        `resumen_del_dia` y `ConversationalLoop._print_metrics`.
        """
        return sum(int(st.get("total_tokens", 0) or 0) for st in _estadisticas_del_proceso(self))

    def _armar_peticion(self, target_model: str, messages: list, *, temperature, top_p, max_tokens,
                        repetition_penalty, parse_json, tools, tool_choice, disable_thinking,
                        reasoning_effort, rol_efectivo, con_stream) -> tuple:
        """Arma la petición para el modelo indicado.

        Devuelve (kwargs, pensamiento_apagado, techo_de_salida, proveedor). Cada relevo la vuelve
        a armar: los parámetros de un proveedor no valen para otro.
        """
        cfg = get_model_config(target_model)

        processed_messages = sanear_surrogates(messages)
        if not cfg.supports_system:
            processed_messages = merge_system_messages(processed_messages)

        # Límite de contexto de ENTRADA (para pruning del historial)
        max_context = get_nvidia_max_context(target_model, role=getattr(self, "role", None))

        # Límite de generación de SALIDA
        from core.models import max_output_tokens
        model_max_output = max_output_tokens(cfg)

        # Estimar tokens del prompt antes de definir el output máximo
        estimated_prompt_pre = estimate_tokens(processed_messages)

        # Espacio libre de la ventana, con buffer de 150.
        remaining_context_space = max(512, max_context - estimated_prompt_pre - 150)

        # hard_limit es el menor entre la salida máxima del modelo y el espacio
        # libre en la ventana, para no desbordar el contexto.
        hard_limit = min(model_max_output, remaining_context_space)

        if max_tokens is not None:
            # El caller pidió un límite explícito — respetar como techo adicional
            adjusted_max_tokens = min(max_tokens, hard_limit)
        else:
            adjusted_max_tokens = hard_limit

        # El historial no se recorta aquí: la única poda es la del compactador.
        if estimated_prompt_pre + adjusted_max_tokens + 150 > max_context:
            adjusted_max_tokens = max(512, max_context - estimated_prompt_pre - 150)

        # `repetition_penalty`, `chat_template_kwargs` y `reasoning_budget` son extras de vLLM:
        # otros proveedores los rechazan.
        from core.config import get_provider_for_model as _proveedor_de
        _proveedor_modelo = _proveedor_de(target_model)
        admite_extras_vllm = _proveedor_modelo == "nvidia"
        from core.cache_del_prompt import mensajes_para as _mensajes_para

        kwargs = {
            "model": target_model,
            # Los recortes del historial solo se envían a quien cachea por turnos
            # (core/cache_del_prompt.py); a los demás les llega el mensaje original.
            "messages": _mensajes_para(_proveedor_modelo, target_model, processed_messages),
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": adjusted_max_tokens,
        }
        if admite_extras_vllm:
            kwargs["extra_body"] = {"repetition_penalty": repetition_penalty}

        # Un esfuerzo pedido en la llamada prevalece sobre el del rol. "none" es un
        # valor válido distinto de no pedir nada, por eso se compara explícitamente.
        _pedido = str(reasoning_effort or "").strip().lower()
        if _pedido in ("high", "medium", "low", "none"):
            effort = _pedido
        else:
            effort = get_reasoning_effort_for_model(target_model, disable_thinking, role=rol_efectivo)
        if effort is not None and not admite_extras_vllm and _proveedor_modelo != "antigravity":
            # Fuera de NIM y Antigravity, si effort es "none" se conserva para apagar razonamiento;
            # si no, el razonamiento lo gobierna el propio proveedor.
            if effort != "none":
                effort = None

        # `disable_thinking` solo cuenta si no queda un esfuerzo activo. Con razonamiento largo,
        # `json_object` da salidas vacías.
        is_thinking_suppressed = (effort == "none" or (disable_thinking and effort is None))

        if effort is not None:
            if cfg.family == "qwen":
                enable_thinking = (effort != "none")
                if "extra_body" not in kwargs:
                    kwargs["extra_body"] = {}
                kwargs["extra_body"]["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
            elif cfg.family == "kimi":
                thinking_val = (effort != "none")
                if "extra_body" not in kwargs:
                    kwargs["extra_body"] = {}
                kwargs["extra_body"]["chat_template_kwargs"] = {"thinking": thinking_val}
            elif cfg.family == "nemotron" and cfg.has_reasoning:
                enable_thinking = (effort != "none")
                if "extra_body" not in kwargs:
                    kwargs["extra_body"] = {}
                kwargs["extra_body"]["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
                if enable_thinking:
                    kwargs["extra_body"]["reasoning_budget"] = adjusted_max_tokens
            elif _proveedor_modelo == "antigravity":
                kwargs["reasoning_effort"] = effort
            elif cfg.family == "deepseek":
                if effort == "none":
                    if "extra_body" not in kwargs:
                        kwargs["extra_body"] = {}
                    kwargs["extra_body"]["chat_template_kwargs"] = {"enable_thinking": False}
                elif effort in ("low", "medium", "high"):
                    kwargs["reasoning_effort"] = effort
            else:
                # vLLM (Nvidia NIM, Ollama, etc.) solo acepta 'low', 'medium' o 'high'. Con 'none'
                # o un valor no válido se omite, o da error 400.
                if effort in ("low", "medium", "high"):
                    kwargs["reasoning_effort"] = effort
                else:
                    kwargs.pop("reasoning_effort", None)

        if is_thinking_suppressed:
            has_active_thinking = False
        else:
            has_active_thinking = (
                (effort is not None and effort != "none")
                or getattr(cfg, "has_reasoning", False)
                or cfg.family in ("deepseek", "qwen")
                or _proveedor_modelo == "deepseek"
            )
        force_json = parse_json and not tools

        if force_json:
            if not cfg.supports_json_object or has_active_thinking or cfg.family in ("deepseek", "qwen") or _proveedor_modelo == "deepseek":
                # Sin json_object si el modelo no lo admite, si razona o es DeepSeek/Qwen: su
                # prompt ya estructura el JSON y en streaming da salidas vacías.
                pass
            else:
                kwargs["response_format"] = {"type": "json_object"}
        if tools:
            kwargs["tools"] = tools
            if tool_choice:
                # Con razonamiento activo (DeepSeek, Qwen con thinking), tool_choice como dict no
                # se admite: usar "auto" o "none".
                if isinstance(tool_choice, dict) and (has_active_thinking or cfg.family in ("deepseek", "qwen") or _proveedor_modelo == "deepseek" or getattr(cfg, "has_reasoning", False)):
                    kwargs["tool_choice"] = "auto"
                else:
                    kwargs["tool_choice"] = tool_choice

        if con_stream:
            kwargs["stream"] = True
            kwargs["stream_options"] = {"include_usage": True}

        return kwargs, is_thinking_suppressed, adjusted_max_tokens, _proveedor_modelo

    async def _chat_completion_raw(self, messages: list, model: str = None, temperature: float = 0.2, top_p: float = 1.0, max_tokens: int = None, repetition_penalty: float = 1.1, parse_json: bool = True, tools: list = None, tool_choice=None, streaming_callback=None, content_streaming_callback=None, tool_delta_callback=None, stream_restart_callback=None, disable_thinking: bool = False, bypass_tracker: bool = False, agent_source: str = None, reasoning_effort: str = None, voice_call: bool = False, mantener_cache: bool = False):
        start_time = time.time()
        target_model = model if model else self.model

        # El agente que hace la llamada lo indica `agent_source`; si falta, se usa
        # `self.role`. Contexto y razonamiento salen de ese mismo rol.
        rol_efectivo = agent_source or getattr(self, "role", None)

        # Guardar debug de turnos (DebugLogger maneja internamente si está habilitado)
        DebugLogger.save_turn(target_model, messages, tools)

        # Limitador proactivo; las llamadas de voz lo saltan.
        # Un cliente nuevo arranca con el cubo lleno: los compartidos deben ser uno.
        if not voice_call and not getattr(self, "_sin_cubo", False):
            await self._wait_for_token()

        try:
            # La petición se arma en `_armar_peticion`, con el perfil del modelo que de
            # verdad la recibe. Los relevos vuelven a llamar a esto para el suplente.
            def _peticion_para(modelo):
                return self._armar_peticion(
                    modelo, messages, temperature=temperature, top_p=top_p, max_tokens=max_tokens,
                    repetition_penalty=repetition_penalty, parse_json=parse_json, tools=tools,
                    tool_choice=tool_choice, disable_thinking=disable_thinking,
                    reasoning_effort=reasoning_effort, rol_efectivo=rol_efectivo,
                    con_stream=bool(streaming_callback or content_streaming_callback or tool_delta_callback))

            kwargs, is_thinking_suppressed, adjusted_max_tokens, _proveedor_modelo = _peticion_para(target_model)

            max_retries = 8
            # En modo streaming, errores de chunk son más frecuentes y transitorios;
            # se usan menos reintentos con delay más corto para no congelar el sistema.
            stream_index_max_retries = 3
            base_delay = 3.0
            response = None

            # Acumuladores del stream, aunque no llegue contenido. `in_think` debe existir siempre:
            # si no, un UnboundLocalError silenciado vacía la respuesta.
            full_reasoning = ""
            full_content = ""
            # Llamadas a herramientas del stream, por índice. Permite varias en un mismo turno.
            llamadas_stream = {}
            # finish_reason llega en el último chunk del stream. Se guarda para saber por
            # qué paró el modelo: `length` indica respuesta cortada.
            finish_reason_stream = None
            usage_dict = None
            in_think = False
            _stream_index_attempt = 0

            async def _reiniciar_acumuladores_de_stream():
                """Reinicia el stream desde cero y avisa a quien pinta la respuesta.

                El extractor de "response" no se reinicia solo: sin el aviso, el reintento pinta
                sobre el anterior.
                """
                nonlocal full_reasoning, full_content, finish_reason_stream, in_think
                full_reasoning = ""
                full_content = ""
                llamadas_stream.clear()
                finish_reason_stream = None
                in_think = False
                if stream_restart_callback:
                    try:
                        await stream_restart_callback()
                    except Exception:
                        pass

            # Un fallo del callback no corta el stream: su primer error se registra una vez por
            # petición.
            _callbacks_rotos = set()

            async def _pasar_al_callback(callback, texto, cual):
                try:
                    await callback(texto)
                except Exception as e:
                    if cual not in _callbacks_rotos:
                        _callbacks_rotos.add(cual)
                        logger.warning(f"El callback de {cual} del stream falló (se dice una vez por "
                                       f"petición): {type(e).__name__}: {e}")

            async def _al_razonamiento(texto):
                nonlocal full_reasoning
                if is_thinking_suppressed:
                    return
                full_reasoning += texto
                if streaming_callback:
                    await _pasar_al_callback(streaming_callback, texto, "razonamiento")

            async def _al_contenido(texto):
                nonlocal full_content
                full_content += texto
                if content_streaming_callback:
                    await _pasar_al_callback(content_streaming_callback, texto, "contenido")

            # Las generaciones vacías tienen su propio límite de reintentos: ver la rama
            # `is_empty_output`.
            _vacias = 0
            _vacias_streaming = 0
            last_exception = None

            # Si el proveedor avisó de saturación hace poco, el turno empieza por el relevo, sin
            # volver a preguntarle.
            from core import relevo_de_modelo as _relevo
            _ya_releve = False
            _empezar_por = None
            if getattr(self, "provider", "") != "antigravity" and _proveedor_modelo != "antigravity":
                _empezar_por = _relevo.por_donde_empezar(target_model)
            if _empezar_por:
                _ya_releve = True
                target_model, _prov = _empezar_por
                kwargs, is_thinking_suppressed, adjusted_max_tokens, _proveedor_modelo = _peticion_para(target_model)
                # Aviso a nivel info: la saturación ya se avisó cuando ocurrió, y repetirla en
                # cada llamada la convierte en ruido.
                logger.info(f"El de siempre sigue saturado; voy directo a "
                            f"'{target_model}' ({_prov}).")

            # La firma de la caché sale de la petición enviada: si un remedio cambia modelo o
            # esfuerzo, la respuesta correcta no renueva la caché.
            _firma_de_cache = (kwargs.get("model"), kwargs.get("reasoning_effort"), "response_format" in kwargs)

            for attempt in range(max_retries):
                # Modelo que respondió, según el proxy de Antigravity (`atlas_modelo_real`,
                # `atlas_relevo`, `atlas_huella_cache`). Con él se renueva la caché.
                _de_quien = {}
                try:
                    response = await self._cliente_para(target_model).chat.completions.create(**kwargs)
                    
                    if streaming_callback or content_streaming_callback or tool_delta_callback:
                        # Errores del stream (IndexError, SDK, httpx) se contienen aquí, sin llegar
                        # al reintento. Si falla a mitad, se usa lo acumulado hasta ese punto.
                        try:
                            _stream_iter = response.__aiter__()
                            _bad_chunks = 0
                            _MAX_BAD_CHUNKS = 15  # límite de seguridad anti-loop infinito
                            while True:
                                try:
                                    chunk = await asyncio.wait_for(
                                        _stream_iter.__anext__(), timeout=_SILENCIO_MAX_STREAM
                                    )
                                except StopAsyncIteration:
                                    break
                                except asyncio.TimeoutError:
                                    # Sin bytes nuevos durante _SILENCIO_MAX_STREAM segundos, el
                                    # stream se da por muerto y se usa lo acumulado; no se espera
                                    # al timeout del cliente.
                                    logger.warning(
                                        f"Stream sin datos nuevos durante {_SILENCIO_MAX_STREAM:.0f}s -- "
                                        f"se da por muerto. Acumulado hasta ahora: razonamiento="
                                        f"{len(full_reasoning)} chars, contenido={len(full_content)} chars."
                                    )
                                    break
                                except Exception as _chunk_err:
                                    _bad_chunks += 1
                                    logger.debug(f"Stream chunk error ({_bad_chunks}): {_chunk_err}")
                                    if _bad_chunks >= _MAX_BAD_CHUNKS:
                                        logger.warning(f"Stream abortado tras {_bad_chunks} chunks inválidos consecutivos. Usando datos parciales.")
                                        break
                                    continue

                                _bad_chunks = 0
                                try:
                                    if getattr(chunk, "usage", None):
                                        usage_dict = _uso_como_dict(chunk.usage)
                                    if getattr(chunk, "atlas_modelo_real", None):
                                        _de_quien = _quien_contesto(chunk)
                                    
                                    choices = getattr(chunk, "choices", None)
                                    if not choices or len(choices) == 0:
                                        continue
                                    _fr = getattr(choices[0], "finish_reason", None)
                                    if _fr:
                                        finish_reason_stream = _fr
                                    delta = choices[0].delta
                                    
                                    r_chunk = getattr(delta, "reasoning_content", "") or getattr(delta, "reasoning", "") or getattr(delta, "thought", "")
                                    if not r_chunk and hasattr(delta, "model_extra") and delta.model_extra:
                                        r_chunk = (
                                            delta.model_extra.get("reasoning_content", "")
                                            or delta.model_extra.get("reasoning", "")
                                            or delta.model_extra.get("thought", "")
                                            or delta.model_extra.get("thinking", "")
                                        )
                                        
                                    if r_chunk:
                                        await _al_razonamiento(r_chunk)

                                    if delta.content:
                                        content_chunk = delta.content
                                        if "<think>" in content_chunk:
                                            in_think = True
                                            parts = content_chunk.split("<think>", 1)
                                            if parts[0]:
                                                await _al_contenido(parts[0])
                                            if parts[1]:
                                                if "</think>" in parts[1]:
                                                    in_think = False
                                                    subparts = parts[1].split("</think>", 1)
                                                    await _al_razonamiento(subparts[0])
                                                    if subparts[1]:
                                                        await _al_contenido(subparts[1])
                                                else:
                                                    await _al_razonamiento(parts[1])
                                        elif "</think>" in content_chunk:
                                            in_think = False
                                            parts = content_chunk.split("</think>", 1)
                                            if parts[0]:
                                                await _al_razonamiento(parts[0])
                                            if parts[1]:
                                                await _al_contenido(parts[1])
                                        elif in_think:
                                            await _al_razonamiento(content_chunk)
                                        else:
                                            await _al_contenido(content_chunk)
                                        
                                    # `delta.tool_calls` puede ser [] en NIM/vLLM: usar len(), no
                                    # truthiness. Llegan intercaladas: agrupar por `index`, no leer
                                    # solo tool_calls[0].
                                    if delta.tool_calls:
                                        for tc in delta.tool_calls:
                                            indice = getattr(tc, "index", None)
                                            if indice is None:
                                                indice = 0
                                            acum = llamadas_stream.setdefault(
                                                indice, {"id": None, "name": None, "args": ""}
                                            )
                                            if getattr(tc, "id", None):
                                                acum["id"] = tc.id
                                            if tc.function:
                                                if tc.function.name:
                                                    acum["name"] = tc.function.name
                                                if tc.function.arguments:
                                                    acum["args"] += tc.function.arguments
                                                    if tool_delta_callback:
                                                        try:
                                                            await tool_delta_callback(indice, acum["name"], tc.function.arguments)
                                                        except Exception:
                                                            pass

                                except Exception as _body_err:
                                    logger.debug(f"Error en body de chunk: {_body_err}")
                                    continue

                        except Exception as _stream_err:
                            # No re-lanzar: se usan los datos parciales ya acumulados.
                            logger.warning(f"Stream terminado con error (datos parciales usados): {_stream_err}")

                        if usage_dict and not bypass_tracker:
                            self.tracker.add(usage_dict)
                    else:
                        if not getattr(response, "choices", None) or len(response.choices) == 0:
                            err_info = getattr(response, "error", None)
                            if err_info:
                                raise ValueError(f"NVIDIA API Error response (500/EngineCore): {err_info}")
                            else:
                                raise ValueError("La API de NVIDIA devolvió una respuesta vacía o sin elecciones (choices)")

                    # Sin texto ni herramientas es una generación fallida, aunque llegue con HTTP
                    # 200. Se eleva como is_empty_output, que reintenta sin response_format.
                    if _generacion_vacia(
                        response=response,
                        es_stream=bool(streaming_callback or content_streaming_callback or tool_delta_callback),
                        contenido_stream=full_content,
                        herramienta_stream=next(
                            (l["name"] for l in llamadas_stream.values() if l["name"]), None
                        ),
                        args_stream="".join(l["args"] for l in llamadas_stream.values()),
                    ):
                        # Por finish_reason: "length" es corte por presupuesto; "stop", modelo que
                        # terminó sin producir nada; "tool_calls" vacío, llamada perdida.
                        logger.debug(
                            "Generación vacía — %s", _diagnostico_de_vacio(
                                response,
                                bool(streaming_callback or content_streaming_callback or tool_delta_callback),
                                full_reasoning,
                                adjusted_max_tokens,
                            )
                        )
                        if full_reasoning:
                            logger.debug(
                                "Razonamiento que alcanzó a salir antes de quedarse vacío: %s",
                                full_reasoning[:500] + ("..." if len(full_reasoning) > 500 else "")
                            )
                        _args_stream_vistos = "".join(l["args"] for l in llamadas_stream.values())
                        if _args_stream_vistos:
                            logger.debug(
                                "Fragmento de llamada a herramienta que alcanzó a llegar: %s",
                                _args_stream_vistos[:500] + ("..." if len(_args_stream_vistos) > 500 else "")
                            )
                        raise ValueError(
                            "El modelo no devolvió nada: la respuesta no trae output text or tool calls."
                        )

                    # Anota la petición tal como salió, para renovar la caché. Va en su propio try:
                    # un fallo no reintenta. Tras relevo o remedio no se anota.
                    if (mantener_cache and not _ya_releve and _firma_de_cache ==
                            (kwargs.get("model"), kwargs.get("reasoning_effort"), "response_format" in kwargs)):
                        try:
                            from core import cache_del_prompt
                            cache_del_prompt.anotar(rol_efectivo, _proveedor_modelo, target_model, kwargs,
                                                    usage_dict or getattr(response, "usage", None),
                                                    clave=mantener_cache if isinstance(mantener_cache, str) else None,
                                                    **(_de_quien or _quien_contesto(response)))
                        except Exception as _e_cache:
                            logger.debug(f"[Caché] no se pudo anotar la petición: {_e_cache}")
                    break
                except Exception as e:
                    last_exception = e
                    error_str = str(e).lower()
                    # Sin cuenta de Google viva, repetir no lo arregla: se sale a la primera.
                    if _sin_cuenta_viva(e):
                        raise e
                    # El proxy ya probó toda su cadena de modelos y cuentas: repetirla no la
                    # arregla. Tampoco se reintenta lo que el servidor marca `retryable: false`.
                    if _cadena_agotada(e):
                        _que = ("probó su cadena de relevo entera sin respuesta"
                                if _TIPO_CADENA_AGOTADA in str(getattr(e, "type", "") or e)
                                else "dice que repetir la petición no la arregla")
                        logger.warning(f"El proxy de Antigravity {_que} (rol: {getattr(self, 'role', '?')}): "
                                       f"no se reintenta.")
                        raise e

                    # Rechazo por max_tokens alto. Los 504 y timeouts van al reintento con espera:
                    # esta rama hace continue y reintentaría sin pausa.
                    is_token_limit_error = any(pat in error_str for pat in [
                        "max_tokens", "max-tokens", "completion_tokens",
                        "only up to", "maximum allowed", "too large",
                    ]) or ("4096" in error_str and "supported" in error_str)
                    if is_token_limit_error:
                        current_max = kwargs.get("max_tokens")
                        nuevo_techo = next((t for t in (4096, 2048, 1024) if current_max and current_max > t), None)
                        if nuevo_techo:
                            logger.info(f"El backend rechazó max_tokens={current_max}. Reduciendo a {nuevo_techo} y reintentando...")
                            kwargs["max_tokens"] = nuevo_techo
                            continue

                    if "repetition_penalty" in error_str and "extra_body" in kwargs and "repetition_penalty" in kwargs["extra_body"]:
                        logger.info("El modelo no admite 'repetition_penalty'. Reintentando sin este parámetro...")
                        del kwargs["extra_body"]["repetition_penalty"]
                        if not kwargs["extra_body"]:
                            kwargs.pop("extra_body", None)
                        continue

                    if ("json_object" in error_str or "requires a json schema" in error_str or "guided_json" in error_str) and "response_format" in kwargs:
                        logger.info("El modelo no admite response_format=json_object sin esquema. Reintentando sin response_format...")
                        kwargs.pop("response_format", None)
                        continue

                    # Si el error es "Thinking mode does not support this tool_choice", se pasa a
                    # "auto".
                    if "tool_choice" in error_str:
                        if "tool_choice" in kwargs:
                            if isinstance(kwargs["tool_choice"], dict):
                                logger.info("El modelo en modo razonamiento no admite tool_choice con función específica. Reintentando con tool_choice='auto'...")
                                kwargs["tool_choice"] = "auto"
                                continue
                            elif kwargs["tool_choice"] == "auto":
                                logger.info("El modelo no admite tool_choice='auto'. Reintentando sin tool_choice...")
                                kwargs.pop("tool_choice", None)
                                continue
                            else:
                                logger.info(f"El modelo rechazó tool_choice ({kwargs['tool_choice']}). Reintentando sin este parámetro...")
                                kwargs.pop("tool_choice", None)
                                continue
                        if "thinking" in error_str and "extra_body" in kwargs and "chat_template_kwargs" in kwargs.get("extra_body", {}):
                            logger.info("El modelo no admite herramientas con thinking mode activo. Reintentando sin thinking...")
                            kwargs["extra_body"].pop("chat_template_kwargs", None)
                            if not kwargs["extra_body"]:
                                kwargs.pop("extra_body", None)
                            continue

                    if "system role not supported" in error_str or "system role" in error_str:
                        logger.info("El modelo no admite el rol 'system'. Fusionando mensajes de sistema en el primer mensaje de usuario...")
                        kwargs["messages"] = merge_system_messages(kwargs["messages"])
                        continue

                    if "surrogates not allowed" in error_str or "codec can't encode" in error_str:
                        logger.warning("Detectado surrogate huérfano en payload de la API. Saneando mensajes y reintentando...")
                        kwargs["messages"] = sanear_surrogates(kwargs.get("messages", []))
                        continue

                    is_context_limit = any(pat in error_str for pat in ["prompt is", "too long", "context length", "context window", "maximum context", "4096 is supported", "token limit"])
                    if is_context_limit and not any(pat in error_str for pat in ["timeout", "timed out", "gateway"]):
                        # Reducir el contexto es de quien llama; repetir no lo arregla. Un «took
                        # too long» no entra aquí: sigue al reintento con espera.
                        logger.warning("El proveedor rechazó la petición por tamaño de contexto; no se reintenta igual.")
                        raise e

                    # Errores de salida vacía del modelo (Mistral + json_object + reasoning_effort=high)
                    is_empty_output = "model output must contain" in error_str or "output text or tool calls" in error_str
                    
                    is_stream_index_error = streaming_callback and ("list index out of range" in error_str or "index out of range" in error_str)
                    
                    # APITimeoutError dice «Request timed out.», sin la palabra «timeout»: por eso
                    # se busca también «timed out», o no habría reintentos.
                    is_retryable = any(err in error_str for err in ["429", "500", "502", "503", "504", "timeout", "timed out", "connection", "rate limit", "enginecore", "respuesta vacía", "sin elecciones", "choices", "gateway"])

                    # Un 503 cambia una vez a otro proveedor (core/relevo_de_modelo.py).
                    # Navegación, conversación y escritorio no cambian de modelo.
                    _espera_al_mismo_modelo = (
                        rol_efectivo in ("navigate", "conversational", "desktop")
                        or getattr(self, "provider", "") == "antigravity"
                        or _proveedor_modelo == "antigravity"
                    )
                    if (not _espera_al_mismo_modelo) and (not _ya_releve) and _relevo.es_saturacion(error_str):
                        _primera_vez = _relevo.apuntar_tocado(
                            getattr(self, "provider", "") or "")
                        suplente = _relevo.suplente_para(target_model)
                        if suplente:
                            _ya_releve = True
                            otro_modelo, otro_proveedor = suplente
                            # Se avisa una vez por proveedor y no una vez por llamada: dentro de un
                            # turno pueden pasar varias llamadas por un mismo proveedor saturado.
                            if _primera_vez:
                                logger.warning(
                                    f"'{target_model}' no da abasto ({error_str[:80]}). "
                                    f"Sigo con '{otro_modelo}' ({otro_proveedor})."
                                )
                                print(f"  [modelo] '{target_model}' saturado; sigo con "
                                      f"'{otro_modelo}' ({otro_proveedor}) un rato.",
                                      flush=True)
                            else:
                                logger.info(
                                    f"'{target_model}' sigue saturado; con "
                                    f"'{otro_modelo}' ({otro_proveedor}).")
                            target_model = otro_modelo
                            kwargs, is_thinking_suppressed, adjusted_max_tokens, _proveedor_modelo = _peticion_para(otro_modelo)
                            # El transporte lo resuelve _cliente_para, que da a cada modelo el
                            # cliente de su proveedor. Aquí no hay que tocar url ni clave.
                            await _reiniciar_acumuladores_de_stream()
                            continue

                    if is_stream_index_error and _stream_index_attempt < stream_index_max_retries:
                        _stream_index_attempt += 1
                        # Espera de 0,5 s: los errores de índice del stream son transitorios, y
                        # esperar más bloquearía la interfaz.
                        logger.warning(f"Error de índice en stream de la API ({e}). Reintentando en 0.5s (Intento {_stream_index_attempt}/{stream_index_max_retries})...")
                        await _reiniciar_acumuladores_de_stream()
                        await asyncio.sleep(0.5)
                        continue
                    elif is_stream_index_error:
                        logger.warning(
                            f"Stream agotó reintentos por error de índice ({e}). "
                            f"Cambiando automáticamente a modo sin streaming para esta llamada..."
                        )
                        await _reiniciar_acumuladores_de_stream()
                        kwargs.pop("stream", None)
                        kwargs.pop("stream_options", None)
                        streaming_callback = None  # Desactivar para el resto del ciclo
                        tool_delta_callback = None
                        continue
                    elif (is_retryable or is_empty_output) and attempt < max_retries - 1:
                        # Salida vacía: se quita el JSON forzado y se baja el razonamiento. Como
                        # cambia la petición, el reintento es inmediato.
                        remediado = False
                        if is_empty_output:
                            # Con finish_reason='length' y sin texto, el modelo se quedó sin tokens
                            # pensando: se sube el techo, y se baja si el backend lo rechaza.
                            _corto = (getattr(getattr(response, "choices", [None])[0],
                                              "finish_reason", None) == "length"
                                      if getattr(response, "choices", None) else False)
                            _techo = kwargs.get("max_tokens")
                            if _corto and _techo and _techo < 4096:
                                nuevo = min(4096, max(512, _techo * 4))
                                logger.warning(
                                    f"Se quedó sin presupuesto razonando (max_tokens={_techo}, "
                                    f"finish_reason='length'). Reintentando con {nuevo}.")
                                kwargs["max_tokens"] = nuevo
                                remediado = True

                            if kwargs.pop("response_format", None) is not None:
                                logger.warning("Salida vacía con json_object; se reintenta sin response_format.")
                                remediado = True
                            # Bajar a «low» solo afecta a quien razonaba de más; una llamada que
                            # pidió «none» no se pone a pensar por reintentar.
                            if "reasoning_effort" in kwargs.get("extra_body", {}):
                                if kwargs["extra_body"]["reasoning_effort"] not in ("low", "none"):
                                    kwargs["extra_body"]["reasoning_effort"] = "low"
                                    remediado = True
                            elif kwargs.get("reasoning_effort") not in (None, "low", "none"):
                                kwargs["reasoning_effort"] = "low"
                                remediado = True
                            # El reintento sigue con streaming si la petición lo tenía; solo otra
                            # vacía apunta al transporte. Una SSE muerta la corta
                            # _SILENCIO_MAX_STREAM.
                            if streaming_callback or content_streaming_callback or tool_delta_callback:
                                _vacias_streaming += 1
                                if _vacias_streaming <= _MAX_VACIAS_STREAMING:
                                    logger.warning(
                                        f"Stream vacío; se reintenta CON streaming "
                                        f"(intento {_vacias_streaming}/{_MAX_VACIAS_STREAMING})..."
                                    )
                                    await _reiniciar_acumuladores_de_stream()
                                    await asyncio.sleep(_ESPERA_VACIA)
                                    continue
                                logger.warning(
                                    f"Stream vacío tras {_vacias_streaming} intentos con streaming; "
                                    "se repite la petición sin streaming."
                                )
                                await _reiniciar_acumuladores_de_stream()
                                kwargs.pop("stream", None)
                                kwargs.pop("stream_options", None)
                                streaming_callback = None
                                content_streaming_callback = None
                                tool_delta_callback = None
                                continue

                            if remediado:
                                continue

                            # Una generación vacía es fallo del generador, no del transporte:
                            # esperar no lo arregla. Tras _MAX_VACIAS seguidas se admite el fallo.
                            _vacias += 1
                            if _vacias >= _MAX_VACIAS:
                                logger.warning(
                                    f"El modelo devolvió {_vacias} generaciones vacías seguidas; se admite el fallo."
                                )
                                raise e
                            logger.warning(
                                f"El modelo no generó nada. Reintentando en {_ESPERA_VACIA}s "
                                f"(intento {_vacias}/{_MAX_VACIAS})..."
                            )
                            await asyncio.sleep(_ESPERA_VACIA)
                            continue

                        import random
                        delay = min(base_delay * (2 ** attempt), _MAX_ESPERA_REINTENTO) + random.uniform(0.5, 2.0)
                        # Un retry_after del servidor se respeta y no se acorta. Si supera el doble
                        # del techo de espera, no se reintenta y el error se lanza ya.
                        _pide = _espera_que_pide(e)
                        if _pide > 2 * _MAX_ESPERA_REINTENTO:
                            logger.warning(f"El servidor pide esperar {_pide:.0f}s antes de repetir (rol: "
                                           f"{getattr(self, 'role', '?')}): no se reintenta.")
                            raise e
                        if _pide:
                            delay = max(delay, _pide)

                        # Un 429 trae un volcado que se repetiría en cada reintento: la consola
                        # muestra límite y espera; el detalle va al log de depuración.
                        if "429" in error_str or "resource_exhausted" in error_str:
                            _lim = re.search(r"limit:\s*(\d+)", str(e))
                            _esp = re.search(r"retry in ([\d.]+)s", str(e))
                            _por_min = "por minuto" if "PerMinute" in str(e) else "por día"
                            logger.warning(
                                f"Sin cuota en {target_model} "
                                f"(límite {_lim.group(1) if _lim else '?'} {_por_min}"
                                + (f", Google pide esperar {float(_esp.group(1)):.0f}s" if _esp else "")
                                + f"). Reintento {attempt+1}/{max_retries} en {delay:.1f}s."
                            )
                            logger.debug(f"429 completo: {e}")
                            # Ante un límite diario o una cuota persistente sin espera corta, no se
                            # bloquea esperando: se pasa a la contingencia.
                            if (_por_min == "por día" or getattr(self, "provider", "") == "antigravity" or _proveedor_modelo == "antigravity") and not _esp:
                                if attempt >= 1:
                                    logger.warning(f"Límite de cuota diario en {target_model}; pasando a contingencia sin esperas prolongadas.")
                                    raise e
                        else:
                            logger.warning(f"Error temporal en la API ({e}). Reintentando en {delay:.2f}s (Intento {attempt+1}/{max_retries})...")
                        await asyncio.sleep(delay)
                        continue
                    raise e

            if response is None:
                if last_exception:
                    raise last_exception
                else:
                    raise ValueError("La API de NVIDIA devolvió una respuesta vacía o no se pudo realizar la petición")

            elapsed_time = time.time() - start_time

            if streaming_callback or content_streaming_callback or tool_delta_callback:
                if llamadas_stream:
                    # Las llamadas se ordenan por índice: es el orden en que el modelo las emitió,
                    # y el despachador las ejecuta en ese orden.
                    en_orden = [llamadas_stream[i] for i in sorted(llamadas_stream)]
                    tool_calls_data = []
                    for pos, llamada in enumerate(en_orden):
                        # Una llamada cortada o ilegible se marca, y el despachador no la ejecuta.
                        args_llamada = _argumentos_de_llamada(
                            llamada["args"], finish_reason_stream or "",
                            cortado=finish_reason_stream is None)
                        nombre = llamada["name"] or infer_tool_name_from_args(args_llamada)
                        tool_calls_data.append({
                            "id": llamada["id"] or f"stream_call_{int(time.time() * 1000)}_{pos}",
                            "name": nombre,
                            "data": args_llamada,
                        })

                    # data, tool_name y raw describen solo la primera llamada (forma antigua).
                    # Quien ejecuta usa tool_calls, que trae todas.
                    primera = tool_calls_data[0]
                    try:
                        datos_primera = _repair_and_parse_json(en_orden[0]["args"])
                    except Exception:
                        datos_primera = {"raw_arguments": en_orden[0]["args"], "content": en_orden[0]["args"]}
                    return {
                        "success": True,
                        "tool_calls": tool_calls_data,
                        "data": datos_primera,
                        "reasoning": "" if is_thinking_suppressed else full_reasoning,
                        "tool_name": primera["name"],
                        "time": elapsed_time,
                        "usage": usage_dict,
                        "raw": en_orden[0]["args"],
                        "finish_reason": finish_reason_stream,
                        "is_tool": True
                    }
                else:
                    message_content = full_content
                    reasoning = "" if is_thinking_suppressed else full_reasoning
                    content = message_content
                    # finish_reason en texto: «length» indica que llegó al tope de tokens, así que
                    # quien usa la respuesta no tiene que deducirlo de los tokens.
                    fin_texto = finish_reason_stream
            else:
                # Sin streaming.
                usage_dict = None
                if hasattr(response, "usage") and response.usage:
                    usage_dict = _uso_como_dict(response.usage)
                    if not bypass_tracker:
                        self.tracker.add(usage_dict)
                
                if not getattr(response, "choices", None) or len(response.choices) == 0:
                    raise ValueError(f"La API de NVIDIA devolvió una respuesta vacía o inválida: {response}")
    
                message = response.choices[0].message
                
                reasoning = getattr(message, "reasoning_content", "") or getattr(message, "reasoning", "") or ""
                if not reasoning and hasattr(message, "model_extra") and message.model_extra:
                    reasoning = message.model_extra.get("reasoning_content", "") or message.model_extra.get("reasoning", "") or ""
    
                if hasattr(message, "tool_calls") and message.tool_calls:
                    tool_call = message.tool_calls[0]
                    args_str = tool_call.function.arguments
                    try:
                        parsed_args = _repair_and_parse_json(args_str)
                    except Exception:
                        parsed_args = {"raw_arguments": args_str, "content": args_str}
    
                    finish_reason = getattr(response.choices[0], "finish_reason", "") or ""

                    tool_calls_data = []
                    for tc in message.tool_calls:
                        # Leídos y marcados por la misma función que la rama con streaming.
                        parsed_tc_args = _argumentos_de_llamada(tc.function.arguments, finish_reason)

                        tc_name = tc.function.name
                        if not tc_name:
                            tc_name = infer_tool_name_from_args(parsed_tc_args)
                            
                        tool_calls_data.append({
                            "id": tc.id,
                            "name": tc_name,
                            "data": parsed_tc_args
                        })
                    
                    main_tool_name = tool_call.function.name
                    if not main_tool_name:
                        main_tool_name = infer_tool_name_from_args(parsed_args)

                    return {
                        "success": True, 
                        "tool_calls": tool_calls_data,
                        "data": parsed_args, 
                        # Como en las otras ramas: con «ninguno» no se devuelve el pensamiento; con
                        # «low» sí.
                        "reasoning": "" if is_thinking_suppressed else reasoning,
                        "tool_name": main_tool_name,
                        "time": elapsed_time, 
                        "usage": usage_dict, 
                        "raw": args_str,
                        # finish_reason indica por qué paró el modelo, para distinguir una
                        # herramienta pedida de varias cortadas por el límite.
                        "finish_reason": finish_reason,
                        "is_tool": True
                    }
    
                content = message.content or ""
                fin_texto = getattr(response.choices[0], "finish_reason", None)

            # Extrae <think>...</think> si la API no devolvió 'reasoning'.
            if content and "<think>" in content:
                think_match = re.search(r"<think>(.*?)</think>", content, re.DOTALL)
                if think_match:
                    if not is_thinking_suppressed:
                        reasoning = think_match.group(1).strip()
                    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()

            if is_thinking_suppressed:
                reasoning = ""
            
            # Llamadas en texto plano, solo si la petición llevaba herramientas y solo por sus
            # nombres: «(Get-Process)» sin herramientas no es llamada.
            text_tool_call = parse_text_tool_call(content, _nombres_ofrecidos(tools)) if tools else None
            if text_tool_call:
                return {
                    "success": True,
                    "tool_calls": [text_tool_call],
                    "data": text_tool_call["data"],
                    "reasoning": reasoning,
                    "tool_name": text_tool_call["name"],
                    "time": elapsed_time,
                    "usage": usage_dict,
                    "raw": content,
                    "is_tool": True
                }
            
            if parse_json:
                try:
                    clean_content = content.strip()
                    if "```json" in clean_content:
                        parts = clean_content.split("```json", 1)
                        if len(parts) > 1:
                            clean_content = parts[1].split("```", 1)[0].strip()
                    elif "```" in clean_content:
                        parts = clean_content.split("```", 1)
                        if len(parts) > 1:
                            clean_content = parts[1].split("```", 1)[0].strip()
                    parsed = json.loads(clean_content.strip())
                    return {"success": True, "data": parsed, "reasoning": reasoning, "time": elapsed_time, "usage": usage_dict, "raw": content, "is_tool": False, "finish_reason": fin_texto}

                except Exception as e:
                    try:
                        parsed = _repair_and_parse_json(content)
                        return {"success": True, "data": parsed, "reasoning": reasoning, "time": elapsed_time, "usage": usage_dict, "raw": content, "is_tool": False, "finish_reason": fin_texto}
                    except Exception as err_repair:
                        # Se registra en debug: el reparador falla con cualquier prosa que no sea
                        # JSON. No es un aviso: el respaldo de texto entrega la respuesta.
                        if "No se encontró ningún objeto JSON" not in str(err_repair):
                            logger.debug(f"No se pudo reparar el JSON truncado: {err_repair}")
                        
                    try:
                        match = re.search(r'\{.*\}', content, re.DOTALL)
                        if match:
                            parsed = json.loads(match.group(0))
                            # Una llave dentro de una frase no es la respuesta: se pasa al respaldo
                            # de texto de abajo.
                            if parsed:
                                return {"success": True, "data": parsed, "reasoning": reasoning, "time": elapsed_time, "usage": usage_dict, "raw": content, "is_tool": False, "finish_reason": fin_texto}
                    except:
                        pass
                    clean_fallback = (content or "").strip()
                    if clean_fallback.startswith("```"):
                        clean_fallback = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", clean_fallback)
                        clean_fallback = re.sub(r"\s*```$", "", clean_fallback).strip()
                    if not clean_fallback:
                        return {"success": False, "error": "El modelo devolvió contenido vacío", "data": None, "reasoning": reasoning, "time": elapsed_time, "usage": usage_dict, "raw": content, "is_tool": False, "finish_reason": fin_texto}
                    return {"success": True, "data": {"response": clean_fallback}, "reasoning": reasoning, "time": elapsed_time, "usage": usage_dict, "raw": content, "is_tool": False, "finish_reason": fin_texto}

            else:
                if not content or not content.strip():
                    return {"success": False, "error": "El modelo devolvió contenido vacío", "data": None, "reasoning": reasoning, "time": elapsed_time, "usage": usage_dict, "raw": content, "is_tool": False, "finish_reason": fin_texto}
                return {"success": True, "data": content, "reasoning": reasoning, "time": elapsed_time, "usage": usage_dict, "raw": content, "is_tool": False, "finish_reason": fin_texto}

        except Exception as e:
            import traceback
            elapsed_time = time.time() - start_time

            motivo_sin_cuenta = _sin_cuenta_viva(e)
            if motivo_sin_cuenta:
                cuerpo = getattr(e, "body", None)
                dicho = cuerpo.get("message") if isinstance(cuerpo, dict) else None
                logger.warning(
                    f"Sin ninguna cuenta de Google viva en el proxy de Antigravity ({motivo_sin_cuenta}; rol: "
                    f"{getattr(self, 'role', '?')}): no se reintenta."
                )
                return {"success": False, "error": str(dicho or e)[:300], "time": elapsed_time,
                        "sin_cuenta_viva": True, "motivo": motivo_sin_cuenta}

            # Un modelo no habilitado para la cuenta no se reintenta: hay que cambiarlo en Ajustes.
            aviso = self._motivo_modelo_no_disponible(e)
            if aviso:
                logger.warning(aviso)
                return {"success": False, "error": aviso, "time": elapsed_time,
                        "modelo_no_disponible": True}

            # Clave ausente o inválida: el proveedor responde 400/401 con «Authorization header».
            # La clave se pone en Ajustes.
            _t = str(e).lower()
            if ("authorization header" in _t or "invalid api key" in _t
                    or "no api key" in _t or "unauthorized" in _t
                    or getattr(e, "status_code", None) in (401, 403)):
                from core.registro import logs_tecnicos
                if logs_tecnicos():
                    logger.warning(f"Falta o es inválida la clave del modelo (rol: {self.role}).")
                return {"success": False, "error": "Falta la clave del modelo. Ponla en Ajustes.",
                        "time": elapsed_time, "sin_clave": True}

            _es_cuota = (
                "429" in _t or "resource_exhausted" in _t or "rate_limit" in _t
                or getattr(e, "status_code", None) == 429
                or (hasattr(e, "response") and getattr(getattr(e, "response", None), "status_code", None) == 429)
            )
            if _es_cuota:
                logger.warning(
                    f"⚠️ [Cuota Agotada] {getattr(self, 'model', '?')} "
                    f"(proveedor: {getattr(self, 'provider', '?')}, rol: {getattr(self, 'role', '?')}): "
                    f"Límite de cuota alcanzado."
                )
                return {
                    "success": False,
                    "error": f"Cuota agotada en {getattr(self, 'model', '?')} (429 Rate Limit)",
                    "time": elapsed_time,
                    "cuota_agotada": True,
                }

            logger.error(
                f"Error en API (rol: {getattr(self, 'role', '?')}, "
                f"proveedor: {getattr(self, 'provider', '?')}, "
                f"modelo: {getattr(self, 'model', '?')}): {e}"
            )
            return {"success": False, "error": str(e), "time": elapsed_time}

    def _motivo_modelo_no_disponible(self, e) -> str:
        """Mensaje claro si el modelo no existe para esta cuenta; None en cualquier otro error.

        NVIDIA NIM responde 404 con un UUID sin sentido si la API key no tiene el modelo
        habilitado.
        """
        texto = str(e).lower()

        # 410 Gone: el proveedor retiró el modelo. No se reintenta ni se cambia de cuenta.
        # El catálogo de core/models.py conserva la entrada.
        es_410 = (getattr(e, "status_code", None) == 410
                  or "410" in texto or "end of life" in texto)
        if es_410 and ("end of life" in texto or "gone" in texto or "410" in texto):
            modelo = getattr(self, "model", None) or "el modelo elegido"
            return (f"El modelo '{modelo}' ya no existe: el proveedor lo retiró "
                    f"(fin de vida). Elige otro en Ajustes → Modelos.")

        es_404 = (
            getattr(e, "status_code", None) == 404
            or type(e).__name__ == "NotFoundError"
            or "404" in texto
        )
        if not es_404:
            return None
        if not any(p in texto for p in ("not found for account", "not found", "does not exist", "model_not_found")):
            return None

        nombres_rol = {
            "conversational": "Conversacional (Chat)",
            "os_agent": "Agente OS (Desarrollo)",
            "navigate": "Navegación (Agente Web)",
            "desktop": "Escritorio de la PC",
            "fast_search": "Búsqueda Rápida",
            "search_cortex": "Córtex de Búsqueda (decisiones del buscador)",
            "memory_cortex": "Córtex de Memoria (Obsidian)",
        }
        rol = getattr(self, "role", None)
        quien = nombres_rol.get(rol, rol or "un agente")
        proveedor = getattr(self, "provider", "nvidia")
        # Nombra el sitio al que se envió la petición, no el que se deduce del nombre del modelo.
        from core.config import get_base_url_for_provider
        destino = (getattr(self, "base_url", "") or "").rstrip("/")
        esperado = (get_base_url_for_provider(proveedor) or "").rstrip("/")
        discrepancia = ""
        if destino and esperado and destino != esperado:
            discrepancia = (f" OJO: la petición salió hacia {destino}, que no es el endpoint "
                            f"de {proveedor} — el cliente quedó apuntando al proveedor anterior.")
        return (
            f"El modelo '{self.model}' no está disponible para tu cuenta de {proveedor} "
            f"(la API respondió 404). Lo está usando: {quien}. "
            f"Elegí otro modelo para ese agente en Ajustes → Modelos y Proveedores.{discrepancia}"
        )

# Alias de retrocompatibilidad
DeepSeekAPI = NvidiaAPI
