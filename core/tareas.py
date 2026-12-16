# -*- coding: utf-8 -*-
"""Tareas delegadas en segundo plano, mientras Atlas habla.

Un carril por tarea: en uno ocupado la tarea espera; los distintos corren a la vez.
"""
import asyncio
import datetime
import json
import logging
import math
import os
import re
import shutil
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger('AtlasTareas')

# Tarjeta de la GUI de este contexto. Las tareas de fondo la heredan al crearse
# (`asyncio.create_task` copia el contexto).
tarea_actual: ContextVar[str] = ContextVar("tarea_actual", default="")

CARRILES = ("navegacion_grafica", "busqueda_api", "os_agent", "generacion_imagen", "escritorio")

NOMBRE_DEL_CARRIL = {
    "navegacion_grafica": "navegación web",
    "busqueda_api": "búsqueda",
    "os_agent": "trabajo en el sistema",
    "generacion_imagen": "generación de imagen",
    "escritorio": "manejo de tus programas",
}

PREFIJO_AGENTE = "agente:"

# Carril del Agente OS de otro equipo, `os_agent:<id>`. Una misión por equipo a la vez; la
# principal y el servidor usan `os_agent`.
PREFIJO_OS_EN_EQUIPO = "os_agent:"


def es_carril_de_agente(carril: str) -> bool:
    return str(carril or "").startswith(PREFIJO_AGENTE)


def es_carril_de_equipo(carril: str) -> bool:
    return str(carril or "").startswith(PREFIJO_OS_EN_EQUIPO)


def carril_del_equipo(node_id: str) -> str:
    return f"{PREFIJO_OS_EN_EQUIPO}{node_id}"


def nombre_del_equipo_del_carril(carril: str) -> str:
    """Apodo (o nombre) del equipo de un carril `os_agent:<id>`. Se consulta al registro en cada
    llamada: un cambio se ve al momento.
    """
    node_id = str(carril or "")[len(PREFIJO_OS_EN_EQUIPO):]
    try:
        from core.node_manager import node_manager
        nodo = node_manager._nodos.get(node_id)
        if nodo is not None:
            return nodo.nombre_visible
    except Exception:
        pass
    return node_id or "otro equipo"


def nombre_del_carril(carril: str) -> str:
    """Cómo llamar a un carril delante del usuario, sea fijo o de un agente."""
    if es_carril_de_agente(carril):
        return f"tu agente «{carril[len(PREFIJO_AGENTE):]}»"
    if es_carril_de_equipo(carril):
        return f"trabajo en el sistema en «{nombre_del_equipo_del_carril(carril)}»"
    return NOMBRE_DEL_CARRIL.get(carril, carril)


def _soltar_esperas_en_el_servidor(id_tarea: str) -> int:
    """Suelta en el NodeManager las órdenes en vuelo de esa tarea (ver
    `NodeManager.soltar_llamadas_de_tarea`).
    """
    from core.node_manager import node_manager
    return node_manager.soltar_llamadas_de_tarea(
        id_tarea, "el usuario detuvo la tarea; lo que se mandó al equipo sigue allí hasta su propio plazo")


@dataclass
class Tarea:
    """Una delegación en marcha, con lo justo para anunciarla al terminar."""
    id: str
    carril: str
    descripcion: str
    # Mensaje original del usuario. La respuesta final debe contestar a lo que preguntó,
    # no al encargo reformulado.
    peticion: str
    # Cómo se menciona en el chat, p. ej. "navegación web gráfica" o "Agente OS".
    etiqueta: str
    # Lo usa `_synthesize_and_respond` para redactar el aviso final.
    action_label: str
    category_name: str
    # Convierte lo que devuelve el sub-agente en (resumen_final, resumen_corto).
    resumir: Callable[[Any], tuple]
    # Tarjeta de la GUI, para consultar su progreso real.
    id_en_gui: str = ""
    # Origen del turno que delegó: hoy solo `{"channel": "whatsapp", "chat_id": ...}`. `None` si
    # fue desde el escritorio.
    origen: Optional[dict] = None
    # Destinatario de WhatsApp del resultado, si se declaró al delegar (`send_whatsapp` con solo
    # `to`). Lo cuelga `ConversationalLoop._delegar_al_fondo`.
    para_whatsapp: str = ""
    # Tarea programada cuyo evento respondía el turno que delegó (`p3`), o "". Lo usa el aviso de
    # fin con `Planificador.anotar_visto`.
    programada: str = ""
    estado: str = "en_cola"
    inicio: float = field(default_factory=time.time)
    fin: Optional[float] = None
    resultado: Any = None
    error: str = ""
    # Tarea parada por el usuario desde el chat (`GestorDeTareas.detener`).
    # Acaba en estado «detenida», no «cancelada», y no se anuncia como terminada.
    detener_pedido: bool = False
    # Órdenes en vuelo que `detener` soltó en el servidor.
    esperas_sueltas: int = 0
    # Se dio por detenida, pero no soltó sus órdenes a tiempo y terminó igual.
    # Su resultado se cuenta, indicando que llegó después de la parada.
    tras_detener: bool = False
    _asyncio_task: Any = None
    # Notas del usuario mientras corre la tarea. La crea `GestorDeTareas.lanzar`: un
    # `asyncio.Queue()` por defecto quedaría atado al bucle del import.
    susurros: Any = None
    # Lo hecho hasta ahora, según cuenta la misión. Es función porque cambia en cada turno; lo
    # asigna quien lanza la tarea.
    lo_hecho: Optional[Callable[[], str]] = None
    # Avance que cuenta la misión: turnos o minutos que quedan, programa, lo último visto y hecho.
    # Lo fija quien la lanza; lo lee `resumen_para_atlas`.
    en_vivo: Optional[Callable[[], str]] = None

    @property
    def segundos(self) -> float:
        return (self.fin or time.time()) - self.inicio

    def tomar_susurros(self) -> list:
        """Devuelve y vacía los mensajes que el usuario envió mientras corría la tarea, en orden.
        Quien los lee decide qué hacer con cada uno.
        """
        salida = []
        if self.susurros is None:
            return salida
        while True:
            try:
                salida.append(self.susurros.get_nowait())
            except asyncio.QueueEmpty:
                break
        return salida


class GestorDeTareas:
    """Lanza delegaciones al fondo y avisa cuando terminan."""

    def __init__(self, obtener_gui: Optional[Callable[[], Any]] = None):
        # La GUI se pide al usarla, no al construir: el bucle conversacional nace antes que la
        # ventana y guardarla dejaría un None para siempre.
        self._obtener_gui = obtener_gui or (lambda: None)
        self._tareas: dict = {}
        self._cerrojos: dict = {}
        self._avisos: Optional[asyncio.Queue] = None
        self._contador = 0
        # La pregunta que una tarea de fondo le hace al usuario y espera respuesta.
        # Ver `preguntar_al_usuario`.
        self._pregunta: Optional[asyncio.Future] = None
        self._texto_de_la_pregunta = ""
        # Si la pregunta puso filtro, lo que no lo pase sigue hacia la conversación.
        # Ver `preguntar_al_usuario`.
        self._filtro_de_la_pregunta = None
        # Momento (`time.monotonic`) en que entró la pregunta y en que caducó la última sin
        # respuesta, con su texto. Lo usa `puede_ser_de_la_caducada`.
        self._pregunta_en: Optional[float] = None
        self._caducada_en: Optional[float] = None
        self._texto_caducado = ""

    @property
    def avisos(self) -> asyncio.Queue:
        """Cola de las tareas terminadas. Se crea en el primer uso, no en `__init__`: una
        `asyncio.Queue` creada en un bucle y usada en otro falla solo en runtime.
        """
        if self._avisos is None:
            self._avisos = asyncio.Queue()
        return self._avisos

    def _cerrojo(self, carril: str) -> asyncio.Lock:
        if carril not in self._cerrojos:
            self._cerrojos[carril] = asyncio.Lock()
        return self._cerrojos[carril]

    # Preguntas al usuario desde una tarea de fondo.

    # Una respuesta tardía no es de la siguiente: tras caducar va a la conversación durante
    # `MARGEN_TRAS_UNA_CADUCADA`, más si llega otra pregunta.
    MARGEN_TRAS_UNA_CADUCADA = 60.0

    def hay_pregunta_esperando(self) -> bool:
        return self._pregunta is not None and not self._pregunta.done()

    def _apuntar_caducada(self, pregunta: str) -> None:
        self._caducada_en = time.monotonic()
        self._texto_caducado = str(pregunta or "")

    def puede_ser_de_la_caducada(self) -> bool:
        """Si el mensaje actual puede ser respuesta a una pregunta recién caducada.

        Lo es durante MARGEN_TRAS_UNA_CADUCADA desde la caducidad. Si la pregunta actual
        entró en ese margen, también mientras espera.
        """
        caducada = getattr(self, "_caducada_en", None)
        if caducada is None:
            return False
        ahora, margen = time.monotonic(), float(self.MARGEN_TRAS_UNA_CADUCADA)
        if ahora - caducada < margen:
            return True
        creada = getattr(self, "_pregunta_en", None)
        return creada is not None and caducada <= creada < caducada + margen and ahora - creada < margen

    async def preguntar_al_usuario(self, pregunta: str, sirve=None, plazo: Optional[float] = None) -> str:
        """Deja una pregunta en el buzón y espera la respuesta.

        Con `plazo` (segundos) caduca y devuelve "", nunca un sí. `sirve` decide qué mensajes
        responden. Solo el bucle conversacional lee la cola.
        """
        # El plazo corre desde que se pregunta, no desde que el buzón queda libre:
        # si no, tras una pregunta sin plazo esta nunca caducaría.
        limite = None if plazo is None else time.monotonic() + max(0.0, float(plazo))
        # El buzón es uno: si otra tarea ya pregunta, esta espera su turno. No debe
        # pisar su futuro, o la primera se quedaría esperando a nadie.
        while self.hay_pregunta_esperando():
            if limite is not None and time.monotonic() >= limite:
                # Venció esperando su turno: la de la otra tarea sigue en pie, intacta.
                logger.info(f"[TAREAS] Pregunta sin respuesta en {float(plazo):g} s (esperaba a que el buzón se "
                            f"liberara): se retira. «{pregunta[:120]}»")
                self._apuntar_caducada(pregunta)
                return ""
            await asyncio.sleep(0.25 if limite is None else max(0.0, min(0.25, limite - time.monotonic())))
        futuro = asyncio.get_event_loop().create_future()
        self._pregunta = futuro
        self._pregunta_en = time.monotonic()
        self._texto_de_la_pregunta = pregunta
        self._filtro_de_la_pregunta = sirve
        try:
            if limite is None:
                return await futuro
            try:
                # `shield` evita que `wait_for` cancele el futuro al vencer; se retira en el
                # `finally`. El plazo no incluye la espera del buzón.
                return await asyncio.wait_for(asyncio.shield(futuro), timeout=max(0.0, limite - time.monotonic()))
            except asyncio.TimeoutError:
                if futuro.done() and not futuro.cancelled():
                    return futuro.result()  # Llegó justo al vencer: se acepta la respuesta.
                logger.info(f"[TAREAS] Pregunta sin respuesta en {float(plazo):g} s: se retira. «{pregunta[:120]}»")
                self._apuntar_caducada(pregunta)
                return ""
        finally:
            if not futuro.done():
                futuro.cancel()
            if self._pregunta is futuro:
                self._pregunta = None
                self._pregunta_en = None
                self._texto_de_la_pregunta = ""
                self._filtro_de_la_pregunta = None

    def entregar_respuesta(self, texto: str) -> bool:
        """Entrega el texto a la pregunta en espera. True si era su respuesta: entonces
        no es un turno.

        False si no hay pregunta, es orden de parada, no pasa el filtro o puede
        responder a una caducada.
        """
        if not self.hay_pregunta_esperando():
            return False
        # Una orden de parada no es respuesta: el mensaje va a la conversación, que
        # emite `detener`. Con filtro, solo cuenta un verbo de parar.
        filtro = self._filtro_de_la_pregunta
        if es_orden_de_parada(texto, estricta=filtro is not None):
            return False
        if self.puede_ser_de_la_caducada():
            # Puede responder a una pregunta recién caducada (ver MARGEN_TRAS_UNA_CADUCADA):
            # no se entrega aquí.
            logger.info(f"[TAREAS] «{str(texto)[:60]}» llega justo tras caducar «{self._texto_caducado[:80]}»: va a "
                        f"la conversación, no a «{self._texto_de_la_pregunta[:80]}».")
            return False
        if filtro is not None:
            try:
                if not filtro(texto):
                    return False
            except Exception:
                # Si el filtro falla con una excepción, el mensaje se entrega igual: la misión
                # no puede quedar colgada.
                pass
        self._pregunta.set_result(texto)
        return True

    def susurrar(self, carril: str, texto: str) -> bool:
        """Pasa el mensaje a la tarea de ese carril, sin bloquear. Devuelve True si
        había a quién.

        Los agentes de Atlas van por `agente:<nombre>`: el recado es de Atlas, no
        del usuario.
        """
        tarea = self.carril_ocupado(carril)
        if tarea is None or tarea.susurros is None:
            return False
        tarea.susurros.put_nowait(texto)
        return True

    def lanzar(
        self,
        carril: str,
        corutina: Awaitable,
        peticion: str,
        descripcion: str,
        etiqueta: str,
        action_label: str,
        category_name: str,
        resumir: Callable[[Any], tuple],
        id_en_gui: str = "",
        origen: Optional[dict] = None,
    ) -> Tarea:
        """Arranca la delegación sin esperarla.

        `corutina` es la llamada ya preparada. `resumir` recibe su resultado y da la
        pareja (texto largo para la memoria, texto corto de reserva) para el aviso.
        """
        if carril not in CARRILES and not es_carril_de_agente(carril) and not (
                es_carril_de_equipo(carril) and len(carril) > len(PREFIJO_OS_EN_EQUIPO)):
            raise ValueError(f"Carril desconocido: {carril}. Son {CARRILES}, '{PREFIJO_AGENTE}<nombre>' "
                             f"u '{PREFIJO_OS_EN_EQUIPO}<node_id>'.")

        self._contador += 1
        id_tarea = f"{carril}-{self._contador}"
        id_final_gui = id_en_gui if id_en_gui else id_tarea
        tarea = Tarea(
            id=id_tarea,
            carril=carril,
            descripcion=descripcion,
            peticion=peticion,
            etiqueta=etiqueta,
            action_label=action_label,
            category_name=category_name,
            resumir=resumir,
            id_en_gui=id_final_gui,
            origen=origen,
        )
        # La cola se crea aquí y no en el dataclass: `lanzar` solo se llama dentro del
        # bucle de eventos que correrá la tarea, así que no queda atada a otro.
        tarea.susurros = asyncio.Queue()
        self._tareas[tarea.id] = tarea
        tarea._asyncio_task = asyncio.create_task(self._correr(tarea, corutina))
        logger.info(f"[TAREAS] Lanzada {tarea.id}: {descripcion[:70]}")
        return tarea

    async def _correr(self, tarea: Tarea, corutina: Awaitable) -> None:
        """Espera el turno del carril, ejecuta la tarea y deja el aviso en la cola.

        Avisa siempre, también si falla: una tarea que revienta en silencio deja al
        usuario esperando una respuesta que no llega.
        """
        # Tarjeta de la GUI de esta tarea. Se fija dentro de la corrutina, en su propio contexto de
        # asyncio.
        tarea_actual.set(tarea.id_en_gui or "")
        try:
            async with self._cerrojo(tarea.carril):
                tarea.estado = "en_curso"
                tarea.inicio = time.time()
                tarea.resultado = await corutina
                # Si `detener` ya la dio por detenida y terminó igualmente, se marca
                # `tras_detener` y no se anuncia como recién hecha.
                ya_contada_como_detenida = tarea.detener_pedido and tarea.estado == "detenida"
                tarea.estado = "terminada"
                if ya_contada_como_detenida:
                    tarea.error = ""
                    tarea.tras_detener = True
        except asyncio.CancelledError:
            # «Detenida» si la paró el usuario: su misión queda guardada para un
            # «continúa» (ver `detener`); «cancelada», cualquier otra cancelación.
            tarea.estado = "detenida" if tarea.detener_pedido else "cancelada"
            tarea.error = tarea.estado
            raise
        except Exception as e:
            if tarea.detener_pedido:
                # Un error al soltar los recursos durante una parada cuenta como detenida, no
                # como error.
                tarea.estado = tarea.error = "detenida"
                logger.warning(f"[TAREAS] {tarea.id} se detuvo con un error al soltar: {e}")
            else:
                tarea.estado = "error"
                tarea.error = str(e)
                logger.error(f"[TAREAS] {tarea.id} falló: {e}", exc_info=True)
        finally:
            tarea.fin = time.time()
            if tarea.estado not in ("cancelada", "detenida"):
                try:
                    self.avisos.put_nowait(tarea)
                except Exception:
                    logger.error(f"[TAREAS] No se pudo avisar del final de {tarea.id}")

    # Consultas

    def activas(self) -> list:
        """Las que están corriendo o esperando su turno, de más vieja a más nueva."""
        return [t for t in self._tareas.values() if t.estado in ("en_cola", "en_curso")]

    def carriles_de_equipo_ocupados(self) -> list:
        """Los carriles `os_agent:<equipo>` con una misión viva, sin repetir."""
        vistos = []
        for t in self.activas():
            if es_carril_de_equipo(t.carril) and t.carril not in vistos:
                vistos.append(t.carril)
        return vistos

    def carril_ocupado(self, carril: str) -> Optional[Tarea]:
        """La tarea que tiene tomado ese carril, si la hay."""
        for t in self.activas():
            if t.carril == carril:
                return t
        return None

    def olvidar_las_viejas(self, cuantas: int = 20) -> None:
        """Deja solo las últimas terminadas: el registro no crece sin fin."""
        acabadas = sorted(
            (t for t in self._tareas.values() if t.estado not in ("en_cola", "en_curso")),
            key=lambda x: x.fin or 0,
        )
        for t in acabadas[:max(0, len(acabadas) - cuantas)]:
            self._tareas.pop(t.id, None)

    # Detiene una tarea. El Agente OS guarda su punto de control al cancelarse
    # (os_agent/orchestrator.py::_guardar_al_detener).

    # Espera a que llegue la cancelación antes de contar la tarea como detenida.
    # Una tarea que no suelta el control se da por detenida igual.
    ESPERA_AL_DETENER = 1.0
    # Si no llega en ese segundo, la cancelación se repite. Quien se traga
    # `CancelledError` sigue hasta su próximo `await`.
    REPETIR_CANCELACION_CADA = 0.5
    REPETIR_CANCELACION_HASTA = 60.0

    _ALIAS_DE_CARRIL = {
        "os_agent": ("os", "os_agent", "os_developer", "agente 3", "agente_3", "sistema", "desarrollo"),
        "navegacion_grafica": ("navegacion", "navegacion_grafica", "navigate", "navegador", "agente 2",
                               "agente_2", "web"),
        "busqueda_api": ("busqueda", "busqueda_api", "fast_search", "search", "agente 1", "agente_1"),
        "generacion_imagen": ("imagen", "generacion_imagen", "generar_imagen"),
        "escritorio": ("escritorio", "desktop", "agente 4", "agente_4", "programas", "ventanas"),
    }

    # Nombres de la PC principal; su misión va en el carril `os_agent` a secas. La comparación va
    # sin el relleno inicial (ver `_sin_relleno`).
    _NOMBRES_DE_LA_PRINCIPAL = ("pc", "principal", "pc principal", "equipo principal", "computador",
                                "computadora", "ordenador", "portatil")

    @staticmethod
    def _lista_para_elegir(tareas) -> str:
        """Describe cada tarea: si va o espera, y un trozo de su encargo.

        Solo la etiqueta no basta: dos misiones del Agente OS se confunden.
        """
        partes = []
        for t in tareas:
            encargo = " ".join(str(t.descripcion or "").split())
            corto = encargo[:70].rstrip() + ("…" if len(encargo) > 70 else "")
            partes.append(f"«{t.etiqueta}» ({'en curso' if t.estado == 'en_curso' else 'en cola'}"
                          + (f": «{corto}»" if corto else "") + ")")
        return "; ".join(partes)

    def tarea_a_detener(self, pedido: str = "") -> tuple:
        """Devuelve `(tarea, "")` con la que nombra `pedido` (o la única), o `(None, motivo)`.

        Los agentes de Atlas no entran. Si casan varias, devuelve la lista.
        El trozo del encargo gana al alias.
        """
        vivas = [t for t in self.activas() if not es_carril_de_agente(t.carril)]
        if not vivas:
            return None, "No hay ninguna tarea en marcha que detener."
        pedido = str(pedido or "").strip()
        nucleo = _sin_relleno(_palabras(pedido))
        if not pedido or not nucleo:
            if len(vivas) == 1:
                return vivas[0], ""
            return None, "Hay varias tareas en marcha: " + self._lista_para_elegir(vivas) + ". Di cuál paro."

        def _una(candidatas):
            if len(candidatas) == 1:
                return candidatas[0], ""
            return None, (f"«{pedido}» vale para varias: " + self._lista_para_elegir(candidatas)
                          + ". Di cuál paro (por su encargo).")

        exactas = [t for t in vivas if pedido in (t.carril, t.id, t.id_en_gui)]
        if exactas:
            return _una(exactas)
        # La PC principal: el carril `os_agent` a secas, o su nombre. Sin misión ahí, sigue el
        # resto.
        if nucleo in self._NOMBRES_DE_LA_PRINCIPAL or nucleo == _palabras(_nombre_de_la_principal()):
            principal = [t for t in vivas if t.carril == "os_agent"]
            if principal:
                return _una(principal)

        def _por_trozo(t) -> bool:
            if _casa_con_el_encargo(_palabras(t.etiqueta), nucleo) or \
                    _casa_con_el_encargo(_palabras(t.descripcion), nucleo):
                return True
            if es_carril_de_equipo(t.carril):
                equipo = _palabras(nombre_del_equipo_del_carril(t.carril))
                return bool(equipo) and (_contiene_palabras(equipo, nucleo)
                                         or _contiene_palabras(_palabras(pedido), equipo))
            return False

        def _del_carril(t, base) -> bool:
            return t.carril == base or (base == "os_agent" and es_carril_de_equipo(t.carril))

        por_trozo = [t for t in vivas if _por_trozo(t)]
        alias_de = {c: tuple(_palabras(a) for a in alias) for c, alias in self._ALIAS_DE_CARRIL.items()}
        # Alias exacto: ese carril o lo que lo lleve en su encargo. Si apuntan a tareas distintas,
        # pregunta.
        base = next((c for c, alias in alias_de.items() if nucleo in alias), None)
        if base is not None:
            candidatas = [t for t in vivas if _del_carril(t, base) or t in por_trozo]
            if candidatas:
                return _una(candidatas)
        if por_trozo:
            return _una(por_trozo)
        base = next((c for c, alias in alias_de.items() if any(_contiene_palabras(nucleo, a) for a in alias)),
                    None)
        candidatas = [t for t in vivas if base is not None and _del_carril(t, base)]
        if candidatas:
            return _una(candidatas)
        return None, (f"No encuentro ninguna tarea en marcha que sea «{pedido}». Las que hay: "
                      + self._lista_para_elegir(vivas) + ".")

    async def detener(self, pedido: str = "", soltar_esperas: Optional[Callable[[str], int]] = None) -> tuple:
        """Para la tarea que nombra `pedido` o la única en marcha. Devuelve
        `(tarea, motivo)`: la tarea, o `None` y por qué.

        Espera hasta `ESPERA_AL_DETENER` y suelta sus esperas en el servidor. No avisa a nadie.
        """
        tarea, motivo = self.tarea_a_detener(pedido)
        if tarea is None:
            return None, motivo
        tarea.detener_pedido = True
        corriendo = tarea._asyncio_task
        if corriendo is not None and not corriendo.done():
            corriendo.cancel()
            try:
                await asyncio.wait({corriendo}, timeout=self.ESPERA_AL_DETENER)
            except Exception:
                pass
            if not corriendo.done():
                self._insistir_en_la_cancelacion(tarea)
        if tarea.estado in ("en_cola", "en_curso"):
            tarea.estado = tarea.error = "detenida"
            tarea.fin = time.time()
        try:
            tarea.esperas_sueltas = int((soltar_esperas or _soltar_esperas_en_el_servidor)(
                tarea.id_en_gui or tarea.id) or 0)
        except Exception as e:
            tarea.esperas_sueltas = 0
            logger.warning(f"[TAREAS] No pude soltar las esperas de {tarea.id} en el servidor: {e}")
        logger.info(f"[TAREAS] Detenida {tarea.id} a petición del usuario ({tarea.estado}).")
        return tarea, ""

    def _insistir_en_la_cancelacion(self, tarea: Tarea) -> None:
        """Repite la cancelación cada `REPETIR_CANCELACION_CADA` hasta que acabe la tarea o
        venza `REPETIR_CANCELACION_HASTA`.

        Lo que espera va protegido: `_run_command` mata su proceso con `shield`.
        """
        corriendo = tarea._asyncio_task

        async def _insistir():
            hasta = time.monotonic() + self.REPETIR_CANCELACION_HASTA
            while not corriendo.done() and time.monotonic() < hasta:
                corriendo.cancel()
                await asyncio.sleep(self.REPETIR_CANCELACION_CADA)
            if not corriendo.done():
                logger.warning(f"[TAREAS] {tarea.id} sigue sin soltar la cancelación tras "
                               f"{self.REPETIR_CANCELACION_HASTA:g} s.")

        try:
            vigia = asyncio.ensure_future(_insistir())
        except Exception as e:
            logger.warning(f"[TAREAS] No pude insistir en la cancelación de {tarea.id}: {e}")
            return
        # Guarda la referencia: sin ella el recolector se lleva la tarea.
        vigias = getattr(self, "_vigias_de_cancelacion", None)
        if vigias is None:
            vigias = self._vigias_de_cancelacion = set()
        vigias.add(vigia)
        vigia.add_done_callback(vigias.discard)

    def resumen_para_atlas(self) -> str:
        """Resume lo que hay en marcha, para el contexto del conversacional.

        Progreso y sub-pasos salen de la tarjeta de Tareas que ve el usuario: ambos ven
        el mismo dato.
        """
        activas = self.activas()
        if not activas:
            return ""

        lineas = ["## TAREAS TUYAS EN MARCHA AHORA MISMO", ""]
        for t in activas:
            minutos = int(t.segundos // 60)
            segundos = int(t.segundos % 60)
            cuanto = f"{minutos} min {segundos} s" if minutos else f"{segundos} s"
            estado = "esperando a que se libere el carril" if t.estado == "en_cola" else "en curso"
            # Indica el equipo si no es la principal.
            # Hace falta para distinguir dos misiones del Agente OS a la vez.
            donde = (f", en «{nombre_del_equipo_del_carril(t.carril)}»"
                     if es_carril_de_equipo(t.carril) and "«" not in (t.etiqueta or "") else "")
            # Si la lanzó una tarea programada, se indica cuál: lo que el sistema despertó solo y
            # lo que corre ahora son la misma cosa.
            de_cual = f"; la lanzó tu programada {t.programada}" if getattr(t, "programada", "") else ""
            lineas.append(f"- **{t.etiqueta}** ({estado}{donde}, lleva {cuanto}{de_cual}): {t.descripcion}")
            # Por dónde va ahora, según lo cuenta la misión; ver `Tarea.en_vivo`.
            en_vivo = getattr(t, "en_vivo", None)
            if callable(en_vivo) and t.estado == "en_curso":
                try:
                    ahora = " ".join(str(en_vivo() or "").split())
                except Exception:
                    ahora = ""
                if ahora:
                    lineas.append(f"    Ahora: {ahora[:600]}")

            tarjeta = self._tarjeta(t)
            if not tarjeta:
                continue
            pasos = tarjeta.get("steps") or []
            if pasos:
                hechos = sum(1 for p in pasos if p.get("status") == "completed")
                lineas.append(f"    Progreso: {hechos} de {len(pasos)} pasos.")
                for p in pasos:
                    marca = {"completed": "hecho", "in_progress": "EN CURSO", }.get(
                        p.get("status"), "pendiente")
                    lineas.append(f"      - [{marca}] {p.get('content', '')}")
            elif tarjeta.get("progress") and not tarjeta.get("indeterminado"):
                # Sin lista de pasos no hay progreso: manda −1 y la tarjeta queda `indeterminado`.
                lineas.append(f"    Progreso estimado: {tarjeta['progress']}%.")

        lineas.append("")
        lineas.append(
            "Si el usuario pregunta cómo va, cuéntale esto con tus palabras. NO digas "
            "que ya está hecho: cuando termine te llegará el resultado y lo anuncias tú. "
            "Esos pasos los escribe el agente y pueden ir atrasados: no afirmes qué está haciendo "
            "ahora ni que no ha tocado algo, porque no lo ves; di lo que sabes y que aún no tienes su parte."
        )
        if any(callable(getattr(t, "en_vivo", None)) for t in activas):
            # La línea «Ahora:» la pone el sistema en cada turno, no el agente.
            lineas.append(
                "La línea «Ahora:» sí está al día (la pone el sistema): cuéntala en presente, como parte («va por…», "
                "«ahora está…»), sin darla por terminada."
            )

        if self.hay_pregunta_esperando() and self.puede_ser_de_la_caducada():
            # Lo escrito en este turno puede contestar a una pregunta ya caducada, no a la actual.
            lineas.append("")
            lineas.append(
                f"ATENCIÓN: una de esas tareas está esperando a que el usuario conteste a esto: "
                f"«{self._texto_de_la_pregunta}». Pero hace nada se quedó sin respuesta otra pregunta suya, que ya "
                f"caducó («{' '.join(self._texto_caducado.split())[:200]}»), y lo que escriba en este momento puede "
                f"ser para aquella: por eso te llega a ti y no a la tarea. Si es una respuesta (un número, un «sí», un "
                f"«no»), no la des por buena para ninguna de las dos: dile que la anterior ya no vale y que, si es "
                f"para la que espera ahora, se la conteste otra vez. Una orden de parar («para», «detente») es para "
                f"que la detengas con `detener`."
            )
        elif self.hay_pregunta_esperando():
            lineas.append("")
            lineas.append(
                f"ATENCIÓN: una de esas tareas está esperando a que el usuario conteste "
                f"a esto: «{self._texto_de_la_pregunta}». Lo próximo que escriba se lo "
                f"llevará ella, no tú. Si te habla de otra cosa antes, recuérdale que "
                f"sigues esperando ese dato. Una orden de parar («para», «detente») sí te "
                f"llega a ti: es para que la detengas con `detener`."
            )
        return "\n".join(lineas)

    def _tarjeta(self, tarea: Tarea) -> dict:
        """La tarjeta de la sección Tareas de la GUI, si esta tarea tiene una."""
        registro = getattr(self._obtener_gui(), "tasks_registry", None)
        if not isinstance(registro, dict) or not tarea.id_en_gui:
            return {}
        return registro.get(tarea.id_en_gui) or {}


# Tareas programadas: recordatorios y vigilancias. A su hora entra un evento en
# la cola de Atlas. La hora es la del usuario, no la del servidor (UTC).

# Nombres de los días; el índice es el de `datetime.weekday()`.
DIAS_DE_LA_SEMANA = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")

# Retraso a partir del cual se marca «llega tarde». El bucle mira cada medio
# minuto: un retraso mayor indica que el proceso estaba parado.
TOLERANCIA_DE_UNA_PROGRAMADA = 10 * 60

# Tope del texto de «lo visto»: sirve para comparar, no para archivar.
# Una página entera hincharía el prompt. El evento lleva un tope menor.
TOPE_DE_LO_VISTO = 4000
TOPE_DE_LO_VISTO_EN_EL_EVENTO = 2000

# Lo más lejos que se programa. Sin tope, «cada 1e300 horas» se guardaría
# sin error y la pasada reventaría al convertirlo en fecha.
TOPE_EN_MINUTOS = 366 * 24 * 60
TOPE_CADA_HORAS = 366 * 24

# Lo que se repite más seguido que cada 15 minutos caduca: `durante_minutos`,
# una hora por defecto y un día como mucho.
MINIMO_CADA_MINUTOS = 1
SEGUIDO_ES_MENOS_DE_MINUTOS = 15
DURA_SIN_DECIRLO_MINUTOS = 60
TOPE_DE_LO_SEGUIDO_MINUTOS = 24 * 60

# Si una programada hecha sale del disco, también desaparece de la vista.
HORAS_DE_HECHA_A_LA_VISTA = 3
HECHAS_A_LA_VISTA = 5

# Espera a que vuelva la conexión de WhatsApp antes de dar por fallida una
# programada. Si el motor está caído, no se espera más.
ESPERA_POR_WHATSAPP = 5 * 60

# Tope de una vuelta que no se cierra: pasado este tiempo se da por terminada,
# para que una vigilancia no quede muda.
TOPE_EN_CURSO = 3 * 3600

# Reintentos de una ocurrencia no entregada porque Atlas se reinició.
# Si se reinicia siempre al atenderla, no se insiste.
REINTENTOS_TRAS_REINICIO = 3

#: Lo que se le dice cuando un evento (no él) intenta programar o cambiar algo.
NO_SE_PROGRAMA_DESDE_UN_EVENTO = "Desde un aviso no puedo programar nada nuevo; si lo quieres, pídemelo tú."
NO_SE_CAMBIA_DESDE_UN_EVENTO = ("Desde un aviso no puedo cambiar lo que tienes programado (solo quitar o "
                                "pausar este mismo); si quieres otra cosa, pídemelo tú.")

#: Lo que lleva el evento de la última vuelta de una repetición que caduca.
ES_LA_ULTIMA_VEZ = ("ES LA ÚLTIMA VEZ: esta repetición caduca ahora y sale de LO QUE TIENES PROGRAMADO. Díselo siempre, "
                    "aunque no haya nada nuevo que contarle (esta vez no vale `callar`); si ves que le sirve que siga, "
                    "que te lo pida él: desde aquí no puedes programarla tú.")
# Cierre de la lista de lo programado: lo que se diga que se vigila o repite
# tiene que estar ahí.
LO_QUE_NO_ESTA_AQUI = ("Esto es TODO lo que tienes activo: el sistema te despierta solo a la hora de cada una (te llega "
                       "su evento) y entonces la haces tú. Si te pregunta qué tienes activo, pendiente, programado o «en "
                       "memoria», es esto: díselo entero, cada una con su cuándo (también tu repaso de la mañana). Lo "
                       "que no esté aquí, ni en TAREAS TUYAS EN MARCHA, no lo tienes: no digas que lo vigilas, que lo "
                       "repetirás ni que avisarás cuando pase; si hace falta, prográmalo.")


def _llano(texto) -> str:
    """Minúsculas, sin tildes y con un espacio entre palabras: "Miércoles" = "miercoles"."""
    import unicodedata
    descompuesto = unicodedata.normalize("NFKD", str(texto or "").lower())
    return " ".join("".join(c for c in descompuesto if not unicodedata.combining(c)).split())


# Nombrar una tarea para detenerla

#: Lo que va delante del nombre de una tarea sin nombrarla: «la de Docker», «lo
#: de la web», «mi pc», «la tarea del proyector».
_RELLENO_DE_DELANTE = frozenset({"la", "el", "lo", "los", "las", "mi", "mis", "tu", "su", "de", "del", "al", "a",
                                 "que", "eso", "esa", "ese", "esto", "esta", "este", "un", "una", "tarea",
                                 "mision"})


def _palabras(texto) -> str:
    """Texto en minúsculas, sin acentos ni signos, con las palabras separadas por un
    espacio. Así se compara por palabra, no por subcadena («os» no casa con «vuelos»).
    """
    return " ".join(re.sub(r"[^0-9a-z]+", " ", _llano(texto)).split())


def _sin_relleno(palabras: str) -> str:
    trozos = str(palabras or "").split()
    while trozos and trozos[0] in _RELLENO_DE_DELANTE:
        trozos.pop(0)
    return " ".join(trozos)


def _contiene_palabras(texto: str, buscado: str) -> bool:
    """Si `buscado` aparece en `texto` como palabras enteras y seguidas. Ambos deben
    venir de `_palabras`.
    """
    return bool(buscado) and f" {buscado} " in f" {texto} "


#: Las que no distinguen un encargo de otro («los vuelos a Lima» = vuelos, lima).
_PALABRAS_DE_PASO = frozenset({"de", "del", "la", "el", "lo", "los", "las", "a", "al", "en", "con", "y", "e",
                               "o", "u", "para", "por", "un", "una", "que", "su", "sus", "mi", "mis"})


def _casa_con_el_encargo(texto: str, nucleo: str) -> bool:
    """Si `nucleo` nombra lo que dice `texto`: seguido, o con todas sus palabras con
    contenido presentes, como en un resumen.
    """
    if _contiene_palabras(texto, nucleo):
        return True
    utiles = [p for p in nucleo.split() if p not in _PALABRAS_DE_PASO]
    palabras = set(texto.split())
    return bool(utiles) and all(p in palabras for p in utiles)


def _nombre_de_la_principal() -> str:
    """El nombre (o apodo) del equipo principal, cuya misión va en `os_agent`."""
    try:
        from core.node_manager import node_manager
        nodo = node_manager._nodos.get(getattr(node_manager, "_nodo_activo_id", None))
        return (getattr(nodo, "nombre_visible", "") or "") if nodo is not None else ""
    except Exception:
        return ""


# Órdenes de parada que, si son el mensaje entero, no cuentan como respuesta.
# Sin «alto», que también puede serlo.
_PARAR = r"(?:para|paralo|parala|paren|parar|detente|deten|detenlo|detenla|detener|stop|basta|aborta|abortalo|abortala)"
_DEJAR = r"(?:dejalo|dejala|dejalo estar|dejalo asi|dejalo ahi|dejala ahi)"
_CANCELAR = r"(?:cancela|cancelalo|cancelala|cancelar)"
_OBJETO_DE_PARADA = (r"(?:la tarea|la mision|el trabajo|todo|eso|esto|lo que estas haciendo|lo que haces|ya|ahi|"
                     r"ahora|ahora mismo|por favor|porfa|ya mismo)")
_ORDEN_DE_PARADA_RE = re.compile(
    r"^(?:(?:no|oye|atlas|vale|bueno|mejor|espera|ya)\s+)*"
    rf"(?:(?:{_PARAR}|{_DEJAR})(?:\s+{_OBJETO_DE_PARADA})*"
    rf"|{_CANCELAR}(?:\s+{_OBJETO_DE_PARADA})+)"
    rf"(?:\s+(?:{_PARAR}|{_DEJAR})(?:\s+{_OBJETO_DE_PARADA})*)*$")


def es_orden_de_parada(texto: str, estricta: bool = False) -> bool:
    """Si el mensaje entero es orden de parar («para», «stop», «cancela la tarea»);
    «para mañana» no.

    Con `estricta` (ante un permiso) hace falta un verbo de parar o cancelar:
    «no, déjalo» es un «no».
    """
    plano = _palabras(texto)
    if not plano or len(plano.split()) > 8:
        return False
    if not _ORDEN_DE_PARADA_RE.match(plano):
        return False
    if estricta:
        return bool(re.search(rf"\b(?:{_PARAR}|{_CANCELAR})\b", plano))
    return True


def _dias_por_nombre() -> dict:
    tabla = {}
    for i, dia in enumerate(DIAS_DE_LA_SEMANA):
        llano = _llano(dia)
        for forma in (llano, llano[:3]):
            tabla[forma] = (i,)
    laborables, finde, todos = (0, 1, 2, 3, 4), (5, 6), tuple(range(7))
    tabla.update({"laborables": laborables, "entre semana": laborables, "fin de semana": finde,
                  "fines de semana": finde, "finde": finde, "todos los dias": todos,
                  "diario": todos, "a diario": todos, "cada dia": todos})
    return tabla


_DIAS_POR_NOMBRE = _dias_por_nombre()


def dias_de(valor) -> Optional[list]:
    """Convierte `["lunes", "jueves"]`, `"lunes y jueves"` o `"laborables"` en índices
    (`[0, 3]`).

    `[]` si no vino nada (cada día); `None` si algo no es un día.
    """
    if valor in (None, "", [], ()):
        return []
    if isinstance(valor, str):
        trozos = [t for t in re.split(r"\s*(?:,|;|/|\by\b|\be\b)\s*", _llano(valor)) if t.strip()]
    elif isinstance(valor, (list, tuple)):
        trozos = list(valor)
    else:
        return None
    dias = set()
    for trozo in trozos:
        if isinstance(trozo, int) and not isinstance(trozo, bool) and 0 <= trozo <= 6:
            dias.add(trozo)
            continue
        clave = re.sub(r"^(?:todos los|los|las|el|la|cada)\s+(?=\w)", "", _llano(trozo)) or _llano(trozo)
        if _llano(trozo) in _DIAS_POR_NOMBRE:
            clave = _llano(trozo)
        hallado = _DIAS_POR_NOMBRE.get(clave)
        if hallado is None and clave.endswith("s"):
            hallado = _DIAS_POR_NOMBRE.get(clave[:-1])      # "los sábados", "domingos"
        if hallado is None:
            return None
        dias.update(hallado)
    return sorted(dias)


def hora_de(valor) -> Optional[tuple]:
    """`"18:00"`, `"6:30 pm"`, `"7am"`, `"18h"` -> `(h, m)`; None si no es una hora."""
    texto = str(valor or "").strip().lower().replace(" ", "")
    for largo, corto in (("a.m.", "am"), ("p.m.", "pm"), ("a.m", "am"), ("p.m", "pm")):
        texto = texto.replace(largo, corto)
    hallada = re.fullmatch(r"(\d{1,2})(?:[:.h](\d{2}))?(?:h|hs)?(am|pm)?", texto)
    if not hallada:
        return None
    horas, minutos = int(hallada.group(1)), int(hallada.group(2) or 0)
    if hallada.group(3) == "pm" and horas < 12:
        horas += 12
    elif hallada.group(3) == "am" and horas == 12:
        horas = 0
    if not (0 <= horas <= 23 and 0 <= minutos <= 59):
        return None
    return horas, minutos


def fecha_de(valor, hoy: "datetime.date") -> Optional["datetime.date"]:
    """`"2026-11-02"`, `"2/11"`, `"hoy"`, `"mañana"` -> la fecha; None si no lo es."""
    texto = _llano(valor)
    relativas = {"hoy": 0, "manana": 1, "pasado manana": 2, "pasadomanana": 2}
    if texto in relativas:
        return hoy + datetime.timedelta(days=relativas[texto])
    try:
        iso = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", texto)
        if iso:
            return datetime.date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        corta = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?", texto)
        if corta:
            anio = int(corta.group(3)) if corta.group(3) else hoy.year
            anio += 2000 if anio < 100 else 0
            fecha = datetime.date(anio, int(corta.group(2)), int(corta.group(1)))
            if not corta.group(3) and fecha < hoy:
                fecha = fecha.replace(year=fecha.year + 1)  # «2/1» dicho en diciembre cae el año siguiente.
            return fecha
    except ValueError:
        return None
    return None


def _numero(valor) -> Optional[float]:
    if valor in (None, "") or isinstance(valor, bool):
        return None
    try:
        return float(str(valor).replace(",", ".").split()[0])
    except (ValueError, IndexError):
        return None


def _es_si(valor) -> bool:
    if isinstance(valor, str):
        return _llano(valor) in ("true", "si", "1", "yes")
    return valor is True or valor == 1


def _a_su_hora(fecha: "datetime.date", hora: tuple, tz) -> "datetime.datetime":
    """Esa fecha a esa hora de pared, en la zona `tz` (la del usuario)."""
    return datetime.datetime(fecha.year, fecha.month, fecha.day, hora[0], hora[1],
                             tzinfo=tz or datetime.timezone.utc)


def _pared_de_una_vez(regla: dict) -> Optional[tuple]:
    """`(fecha, (h, m))` de una vez pedida con fecha y hora, o None."""
    hora = hora_de(regla.get("hora")) if regla.get("hora") else None
    if hora is None or not isinstance(regla.get("fecha"), str):
        return None
    try:
        return datetime.date.fromisoformat(regla["fecha"]), hora
    except ValueError:
        return None


def _es_de_pared(regla) -> bool:
    """Si la regla fija una hora de pared: su próxima se recalcula si cambia el reloj
    del usuario. `cada_horas` y «dentro de N minutos» no dependen de la zona.
    """
    if not isinstance(regla, dict):
        return False
    return regla.get("tipo") in ("diaria", "semanal") or (
        regla.get("tipo") == "una_vez" and _pared_de_una_vez(regla) is not None)


def regla_de(datos: dict, ahora: "datetime.datetime") -> tuple:
    """Devuelve `(regla, "")` con los campos del JSON, o `(None, motivo)`.

    Por precedencia: `en_minutos`, `fecha` + `hora`, `cada_horas` o `cada_minutos`,
    y `hora` sola o con `dias`.
    """
    tz = ahora.tzinfo
    crudo_hora = datos.get("hora")
    hora = hora_de(crudo_hora) if crudo_hora not in (None, "") else None
    if crudo_hora not in (None, "") and hora is None:
        return None, f"no entendí la hora «{crudo_hora}»"
    dias = dias_de(datos.get("dias"))
    if dias is None:
        return None, f"no entendí los días «{datos.get('dias')}»"
    en_minutos = _numero(datos.get("en_minutos"))
    cada_horas = _numero(datos.get("cada_horas"))
    cada_minutos = _numero(datos.get("cada_minutos"))
    crudo_fecha = datos.get("fecha")
    if cada_horas is None and cada_minutos is not None:
        if not math.isfinite(cada_minutos):
            return None, f"no entendí cada cuántos minutos («{datos.get('cada_minutos')}»)"
        cada_horas = cada_minutos / 60.0
    # Con repetición, `en_minutos` indica cuándo empieza, no el intervalo.
    se_repite = cada_horas is not None and crudo_fecha in (None, "")

    # Rechaza infinitos y NaN. Si pasaran, una regla «cada inf horas» quedaría
    # guardada y reventaría la pasada del planificador al convertirla en fecha.
    if en_minutos is not None:
        if not math.isfinite(en_minutos):
            return None, f"no entendí en cuántos minutos («{datos.get('en_minutos')}»)"
        if en_minutos <= 0:
            return None, "dentro de cero minutos no es más tarde"
        if en_minutos > TOPE_EN_MINUTOS:
            return None, "más allá de un año no lo programo con minutos: dime la fecha"
        if not se_repite:
            return {"tipo": "una_vez", "momento": (ahora + datetime.timedelta(minutes=en_minutos)).timestamp()}, ""
    if crudo_fecha not in (None, ""):
        fecha = fecha_de(crudo_fecha, ahora.date())
        if fecha is None:
            return None, f"no entendí la fecha «{crudo_fecha}»"
        if hora is None:
            return None, "me faltó la hora para ese día"
        if fecha.year > ahora.year + 10:
            return None, "tan lejos no lo programo"
        momento = _a_su_hora(fecha, hora, tz)
        if momento <= ahora:
            return None, f"esa hora ya pasó (para ti son las {ahora:%H:%M} del {ahora:%d/%m})"
        # Guarda también la fecha y la hora de pared. Si el usuario se muda antes de que toque,
        # `proxima_tras` la recalcula.
        return {"tipo": "una_vez", "momento": momento.timestamp(), "fecha": fecha.isoformat(),
                "hora": f"{hora[0]:02d}:{hora[1]:02d}"}, ""
    if cada_horas is not None:
        if not math.isfinite(cada_horas):
            return None, f"no entendí cada cuántas horas («{datos.get('cada_horas')}»)"
        minutos = cada_horas * 60.0
        if minutos < MINIMO_CADA_MINUTOS - 1e-9:
            return None, "más seguido que cada minuto no lo programo"
        if cada_horas > TOPE_CADA_HORAS:
            return None, "más espaciado que una vez al año no lo programo"
        if en_minutos is not None:
            desde = ahora + datetime.timedelta(minutes=en_minutos)
        else:
            desde = _a_su_hora(ahora.date(), hora, tz) if hora else ahora
        regla = {"tipo": "cada_horas", "horas": cada_horas, "desde": desde.timestamp()}
        # Caducidad. Lo que se repite más seguido que un cuarto de hora caduca siempre
        # (ver MINIMO_CADA_MINUTOS).
        durante, crudo_durante = _numero(datos.get("durante_minutos")), datos.get("durante_minutos")
        if durante is None and _numero(datos.get("durante_horas")) is not None:
            durante, crudo_durante = _numero(datos.get("durante_horas")) * 60.0, datos.get("durante_horas")
        seguido = minutos < SEGUIDO_ES_MENOS_DE_MINUTOS - 1e-9
        if durante is not None:
            if not math.isfinite(durante) or durante <= 0:
                return None, f"no entendí durante cuánto tiempo («{crudo_durante}»)"
            if durante > TOPE_EN_MINUTOS:
                return None, "más de un año repitiéndose no lo dejo"
        elif seguido:
            durante = float(DURA_SIN_DECIRLO_MINUTOS)
        if seguido and durante > TOPE_DE_LO_SEGUIDO_MINUTOS:
            return None, ("algo tan seguido no lo dejo más de un día: dime hasta cuándo (un día como mucho) o que lo "
                          "haga cada cuarto de hora o más")
        if durante is not None:
            regla["hasta"] = (max(desde, ahora) + datetime.timedelta(minutes=durante)).timestamp()
        return regla, ""
    if hora is not None:
        texto_hora = f"{hora[0]:02d}:{hora[1]:02d}"
        if dias and len(dias) < 7:
            return {"tipo": "semanal", "hora": texto_hora, "dias": dias}, ""
        return {"tipo": "diaria", "hora": texto_hora}, ""
    return None, "me faltó cuándo: una hora, una fecha, unos días o cada cuántas horas"


def proxima_tras(regla: dict, momento: "datetime.datetime") -> Optional["datetime.datetime"]:
    """Primera vez que le toca a `regla` estrictamente después de `momento` (en la
    zona del usuario); None si ya no le toca.
    """
    tz = momento.tzinfo
    tipo = regla.get("tipo")
    if tipo == "una_vez":
        # Con hora de pared, se usa esa hora en el reloj actual del usuario. Las de
        # «dentro de N minutos» y las guardadas sin hora de pared usan su instante.
        pared = _pared_de_una_vez(regla)
        cuando = (_a_su_hora(pared[0], pared[1], tz) if pared
                  else datetime.datetime.fromtimestamp(float(regla["momento"]), tz))
        return cuando if cuando > momento else None
    if tipo == "cada_horas":
        # Paso en segundos, redondeado al milisegundo para no acumular error de coma
        # flotante.
        paso = round(float(regla["horas"]) * 3600.0, 3)
        desde, ts = float(regla["desde"]), momento.timestamp()
        if ts < desde - 1e-3:
            cuando = desde
        else:
            # Estrictamente después de `ts`. La resta en coma flotante puede caer una
            # millonésima bajo un múltiplo del paso: se suma 1e-6 antes de `floor`.
            vueltas = int(math.floor((ts - desde) / paso + 1e-6)) + 1
            cuando = desde + vueltas * paso
            if cuando <= ts:
                cuando += paso
        # Una repetición que caduca (`hasta`) deja de tocar pasado ese instante.
        if regla.get("hasta") is not None and cuando > float(regla["hasta"]) + 1.0:
            return None
        return datetime.datetime.fromtimestamp(cuando, tz)
    if tipo in ("diaria", "semanal"):
        hora = hora_de(regla.get("hora"))
        if hora is None:
            return None
        validos = set(regla.get("dias") or range(7)) if tipo == "semanal" else set(range(7))
        for adelante in range(8):
            candidato = _a_su_hora(momento.date() + datetime.timedelta(days=adelante), hora, tz)
            if candidato > momento and candidato.weekday() in validos:
                return candidato
    return None


def describir_regla(regla: dict, tz=None) -> str:
    """"cada día a las 18:00", "los lunes y jueves a las 07:00", "cada 3 horas"..."""
    tipo = regla.get("tipo")
    if tipo == "una_vez":
        pared = _pared_de_una_vez(regla)
        if pared:
            return (f"una vez, el {DIAS_DE_LA_SEMANA[pared[0].weekday()]} {pared[0]:%d/%m} "
                    f"a las {pared[1][0]:02d}:{pared[1][1]:02d}")
        cuando = datetime.datetime.fromtimestamp(float(regla["momento"]), tz or datetime.timezone.utc)
        return f"una vez, el {DIAS_DE_LA_SEMANA[cuando.weekday()]} {cuando:%d/%m} a las {cuando:%H:%M}"
    if tipo == "diaria":
        return f"cada día a las {regla.get('hora')}"
    if tipo == "semanal":
        plural = [DIAS_DE_LA_SEMANA[d] + ("s" if d >= 5 else "") for d in regla.get("dias") or []]
        dichos = " y ".join(plural) if len(plural) < 3 else ", ".join(plural[:-1]) + " y " + plural[-1]
        return f"los {dichos} a las {regla.get('hora')}"
    if tipo == "cada_horas":
        horas = float(regla.get("horas") or 0)
        if horas < 1:
            minutos = round(horas * 60)
            dicho = "cada minuto" if minutos <= 1 else f"cada {minutos} minutos"
        elif horas == 1:
            dicho = "cada hora"
        else:
            dicho = f"cada {horas:g} horas".replace(".", ",")
        if regla.get("hasta") is not None:
            fin = datetime.datetime.fromtimestamp(float(regla["hasta"]), tz or datetime.timezone.utc)
            dicho += f", hasta el {DIAS_DE_LA_SEMANA[fin.weekday()]} {fin:%d/%m} a las {fin:%H:%M}"
        return dicho
    return "cuando tocaba"


def _cuando_legible(ts, ahora: "datetime.datetime") -> str:
    """"hoy a las 18:00", "mañana a las 07:00", "el sábado 31/10 a las 18:00"."""
    if not ts:
        return "nunca"
    cuando = datetime.datetime.fromtimestamp(float(ts), ahora.tzinfo)
    dias = (cuando.date() - ahora.date()).days
    dia = {0: "hoy", 1: "mañana", -1: "ayer"}.get(
        dias, f"el {DIAS_DE_LA_SEMANA[cuando.weekday()]} {cuando:%d/%m}")
    return f"{dia} a las {cuando:%H:%M}"


def _origen_para_guardar(por, origen) -> dict:
    """Por dónde avisar: lo que diga `por` o, si no dice nada, el canal del turno.
    `chat_id` vacío en WhatsApp es el chat "Tú", que se busca al despertar.
    """
    por = _llano(por)
    origen = dict(origen) if isinstance(origen, dict) else {}
    if por in ("whatsapp", "wa", "wasap", "chat tu", "tu"):
        return {"channel": "whatsapp",
                "chat_id": origen.get("chat_id") if origen.get("channel") == "whatsapp" else None}
    if por in ("panel", "gui", "chat", "web", "escritorio"):
        return {"channel": "gui", "chat_id": None}
    if origen.get("channel") in ("whatsapp", "gui"):
        return {"channel": origen["channel"], "chat_id": origen.get("chat_id")}
    return {"channel": "gui", "chat_id": None}


def _ahora_del_usuario() -> "datetime.datetime":
    from core.entorno import ahora_del_usuario
    return ahora_del_usuario()


def _zona_del_usuario_conocida() -> bool:
    try:
        from core.entorno import zona_del_usuario
        return zona_del_usuario().origen != "desconocida"
    except Exception:
        return False


def _firma_de_la_zona_del_usuario() -> str:
    """Firma del reloj del usuario (nombre de la zona y desfase actual): si cambia, la
    próxima se recalcula. Cubre también el desfase fijo de `esta_maquina`.
    """
    try:
        from core.entorno import zona_del_usuario
        zona = zona_del_usuario()
        if zona.tz is None:
            return "desconocida"
        desfase = datetime.datetime.now(datetime.timezone.utc).astimezone(zona.tz).utcoffset()
        return f"{zona.nombre}|{desfase}"
    except Exception:
        return ""


def _zona_dicha(valor) -> Optional[Any]:
    """Zona del JSON (`zona`) cuando no se conoce la del usuario: nombre IANA
    ("America/Bogota") o desfase ("-05:00", "UTC-5"). None si no lo parece.
    """
    texto = str(valor or "").strip()
    if not texto or len(texto) > 64:
        return None
    if "/" in texto:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(texto)
        except Exception:
            return None
    if texto.lower() in ("utc", "gmt", "z"):
        return datetime.timezone.utc
    hallado = re.fullmatch(r"(?:utc|gmt)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?", texto.lower())
    if not hallado:
        return None
    minutos = int(hallado.group(2)) * 60 + int(hallado.group(3) or 0)
    if minutos > 14 * 60:
        return None
    return datetime.timezone(datetime.timedelta(minutes=-minutos if hallado.group(1) == "-" else minutos), texto)


def _finito(valor, nulo: bool = True) -> bool:
    """Un instante que `datetime` sabe leer (en Windows, hasta el año 3000)."""
    if valor is None:
        return nulo
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return False
    return math.isfinite(valor) and abs(valor) < 3.2e10


def _motivo_de_rota(p: dict) -> str:
    """Motivo por el que una programada del disco no se puede usar, o "" si está bien.

    Se valida al cargar: un campo roto, como una `proxima` en texto, haría fallar
    toda la pasada.
    """
    regla = p.get("regla") or {}
    tipo = regla.get("tipo")
    if tipo == "una_vez":
        if not _finito(regla.get("momento"), nulo=False):
            return "su momento no es una fecha"
        if (regla.get("fecha") or regla.get("hora")) and _pared_de_una_vez(regla) is None:
            return "su fecha u hora no se entienden"
    elif tipo == "cada_horas":
        horas = regla.get("horas")
        if not _finito(horas, nulo=False) or not (MINIMO_CADA_MINUTOS / 60.0 - 1e-9 <= horas <= TOPE_CADA_HORAS):
            return "cada cuántas horas no es un número válido"
        if not _finito(regla.get("desde"), nulo=False):
            return "desde cuándo no es una fecha"
        if not _finito(regla.get("hasta")):
            return "hasta cuándo no es una fecha"
    elif tipo in ("diaria", "semanal"):
        if hora_de(regla.get("hora")) is None:
            return "su hora no es una hora"
        if tipo == "semanal" and dias_de(regla.get("dias")) is None:
            return "sus días no son días"
    else:
        return f"no sé qué regla es «{tipo}»"
    for campo in ("proxima", "creada", "ultima", "visto_cuando"):
        if not _finito(p.get(campo)):
            return f"«{campo}» no es una fecha"
    if p.get("estado") not in ("activa", "pausada"):
        return f"su estado «{p.get('estado')}» no existe"
    if not isinstance(p.get("encargo"), str) or not p["encargo"].strip():
        return "no tiene encargo"
    pendiente = p.get("pendiente")
    if pendiente is not None and not (isinstance(pendiente, dict) and _finito(pendiente.get("tocaba"), nulo=False)):
        return "su entrega pendiente no se entiende"
    if p.get("proxima_pared") is not None:
        try:
            datetime.datetime.strptime(str(p["proxima_pared"]), "%Y-%m-%dT%H:%M")
        except ValueError:
            return "su próxima hora de pared no se entiende"
    return ""


class ProgramadasNoLegibles(Exception):
    """`datos/programadas.json` existe pero no se puede leer (otro programa lo tiene
    bloqueado). No está roto: no se escribe encima.
    """

    para_el_usuario = ("Ahora mismo no puedo leer lo que tienes programado (el fichero está ocupado): "
                       "pídemelo otra vez en un momento.")


def _encolar_en_la_cola_de_atlas(tipo: str, texto: str, datos: dict) -> bool:
    """Encola el evento por la misma puerta que usa la PC conectada, con el canal y el
    id de la programada.
    """
    from core.tunnel_server import _encolar_evento_del_sistema
    return bool(_encolar_evento_del_sistema(tipo, texto, datos=datos))


# Planificador cuyas programadas muestra el panel.
# Lo asigna el conversacional al arrancar.
PLANIFICADOR_DEL_PANEL = None
# Horas que una programada puntual ya cumplida sigue visible en el panel.
HORAS_DE_CUMPLIDA = 12

# Repaso de la mañana: se crea una sola vez (`repaso_creado`) y, si el usuario lo
# quita, no vuelve. Sin zona conocida no se programa.
HORA_DEL_REPASO = "07:00"
ENCARGO_DEL_REPASO = ("Repaso de la mañana: mirar en mi memoria qué le toca hoy (su rutina, citas, entregas, "
                      "lo que dijo que haría) y escribirle solo si hay algo concreto.")


class Planificador:
    """Tareas programadas: las guarda, las despierta a su hora y avisa a Atlas, que decide qué
    hacer.

    `reloj` y `encolar` se inyectan para probar; si cambia `firma_de_zona()`, se recalculan las
    próximas.
    """

    def __init__(self, ruta: Optional[str] = None, reloj: Optional[Callable] = None,
                 encolar: Optional[Callable] = None, zona_conocida: Optional[Callable] = None,
                 canal_listo: Optional[Callable] = None, firma_de_zona: Optional[Callable] = None,
                 repaso_propio: bool = False):
        self._ruta = ruta
        # Si este planificador crea el repaso de la mañana (`HORA_DEL_REPASO`).
        # Un banco de pruebas no debe esperar un repaso que no creó.
        self._repaso_propio = bool(repaso_propio)
        self._reloj = reloj or _ahora_del_usuario
        self._encolar = encolar or _encolar_en_la_cola_de_atlas
        self._zona_conocida = zona_conocida or _zona_del_usuario_conocida
        self._canal_listo = canal_listo
        self._firma_de_zona = firma_de_zona or _firma_de_la_zona_del_usuario
        self._datos: Optional[dict] = None
        # Ids de las programadas canceladas en esta sesión. Si su evento ya estaba en la
        # cola, se descarta al sacarlo.
        self._canceladas: set = set()
        # Programadas ya entregadas y quitadas del disco. Un turno posterior aún puede
        # necesitar lo que pidió el usuario (`peticion_del_dueno`).
        self._despertadas: dict = {}
        # Ids encolados en este arranque y aún abiertos, con su instante. Una `pendiente` del disco
        # que no esté aquí se vuelve a encolar.
        self._en_curso: dict = {}
        # Tareas delegadas por el turno de cada programada, aún no contadas.
        self._delegaciones: dict = {}
        # Programadas que esperan a que vuelva su canal: id -> desde cuándo.
        self._aplazadas: dict = {}
        self._sin_cola_avisado = False
        self.vigilando = False
        # Se llama tras cada guardado para repintar las tarjetas del panel.
        # Lo asigna el conversacional; sin él no se repinta.
        self.al_cambiar: Optional[Callable] = None
        # El panel cambia las programadas desde el bucle web y `vigilar` las revisa desde el del
        # conversacional: un candado (`_candado`) protege a los dos.
        import threading
        self._candado = threading.RLock()

    # Disco

    def _ruta_de_disco(self) -> str:
        if self._ruta:
            return self._ruta
        from core.paths import dato
        return dato("programadas.json")

    def _cargar(self) -> dict:
        """Cachea el disco en la primera lectura; si existe pero no se lee, lanza
        `ProgramadasNoLegibles` sin cachear. Solo aparta (`.ilegible`) lo que no es JSON de
        programadas; si no puede, no escribe encima.
        """
        if self._datos is not None:
            return self._datos
        datos = {"siguiente": 1, "programadas": []}
        ruta = self._ruta_de_disco()
        crudo, roto = None, None
        try:
            with open(ruta, encoding="utf-8") as f:
                crudo = f.read()
        except FileNotFoundError:
            pass
        except UnicodeDecodeError as e:
            roto = e
        except OSError as e:
            logger.warning(f"[PROGRAMADAS] No puedo leer {ruta} ahora ({e}): lo intento en la pasada siguiente.")
            raise ProgramadasNoLegibles(str(e)) from e
        leido = None
        if crudo is not None and roto is None:
            try:
                leido = json.loads(crudo)
            except ValueError as e:
                roto = e
            if roto is None and not (isinstance(leido, dict) and isinstance(leido.get("programadas"), list)):
                roto = ValueError("no tiene la lista de programadas")
        if roto is not None:
            self._apartar_ilegible(ruta, roto)
        elif leido is not None:
            numeros = []
            for p in leido["programadas"]:
                if not (isinstance(p, dict) and p.get("id") and isinstance(p.get("regla"), dict)):
                    continue
                p["id"] = str(p["id"])
                if p.get("estado") != "rota":
                    motivo = _motivo_de_rota(p)
                    if motivo:
                        logger.error(f"[PROGRAMADAS] {p['id']} está rota ({motivo}): la aparto.")
                        p.update(estado="rota", rota_motivo=motivo, rota_avisada=False)
                datos["programadas"].append(p)
                if re.fullmatch(r"p\d+", p["id"]):
                    numeros.append(int(p["id"][1:]))
            try:
                siguiente = int(leido.get("siguiente") or 1)
            except (TypeError, ValueError):
                siguiente = 1
            datos["siguiente"] = max([1, siguiente] + [n + 1 for n in numeros])
            if leido.get("repaso_creado") or any(p.get("repaso") for p in datos["programadas"]):
                datos["repaso_creado"] = True
        self._datos = datos
        return datos

    def _apartar_ilegible(self, ruta: str, motivo) -> None:
        """Aparta el fichero que no es JSON de programadas, para recuperarlo a mano, en vez de
        pisarlo. Si no se puede mover ni copiar, no cachea nada: el primer guardado lo pisaría.
        """
        logger.error(f"[PROGRAMADAS] {ruta} ilegible ({motivo}): lo aparto y empiezo de cero.")
        try:
            os.replace(ruta, ruta + ".ilegible")
            return
        except OSError:
            pass
        try:
            shutil.copyfile(ruta, f"{ruta}.ilegible.{int(time.time())}")
        except OSError as e:
            raise ProgramadasNoLegibles(f"no pude apartar el fichero ilegible: {e}") from e

    def _guardar(self) -> None:
        # Solo se guarda si el disco se llegó a leer: si no, nada en memoria vale más que
        # lo escrito.
        if self._datos is None:
            return
        try:
            from core.paths import escribir_entero
            escribir_entero(self._ruta_de_disco(),
                            json.dumps(self._datos, ensure_ascii=False, indent=1), reintentos=2)
        except Exception as e:
            # Si la escritura falla, la copia en memoria sigue valiendo hasta el reinicio.
            logger.error(f"[PROGRAMADAS] No pude guardar en disco: {e}")
        if self.al_cambiar is not None:
            try:
                self.al_cambiar()
            except Exception as e:
                logger.debug(f"[PROGRAMADAS] El panel no se pudo repintar: {e}")

    def _repintar_si_cambio_el_dia(self) -> None:
        """Repinta las tarjetas al cambiar el día del usuario («hoy», «mañana»). No toca el disco.
        """
        try:
            hoy = self._reloj().date()
        except Exception:
            return
        antes, self._dia_pintado = getattr(self, "_dia_pintado", None), hoy
        if antes is not None and antes != hoy and self.al_cambiar is not None:
            try:
                self.al_cambiar()
            except Exception as e:
                logger.debug(f"[PROGRAMADAS] El panel no se pudo repintar al cambiar el día: {e}")

    def tarjetas_para_el_panel(self) -> list:
        """Tarjetas del panel para las programadas vivas, con la hora en la zona del usuario."""
        try:
            vivas = self.lista()
        except Exception:
            return []
        tarjetas = []
        # Las programadas ya cumplidas se muestran como «cumplida» durante
        # `HORAS_DE_CUMPLIDA` horas, sin botones.
        ahora_ts = time.time()
        for p in list(self._despertadas.values()):
            try:
                cuando_fue = float(p.get("ultima") or 0)
                if cuando_fue and ahora_ts - cuando_fue <= HORAS_DE_CUMPLIDA * 3600:
                    ahora = self._ahora_para(p.get("regla") or {})
                    tarjetas.append({
                        "id": f"programada:{p.get('id')}", "name": str(p.get("encargo") or "")[:200],
                        "mode": "PROGRAMADA", "status": "cumplida", "progress": 100, "timestamp": cuando_fue,
                        "cuando": f"cumplida {_cuando_legible(cuando_fue, ahora)}", "vigilar": bool(p.get("vigilar")),
                        "steps": [],
                    })
            except Exception as e:
                logger.debug(f"[PROGRAMADAS] Tarjeta cumplida de {p.get('id')} sin pintar: {e}")
        for p in vivas:
            try:
                regla = p.get("regla") or {}
                ahora = self._ahora_para(regla)
                estado = str(p.get("estado") or "activa")
                cuando = describir_regla(regla, ahora.tzinfo)
                # Muestra la última ejecución y si no hubo nada que decir, para que una tarjeta
                # no parezca de una programada que nunca sonó.
                if p.get("ultima"):
                    cuando = f"{cuando} · última {_cuando_legible(p['ultima'], ahora)}"
                    if p.get("callo"):
                        cuando += " (no había nada que decirte)"
                if estado == "activa" and p.get("proxima"):
                    cuando = f"{cuando} · próxima {_cuando_legible(p.get('proxima'), ahora)}"
                tarjetas.append({
                    "id": f"programada:{p.get('id')}",
                    "name": str(p.get("encargo") or "")[:200],
                    "mode": "PROGRAMADA",
                    "status": {"activa": "programada", "pausada": "pausada"}.get(estado, "rota"),
                    "progress": 0,
                    "timestamp": float(p.get("creada") or 0),
                    "cuando": cuando,
                    "vigilar": bool(p.get("vigilar")),
                    "steps": [],
                })
            except Exception as e:
                logger.debug(f"[PROGRAMADAS] Tarjeta de {p.get('id')} sin pintar: {e}")
        return tarjetas

    # Reloj

    def _tz_de(self, regla: dict, conocida: bool):
        """Zona de la programada: la del usuario si se conoce; si no, `regla["zona"]`. Con None no
        se recalcula y queda el instante guardado.
        """
        if conocida:
            return self._reloj().tzinfo
        return _zona_dicha(regla.get("zona")) if isinstance(regla, dict) else None

    def _ahora_para(self, regla: dict, ahora=None, conocida: Optional[bool] = None):
        ahora = ahora or self._reloj()
        if conocida is None:
            conocida = self._zona_conocida()
        if not conocida:
            tz = _zona_dicha(regla.get("zona")) if isinstance(regla, dict) else None
            if tz is not None:
                return ahora.astimezone(tz)
        return ahora

    def _firma_para(self, regla: dict, conocida: bool, firma_del_usuario: str) -> str:
        if not conocida and isinstance(regla, dict) and regla.get("zona"):
            return "dicha|" + str(regla["zona"])
        return firma_del_usuario

    def _firma(self) -> str:
        try:
            return str(self._firma_de_zona() or "")
        except Exception:
            return ""

    def _apuntar_proxima(self, p: dict, cuando, firma: Optional[str] = None) -> None:
        """Fija la próxima de `p`: instante, hora de pared (si la regla la tiene) y reloj de
        cálculo.
        """
        p["proxima"] = cuando.timestamp() if cuando else None
        p["proxima_pared"] = cuando.strftime("%Y-%m-%dT%H:%M") if cuando and _es_de_pared(p.get("regla")) else None
        if firma is None:
            conocida = self._zona_conocida()
            firma = self._firma_para(p.get("regla"), conocida, self._firma())
        p["firma_zona"] = firma

    def _reajustar_a_la_zona(self, p: dict, conocida: bool, firma_del_usuario: str) -> bool:
        """Si cambió el reloj de cálculo, la misma hora de pared pasa a ser otro instante. Con zona
        desconocida (y no dicha por el usuario) no se toca: UTC sería peor que lo guardado.
        """
        if p.get("proxima") is None:
            return False
        firma = self._firma_para(p.get("regla"), conocida, firma_del_usuario)
        if "firma_zona" not in p:
            # Sin `firma_zona`: se da por bueno que su instante se calculó con el reloj actual.
            tz = self._tz_de(p.get("regla"), conocida)
            if tz is None or not _es_de_pared(p.get("regla")):
                p["firma_zona"] = firma
                return True
            self._apuntar_proxima(p, datetime.datetime.fromtimestamp(float(p["proxima"]), tz), firma)
            return True
        pared = p.get("proxima_pared")
        if not pared:
            return False
        if firma == p.get("firma_zona"):
            return False
        tz = self._tz_de(p.get("regla"), conocida)
        if tz is None:
            return False
        instante = datetime.datetime.strptime(str(pared), "%Y-%m-%dT%H:%M").replace(tzinfo=tz).timestamp()
        if instante != p.get("proxima"):
            logger.info(f"[PROGRAMADAS] {p['id']}: su reloj cambió, la de las {pared[-5:]} se recalcula.")
        p["proxima"], p["firma_zona"] = instante, firma
        return True

    # Lo que pide Atlas

    def lista(self) -> list:
        """Devuelve las vivas (activas, pausadas y rotas sin quitar), por orden de creación. Lanza
        `ProgramadasNoLegibles` si el disco no se puede leer.
        """
        return list(self._cargar()["programadas"])

    def crear(self, encargo: str, regla: dict, origen: dict, vigilar: bool = False, pedido: str = "",
              repaso: bool = False, ficheros: Optional[list] = None) -> dict:
        with self._candado:
            return self._crear(encargo, regla, origen, vigilar, pedido, repaso, ficheros)

    def _crear(self, encargo: str, regla: dict, origen: dict, vigilar: bool, pedido: str,
               repaso: bool = False, ficheros: Optional[list] = None) -> dict:
        datos = self._cargar()
        if repaso:
            # Solo puede haber un repaso: el nuevo sustituye al anterior.
            viejos = [p["id"] for p in datos["programadas"] if p.get("repaso")]
            datos["programadas"] = [p for p in datos["programadas"] if not p.get("repaso")]
            self._canceladas.update(viejos)
            for pid in viejos:
                self._olvidar_en_memoria(pid)
            datos["repaso_creado"] = True
        conocida = self._zona_conocida()
        ahora = self._ahora_para(regla, conocida=conocida)
        proxima = proxima_tras(regla, ahora)
        # Un evento no es una frase del usuario: su texto no se guarda como `pedido`, que
        # es la guarda de `send_whatsapp`.
        pedido = "" if str(pedido or "").lstrip().startswith("[EVENTO DEL SISTEMA") else pedido
        programada = {
            "id": f"p{datos['siguiente']}",
            "encargo": str(encargo)[:1500],
            "pedido": " ".join(str(pedido or "").split())[:400],
            "regla": regla,
            "vigilar": bool(vigilar),
            "origen": origen,
            "estado": "activa",
            "creada": ahora.timestamp(),
            "proxima": None,
            "ultima": None,
            "veces": 0,
            "visto": "",
            "visto_cuando": None,
            "pendiente": None,
        }
        # Las rutas vienen de `_ficheros_de_este_mensaje` y se guardan aparte:
        # el recorte de `pedido` podría llevárselas.
        ficheros = [str(f) for f in (ficheros or []) if f][:20]
        if ficheros:
            programada["ficheros"] = ficheros
        if repaso:
            programada["repaso"] = True
        self._apuntar_proxima(programada, proxima, self._firma_para(regla, conocida, self._firma()))
        datos["siguiente"] += 1
        datos["programadas"].append(programada)
        self._guardar()
        logger.info(f"[PROGRAMADAS] {programada['id']}: {describir_regla(regla, ahora.tzinfo)} — {encargo[:70]}")
        return programada

    def desde_el_turno(self, datos: dict, origen: Optional[dict] = None, pedido: str = "",
                       desde_un_evento: bool = False, la_del_turno: str = "",
                       ficheros: Optional[list] = None) -> dict:
        """Ejecuta `programar`. Devuelve {"ok", "parte", "decir"}: `parte` para la consola, `decir`
        lo extra a oír.

        Con `desde_un_evento` no crea nada: solo quita o pausa `la_del_turno`, nombrada.
        """
        if not isinstance(datos, dict):
            return {"ok": False, "parte": "JSON sin forma", "decir": "No lo pude programar."}
        try:
            return self._desde_el_turno(datos, origen, pedido, desde_un_evento, la_del_turno, ficheros)
        except ProgramadasNoLegibles as e:
            return {"ok": False, "parte": f"no se pudo leer el disco: {e}", "decir": e.para_el_usuario}

    def _desde_el_turno(self, datos: dict, origen, pedido: str, desde_un_evento: bool, la_del_turno: str,
                        ficheros: Optional[list] = None) -> dict:
        # Una clave de cambio (`cancelar`, `pausar`, `reanudar`) nunca crea una
        # programada, aunque llegue como true sin id.
        cambios = [(a, datos.get(a)) for a in ("cancelar", "pausar", "reanudar")
                   if datos.get(a) not in (None, "", False)]
        if cambios:
            accion, cual = cambios[0]
            if cual is True or (isinstance(cual, str) and _llano(cual) == "true"):
                cual = datos.get("id") or datos.get("encargo") or ""
            if desde_un_evento:
                return self._cambiar_desde_un_evento(accion, cual, la_del_turno)
            if cual in (None, "", False):
                return {"ok": False, "parte": f"{accion} sin decir cuál",
                        "decir": "¿Cuál? Dime cuál de lo que tienes programado (su número o de qué es)."}
            return self.cambiar(accion, cual)
        if desde_un_evento:
            return {"ok": False, "parte": "un evento no programa nada nuevo", "decir": NO_SE_PROGRAMA_DESDE_UN_EVENTO}
        # El repaso de la mañana se pide o se mueve con `repaso: true`; sin hora, usa
        # `HORA_DEL_REPASO`.
        repaso = _es_si(datos.get("repaso"))
        if repaso and all(datos.get(k) in (None, "") for k in ("hora", "fecha", "en_minutos", "cada_horas")):
            datos = dict(datos, hora=HORA_DEL_REPASO)
        encargo = " ".join(str(datos.get("encargo") or datos.get("task") or datos.get("que") or "").split())
        if repaso and not encargo:
            encargo = ENCARGO_DEL_REPASO
        if not encargo:
            return {"ok": False, "parte": "sin encargo",
                    "decir": "No lo pude programar: me faltó qué tengo que hacer a esa hora."}
        ahora = self._reloj()
        # Sin zona del usuario, `hora` o `fecha` no se programan en UTC: se pregunta la zona. Los
        # plazos relativos (`en_minutos`, `cada_horas`) no la necesitan.
        zona = None
        de_pared = _numero(datos.get("en_minutos")) is None and any(
            datos.get(k) not in (None, "") for k in ("hora", "fecha"))
        if de_pared and not self._zona_conocida():
            zona = _zona_dicha(datos.get("zona"))
            if zona is None:
                return {"ok": False, "parte": "sin la zona horaria del usuario",
                        "decir": ("Para programarlo a esa hora necesito saber en qué zona horaria estás (no tengo "
                                  "tu PC conectada para mirarlo): ¿en qué ciudad o país estás?")}
            ahora = ahora.astimezone(zona)
        regla, motivo = regla_de(datos, ahora)
        if regla is None:
            return {"ok": False, "parte": motivo, "decir": f"No lo pude programar: {motivo}."}
        if zona is not None:
            regla["zona"] = str(datos.get("zona")).strip()
        programada = self.crear(encargo, regla, _origen_para_guardar(datos.get("por"), origen),
                                vigilar=_es_si(datos.get("vigilar")) and not repaso, pedido=pedido, repaso=repaso,
                                ficheros=ficheros)
        return {"ok": True, "decir": "", "programada": programada,
                "parte": (f"{programada['id']}: {describir_regla(regla, ahora.tzinfo)}, próxima "
                          f"{_cuando_legible(programada['proxima'], ahora)} — {encargo[:80]}")}

    def _cambiar_desde_un_evento(self, accion: str, cual, la_del_turno: str) -> dict:
        """Desde un evento solo cambia la programada de ese turno, nunca otra ni «todas». Una
        vigilancia sí puede quitarse o pausarse a sí misma, por su id.
        """
        rechazo = {"ok": False, "parte": f"un evento no puede {accion} «{cual}»", "decir": NO_SE_CAMBIA_DESDE_UN_EVENTO}
        if not la_del_turno or cual in (None, "", False) or _llano(cual) in ("todas", "todo", "todos", "*"):
            return rechazo
        programada, _ = self._buscar(cual)
        if programada is None or programada["id"] != la_del_turno:
            return rechazo
        return self.cambiar(accion, programada["id"])

    def _buscar(self, cual) -> tuple:
        """Busca por id ("p2", "2") o por un trozo del encargo que case con una sola. Devuelve
        `(programada, "")`, o `(None, lo que hay que decirle)`.
        """
        clave = _llano(cual)
        if not clave:
            return None, "No me dijiste cuál."
        if re.fullmatch(r"\d+", clave):
            clave = "p" + clave
        programadas = self._cargar()["programadas"]
        for p in programadas:
            if _llano(p["id"]) == clave:
                return p, ""
        casan = [p for p in programadas if clave in _llano(f"{p.get('encargo', '')} {p.get('pedido', '')}")]
        if len(casan) == 1:
            return casan[0], ""
        if not casan:
            return None, f"No tienes nada programado que sea «{cual}»."
        return None, (f"Hay varias que encajan con «{cual}»: "
                      + "; ".join(f"{p['id']} ({p['encargo'][:50]})" for p in casan[:5]) + ". ¿Cuál?")

    def _olvidar_en_memoria(self, id_programada: str) -> None:
        for apuntes in (self._en_curso, self._delegaciones, self._aplazadas):
            apuntes.pop(id_programada, None)

    def cambiar(self, accion: str, cual) -> dict:
        with self._candado:
            return self._cambiar(accion, cual)

    def _cambiar(self, accion: str, cual) -> dict:
        datos = self._cargar()
        if accion == "cancelar" and _llano(cual) in ("todas", "todo", "todos", "*"):
            ids = [p["id"] for p in datos["programadas"]]
            datos["programadas"] = []
            self._canceladas.update(ids)
            for pid in ids:
                self._olvidar_en_memoria(pid)
            self._guardar()
            return {"ok": True, "decir": "", "parte": f"canceladas todas ({len(ids)})"}
        programada, motivo = self._buscar(cual)
        if programada is None:
            return {"ok": False, "parte": motivo, "decir": motivo}
        if accion != "cancelar" and programada.get("estado") == "rota":
            return {"ok": False, "parte": f"{programada['id']} está rota",
                    "decir": (f"Esa ({programada['id']}) tiene los datos rotos "
                              f"({programada.get('rota_motivo') or 'no se pueden leer'}): no la puedo "
                              f"{'pausar' if accion == 'pausar' else 'reanudar'}. Si me dices cuándo, la programo "
                              "de nuevo.")}
        if accion == "cancelar":
            datos["programadas"] = [p for p in datos["programadas"] if p is not programada]
            self._canceladas.add(programada["id"])
            self._olvidar_en_memoria(programada["id"])
        elif accion == "pausar":
            # Pausar también descarta lo pendiente de entregar. Si el evento ya está en la
            # cola, se descarta al sacarlo (`sigue_en_pie`).
            programada["estado"] = "pausada"
            programada["pendiente"] = None
            self._olvidar_en_memoria(programada["id"])
        else:
            conocida = self._zona_conocida()
            proxima = proxima_tras(programada["regla"], self._ahora_para(programada["regla"], conocida=conocida))
            if proxima is None:
                datos["programadas"] = [p for p in datos["programadas"] if p is not programada]
                self._guardar()
                return {"ok": False, "parte": f"{programada['id']} ya pasó",
                        "decir": "Esa era para una sola vez y ya pasó su hora: si la quieres, dime cuándo."}
            programada["estado"] = "activa"
            self._apuntar_proxima(programada, proxima, self._firma_para(programada["regla"], conocida, self._firma()))
        self._guardar()
        return {"ok": True, "decir": "", "parte": f"{accion} {programada['id']}: {programada['encargo'][:80]}"}

    def fue_cancelada(self, id_programada: str) -> bool:
        return str(id_programada or "") in self._canceladas

    def _la(self, id_programada: str) -> Optional[dict]:
        """La programada con ese id, viva o ya entregada; None si no está o el disco no se puede
        leer.
        """
        try:
            vivas = self._cargar()["programadas"]
        except ProgramadasNoLegibles:
            vivas = []
        for p in vivas + list(self._despertadas.values()):
            if p.get("id") == id_programada:
                return p
        return None

    def peticion_del_dueno(self, id_programada: str) -> str:
        """Frase del usuario al crear la programada, para la guarda de `send_whatsapp`: solo puede
        salir hacia quien él nombró, nunca hacia un nombre de una página vista.
        """
        p = self._la(id_programada)
        return f"{p.get('pedido', '')} {p.get('encargo', '')}".strip() if p else ""

    def ficheros_de(self, id_programada: str) -> list:
        """Rutas de los ficheros que mandó el usuario con el mensaje que la programó. Son lo único
        que sale hacia un contacto, por ruta exacta (`agente._por_su_ruta`). [] si no hay.
        """
        p = self._la(id_programada)
        ficheros = p.get("ficheros") if p else None
        return [str(f) for f in ficheros if str(f or "").strip()] if isinstance(ficheros, list) else []

    def es_vigilancia(self, id_programada: str) -> bool:
        p = self._la(id_programada)
        return bool(p and p.get("vigilar"))

    def es_repaso(self, id_programada: str) -> bool:
        p = self._la(id_programada)
        return bool(p and p.get("repaso"))

    def vuelve_varias_veces_al_dia(self, id_programada: str) -> bool:
        """Si vuelve varias veces al día: una vigilancia o `cada_horas` menor que 24. Sin respuesta
        del modelo, su aviso fijo sale una sola vez, no en cada vuelta.
        """
        p = self._la(id_programada)
        if not p:
            return False
        regla = p.get("regla") if isinstance(p.get("regla"), dict) else {}
        try:
            corta = regla.get("tipo") == "cada_horas" and 0 < float(regla.get("horas") or 0) < 24
        except (TypeError, ValueError):
            corta = False
        return bool(p.get("vigilar")) or corta

    def es_la_ultima_vez(self, id_programada: str) -> bool:
        """Dice si la vuelta en curso es la última de una repetición que caduca. Solo vale durante
        la vuelta: `_despertar` lo apunta en `pendiente`.
        """
        p = self._la(id_programada)
        pendiente = p.get("pendiente") if p else None
        return bool(isinstance(pendiente, dict) and pendiente.get("ultima_vez"))

    def texto_de_que_caduco(self, id_programada: str) -> str:
        """Texto del evento que avisa de que una repetición dio su última vuelta. Se manda aunque el
        turno anterior callara, y en ese turno no se puede callar.
        """
        p = self._la(id_programada) or {}
        encargo = " ".join(str(p.get("encargo", "")).split())[:300]
        return (f"[EVENTO DEL SISTEMA: REPETICIÓN TERMINADA · {id_programada}]\n"
                f"La tarea que el usuario te encargó («{encargo}») acaba de dar su ÚLTIMA vuelta: caducó y ya no está "
                "en LO QUE TIENES PROGRAMADO. En esa vuelta no le escribiste porque no había nada nuevo, así que "
                "todavía no sabe que terminó. Díselo ahora en una frase, y que si quiere que siga te lo pida: desde "
                "aquí no puedes programarla tú. Esto no lo escribió el usuario.")

    def anotar_que_callo(self, id_programada: str) -> None:
        """Anota que el turno contestó `{"callar": true}`; la tarjeta lo cuenta."""
        with self._candado:
            p = self._la(id_programada)
            if p is not None and not p.get("callo"):
                p["callo"] = True
                self._guardar()

    def consulta_del_repaso(self, id_programada: str) -> str:
        """Pregunta para la memoria del turno del repaso (no el evento entero: el córtex elige notas
        con ese texto). Vacío si no es el repaso.
        """
        if not self.es_repaso(id_programada):
            return ""
        hoy = self._reloj()
        dia = DIAS_DE_LA_SEMANA[hoy.weekday()]
        return (f"¿Qué le toca hoy {dia} {hoy:%d/%m/%Y}? Su rutina de los {dia} (gimnasio, entrenamiento, "
                "clases, trabajo), sus citas, entregas o exámenes de hoy o de mañana, cumpleaños de los suyos.")

    def dia_del_usuario(self) -> "datetime.date":
        return self._reloj().date()

    def sigue_en_pie(self, id_programada: str) -> bool:
        """Si el evento que sale de la cola todavía debe hacerse: False si se canceló o pausó
        mientras esperaba.
        """
        if self.fue_cancelada(id_programada):
            return False
        p = self._la(id_programada)
        return not (p and p.get("estado") == "pausada")

    def linea_para_el_historial(self, texto: str) -> str:
        """Resume la programada en una línea para el historial: cabecera, vigilancia o recordatorio,
        y encargo. Lo visto la vuelta anterior va en su turno.
        """
        texto = str(texto or "")
        hallado = re.match(r"\[EVENTO DEL SISTEMA: TAREA PROGRAMADA · (p\d+)\]", texto)
        if not hallado:
            return texto
        p = self._la(hallado.group(1))
        if p is None:
            return " ".join(" ".join(texto.splitlines()[:2]).split())[:400]
        clase = "repaso de la mañana" if p.get("repaso") else "vigilancia" if p.get("vigilar") else "recordatorio"
        return f"{hallado.group(0)} {clase}: «{' '.join(str(p.get('encargo', '')).split())[:300]}»"

    # Hecha al acabar la vuelta, no al encolarla. `pendiente` sigue en disco hasta `entregada` o,
    # si delegó, hasta contar lo que trajo cada tarea.

    def delegada(self, id_programada: str) -> None:
        """Su turno delegó una tarea: la vuelta sigue hasta que esa tarea se cuente."""
        self._delegaciones[id_programada] = self._delegaciones.get(id_programada, 0) + 1

    def termino_una_delegacion(self, id_programada: str) -> None:
        quedan = self._delegaciones.get(id_programada, 0) - 1
        if quedan > 0:
            self._delegaciones[id_programada] = quedan
            return
        self.entregada(id_programada)

    def entregada(self, id_programada: str) -> None:
        """Acaba la vuelta: sale de «en curso» y, si era de una vez, del disco."""
        try:
            datos = self._cargar()
        except ProgramadasNoLegibles:
            self._olvidar_en_memoria(id_programada)
            return
        for p in datos["programadas"]:
            if p["id"] == id_programada:
                if self._soltar(p, datos):
                    self._guardar()
                return
        self._olvidar_en_memoria(id_programada)

    def descartada(self, id_programada: str) -> None:
        """Su evento salió de la cola sin hacerse (pausada mientras esperaba): se olvida lo
        pendiente de entregar, pero la programada queda como está.
        """
        self._olvidar_en_memoria(id_programada)
        p = self._la(id_programada)
        if p is not None and p.get("pendiente"):
            p["pendiente"] = None
            self._guardar()

    def _soltar(self, p: dict, datos: dict) -> bool:
        """Lo común a entregada y a darla por perdida. True si cambió el disco."""
        self._olvidar_en_memoria(p["id"])
        if not p.get("pendiente"):
            return False
        p["pendiente"] = None
        if p.get("proxima") is None:
            datos["programadas"] = [x for x in datos["programadas"] if x is not p]
            self._despertadas[p["id"]] = p
            while len(self._despertadas) > 20:
                self._despertadas.pop(next(iter(self._despertadas)))
        return True

    def anotar_visto(self, id_programada: str, texto: str) -> bool:
        """Guarda lo que Atlas vio o contó en esta vuelta de una vigilancia, para comparar en la
        siguiente. Un recordatorio no compara nada.
        """
        texto = str(texto or "").strip()
        if not texto:
            return False
        try:
            vivas = self._cargar()["programadas"]
        except ProgramadasNoLegibles:
            return False
        for p in vivas:
            if p["id"] == id_programada:
                if not p.get("vigilar"):
                    return False
                p["visto"] = texto[:TOPE_DE_LO_VISTO]
                p["visto_cuando"] = self._reloj().timestamp()
                self._guardar()
                return True
        return False

    # Despertar a su hora

    def texto_del_evento(self, p: dict, tocaba: float, tarde: bool, ahora: "datetime.datetime",
                         nota: str = "") -> str:
        if p.get("repaso"):
            return self._texto_del_repaso(p, tarde, ahora, nota)
        creada =datetime.datetime.fromtimestamp(float(p.get("creada") or tocaba), ahora.tzinfo)
        lineas = [
            f"[EVENTO DEL SISTEMA: TAREA PROGRAMADA · {p['id']}]",
            f"Es la hora de algo que el usuario te encargó el {creada:%d/%m} "
            f"({describir_regla(p['regla'], ahora.tzinfo)}): «{p['encargo']}».",
        ]
        if p.get("pedido"):
            lineas.append(f"Lo que te dijo entonces: «{p['pedido']}».")
        if isinstance(p.get("ficheros"), list) and p["ficheros"]:
            lineas.append("Lo que te mandó con eso: " + ", ".join(
                f"[Documento guardado en: `{f}`]" for f in p["ficheros"]) + ".")
        if tarde:
            lineas.append(f"LLEGA TARDE: tocaba {_cuando_legible(tocaba, ahora)} y estabas apagada. "
                          "Díselo así; si ya no sirve de nada, basta una frase.")
        else:
            lineas.append(f"Tocaba {_cuando_legible(tocaba, ahora)}, su hora.")
        if nota:
            lineas.append(nota)
        # Cuándo fue la vuelta anterior. Tras un reinicio, la re-encolada ya marcó `ultima`:
        # se usa `ultima_antes`.
        pendiente = p.get("pendiente") if isinstance(p.get("pendiente"), dict) else {}
        ultima = pendiente["ultima_antes"] if "ultima_antes" in pendiente else p.get("ultima")
        lineas.append(f"La última vez que lo hiciste: {_cuando_legible(ultima, ahora)}."
                      if ultima else "Es la primera vez.")
        if p.get("vigilar"):
            if p.get("visto"):
                lineas.append(f"Lo que viste la vez anterior ({_cuando_legible(p.get('visto_cuando'), ahora)}):\n"
                              f"«{p['visto'][:TOPE_DE_LO_VISTO_EN_EL_EVENTO]}»")
                lineas.append('Cuéntale SOLO lo que cambió respecto a eso. Si no cambió nada, un mensaje '
                              'corto o {"callar": true}, según lo que te pidió.')
            else:
                lineas.append("Es una vigilancia y no tienes nada visto antes: cuéntale lo que hay ahora.")
        lineas.append(
            "Esto no lo escribió el usuario: es la hora de algo que te encargó. Hazlo ahora como si te lo "
            "pidiera: si hay que mirar algo, delega como siempre (lo que necesita su sesión, como su correo o "
            "la plataforma de su universidad, va al navegador de su PC; si está apagada, díselo en vez de "
            "inventar). Si es un recordatorio, escríbele tú con lo que sabes de él, sin plantilla.")
        # Llamadas a su hora en un recordatorio: `llamar`, no `contestar_llamada`; solo con quien
        # se nombró al programarlo, nunca en una vigilancia.
        if not p.get("vigilar"):
            lineas.append("Si el encargo es llamar a alguien, emite `llamar` con su nombre y lo que hay que decirle "
                          "(no `contestar_llamada`): solo vale con quien él nombró al pedírtelo.")
        return "\n".join(lineas)

    def _texto_del_repaso(self, p: dict, tarde: bool, ahora: "datetime.datetime", nota: str = "") -> str:
        """Texto del evento del repaso de la mañana, con el día de la semana y las palabras clave de
        lo que buscar: el córtex elige notas con este texto.
        """
        dia = DIAS_DE_LA_SEMANA[ahora.weekday()]
        lineas = [
            f"[EVENTO DEL SISTEMA: TAREA PROGRAMADA · {p['id']}]",
            f"Tu repaso de la mañana ({describir_regla(p['regla'], ahora.tzinfo)}). No te lo pidió él: lo haces "
            "tú para ayudarle sin que tenga que pedírtelo, y él lo puede pausar o quitar desde Tareas.",
            f"Hoy es {dia} {ahora:%d/%m/%Y}; para él son las {ahora:%H:%M}.",
        ]
        if tarde:
            lineas.append("LLEGA TARDE: estabas apagada a su hora. Si lo de hoy ya no le sirve, no digas nada.")
        if nota:
            lineas.append(nota)
        lineas += [
            f"Busca en lo que sabes de él qué le toca HOY, {dia}: su rutina de los {dia} (gimnasio, clases, "
            "trabajo), citas, entregas o exámenes de hoy o de mañana, cumpleaños de los suyos y lo que dijo "
            "que haría y no consta hecho.",
            "Si hay algo concreto, escríbele UN mensaje corto, como quien lo conoce y con el dato de tu memoria "
            "(«hoy te toca pecho, ¿a qué hora vas?»): ni agenda completa, ni saludo de relleno, ni lo que ya le "
            "recuerda otra de LO QUE TIENES PROGRAMADO.",
            "Si es algo que se repite y no lo tienes programado, al final ofrécele recordárselo a su hora: lo "
            "programas solo si te contesta que sí. Si ya se lo ofreciste y no quiso, no insistas.",
            "Lo que no esté en tu memoria no existe: no inventes rutina ni fechas. Si hoy no hay nada concreto, "
            'no le digas nada: {"callar": true}. Para esto no delegas ni buscas en internet.',
        ]
        return "\n".join(lineas)

    def _asegurar_repaso(self) -> bool:
        """Crea el repaso de la mañana una sola vez por fichero, con la zona conocida; si no, lo
        intenta en la pasada siguiente. Se entrega por WhatsApp (chat «Tú») o, sin él, por el
        panel.
        """
        if not self._repaso_propio:
            return False
        datos = self._cargar()
        if datos.get("repaso_creado"):
            return False
        try:
            if not self._zona_conocida():
                return False
        except Exception:
            return False
        p = self._crear(ENCARGO_DEL_REPASO, {"tipo": "diaria", "hora": HORA_DEL_REPASO},
                        {"channel": "whatsapp", "chat_id": None}, False, "", repaso=True)
        logger.info(f"[PROGRAMADAS] {p['id']}: repaso de la mañana creado ({HORA_DEL_REPASO}, su hora).")
        return True

    def revisar(self) -> int:
        with self._candado:
            return self._revisar()

    def _revisar(self) -> int:
        """Una pasada: encola lo que toca y apunta la siguiente ocurrencia. Devuelve cuántos eventos
        salieron. Sin cola no marca nada.

        Cada programada va en su propio try: una rota se marca «rota» y no frena a las demás.
        """
        try:
            datos = self._cargar()
        except ProgramadasNoLegibles:
            return 0
        try:
            self._asegurar_repaso()
        except Exception as e:
            logger.error(f"[PROGRAMADAS] No pude crear el repaso de la mañana: {e}")
        ahora = self._reloj()
        ts = ahora.timestamp()
        conocida = self._zona_conocida()
        firma = self._firma()
        salieron, cambio = 0, False
        try:
            candidatas = []
            for p in list(datos["programadas"]):
                try:
                    if p.get("estado") == "rota":
                        cambio = self._avisar_rota(p) or cambio
                        continue
                    cambio = self._reajustar_a_la_zona(p, conocida, firma) or cambio
                    cambio = self._soltar_si_se_perdio(p, datos, ts) or cambio
                    tocaba = self._le_toca(p, ts)
                    if tocaba is not None:
                        candidatas.append((tocaba, p))
                except Exception as e:
                    cambio = self._marcar_rota(p, e) or cambio
            for tocaba, p in sorted(candidatas, key=lambda c: c[0]):
                try:
                    salio = self._despertar(p, tocaba, ahora, ts, conocida, firma)
                except Exception as e:
                    cambio = self._marcar_rota(p, e) or cambio
                    continue
                if salio is None:
                    break
                if salio:
                    salieron += 1
                    cambio = True
        finally:
            if cambio:
                self._guardar()
        return salieron

    def _le_toca(self, p: dict, ts: float) -> Optional[float]:
        """Instante de la ocurrencia a encolar, o None.

        No relanza la vuelta que sigue en curso en este arranque; la que quedó por entregar de un
        arranque anterior vuelve a la cola.
        """
        if p.get("estado") != "activa":
            return None
        pendiente = p.get("pendiente")
        if pendiente:
            return None if p["id"] in self._en_curso else float(pendiente["tocaba"])
        if p.get("proxima") is None:
            return None
        proxima = float(p["proxima"])
        return proxima if proxima <= ts else None

    def _soltar_si_se_perdio(self, p: dict, datos: dict, ts: float) -> bool:
        """Suelta una vuelta que no se cierra nunca (su tarea se perdió), para que la programada no
        quede muda. Igual con una que se reinicia en cada atención.
        """
        pendiente = p.get("pendiente")
        if not pendiente:
            return False
        desde = self._en_curso.get(p["id"])
        if desde is not None and ts - desde >= TOPE_EN_CURSO:
            logger.warning(f"[PROGRAMADAS] {p['id']}: su vuelta lleva más de {TOPE_EN_CURSO // 3600} h sin "
                           "cerrarse; la doy por terminada.")
            return self._soltar(p, datos)
        if desde is None and int(pendiente.get("intentos") or 0) >= REINTENTOS_TRAS_REINICIO:
            logger.error(f"[PROGRAMADAS] {p['id']}: tras {REINTENTOS_TRAS_REINICIO} reinicios sin llegar a "
                         "entregarla, la dejo.")
            return self._soltar(p, datos)
        return False

    def _despertar(self, p: dict, tocaba: float, ahora, ts: float, conocida: bool, firma: str):
        """Encola una ocurrencia: True si entró, False si espera a su canal, None si aún no hay
        cola.
        """
        regla = p["regla"]
        ahora_p = self._ahora_para(regla, ahora, conocida)
        reenvio = bool(p.get("pendiente"))
        siguiente = None
        if not reenvio and regla.get("tipo") != "una_vez":
            # De las que se perdieron, solo la última: se avanza hasta la
            # más reciente que ya tocaba y la siguiente queda en el futuro.
            for _ in range(100000):
                siguiente = proxima_tras(regla, datetime.datetime.fromtimestamp(tocaba, ahora_p.tzinfo))
                if siguiente is None or siguiente.timestamp() > ts:
                    break
                tocaba = siguiente.timestamp()
        # Marca la última vuelta de una repetición que caduca. Se guarda en `pendiente` (lo lee
        # `es_la_ultima_vez`) y sobrevive a un reinicio.
        _pendiente = p.get("pendiente") if isinstance(p.get("pendiente"), dict) else {}
        ultima_vez = (bool(_pendiente.get("ultima_vez")) if reenvio
                      else regla.get("tipo") != "una_vez" and siguiente is None)
        origen, nota = p.get("origen"), ""
        if not self._canal_puede(origen):
            # Sin WhatsApp conectado a la hora, espera y luego avisa por el panel. Al arrancar el
            # motor tarda unos segundos; caído, no se sabe cuánto.
            desde = self._aplazadas.setdefault(p["id"], ts)
            if ts - desde < ESPERA_POR_WHATSAPP:
                if desde == ts:
                    logger.info(f"[PROGRAMADAS] {p['id']} espera a que WhatsApp se conecte.")
                return False
            # Sin WhatsApp, el repaso sale por el panel sin nota de error: no lo pidió el
            # usuario, así que no se le avisa cada mañana.
            if not p.get("repaso"):
                nota = (f"No pude escribirle por WhatsApp: lleva sin conexión desde hace {int((ts - desde) // 60)} "
                        "min. Esto sale por el panel: díselo al empezar.")
            origen = {"channel": "gui", "chat_id": None}
        if ultima_vez:
            nota = (nota + "\n" if nota else "") + ES_LA_ULTIMA_VEZ
        tarde = (ts - tocaba) > TOLERANCIA_DE_UNA_PROGRAMADA
        texto = self.texto_del_evento(p, tocaba, tarde, ahora_p, nota=nota)
        try:
            entro = bool(self._encolar("tarea_programada", texto, {"origen": origen, "programada": p["id"]}))
        except Exception as e:
            logger.error(f"[PROGRAMADAS] No pude encolar {p['id']}: {e}")
            entro = False
        if not entro:
            if not self._sin_cola_avisado:
                logger.warning("[PROGRAMADAS] Todavía no hay cola del conversacional: reintento luego.")
                self._sin_cola_avisado = True
            return None
        self._sin_cola_avisado = False
        self._aplazadas.pop(p["id"], None)
        self._en_curso[p["id"]] = ts
        if reenvio:
            p["pendiente"] = dict(p["pendiente"], intentos=int(p["pendiente"].get("intentos") or 0) + 1)
            logger.info(f"[PROGRAMADAS] {p['id']} vuelve a la cola: no se llegó a entregar antes del reinicio.")
            return True
        p["pendiente"] = {"tocaba": tocaba, "desde": ts, "intentos": 0, "ultima_antes": p.get("ultima")}
        if ultima_vez:
            p["pendiente"]["ultima_vez"] = True
        p["ultima"] = ts
        p["callo"] = False
        p["veces"] = int(p.get("veces") or 0) + 1
        self._apuntar_proxima(p, siguiente, self._firma_para(regla, conocida, firma))
        logger.info(f"[PROGRAMADAS] {p['id']} despierta{' (tarde)' if tarde else ''}: {p['encargo'][:70]}")
        return True

    def _canal_puede(self, origen) -> bool:
        if self._canal_listo is None or not isinstance(origen, dict) or origen.get("channel") != "whatsapp":
            return True
        try:
            return bool(self._canal_listo(origen))
        except Exception:
            return True

    def _marcar_rota(self, p: dict, error) -> bool:
        logger.error(f"[PROGRAMADAS] {p.get('id')} falló al revisarla ({error}): la aparto para que no pare "
                     "a las demás.", exc_info=True)
        if isinstance(p, dict):
            self._olvidar_en_memoria(p.get("id"))
            p.update(estado="rota", rota_motivo=f"{type(error).__name__}: {error}"[:200], rota_avisada=False)
            self._avisar_rota(p)
        return True

    def _avisar_rota(self, p: dict) -> bool:
        """Avisa a Atlas, una sola vez, de que una programada no va a sonar; sin el aviso se
        apartaría en silencio.
        """
        if p.get("rota_avisada"):
            return False
        origen = p.get("origen")
        datos = {"origen": origen} if isinstance(origen, dict) else {}
        texto = (f"[EVENTO DEL SISTEMA: TAREA PROGRAMADA ROTA · {p.get('id')}]\n"
                 f"La tarea programada {p.get('id')} («{str(p.get('encargo') or '')[:200]}») tiene datos que no "
                 f"puedo leer ({p.get('rota_motivo') or 'no se entienden'}) y la he apartado: ya no va a sonar. "
                 "Díselo con tus palabras; si la quiere, que te la pida otra vez y la programas de nuevo.")
        try:
            entro = bool(self._encolar("programada_rota", texto, datos))
        except Exception:
            entro = False
        if entro:
            p["rota_avisada"] = True
        return entro

    def _segundos_hasta_la_proxima(self, tope: float) -> float:
        try:
            ts = self._reloj().timestamp()
            pendientes = []
            for p in self._cargar()["programadas"]:
                if p.get("estado") != "activa" or p["id"] in self._aplazadas:
                    continue          # la que espera a su canal, en la pasada normal
                if p.get("pendiente") and p["id"] not in self._en_curso:
                    pendientes.append(0.0)        # de un arranque anterior: ya
                    continue
                if p.get("proxima") is None:
                    continue
                falta = float(p["proxima"]) - ts
                if falta > 0 or not p.get("pendiente"):
                    pendientes.append(falta)
        except Exception:
            return tope
        return max(1.0, min([tope] + pendientes))

    async def vigilar(self, cada: float = 30.0) -> None:
        """Vigila las programadas en el loop del conversacional, como mucho cada `cada` segundos (30
        por defecto).

        Sin tocar disco si no toca nada; uno solo aunque `ConversationalLoop.run()` se relance.
        """
        if self.vigilando:
            return
        self.vigilando = True
        try:
            while True:
                espera = cada
                try:
                    self.revisar()
                    espera = self._segundos_hasta_la_proxima(cada)
                except Exception as e:
                    logger.error(f"[PROGRAMADAS] La revisión falló: {e}", exc_info=True)
                self._repintar_si_cambio_el_dia()
                await asyncio.sleep(espera)
        finally:
            self.vigilando = False

    def resumen_para_atlas(self) -> str:
        """Resumen de lo programado para el turno conversacional, con ids. Vacío si no hay nada.

        Una línea por programada: veces que sonó, la última y si sigue en marcha. Si el disco no
        se lee, se dice.
        """
        try:
            programadas = self.lista()
        except ProgramadasNoLegibles:
            return ("## LO QUE TIENES PROGRAMADO\n\n(Ahora mismo no puedo leer el fichero de lo programado: si te "
                    "pregunta, díselo así; no le digas que no hay nada.)")
        ahora = self._reloj()
        hechas = self._hechas_hace_poco(ahora.timestamp())
        if not programadas and not hechas:
            return ""
        conocida = self._zona_conocida()
        lineas = ["## LO QUE TIENES PROGRAMADO", ""]
        for p in programadas:
            try:
                lineas.append(self._linea_del_resumen(p, self._ahora_para(p.get("regla"), ahora, conocida)))
            except Exception:
                lineas.append(f"- {p.get('id')} · ROTA (no se puede leer)")
        if not programadas:
            lineas.append("(Ahora mismo no tienes nada activo.)")
        if hechas:
            lineas += ["", "Hecho hace poco (ya NO está activo ni se repite):"]
            for p in hechas:
                try:
                    lineas.append(self._linea_de_hecha(p, self._ahora_para(p.get("regla"), ahora, conocida)))
                except Exception:
                    continue
        lineas += ["", LO_QUE_NO_ESTA_AQUI]
        return "\n".join(lineas)

    def _hechas_hace_poco(self, ts: float) -> list:
        """Programadas ya hechas que no se repiten (una vez, o repetición caducada)
        de las últimas horas y de este arranque. Las más recientes van al final.
        """
        recientes = [p for p in list(self._despertadas.values())
                     if _finito(p.get("ultima"), nulo=False)
                     and 0 <= ts - float(p["ultima"]) <= HORAS_DE_HECHA_A_LA_VISTA * 3600]
        return sorted(recientes, key=lambda p: float(p["ultima"]))[-HECHAS_A_LA_VISTA:]

    def _linea_de_hecha(self, p: dict, ahora) -> str:
        veces = int(p.get("veces") or 0)
        partes = [str(p.get("id")), describir_regla(p["regla"], ahora.tzinfo),
                  (f"terminó: sonó {veces} veces, la última " if veces > 1 else "se hizo ")
                  + _cuando_legible(p["ultima"], ahora)]
        if p.get("callo"):
            partes.append("no le dijiste nada")
        return f"- {' · '.join(partes)} — «{str(p.get('encargo') or '')[:120]}»"

    def _linea_del_resumen(self, p: dict, ahora) -> str:
        if p.get("estado") == "rota":
            return (f"- {p['id']} · ROTA ({p.get('rota_motivo') or 'datos ilegibles'}): no va a sonar — "
                    f"«{str(p.get('encargo') or '')[:160]}»")
        partes = [p["id"], describir_regla(p["regla"], ahora.tzinfo)]
        if p.get("estado") == "pausada":
            partes.append("PAUSADA")
        elif p.get("proxima"):
            partes.append("próxima " + _cuando_legible(p["proxima"], ahora))
        elif p.get("pendiente"):
            partes.append("sonando ahora, por entregar")
        partes.append("por WhatsApp" if (p.get("origen") or {}).get("channel") == "whatsapp" else "por el panel")
        if p.get("repaso"):
            partes.append("tu repaso de la mañana (tuyo, no lo pidió él; se cambia con `repaso: true`)")
        if p.get("vigilar"):
            partes.append("vigilancia, " + (f"lo último visto {_cuando_legible(p['visto_cuando'], ahora)}"
                                            if p.get("visto_cuando") else "aún sin nada visto"))
        if p.get("ultima") and (p.get("proxima") or p.get("estado") == "pausada"):
            veces = int(p.get("veces") or 0)
            dicho = (f"ha sonado {veces} veces, la última " if veces > 1 else "sonó ") + _cuando_legible(p["ultima"], ahora)
            if p.get("pendiente"):
                dicho += " y esa vuelta SIGUE EN MARCHA"
            elif p.get("callo"):
                dicho += " (no había nada que decirle)"
            partes.append(dicho)
        return f"- {' · '.join(partes)} — «{p['encargo'][:160]}»"
