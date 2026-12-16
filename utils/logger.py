"""Registro de depuración de Atlas, con reciclado del fichero al superar el tope."""

import os
import json
import logging

from core.paths import app_root

logger = logging.getLogger("DebugLogger")

# Directorio de logs, relativo a la raíz: junto al .exe en un ejecutable.
# Lo resuelve core.registro; crearlo al importar dejaría un logs/ vacío.
from core.registro import carpeta_de_depuracion as _carpeta_dep
LOG_DIR = _carpeta_dep()

# Recicla el registro al superar MAX_MB_REGISTRO.
# El registro guarda lo enviado al modelo: conversaciones privadas en texto plano.
MAX_MB_REGISTRO = 20
# Número de copias anteriores que se conservan. Una basta para depurar
# sin convertir la carpeta en un archivo histórico.
COPIAS_ANTERIORES = 1


def reciclar_si_crecio(filename: str) -> None:
    """Aparta el registro cuando pasa del tope y empieza uno nuevo.

    Se llama antes de escribir. Si algo falla, el guardado sigue: un registro grande es un
    problema; no poder registrar, peor.
    """
    try:
        if not os.path.isfile(filename):
            return
        if os.path.getsize(filename) < MAX_MB_REGISTRO * 1024 * 1024:
            return
        mas_viejo = f"{filename}.{COPIAS_ANTERIORES}"
        if os.path.exists(mas_viejo):
            os.remove(mas_viejo)
        for n in range(COPIAS_ANTERIORES, 1, -1):
            previo = f"{filename}.{n - 1}"
            if os.path.exists(previo):
                os.replace(previo, f"{filename}.{n}")
        os.replace(filename, f"{filename}.1")
        logger.info(f"[DebugLogger] Registro reciclado al pasar de {MAX_MB_REGISTRO} MB")
    except Exception as e:
        logger.debug(f"[DebugLogger] No se pudo reciclar el registro: {e}")


def linea_de_tokens(uso) -> str:
    """Tokens de una llamada: "entrada N (M desde caché, P %) · salida K". Vacía sin datos del
    proveedor.

    La caché sale de `prompt_cache_hit_tokens`; sirve para ver en qué turno se rompe el principio
    estable.
    """
    if not isinstance(uso, dict):
        return ""
    entrada = int(uso.get("prompt_tokens") or 0)
    if not entrada:
        return ""
    cache = int(uso.get("prompt_cache_hit_tokens") or 0)
    salida = int(uso.get("completion_tokens") or 0)

    def n(x):
        return f"{x:,}".replace(",", ".")

    return (f"entrada {n(entrada)} ({n(cache)} desde caché, {100 * cache // entrada} %)"
            f" · salida {n(salida)}")


class DebugLogger:
    """Clase dedicada a guardar el historial de la conversación y mensajes del modelo para debug."""
    
    # Guarda el payload de cada llamada a la API; contiene conversaciones privadas.
    # Se lee ATLAS_LOGS al escribir, no al importar (el .env llega tarde).
    enabled = None

    @staticmethod
    def _activo() -> bool:
        if DebugLogger.enabled is not None:
            return bool(DebugLogger.enabled)
        from core.registro import archivos_de_depuracion
        return archivos_de_depuracion()

    @staticmethod
    def save_turn(target_model: str, messages: list, tools: list = None, filename: str = None):
        if not DebugLogger._activo():
            return
        if filename is None:
            filename = os.path.join(LOG_DIR, "debug_turnos.txt")
        try:
            dir_name = os.path.dirname(filename)
            if dir_name:
                os.makedirs(dir_name, exist_ok=True)
            reciclar_si_crecio(filename)
            with open(filename, "a", encoding="utf-8") as f:
                f.write(f"\n\n{'='*60}\n# NUEVO LLAMADO A LA API - Modelo: `{target_model}`\n{'='*60}\n\n")
                
                if tools:
                    f.write("## Herramientas Disponibles\n```json\n")
                    f.write(json.dumps(tools, indent=2, ensure_ascii=False))
                    f.write("\n```\n\n")
                
                f.write("## Payload Completo (Mensajes)\n\n")
                for m in messages:
                    role = m.get("role", "unknown").upper()
                    f.write(f"### 👤 ROLE: {role}\n\n")
                    
                    if role == "SYSTEM":
                        f.write("### ⚙️ SYSTEM PROMPT:\n\n")
                        f.write(f"{m.get('content')}\n\n")
                        f.write("---\n\n")
                        continue

                    if isinstance(m["content"], list):
                        for c in m["content"]:
                            if c.get("type") == "image_url":
                                f.write("> 🖼️ *[Imagen Base64 Truncada del DOM]*\n\n")
                            elif c.get("type") == "text":
                                f.write(f"{c.get('text')}\n\n")
                    else:
                        content_str = str(m["content"])
                        if content_str.strip().startswith("{") or content_str.strip().startswith("["):
                            try:
                                parsed = json.loads(content_str)
                                f.write("```json\n" + json.dumps(parsed, indent=2, ensure_ascii=False) + "\n```\n\n")
                            except:
                                f.write(f"{content_str}\n\n")
                        else:
                            f.write(f"{content_str}\n\n")
                    f.write("---\n\n")
        except Exception as e:
            logger.warning(f"No se pudo escribir el archivo {filename}: {e}")

    @staticmethod
    def save_response(response: dict, filename: str = None):
        if not DebugLogger._activo():
            return
        if filename is None:
            filename = os.path.join(LOG_DIR, "debug_turnos.txt")
        try:
            reciclar_si_crecio(filename)
            with open(filename, "a", encoding="utf-8") as f:
                f.write("## Respuesta Recibida de la API\n\n")
                f.write(f"Éxito: {response.get('success')}\n")
                if "error" in response:
                    f.write(f"Error: {response.get('error')}\n")
                if response.get("reasoning"):
                    f.write(f"### 🧠 PENSAMIENTO (Reasoning):\n{response.get('reasoning')}\n\n")
                if "data" in response:
                    data = response["data"]
                    f.write("### 📦 DATOS:\n")
                    if isinstance(data, dict):
                        f.write("```json\n" + json.dumps(data, indent=2, ensure_ascii=False) + "\n```\n\n")
                    else:
                        f.write(f"{data}\n\n")
                if response.get("time") is not None:
                    f.write(f"Tiempo de respuesta: {response.get('time'):.2f}s\n")
                tokens = linea_de_tokens(response.get("usage"))
                if tokens:
                    f.write(f"Tokens: {tokens}\n")
                f.write("-" * 60 + "\n\n")
        except Exception as e:
            logger.warning(f"No se pudo escribir la respuesta en {filename}: {e}")
