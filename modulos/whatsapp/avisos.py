# -*- coding: utf-8 -*-
"""Puente de los chats de contactos al canal admin: lo que cruza es un aviso corto.

Nada de un chat de contacto entra en la memoria del asistente principal.
"""
import asyncio
import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

from modulos.whatsapp import depuracion
from modulos.whatsapp.puente_go import limpiar_texto_para_whatsapp

# Indica si el encargo en curso lo pidió el usuario desde el panel.
# Lo fija `AgenteDeContactos.transmitir` y va por tarea, no global.
pedido_desde_el_panel: ContextVar[bool] = ContextVar("pedido_desde_el_panel", default=False)


@contextmanager
def con_el_panel(si: bool = True):
    """Ejecuta el bloque como pedido desde el panel y restaura el valor al salir.

    Lo usan `transmitir` y la guarda de `send_whatsapp`. Una tarea copia el contexto
    al crearse: crearla dentro del bloque basta.
    """
    marca = pedido_desde_el_panel.set(True) if si else None
    try:
        yield
    finally:
        if marca is not None:
            pedido_desde_el_panel.reset(marca)


def nombre_del_usuario() -> str:
    """Devuelve el nombre del usuario de Atlas, del mismo origen que los prompts.

    Delega en `core.config`. El import va dentro: ese módulo arrastra el registro de
    modelos.
    """
    from core.config import nombre_del_usuario as _de_config
    return _de_config()


# El pensamiento cuenta en el tope: una respuesta que lo alcanza puede ir cortada.
# Si hay `finish_reason`, manda; `_CORTADO_DESDE` solo es respaldo.
_TOPE_DEL_AVISO = 400
_CORTADO_DESDE = 380

# Texto que sale si el aviso no trae respaldo y el modelo no redacta nada.
_RESPALDO_DE_FABRICA = "Te escribieron por WhatsApp y hay algo que deberías mirar."


class CanalAdmin:
    """Por dónde le llega un aviso al usuario: su propio chat de WhatsApp."""

    def __init__(self, gui):
        self.gui = gui

    def _destino(self):
        estado = getattr(self.gui, "whatsapp_state", None) or {}
        puente = getattr(self.gui, "whatsapp_bridge", None)
        return estado.get("self_chat"), puente

    async def avisar(self, contexto: str, respaldo: Optional[str] = None,
                     sobre: Optional[str] = None, recado: Optional[str] = None,
                     accion: Optional[str] = None, vale=None, urgente: bool = False) -> bool:
        """Avisa por «Tú» (y por el panel si se pidió allí). Devuelve True si salió.

        `contexto` no se envía. `respaldo` sale si falla el modelo; con `respaldo=""`
        no sale nada. `vale()` se comprueba antes de enviar.
        """
        destino, puente = self._destino()
        al_panel = pedido_desde_el_panel.get() and getattr(self.gui, "append_chat_signal", None) is not None
        if not destino or not puente:
            print("[WhatsApp/Avisos] No se manda el aviso" + (" por WhatsApp (va solo al panel)" if al_panel else "")
                  + ": " + ("no se conoce todavía el chat propio." if puente
                            else "no hay puente con WhatsApp."))
            if not al_panel:
                return False
            destino = puente = None

        # Los avisos van siempre escritos. Hablar lo decide Atlas en cada respuesta suya, y
        # un aviso no lo es.
        aviso = await self._redactar(contexto, respaldo, tope=12.0 if urgente else 30.0)
        if not (aviso or "").strip():
            # El silencio es válido si el modelo no ve nada que contar. Con `respaldo=""` un
            # texto vacío sí es un fallo y se registra.
            print("[WhatsApp/Avisos] No se manda el aviso: quedó sin texto y no había respaldo.")
            depuracion.log_admin_chat(destino, nombre_del_usuario(), contexto, error="Aviso sin texto (ni del modelo ni de respaldo)")
            return False
        if vale is not None and not vale():
            print("[WhatsApp/Avisos] Mientras se redactaba dejó de ser verdad: no se manda.")
            return False
        en_el_panel = False
        if al_panel:
            # Se envía primero al panel, como cualquier frase de Atlas en ese chat
            # (`append_chat_signal`). Si WhatsApp falla después, el aviso ya ha llegado.
            try:
                self.gui.append_chat_signal.emit("atlas", aviso)
                en_el_panel = True
            except Exception as e:
                print(f"[WhatsApp/Avisos] El aviso no llegó al panel: {e}")
        if not destino or not puente:
            if en_el_panel:
                self._anotar_en_la_conversacion(aviso, sobre, recado, accion, por="EL PANEL")
            return en_el_panel
        try:
            # El valor que devuelve el puente importa: decir que el aviso salió cuando no salió
            # deja al usuario sin enterarse.
            salio = await puente.send_text(destino, aviso)
        except Exception as e:
            print(f"[WhatsApp/Avisos] No se pudo mandar el aviso al canal admin: {e}")
            depuracion.log_admin_chat(destino, nombre_del_usuario(), contexto, error=f"Fallo al enviar aviso: {e}")
            if en_el_panel:
                self._anotar_en_la_conversacion(aviso, sobre, recado, accion, por="EL PANEL")
            return en_el_panel
        if salio is None:
            # `puente.send_text` devuelve None si se envió sin acuse a tiempo: cuenta como
            # enviado. Solo False no salió: comparar con `is False`.
            print("[WhatsApp/Avisos] El aviso al canal admin salió sin confirmar; se da por enviado.")
        # Solo `False` indica que no salió: se compara con `is False`, no con `not salio`,
        # porque `None` también es falso.
        if salio is False:
            print("[WhatsApp/Avisos] El aviso al canal admin no llegó a salir.")
            depuracion.log_admin_chat(destino, nombre_del_usuario(), contexto, error="Aviso no llegó a salir (puente retornó False)")
            if en_el_panel:
                self._anotar_en_la_conversacion(aviso, sobre, recado, accion, por="EL PANEL")
        else:
            depuracion.log_admin_chat(destino, nombre_del_usuario(), f"[AVISO/SUSURRO AL ADMIN]\nContexto: {contexto}", respuesta_generada=aviso)
            self._anotar_en_la_conversacion(aviso, sobre, recado, accion,
                                            por="SU WHATSAPP Y EL PANEL" if en_el_panel else "SU WHATSAPP")
        return salio is not False or en_el_panel

    def _anotar_en_la_conversacion(self, aviso: str, sobre: Optional[str],
                                   recado: Optional[str],
                                   accion: Optional[str] = None, por: str = "SU WHATSAPP") -> None:
        """Anota en el historial lo que Atlas dijo por su chat, solo si el aviso salió.
        Corre en el bucle del agente, sin carreras con el conversacional.
        Un fallo aquí no afecta al aviso.
        """
        memoria = getattr(getattr(self.gui, "agent", None), "memory", None)
        if memoria is None:
            return
        cabecera = f"AVISO QUE LE MANDASTE POR {por}"
        if (sobre or "").strip():
            cabecera += f" · sobre {sobre.strip()}"
        entrada = f"   [{cabecera}]:\n   {aviso.strip()}\n"
        if (recado or "").strip():
            entrada += (f"   Recado de {nombre_del_usuario()} que quedó SIN MANDAR hasta que "
                        f"conteste: «{recado.strip()}»\n")
        if (accion or "").strip():
            entrada += (f"   Acción que quedó SIN HACER hasta que conteste: "
                        f"«{accion.strip()}»\n")
        try:
            memoria.compact_history += entrada + "------------------------------------------\n\n"
        except Exception as e:
            print(f"[WhatsApp/Avisos] El aviso salió pero no quedó en la conversación: {e}")

    async def _redactar(self, contexto: str, respaldo: Optional[str], tope: float = 30.0) -> str:
        if respaldo is None:
            respaldo = _RESPALDO_DE_FABRICA
        agente = getattr(self.gui, "agent", None)
        api = getattr(agente, "api", None) if agente else None
        if not api:
            return respaldo
        usuario = nombre_del_usuario()
        # Este prompt corto no lleva la sección «Tu voz»: el acento va escrito en el texto.
        try:
            from modulos.whatsapp import configuracion as _conf_voz
            acento = _conf_voz.nombre_y_acento()[1]
        except Exception:
            acento = ""
        mensajes = [
            {"role": "system", "content": (
                f"Eres Atlas, la asistente de {usuario}, avisándole algo por WhatsApp (su propio "
                "chat 'Tú') sobre uno de sus contactos. Te dan el contexto de qué pasó; "
                "cuéntaselo en UNA o dos frases cortas y naturales -- nunca la misma fórmula "
                "dos veces. No inventes detalles que no te dieron.\n"
                "Contesta con el aviso y NADA MÁS: sin JSON, sin comillas alrededor, sin "
                "encabezados y sin listas. Tal cual se lo dirías por el chat"
                + (f", con las palabras de tu voz, que habla {acento}, sin modismos metidos para "
                   "que se note." if acento else ".")
            )},
            {"role": "user", "content": contexto},
        ]
        # El tope es generoso: nadie espera delante de la pantalla.
        # Los avisos `urgente` usan `tope`, que es lo que tarda en sonar un teléfono.
        try:
            # Texto plano: un JSON cortado no se repara. `reasoning_effort="none"`, no
            # `disable_thinking` (lo pisa la config): el pensamiento la vaciaría.
            resp = await asyncio.wait_for(
                api.chat_completion(mensajes, parse_json=False, agent_source="conversational",
                                    max_tokens=_TOPE_DEL_AVISO, reasoning_effort="none"),
                timeout=tope,
            )
        except asyncio.TimeoutError:
            # Se registra `repr(e)`: un TimeoutError no trae mensaje y el log quedaría vacío.
            print(f"[WhatsApp/Avisos] Atlas no redactó el aviso en {tope:.0f} s; va el de respaldo.")
            return respaldo
        except Exception as e:
            print(f"[WhatsApp/Avisos] Atlas no alcanzó a redactar el aviso ({e!r}); va el de respaldo.")
            return respaldo
        if not resp or not resp.get("success"):
            detalle = str(resp.get("error"))[:120] if resp else "sin respuesta"
            print(f"[WhatsApp/Avisos] Atlas no pudo redactar el aviso ({detalle}); va el de respaldo.")
            return respaldo
        # `finish_reason` manda: `length` = sin tokens, `content_filter` = filtro; otro valor
        # se manda. Sin él, `completion_tokens` (incluye el pensamiento).
        uso = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
        try:
            gastados = int(uso.get("completion_tokens") or 0)
        except (TypeError, ValueError):
            gastados = 0
        try:
            pensados = None if uso.get("reasoning_tokens") is None else int(uso.get("reasoning_tokens"))
        except (TypeError, ValueError):
            pensados = None
        de_pensar = f", {pensados} de ellos pensando" if pensados is not None else ""
        fin = resp.get("finish_reason")
        if fin:
            if fin in ("length", "content_filter"):
                motivo = "llegó al tope de tokens" if fin == "length" else "lo cortó un filtro de seguridad"
                print(f"[WhatsApp/Avisos] El aviso no salió entero ({motivo}: finish_reason={fin}, {gastados} "
                      f"tokens gastados{de_pensar}); va el de respaldo.")
                return respaldo
        elif gastados >= _CORTADO_DESDE:
            print(f"[WhatsApp/Avisos] El aviso llegó al tope ({gastados} de {_TOPE_DEL_AVISO} tokens{de_pensar}; el "
                  f"proveedor no dice por qué paró) y puede ir cortado; va el de respaldo.")
            return respaldo
        datos = resp.get("data")
        texto = (datos.get("response") if isinstance(datos, dict) else None) \
            or (datos if isinstance(datos, str) else None)
        # `limpiar_texto_para_whatsapp` se mantiene aunque no haya sobre: un modelo puede envolver
        # la respuesta en un bloque de código por su cuenta.
        return limpiar_texto_para_whatsapp(str(texto or "")) or respaldo
