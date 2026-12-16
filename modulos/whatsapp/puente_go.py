# -*- coding: utf-8 -*-
"""Puente de WhatsApp cuando lo lleva el motor en Go.

`send_text` devuelve True con el acuse `cmd_result`; sin él, una respuesta perdida parecería
entregada.
"""
from __future__ import annotations

import asyncio
import json
import re

# Plazo del acuse. Es generoso a propósito: si venciera antes, Atlas reintentaría y el contacto
# recibiría el mensaje dos veces.
SEGUNDOS_DE_ACUSE = 20.0

# Un fichero tarda más en acusar: el motor debe subirlo antes de confirmar. Se calcula a 300 KB/s,
# velocidad pesimista de subida.
BYTES_POR_SEGUNDO_AL_SUBIR = 300 * 1024
SEGUNDOS_DE_ACUSE_MAXIMO = 900.0


def _plazo_del_acuse(mensaje: dict) -> float:
    """Devuelve cuánto se espera el acuse del mensaje (dict con su campo type)."""
    if (mensaje or {}).get("type") != "send_file":
        return SEGUNDOS_DE_ACUSE
    try:
        import os as _os
        peso = _os.path.getsize(mensaje.get("path") or "")
    except Exception:
        peso = 0
    return min(SEGUNDOS_DE_ACUSE + peso / BYTES_POR_SEGUNDO_AL_SUBIR,
               SEGUNDOS_DE_ACUSE_MAXIMO)


# Quita la valla de código (```) delante y detrás, esté en su propia línea o no.
_VALLA = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")

# Extrae `response` de un sobre que no parsea: la comilla de cierre es opcional, porque un sobre
# cortado por el tope de tokens no la trae.
_CAMPO_RESPONSE = re.compile(r'"response"\s*:\s*"((?:[^"\\]|\\.)*)"?')

# Cola de un sobre cuya cabecera ya se ha quitado, por ejemplo `...frase"}`.
_COLA_DE_SOBRE = re.compile(r'"\s*\}\s*$')


def limpiar_texto_para_whatsapp(texto: str) -> str:
    """Convierte la salida del modelo en texto para WhatsApp: el campo `response` del sobre, o el
    texto crudo sin valla ni llaves.

    Un bloque de código real se deja intacto. No se aplica en `send_text`.
    """
    if not texto or not isinstance(texto, str):
        return ""
    limpio = re.sub(r"(?is)<think>.*?</think>", "", texto).strip()
    sin_valla = _VALLA.sub("", limpio).strip()
    if not (sin_valla.startswith("{") and '"response"' in sin_valla):
        if "{" not in sin_valla and _COLA_DE_SOBRE.search(sin_valla):
            return _COLA_DE_SOBRE.sub("", sin_valla).lstrip('"').strip()
        # Una valla ```json que no envuelve un sobre también se quita:
        # no es un lenguaje para un contacto.
        return sin_valla if limpio.lower().startswith("```json") else limpio
    # `strict=False` en los `json.loads`: el modelo escribe saltos de línea reales
    # dentro de las cadenas, y el JSON estricto los rechaza.
    try:
        sobre = json.loads(sin_valla, strict=False)
        if isinstance(sobre, dict):
            return str(sobre.get("response") or "").strip()
    except ValueError:
        pass
    campo = _CAMPO_RESPONSE.search(sin_valla)
    if not campo:
        return ""                     # un sobre sin frase no se manda crudo
    try:
        # `json.loads` y no `unicode_escape`: este último lee los bytes UTF-8 como
        # latin-1 y rompe los acentos.
        return json.loads('"' + campo.group(1) + '"', strict=False).strip()
    except ValueError:
        return campo.group(1).strip()


class PuenteSobreElMotor:
    """Fachada del motor de WhatsApp en Go con la interfaz de `WhatsAppBridge`, para que `router.py`
    no dependa del motor.
    """

    def __init__(self, motor):
        # Los eventos del motor entran por `router._del_motor`, que los reparte y
        # pide el repintado de la pestaña.
        self.motor = motor
        self._siguiente_id = 0
        self._acuses: dict[int, asyncio.Future] = {}

    # Interfaz pública

    def is_running(self) -> bool:
        return bool(getattr(self.motor, "encendido", False)) or (self.motor and getattr(self.motor, "_canal", None) is not None)

    async def start(self) -> None:
        """No hace nada: el motor lo enciende `motor_llamadas`. Ninguna parte de Atlas lo llama,
        porque `router.conectar()` abre el canal; se mantiene por `pruebas/puente_go.py`.
        """
        return None

    def stop(self) -> None:
        """No detiene el motor: si corre aparte, puede servir a otra cosa; lo para quien lo lanzó.
        """
        return None

    async def send_text(self, chat: str, text: str) -> bool:
        return await self._con_acuse({"type": "send", "chat": chat, "text": text})

    async def send_file(self, chat: str, path: str, caption: str = "",
                        mimetype: str = "", ptt: bool = False,
                        seconds: int = 0, waveform: bytes = b"",
                        filename: str = "", **kwargs) -> bool:
        """Envía un fichero. Forzar `mimetype`: uno erróneo hace que una nota de voz se vea como
        adjunto.

        `ptt`, `seconds` y `waveform` (64 barras) hacen una nota de voz; sin `seconds` no se
        adelanta.
        """
        import base64
        import mimetypes
        import os

        if not mimetype:
            mimetype, _ = mimetypes.guess_type(path)
        nombre = filename or os.path.basename(path)
        orden = {
            "type": "send_file", "chat": chat, "path": path,
            "filename": nombre,
            "mimetype": mimetype or "application/octet-stream",
            "caption": caption,
        }
        if ptt:
            orden["ptt"] = True
        if seconds > 0:
            orden["seconds"] = int(seconds)
        if waveform:
            # En base64 porque esto viaja como JSON, y JSON no lleva bytes.
            orden["waveform"] = base64.b64encode(waveform).decode("ascii")
        return await self._con_acuse(orden)

    async def set_typing(self, chat: str, escribiendo: bool,
                         audio: bool = False) -> None:
        """Muestra u oculta el indicador de escribiendo, o el de grabando audio con `audio`. No
        espera acuse: no debe bloquear el envío.
        """
        await self._orden({"type": "typing", "chat": chat,
                           "on": bool(escribiendo), "audio": bool(audio)})

    async def mark_read(self, chat: str, message_id: str) -> None:
        await self._orden({"type": "mark_read", "chat": chat, "message_id": message_id})

    async def fetch_history(self, chat: str, message_id: str, from_me: bool = False,
                            timestamp: float = 0.0, count: int = 15) -> None:
        await self._orden({
            "type": "fetch_history", "chat": chat, "message_id": message_id,
            "from_me": bool(from_me), "timestamp": timestamp, "count": count,
        })

    async def bloquear(self, chat: str, bloquear: bool = True):
        """Bloquea o desbloquea a un contacto. Devuelve True, False o None.

        Solo True confirma que WhatsApp aplicó el cambio; None no debe tomarse como hecho.
        """
        return await self._con_acuse({"type": "block", "chat": chat,
                                      "action": "block" if bloquear else "unblock"})

    async def pedir_bloqueados(self) -> None:
        """Pide la lista completa de bloqueados. No hay acuse: la respuesta llega como evento
        `blocklist` con `completa: true`, por `router._ev_blocklist`.
        """
        await self._orden({"type": "get_blocklist"})

    # Acuses

    def atender_acuse(self, m: dict) -> bool:
        """Procesa un cmd_result del motor. Devuelve True si responde a una petición pendiente de
        este objeto.

        `router._del_motor` lo llama antes de repartir el evento: un acuse no es información para
        otros.
        """
        if m.get("type") != "cmd_result":
            return False
        try:
            cual = int(m.get("id"))
        except (TypeError, ValueError):
            return False
        fut = self._acuses.pop(cual, None)
        if fut is None or fut.done():
            return True
        if not m.get("ok"):
            print(f"[WhatsApp] el motor no pudo: {m.get('error') or 'sin decir por qué'}")
        fut.set_result(bool(m.get("ok")))
        return True

    async def _orden(self, mensaje: dict) -> None:
        await self.motor.orden_al_motor(mensaje)

    async def _con_acuse(self, mensaje: dict):
        """Envía un mensaje y espera su acuse. Devuelve True si llegó, False si no salió (se puede
        reintentar) y None si salió sin confirmar (no se reintenta, para no duplicarlo).
        """
        if not self.is_running():
            print("[WhatsApp] el motor no está encendido; no se manda nada.")
            return False
        self._siguiente_id += 1
        cual = self._siguiente_id
        mensaje["id"] = cual
        fut = asyncio.get_running_loop().create_future()
        self._acuses[cual] = fut
        try:
            if not await self.motor.orden_al_motor(mensaje):
                print(f"[WhatsApp] '{mensaje.get('type')}' no salió del canal; "
                      f"se puede reintentar.")
                return False
            plazo = _plazo_del_acuse(mensaje)
            # Si el canal se cae nadie avisa: se espera en tramos de 1 s y se mira que el canal
            # siga siendo el mismo. Abandonada, la espera da None.
            bucle = asyncio.get_running_loop()
            canal = getattr(self.motor, "_canal", None)
            vence = bucle.time() + plazo
            while True:
                restante = vence - bucle.time()
                if restante <= 0:
                    raise asyncio.TimeoutError
                await asyncio.wait({fut}, timeout=min(1.0, restante))
                if fut.done():
                    return bool(fut.result())
                if getattr(self.motor, "_canal", None) is not canal:
                    # Un segundo más antes de abandonar: el acuse puede llegar por el canal nuevo.
                    # Sin él, un False reintentable pasaría a None.
                    await asyncio.wait({fut}, timeout=1.0)
                    if fut.done():
                        return bool(fut.result())
                    print(f"[WhatsApp] se cayó el canal esperando el acuse de "
                          f"'{mensaje.get('type')}'. PUDO SALIR, así que no se "
                          f"reintenta: repetirlo sería mandarlo dos veces.")
                    return None
        except asyncio.TimeoutError:
            print(f"[WhatsApp] el motor no acusó '{mensaje.get('type')}' en "
                  f"{plazo:.0f} s. SALIÓ, así que no se reintenta: "
                  f"repetirlo sería mandarlo dos veces.")
            return None
        except Exception as e:
            print(f"[WhatsApp] fallo mandando '{mensaje.get('type')}': {e}")
            return False
        finally:
            self._acuses.pop(cual, None)
