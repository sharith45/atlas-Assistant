"""Canal de preguntas de los sub-agentes: siempre pasan por Atlas, no por el usuario.

`DATO` lo responde Atlas si puede; `ACCION` la hace el usuario.
"""

import asyncio
import logging
from typing import Any, Callable

from rich.console import Console

console = Console()
logger = logging.getLogger("Consulta")

# Marca que devuelve el resolutor cuando no sabe y hay que preguntar al usuario.
# Va en una sola línea para no confundirla con una respuesta real.
MARCA_NO_SE = "NECESITO_AL_USUARIO"

# Clase de consulta. `ACCION` salta el intento de responder solo: Atlas no puede
# hacer por el usuario algo como escanear un QR.
DATO = "dato"
ACCION = "accion"

# Sin respuesta a tiempo: no es un sí ni un no.
# La misión sigue con lo que no dependía de eso.
SIN_RESPUESTA = "Sin respuesta en {cuanto}: sigue con lo demás y déjalo pendiente en el DONE."


def _cuanto(segundos) -> str:
    """Un plazo dicho en llano: «10 min», «1 min», «45 s»."""
    try:
        s = max(0.0, float(segundos or 0))
    except (TypeError, ValueError):
        s = 0.0
    return f"{max(1, round(s / 60))} min" if s >= 60 else f"{s:.0f} s"


def _aviso_de_caducada(pregunta: str, plazo) -> str:
    """Aviso de caducidad, por los mismos canales por los que se envió la pregunta. Sin él, una
    respuesta tardía podría llegar a la siguiente. Lleva la primera línea de la pregunta.
    """
    primera = next((x.strip() for x in str(pregunta or "").splitlines() if x.strip()), "")
    if len(primera) > 90:
        primera = primera[:89] + "…"
    cual = f" («{primera}»)" if primera else ""
    return (f"Como no contestaste en {_cuanto(plazo)}, seguí sin eso: esa pregunta{cual} ya no vale. Si lo quieres, "
            f"pídemelo otra vez.")

_PROMPT_TRADUCTOR = (
    "Eres Atlas. Uno de tus sub-agentes está trabajando (en el navegador o en los "
    "programas de la PC del usuario) y se ha "
    "topado con algo que solo puede resolver el usuario: escanear un código, "
    "resolver un CAPTCHA, meter un código de verificación, desbloquear algo.\n\n"
    "Te va a llegar su petición escrita en su jerga técnica. Dísela tú al usuario, "
    "con tus palabras, como se lo dirías a una persona que está a tu lado: qué "
    "necesitas de él y para qué. Una o dos frases, sin tecnicismos, sin repetir el "
    "nombre del sitio tres veces, sin 'por favor proceda a'.\n\n"
    # Lo que pide el agente tiene que hacerlo el usuario, no Atlas.
    # No se responde que se va a hacer ni se cambia la petición por otra cosa.
    "Lo que pide es algo que tiene que HACER EL USUARIO, no tú. No contestes que lo "
    "haces tú ('me pongo a ello', 'ya lo redacto'), no lo cumplas y no lo cambies por "
    "otra cosa: pídeselo a él, tal cual, aunque lo que pida te parezca trabajo tuyo.\n\n"
    "Responde SOLO con lo que le dirías. Nada más."
)

_PROMPT_RESPUESTA_AL_AGENTE = (
    "Eres Atlas. Un sub-agente tuyo, que está trabajando en el navegador o en los "
    "programas de la PC del usuario, te pidió "
    "algo. Se lo trasladaste al usuario y el usuario acaba de contestarte. Ahora te "
    "toca a ti responderle al sub-agente.\n\n"
    "No le reenvíes lo que dijo el usuario tal cual. El usuario habla contigo, no "
    "con él, y da por sabidas cosas que tú sabes y el sub-agente no: quién es "
    "'mi hermano', cuál es 'la de siempre', dónde vive. Tradúcelo a lo que el "
    "sub-agente necesita para seguir trabajando, y añade lo que tengas y le sirva.\n\n"
    "Ejemplos de la diferencia:\n"
    "  usuario: 'a mi hermano'      → tú: 'Juandi. Búscalo en la lista de chats.'\n"
    "  usuario: 'ya lo escaneé'     → tú: 'Ya escaneó el QR; la sesión debería estar "
    "iniciada. Comprueba que ves la lista de chats antes de seguir.'\n"
    "  usuario: 'sí, mándalo'       → tú: 'Confirmado, puedes enviarlo.'\n"
    "  usuario: 'mejor no'          → tú: 'El usuario lo cancela. No lo envíes y "
    "termina explicando que se detuvo a petición suya.'\n\n"
    "Reglas:\n"
    "- Si el usuario fue ambiguo, dilo, no lo resuelvas a ojo. Un dato inventado en "
    "un formulario es peor que un turno de más.\n"
    "- Si dijo que no, que pare o que cancela, díselo claro para que no siga.\n"
    "- Dos o tres frases como mucho. Es una instrucción de trabajo, no una charla.\n\n"
    "Responde SOLO con lo que le dirías al sub-agente."
)

_PROMPT_RESOLUTOR = (
    "Eres Atlas. Uno de tus sub-agentes está a mitad de una tarea en el navegador "
    "y necesita un dato para seguir. Tu trabajo es decidir si YA lo sabes.\n\n"
    "Míralo en la conversación con el usuario, en la tarea que él mismo te encargó "
    "y en lo que sabes de él. Si el dato está ahí, aunque sea dicho de otra forma "
    "('mándaselo a mi hermano' → el nombre del hermano), respóndelo directamente y "
    "en una línea, sin saludar ni explicar de dónde lo sacaste.\n\n"
    f"Si NO lo sabes con seguridad, responde exactamente:\n"
    f"{MARCA_NO_SE}: <la pregunta, reescrita para el usuario en tu voz>\n\n"
    "No te lo inventes ni lo deduzcas 'a ojo'. Un dato equivocado en un formulario "
    "es peor que una pregunta de más."
)


class CanalDeConsulta:
    """Resuelve las preguntas de los sub-agentes.

    Se construye en el bucle conversacional (tiene modelo, historial y canal de entrada)
    y se pasa al orquestador como parámetro: así no hay dependencia circular.
    """

    def __init__(self, api: Any, memoria: Any = None, agente: Any = None, buzon: Any = None,
                 por_fuera: Any = None, plazo: Any = None):
        self.api = api
        self.memoria = memoria
        self.agente = agente
        # Segundos de espera, o función que los devuelve. None: sin plazo.
        # En escritorio, 10 min como mucho. Al vencer, un permiso cuenta como no.
        self.plazo = plazo
        self.ultimo_plazo_vencido = None
        # Además de la interfaz, la pregunta puede salir por `por_fuera(texto)`, que no espera.
        # La respuesta vuelve por el buzón, venga de donde venga.
        self.por_fuera = por_fuera
        # La cola de entrada la lee solo el bucle conversacional, que reparte las respuestas
        # a través de core/tareas.py (`preguntar_al_usuario`).
        self.buzon = buzon

    # Preguntar al usuario

    def _plazo(self):
        """Los segundos que se espera la respuesta a esta pregunta, o None (sin plazo)."""
        plazo = self.plazo
        try:
            plazo = plazo() if callable(plazo) else plazo
            return None if plazo is None else max(0.0, float(plazo))
        except Exception:
            return None

    def _hay_interfaz(self) -> bool:
        return bool(
            self.agente
            and getattr(self.agente, "gui", None)
            and hasattr(self.agente.gui, "input_queue")
        )

    async def _preguntar_al_usuario(self, pregunta: str) -> str:
        """Traslada la pregunta al usuario por su canal con Atlas y espera la respuesta.
        Es la interfaz si está abierta; si no, la consola.
        """
        gui = getattr(self.agente, "gui", None) if self.agente else None

        # Se imprime con el mismo formato que las respuestas de Atlas (ver el "Atlas:" de
        # core/conversational_loop.py), sin recuadro.
        console.print("\n[bold medium_purple1]Atlas:[/bold medium_purple1]")
        console.print(pregunta)

        if gui is not None:
            # Tras el mensaje, el estado `idle` deja la interfaz lista: le toca escribir al
            # usuario.
            try:
                gui.append_chat_signal.emit("atlas", pregunta)
            except Exception:
                pass
            try:
                gui.set_state_signal.emit("idle")
            except Exception:
                pass

        if self.por_fuera is not None:
            try:
                self.por_fuera(pregunta)
            except Exception as e:
                logger.warning(f"La pregunta no salió por el otro canal: {e}")

        plazo = self._plazo() if self.buzon is not None else None
        if self.buzon is not None:
            # Solo el bucle conversacional lee la cola de entrada; otro lector compitiría por cada
            # mensaje. Con una pregunta pendiente, el mensaje es la respuesta.
            if plazo is None:
                respuesta = await self.buzon.preguntar_al_usuario(pregunta)
            else:
                respuesta = await self.buzon.preguntar_al_usuario(pregunta, plazo=plazo)
                if not str(respuesta or "").strip():
                    # Un plazo vencido devuelve "" y no un texto: quien pregunta lo trata como sin
                    # respuesta (en un permiso, como un no).
                    console.print(f"[yellow]⏳ Sin respuesta en {_cuanto(plazo)}: la pregunta se retira.[/yellow]")
                    self.ultimo_plazo_vencido = plazo
                    self._decir_que_caduco(pregunta, plazo, gui)
                    return ""
        elif self._hay_interfaz():
            respuesta = await self.agente.gui.input_queue.get()
        else:
            bucle = asyncio.get_event_loop()

            def _leer():
                try:
                    console.print("\n[bold medium_purple1]>[/bold medium_purple1] ", end="")
                    return input("")
                except (EOFError, KeyboardInterrupt):
                    return ""

            respuesta = await bucle.run_in_executor(None, _leer)

        return (respuesta or "").strip() or "(el usuario no respondió nada)"

    def _decir_que_caduco(self, pregunta: str, plazo, gui) -> None:
        """Retira la pregunta caducada en la interfaz y por el otro canal (`_aviso_de_caducada`).
        Una respuesta tardía no la recoge el buzón: va a Atlas, que pregunta a cuál era.
        """
        aviso = _aviso_de_caducada(pregunta, plazo)
        if gui is not None:
            try:
                gui.append_chat_signal.emit("atlas", aviso)
            except Exception:
                pass
        if self.por_fuera is not None:
            try:
                self.por_fuera(aviso)
            except Exception as e:
                logger.warning(f"El aviso de la pregunta caducada no salió por el otro canal: {e}")

    # Intentar responder solo

    async def _intentar_responder(self, pregunta: str, tarea: str):
        """Devuelve `(respuesta, pregunta_en_voz_de_atlas)`: la respuesta si Atlas sabe el dato; si
        no, la pregunta reescrita en su voz. Ante un fallo, `(None, None)`: mejor preguntar que
        inventar.
        """
        historial = ""
        if self.memoria is not None:
            historial = str(getattr(self.memoria, "compact_history", "") or "")[-4000:]

        mensajes = [
            {"role": "system", "content": _PROMPT_RESOLUTOR},
            {"role": "user", "content": (
                f"TAREA QUE EL USUARIO ENCARGÓ:\n{tarea}\n\n"
                f"CONVERSACIÓN RECIENTE:\n{historial or '(sin historial)'}\n\n"
                f"LO QUE PREGUNTA EL SUB-AGENTE:\n{pregunta}"
            )},
        ]
        try:
            respuesta = await self.api.chat_completion(
                mensajes,
                parse_json=False,
                temperature=0.1,
                disable_thinking=True,
                agent_source="conversational",
            )
        except Exception as e:
            logger.warning(f"El resolutor falló, se preguntará al usuario: {e}")
            return None, None

        if not respuesta.get("success"):
            return None, None
        texto = str(respuesta.get("data") or "").strip()
        if not texto:
            return None, None
        if MARCA_NO_SE in texto:
            reescrita = texto.split(MARCA_NO_SE, 1)[1].lstrip(": ").strip()
            return None, (reescrita or None)
        return texto, None

    # Entrada pública

    async def _en_voz_de_atlas(self, peticion: str) -> str:
        """Reescribe la petición del sub-agente en la voz de Atlas.

        El texto del navegador va dirigido a otra máquina (pide, por ejemplo, escanear un QR):
        no se muestra tal cual. Si falla, se usa el original.
        """
        try:
            respuesta = await self.api.chat_completion(
                [{"role": "system", "content": _PROMPT_TRADUCTOR},
                 {"role": "user", "content": peticion}],
                parse_json=False,
                temperature=0.3,
                disable_thinking=True,
                agent_source="conversational",
            )
            if respuesta.get("success"):
                texto = str(respuesta.get("data") or "").strip()
                if texto:
                    return texto
        except Exception as e:
            logger.warning(f"No se pudo poner la petición en voz de Atlas: {e}")
        return peticion

    async def resolver(self, pregunta: str, tarea: str = "", tipo: str = DATO) -> str:
        """Resuelve una consulta y devuelve el texto que verá el sub-agente."""
        pregunta = (pregunta or "").strip() or "El sub-agente necesita ayuda para continuar."
        # La pregunta del sub-agente se registra en el log; no se muestra al usuario.
        logger.info(f"El navegador pide: {pregunta}")

        # Texto para el usuario en voz de Atlas, nunca la frase cruda del sub-agente: lo reescriben
        # `_intentar_responder` o `_en_voz_de_atlas`.
        en_voz_de_atlas = None

        if tipo == DATO:
            sabida, reescrita = await self._intentar_responder(pregunta, tarea)
            if sabida:
                logger.info(f"Atlas ya lo sabía, no hace falta preguntar: {sabida}")
                return f"💬 Atlas responde: {sabida}"
            en_voz_de_atlas = reescrita

        if not en_voz_de_atlas:
            en_voz_de_atlas = await self._en_voz_de_atlas(pregunta)

        respuesta = await self._preguntar_al_usuario(en_voz_de_atlas)
        if respuesta == "":
            # Si la pregunta caducó no hay nada que traducir: se le indica al agente que siga.
            plazo = getattr(self, "ultimo_plazo_vencido", None) or self._plazo() or 0
            logger.info(f"Sin respuesta del usuario en {_cuanto(plazo)}: el agente sigue con lo demás.")
            return f"💬 Atlas responde: {SIN_RESPUESTA.format(cuanto=_cuanto(plazo))}"
        para_el_agente = await self._responder_al_agente(pregunta, en_voz_de_atlas, respuesta, tarea)
        logger.info(f"Atlas le responde al navegador: {para_el_agente}")
        return f"💬 Atlas responde: {para_el_agente}"

    async def _responder_al_agente(self, pedido: str, en_voz_de_atlas: str,
                                   dijo_el_usuario: str, tarea: str) -> str:
        """Convierte la respuesta del usuario en instrucción para el sub-agente.

        La respuesta da por sabido lo que solo Atlas sabe (quién es «mi hermano»):
        no se reenvía tal cual. Si la llamada falla, va en crudo.
        """
        historial = ""
        if self.memoria is not None:
            historial = str(getattr(self.memoria, "compact_history", "") or "")[-3000:]
        try:
            respuesta = await self.api.chat_completion(
                [{"role": "system", "content": _PROMPT_RESPUESTA_AL_AGENTE},
                 {"role": "user", "content": (
                     f"TAREA EN CURSO:\n{tarea}\n\n"
                     f"CONVERSACIÓN RECIENTE CON EL USUARIO:\n{historial or '(sin historial)'}\n\n"
                     f"LO QUE TE PIDIÓ EL SUB-AGENTE:\n{pedido}\n\n"
                     f"COMO SE LO TRASLADASTE AL USUARIO:\n{en_voz_de_atlas}\n\n"
                     f"LO QUE RESPONDIÓ EL USUARIO:\n{dijo_el_usuario}"
                 )}],
                parse_json=False,
                temperature=0.2,
                disable_thinking=True,
                agent_source="conversational",
            )
            if respuesta.get("success"):
                texto = str(respuesta.get("data") or "").strip()
                if texto:
                    return texto
        except Exception as e:
            logger.warning(f"No se pudo componer la respuesta al sub-agente: {e}")
        return f"El usuario respondió: «{dijo_el_usuario}»"


# Firma que espera el orquestador. Se pasa como parámetro para no importar el bucle
# conversacional dentro de la navegación.
ResolverConsulta = Callable[..., Any]
