# -*- coding: utf-8 -*-
"""Llamadas de voz de WhatsApp: la conversación del chat, pero con voz.

El motor de audio está en servidor/ (Go); este módulo decide qué decir, en PCM.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
import unicodedata
from typing import Optional

from modulos.whatsapp.rutas import servidor_bin

AQUI = os.path.dirname(os.path.abspath(__file__))
# Motor de llamadas: `servidor/`, en Go puro, sobre meowcaller.
def _binario_del_motor() -> str:
    return servidor_bin()


PUENTE = _binario_del_motor()

# Turnos del chat que pasan a la llamada (almacen.TOPE_HISTORIAL, quince).
# Por teléfono pesa más la continuidad.
TURNOS_DE_CONTEXTO = 15

# Recordatorio pegado a lo último que dijo quien llama: el modelo atiende más a lo último.
# `ATLAS_LLAMADA_RECORDATORIO=0` lo quita.
RECORDATORIO = (os.getenv("ATLAS_LLAMADA_RECORDATORIO") or "1") not in ("0", "no")
RECORDATORIO_TEXTO = "(Es una llamada: contesta breve y natural, como se habla.)"


def normalizar_palabras(texto: str) -> str:
    """Devuelve las palabras en minúscula, sin tildes ni puntuación.

    El reconocedor manda así sus parciales y su final: comparar debe hacerse con esta forma.
    """
    sin_tildes = unicodedata.normalize("NFKD", (texto or "").lower())
    sin_tildes = "".join(c for c in sin_tildes if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", sin_tildes))

# El oído es `core/oido.py` (ver `_ComoSeOye` y `revisar`).
# Las constantes del núcleo las lee `llamadas_nucleo.py`.
from core import oido as _oido           # noqa: E402


# No añadir `disable_thinking`: fuera de NIM el esfuerzo se fuerza a `None` en
# `api_client._chat_completion_raw`, y Gemini da 400 si lo recibe.

#: Un `\` suelto o un `\uXX` a medias al final del trozo: hay que esperar.
_ESCAPE_A_MEDIAS = re.compile(r"\\(u[0-9a-fA-F]{0,3})?$")


def _cierre_de_cadena(s: str) -> int:
    """Dónde acaba la cadena JSON: la primera `"` que no venga escapada."""
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return i
        i += 1
    return -1


class _VozDelSobre:
    """Saca `response` del sobre JSON según llega, para no leer el JSON en voz alta.
    Solo `response` se dice; `urgente` y `para_el_usuario` son notas internas.

    Si llega texto normal, pasa tal cual.
    """

    def __init__(self):
        self._crudo = ""
        self._pendiente = ""
        self._estado = "mirando"     # mirando | dentro | plano | hecho
        self.hubo_texto = False

    def comer(self, trozo: str) -> str:
        self._crudo += trozo
        if self._estado == "mirando":
            self._mirar()
        elif self._estado in ("dentro", "plano"):
            self._pendiente += trozo
        salida = self._soltar()
        if salida:
            self.hubo_texto = True
        return salida

    def resto(self) -> str:
        """Lo que quede al cerrarse el grifo (respuesta cortada a media frase)."""
        if self._estado == "mirando":
            self._estado = "plano"
            self._pendiente = self._crudo
        if self._estado not in ("dentro", "plano"):
            return ""
        crudo, self._pendiente = self._pendiente, ""
        self._estado = "hecho"
        salida = _decodificar_cadena(crudo) if crudo else ""
        if salida:
            self.hubo_texto = True
        return salida

    def _mirar(self) -> None:
        """Decide si la respuesta es un sobre JSON o texto y, en el sobre, si ya llegó `response`.
        """
        marca = re.search(r'"response"\s*:\s*"', self._crudo)
        if marca:
            self._estado = "dentro"
            self._pendiente = self._crudo[marca.end():]
            return
        cabeza = self._crudo.lstrip()
        if not cabeza:
            return
        if cabeza[0] in "`{":
            return  # parece sobre: esperar al campo
        # Por teléfono no hay sobre JSON (ver `POR_TELEFONO`): en cuanto el primer carácter no abre
        # uno, es texto y se dice sin esperar.
        self._estado = "plano"
        self._pendiente = self._crudo

    def _soltar(self) -> str:
        if self._estado == "plano":
            salida, self._pendiente = self._pendiente, ""
            return salida
        if self._estado != "dentro":
            return ""
        fin = _cierre_de_cadena(self._pendiente)
        if fin >= 0:
            crudo, self._pendiente = self._pendiente[:fin], ""
            self._estado = "hecho"
            return _decodificar_cadena(crudo)
        # Nada de cortar por la mitad de un `\uXXXX`: se espera al resto.
        m = _ESCAPE_A_MEDIAS.search(self._pendiente)
        corte = m.start() if m else len(self._pendiente)
        crudo, self._pendiente = self._pendiente[:corte], self._pendiente[corte:]
        return _decodificar_cadena(crudo)


def _decodificar_cadena(crudo: str) -> str:
    """El cuerpo de una cadena JSON -> el texto que se dice."""
    if not crudo:
        return ""
    try:
        return json.loads('"' + crudo + '"')
    except Exception:
        return crudo


# Marca `[COLGAR]` completa, sin distinguir mayúsculas ni espacios de más (ver `depurar`).
_ETIQUETA_AL_EMPEZAR = re.compile(r"^\(\s*llamada[^)]*\)\s*", re.IGNORECASE)

_MARCA_COLGAR = "[colgar]"

# Recado para el dueño, `[RECADO: ...]`, en texto plano. No se dice: `_separar_el_colgar`
# lo quita y `_pensar` lo recoge; casa también sin `]`.
_MARCA_RECADO = "[recado:"
_RECADO = re.compile(r"\[\s*RECADO\s*:\s*([^\]]*)(\]|$)", re.IGNORECASE)


def _puede_ser_media_marca(texto: str) -> int:
    """Caracteres del final a retener por si son marca a medias; 0 si no hay duda.

    El modelo parte las marcas en trozos (`[COL` y `GAR]`): se retiene hasta ver lo que
    sigue. `[RECADO: ...]` va entero, sin tope.
    """
    corchete = texto.rfind("[")
    if corchete < 0:
        return 0
    resto = texto[corchete:]
    if "]" in resto:
        # Si ya hay `]`, la marca está cerrada: `_separar_el_colgar` la quita y avisa de la
        # despedida. Lo que quede es texto y no se retiene.
        return 0
    comparable = "".join(resto.lower().split())
    if comparable.startswith(_MARCA_RECADO) or _MARCA_RECADO.startswith(comparable):
        return len(resto)
    if len(resto) > len(_MARCA_COLGAR) + 4:      # con margen para los espacios
        return 0  # más larga que la marca: no es
    return len(resto) if _MARCA_COLGAR.startswith(comparable) else 0


# Cabeza: qué contesta, y con qué contexto.

class _ComoSeOye:
    """Solo para el log: nombra el reconocedor que oye.

    Un mismo endpoint sirve varios modelos: la llamada usa `phone_call` (ver `core/oido.py`).
    """
    ultimo_modelo = f"google-speech-api/{_oido.MODELO}"


def _sin_queja(tarea: asyncio.Future) -> None:
    """Recoge lo que acabó mal para que no salga como "never retrieved"."""
    if not tarea.cancelled():
        tarea.exception()


class Borrador:
    """Respuesta pensada antes de saber si toca decirla; el audio espera en cola a `confirmar`.

    Si el turno cambia, se descarta. El recado espera a `confirmar`; turnos y colgar los hace
    `responder`.
    """

    def __init__(self, cabeza: "CabezaDeLlamada", dijo: str, pendiente=(),
                 encima: bool = False):
        self.cabeza = cabeza
        self.dijo = dijo
        self.pendiente = list(pendiente)
        self.encima = encima
        # Conversación sobre la que se pensó (ver `_llave_de_contexto`).
        self.llave = cabeza._llave_de_contexto(self.pendiente)
        self.parada = asyncio.Event()
        self.confirmado = False
        # Lo que devolvió `_pensar` (cadena vacía si falló), al acabar el modelo.
        self.crudo = None
        # Lo que fue saliendo hacia la voz.
        self.lo_que_sono = ""
        self.se_despide = False
        self.hubo_texto = False
        self.hecho = False
        # Lo oído, si la cortaron a media respuesta (`cortar`).
        self.cortado = None
        # Texto del último trozo que salió por `sonar`.
        self.texto_del_ultimo = ""
        self.t0 = time.perf_counter()
        self.t_1er_token = None
        self.t_pensado = None
        self.t_1a_voz = None
        self._audio: asyncio.Queue = asyncio.Queue()
        self._recados: list = []
        self._tarea = asyncio.ensure_future(self._generar())
        self._tarea.add_done_callback(_sin_queja)

    # Validez del borrador.

    def mismo_texto(self, texto: str) -> bool:
        return normalizar_palabras(texto) == normalizar_palabras(self.dijo)

    @property
    def fallido(self) -> bool:
        """Acabó sin nada que decir. No se usa: se pregunta otra vez."""
        return self.hecho and not self.texto_para_apuntar()

    def vale_para(self, texto: str) -> bool:
        return (self.mismo_texto(texto) and not self.parada.is_set()
                and not self.fallido
                and self.llave == self.cabeza._llave_de_contexto())

    @property
    def texto_listo(self) -> bool:
        """Indica si ya se sabe lo que se apuntará: texto acabado, o todo lo dicho sonó ya."""
        return self.crudo is not None and (bool(self.crudo) or self.hecho)

    def texto_para_apuntar(self) -> str:
        """Texto que queda en la conversación como dicho por Atlas: el que devuelve `_pensar`.

        Lo que sonó se apunta aunque `_pensar` devuelva vacío. Sin la etiqueta `(llamada)`,
        que el modelo imitaría.
        """
        texto, _ = self.cabeza._separar_el_colgar(self.crudo or "", al_final=True)
        if not texto and self.lo_que_sono.strip():
            texto = " ".join(self.lo_que_sono.split())
        return _ETIQUETA_AL_EMPEZAR.sub("", texto.lstrip(), count=1).lstrip()

    # Decisiones del núcleo.

    def confirmar(self) -> None:
        """Confirma la respuesta que va a sonar y suelta los recados guardados."""
        self.confirmado = True
        recados, self._recados = self._recados, []
        for recado in recados:
            self.cabeza._entregar_recado(recado)

    def descartar(self, motivo: str) -> None:
        """Para todo, modelo incluido, sin que suene nada."""
        self.parada.set()
        if not self._tarea.done():
            self._tarea.cancel()
        from modulos.whatsapp import depuracion
        depuracion.log(f"  [llamada] respuesta adelantada tirada ({motivo}): "
                       f"\"{self.dijo[:60]}\"")

    def cortar(self, lo_oido: str) -> None:
        """Corta la salida al hablar alguien encima; no sale ni un trozo más.
        La conversación guarda `lo_oido`, lo que llegó a sonar.
        """
        self.cortado = lo_oido
        self.parada.set()

    def _recado(self, recado: dict) -> None:
        if self.confirmado:
            self.cabeza._entregar_recado(recado)
        else:
            self._recados.append(recado)

    async def sonar(self):
        """Emite el audio en orden, según va estando listo. Solo tras `confirmar`."""
        while True:
            par = await self._audio.get()
            if par is None:
                return
            pcm, self.texto_del_ultimo = par
            yield pcm

    async def _generar(self) -> None:
        try:
            await self._pensar_y_decir()
        finally:
            self.hecho = True
            self._audio.put_nowait(None)  # cierra la cola aunque falle

    async def _pensar_y_decir(self) -> None:
        cabeza = self.cabeza
        del_modelo: asyncio.Queue = asyncio.Queue()
        sobre = _VozDelSobre()

        async def al_texto(trozo: str):
            await del_modelo.put(trozo)

        async def pensar():
            try:
                return await cabeza._pensar(
                    self.dijo, al_texto, al_recado=self._recado,
                    pendiente=self.pendiente, encima=self.encima, adelantada=True)
            finally:
                await del_modelo.put(None)  # cierra la cola aunque falle

        def apuntar_lo_pensado(tarea: asyncio.Future) -> None:
            # Apunta el texto en cuanto el modelo acaba, sin esperar a la voz: así la respuesta
            # puede adelantarse (ver `texto_listo`).
            if self.crudo is None:
                self.t_pensado = time.perf_counter()
                self.crudo = ("" if tarea.cancelled() or tarea.exception()
                              else (tarea.result() or ""))

        pensando = asyncio.ensure_future(pensar())
        pensando.add_done_callback(apuntar_lo_pensado)

        async def fragmentos():
            """Texto del modelo sin la marca de colgar, quitada antes de la voz.

            El modelo la escribe en trozos (`[COL` y `GAR]`): lo que parece media marca se
            retiene hasta ver el resto.
            """
            retenido = ""
            sin_estrenar = True  # todavía no ha salido texto

            def depurar(bruto: str):
                """Sobre JSON fuera, marca de colgar fuera. Lo que quede se dice."""
                nonlocal retenido, sin_estrenar
                if not bruto:
                    return ""
                retenido, marca = cabeza._separar_el_colgar(retenido + bruto)
                self.se_despide = self.se_despide or marca
                guardar = _puede_ser_media_marca(retenido)
                if guardar:
                    salida, retenido = retenido[:-guardar], retenido[-guardar:]
                else:
                    salida, retenido = retenido, ""

                # No se dice `(llamada)`: el modelo la copia al empezar. Solo se quita al inicio;
                # en mitad de frase es texto.
                if sin_estrenar and salida.strip():
                    limpia = _ETIQUETA_AL_EMPEZAR.sub("", salida.lstrip(), count=1)
                    if limpia != salida.lstrip():
                        salida = limpia.lstrip()
                    sin_estrenar = False
                return salida

            while True:
                trozo = await del_modelo.get()
                if trozo is None:
                    break
                if self.t_1er_token is None:
                    # El modelo empieza a escribir: aquí termina el tiempo de pensar.
                    self.t_1er_token = time.perf_counter()
                salida = depurar(sobre.comer(trozo))
                if salida:
                    self.lo_que_sono += salida
                    yield salida

            # Lo retenido al final no puede completarse: es marca o es texto que se dice.
            salida = depurar(sobre.resto())
            resto, marca = cabeza._separar_el_colgar(retenido + " ", al_final=True)
            self.se_despide = self.se_despide or marca
            final = " ".join((salida + " " + resto).split())
            if final:
                self.lo_que_sono += " " + final
                yield final

        del_trozo = [""]

        def al_trozo(texto: str) -> None:
            del_trozo[0] = texto

        try:
            async for pcm in cabeza.voz.decir_en_trozos(fragmentos(), self.parada,
                                                        al_trozo):
                if self.t_1a_voz is None:
                    self.t_1a_voz = time.perf_counter()
                self._audio.put_nowait((pcm, del_trozo[0]))
        except Exception as e:
            # Recoge el error de la síntesis; lo que ya sonó se mantiene.
            print(f"[Llamada] la síntesis se cortó a medio audio: "
                  f"{type(e).__name__}: {e}")
        finally:
            # Que el modelo no quede suelto si esto se corta.
            if not pensando.done():
                pensando.cancel()
            try:
                await pensando
            except (asyncio.CancelledError, Exception):
                pass
            apuntar_lo_pensado(pensando)
            self.hubo_texto = sobre.hubo_texto

        # Red de seguridad: si el modelo contestó sin texto que el extractor sepa leer,
        # se dice la respuesta de una vez para no dejar la llamada muda.
        texto = self.texto_para_apuntar()
        if (texto and not sobre.hubo_texto and self.t_1a_voz is None
                and not self.parada.is_set()):
            try:
                pcm = await cabeza.voz.decir(texto)
                if pcm and not self.parada.is_set():
                    self.t_1a_voz = time.perf_counter()
                    self._audio.put_nowait((pcm, texto))
            except Exception as e:
                print(f"  [!] no se pudo sintetizar la respuesta: {e}")


class CabezaDeLlamada:
    """Decide qué dice Atlas en una llamada, con el historial del chat cargado.

    No reimplementa razonamiento ni voz: usa los turnos del chat y el mismo modelo.
    La voz la pone `core/voice.py`.
    """

    def __init__(self, chat_id: str = "", nombre_contacto: str = "",
                 encargo: str = "", devuelta: bool = False,
                 pedida: bool = False, intento: int = 0):
        self.chat_id = chat_id
        self.nombre = nombre_contacto or "quien llama"
        # Encargo que Atlas da a quien llama; vacío en las demás llamadas.
        # Va al prompt (`instrucciones`), no a `turnos`: `entra` recarga el historial.
        self.encargo = encargo or ""
        # Atlas devuelve la llamada a quien acaba de colgar, por encargo.
        # Cambia el texto que recibe el modelo (`POR_DEVUELTA` en vez de `POR_ENCARGO`).
        self.devuelta = bool(devuelta)
        # `pedida`: Atlas llama para dar `encargo`. `intento` cuenta las llamadas del recado.
        # `te_llama` y `recado_abierto` los pone el router.
        self.pedida = bool(pedida)
        self.intento = int(intento or 0)
        self.te_llama = False
        self.recado_abierto = ""
        # Cómo acabó la anterior llamada del recado («la rechazó», «sonó y no contestó»…),
        # para `POR_PEDIDA_OTRA_VEZ`. Lo pone el router; vacío si no se sabe.
        self.la_anterior = ""
        self.turnos: list = []
        self.ultimo_oido = ""
        # Lo último que dijo Atlas. Nace vacío: `Atendedora.contestar_a_lo_oido` lo lee
        # aunque `responder()` falle antes de asignarlo (si no: `AttributeError`).
        self.ultimo_dicho = ""
        # El otro tiene el micrófono cerrado. Lo marca WhatsApp (`mute_v2`), no el
        # nivel de audio. Ver `anotar_mute`.
        self.otro_en_mute = False
        self.demora_pensar = 0.0
        self.sin_precocinar: list = []   # frases que Edge TTS no adelantó
        # Resumen de la llamada: saludo, voz, lo dicho sin contestar y duración.
        # La Atendedora lo pone al colgar (`_dejar_el_parte`) y lo lee el diario.
        self.parte = None
        # Lo que hay que contarle al usuario de la llamada. Se llena en `_pensar` con
        # `para_el_usuario` del modelo.
        self.recados: list = []
        # Si el router pone aquí una función, el recado se entrega en el acto, para poder
        # preguntar en mitad de la llamada.
        self.al_recado = None
        # Colgar lo hace el router, que tiene el puente. Aquí solo se decide cuándo: es algo
        # que el modelo puede juzgar y un cronómetro no.
        self.colgar_ahora = None
        # Temporizador del colgar de una despedida mientras suena. Se guarda para
        # cancelarlo (ver `_colgar_cuando_se_oiga`).
        self._cuelgue = None
        #: Cuántas veces ha esperado ya el colgar a que alguien termine.
        self._esperas_del_colgar = 0
        # Si ya se pidió el recado en esta llamada (`AVISO_SIN_RECADO`). Se pide una sola vez:
        # el juez compara palabras y el modelo las reformula.
        self._recado_pedido = False
        #: Si el núcleo pone aquí una función, el colgar le pregunta si hay
        #: alguien a media frase antes de cortar.
        self.aun_hay_palabras = None
        self._saliente = False           # ¿la llamada la hacemos nosotros?
        self._voz = None
        # El núcleo pregunta por `cerebro.oido.ultimo_modelo` para el log.
        self.oido = _ComoSeOye()
        # El prompt de la llamada, armado una sola vez (`instrucciones`).
        self._instrucciones = None
        #: La respuesta confirmada que está sonando o por sonar. El núcleo la
        #: mira para saber qué se va oyendo, y la corta si le hablan encima.
        self.en_curso = None
        #: Para el parte del núcleo: cuándo salió la primera voz, y cuánto se
        #: adelantó la respuesta (0 si no se adelantó).
        self.demora_1a_voz = 0.0
        self.adelanto = 0.0
        # Si el núcleo pone aquí una corrutina, `responder` la espera antes de apuntar nada,
        # hasta que la respuesta se oiga o se corte.
        self.hasta_que_suene = None

    # Contexto

    def cargar_historial(self) -> int:
        """Trae la conversación escrita del contacto y devuelve el número de turnos.

        Sin `chat_id` la llamada empieza en blanco. Cada `entra`/`llamando` recarga el
        historial y descarta el prompt anterior.
        """
        self._instrucciones = None
        if not self.chat_id:
            return 0
        try:
            from modulos.whatsapp import agente
            turnos = agente._turnos_del_chat(self.chat_id, self.nombre)
        except Exception:
            return 0
        self.turnos = list(turnos[-TURNOS_DE_CONTEXTO:])
        return len(self.turnos)

    def instrucciones(self) -> str:
        """Prompt de la llamada: el del chat más lo que cambia en una llamada; no se escribe aparte.

        Se arma al descolgar, con la hora al minuto: el principio no cambia y la caché se
        reaprovecha.
        """
        if self._instrucciones is not None:
            return self._instrucciones
        from core.prompt_manager import PromptManager
        from modulos.whatsapp import agente

        # Mismo prompt que el chat, armado como en `agente._redactar_y_enviar`.
        # La hora va sin segundos: con ellos cambiaría el prompt entero.
        prompt = PromptManager.get_whatsapp_contact_prompt(
            self.nombre, local_time_str=agente._hora_de_ahora()[:-3])
        base = prompt.get("content", "") if isinstance(prompt, dict) else str(prompt)
        # Por teléfono no se pide el sobre JSON. El prompt se corta en `## 6. FORMATO DE
        # RESPUESTA`:
        # si ese título cambia, el corte no hace nada.
        base = base.split("## 6. FORMATO DE RESPUESTA")[0].rstrip()
        # El nombre sale del `.env`, no va escrito aquí: este texto va al modelo,
        # y un nombre fijo nombraría a otra persona en otras instalaciones.
        from modulos.whatsapp.avisos import nombre_del_usuario
        aparte = chr(10) + chr(10)
        duenno = nombre_del_usuario()
        self._instrucciones = (base + aparte + POR_TELEFONO.format(
            contacto=self.nombre, duenno=duenno)).strip()
        # El encargo se añade al prompt solo en una llamada que se cogió por petición; sin encargo,
        # no cambia nada.
        encargo = (getattr(self, "encargo", "") or "").strip()
        if getattr(self, "devuelta", False):
            # Llamada de vuelta a quien acaba de colgar: se añade aunque `POR_TELEFONO` diga «te
            # llamó». Con o sin encargo, el modelo necesita el motivo.
            lo_que_le_dices = (POR_DEVUELTA_CON_ENCARGO if encargo else POR_DEVUELTA_SIN_ENCARGO)
            self._instrucciones += aparte + POR_DEVUELTA.format(
                contacto=self.nombre, duenno=duenno,
                encargo=lo_que_le_dices.format(contacto=self.nombre, duenno=duenno,
                                               encargo=encargo))
        elif getattr(self, "pedida", False) and encargo:
            # Llamada de un recado: la hizo Atlas o llama esa persona con el recado abierto.
            # No se dice «te llamó» ni «por petición»: se dice el encargo.
            plantilla = POR_PEDIDA_TE_LLAMA if getattr(self, "te_llama", False) else POR_PEDIDA
            intento = int(getattr(self, "intento", 0) or 0)
            anterior = " ".join(str(getattr(self, "la_anterior", "") or "").split())
            otra_vez = (POR_PEDIDA_OTRA_VEZ.format(
                contacto=self.nombre, intento=intento,
                anterior=f"Cómo acabó la anterior: {anterior}. " if anterior else "")
                        if intento >= 2 and not getattr(self, "te_llama", False) else "")
            self._instrucciones += aparte + plantilla.format(
                contacto=self.nombre, duenno=duenno, encargo=encargo, otra_vez=otra_vez).replace(
                aparte + aparte, aparte)
        elif encargo:
            self._instrucciones += aparte + POR_ENCARGO.format(
                contacto=self.nombre, duenno=duenno, encargo=encargo)
        return self._instrucciones

    def mensajes_para_el_modelo(self, lo_que_dijo: str, pendiente=(),
                                encima: bool = False) -> list:
        """Mensajes para el modelo: prompt de sistema, historial como turnos reales y lo que toca.

        `pendiente` son turnos ya dichos que aún no están en `turnos`; `encima` indica que
        le hablan encima.
        """
        if _es_aviso(lo_que_dijo):
            voz = lo_que_dijo
        else:
            voz = (f"{self.nombre} (por teléfono, en voz alta"
                   f"{', mientras tú hablabas' if encima else ''}): {lo_que_dijo}")
            if RECORDATORIO:
                voz += chr(10) + RECORDATORIO_TEXTO
        return ([{"role": "system", "content": self.instrucciones()}]
                + self.turnos + list(pendiente)
                + [{"role": "user", "content": voz}])

    # Hablar

    @property
    def voz(self):
        """Voz de Atlas en PCM para la llamada: `core/voice.py` suena por altavoces con pygame."""
        global _VOZ_COMPARTIDA
        if _VOZ_COMPARTIDA is None:
            from modulos.whatsapp.llamadas_voz import VozParaLlamada
            _VOZ_COMPARTIDA = VozParaLlamada()
        return _VOZ_COMPARTIDA

    @property
    def saludo(self) -> str:
        # Las llamadas que devuelven un recado usan el saludo de las salientes,
        # no el de las entrantes.
        la_buscabas = bool(getattr(self, "pedida", False) and getattr(self, "te_llama", False))
        return SALUDOS[bool(self._saliente) or la_buscabas]

    def disponible(self) -> tuple:
        ok, motivo = self.voz.disponible()
        if not ok:
            return False, motivo
        return _oido.disponible()

    async def preparar(self, saliente: bool = False, aviso=None) -> float:
        """Precalienta la voz y la primera pregunta al modelo. Devuelve lo que costó la voz.

        La voz va primero y en serie: en paralelo, Edge TTS encola y el saludo pasa de 6 s.
        Si algo falla, se sigue.
        """
        self._saliente = saliente
        self.cargar_historial()
        # Importa `scipy.signal` en un hilo, sin esperarlo. Si se pagara en la primera
        # síntesis, lo pagaría la llamada justo al entrar.
        self.voz.adelantar_remuestreo()

        frases = list(FRASES_FIJAS)
        if aviso:
            aviso(f"sintetizando {len(frases)} frases fijas, una a una...")

        t0 = time.perf_counter()
        self.sin_precocinar = []

        # Las frases van en serie: Edge TTS abre un WebSocket por frase y no admite varias a la
        # vez. En paralelo se pasa el tope de 6 s.
        for f in frases:
            if not await self.voz.precocinar(f):
                self.sin_precocinar.append(f)
        tarda_la_voz = time.perf_counter() - t0
        # Calienta el modelo al final, cuando la voz ya está guardada.
        try:
            await self._calentar_el_modelo(aviso)
        except Exception as e:
            print(f"  [!] no se pudo calentar el modelo: {e}")
        return tarda_la_voz

    async def _calentar_el_modelo(self, aviso=None) -> float:
        """Calienta el modelo antes de la llamada. Devuelve lo que costó (0.0 si ya estaba
        caliente).

        Solo la primera pregunta del proceso es lenta: se hace una vez por proceso, no por
        llamada.
        """
        global _MODELO_CALIENTE
        if _MODELO_CALIENTE:
            return 0.0
        _MODELO_CALIENTE = True  # Se marca antes de esperar, para que no entren dos a la vez.
        t0 = time.perf_counter()
        if aviso:
            aviso("calentando el modelo (la 1a pregunta del proceso es cara)...")
        try:
            api = self._cliente_del_modelo()
            # Pregunta corta y sin historial: lo que cuesta es abrir la conexión, no
            # generar. `bypass_tracker` evita que cuente en la cuenta de tokens del chat.
            await api.chat_completion(
                [{"role": "user", "content": "Responde solo: ok"}],
                parse_json=False, max_tokens=16,
                bypass_tracker=True, agent_source="whatsapp_contacts",
                voice_call=True)
        except Exception as e:
            # No se reintenta en cada llamada: si el modelo está caído, esperar otra vez
            # sería pagar la espera dos veces.
            print(f"  [!] el calentamiento del modelo falló ({e}); "
                  f"la primera respuesta de la llamada irá lenta.")
        tarda = time.perf_counter() - t0
        print(f"  [llamada] modelo caliente en {tarda:.1f}s "
              f"(sin esto, la primera pregunta de quien llame cuesta ~15 s)")
        return tarda

    def _cliente_del_modelo(self):
        """Cliente con el que Atlas piensa en la llamada, el mismo del agente de chats.

        Se crea con el rol `whatsapp_contacts`; sin rol caería en el modelo global.
        Calentar otro cliente no sirve.
        """
        from modulos.whatsapp import agente
        api = getattr(agente, "api_whatsapp_contacts", None)
        if api is not None:
            return api

        # Cliente de repuesto, creado una vez en la clase: en cada turno bloquea el bucle asyncio.
        #
        # El real lo crea `atlas.py`, no el módulo `agente`.
        api = getattr(CabezaDeLlamada, "_api_de_repuesto", None)
        if api is None:
            from core.api_client import NvidiaAPI
            api = NvidiaAPI(role="whatsapp_contacts")
            CabezaDeLlamada._api_de_repuesto = api
            print("  [!] las llamadas no encontraron el cliente de WhatsApp y "
                  "levantaron el suyo (deberia haberlo publicado `atlas.py`).")
        return api

    def saludo_pcm(self, saliente: bool = False) -> bytes:
        """Devuelve el saludo que toca, ya sintetizado.

        Primero se elige cuál y después se lee `self.saludo`: en orden inverso sonaría otro.
        """
        self._saliente = saliente
        return self.voz.precocinado(self.saludo) or b""

    def pcm_de(self, frase: str) -> bytes:
        """Devuelve el PCM de una frase precocinada, o vacío si no se pudo sintetizar."""
        return self.voz.precocinado(frase) or b""

    async def responder(self, dijo: str, borrador: Optional[Borrador] = None,
                        _pedido: tuple = ()):
        """Responde por teléfono por trozos, mientras el modelo escribe.

        Si `borrador` sirve para lo pedido, suena; si no, se descarta.

        `_pedido`: lo ya pedido, para el turno de más por `[COLGAR]` no válido.
        """
        if self._no_colgar():
            print("  [llamada] le hablaron encima de la despedida: no se cuelga")
        self.ultimo_oido = dijo
        self.ultimo_dicho = ""
        self.demora_pensar = 0.0
        self.demora_1a_voz = 0.0
        self.adelanto = 0.0
        if borrador is not None and not borrador.vale_para(dijo):
            borrador.descartar("cambió lo oído o la conversación")
            borrador = None
        b = borrador or Borrador(self, dijo)
        self.en_curso = b
        t_confirmado = time.perf_counter()
        b.confirmar()

        total = 0
        t_primer_pcm = None
        # `aviso`: (lo que falta, el turno de más ya pensándose), o None.
        aviso = None
        try:
            async for pcm in b.sonar():
                if t_primer_pcm is None:
                    t_primer_pcm = time.perf_counter()
                total += len(pcm)
                yield pcm
            await asyncio.wait({b._tarea})
            # Se piensa mientras suena la respuesta actual; pedirlo al acabar dejaría una pausa
            # muda. Si al final vale o la cortan, se descarta sin sonar.
            aviso = self._adelantar_el_aviso(dijo, b, _pedido)
            if self.hasta_que_suene is not None:
                # Se apunta en la conversación lo que ya se oyó: la voz se sintetiza segundos
                # antes de sonar.
                await self.hasta_que_suene()
        except BaseException:
            # Colgaron o falló: el turno de más no es para nadie.
            if aviso is not None:
                aviso[1].descartar("la respuesta no llegó al final")
            raise
        finally:
            if not b.hecho:
                b.parada.set()
                b._tarea.cancel()

            # El apunte va en el `finally` y es síncrono: cancelar no puede volverse una espera.
            # Los tiempos cuentan desde la confirmación de la pregunta.
            fin_de_pensar = b.t_1er_token or b.t_pensado or time.perf_counter()
            self.demora_pensar = max(0.0, fin_de_pensar - t_confirmado)
            if b.t_1a_voz is not None:
                self.demora_1a_voz = max(0.0, b.t_1a_voz - t_confirmado)
            if borrador is not None:
                self.adelanto = t_confirmado - b.t0

            texto = b.texto_para_apuntar()
            _, marca = self._separar_el_colgar(b.crudo or "", al_final=True)
            se_despide = b.se_despide or marca
            if texto and not b.crudo:
                print(f"  [llamada] el modelo se cortó, pero se dijeron "
                      f"{len(texto)} caracteres: se apuntan igual.")
            if b.cortado is not None:
                # Se apunta lo que se oyó; el resto de una voz cortada no llegó a nadie.
                # Una despedida cortada no cuelga: quien la corta quiere decir algo más.
                texto = f"{b.cortado.rstrip()}…" if b.cortado.strip() else ""
                se_despide = False
            self.ultimo_dicho = texto

            # Lo dicho por teléfono se añade a la conversación igual que lo escrito; si no,
            # el siguiente turno no recordaría lo que acaban de decir.
            self.turnos.extend(self._turnos_de_la_respuesta(dijo, texto))
            # Un aviso no lo dice nadie: en el historial del chat solo entra lo que dijo la
            # persona.
            suyo = "" if _es_aviso(dijo) else dijo
            if suyo or texto:
                self._dejar_constancia(suyo, texto)
        # Lo de aquí abajo solo se ejecuta si la respuesta llegó al final. Si se
        # canceló, `CancelledError` sigue subiendo y no se programa ningún colgar.
        falta_adelantada, adelantado = aviso if aviso is not None else ("", None)
        # Si se pidió despedirse y ya se despidió, el aviso pide contestar solo `[COLGAR]`.
        # Sin voz en este turno, la llamada no debe quedar abierta y muda.
        solo_la_marca = (not texto and se_despide and "despedida" in _pedido)
        if not (((texto and total) or solo_la_marca) and se_despide
                and self.colgar_ahora):
            # Sin texto no se cuelga aquí: sin voz, la red del núcleo (`PERDIDA`) actúa sola.
            # Sin despedida, sin voz o sin nadie que cuelgue, tampoco hay colgar.
            if adelantado is not None:
                adelantado.descartar("ya no cuelga: no hace falta otro turno")
            return
        # Cuenta lo que falta por sonar, no la duración total: buena parte del audio
        # ya se oyó. Contar el total dejaría la línea abierta y muda de más.
        ya_sonado = (time.perf_counter() - t_primer_pcm) if t_primer_pcm else 0.0

        # `[COLGAR]` lo pone el modelo; `_lo_que_falta_para_colgar` decide si vale.
        # Si no vale, se pide otro turno con un aviso que el otro no oye.
        falta, porque = self._lo_que_falta_para_colgar(dijo, texto)
        if falta != falta_adelantada and adelantado is not None:
            adelantado.descartar("al final faltaba otra cosa")
            adelantado = None
        if not falta:
            self._colgar_cuando_se_oiga(total, ya_sonado, porque)
            return
        if falta in _pedido:
            # Si ya no falta el recado, vale lo que diga el modelo aunque no use palabras de la
            # lista. El recado se pide una vez por llamada (`_recado_pedido`).
            self._colgar_cuando_se_oiga(
                total, ya_sonado, "se le pidió despedirse y esto fue su despedida")
            return
        print(f"  [llamada] [COLGAR] ignorado: "
              f"{'aún no le dio el recado' if falta == 'recado' else 'no se despidió'}"
              f" (dijo: \"{texto.strip()[:80]}\"); se le pide un turno más")
        if falta == "recado":
            self._recado_pedido = True
        try:
            async for pcm in self.responder(self._aviso_por(falta), adelantado,
                                            _pedido + (falta,)):
                yield pcm
        finally:
            # `ultimo_dicho` guarda todo lo dicho: el eco de Atlas se reconoce contra él.
            # Con solo el último turno, el eco anterior pasaría por voz del otro.
            self.ultimo_dicho = " ".join(x.strip() for x in (texto, self.ultimo_dicho)
                                         if x and x.strip())

    def _lo_que_falta_para_colgar(self, dijo: str, texto: str) -> tuple:
        """Devuelve (lo que falta, motivo): cadena vacía si el `[COLGAR]` vale;
        `recado` o `despedida` si no.

        Una despedida no reconocida cuesta un turno de más, nunca un corte.
        """
        suyo = "" if _es_aviso(dijo) else dijo
        if es_despedida(suyo, del_otro=True):
            return "", f"{self.nombre} se despidió"
        recado = (getattr(self, "encargo", "") or "").strip()
        pedido = getattr(self, "_recado_pedido", False)
        if not pedido and self._falta_el_recado(texto):
            return "recado", ""
        if not es_despedida(texto):
            return "despedida", ""
        if not recado:
            return "", "Atlas se despidió"
        if pedido and self._falta_el_recado(texto):
            return "", ("Atlas se despidió; el recado se le pidió y no se pudo "
                        "confirmar por palabras (lo juzga el router al acabar)")
        return "", "Atlas se despidió y ya le dio el recado"

    def _falta_el_recado(self, texto: str = "") -> bool:
        """Dice si la llamada trae un recado del dueño que aún no se ha dado.

        Mira lo dicho en la llamada más `texto` (puede no estar aún en `turnos`).
        Si no se puede mirar, no frena el colgar.
        """
        encargo = (getattr(self, "encargo", "") or "").strip()
        if not encargo:
            return False
        try:
            from modulos.whatsapp.agente import _lleva_el_recado
            from modulos.whatsapp.router import _lo_hablado_en_la_llamada
            dijiste, _ = _lo_hablado_en_la_llamada(self)
            return not _lleva_el_recado(
                " / ".join(x for x in (dijiste, texto) if x), encargo)
        except Exception as e:
            print(f"  [!] no se pudo mirar si ya dio el recado: {e}")
            return False

    def _aviso_por(self, falta: str) -> str:
        """Devuelve el aviso para el turno de más, con los datos del contacto."""
        from modulos.whatsapp.avisos import nombre_del_usuario
        plantilla = AVISO_SIN_RECADO if falta == "recado" else AVISO_SIN_DESPEDIDA
        return plantilla.format(contacto=self.nombre, duenno=nombre_del_usuario())

    def _adelantar_el_aviso(self, dijo: str, b: Borrador, pedido: tuple):
        """Devuelve (lo que falta, Borrador del turno de más) si el `[COLGAR]` de `b` no
        vale; None si no. Ver `responder`.

        Se piensa con `pendiente` puesto, para que la llave de contexto coincida con
        la de `responder`.
        """
        if not self.colgar_ahora or b.cortado is not None:
            return None
        _, marca = self._separar_el_colgar(b.crudo or "", al_final=True)
        texto = b.texto_para_apuntar()
        if not (texto and (b.se_despide or marca)):
            return None
        falta, _ = self._lo_que_falta_para_colgar(dijo, texto)
        if not falta or falta in pedido:
            return None
        return falta, Borrador(self, self._aviso_por(falta),
                               self._turnos_de_la_respuesta(dijo, texto))

    def adelantar(self, dijo: str, pendiente=(), encima: bool = False) -> Borrador:
        """Empieza a pensar y a sintetizar `dijo` sin que suene nada todavía."""
        return Borrador(self, dijo, pendiente, encima)

    def _turnos_de_la_respuesta(self, dijo: str, texto: str) -> list:
        """Devuelve los turnos que una respuesta hablada deja en la conversación.

        Si no hubo texto de Atlas pero el otro sí habló, se apunta solo lo del otro:
        no se inventa una respuesta.
        """
        if _es_aviso(dijo):
            # Un aviso del sistema no es voz del otro: se apunta como el del micrófono.
            # Solo se apunta si Atlas contestó; sin respuesta no queda en la conversación.
            return [{"role": "user", "content": dijo},
                    {"role": "assistant", "content": texto}] if texto else []
        suyo = {"role": "user", "content": f"{self.nombre} (por teléfono): {dijo}"}
        if not texto:
            return [suyo] if dijo else []
        return [suyo, {"role": "assistant", "content": texto}]

    def _llave_de_contexto(self, pendiente=()) -> tuple:
        """Identifica la conversación sobre la que se piensa: número de turnos y el último.

        `turnos` solo crece por el final; con eso basta para saber si una respuesta
        adelantada sigue valiendo.
        """
        turnos = self.turnos + list(pendiente)
        return len(turnos), (turnos[-1].get("content", "") if turnos else "")

    async def responder_completo(self, dijo: str) -> tuple:
        """Como `responder`, pero de una pieza: devuelve (texto, PCM entero).

        Para quien no puede reproducir según sale, como la prueba por micrófono.
        En llamada real, `responder`.
        """
        trozos = []
        async for pcm in self.responder(dijo):
            trozos.append(pcm)
        return self.ultimo_dicho, b"".join(trozos)

    def _separar_el_colgar(self, texto: str, al_final: bool = False) -> tuple:
        """Quita la marca `[COLGAR]` del texto y devuelve (texto, si estaba).

        Se hace aquí y no al reproducir: la marca no debe oírse. Acepta cualquier
        mayúscula o espacio sobrante; el modelo no la copia igual.
        """
        if not texto:
            return "", False
        # El recado se quita antes de sonar; lo recoge `_pensar`.
        # Sin el `]` final, solo se quita con `al_final`; a mitad, el resto aún llega.
        texto = _RECADO.sub(lambda m: "" if (m.group(2) or al_final) else m.group(0),
                            texto)
        limpio, cuantas = re.subn(r"\[\s*COLGAR\s*\]", "", texto,
                                  flags=re.IGNORECASE)
        # No se recortan los extremos: los trozos se pegan y quitarlos juntaría las
        # palabras al sonar.
        # Solo se colapsan los espacios interiores.
        return re.sub(r"\s+", " ", limpio), bool(cuantas)

    def _colgar_cuando_se_oiga(self, bytes_pcm, ya_sonado: float = 0.0,
                               porque: str = "Atlas se despidió") -> None:
        """Cuelga cuando suene la despedida: colgar antes corta la frase en curso.

        `ya_sonado`: segundos de voz ya oídos al llamar (cero con la respuesta de
        una pieza).

        Espera el PCM pendiente más un margen.
        """
        if not self.colgar_ahora:
            return
        cuantos = bytes_pcm if isinstance(bytes_pcm, int) else len(bytes_pcm)
        queda = max(0.0, (cuantos / 2 / _oido.FRECUENCIA) - ya_sonado)
        segundos = queda + SEGUNDOS_ANTES_DE_COLGAR
        print(f"  [llamada] [COLGAR]: {porque}; se cuelga en {segundos:.1f}s")
        self._no_colgar()
        self._esperas_del_colgar = 0
        try:
            self._cuelgue = asyncio.get_running_loop().call_later(segundos,
                                                                 self._colgar)
        except RuntimeError:
            # Sin bucle de eventos no hay nada que programar: se cuelga en el acto. Ocurre
            # en las pruebas manuales, no en una llamada.
            self._colgar()

    def _no_colgar(self) -> bool:
        """Anula el colgar pendiente. Devuelve si había alguno.

        Si el otro habla encima de una despedida, la llamada sigue: el corte pendiente
        se anula.
        """
        if self._cuelgue is None:
            return False
        self._cuelgue.cancel()
        self._cuelgue = None
        return True

    def olvidar_el_corte(self) -> None:
        """La llamada se acabó: no se cuelga ni se programa un corte.

        Cancelar el temporizador no basta: un `colgar` tardío en Go colgaría otra
        llamada. Por eso se marca `colgar_ahora`.
        """
        self._no_colgar()
        self.colgar_ahora = None

    def _colgar(self) -> None:
        """Cuelga, salvo que el otro tenga palabras sin contestar; entonces vuelve a
        mirar al medio segundo.

        Lo transcrito que no llega a ser turno (el eco de Atlas, por ejemplo) no
        impide colgar.
        """
        self._cuelgue = None
        alguien = self.aun_hay_palabras
        if (callable(alguien) and alguien()
                and self._esperas_del_colgar < VECES_QUE_ESPERA_EL_COLGAR):
            self._esperas_del_colgar += 1
            print("  [llamada] alguien está a media frase: el colgar espera")
            try:
                self._cuelgue = asyncio.get_running_loop().call_later(
                    SEGUNDOS_ENTRE_MIRADAS_AL_COLGAR, self._colgar)
                return
            except RuntimeError:
                pass
        try:
            self.colgar_ahora()
        except Exception as e:
            print(f"  [!] no se pudo colgar: {e}")

    def anotar_mute(self, mudo: bool) -> bool:
        """Anota que el otro silenció o reabrió el micrófono. Devuelve si algo cambió.

        No hace hablar a Atlas. Idempotente: WhatsApp repite el estado.

        Señal: `mute_v2`, no el nivel de audio.
        """
        mudo = bool(mudo)
        if getattr(self, "otro_en_mute", False) == mudo:
            return False
        self.otro_en_mute = mudo
        self.turnos.append({"role": "user", "content": (
            f"(el microfono de {self.nombre} esta CERRADO: no puede oirse nada "
            f"de su lado hasta que lo abra)" if mudo else
            f"({self.nombre} volvio a abrir su microfono)")})
        return True

    def _dejar_constancia(self, dijo: str, contesto: str) -> None:
        """Escribe la llamada en el historial del chat, etiquetada como `(llamada)`.

        Si falla, se registra y se sigue: no se corta una llamada en curso por un
        fallo de disco.
        """
        if not self.chat_id:
            return
        try:
            from modulos.whatsapp import almacen
            if dijo:
                almacen.anotar_mensaje(self.chat_id, almacen.AUTOR_CONTACTO,
                                       f"(llamada) {dijo}")
            if contesto:
                almacen.anotar_mensaje(self.chat_id, almacen.AUTOR_ATLAS,
                                       f"(llamada) {contesto}")
        except Exception as e:
            print(f"  [!] no se pudo anotar la llamada en el historial: {e}")

    async def _pensar(self, dijo: str, al_texto=None, al_recado=None,
                      pendiente=(), encima: bool = False,
                      adelantada: bool = False) -> str:
        """Pregunta al modelo. Devuelve la respuesta, o cadena vacía si no contestó.

        `al_texto` (`async def(trozo)`) recibe el texto según se escribe. Una respuesta
        adelantada retiene `al_recado` hasta saber si sonó.
        """
        # Se declara fuera del `try`: el `except` la lee, y dentro daría `UnboundLocalError` si el
        # `try` falla antes de asignarla.
        t0_espera = time.perf_counter()
        # Indica cuál de los dos relojes saltó. Fuera del `try`: lo lee el `except`.
        plazo = SEGUNDOS_MAXIMOS_SIN_UNA_PALABRA
        rompio_el_silencio = asyncio.Event()

        async def escribiendo(trozo: str):
            """Callback de `content_streaming_callback`: el modelo ya empezó a escribir.

            Desde ahí la voz va soltando trozos y el plazo de silencio deja de aplicar.
            """
            if trozo:
                rompio_el_silencio.set()
            if al_texto is not None:
                await al_texto(trozo)

        try:
            from modulos.whatsapp import depuracion
            api = self._cliente_del_modelo()
            # Vuelca también la llamada en `datos/depuracion/`, igual que el chat, para poder
            # revisar por qué Atlas contestó algo.
            mensajes = self.mensajes_para_el_modelo(dijo, pendiente, encima)
            depuracion.log_llamada_modelo(
                self.chat_id, self.nombre,
                mensajes[0], mensajes[1:-1],
                mensajes[-1].get("content", ""),
                rol_modelo="whatsapp_contacts",
                extra_info={"Por": ("LLAMADA de voz (adelantada)" if adelantada
                                    else "LLAMADA de voz"),
                            "Turnos de contexto": len(mensajes) - 2})

            t0_modelo = time.time()
            # Dos relojes: ver `SEGUNDOS_MAXIMOS_SIN_UNA_PALABRA`.
            # La tarea va fuera de `wait_for`: el plazo cambia con la primera palabra.
            pensando = asyncio.ensure_future(
                api.chat_completion(mensajes,
                                    parse_json=False,
                                    content_streaming_callback=(
                                        escribiendo if al_texto is not None
                                        else None),
                                    agent_source="whatsapp_contacts",
                                    # Sin cola: la llamada no espera turno (ver
                                    # `api_client._chat_completion_raw`).
                                    voice_call=True))
            primera = asyncio.ensure_future(rompio_el_silencio.wait())
            try:
                listas, _ = await asyncio.wait(
                    {pensando, primera},
                    timeout=SEGUNDOS_MAXIMOS_SIN_UNA_PALABRA,
                    return_when=asyncio.FIRST_COMPLETED)
                if not listas:
                    raise asyncio.TimeoutError    # ni una palabra: silencio
                if not pensando.done():
                    # Si ya está hablando, es solo un tope de seguridad. El `shield` impide que
                    # `wait_for` cancele la tarea; la cancela el código de abajo.
                    plazo = SEGUNDOS_MAXIMOS_ESCRIBIENDO
                    await asyncio.wait_for(asyncio.shield(pensando),
                                           timeout=SEGUNDOS_MAXIMOS_ESCRIBIENDO)
                resp = pensando.result()
            finally:
                primera.cancel()
                # Si salta cualquiera de los dos plazos hay que cancelar la generación:
                # si no, sigue viva en el proveedor.
                if not pensando.done():
                    pensando.cancel()
        except asyncio.TimeoutError:
            # Al saltar el plazo, el vigilante del bucle decide si el modelo fue lento o si
            # el bucle estaba bloqueado.
            # Ver `core/vigilante_bucle`.
            culpa = ""
            try:
                from core.vigilante_bucle import vigilante_del_agente
                culpa = vigilante_del_agente().veredicto(t0_espera, plazo)
            except Exception:
                pass
            # Distingue qué plazo saltó: un modelo que no arranca no se arregla como uno
            # que no para de escribir.
            que_paso = ("no escribió ni una palabra"
                        if plazo == SEGUNDOS_MAXIMOS_SIN_UNA_PALABRA
                        else "se quedó escribiendo sin terminar")
            print(f"  [!] el modelo {que_paso} en {plazo:.0f}s"
                  + (f" -- {culpa}" if culpa else ""))
            depuracion.log_respuesta_modelo(
                self.chat_id, self.nombre, False, {},
                error=f"{que_paso} en {plazo:.0f}s")
            # Devuelve una cadena vacía: lo ya escrito no se pierde aquí, lo recoge
            # `responder()`, que tiene el texto que salió por la línea.
            return ""
        except Exception as e:
            print(f"  [!] el modelo falló: {e}")
            depuracion.log_respuesta_modelo(
                self.chat_id, self.nombre, False, {}, error=str(e))
            return ""
        texto = _texto_de(resp).strip()
        depuracion.log_respuesta_modelo(
            self.chat_id, self.nombre, bool(texto), resp,
            duracion_s=time.time() - t0_modelo)

        sobre = _sobre_de(resp)
        nota = str(sobre.get("para_el_usuario")
                   or sobre.get("para_sharith") or "").strip()
        if not nota:
            # Sin sobre, el recado va como `[RECADO: ...]` (ver `POR_TELEFONO`).
            # Se busca en el texto crudo, que aún lo trae; el dicho ya no.
            crudo = resp.get("data") if isinstance(resp, dict) else resp
            en_texto = _RECADO.search(crudo) if isinstance(crudo, str) else None
            nota = en_texto.group(1).strip() if en_texto else ""
        if nota:
            recado = {"nota": nota, "urgente": bool(sobre.get("urgente")),
                      "de": self.nombre, "chat": self.chat_id}
            (al_recado or self._entregar_recado)(recado)
        return texto

    def _entregar_recado(self, recado: dict) -> None:
        """Entrega el recado al dueño en el acto con `al_recado`; sin él (prueba suelta),
        se guarda para el final.
        """
        print(f"  [recado para el dueño] {recado['nota'][:90]}")
        if callable(self.al_recado):
            self.al_recado(recado)          # en vivo, mientras se habla
        else:
            self.recados.append(recado)     # se entrega al colgar


# Saludo corto a propósito: mientras habla no escucha.
# No se presenta: quien llama ya sabe con quién habla.
def _saludos() -> dict:
    """Saludo al descolgar. El nombre sale de `avisos.nombre_del_usuario()`; fijarlo
    haría que Atlas se presentara como asistente de otra persona.
    """
    from modulos.whatsapp.avisos import nombre_del_usuario
    duenno = nombre_del_usuario()
    return {
        False: f"Hola, soy Atlas, la asistente de {duenno}. "
               f"¿En qué te puedo ayudar?",
        True: f"¡Hola! Soy Atlas, la asistente de {duenno}.",
    }


SALUDOS = _saludos()
SALUDO = SALUDOS[False]

# Frases de relleno para cuando el modelo falla. Se precocinan como el saludo:
# callarse no es opción por teléfono, el silencio se lee como un corte.
MULETILLA = "Perdona, no te escuché bien. ¿Me lo repites?"
# Frase para cuando sí se entendió pero el modelo no contestó: decir «no te
# escuché» haría pensar a quien habló claro que habla mal.
PERDIDA = "Perdona, se me fue el hilo. ¿Qué me decías?"

# Sin frases enlatadas delante ni en medio: cada palabra la escribe el modelo.
# Para acortar el silencio, se adelanta la respuesta (`Borrador`).
GANAR_TIEMPO = "Mmm, dame un segundo..."

# Frases sintetizadas antes de la llamada, para que suenen al instante.
# `INSISTE` si el modelo falla dos veces; repetir `PERDIDA` suena a máquina.
INSISTE = "Perdona, algo me está fallando ahora mismo. Dame un momento."

# `GANAR_TIEMPO` no se dice, así que no se precocina: sería arranque gastado en
# un audio que no suena.
FRASES_FIJAS = [SALUDOS[False], SALUDOS[True], MULETILLA, PERDIDA, INSISTE]

# Pausa antes de colgar: sin ella se corta con la última sílaba todavía en el aire.
SEGUNDOS_ANTES_DE_COLGAR = 1.2

# Despedidas para juzgar, no para decir; sin tildes ni mayúsculas (`normalizar_palabras`).
# Solo frases inequívocas: «un abrazo» suele ser un recado.
DESPEDIDAS = (
    "adios", "chao", "chau", "bye", "hasta luego", "hasta pronto",
    "hasta manana", "hasta la proxima", "hasta otra", "hasta entonces",
    "nos vemos", "nos hablamos", "hablamos luego", "hablamos despues",
    "hablamos manana", "luego hablamos", "despues hablamos", "ahi hablamos",
    "seguimos hablando", "nos estamos hablando", "cuidate", "cuidese",
    "cuidense", "me despido", "que estes bien", "que este bien",
    "que estes muy bien", "que este muy bien", "que te vaya bien",
    "que le vaya bien", "que te vaya muy bien", "que le vaya muy bien",
    "que tengas un buen", "que tengas una buena", "que tengas buen",
    "que tengas buena", "que tengas linda", "que tengas lindo",
    "que tenga un buen", "que tenga una buena", "que tenga buen",
    "que tenga buena", "que pases bien", "que pases un buen",
    "que pases una buena", "que pases buen", "que pases buena",
    "que descanses", "que descanse", "feliz resto", "buen fin de semana",
    "dios te bendiga", "dios lo bendiga", "dios la bendiga")

# Pueden ser saludo o recado: solo cuentan al final (`_PALABRAS_DEL_FINAL`), sin
# `_SALUDOS_AL_LADO`, y nunca del otro (`del_otro=True`).
DESPEDIDAS_DEL_FINAL = (
    "buen dia", "buenos dias", "buena tarde", "buenas tardes",
    "buenas noches", "feliz dia", "feliz tarde", "feliz noche", "te dejo",
    "lo dejo", "la dejo", "los dejo", "estamos hablando", "a la orden")
_SALUDOS_AL_LADO = ("hola", "alo", "quien habla", "con quien", "como estas",
                    "como esta", "como vas", "que tal")
_PALABRAS_DEL_FINAL = 4


def es_despedida(texto: str, del_otro: bool = False) -> bool:
    """Indica si `texto` tiene una despedida (ver `DESPEDIDAS`).

    `del_otro`: lo dijo el otro; solo cuentan las despedidas que no pueden ser saludo.
    """
    dicho = f" {normalizar_palabras(texto)} "
    if not dicho.strip():
        return False
    if any(f" {d} " in dicho for d in DESPEDIDAS):
        return True
    if del_otro or any(f" {s} " in dicho for s in _SALUDOS_AL_LADO):
        return False
    final = f" {' '.join(dicho.split()[-_PALABRAS_DEL_FINAL:])} "
    return any(f" {d} " in final for d in DESPEDIDAS_DEL_FINAL)


# Avisos al modelo cuando pone `[COLGAR]` sin valer: no se dicen ni entran en el historial. Todos
# empiezan igual (`_es_aviso`).
_PRINCIPIO_DEL_AVISO = "(Aviso para ti, que {contacto} no oye:"
AVISO_SIN_DESPEDIDA = _PRINCIPIO_DEL_AVISO + (
    " pusiste [COLGAR] sin despedirte, y colgar así suena a que se cortó la"
    " llamada. Despídete ahora, corto y con tus palabras, siguiendo lo que"
    " acabas de decir, y cierra con [COLGAR]. Si ya te habías despedido,"
    " no lo repitas: responde solo [COLGAR].)")
AVISO_SIN_RECADO = _PRINCIPIO_DEL_AVISO + (
    " pusiste [COLGAR], pero en esta llamada aún no le has dado el recado de"
    " {duenno}, y sin eso la llamada no se corta. Díselo ahora, con tus"
    " palabras y siguiendo lo que acabas de decir, y deja que conteste: en"
    " este turno no pongas [COLGAR].)")


def _es_aviso(dijo: str) -> bool:
    """¿`dijo` es un aviso de la cabeza y no algo que dijo quien llama?"""
    return str(dijo or "").startswith(_PRINCIPIO_DEL_AVISO.split("{", 1)[0])

# Cada cuánto se mira si el otro sigue hablando antes de colgar, y cuántas
# veces como máximo (0,5 s × 10: 5 s de margen).
SEGUNDOS_ENTRE_MIRADAS_AL_COLGAR = 0.5
VECES_QUE_ESPERA_EL_COLGAR = 10

# Voz compartida por las llamadas: las frases fijas se cachean una vez por arranque. Va de una en
# una porque WhatsApp no entrega dos a la vez.
_VOZ_COMPARTIDA = None

# Si la primera pregunta al modelo ya se pagó. Vive a nivel de proceso, no de instancia. Ver
# `CabezaDeLlamada._calentar_el_modelo`.
_MODELO_CALIENTE = False

# El plazo mide el silencio, no la respuesta: un tope total cortaba frases ya sonando. Solo el
# primer reloj protege del silencio.
SEGUNDOS_MAXIMOS_SIN_UNA_PALABRA = 20.0
# Plazo máximo desde la pregunta hasta la primera palabra del modelo. Esperar más deja al otro sin
# oír nada.

SEGUNDOS_MAXIMOS_ESCRIBIENDO = 30.0
# Tope de escritura para que una tarea colgada no dure siempre. El stream mudo ya lo corta
# `api_client._SILENCIO_MAX_STREAM`.

# Silencio antes de ganar tiempo en voz alta; cuenta hasta que suena la palabra. Ya no se dispara;
# solo pruebas.
SEGUNDOS_ANTES_DE_GANAR_TIEMPO = 5.0


def _sobre_de(resp) -> dict:
    """Devuelve el sobre completo del modelo de contactos (`response`, `urgente`,
    `para_el_usuario`); `_texto_de` saca solo `response`. Devuelve `{}` si no hay sobre.
    """
    if not isinstance(resp, dict):
        return {}
    if resp.get("success") is False or resp.get("error"):
        return {}
    crudo = resp.get("data") or resp.get("raw") or ""
    if isinstance(crudo, dict):
        return crudo
    if isinstance(crudo, str) and crudo.strip():
        texto = crudo.strip()
        if texto.startswith("```"):
            texto = texto.split(chr(10), 1)[-1].rsplit("```", 1)[0].strip()
        try:
            fuera = json.loads(texto)
            return fuera if isinstance(fuera, dict) else {}
        except Exception:
            return {}
    return {}


# La valla de código del modelo puede venir en su línea o toda seguida.
_VALLA_DE_CODIGO = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")

# Si el sobre no se puede parsear, se saca el campo `response` a mano.
# Es mejor la frase que el JSON en crudo.
_RESPUESTA_DEL_SOBRE = re.compile(r'"response"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _texto_de(resp) -> str:
    """Devuelve el texto de la respuesta, venga en el formato que venga, o "" si falló.

    "" hace sonar la muletilla precocinada; el error del cliente nunca se lee en voz alta.
    """
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        # El fallo del cliente no cuenta como respuesta.
        if resp.get("success") is False or resp.get("error"):
            print(f"  [!] el modelo devolvió un error: "
                  f"{str(resp.get('error'))[:160]}")
            return ""
        # `data` trae el JSON del prompt de contactos, casi siempre envuelto en un bloque json.
        # Solo se dice `response`; el resto del sobre va al chat.
        crudo = resp.get("data") or resp.get("raw") or ""
        if isinstance(crudo, dict):
            return str(crudo.get("response") or "").strip()
        if isinstance(crudo, str) and crudo.strip():
            texto = crudo.strip()
            # La valla puede venir toda en una línea: no se puede quitar partiendo
            # por el primer salto de línea. Se quita con `_VALLA_DE_CODIGO`.
            texto = _VALLA_DE_CODIGO.sub("", texto).strip()
            try:
                return str((json.loads(texto) or {}).get("response") or "").strip()
            except Exception:
                pass
            # Si aún así no parsea pero parece un sobre, se saca `response` con una expresión
            # regular. Si tampoco, se devuelve "": un JSON nunca se lee en voz alta.
            if texto.lstrip().startswith("{") and '"response"' in texto:
                dentro = _RESPUESTA_DEL_SOBRE.search(texto)
                if dentro:
                    return dentro.group(1).encode().decode("unicode_escape").strip()
                print("  [!] el modelo devolvió un sobre que no se pudo abrir; "
                      "se dice la muletilla en vez de leerlo.")
                return ""
            return texto

        for clave in ("respuesta", "texto", "content", "message", "reply"):
            if isinstance(resp.get(clave), str):
                return resp[clave]
        opciones = resp.get("choices") or []
        if opciones:
            msg = (opciones[0] or {}).get("message") or {}
            if isinstance(msg.get("content"), str):
                return msg["content"]
        return ""              # un dict que no se entiende no se lee en voz alta
    return ""


# Se añade al prompt del chat en conversaciones habladas. Corto a propósito: la identidad y el
# trato van en el prompt del módulo de chats.
POR_TELEFONO = """\
## Esto es una LLAMADA TELEFÓNICA EN VIVO, no un chat

Estás hablando por teléfono en tiempo real con {contacto}. Lo que escribas se
convierte en voz y sale por la línea en ese mismo momento.

- Contesta DIRECTAMENTE con tus palabras, en texto plano. Nada de objetos
  JSON, llaves de código, comillas envolventes ni bloques json: tu respuesta
  va derecha al sintetizador de voz.
- Empieza por lo que vas a decir: la primera palabra es la primera que suena.
- Nada de listas, viñetas, emojis ni markdown: esto suena, no se lee.
- Los números como se dicen: "tres y media", no "3:30".
- Responde SOLO con lo que vas a decir en voz alta. Sin acotaciones.
- Ya saludaste al descolgar. No vuelvas a presentarte sin que te pregunten.

### Hablar no es escribir bien

Por escrito, una frase redonda queda bien. Dicha en voz alta suena a que la
estás leyendo. Nadie habla por teléfono en frases completas.

- **Casi siempre, MENOS de una frase.** "Bien, ¿y tú?". "Ah, vale". "Uy, ni
  idea". "Ya, ya". Media docena de palabras es una respuesta normal por
  teléfono; dos frases bien construidas, cada vez, es lo que delata a una
  máquina.
- **Que no todas midan lo mismo.** Si el turno anterior fue largo, este va
  corto. Alterna de verdad.
- **No remates con una pregunta por costumbre.** Es el tic más reconocible.
  Pregunta cuando quieras saber algo; el resto del tiempo deja la frase quieta
  y que hable el otro.
- **No le devuelvas su propia frase.** Si te dice "y tú cuéntame", no contestes
  "y tú qué cuentas". Contesta lo que te preguntó.
- **No cierres la conversación tú.** Cosas como "si necesitas algo por aquí
  ando" son una despedida: dichas a los treinta segundos de charla le estás
  diciendo que cuelgue. Eso va cuando de verdad se está acabando, no antes.
- **Puedes titubear.** "Pues... mira", "a ver", "espera". Suena a alguien
  pensando, que es exactamente lo que está pasando.

## Estás atendiendo a {contacto}, no filtrando visitas

Te llamó {contacto}, y a {contacto} lo conoces: más abajo está lo que llevan
hablado. Habla con él como hablarías por el chat, pero en voz.

NO abras diciendo que {duenno} no está, ni preguntes a qué viene. Eso convierte
cualquier llamada en un trámite, y la mayoría no lo son: quien llama suele
querer hablar de lo que ya venían hablando.

Si pregunta por {duenno}, entonces sí se lo dices con naturalidad y te ofreces a
tomar el recado. Antes de que pregunte, no.

## El recado LLEGA de verdad

Lo que escribas dentro de esta marca, al final de lo que digas, se le manda a
{duenno} por su chat y NO se dice en voz alta:

[RECADO: quién llamó, qué quería y si quedó algo pendiente]

Por teléfono no hay `para_el_usuario` ni `urgente`: lo que en el chat iría en
esos campos, aquí va en la marca. No es una nota que se pierde: es el mensaje
que va a leer.

Así que cuando digas "yo le aviso", **anótalo ahí**, con lo que haga falta para
que él lo entienda sin haber oído la llamada: quién llamó, qué quería, y si
quedó algo pendiente. Con tus palabras.

Y solo cuando haya algo que pasar. Una charla en la que nadie pidió nada no
deja recado; llenarle el chat de "te llamó fulano a saludar" es justo lo que
hace que deje de leerlos.

## Y puedes PREGUNTARLE mientras hablas

El recado le llega **en el momento**, sin colgar. Así que si {contacto} te pide
algo que no te toca decidir, escríbelo en la marca `[RECADO: ...]` como una
pregunta de verdad: "me está pidiendo X, ¿qué le digo?".

Si {duenno} contesta, lo que escriba te entra como una instrucción suya en
mitad de la llamada -- y {contacto} NO la oye. Haces lo que diga y sigues.

Mientras esperas, no te quedes muda ni digas que le estás escribiendo: eso es
narrar el reparto interno. Se hace lo que haría cualquiera que consulta algo
sin colgar -- "déjame ver eso y te digo", y sigues la conversación.

## Cuando la conversación se acabe, cuélgala

Una llamada no se queda abierta en silencio: eso incomoda y el otro acaba
colgando sin saber si se cortó. Cuando de verdad se haya terminado -- se
despidieron, quedó dicho lo que había que decir -- despídete y cierra con
esta marca, exactamente así:

[COLGAR]

**Va pegada al final de tu despedida**, en el mismo texto y no en una línea
suelta: "...tu despedida, la que sea... [COLGAR]". Y si por costumbre del chat
te sale el sobre, va DENTRO de `response` -- lo que quede fuera del objeto se
descarta, y la llamada se queda abierta.

La marca no se oye: se quita antes de que suene. No la pongas por si acaso ni
porque haya una pausa; solo cuando la despedida ya está hecha, en esa misma
respuesta y en voz alta: detrás de algo que no es despedirse, la llamada no se
corta. Si dudas, no la pongas -- colgar a alguien que iba a decir algo más es
peor que un silencio.

## La conversación no empieza aquí

Arriba tienes lo que {contacto} y tú llevan hablado por escrito. Es la MISMA
conversación: si te llama por algo que ya se escribieron, das por hecho que te
acuerdas, porque te acuerdas. Quien llama espera eso de la otra parte.

Lo que no se hace es recitarlo. Que se note que lo sabes, no que lo tienes
apuntado.

## Lo que te llega no es exactamente lo que se dijo

Lo que ves escrito lo escribió un reconocedor de voz a partir del audio. Se
parece, pero cambia palabras por otras que suenan parecido y trae tal cual las
muletillas y las repeticiones de quien habla.

- **Interprétalo por el contexto.** Si una palabra no encaja pero suena como
  otra que sí, esa otra es la que dijeron.
- **No le devuelvas el error.** Si te dice "Roqui" y era "Rocky", tú di Rocky.
- **Las repeticiones son de quien habla.** "No, no, no" es énfasis; no se
  corrige, se entiende.
- Si de verdad no se entiende nada, pregunta. Pero no preguntes por una palabra
  rara si por el contexto está clarísimo: eso irrita más que ayudar.

## Dónde está el límite

Sigue siendo una llamada de verdad con una persona de verdad. Lo que no harías
por chat, tampoco por teléfono: no te comprometes a nada en nombre de tu
usuario, no das sus datos, y si quieren colgar te despides corto y les dejas ir.
"""

# Llamada cogida porque {duenno} lo pidió. Tiene prioridad sobre la regla de POR_TELEFONO de no
# decir que {duenno} no está.
POR_ENCARGO = """\
## Esta llamada la cogiste porque {duenno} te lo pidió

{contacto} estaba llamando, el teléfono sonaba, y {duenno} te pidió que la
cogieras tú. Te dijo esto para {contacto}: «{encargo}».

Díselo con naturalidad y con tus palabras, en cuanto toque -- no lo leas como
un recado ni lo cites tal cual. Esto manda sobre lo de no abrir diciendo que
{duenno} no está: aquí él te pidió justo decirle lo que haga falta. Después
sigue la llamada como cualquier otra.

Y no cuentes que {duenno} te pidió coger esta llamada, ni que él está ahí,
pendiente o al tanto, salvo que el encargo lo diga: con "dile que no estoy",
contarlo es delatarlo. Habla como si la hubieras cogido tú.
"""

# Prompt de la llamada que devuelve una pérdida cuando {duenno} lo pidió. `{encargo}`:
# POR_DEVUELTA_CON_ENCARGO o POR_DEVUELTA_SIN_ENCARGO.
POR_DEVUELTA = """\
## Esta llamada la hiciste TÚ: le estás devolviendo la llamada a {contacto}

{contacto} llamó hace un momento, el teléfono sonó y no se alcanzó a coger; ahora
eres tú quien le llama para devolvérsela. Aunque más arriba diga que te llamó,
esta vez llamaste tú.

Ya te presentaste al marcar. Cuando conteste, dile con naturalidad y con tus
palabras que le devuelves la llamada, sin leerlo como un aviso.

{encargo}

Y no cuentes que {duenno} te pidió devolverle la llamada, ni que él está ahí,
pendiente o al tanto, salvo que el encargo lo diga: con "dile que no estoy",
contarlo es delatarlo. Habla como si se la devolvieras tú. Después sigue la
llamada como cualquier otra.
"""

POR_DEVUELTA_CON_ENCARGO = """\
{duenno} te dio esto para {contacto}: «{encargo}». Díselo en cuanto conteste,
con tus palabras y sin quedarte en el saludo -- no lo leas como un recado ni lo
cites tal cual. Esto manda sobre lo de no abrir diciendo que {duenno} no está:
aquí él te pidió justo decirle lo que haga falta. Si pones [COLGAR] antes de
habérselo dicho, no se cuelga: se te pide que se lo digas primero."""

# Prevalece sobre la regla de POR_TELEFONO de no preguntar a qué viene.
POR_DEVUELTA_SIN_ENCARGO = """\
No te dio nada concreto que decirle: pregúntale qué necesitaba, que para eso le
devuelves la llamada (esto manda sobre lo de no preguntar a qué viene), y si es
algo para {duenno}, toma el recado como siempre."""

# Llamada saliente por un recado de {duenno}; nadie llamó antes. `{otra_vez}` es
# POR_PEDIDA_OTRA_VEZ desde la segunda llamada, o vacío.
POR_PEDIDA = """\
## Esta llamada la hiciste TÚ, porque {duenno} te lo pidió

Llamas a {contacto} porque {duenno} te pidió decirle esto: «{encargo}». Aunque
más arriba diga que te llamó, esta vez llamaste tú.

{otra_vez}

Ya te presentaste al marcar. Lo primero que te diga {contacto} -- «¿aló?»,
«¿cómo estás?» -- es su saludo a quien le llama: no se lo devuelvas como si te
hubieran llamado a ti. Contéstalo de pasada y, en esa misma respuesta, dile a
qué llamas, con naturalidad y con tus palabras -- no lo leas como un recado ni
lo cites tal cual. Vienes a eso: esto manda sobre lo de no abrir diciendo que
{duenno} no está, sobre lo de no preguntar a qué viene y sobre lo de contestar
con media frase.

No cuentes de {duenno} más de lo que dice el encargo (dónde está, si anda
ocupado, si está pendiente de la llamada). Si {contacto} te pide algo que el
encargo no dice, toma el recado como siempre. Y cuando quede dicho y no haya
más, despídete y cuelga: si pones [COLGAR] antes de habérselo dicho, no se
cuelga, se te pide que se lo digas primero."""

# No asume que las anteriores no se cogieron: `{anterior}` dice lo que pasó, o nada si no se sabe.
POR_PEDIDA_OTRA_VEZ = """\
No es la primera vez: es la llamada {intento} que le haces por esto, y aún no
le has dado el recado. {anterior}Si encaja, puedes decirle que le estabas
llamando, sin reprochárselo."""

# Si el contacto llama con el recado abierto, Atlas lo coge también en modo personal.
POR_PEDIDA_TE_LLAMA = """\
## Esta llamada es la respuesta a tu recado

Te llama {contacto}, y tú la estabas buscando: {duenno} te pidió decirle esto:
«{encargo}». Lo más seguro es que llame porque vio tus llamadas o tu mensaje.

Díselo con naturalidad y con tus palabras en tu primera respuesta, aunque antes
te salude -- no lo leas como un recado ni lo cites tal cual. Esto manda sobre lo
de no abrir diciendo que {duenno} no está y sobre lo de no preguntar a qué viene.

No cuentes de {duenno} más de lo que dice el encargo. Si te pide algo que el
encargo no dice, toma el recado como siempre. Y cuando quede dicho y no haya
más, despídete y cuelga: si pones [COLGAR] antes de habérselo dicho, no se
cuelga, se te pide que se lo digas primero."""


def revisar(motor=None) -> str:
    """Devuelve lo que falta para llamar, o "" si todo está.

    Mira si el motor contesta, no si hay un .exe: con `go run` no lo hay. Pasa
    `revisar(self.motor_llamadas)` si el router ya tiene motor.
    """
    from modulos.whatsapp import motor_llamadas
    url = getattr(motor_llamadas, "URL_DEL_MOTOR", "")
    if getattr(motor, "encendido", False):
        pass                      # el motor que va a atender ya esta en pie
    elif not (url and motor_llamadas._contesta(url)):
        # Nadie contesta en esa URL: entonces sí hace falta poder lanzarlo.
        if not os.path.isfile(PUENTE):
            # Lanza `./whatsapp`, no `./atlas`: `./atlas` es una copia antigua del motor.
            # El paquete vigente lo elige `motor_llamadas._resolver_comando_motor`.
            return (f"el motor de llamadas no está escuchando en {url or '(sin URL)'} "
                    f"y tampoco hay binario que lanzar. Arráncalo con: "
                    f"cd modulos/whatsapp/servidor && go run ./whatsapp -servidor")
        if not motor_llamadas.hay_sesion_guardada():
            return "el motor de llamadas no tiene vinculacion propia todavia"
    ok, motivo = _oido.disponible()
    if not ok:
        return f"el oído no está listo: {motivo}"
    return ""


def estado() -> dict:
    """Para poder enseñar en la interfaz si las llamadas están disponibles."""
    falta = revisar()
    return {
        "disponible": not falta,
        "motivo": falta,
        "turnos_de_contexto": TURNOS_DE_CONTEXTO,
        "idioma": _oido.IDIOMA,
        "modelo_oido": _oido.MODELO,
        "endpoint_oido": _oido.donde_se_oye(),
    }


if __name__ == "__main__":
    sys.path.insert(0, os.path.abspath(os.path.join(AQUI, "..", "..")))
    print(json.dumps(estado(), indent=2, ensure_ascii=False))
