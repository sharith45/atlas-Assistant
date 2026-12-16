# -*- coding: utf-8 -*-
"""Registro de depuración de WhatsApp: un `.txt` por contacto en `datos/depuracion/`,
solo con ATLAS_WHATSAPP_DEBUG=1.
"""
import datetime
import json
import os
import re
import traceback
from typing import Any, Dict, List, Optional

from modulos.whatsapp import rutas


class DepuracionWhatsApp:
    """Clase centralizada para controlar y emitir logs de depuración de WhatsApp."""

    @staticmethod
    def activo() -> bool:
        # Se enciende también con `ATLAS_LOGS`. Ver `core/registro.detalle`.
        from core.registro import detalle
        return detalle("ATLAS_WHATSAPP_DEBUG")

    @classmethod
    def log(cls, *args, **kwargs) -> None:
        if cls.activo():
            print(*args, **kwargs)

    @classmethod
    def _resumido(cls, evento: dict, tope: int = 80) -> dict:
        if not isinstance(evento, dict):
            return evento
        salida = {}
        for k, v in evento.items():
            if isinstance(v, str) and len(v) > tope:
                salida[k] = v[:tope] + "..."
            elif isinstance(v, (list, bytes)) and len(v) > tope:
                salida[k] = f"[{len(v)} elementos]"
            else:
                salida[k] = v
        return salida

    @classmethod
    def log_evento(cls, tipo: str, evento: dict) -> None:
        """Emite traza de evento del router de WhatsApp solo cuando la depuración está activa."""
        if not cls.activo():
            return
        if tipo == "message":
            cls.log(f"[WhatsApp] mensaje: chat={evento.get('chat')} "
                    f"propio={evento.get('is_self_chat')} de_mi={evento.get('from_me')} "
                    f"caracteres={len(evento.get('text') or '')}")
        elif tipo == "chats":
            cls.log(f"[WhatsApp] estado de {len(evento.get('chats') or [])} chat(s)")
        elif tipo == "contacts":
            cls.log(f"[WhatsApp] {len(evento.get('contacts') or [])} contacto(s) de la agenda")
        elif tipo in ("chat_ultimo", "sync", "call_engine"):
            pass
        else:
            cls.log(f"[WhatsApp] evento: {cls._resumido(evento)}")

    def __call__(self, *args, **kwargs) -> None:
        self.log(*args, **kwargs)


depurador = DepuracionWhatsApp()
activo = DepuracionWhatsApp.activo
log = DepuracionWhatsApp.log
log_evento = DepuracionWhatsApp.log_evento


# Tamaño a partir del cual se rota el archivo. Un chat muy activo crece rápido.
_MAX_BYTES = 5 * 1024 * 1024

_CHAT_A_ARCHIVO: Dict[str, str] = {}


def _sanitizar_nombre(nombre: str) -> str:
    """Limpia caracteres no permitidos en nombres de archivo en Windows y normaliza."""
    if not nombre:
        return "contacto_desconocido"
    nombre_limpio = str(nombre).split("|")[0].split("/")[0].strip()
    if not nombre_limpio:
        nombre_limpio = str(nombre).strip()
    # Quitar caracteres reservados de Windows: < > : " / \ | ? * y caracteres de control
    limpio = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', nombre_limpio).strip()
    # Quitar puntos o espacios al final (Windows no los permite en nombres de archivo)
    limpio = limpio.strip(". ")
    if not limpio:
        return "contacto_desconocido"
    # Acotar largo para evitar problemas de ruta máxima
    return limpio[:60]


def ruta_log_contacto(nombre: Optional[str] = None, chat_id: Optional[str] = None) -> str:
    """Devuelve la ruta absoluta del .txt de depuración de este contacto.

    El mismo chat_id usa siempre el mismo archivo durante la sesión.
    """
    carpeta = rutas.logs_depuracion_dir()
    
    if chat_id and chat_id in _CHAT_A_ARCHIVO:
        return _CHAT_A_ARCHIVO[chat_id]

    identificador = ""
    if nombre and nombre.strip() and nombre.strip().lower() not in ("este contacto", "un contacto", "desconocido"):
        identificador = _sanitizar_nombre(nombre)
    elif chat_id:
        from modulos.whatsapp import almacen
        nombre_almacen = almacen.nombre_de(chat_id)
        if nombre_almacen and nombre_almacen.strip() and nombre_almacen.strip().lower() not in ("este contacto", "un contacto"):
            identificador = _sanitizar_nombre(nombre_almacen)
        else:
            from modulos.whatsapp import agenda
            numero = agenda.solo_digitos(chat_id.split("@")[0])
            identificador = f"chat_{numero}" if numero else _sanitizar_nombre(chat_id)
    else:
        identificador = "contacto_sin_identificar"

    ruta = os.path.join(carpeta, f"{identificador}.txt")
    if chat_id:
        _CHAT_A_ARCHIVO[chat_id] = ruta
    return ruta


def _ahora_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _separador(titulo: str = "", caracter: str = "=", ancho: int = 80) -> str:
    if not titulo:
        return caracter * ancho
    espacio = f" {titulo} "
    return espacio.center(ancho, caracter)


def _escribir_en_log(ruta: str, texto: str, nombre: Optional[str] = None,
                    chat_id: Optional[str] = None, **kwargs) -> None:
    """Anexa al archivo del contacto y rota al superar el tamaño máximo.

    Es el único punto que escribe en disco; con la depuración apagada no hace nada.
    """
    if not activo():
        return
    try:
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        # Solo se conserva una generación de respaldo: el archivo con sufijo .1.
        if os.path.isfile(ruta) and os.path.getsize(ruta) > _MAX_BYTES:
            previo = f"{ruta}.1"
            if os.path.isfile(previo):
                os.remove(previo)
            os.replace(ruta, previo)
        with open(ruta, "a", encoding="utf-8") as f:
            f.write(texto + "\n")
    except Exception as e:
        print(f"[WhatsApp/Depuracion] No se pudo escribir en log '{ruta}': {e}")


def log_llamada_modelo(chat_id: str, nombre: str, prompt_sistema: Any,
                       turnos: List[Dict[str, Any]], instruccion: str = "",
                       rol_modelo: str = "whatsapp_contacts",
                       extra_info: Optional[Dict[str, Any]] = None) -> None:
    """Registra en debug_turnos.txt el prompt de sistema expandido, el historial y la
    llamada al LLM.
    """
    if not activo():
        return
    ruta = ruta_log_contacto(nombre, chat_id)
    prompt_content = str(prompt_sistema.get("content", "")) if isinstance(prompt_sistema, dict) else str(prompt_sistema)
    
    lineas = [
        "",
        "=" * 60,
        f"# NUEVO LLAMADO A LA API - Rol/Modelo: `{rol_modelo}`",
        f"# Contacto / Chat: {nombre} ({chat_id})",
        "=" * 60,
        "",
        "## Payload Completo (Mensajes)",
        "",
        "### 👤 ROLE: SYSTEM",
        "",
        "### ⚙️ SYSTEM PROMPT:",
        "",
        prompt_content.strip(),
        "",
        "---",
        "",
    ]
    
    if turnos:
        for t in turnos:
            role = str(t.get("role", "unknown")).upper()
            content = str(t.get("content", "")).strip()
            lineas.append(f"### 👤 ROLE: {role}")
            lineas.append("")
            lineas.append(content)
            lineas.append("")
            lineas.append("---")
            lineas.append("")

    if instruccion and instruccion.strip():
        if not turnos or str(turnos[-1].get("content", "")).strip() != instruccion.strip():
            lineas.append("### 👤 ROLE: USER")
            lineas.append("")
            lineas.append(instruccion.strip())
            lineas.append("")
            lineas.append("---")
            lineas.append("")

    _escribir_en_log(ruta, "\n".join(lineas), nombre=nombre, chat_id=chat_id)


def log_respuesta_modelo(chat_id: str, nombre: str, exito: bool,
                         respuesta_raw: Any, datos_parseados: Optional[Dict[str, Any]] = None,
                         duracion_s: float = 0.0, error: Optional[str] = None) -> None:
    """Registra en debug_turnos.txt la respuesta del LLM, el JSON parseado y el tiempo."""
    if not activo():
        return
    ruta = ruta_log_contacto(nombre, chat_id)
    lineas = [
        "## Respuesta Recibida de la API",
        "",
        f"Éxito: {exito}",
    ]
    if error:
        lineas.append(f"Error: {error}")

    raw_dict = respuesta_raw if isinstance(respuesta_raw, dict) else {}
    reasoning = raw_dict.get("reasoning")
    if reasoning:
        lineas.append(f"### 🧠 PENSAMIENTO (Reasoning):\n{reasoning}\n")

    datos = datos_parseados if datos_parseados is not None else raw_dict.get("data")
    if datos is not None:
        lineas.append("### 📦 DATOS:")
        if isinstance(datos, (dict, list)):
            lineas.append("```json\n" + json.dumps(datos, indent=2, ensure_ascii=False) + "\n```\n")
        else:
            lineas.append(f"{datos}\n")

    if duracion_s > 0:
        lineas.append(f"Tiempo de respuesta: {duracion_s:.2f}s")
    lineas.append("-" * 60)
    lineas.append("")

    _escribir_en_log(ruta, "\n".join(lineas), nombre=nombre, chat_id=chat_id)


def log_accion_ejecutada(chat_id: str, nombre: str, accion: str,
                         resultado: str, detalles: Optional[str] = None) -> None:
    """Registra envíos de mensajes, notas pasadas al admin o descartes."""
    if not activo():
        return
    ruta = ruta_log_contacto(nombre, chat_id)
    lineas = [
        f"[{_ahora_str()}] ACCIÓN: {accion} -> {resultado}",
    ]
    if detalles:
        lineas.append(f"  Detalle: {detalles}")
    _escribir_en_log(ruta, "\n".join(lineas), nombre=nombre, chat_id=chat_id)


def log_instruccion_usuario(chat_id: str, nombre: str, remitente: str,
                            instruccion: str) -> None:
    """Registra cuando el usuario manda un recado para un contacto (send_whatsapp)."""
    if not activo():
        return
    ruta = ruta_log_contacto(nombre, chat_id)
    lineas = [
        "",
        _separador(f"[{_ahora_str()}] ORDEN DEL ADMINISTRADOR (send_whatsapp)"),
        f"De       : {remitente} (Admin)",
        f"Para     : {nombre} ({chat_id})",
        f"Orden    : {instruccion}",
        _separador(),
    ]
    _escribir_en_log(ruta, "\n".join(lineas), nombre=nombre, chat_id=chat_id)


def log_error_flujo(chat_id: str, nombre: str, origen: str,
                    error: Any, stacktrace: Optional[str] = None) -> None:
    """Registra errores o excepciones ocurridas en el flujo."""
    if not activo():
        return
    ruta = ruta_log_contacto(nombre, chat_id)
    if stacktrace is None and isinstance(error, Exception):
        stacktrace = "".join(traceback.format_exception(type(error), error, error.__traceback__))

    lineas = [
        "",
        _separador(f"[{_ahora_str()}] ❌ ERROR EN EL FLUJO: {origen}"),
        f"Contacto : {nombre} ({chat_id})",
        f"Error    : {error!r}",
    ]
    if stacktrace:
        lineas.append("\nTraza completa:")
        lineas.append(stacktrace.strip())
    lineas.append(_separador())
    _escribir_en_log(ruta, "\n".join(lineas), nombre=nombre, chat_id=chat_id)


def log_admin_chat(chat_id: str, usuario: str, texto_recibido: str,
                   respuesta_generada: str = "", herramientas: Optional[List[str]] = None,
                   error: Optional[str] = None, duracion_s: float = 0.0,
                   prompt_sistema: Any = None) -> None:
    """Registra los turnos del canal de admin ('Tú') con la forma de los de contactos.
    Guarda el prompt de sistema que se envió: prompts/conversational/ o prompts/whatsapp/.
    """
    if not activo():
        return
    ruta = os.path.join(rutas.logs_depuracion_dir(), f"ADMIN_{_sanitizar_nombre(usuario)}.txt")
    contenido_prompt = ""
    if prompt_sistema:
        contenido_prompt = (str(prompt_sistema.get("content", ""))
                            if isinstance(prompt_sistema, dict) else str(prompt_sistema))
    lineas = [
        "",
        "=" * 60,
        f"# TURNO CANAL ADMIN ('Tú') - {usuario} ({chat_id})",
        f"# Fecha/Hora: {_ahora_str()}",
        "=" * 60,
        "",
    ]
    if contenido_prompt:
        lineas += [
            "### ⚙️ SYSTEM PROMPT (el conversacional, prompts/conversational/):",
            "",
            contenido_prompt.strip(),
            "",
            "---",
            "",
        ]
    lineas += [
        "### 👤 ROLE: USER (Admin)",
        "",
        texto_recibido.strip(),
        "",
        "---",
        "",
        "## Respuesta Recibida de la API",
        "",
        f"Éxito: {'NO' if error else 'True'}",
    ]
    if error:
        lineas.append(f"Error: {error}")
    if respuesta_generada:
        lineas.append("### 📦 DATOS:")
        lineas.append("```json\n" + json.dumps({"response": respuesta_generada}, indent=2, ensure_ascii=False) + "\n```\n")
    if duracion_s > 0:
        lineas.append(f"Tiempo de respuesta: {duracion_s:.2f}s")
    lineas.append("-" * 60)
    lineas.append("")
    _escribir_en_log(ruta, "\n".join(lineas))


def limpiar_todos_los_logs() -> int:
    """Limpia todos los logs .txt existentes para iniciar de cero."""
    carpeta = rutas.logs_depuracion_dir()
    eliminados = 0
    if os.path.isdir(carpeta):
        for archivo in os.listdir(carpeta):
            if archivo.endswith(".txt"):
                try:
                    os.remove(os.path.join(carpeta, archivo))
                    eliminados += 1
                except Exception:
                    pass
    return eliminados
