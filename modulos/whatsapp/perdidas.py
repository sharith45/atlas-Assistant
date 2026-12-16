# -*- coding: utf-8 -*-
"""Detecta las llamadas perdidas de WhatsApp y decide si se devuelven.

Evento: {"t": "perdida", "de": ..., "callId": ..., "motivo": ..., "hace_seg": N}
"""
import asyncio
import time
from typing import Optional

from modulos.whatsapp import agenda, almacen

# Si Atlas devuelve las llamadas perdidas. Apagado: solo se anotan y se avisa.
def _encendido() -> bool:
    from modulos.whatsapp.rutas import leer_del_env
    return (leer_del_env("ATLAS_DEVOLVER_PERDIDAS") or "1").strip() not in ("0", "no", "off")


def _numero(clave: str, defecto: float) -> float:
    from modulos.whatsapp.rutas import leer_del_env
    try:
        return float(leer_del_env(clave) or defecto)
    except (TypeError, ValueError):
        return defecto


# Motivos que no son una llamada perdida.
NO_SON_PERDIDA = ("accepted_elsewhere", "rejected", "reject", "declined")

# Caducidad de la marca de `dejamos_sonar`, en segundos: la pérdida llega en segundos
# y 300 s cubren una reconexión. Si no llega, la marca caduca sola.
SEGUNDOS_DE_LA_MARCA_DE_DEJADA_SONAR = 300.0

# Segundos que se recuerda cada `callId` despachado.
# Evita anotar dos veces la pérdida que WhatsApp repite.
# Un día son 24 `ATLAS_PERDIDA_EDAD_MAX`.
SEGUNDOS_QUE_SE_RECUERDA_UNA_PERDIDA = 86400.0


# Texto que se dice al devolver la llamada si nadie contesta.
def recado(nombre_del_usuario: str) -> str:
    return (f"Hola, soy Atlas, la asistente de {nombre_del_usuario}. "
            f"Vi que llamaste y te devolví la llamada, pero no te encontré. "
            f"Escríbeme por aquí y te leo.")


class Perdidas:
    """Lleva la cuenta de lo que se perdió y decide qué hacer con ello."""

    def __init__(self, router):
        self.router = router
        # `callId` ya vistos, con su hora. Evitan devolver dos veces una pérdida.
        # Se podan con `SEGUNDOS_QUE_SE_RECUERDA_UNA_PERDIDA` (ver `_podar`).
        self.vistas: dict = {}
        # Cuándo se devolvió por última vez la llamada a cada persona. Se poda con
        # `_podar`.
        self.devueltas: dict = {}
        self.cuantas_devueltas = 0
        # Llamadas sin coger por persona; las lee `router._avisar_que_esta_sonando`.
        # Se indexa con `_clave`: el JID de la pérdida y el del timbre difieren.
        self.sin_atender: dict = {}
        # Cuándo fue la última pérdida de cada persona (con `_clave`). Una llamada
        # atendida antes de esa pérdida no cierra la cuenta; ver `anotar`.
        self.ultima_perdida: dict = {}
        # A quién se dejó sonar a propósito, y cuándo. Lo apunta el router con `dejamos_sonar`.
        # Sirve para distinguir esa pérdida de una cualquiera.
        self.dejadas_sonar: dict = {}
        # A quién se le está devolviendo la llamada ahora mismo, y si contestó.
        # Decide si hay que dejarle el recado escrito.
        self.esperando = ""
        self.contestaron = False

    # Eventos entrantes

    def anotar(self, evento: dict) -> Optional[str]:
        """Registra una llamada perdida. Devuelve por qué no se devuelve, o None si sí.

        Una pérdida real se anota siempre, aunque no se devuelva.
        Lo que está en `NO_SON_PERDIDA` no se anota como pérdida.
        """
        chat = (evento.get("de") or "").strip()
        call_id = (evento.get("callId") or "").strip()
        motivo = (evento.get("motivo") or "").strip()
        hace = float(evento.get("hace_seg") or 0)
        if not chat:
            return "sin remitente"

        # Se poda aquí porque `anotar` es la única entrada al registro (ver `_podar`).
        self._podar()

        if call_id and call_id in self.vistas:
            return "repetida"
        if call_id:
            self.vistas[call_id] = time.time()

        # Un contacto bloqueado se descarta sin anotar la llamada: anotada, dejaría el chat
        # esperando respuesta. No cuenta para el susurro de llamadas.
        if almacen.esta_bloqueado(chat):
            return "está bloqueado: no se le devuelve ni se le escribe"

        quien = _quien(chat)
        cuando = _describir(hace)

        # Atendidas en otro dispositivo o rechazadas a propósito no son pérdidas.
        # Se descartan sin anotar: el chat quedaría esperando respuesta.
        if motivo in NO_SON_PERDIDA:
            if (motivo == "accepted_elsewhere"
                    and time.time() - hace >= self.__dict__.get("ultima_perdida", {}).get(_clave(chat), 0)):
                # Una atendida en otro dispositivo cierra lo pendiente, salvo las rechazadas y las
                # anteriores a la última pérdida: WhatsApp repite las terminadas.
                self.atendida(chat)
            print(f"[WhatsApp] Llamada de {quien} ({cuando}, {motivo}): "
                  f"no quedó sin coger, no se anota como perdida.")
            return f"no es una perdida ({motivo})"

        # Queda en la conversación como un turno más, igual que las llamadas habladas
        # (`(llamada)` en el historial), para que Atlas sepa que la llamaron.
        almacen.anotar_mensaje(chat, almacen.AUTOR_CONTACTO,
                               f"(llamada perdida) te llamó {cuando}")
        print(f"[WhatsApp] Llamada perdida de {quien} ({cuando}"
              f"{', ' + motivo if motivo else ''}).")

        # Cuenta por persona con la misma `_clave` que la lectura. Tras descartar las no pérdidas y
        # antes de la guarda de modo personal, que la dejaría muda.
        self.sin_atender[_clave(chat)] = self.cuantas_sin_atender(chat) + 1
        ultimas = self.__dict__.setdefault("ultima_perdida", {})
        ultimas[_clave(chat)] = max(ultimas.get(_clave(chat), 0), time.time() - hace)

        # En modo personal Atlas no devuelve llamadas: no administra este WhatsApp.
        # Es el único freno de la devolución; las pérdidas no pasan por `atender()`.
        from modulos.whatsapp import configuracion
        if configuracion.modo() == "personal":
            return "modo personal: Atlas no administra este WhatsApp"

        # No se devuelve la llamada que se dejó sonar a propósito; la siguiente sí se coge.
        # La pérdida igual se anota y cuenta en `sin_atender`.
        if self._la_dejamos_sonar(chat):
            return "la dejé sonar a propósito -- la siguiente suya la cojo yo"

        if not _encendido():
            return "devolver perdidas está apagado en el .env"

        tope_edad = _numero("ATLAS_PERDIDA_EDAD_MAX", 3600)
        if hace > tope_edad:
            return f"demasiado vieja ({_describir(hace)})"

        tope = _numero("ATLAS_PERDIDA_TOPE", 3)
        if self.cuantas_devueltas >= tope:
            return f"ya se devolvieron {int(tope)} en este arranque"

        antes = self.devueltas.get(chat, 0)
        espera_entre = _numero("ATLAS_PERDIDA_ESPERA_ENTRE", 1800)
        if antes and (time.time() - antes) < espera_entre:
            return "ya se le devolvió hace poco"

        return None

    def cuantas_sin_atender(self, chat: str) -> int:
        """Cuenta las llamadas de `chat` que quedaron sin coger. No incluye la que está sonando.

        La búsqueda usa `_clave`: el timbre trae sufijo de dispositivo; sin normalizar,
        la cuenta sería siempre 0.
        """
        return int(self.sin_atender.get(_clave(chat), 0))

    def atendida(self, chat: str) -> None:
        """Pone a cero la cuenta de llamadas sin atender de `chat` al hablar con ella.

        Se cuenta lo pendiente, no el historial. Usa `_clave`: sin normalizar, el `pop`
        no encuentra nada y la cuenta nunca se cerraría.
        """
        self.sin_atender.pop(_clave(chat), None)

    def dejamos_sonar(self, chat: str) -> None:
        """Marca que Atlas dejó sonar a propósito la llamada de `chat`.

        Sin la marca, `anotar` devolvería esa pérdida sola. En modo personal no hace falta:
        la guarda de `anotar` corta primero.
        """
        from modulos.whatsapp import configuracion
        if configuracion.modo() == "personal":
            return
        clave = _clave(chat)
        if clave:
            self.dejadas_sonar[clave] = time.time()

    async def devolver(self, evento: dict) -> None:
        """Espera un poco, llama y, si no contestan, escribe.

        La espera es deliberada: quien acaba de llamar suele volver a intentarlo enseguida.
        Si escribe durante la espera, ya no hace falta llamar.
        """
        chat = evento["de"]
        quien = _quien(chat)
        espera = _numero("ATLAS_PERDIDA_ESPERA", 60)
        print(f"[WhatsApp] Devolveré la llamada a {quien} en {int(espera)}s.")

        # Lee la marca antes de esperar, no restando la espera: anotar la pérdida mueve
        # el último mensaje y parecería que el contacto escribió.
        ya_sabido = self._marca(chat)
        await asyncio.sleep(espera)

        # Tras la espera, mirar el bloqueo aparte: bloquear no cambia la marca del chat.
        if almacen.esta_bloqueado(chat):
            print(f"[WhatsApp] {quien} quedó bloqueado mientras se esperaba; no se le devuelve.")
            return

        if self._marca(chat) > ya_sabido:
            print(f"[WhatsApp] {quien} escribió mientras tanto; no hace falta llamar.")
            return

        # Línea de voz única: si está ocupada, se espera `ATLAS_PERDIDA_ESPERA_VOZ`.
        # Luego se revisan bloqueo y mensajes; si sigue ocupada, no se llama.
        if getattr(self.router, "_llamada_en_curso", None) is not None:
            hasta = time.monotonic() + _numero("ATLAS_PERDIDA_ESPERA_VOZ", 600)
            while getattr(self.router, "_llamada_en_curso", None) is not None and time.monotonic() < hasta:
                await asyncio.sleep(0.25)
            if getattr(self.router, "_llamada_en_curso", None) is not None:
                print(f"[WhatsApp] La línea siguió ocupada con otra llamada: no le devuelvo la llamada a "
                      f"{quien}, ni le escribo que se la devolví.")
                return
            if almacen.esta_bloqueado(chat):
                print(f"[WhatsApp] {quien} quedó bloqueado mientras se esperaba; no se le devuelve.")
                return
            if self._marca(chat) > ya_sabido:
                print(f"[WhatsApp] {quien} escribió mientras tanto; no hace falta llamar.")
                return

        self.devueltas[chat] = time.time()
        self.cuantas_devueltas += 1
        self.esperando, self.contestaron = chat, False
        if not self.router.llamar_a(chat):
            self.esperando = ""
            await self._escribirle(chat, quien)

    def contestó(self) -> None:
        """Descolgaron la llamada que devolvimos."""
        if self.esperando:
            self.contestaron = True

    async def al_colgar(self) -> None:
        """Cierra la llamada devuelta; si nadie la cogió, deja el recado por escrito.

        Solo aplica a las llamadas que Atlas devolvió: una llamada normal que se corta
        no deja recado.
        """
        chat, contesto = self.esperando, self.contestaron
        self.esperando, self.contestaron = "", False
        if not chat or contesto:
            return
        quien = _quien(chat)
        await self._escribirle(chat, quien)

    async def _escribirle(self, chat: str, quien: str) -> None:
        from modulos.whatsapp.avisos import nombre_del_usuario
        # Misma regla que `anotar()`: a un contacto bloqueado no se le escribe.
        # Por aquí pasan `devolver` y `al_colgar`, y el bloqueo puede llegar entre ambos.
        if almacen.esta_bloqueado(chat):
            print(f"[WhatsApp] {quien} está bloqueado; no se le deja el recado.")
            return
        puente = getattr(self.router, "puente", None)
        if puente is None:
            print(f"[WhatsApp] No pude escribirle a {quien}: no hay canal.")
            return
        texto = recado(nombre_del_usuario())
        # `send_text` puede dar None (salió sin acuse) y eso cuenta como enviado.
        # Igual que `agente._enviar_con_reintentos`: solo False es fallo.
        if (await puente.send_text(chat, texto)) is not False:
            almacen.anotar_mensaje(chat, almacen.AUTOR_ATLAS, texto)
            print(f"[WhatsApp] No contestó {quien}; le dejé el recado por escrito.")
        else:
            print(f"[WhatsApp] No contestó {quien} y el recado tampoco salió.")

    # Ayudas

    def _la_dejamos_sonar(self, chat: str) -> bool:
        """Indica si esta pérdida es una de las que Atlas dejó sonar a propósito.

        Consume la marca al leerla: salta solo esa llamada. También elimina las caducadas.
        """
        ahora = time.time()
        for quien, cuando in list(self.dejadas_sonar.items()):
            if (ahora - cuando) >= SEGUNDOS_DE_LA_MARCA_DE_DEJADA_SONAR:
                del self.dejadas_sonar[quien]
        return self.dejadas_sonar.pop(_clave(chat), None) is not None

    def _podar(self) -> None:
        """Elimina lo que no cambia ninguna decisión.

        Se podan los `callId` según `SEGUNDOS_QUE_SE_RECUERDA_UNA_PERDIDA`; las
        devoluciones, según `ATLAS_PERDIDA_ESPERA_ENTRE`. `sin_atender` lo cierra `atendida`.
        """
        ahora = time.time()
        for call_id, cuando in list(self.vistas.items()):
            if (ahora - cuando) >= SEGUNDOS_QUE_SE_RECUERDA_UNA_PERDIDA:
                del self.vistas[call_id]
        espera_entre = _numero("ATLAS_PERDIDA_ESPERA_ENTRE", 1800)
        for quien, cuando in list(self.devueltas.items()):
            if (ahora - cuando) >= espera_entre:
                del self.devueltas[quien]

    def _marca(self, chat: str) -> float:
        """Devuelve el instante del último mensaje del chat en el registro.

        Es un momento, no un intervalo: quien lo compare decide el margen.
        """
        try:
            chats = almacen.chats() or {}
            ficha = chats.get(chat) or {}
            return float(ficha.get("ultimo_ts") or 0)
        except Exception:
            return 0.0


def _clave(chat: str) -> str:
    """Clave de una persona entre timbre y pérdida: solo dígitos.

    El motor puede traer el JID en campos distintos; esta clave los iguala.
    Si no coinciden, el motor debe mandar el mismo campo en ambos sitios.
    """
    return agenda.identificador_base(chat) or (chat or "").strip()


def _quien(chat: str) -> str:
    """Nombre de quien llamó, para el registro. Nunca muestra los dígitos de un `@lid`
    como número.

    Si falla, la pérdida se anota igual. Se importa dentro de la función porque
    `router` importa este módulo.
    """
    try:
        from modulos.whatsapp.router import _nombre_para_marcar
        return _nombre_para_marcar(chat, almacen.telefono_de(chat))
    except Exception:
        return almacen.nombre_de(chat) or "esa persona"


def _describir(segundos: float) -> str:
    """"hace 3 minutos", en cristiano."""
    s = int(max(0, segundos))
    if s < 60:
        return "hace un momento"
    if s < 3600:
        return f"hace {s // 60} min"
    if s < 86400:
        return f"hace {s // 3600} h"
    return f"hace {s // 86400} día(s)"
