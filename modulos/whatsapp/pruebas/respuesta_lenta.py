# -*- coding: utf-8 -*-
"""Banco de la respuesta de una llamada con un modelo lento: el modelo y la voz son falsos."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from modulos.whatsapp import llamadas                          # noqa: E402
from modulos.whatsapp.llamadas_voz import VozParaLlamada       # noqa: E402

# Demora simulada de la síntesis de un trozo. En la realidad es abrir la conexión con Edge TTS;
# aquí basta con que sea fija y corta.
DEMORA_VOZ = 0.05


def plazos(sin_palabra: float, escribiendo: float, relleno: float) -> None:
    """Fija los tres plazos del módulo; el código los lee como globales en cada llamada.

    Valores reales: 7 s, 30 s y 5 s.
    """
    llamadas.SEGUNDOS_MAXIMOS_SIN_UNA_PALABRA = sin_palabra
    llamadas.SEGUNDOS_MAXIMOS_ESCRIBIENDO = escribiendo
    llamadas.SEGUNDOS_ANTES_DE_GANAR_TIEMPO = relleno

bien = 0
mal = 0


async def _hasta(condicion, tope: float, paso: float = 0.01) -> bool:
    """Sondea hasta que `condicion()` se cumpla o hasta `tope` segundos.

    Solo para el banco: no corre en el camino de la voz.
    """
    t = time.monotonic()
    while not condicion():
        if time.monotonic() - t >= tope:
            return False
        await asyncio.sleep(paso)
    return True


def comprobar(nombre: str, condicion: bool, detalle: str = "") -> None:
    global bien, mal
    if condicion:
        bien += 1
        print(f"  [OK ] {nombre}" + (f" -> {detalle}" if detalle else ""))
    else:
        mal += 1
        print(f"  [MAL] {nombre}")
        if detalle:
            print(f"        -> {detalle}")


# Dobles de prueba.

class ModeloDeMentira:
    """Escribe una respuesta a trozos, con el ritmo indicado.

    `arranque` es el tiempo hasta la primera palabra (el silencio que oye quien llama); `entre`,
    el tiempo entre trozos.
    """

    def __init__(self, texto: str, arranque: float = 0.0,
                 entre: float = 0.0, trozos: int = 4):
        self.texto = texto
        self.arranque = arranque
        self.entre = entre
        self.trozos = trozos
        self.cancelado = False
        self.preguntas = []

    async def chat_completion(self, mensajes, parse_json=True,
                              content_streaming_callback=None,
                              agent_source=None, **otros):
        self.preguntas.append(mensajes)
        # Sobre JSON que devuelve el modelo de contactos, tal cual.
        # `_VozDelSobre` tiene que saber abrirlo.
        sobre = json.dumps({"response": self.texto, "urgente": False,
                            "para_el_usuario": ""}, ensure_ascii=False)
        try:
            await asyncio.sleep(self.arranque)
            paso = max(1, len(sobre) // self.trozos)
            for i in range(0, len(sobre), paso):
                if content_streaming_callback:
                    await content_streaming_callback(sobre[i:i + paso])
                await asyncio.sleep(self.entre)
            return {"success": True, "data": sobre}
        except asyncio.CancelledError:
            self.cancelado = True
            raise


class ModeloMudo:
    """Modelo que nunca escribe: el único caso en que rendirse está justificado."""

    def __init__(self):
        self.cancelado = False

    async def chat_completion(self, mensajes, **otros):
        try:
            await asyncio.sleep(30)
            return {"success": True, "data": "{}"}
        except asyncio.CancelledError:
            self.cancelado = True
            raise


def _voz_de_mentira() -> VozParaLlamada:
    """Voz real con la síntesis sustituida: sin red, y el PCM es el propio texto, para poder leer lo
    dicho.
    """
    v = VozParaLlamada()

    async def _mp3(texto, tope=0.0, etiqueta="voz"):
        await asyncio.sleep(DEMORA_VOZ)
        return texto.encode("utf-8")

    v._mp3 = _mp3
    v.a_pcm = staticmethod(lambda mp3: mp3)
    # Sin sockets de Edge TTS: encenderlos conectaría con Microsoft.
    v._sockets = None
    VozParaLlamada._sin_sockets_dicho = True
    for f in llamadas.FRASES_FIJAS:
        v._precocinado[f] = f.encode("utf-8")
    return v


def _cabeza(modelo) -> llamadas.CabezaDeLlamada:
    """Una cabeza lista para hablar, sin red, sin disco y sin historial."""
    from modulos.whatsapp import agente, depuracion

    c = llamadas.CabezaDeLlamada("", "quien llama")
    # No escribe en el chat de ningún contacto: el banco no debe añadir conversaciones que nunca
    # ocurrieron.
    apuntado = []
    c._dejar_constancia = lambda dijo, contesto: apuntado.append((dijo, contesto))
    c.constancia = apuntado

    llamadas._VOZ_COMPARTIDA = _voz_de_mentira()
    # Asignar el cliente aquí oculta un fallo: en producción cada turno construye uno nuevo,
    # y `_cliente_del_modelo` no lo encuentra.
    agente.api_whatsapp_contacts = modelo
    # Se anula el volcado a `datos/depuracion/`: en un banco sobra y escribe en disco.
    depuracion.log_llamada_modelo = lambda *a, **k: None
    depuracion.log_respuesta_modelo = lambda *a, **k: None
    return c


async def _hablar(cabeza, dijo: str) -> list:
    """Lo que sale por la linea, trozo a trozo, ya en texto."""
    salida = []
    async for pcm in cabeza.responder(dijo):
        salida.append(pcm.decode("utf-8", "replace"))
    return salida


# Casos de prueba.

RESPUESTA = ("Si, claro, el pedido lo tienes para el jueves por la tarde. "
             "Le digo a Sharith que te confirme la hora exacta manana.")


async def caso_tarda_en_terminar():
    """El modelo empieza pronto y tarda en terminar: la respuesta se dice entera.

    Un tope sobre la generación completa la cortaría a mitad.
    """
    print("\n[1] EL MODELO TARDA EN TERMINAR (pero ya esta hablando)")
    # El tope mide cada espera, no la generación entera.
    # El relleno va holgado: con margen justo, recompilar un .pyc hace fallar el banco.
    plazos(sin_palabra=0.60, escribiendo=5.00, relleno=3.00)
    modelo = ModeloDeMentira(RESPUESTA, arranque=0.05, entre=0.15, trozos=8)
    c = _cabeza(modelo)
    dicho = "".join(await _hablar(c, "oye, y el pedido?"))

    comprobar("se dice la respuesta ENTERA",
              dicho.strip().endswith("manana."),
              f"acaba en ...{dicho.strip()[-28:]!r}")
    comprobar("no se cancelo al modelo", not modelo.cancelado)
    comprobar("no se colo la frase de relleno",
              llamadas.GANAR_TIEMPO not in dicho)
    comprobar("el turno queda apuntado en la conversacion",
              len(c.turnos) == 2 and c.turnos[-1]["role"] == "assistant",
              f"{len(c.turnos)} turnos")


async def caso_gana_tiempo():
    """El modelo tarda en arrancar: no suena nada antes de la respuesta, que llega entera y no se
    cancela.

    Ver `GANAR_TIEMPO` en `llamadas.py`.
    """
    print("\n[2] TARDA EN ARRANCAR: SE ESPERA, NO SE METE NADA DELANTE")
    # El arranque cae entre el plazo del relleno (0,35 s) y el de silencio del
    # modelo (1,20 s).
    plazos(sin_palabra=1.20, escribiendo=5.00, relleno=0.35)
    modelo = ModeloDeMentira(RESPUESTA, arranque=0.60, entre=0.01)
    c = _cabeza(modelo)
    trozos = await _hablar(c, "me confirmas el pedido?")
    dicho = "".join(trozos)

    comprobar("lo PRIMERO que suena es la respuesta, no una frase enlatada",
              trozos and trozos[0] not in llamadas.FRASES_FIJAS
              and trozos[0] != llamadas.GANAR_TIEMPO,
              f"primero: {trozos[0][:40]!r}" if trozos else "no sono nada")
    comprobar("y la respuesta llega entera aunque tarde en arrancar",
              dicho.strip().endswith("manana."))
    comprobar("no se cancelo al modelo", not modelo.cancelado)
    comprobar("lo apuntado es la respuesta",
              llamadas.GANAR_TIEMPO not in c.ultimo_dicho,
              c.ultimo_dicho[:60])


async def caso_mudo():
    """El modelo no escribe nada y se rinde: es correcto, pero la pregunta queda en el historial."""
    print("\n[3] EL MODELO NO ESCRIBE NADA (el unico caso que si se rinde)")
    plazos(sin_palabra=0.60, escribiendo=5.00, relleno=0.35)
    modelo = ModeloMudo()
    c = _cabeza(modelo)
    trozos = await _hablar(c, "hola, esta Sharith?")

    comprobar("se cancelo al modelo colgado", modelo.cancelado)
    # `responder` no inventa respuesta: el silencio lo tapa
    # `Atendedora.contestar_a_lo_oido`.
    comprobar("`responder` no se inventa una respuesta", trozos == [],
              f"sono: {trozos}")
    # Comprueba que la pregunta queda en turnos e historial.
    comprobar("la pregunta de quien llamo QUEDA APUNTADA",
              len(c.turnos) == 1 and "esta Sharith?" in c.turnos[0]["content"],
              f"turnos: {c.turnos}")
    comprobar("y tambien en el historial del chat",
              c.constancia and c.constancia[0][0] == "hola, esta Sharith?",
              f"constancia: {c.constancia}")


async def caso_cortado():
    """Se corta a media respuesta y lo ya dicho queda en el historial.

    Guardar `""` haría que el turno siguiente respondiera a otra cosa.
    """
    print("\n[4] SE CORTA A MEDIAS: LO QUE YA SE DIJO NO SE TIRA")
    # Con `entre` bajo el tope de "escribiendo" caben dos trozos antes del corte.
    # Con uno solo, lo dicho depende del reparto del JSON.
    plazos(sin_palabra=0.60, escribiendo=1.20, relleno=3.00)
    modelo = ModeloDeMentira(RESPUESTA, arranque=0.05, entre=0.30, trozos=6)
    c = _cabeza(modelo)
    dicho = "".join(await _hablar(c, "y el pedido del jueves?"))

    comprobar("se corto al modelo eterno", modelo.cancelado)
    comprobar("algo se dijo en voz alta", bool(dicho.strip()),
              f"{len(dicho)} caracteres")
    comprobar("lo dicho queda apuntado como turno de Atlas",
              len(c.turnos) == 2 and c.turnos[-1]["role"] == "assistant"
              and c.turnos[-1]["content"].strip() != "",
              f"apuntado: {c.ultimo_dicho[:60]!r}")
    comprobar("y coincide con lo que salio por la linea",
              c.ultimo_dicho.replace(" ", "")[:40] in dicho.replace(" ", ""),
              f"dicho: {dicho[:60]!r}")
    comprobar("la pregunta tambien queda apuntada",
              any("pedido del jueves" in t.get("content", "") for t in c.turnos))


async def caso_calentar():
    """La primera pregunta del proceso es lenta: `preparar()` se adelanta al descolgar, una sola
    vez.
    """
    print("\n[5] EL PEAJE DE LA PRIMERA PREGUNTA SE PAGA ANTES DE DESCOLGAR")
    plazos(sin_palabra=0.60, escribiendo=5.00, relleno=1.50)
    llamadas._MODELO_CALIENTE = False
    modelo = ModeloDeMentira(RESPUESTA, arranque=0.01, entre=0.01)
    c = _cabeza(modelo)
    # La voz va precocinada en el doble: no hace falta tocar la red.
    await c.preparar()

    comprobar("`preparar()` calienta el modelo",
              len(modelo.preguntas) == 1,
              f"{len(modelo.preguntas)} pregunta(s)")
    comprobar("y el calentamiento NO lleva la conversacion de nadie",
              modelo.preguntas and len(modelo.preguntas[0]) == 1,
              f"{modelo.preguntas[0] if modelo.preguntas else None}")

    otra = llamadas.CabezaDeLlamada("", "otro que llama")
    otra._dejar_constancia = lambda dijo, contesto: None
    await otra.preparar()
    comprobar("la segunda llamada YA NO lo repite",
              len(modelo.preguntas) == 1,
              f"{len(modelo.preguntas)} pregunta(s) en total")

    await _hablar(c, "hola?")
    comprobar("y preguntar de verdad usa EL MISMO cliente que se calento",
              len(modelo.preguntas) == 2,
              f"{len(modelo.preguntas)} pregunta(s) en total")


async def caso_la_atendedora_se_disculpa():
    """La respuesta llega vacía: quien llama oye una disculpa, no silencio.

    Mira la Atendedora; el resto de casos mira `CabezaDeLlamada.responder`.
    """
    print("\n[6] NI UN BYTE POR LA LINEA: LA ATENDEDORA SE DISCULPA")
    import base64
    from modulos.whatsapp.llamadas_nucleo import Atendedora

    plazos(sin_palabra=0.60, escribiendo=5.00, relleno=3.00)
    c = _cabeza(ModeloDeMentira(RESPUESTA, arranque=0.01, entre=0.01))

    dicho = []
    at = Atendedora()
    at.cerebro = c
    at.saliente = False
    # Simula una llamada en curso: `decir_pcm` no envía nada con la llamada cerrada.
    at.en_llamada = True

    async def buzon(mensaje):
        if mensaje.get("t") == "decir":
            dicho.append(base64.b64decode(mensaje["pcm"])
                         .decode("utf-8", "replace"))
    at.enviar_al_motor = buzon

    # La cabeza debe nacer con `ultimo_dicho`: `contestar_a_lo_oido` lo lee al terminar, y sin él
    # un fallo temprano daría `AttributeError`.
    comprobar("una cabeza recien hecha ya trae `ultimo_dicho`",
              getattr(c, "ultimo_dicho", None) == "",
              repr(getattr(c, "ultimo_dicho", "NO EXISTE")))

    async def sin_una_palabra(dijo):
        return
        yield b""  # nunca se alcanza; hace generadora la función

    responder_de_verdad = c.responder
    c.responder = sin_una_palabra

    await at.contestar_a_lo_oido("me escuchas?")
    comprobar("se entendio algo -> se dice PERDIDA, no 'no te escuche'",
              dicho and dicho[-1] == llamadas.PERDIDA,
              f"sono {dicho[-1][:45]!r}" if dicho else "NO SONO NADA")

    await at.contestar_a_lo_oido("hola?")
    comprobar("a la segunda seguida NO repite la misma frase",
              len(dicho) == 2 and dicho[-1] == llamadas.INSISTE,
              f"sono {dicho[-1][:45]!r}" if len(dicho) > 1
              else f"solo sonaron {len(dicho)}")

    await at.contestar_a_lo_oido("")
    comprobar("y sin entender nada se dice MULETILLA",
              len(dicho) == 3 and dicho[-1] == llamadas.MULETILLA,
              f"sono {dicho[-1][:45]!r}" if len(dicho) > 2
              else f"solo sonaron {len(dicho)}")

    # Turno completo: la respuesta se dice entera.
    c.responder = responder_de_verdad
    antes = len(dicho)
    fallo = ""
    try:
        await at.contestar_a_lo_oido("y el pedido del jueves?")
    except Exception as e:
        fallo = f"{type(e).__name__}: {e}"
    nuevo = "".join(dicho[antes:])

    comprobar("un turno BUENO no revienta", not fallo,
              fallo or "sin excepcion")
    comprobar("y sale la respuesta de verdad, no una disculpa",
              nuevo.strip().endswith("manana.")
              and llamadas.PERDIDA not in nuevo,
              f"acaba en ...{nuevo.strip()[-28:]!r}")
    comprobar("tras contestar bien, la disculpa vuelve a la normal",
              at.ultima_disculpa == "", f"quedo en {at.ultima_disculpa!r}")

    # Cancelar la tarea no basta: su `finally` corre igual. La puerta está en `decir_pcm`, por
    # donde sale toda la voz.
    c.responder = sin_una_palabra
    at.en_llamada = False
    antes_de_colgar = len(dicho)
    await at.contestar_a_lo_oido("me escuchas?")
    comprobar("y con la llamada ya cerrada no sale ni la disculpa",
              len(dicho) == antes_de_colgar,
              f"{len(dicho) - antes_de_colgar} orden(es) de voz tras colgar")


def caso_un_solo_cliente():
    """`_cliente_del_modelo` devuelve siempre el mismo cliente.

    Un cliente nuevo por turno anularía el calentamiento. Debe publicarse en
    `modulos.whatsapp.agente`; un atributo del agente no basta.
    """
    print("\n[7] UN SOLO CLIENTE PARA TODA LA LLAMADA, NO UNO POR PREGUNTA")
    import ast as _ast
    import os as _os
    from modulos.whatsapp import agente

    guardado = getattr(agente, "api_whatsapp_contacts", None)
    try:
        # Parte con el módulo sin cliente publicado, como al arrancar.
        if hasattr(agente, "api_whatsapp_contacts"):
            delattr(agente, "api_whatsapp_contacts")
        if hasattr(llamadas.CabezaDeLlamada, "_api_de_repuesto"):
            delattr(llamadas.CabezaDeLlamada, "_api_de_repuesto")

        c = llamadas.CabezaDeLlamada("", "quien llama")
        uno = c._cliente_del_modelo()
        dos = c._cliente_del_modelo()
        otra = llamadas.CabezaDeLlamada("", "otro")._cliente_del_modelo()
        comprobar("dos preguntas seguidas usan EL MISMO cliente", uno is dos,
                  f"{id(uno)} vs {id(dos)}")
        comprobar("y una llamada nueva tambien", uno is otra,
                  f"{id(uno)} vs {id(otra)}")

        # Si `atlas.py` publica el cliente, ese es el que se usa: es el que reconfigura
        # Ajustes.
        centinela = object()
        agente.api_whatsapp_contacts = centinela
        comprobar("si `atlas.py` lo publico, se usa ESE",
                  c._cliente_del_modelo() is centinela, "el publicado gana")
    finally:
        if guardado is None:
            if hasattr(agente, "api_whatsapp_contacts"):
                delattr(agente, "api_whatsapp_contacts")
        else:
            agente.api_whatsapp_contacts = guardado

    # Comprueba `atlas.py` con el AST, no con una búsqueda de texto: la cadena
    # aparece también en los comentarios.
    raiz = _os.path.join(RAIZ, "atlas.py")
    try:
        arbol = _ast.parse(open(raiz, encoding="utf-8").read())
    except Exception as e:
        comprobar("se puede leer atlas.py", False, str(e))
        return
    publica = False
    for n in _ast.walk(arbol):
        if not isinstance(n, _ast.Assign):
            continue
        for destino in n.targets:
            # Una asignación `self.api_whatsapp_contacts = ...` no cuenta: solo cuenta la
            # que lo publica en el módulo.
            if (isinstance(destino, _ast.Attribute)
                    and destino.attr == "api_whatsapp_contacts"
                    and isinstance(destino.value, _ast.Name)
                    and destino.value.id != "self"):
                publica = True
    comprobar("`atlas.py` publica el cliente en el modulo", publica,
              "hay una asignacion `<modulo>.api_whatsapp_contacts = ...`")


async def caso_la_interrumpen():
    """Si le hablan encima, Atlas se calla: se envía `callar` al motor (si no, la cola sigue
    sonando), el turno se conserva, su propio eco no la calla y el siguiente vuelve con voz
    (`reanudar`).
    """
    print("\n[8] SI LE HABLAN ENCIMA, SE CALLA")
    import base64
    from modulos.whatsapp import llamadas_nucleo as ln

    plazos(sin_palabra=0.60, escribiendo=5.00, relleno=3.00)
    c = _cabeza(ModeloDeMentira(RESPUESTA, arranque=0.01, entre=0.01))

    ordenes = []
    at = ln.Atendedora()
    at.cerebro = c
    at.saliente = False
    at.en_llamada = at.contesto = True

    async def buzon(mensaje):
        ordenes.append(mensaje.get("t"))
    at.enviar_al_motor = buzon

    # `CORTAR_SI_HABLAN_ENCIMA` está apagado por defecto. El caso lo enciende a mano
    # para probar el cableado.
    antes_interrumpir = ln.CORTAR_SI_HABLAN_ENCIMA
    ln.CORTAR_SI_HABLAN_ENCIMA = True

    # Sin detector no se corta: si `hay_voz` devuelve None, no frena nada, porque el
    # nivel solo no distingue al interlocutor del eco de la propia Atlas.
    at._oreja_de_corte = False
    at.hablando = True

    def _ruido(nivel):
        import array, random
        r = random.Random(3)
        return array.array("h", [int(r.gauss(0, nivel)) for _ in range(1920)]).tobytes()

    sin_detector = any(at._le_hablan_encima(_ruido(9000)) for _ in range(6))
    comprobar("SIN detector de voz no se corta nunca", not sin_detector,
              "el nivel solo no distingue el eco")

    # Con un detector que sí decide.
    class _DetectorQueDiceSi:
        listo = True

        def preparar(self):
            return True

        def hay_voz(self, pcm):
            return True

    at._oreja_de_corte = _DetectorQueDiceSi()
    at._paquetes_encima = 0

    def _tanda(nivel):
        import array, random
        r = random.Random(7)
        return array.array("h", [int(r.gauss(0, nivel)) for _ in range(1920)]).tobytes()

    # El eco de la propia Atlas no la calla: mientras habla llegan niveles muy bajos.
    for _ in range(6):
        at._le_hablan_encima(_tanda(8))
    comprobar("el eco de Atlas no la calla a si misma",
              not at._le_hablan_encima(_tanda(8)),
              f"{at._paquetes_encima} paquete(s) contados")

    # Un golpe suelto tampoco la calla: hace falta que dure.
    at._paquetes_encima = 0
    comprobar("un golpe suelto no la calla",
              not at._le_hablan_encima(_tanda(4000)),
              "hace falta mas de un paquete")

    # Alguien hablando encima sí la calla.
    comprobar("alguien hablando encima SI la calla",
              at._le_hablan_encima(_tanda(4000)),
              f"a los {ln.PAQUETES_PARA_CORTARLA} paquetes")

    await at._callarse_y_escuchar()
    comprobar("se le manda `callar` al motor, no solo a Python",
              "callar" in ordenes, f"ordenes: {ordenes}")
    comprobar("y deja de estar hablando", not at.hablando, "hablando=False")
    comprobar("el turno de quien habla NO se borra", at._me_cortaron,
              "marcado para no reiniciarlo")

    dicho = []

    async def buzon2(mensaje):
        if mensaje.get("t") == "decir":
            dicho.append(base64.b64decode(mensaje["pcm"]).decode("utf-8", "replace"))
    at.enviar_al_motor = buzon2
    await at.contestar_a_lo_oido("y entonces?")
    comprobar("tras cortarla, el turno siguiente vuelve a sonar",
              "".join(dicho).strip().endswith("manana."),
              f"{len(''.join(dicho))} caracteres de voz")
    comprobar("y la bandera de 'me cortaron' se limpia sola",
              not at._me_cortaron, "lista para la siguiente")
    ln.CORTAR_SI_HABLAN_ENCIMA = antes_interrumpir
    comprobar("y viene APAGADO de fabrica, hasta resolver el eco",
              not antes_interrumpir, "ATLAS_LLAMADA_INTERRUMPIR=0")


# Las llamadas no hacen cola en el limitador.

class _Fin(BaseException):
    """Para en seco justo detrás del limitador de `api_client`."""


def _esperas_del_limitador(patron: str, de_voz: int = 0, chats: int = 13) -> dict:
    """Devuelve las esperas del limitador de `api_client` para `chats` peticiones de chat, con
    `de_voz` peticiones de voz intercaladas.

    Usa reloj virtual y bucle propio: no llamar desde dentro de otro bucle.
    """
    import contextvars
    import types
    from core import api_client as ac

    reloj = {"t": 1000.0}
    actual = contextvars.ContextVar("actual")
    dormir_de_verdad = asyncio.sleep

    async def dormir(s):
        actual.get().append(round(s, 6))
        reloj["t"] += s
        await dormir_de_verdad(0)

    def parar(*a, **k):
        raise _Fin()

    guardado = (ac.time, ac.asyncio, ac.DebugLogger, ac.get_model_config)
    ac.time = types.SimpleNamespace(time=lambda: reloj["t"])
    ac.asyncio = types.SimpleNamespace(sleep=dormir)
    ac.DebugLogger = types.SimpleNamespace(save_turn=lambda *a, **k: None,
                                           save_response=lambda *a, **k: None)
    ac.get_model_config = parar
    api = ac.NvidiaAPI.__new__(ac.NvidiaAPI)
    api.requests_per_minute = 10
    api.tokens = 10
    api.last_refill = reloj["t"]
    api.model = "x"
    api.role = "whatsapp_contacts"
    api.gui = None

    async def una(tipo):
        mias = []
        actual.set(mias)
        kw = {"voice_call": True} if tipo == "voz" else {}
        try:
            await api.chat_completion([{"role": "user", "content": "hola"}],
                                      parse_json=False, **kw)
        except _Fin:
            pass
        return tipo, round(sum(mias), 6)

    orden = ["chat"] * chats
    for k in range(de_voz):
        orden.insert(min(len(orden), 1 + k * chats // max(1, de_voz) + k), "voz")

    async def correr():
        if patron == "seguidas":
            return [await una(t) for t in orden]
        return await asyncio.gather(*(una(t) for t in orden))

    loop = asyncio.new_event_loop()
    try:
        res = loop.run_until_complete(correr())
    finally:
        loop.close()
        ac.time, ac.asyncio, ac.DebugLogger, ac.get_model_config = guardado
    return {"chat": [s for t, s in res if t == "chat"],
            "voz": [s for t, s in res if t == "voz"], "fichas": api.tokens}


# Esperas de referencia del chat con `api_client`. El límite no debe cambiar.
ESPERAS_DEL_CHAT_ANTES = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 6.0, 0, 6.0]


async def caso_la_llamada_no_hace_cola():
    """Las llamadas no esperan ni consumen cupo del limitador.

    Llamadas y chat de WhatsApp comparten el cliente y su cubo de diez por minuto.
    """
    print("\n[10] LA LLAMADA NO HACE COLA; EL CHAT SIGUE COMO ANTES")
    def medir():
        return {"voz": _esperas_del_limitador("seguidas", de_voz=30, chats=0),
                "mezcla_voz": _esperas_del_limitador("seguidas", de_voz=30),
                "seguidas": _esperas_del_limitador("seguidas"),
                "a_la_vez": _esperas_del_limitador("a_la_vez"),
                "seguidas+voz": _esperas_del_limitador("seguidas", de_voz=20),
                "a_la_vez+voz": _esperas_del_limitador("a_la_vez", de_voz=20)}

    m = await asyncio.to_thread(medir)
    comprobar("30 peticiones de llamada de golpe: ninguna espera, ni gasta ficha",
              len(m["voz"]["voz"]) == 30 and sum(m["voz"]["voz"]) == 0
              and m["voz"]["fichas"] == 10, f"fichas {m['voz']['fichas']}")
    comprobar("y entre 13 del chat, tampoco esperan",
              sum(m["mezcla_voz"]["voz"]) == 0, f"{m['mezcla_voz']['voz'][:5]}...")
    for patron in ("seguidas", "a_la_vez"):
        comprobar(f"el chat espera exactamente lo de antes ({patron})",
                  m[patron]["chat"] == ESPERAS_DEL_CHAT_ANTES, f"{m[patron]['chat']}")
        mezcla = m[patron + "+voz"]
        comprobar(f"y lo mismo con 20 de llamada por medio ({patron})",
                  mezcla["chat"] == ESPERAS_DEL_CHAT_ANTES and sum(mezcla["voz"]) == 0,
                  f"{mezcla['chat']}")

    # Quien pide la petición es la llamada: `_pensar` y el calentamiento.
    class _ApuntaLoQuePide:
        def __init__(self):
            self.kw = []

        async def chat_completion(self, mensajes, content_streaming_callback=None, **kw):
            self.kw.append(kw)
            return {"success": True, "data": "Vale."}

    modelo = _ApuntaLoQuePide()
    c = _cabeza(modelo)
    await c._pensar("hola")
    llamadas._MODELO_CALIENTE = False
    await c._calentar_el_modelo()
    comprobar("`_pensar` y el calentamiento piden `voice_call=True`",
              len(modelo.kw) == 2 and all(k.get("voice_call") is True for k in modelo.kw),
              f"{[k.get('voice_call') for k in modelo.kw]}")


def caso_nadie_mas_se_salta_la_cola():
    """Solo las llamadas pasan `voice_call` al cliente.

    Se comprueba con el AST: el nombre aparece también en comentarios.
    """
    print("\n[11] NADIE MAS SE SALTA LA COLA")
    import ast as _ast
    fuera = {"pruebas", ".claude", "obsidian_vault", "venv", ".venv", "node_modules",
             "__pycache__", "workspace", "scratch", "datos"}
    culpables = []
    vistos = 0
    for raiz, dirs, ficheros in os.walk(RAIZ):
        dirs[:] = [d for d in dirs if d not in fuera and not d.startswith(("_respaldo", "."))]
        for f in ficheros:
            if not f.endswith(".py"):
                continue
            ruta = os.path.join(raiz, f)
            try:
                arbol = _ast.parse(open(ruta, encoding="utf-8", errors="replace").read())
            except SyntaxError:
                continue
            vistos += 1
            rel = os.path.relpath(ruta, RAIZ).replace(os.sep, "/")
            for n in _ast.walk(arbol):
                if not isinstance(n, _ast.Call):
                    continue
                for kw in n.keywords:
                    if kw.arg != "voice_call":
                        continue
                    if isinstance(kw.value, _ast.Constant) and kw.value.value is False:
                        continue
                    # `core/api_client.py` puede pasar `voice_call` a sí mismo.
                    if (rel == "core/api_client.py" and isinstance(kw.value, _ast.Name)
                            and kw.value.id == "voice_call"):
                        continue
                    if rel != "modulos/whatsapp/llamadas.py":
                        culpables.append(f"{rel}:{n.lineno}")
    comprobar("solo `llamadas.py` pide saltarse el limitador", not culpables,
              f"{vistos} ficheros; fuera de sitio: {culpables}")


# Guardia del eco y corte con referencia.

def _habla(segundos, r, nivel):
    """Ruido con envolvente de habla: sílabas de 120-300 ms en grupos."""
    import numpy as np
    n = int(segundos * 16000)
    env = np.zeros(n)
    t = 0.0
    while t < segundos:
        for _ in range(r.randint(2, 5)):
            d = r.uniform(0.12, 0.30)
            i, j = int(t * 16000), min(n, int((t + d) * 16000))
            if j > i:
                env[i:j] = r.uniform(0.4, 1.0) * np.hanning(j - i)
            t += d
        t += r.uniform(0.05, 0.25) if r.random() < 0.8 else r.uniform(0.3, 0.7)
    x = np.random.default_rng(r.randrange(2 ** 31)).normal(0, 1, n)
    return (x * env * nivel).astype(np.float32)


def _veredictos(ln, ella, llega, t0=100.0, cola=0.0):
    """Veredictos de `_ReferenciaDeEco`, paquete a paquete (120 ms).

    `cola`: segundos de voz encolados que aún no suenan. La envolvente se registra al salir hacia
    la Boca, no al sonar.
    """
    import types
    reloj = types.SimpleNamespace(monotonic=lambda: t0)
    guardado = ln.time
    ln.time = reloj
    try:
        ref = ln._ReferenciaDeEco()
        for k in range(0, len(ella), 16000):
            ref.anotar_salida(ella[k:k + 16000].astype("<i2").tobytes(), t0 + k / 16000)
        if cola:
            import numpy as _np
            futuro = (_np.zeros(int(cola * 16000), _np.float32) + 3000).astype("<i2")
            ref.anotar_salida(futuro.tobytes(), t0 + len(ella) / 16000)
        salida = []
        n = 1920
        for k in range(0, len(llega) - n, n):
            llegada = t0 + (k + n) / 16000
            reloj.monotonic = lambda: llegada
            pcm = llega[k:k + n].clip(-32768, 32767).astype("<i2").tobytes()
            salida.append((llegada - t0, ref.anotar_entrada(pcm, llegada), ref.otro_ms))
        return salida
    finally:
        ln.time = guardado


def caso_la_guardia_del_eco():
    """Distingue la voz de Atlas de la de quien llama, con señales y con palabras.

    Con altavoz, la voz de Atlas vuelve al reconocedor alterada: sin esta guardia, Atlas se
    contestaría a sí misma.
    """
    print("\n[12] LA GUARDIA DEL ECO")
    import random
    import numpy as np
    from modulos.whatsapp import llamadas_nucleo as ln

    r = random.Random(5)
    otros = 0
    ecos = total = 0
    peor_sin_explicar = 0.0
    for caso in range(50):
        ella = _habla(6.0, r, 3500)
        retardo, ganancia = r.uniform(0.08, 0.6), r.uniform(0.05, 1.2)
        s = int(retardo * 16000)
        llega = np.zeros(len(ella), np.float32)
        vaiven = 1 + 0.2 * np.sin(np.arange(len(ella) - s) / 16000 * 6.28 * r.uniform(0.2, 1.0))
        llega[s:] = np.convolve(ella[: len(ella) - s], np.ones(2) / 2, mode="same") * ganancia * vaiven
        llega += np.random.default_rng(caso).normal(0, 105, len(ella)).astype(np.float32)
        vs = _veredictos(ln, ella, llega)
        otros += sum(v == "otro" for _, v, _ in vs)
        peor_sin_explicar = max([peor_sin_explicar] + [ms for _, _, ms in vs])
        if ganancia >= 0.3:
            utiles = [v for t, v, _ in vs if t >= 1.4]
            total += len(utiles)
            ecos += sum(v == "eco" for v in utiles)
    comprobar("50 ecos puros (retraso y ganancia al azar): nunca 'otro'", otros == 0,
              f"{otros} paquete(s) 'otro'")
    comprobar("y se reconocen como eco casi siempre", ecos >= 0.8 * total,
              f"{ecos}/{total} = {ecos / max(1, total):.0%}")
    comprobar("con eco puro, lo que queda sin explicar no llega al umbral de corte",
              peor_sin_explicar < ln.MS_OTRO_PARA_CORTAR,
              f"peor {peor_sin_explicar:.0f} ms (umbral {ln.MS_OTRO_PARA_CORTAR})")

    tarde, cortes, falsos, vistos = [], [], 0, 0
    for caso in range(30):
        ella = _habla(6.0, r, 3500)
        otro = _habla(3.0, r, 3000)
        llega = np.random.default_rng(100 + caso).normal(0, 30, len(ella)).astype(np.float32)
        llega[32000:32000 + len(otro)] += otro
        if caso % 2:
            s = int(r.uniform(0.1, 0.5) * 16000)
            llega[s:] += np.convolve(ella[: len(ella) - s], np.ones(2) / 2, mode="same") * r.uniform(0.2, 0.8)
        vs = _veredictos(ln, ella, llega)
        durante = [v for t, v, _ in vs if 2.3 <= t <= 4.9]
        vistos += len(durante)
        falsos += sum(v == "eco" for v in durante)
        primero = next((t for t, v, _ in vs if t > 2.0 and v == "otro"), None)
        tarde.append((primero - 2.0) if primero else 9.9)
        corte = next((t for t, _, ms in vs if t > 2.0 and ms >= ln.MS_OTRO_PARA_CORTAR), None)
        cortes.append((corte - 2.0) if corte else 9.9)
    tarde.sort()
    cortes.sort()
    comprobar("y lo que no es su eco llega al umbral de corte en todos los casos",
              cortes[-1] < 9.0,
              f"mediana {cortes[len(cortes) // 2] * 1000:.0f} ms, peor {cortes[-1] * 1000:.0f} ms")
    comprobar("con alguien hablando encima sale 'otro' pronto",
              tarde[len(tarde) // 2] <= 0.36,
              f"mediana {tarde[len(tarde) // 2] * 1000:.0f} ms, p90 "
              f"{tarde[int(len(tarde) * 0.9)] * 1000:.0f} ms, peor {tarde[-1] * 1000:.0f} ms")
    comprobar("y casi nunca se toma por su eco", falsos <= 0.01 * vistos,
              f"{falsos}/{vistos} paquetes")
    comprobar("con ella callada no hay con qué comparar",
              ln._ReferenciaDeEco().anotar_entrada(bytes(3840), 5.0) is None, "None")

    # La envolvente se apunta al enviar el trozo a la boca, no al sonar: con audio largo hay
    # segundos de futuro. La búsqueda se acota a unos 2 s.
    ella = _habla(6.0, random.Random(11), 3500)
    s = int(0.25 * 16000)
    llega = np.zeros(len(ella), np.float32)
    llega[s:] = np.convolve(ella[: len(ella) - s], np.ones(2) / 2, mode="same") * 0.7
    llega += np.random.default_rng(11).normal(0, 105, len(ella)).astype(np.float32)
    seco = [v for _, v, _ in _veredictos(ln, ella, llega)]
    lleno = [v for _, v, _ in _veredictos(ln, ella, llega, cola=12.0)]
    comprobar("con 12 s encolados sin sonar, el veredicto no cambia",
              seco == lleno,
              f"{sum(a != b for a, b in zip(seco, lleno))} de {len(seco)} distintos")

    at = ln.Atendedora()
    dicho = "Te llamo de parte de Sharith, mañana te paso la cotización."
    comprobar("'charit' es ella (el reconocedor torciendo 'Sharith')",
              at._es_su_voz("charit", dicho), "eco")
    comprobar("'mañana a las tres' NO es ella",
              not at._es_su_voz("mañana a las tres", dicho), "se contesta")
    comprobar("un 'sí' de quien llama no es ella aunque ella dijera 'sí' ('otro' manda)",
              not at._es_su_voz("sí", "Sí, si quieres te lo mando.", "otro"),
              "con el sonido de otro")
    ahora = 50.0
    comprobar("un 'ajá' a mitad de su respuesta no se contesta",
              at._es_asentimiento_de_fondo("ajá", ahora - 4.0, ahora), "se ignora")
    comprobar("un 'sí' en su último segundo SÍ se contesta",
              not at._es_asentimiento_de_fondo("sí", ahora - 0.5, ahora), "se contesta")
    comprobar("un '¿aló?' encima del saludo que pregunta no se contesta",
              at._es_asentimiento_de_fondo("¿Aló?", ahora - 0.2, ahora,
                                           "Hola, soy Atlas. ¿En qué te puedo ayudar?", saludo=True),
              "es de quien descuelga")

    # La tercera respuesta seguida a algo dicho encima espera.
    class _Portero:
        frase_cerrada = True
        ultima_palabra = 0.0

        def texto(self):
            return "y eso que me cuentas"

        def oir(self, pcm):
            return False

        def reiniciar(self):
            pass

    at = ln.Atendedora()
    at.portero = _Portero()
    at.turno = ln.Turno(portero=at.portero)
    at.turno.hablo = True
    at.turno.esta_cerrado = True
    at._encima_seguidas = ln.ENCIMA_SEGUIDAS
    lanzadas = []
    at._contestar_ya = lambda *a: lanzadas.append(a)
    at._lo_que_dijeron_encima("Ya te dije lo que pasaba con el pedido.")
    comprobar("tras dos seguidas, la tercera espera una ventana normal",
              not lanzadas and not at.turno.esta_cerrado
              and at.turno.sonaba_encima.startswith("Ya te dije"),
              f"{len(lanzadas)} respuesta(s) en el acto")


class _PcmConEnvolvente:
    """Una voz de mentira cuyo PCM dura y suena (para el eco y los cortes)."""

    def __init__(self, segundos_por_letra=0.05):
        self.spl = segundos_por_letra

    def __call__(self, mp3):
        import random
        texto = mp3.decode("utf-8", "replace")
        r = random.Random(texto)
        return _habla(max(0.3, len(texto) * self.spl), r, 3500).astype("<i2").tobytes()


async def caso_la_cortan_con_referencia():
    """Con el interruptor puesto, se calla cuando le hablan encima, no con su eco.
    Apunta lo oído; una despedida cortada no cuelga.
    """
    print("\n[12b] CORTAR CON SU VOZ DE REFERENCIA")
    import base64
    import numpy as np
    from modulos.whatsapp import llamadas_nucleo as ln

    plazos(sin_palabra=2.0, escribiendo=10.0, relleno=5.0)
    antes = ln.CORTAR_SI_HABLAN_ENCIMA
    ln.CORTAR_SI_HABLAN_ENCIMA = True
    try:
        for con_colgar in (False, True):
            texto = ("Mira, te cuento lo del pedido con calma. Sale el jueves por la tarde. "
                     "Lo lleva Sharith en persona y llega el viernes." + (" [COLGAR]" if con_colgar else ""))
            c = _cabeza(ModeloDeMentira(texto, arranque=0.01, entre=0.01, trozos=6))
            c.voz.a_pcm = _PcmConEnvolvente()
            colgados = []
            c.colgar_ahora = lambda: colgados.append(1)

            class _Portero:
                frase_cerrada = False
                ultima_palabra = 0.0
                dice = ""

                def texto(self):
                    return self.dice

                def oir(self, pcm):
                    nuevo = self.dice != getattr(self, "_visto", "")
                    self._visto = self.dice
                    return nuevo

                def reiniciar(self):
                    self.dice = ""
                    self._visto = ""

            at = ln.Atendedora()
            at.cerebro = c
            at.portero = _Portero()
            at.turno = ln.Turno(portero=at.portero)
            at.en_llamada = at.contesto = True
            salida = []   # (monotonic, pcm)
            ordenes = []

            async def buzon(m):
                ordenes.append((time.monotonic(), m.get("t")))
                if m.get("t") == "decir":
                    salida.append(base64.b64decode(m["pcm"]))

            at.enviar_al_motor = buzon
            tarea = asyncio.create_task(at.contestar_a_lo_oido("hola"))
            # Lo que llega al motor: el eco de lo que sonó (300 ms, 0,6) y, a los 1,5 s de
            # que empiece la voz de Atlas, alguien que dice «espera».
            t_empieza = None
            palabra_en = None
            cortes_en = None
            rng = np.random.default_rng(3)
            import random
            otro = _habla(2.0, random.Random(9), 3000)

            def eco(desde):
                """Lo que sonó en la boca entre `desde` y `desde`+0,12 s, atenuado a 0,6."""
                x = np.zeros(1920, np.float32)
                hasta_callar = min([t for t, o in ordenes if o == "callar"] or [1e18])
                for (inicio, _, _, _), p in zip(at._sonando, salida):
                    m = np.frombuffer(p, "<i2").astype(np.float32)
                    a = int(round((desde - inicio) * 16000))
                    fin = int(round((min(desde + 0.12, hasta_callar) - inicio) * 16000))
                    lo, hi = max(0, a), min(len(m), fin, a + 1920)
                    if hi > lo:
                        x[lo - a:hi - a] += m[lo:hi]
                return x * 0.6

            # Un sleep(0.12) fijo sumaría el coste de cada paquete y atrasaría la escena: cada uno
            # duerme hasta su instante (time.monotonic()).
            siguiente = time.monotonic()
            for k in range(60):
                siguiente += 0.12
                await asyncio.sleep(max(0.0, siguiente - time.monotonic()))
                ahora = time.monotonic()
                ref = at._sonando[:]
                if t_empieza is None and ref:
                    t_empieza = ref[0][0] + ref[0][3]
                    k_empieza = k
                x = rng.normal(0, 30, 1920).astype(np.float32)
                if ref:
                    x += eco(ahora - 0.3 - 0.12)
                # La otra voz se cuenta en paquetes desde que empieza la respuesta: 13 paquetes
                # son 1,5 s, y 4 más son los 0,45 s hasta la palabra.
                if t_empieza is not None and k - k_empieza >= 13:
                    j = (k - k_empieza - 13) * 1920
                    if j < len(otro):
                        pedazo = otro[j:j + 1920]
                        x[:len(pedazo)] += pedazo
                    if k - k_empieza >= 17 and palabra_en is None:
                        at.portero.dice = "espera"
                        at.portero.ultima_palabra = ahora
                        palabra_en = k
                await at.atender_mensaje({"t": "oigo", "pcm": base64.b64encode(
                    x.clip(-32768, 32767).astype("<i2").tobytes()).decode()})
                if cortes_en is None and any(t == "callar" for _, t in ordenes):
                    cortes_en = k
                if tarea.done():
                    break
            await asyncio.wait_for(tarea, 10)
            callar = [t for t, o in ordenes if o == "callar"]
            despues = [t for t, o in ordenes if o == "decir" and callar and t > callar[0]]
            nombre = "con [COLGAR]" if con_colgar else "normal"
            # Margen de tres paquetes (360 ms). El paquete exacto del corte depende de la fase con
            # la rejilla de 120 ms; lo que importa es cortar enseguida.
            comprobar(f"({nombre}) su eco no la calla, 'espera' sí, y enseguida",
                      callar and palabra_en is not None and cortes_en is not None
                      and 0 <= cortes_en - palabra_en <= 3,
                      f"palabra en el paquete {palabra_en}, corte en {cortes_en}")
            comprobar(f"({nombre}) ni un `decir` detrás del `callar`", not despues,
                      f"{len(despues)} decir(es) tardíos")
            apuntado = c.turnos[-1]["content"] if c.turnos else ""
            comprobar(f"({nombre}) en la conversación queda lo que se oyó, con '…'",
                      apuntado.endswith("…") and len(apuntado) < len(texto) - 20,
                      repr(apuntado[-40:]))
            if con_colgar:
                await asyncio.sleep(1.5)
                comprobar("una despedida cortada no cuelga", not colgados,
                          f"{len(colgados)} cuelgue(s)")

        # El saludo cortado: su espera acaba en el acto.
        c = _cabeza(ModeloDeMentira("Vale.", arranque=0.01))
        at = ln.Atendedora()
        at.cerebro = c
        at.contesto = at.linea = at.medio = True

        async def nada(m):
            pass

        at.enviar_al_motor = nada
        c.voz._precocinado[c.saludo] = bytes(2 * 16000 * 3)
        ln._respiro_antes_de_saludar, respiro = (lambda: 0.0), ln._respiro_antes_de_saludar
        try:
            saludo = asyncio.create_task(at._saludar_si_toca())
            await asyncio.sleep(0.5)
            t = time.perf_counter()
            await at._callarse_y_escuchar()
            await asyncio.wait_for(saludo, 2.0)
            comprobar("un saludo cortado deja de esperar en el acto",
                      time.perf_counter() - t < 0.2, f"{(time.perf_counter() - t) * 1000:.0f} ms")
        finally:
            ln._respiro_antes_de_saludar = respiro
    finally:
        ln.CORTAR_SI_HABLAN_ENCIMA = antes


# Respuesta adelantada

class ModeloQueContesta:
    """Contesta a lo que le preguntan, a su ritmo, y apunta todo."""

    def __init__(self, arranque=0.05, entre=0.01, fallar_primera=False, recado=""):
        self.arranque = arranque
        self.entre = entre
        self.fallar_primera = fallar_primera
        self.recado = recado
        self.preguntas = []
        self.cancelados = 0

    async def chat_completion(self, mensajes, content_streaming_callback=None, **kw):
        self.preguntas.append(mensajes)
        dijo = str(mensajes[-1]["content"]).split("): ", 1)[-1].split(chr(10))[0]
        if self.fallar_primera and len(self.preguntas) == 1:
            await asyncio.sleep(0.05)
            return {"success": False, "error": "caido"}
        texto = f"Respuesta a {dijo}. Vale."
        if self.recado:
            texto += f" [RECADO: {self.recado} {dijo}]"
        try:
            await asyncio.sleep(self.arranque)
            for i in range(0, len(texto), 6):
                if content_streaming_callback:
                    await content_streaming_callback(texto[i:i + 6])
                await asyncio.sleep(self.entre)
            return {"success": True, "data": texto}
        except asyncio.CancelledError:
            self.cancelados += 1
            raise


async def _hablar_con(cabeza, dijo, borrador=None):
    t = time.perf_counter()
    primero = None
    salida = []
    async for pcm in cabeza.responder(dijo, borrador):
        if primero is None:
            primero = time.perf_counter() - t
        salida.append(pcm.decode("utf-8", "replace"))
    return primero, "".join(salida)


async def caso_la_respuesta_adelantada():
    """Piensa la respuesta antes de que le toque hablar; la suelta solo si sigue siendo válida.

    No puede sonar ni apuntarse una respuesta a algo que no se dijo así.
    """
    print("\n[13] LA RESPUESTA ADELANTADA")
    plazos(sin_palabra=2.0, escribiendo=10.0, relleno=5.0)

    # Respuesta adelantada 0,5 s con un modelo que tarda 0,6 s: debe sonar casi al confirmar.
    modelo = ModeloQueContesta(arranque=0.5)
    c = _cabeza(modelo)
    b = c.adelantar("hola que tal")
    await asyncio.sleep(0.5)
    primero, dicho = await _hablar_con(c, "Hola, ¿qué tal?", b)
    comprobar("confirmada a los 0,5 s de un modelo de 0,5: la voz sale enseguida, con UNA petición",
              primero is not None and primero <= 0.25 and len(modelo.preguntas) == 1,
              f"primera voz a {primero * 1000 if primero else -1:.0f} ms, {len(modelo.preguntas)} petición(es)")
    comprobar("y el turno apuntado es el de la frase confirmada",
              c.turnos[-2]["content"].endswith("Hola, ¿qué tal?") and "Respuesta a hola que tal"
              in c.turnos[-1]["content"], c.turnos[-2]["content"][-30:])

    # Si cambia el texto, la respuesta adelantada se descarta y se contesta a lo dicho.
    modelo = ModeloQueContesta(arranque=0.3)
    c = _cabeza(modelo)
    b = c.adelantar("quiero saber el precio")
    await asyncio.sleep(0.1)
    _, dicho = await _hablar_con(c, "quiero saber el precio del plan anual", b)
    comprobar("si la frase siguió, lo adelantado se tira (y se cancela el modelo)",
              modelo.cancelados == 1 and "plan anual" in dicho and "precio." not in dicho,
              f"{modelo.cancelados} cancelada(s); dijo {dicho[:40]!r}")
    comprobar("y en la conversación solo queda el par de verdad",
              len(c.turnos) == 2 and "plan anual" in c.turnos[0]["content"],
              f"{[t['content'][-24:] for t in c.turnos]}")

    # Un recado de algo que no sonó no llega; el de lo que sonó, llega una sola vez.
    modelo = ModeloQueContesta(arranque=0.01, recado="PARA SHARITH")
    c = _cabeza(modelo)
    b = c.adelantar("dile que me llame")
    await asyncio.sleep(0.3)
    b.descartar("prueba")
    await asyncio.sleep(0.05)
    comprobar("un adelantado tirado no le manda recado a nadie", not c.recados,
              f"{len(c.recados)} recado(s)")
    b = c.adelantar("dile que me llame")
    await asyncio.sleep(0.3)
    comprobar("y uno terminado tampoco, hasta que se confirma", not c.recados,
              f"{len(c.recados)} recado(s)")
    await _hablar_con(c, "dile que me llame", b)
    comprobar("confirmado: el recado llega, UNA vez", len(c.recados) == 1,
              f"{len(c.recados)} recado(s)")

    # Un susurro del administrador a mitad descarta la respuesta adelantada; la pregunta
    # nueva lo lleva.
    modelo = ModeloQueContesta(arranque=0.2)
    c = _cabeza(modelo)
    b = c.adelantar("hay descuento")
    await asyncio.sleep(0.05)
    c.turnos.append({"role": "user", "content": "Sharith (ADMIN): dile que sí"})
    await _hablar_con(c, "hay descuento", b)
    ultima = modelo.preguntas[-1]
    comprobar("un susurro a mitad invalida lo adelantado; la nueva pregunta lo lleva",
              len(modelo.preguntas) == 2 and any("dile que sí" in str(m.get("content")) for m in ultima),
              f"{len(modelo.preguntas)} pregunta(s)")

    # Si la respuesta adelantada falla, al confirmar se vuelve a preguntar al modelo.
    modelo = ModeloQueContesta(arranque=0.01, fallar_primera=True)
    c = _cabeza(modelo)
    b = c.adelantar("sigues ahi")
    await asyncio.sleep(0.2)
    _, dicho = await _hablar_con(c, "¿Sigues ahí?", b)
    comprobar("si lo adelantado falló, se pregunta de nuevo al confirmar",
              len(modelo.preguntas) == 2 and "Respuesta a" in dicho,
              f"{len(modelo.preguntas)} pregunta(s), dijo {dicho[:30]!r}")

    # Se arma un prompt por llamada; el mensaje indica cuándo se habló encima.
    from core import prompt_manager
    armados = []
    original = prompt_manager.PromptManager.get_whatsapp_contact_prompt

    def contar(nombre, local_time_str="", **k):
        armados.append(local_time_str)
        return {"content": f"prompt {local_time_str}"}

    prompt_manager.PromptManager.get_whatsapp_contact_prompt = staticmethod(contar)
    try:
        c = llamadas.CabezaDeLlamada("", "quien llama")
        uno = c.mensajes_para_el_modelo("hola")[0]["content"]
        dos = c.mensajes_para_el_modelo("otra cosa")[0]["content"]
        comprobar("dos turnos de la misma llamada: el mismo prompt, armado una vez",
                  uno == dos and len(armados) == 1 and armados[0].count(":") == 1,
                  f"{len(armados)} armado(s), hora {armados[0]!r}")
        c.cargar_historial()
        c.mensajes_para_el_modelo("y ahora")
        comprobar("una llamada nueva lo vuelve a armar", len(armados) == 2, f"{len(armados)}")
        m = c.mensajes_para_el_modelo("espera", encima=True)[-1]["content"]
        comprobar("el modelo sabe que se lo dijeron mientras hablaba",
                  "mientras tú hablabas" in m and llamadas.RECORDATORIO_TEXTO in m, m[:70])
        llamadas.RECORDATORIO = False
        m = c.mensajes_para_el_modelo("espera")[-1]["content"]
        llamadas.RECORDATORIO = True
        comprobar("y el recordatorio se puede quitar", llamadas.RECORDATORIO_TEXTO not in m, m[-30:])
    finally:
        prompt_manager.PromptManager.get_whatsapp_contact_prompt = original


async def caso_adelantar_desde_el_oido():
    """Cuándo pide la Atendedora la respuesta adelantada, y que no deja nada suelto."""
    print("\n[13b] CUANDO SE ADELANTA")
    import base64
    from modulos.whatsapp import llamadas_nucleo as ln

    class _Portero:
        frase_cerrada = False
        ultima_palabra = 0.0
        dice = ""
        _visto = ""

        def texto(self):
            return self.dice

        def oir(self, pcm):
            nuevo = self.dice != self._visto
            self._visto = self.dice
            return nuevo

        def reiniciar(self):
            self.dice = self._visto = ""

        def abrir(self):
            return True

        def cerrar(self):
            pass

    def montar(arranque=0.3, entre=0.01, recado=""):
        modelo = ModeloQueContesta(arranque=arranque, entre=entre, recado=recado)
        c = _cabeza(modelo)
        at = ln.Atendedora()
        at.cerebro = c
        at.portero = _Portero()
        at.turno = ln.Turno(portero=at.portero)
        at.en_llamada = at.contesto = True

        async def nada(m):
            pass

        at.enviar_al_motor = nada
        return at, modelo

    silencio = base64.b64encode(bytes(3840)).decode()

    async def paquete(at):
        await at.atender_mensaje({"t": "oigo", "pcm": silencio})
        await asyncio.sleep(0.12)

    montadas = []
    at, modelo = montar()
    montadas.append(at)
    at.portero.dice = "me confirmas la direccion"
    at.portero.ultima_palabra = time.monotonic()
    t = time.monotonic()
    while not modelo.preguntas and time.monotonic() - t < 1.0:
        await paquete(at)
    comprobar("con la frase quieta y quien llama callado, se adelanta enseguida",
              modelo.preguntas and time.monotonic() - t <= 0.3,
              f"a los {(time.monotonic() - t) * 1000:.0f} ms")

    at, modelo = montar()
    montadas.append(at)
    at.portero.dice = "necesito que le digas que"
    at.portero.ultima_palabra = time.monotonic()
    t = time.monotonic()
    while not modelo.preguntas and time.monotonic() - t < 1.5:
        await paquete(at)
    comprobar("una frase colgada espera antes de adelantarse",
              modelo.preguntas and time.monotonic() - t >= ln.MS_ADELANTO_COLGADA / 1000,
              f"a los {(time.monotonic() - t) * 1000:.0f} ms")

    at, modelo = montar()
    montadas.append(at)
    for texto in ("quiero", "quiero saber", "quiero saber el", "quiero saber el precio"):
        at.portero.dice = texto
        at.portero.ultima_palabra = time.monotonic()
        await paquete(at)
        await paquete(at)
    comprobar("una frase que cambia 4 veces no pide más de 3",
              len(modelo.preguntas) <= ln.BORRADORES_POR_TURNO,
              f"{len(modelo.preguntas)} petición(es)")

    for una in montadas:
        await una.atender_mensaje({"t": "fin", "motivo": "prueba"})

    def _vivas():
        return [x for x in asyncio.all_tasks()
                if not x.done() and x is not asyncio.current_task()]

    await _hasta(lambda: not _vivas(), 2.0)
    vivas = _vivas()
    comprobar("al colgar no queda nada pensando ni sonando",
              not vivas, f"{[getattr(x.get_coro(), '__qualname__', '?') for x in vivas]}")

    # Cada respuesta corre como tarea; el `fin` la cancela y el modelo debe recibir la cancelación
    # para cortar el gasto.
    plazos(sin_palabra=30.0, escribiendo=40.0, relleno=30.0)
    at, modelo = montar(arranque=8.0)
    salidas = []

    async def anotar(m):
        salidas.append(m.get("t"))

    at.enviar_al_motor = anotar
    at._contestar_ya("y el pedido del jueves?", None, 0.0)
    # Espera a que el modelo esté pensando: antes no hay gasto que cortar y la cuenta
    # de canceladas no diría nada.
    await _hasta(lambda: bool(modelo.preguntas), 3.0)
    en_vuelo = list(at._respondiendo)
    await at.atender_mensaje({"t": "fin", "motivo": "colgaron"})
    muertas = await _hasta(lambda: all(t.done() for t in en_vuelo), 2.0)
    # La cancelación baja por escalones, así que el modelo la recibe unos ticks después de que la
    # tarea esté `done`: se sondea, no se duerme.
    corto = await _hasta(lambda: modelo.cancelados == 1, 2.0)
    comprobar("el `fin` corta la respuesta que estaba en vuelo",
              len(en_vuelo) == 1 and muertas and corto,
              f"{len(en_vuelo)} en vuelo · terminada(s)={muertas} · "
              f"{modelo.cancelados} cancelada(s) al modelo")
    comprobar("y con la llamada cerrada no sale ni un `decir`",
              "decir" not in salidas, f"ordenes: {salidas or 'ninguna'}")

    # `_respondiendo` guarda varias respuestas en vuelo: con una sola ranura, el `fin` cancelaría
    # solo la última y la primera seguiría gastando modelo.
    at, modelo = montar(arranque=8.0)
    salidas = []
    at.enviar_al_motor = anotar
    at._contestar_ya("me cuentas lo del pedido?", None, 0.0)
    await _hasta(lambda: len(modelo.preguntas) == 1, 3.0)
    await at._callarse_y_escuchar()
    at._contestar_ya("espera, otra cosa", None, 0.0)
    await _hasta(lambda: len(modelo.preguntas) == 2, 3.0)
    dos = list(at._respondiendo)
    await at.atender_mensaje({"t": "fin", "motivo": "colgaron"})
    muertas = await _hasta(lambda: all(t.done() for t in dos), 2.0)
    corto = await _hasta(lambda: modelo.cancelados == 2, 2.0)
    comprobar("hablaron encima y luego colgaron: el `fin` corta las DOS",
              len(dos) == 2 and muertas and corto,
              f"{len(dos)} en vuelo · terminadas={muertas} · "
              f"{modelo.cancelados} cancelada(s) al modelo")
    apuntes = len(at.cerebro.turnos)
    comprobar("y con la llamada cerrada ya no aparece ningun apunte nuevo",
              not await _hasta(lambda: len(at.cerebro.turnos) > apuntes, 0.6),
              f"{len(at.cerebro.turnos) - apuntes} apunte(s) tras colgar")

    # Cancelar calla la voz, no la memoria: turnos y constancia se apuntan antes del bucle de audio
    # y un CancelledError no se los lleva.
    at, modelo = montar(arranque=0.05, entre=0.35)
    salidas = []
    at.enviar_al_motor = anotar
    c = at.cerebro
    at._contestar_ya("me confirmas lo del jueves?", None, 0.0)
    # Espera a que algo se oiga de verdad: enviarlo a la boca no basta, el motor añade retardo. Se
    # apunta lo que sonó (ver `_lo_que_se_oyo`).
    await _hasta(lambda: bool(getattr(at, "_sonando", None))
                 and bool(at._lo_que_se_oyo(time.monotonic())), 5.0)
    en_vuelo = list(at._respondiendo)
    await at.atender_mensaje({"t": "fin", "motivo": "colgaron"})
    await _hasta(lambda: all(t.done() for t in en_vuelo), 3.0)
    suyos = [t for t in c.turnos if t["role"] == "user"]
    dichos = [t for t in c.turnos if t["role"] == "assistant"]
    comprobar("colgar a media respuesta no borra la pregunta ni lo que se oyo",
              len(suyos) == 1 and len(dichos) == 1
              and dichos[0]["content"].endswith("\u2026")
              and len(c.constancia) == 1,
              f"turnos={[t['content'][:38] for t in c.turnos]} · "
              f"constancia={len(c.constancia)}")

    # `Borrador` guarda los recados hasta que `responder` los confirma. El `fin` no debe
    # descartar el borrador, o los recados pedidos se pierden.
    at, modelo = montar(arranque=0.02, recado="que le devuelvan la llamada a")
    at.enviar_al_motor = anotar
    c = at.cerebro
    b = c.adelantar("dile a Sharith que me llame")
    await _hasta(lambda: b.hecho, 5.0)
    at._borrador = b
    await at.atender_mensaje({"t": "fin", "motivo": "colgaron"})
    comprobar("y el recado ya pensado llega al dueno aunque cuelguen",
              len(c.recados) == 1, f"{len(c.recados)} recado(s)")

    # `_saludar_si_toca` pone `en_llamada = True` antes de hablar, así que salta la guarda de
    # `decir_pcm`; el `fin` no para su espera de voz.
    espera_camino, ln.SEGUNDOS_ESPERANDO_CAMINO = ln.SEGUNDOS_ESPERANDO_CAMINO, 0.3
    respiro, ln._respiro_antes_de_saludar = ln._respiro_antes_de_saludar, (lambda: 0.0)
    try:
        at, modelo = montar()
        salidas = []
        at.enviar_al_motor = anotar
        at.cerebro.voz._precocinado[at.cerebro.saludo] = bytes(2 * 16000)
        at.contesto = at.linea = True
        at.medio = False              # sin camino: se arma la espera del saludo
        saludo = asyncio.create_task(at._saludar_si_toca())
        await at.atender_mensaje({"t": "fin", "motivo": "colgaron"})
        # Espera a que el saludo termine, en vez de dormir un tiempo fijo: su espera del
        # camino de voz depende del reloj de la máquina.
        acabo = await _hasta(saludo.done, 3.0)
        comprobar("y el saludo tampoco se da a una llamada que ya acabo",
                  acabo and "decir" not in salidas and not at.en_llamada,
                  f"ordenes: {salidas or 'ninguna'} · en_llamada={at.en_llamada}"
                  f" · el saludo acabo={acabo}")

        # `_saludar_si_toca` salta la guarda de `decir_pcm`: solo lo detienen las dos condiciones
        # que mira al empezar.
        at, modelo = montar()
        salidas = []
        at.enviar_al_motor = anotar
        at.cerebro.voz._precocinado[at.cerebro.saludo] = bytes(2 * 16000)
        at.contesto = at.linea = at.medio = True
        saludo = asyncio.create_task(at._saludar_si_toca())
        await at.atender_mensaje({"t": "fin", "motivo": "colgaron"})
        # Espera a que no quede ninguna tarea viva: la del saludo puede rearmar otra espera.
        acabo = await _hasta(lambda: saludo.done() and not _vivas(), 3.0)
        comprobar("y el saludo nacido justo antes del `fin` tampoco se da",
                  acabo and "decir" not in salidas and not at.en_llamada,
                  f"ordenes: {salidas or 'ninguna'} · en_llamada={at.en_llamada}"
                  f" · sin nada vivo={acabo}")
    finally:
        ln.SEGUNDOS_ESPERANDO_CAMINO = espera_camino
        ln._respiro_antes_de_saludar = respiro


# Boca del motor, silencios y cierre del turno.

async def caso_la_boca_y_el_turno():
    """El reloj de la boca, las pausas y el cierre de un turno."""
    print("\n[14] LA BOCA, LAS PAUSAS Y EL CIERRE")
    from modulos.whatsapp import llamadas_nucleo as ln

    at = ln.Atendedora()
    enviados = []

    async def buzon(m):
        enviados.append(m)

    at.enviar_al_motor = buzon
    # Con la llamada cerrada, `decir_pcm` no manda nada: aquí se mide con la llamada en curso.
    at.en_llamada = True
    un_segundo = bytes(2 * 16000)
    cortada = at._empezar_a_hablar()
    t = time.monotonic()
    await at.decir_pcm(un_segundo, "Hola.")
    await asyncio.sleep(0.2)
    await at.decir_pcm(un_segundo, "Qué tal.")
    comprobar("dos trozos seguidos: el segundo suena detrás del primero",
              abs(at._boca_hasta - (t + ln.SEGUNDOS_HASTA_LA_BOCA + 2.0)) < 0.05,
              f"acaba a los {at._boca_hasta - t:.2f} s")
    await asyncio.sleep(2.4)
    t = time.monotonic()
    await at.decir_pcm(un_segundo, "Otra.")
    comprobar("tras un hueco, el siguiente empieza ahora (no al final del anterior)",
              abs(at._boca_hasta - (t + ln.SEGUNDOS_HASTA_LA_BOCA + 1.0)) < 0.05,
              f"acaba a los {at._boca_hasta - t:.2f} s")
    espera = asyncio.create_task(at._esperar_a_que_calle(cortada))
    await asyncio.sleep(0.1)
    cortada.set()
    await asyncio.sleep(0.01)
    comprobar("cortarla acaba la espera en el acto", espera.done(), "hecho")

    # Tras un punto hay respiro si la boca sigue sonando; si ya calló, no hay pausa.
    comprobar("la pausa tras un punto y tras una coma",
              ln._pausa_tras("Vale.") == ln.MS_PAUSA_FRASE / 1000
              and ln._pausa_tras("Mira,") == ln.MS_PAUSA_COMA / 1000
              and ln._pausa_tras("pues") == 0.0, "180 / 60 / 0 ms")

    class _Respuesta:
        def __init__(self, trozos, esperas):
            self.trozos, self.esperas = trozos, esperas
            self.en_curso = self
            self.texto_del_ultimo = ""
            self.ultimo_dicho = "".join(trozos)
            self.demora_pensar = 0.0
            self.adelanto = 0.0
            self.oido = llamadas._ComoSeOye()
            self.hasta_que_suene = None

        async def responder(self, texto):
            for trozo, espera in zip(self.trozos, self.esperas):
                await asyncio.sleep(espera)
                self.texto_del_ultimo = trozo
                yield trozo.encode("utf-8") * 800

        def pcm_de(self, frase):
            return b""

    for espera, esperado in ((0.0, True), (0.6, False)):
        at = ln.Atendedora()
        enviados = []
        at.enviar_al_motor = buzon
        at.en_llamada = True  # Con la línea cerrada no sale ningún trozo.
        at.cerebro = _Respuesta(["Sí, claro.", "Te lo mando."], [0.0, espera])
        at._lo_que_dijeron_encima = lambda *a, **k: None
        await at.contestar_a_lo_oido("me lo mandas")
        import base64
        segundo = base64.b64decode(enviados[1]["pcm"])
        ceros = len(segundo) - len(segundo.lstrip(b"\x00"))
        con = ceros >= 2 * int(16000 * ln.MS_PAUSA_FRASE / 1000)
        comprobar(("con la boca sonando, el trozo tras un punto lleva su respiro" if esperado
                   else "con la boca ya callada, no se añade nada"),
                  con == esperado, f"{ceros // 32} ms de silencio delante")

    # El turno se cuenta con el reloj de las palabras.
    class _Portero:
        frase_cerrada = False
        ultima_palabra = 0.0
        dice = ""
        nuevo = False

        def texto(self):
            return self.dice

        def oir(self, pcm):
            n, self.nuevo = self.nuevo, False
            return n

        def reiniciar(self):
            pass

    import array
    import random
    rr = random.Random(1)

    def tanda(nivel):
        return array.array("h", [max(-32768, min(32767, int(rr.gauss(0, nivel))))
                                 for _ in range(1920)]).tobytes()

    def cierra_a(pasos, voz=None, nivel=20, final_igual=None, voz_tras=None):
        """Mete paquetes de 120 ms con reloj simulado e indica el ms en que cierra el turno."""
        import types
        p = _Portero()
        t = ln.Turno(portero=p)
        base = time.monotonic()
        reloj = {"t": base}
        guardado = ln.time
        ln.time = types.SimpleNamespace(monotonic=lambda: reloj["t"], time=time.time,
                                        perf_counter=time.perf_counter)
        try:
            p.dice, p.nuevo, p.ultima_palabra = "estoy revisando el pedido", True, base - 0.1
            t.oir(tanda(3000))
            for k in range(1, pasos):
                reloj["t"] = base + k * 0.12
                if final_igual is not None and k == final_igual:
                    p.dice, p.nuevo, p.ultima_palabra = "Estoy revisando el pedido", True, reloj["t"]
                v = voz
                if voz_tras is not None:
                    v = k <= voz_tras
                if t.oir(tanda(nivel), v):
                    return round((reloj["t"] - (base - 0.1)) * 1000)
            return None
        finally:
            ln.time = guardado

    comprobar("el reloj cuenta desde que llegó la palabra, no desde el paquete",
              cierra_a(20) is not None and cierra_a(20) <= ln.MS_SILENCIO_COMO_MUCHO + 130,
              f"cierra a {cierra_a(20)} ms (ventana {ln.MS_SILENCIO_COMO_MUCHO})")
    comprobar("un `final` que solo cambia mayúsculas no vuelve a empezar la ventana",
              cierra_a(20, final_igual=3) == cierra_a(20),
              f"{cierra_a(20, final_igual=3)} frente a {cierra_a(20)} ms")
    comprobar("con voz que no para, cierra en el techo y no a los 15 s",
              cierra_a(60, voz=True) is not None
              and ln.MS_TECHO_CON_VOZ <= cierra_a(60, voz=True) <= ln.MS_TECHO_CON_VOZ + 130,
              f"cierra a {cierra_a(60, voz=True)} ms")
    comprobar("con mucho nivel pero sin voz (su eco), cierra en su ventana",
              cierra_a(20, voz=False, nivel=9000) == cierra_a(20),
              f"{cierra_a(20, voz=False, nivel=9000)} ms")
    comprobar("voz después de la última palabra (sin transcribir): espera a su texto",
              (cierra_a(30, voz_tras=5) or 0) > cierra_a(20),
              f"{cierra_a(30, voz_tras=5)} frente a {cierra_a(20)} ms")


def caso_el_sobre_no_se_recita():
    """Lo que se apunta en `ultimo_dicho` no es el sobre del modelo.

    `_texto_de` debe quitar la valla también con el sobre en una sola línea. Se prueban las dos
    vallas, la de una línea y la de varias.
    """
    print("\n[9] LO QUE SE APUNTA NO PUEDE SER EL SOBRE DEL MODELO")
    from modulos.whatsapp.llamadas import _texto_de

    casos = [
        ("la valla TODA EN UNA LINEA (la del log)",
         '```json { "response": "Venga, pues nos vemos.", "urgente": false,'
         ' "para_el_usuario": "" } ```', "Venga, pues nos vemos."),
        ("la valla en varias lineas sigue funcionando",
         '```json\n{"response": "Hola, dime.", "urgente": false}\n```',
         "Hola, dime."),
        ("un sobre sin valla", '{"response": "Sin valla.", "urgente": false}',
         "Sin valla."),
        ("texto pelado se dice tal cual", "Esto no es un sobre.",
         "Esto no es un sobre."),
        ("y un sobre ROTO se abre a mano, no se recita",
         '{"response": "Roto pero legible", "urgente":', "Roto pero legible"),
    ]
    for nombre, crudo, esperado in casos:
        sale = _texto_de({"success": True, "data": crudo})
        comprobar(nombre, sale == esperado, repr(sale))

    # Comprueba que un sobre ilegible da vacío, sin llaves ni comillas.
    feo = _texto_de({"success": True, "data": '{"algo": "raro", "response":'})
    comprobar("un sobre ilegible da vacio (suena la muletilla), no llaves",
              "{" not in feo and '"' not in feo, repr(feo))


class ModeloQueSeDespide:
    """Contesta y, si le dicen adios, se despide con `[COLGAR]`."""

    def __init__(self):
        self.preguntas = []

    async def chat_completion(self, mensajes, content_streaming_callback=None, **kw):
        dijo = str(mensajes[-1]["content"]).split("): ", 1)[-1].split(chr(10))[0]
        self.preguntas.append(dijo)
        if "gracias" in dijo.lower():
            texto = "De nada, que tengas buen dia. [COLGAR]"
        else:
            texto = f"Claro, {dijo}. Te cuento."
        for i in range(0, len(texto), 8):
            if content_streaming_callback:
                await content_streaming_callback(texto[i:i + 8])
            await asyncio.sleep(0.01)
        return {"success": True, "data": texto}


async def caso_no_colgar_a_media_frase():
    """Colgar es lo último que se hace, y solo si nadie está hablando.

    El temporizador se programa con la despedida y se cancela si alguien habla después.
    """
    print("\n[15] NO SE CUELGA A MEDIA FRASE")
    plazos(sin_palabra=2.0, escribiendo=10.0, relleno=5.0)
    antes = (llamadas.SEGUNDOS_ANTES_DE_COLGAR,
             llamadas.SEGUNDOS_ENTRE_MIRADAS_AL_COLGAR,
             llamadas.VECES_QUE_ESPERA_EL_COLGAR)
    llamadas.SEGUNDOS_ANTES_DE_COLGAR = 0.10
    llamadas.SEGUNDOS_ENTRE_MIRADAS_AL_COLGAR = 0.05
    llamadas.VECES_QUE_ESPERA_EL_COLGAR = 3
    try:
        # a) La despedida programa el colgar.
        colgados = []
        c = _cabeza(ModeloQueSeDespide())
        c.colgar_ahora = lambda: colgados.append(1)
        await _hablar_con(c, "eso era todo, gracias")
        comprobar("la despedida deja el colgar programado",
                  c._cuelgue is not None and not colgados)

        # b) Otra respuesta lo cancela: le hablaron encima de la despedida.
        await _hablar_con(c, "espera una cosa mas")
        comprobar("otra respuesta cancela el colgar",
                  c._cuelgue is None, f"cuelgue={c._cuelgue!r}")
        await asyncio.sleep(0.3)
        comprobar("y ya no se cuelga nunca", not colgados, f"{len(colgados)} cuelgue(s)")

        # c) Con alguien a media frase, el colgar espera.
        colgados = []
        hablando = [True]
        c = _cabeza(ModeloQueSeDespide())
        c.colgar_ahora = lambda: colgados.append(1)
        c.aun_hay_palabras = lambda: hablando[0]
        await _hablar_con(c, "eso era todo, gracias")
        await asyncio.sleep(0.18)
        comprobar("con palabras sin contestar, el colgar espera",
                  not colgados and c._esperas_del_colgar >= 2,
                  f"esperas={c._esperas_del_colgar} cuelgues={len(colgados)}")
        hablando[0] = False
        await asyncio.sleep(0.15)
        comprobar("y cuelga en cuanto se calla", len(colgados) == 1,
                  f"{len(colgados)} cuelgue(s)")

        # La espera tiene tope: lo transcrito puede quedarse sin convertirse en turno (su propio
        # eco), y la llamada tiene que poder acabarse.
        colgados = []
        c = _cabeza(ModeloQueSeDespide())
        c.colgar_ahora = lambda: colgados.append(1)
        c.aun_hay_palabras = lambda: True
        await _hablar_con(c, "eso era todo, gracias")
        await asyncio.sleep(0.5)
        comprobar("la espera tiene tope y al final se cuelga igual",
                  len(colgados) == 1 and c._esperas_del_colgar == 3,
                  f"esperas={c._esperas_del_colgar} cuelgues={len(colgados)}")

        # El `fin` desarma el temporizador. Si saltara después, `colgar` cortaría la llamada activa
        # sin mirar de dónde vino la orden (`laDeAhora()`).
        from modulos.whatsapp import llamadas_nucleo as ln

        async def al_vacio(m):
            pass

        # Plazo holgado: con 0,1 s, el temporizador podía saltar mientras se leía `_cuelgue`.
        # Se comprueba que `fin` lo desarma, no su velocidad.
        llamadas.SEGUNDOS_ANTES_DE_COLGAR = 0.60
        colgados = []
        c = _cabeza(ModeloQueSeDespide())
        c.colgar_ahora = lambda: colgados.append(1)
        at = ln.Atendedora()
        at.cerebro = c
        at.en_llamada = True
        at.enviar_al_motor = al_vacio
        await at.contestar_a_lo_oido("eso era todo, gracias")
        armado = c._cuelgue is not None
        await at.atender_mensaje({"t": "fin", "motivo": "colgaron"})
        sigue_armado = c._cuelgue is not None
        # Comprueba más allá del plazo que el corte no salta después.
        salto = await _hasta(lambda: bool(colgados),
                             llamadas.SEGUNDOS_ANTES_DE_COLGAR + 0.4)
        comprobar("cuelgan al oir la despedida: el `fin` se lleva el corte",
                  armado and not sigue_armado and not salto,
                  f"armado={armado} tras el fin={sigue_armado} "
                  f"cuelgues={len(colgados)}")

        # Si `[COLGAR]` llega después del `fin`, no hay temporizador que cancelar:
        # `olvidar_el_corte` borra también `colgar_ahora`.
        await at.contestar_a_lo_oido("vale, gracias")
        salto = await _hasta(lambda: c._cuelgue is not None or bool(colgados),
                             llamadas.SEGUNDOS_ANTES_DE_COLGAR + 0.4)
        comprobar("y con la llamada cerrada ya no se programa otro",
                  not salto,
                  f"cuelgue={c._cuelgue!r} cuelgues={len(colgados)}")
    finally:
        (llamadas.SEGUNDOS_ANTES_DE_COLGAR,
         llamadas.SEGUNDOS_ENTRE_MIRADAS_AL_COLGAR,
         llamadas.VECES_QUE_ESPERA_EL_COLGAR) = antes


def caso_su_eco_delante():
    """Un turno mitad eco y mitad persona no se contesta entero: Atlas no debe citarse ni atribuirse
    lo dicho por la otra parte.

    Un asentimiento que responde a su pregunta no se descarta por el filtro.
    """
    print("\n[16] SU ECO DELANTE, Y EL QUE SI CONTESTA")
    from modulos.whatsapp import llamadas_nucleo as ln

    SUYA = ("Claro, te cuento. El pedido sale el jueves por la tarde desde la "
            "bodega, y lo lleva el en persona.")
    ECO = ("claro te cuento el pedido sale el jueves por la tarde desde la "
           "bodega y lo lleva el en persona")

    comprobar("su respuesta entera con la confirmacion detras: queda la confirmacion",
              ln._sin_su_eco(ECO + " el jueves por la tarde entonces", SUYA)
              == "el jueves por la tarde entonces",
              repr(ln._sin_su_eco(ECO + " el jueves por la tarde entonces", SUYA)))
    comprobar("su respuesta entera y nada mas: no queda nada que contestar",
              ln._sin_su_eco(ECO, SUYA) == "")
    comprobar("una frase que no es suya no se toca",
              ln._sin_su_eco("oye y el precio cuanto seria", SUYA)
              == "oye y el precio cuanto seria")
    comprobar("repetir cuatro palabras suyas para confirmar SI se contesta",
              ln._sin_su_eco("el jueves por la tarde entonces", SUYA)
              == "el jueves por la tarde entonces")
    TORCIDA = ("Mira, lo que me dijo charit fue que el pedido sale el jueves "
               "por la tarde y eso es todo")
    comprobar("y el reconocedor puede torcerlas: 'charit' sigue siendo 'Sharith'",
              ln._sin_su_eco(TORCIDA + " vale entonces lo espero",
                             "Mira, lo que me dijo Sharith fue que el pedido sale el "
                             "jueves por la tarde y eso es todo.")
              == "vale entonces lo espero",
              repr(ln._sin_su_eco(TORCIDA + " vale entonces lo espero",
                                  "Mira, lo que me dijo Sharith fue que el pedido sale "
                                  "el jueves por la tarde y eso es todo.")))

    # Un «sí, claro» que contesta a su pregunta.
    at = ln.Atendedora()
    t0 = 1000.0
    at._sonando = [
        (t0, 3.0, "Llega el jueves. \u00bfTe lo confirmo por aqui cuando salga?", 0.0),
        (t0 + 3.0, 6.0, "Porque si no vas a estar te lo puedo dejar para el viernes.", 0.0),
    ]
    dicho = " ".join(t for _, _, t, _ in at._sonando)
    # Lo dicen lejos del final del turno.
    cuando, fin = t0 + 4.0, t0 + 9.0
    comprobar('un "si claro" tras una pregunta suya SE contesta',
              not at._es_asentimiento_de_fondo("si claro", cuando, fin, dicho))
    comprobar('un "aja" en el mismo sitio NO se contesta',
              at._es_asentimiento_de_fondo("aja", cuando, fin, dicho))

    at._sonando = [(t0, 9.0, "Te cuento. El pedido sale el jueves por la tarde.", 0.0)]
    sin_pregunta = at._sonando[0][2]
    comprobar('sin pregunta suya, un "si claro" sigue siendo acompanar',
              at._es_asentimiento_de_fondo("si claro", cuando, fin, sin_pregunta))
    comprobar('y encima del saludo, un "alo" se sigue ignorando',
              at._es_asentimiento_de_fondo(
                  "alo", cuando, fin, "Hola, soy Atlas. \u00bfEn que te puedo ayudar?",
                  saludo=True))


class ModeloDelGuion:
    """Contesta según lo último que le llega: `guion` es [(si contiene, dice)] y `si_no` lo que dice
    si nada casa. Apunta cada pregunta.
    """

    def __init__(self, guion, si_no):
        self.guion = guion
        self.si_no = si_no
        self.preguntas = []

    async def chat_completion(self, mensajes, content_streaming_callback=None, **kw):
        ultimo = str(mensajes[-1]["content"])
        self.preguntas.append(ultimo)
        texto = next((d for clave, d in self.guion if clave in ultimo), self.si_no)
        for i in range(0, len(texto), 8):
            if content_streaming_callback:
                await content_streaming_callback(texto[i:i + 8])
            await asyncio.sleep(0.01)
        return {"success": True, "data": texto}


async def caso_el_colgar_se_gana():
    """Un [COLGAR] sin despedida, o sin el recado, no corta en seco.

    Solo corta si se despidió en ese turno o el otro. Si no, el modelo tiene un turno más, con un
    aviso que el otro no oye.
    """
    print("\n[17] EL [COLGAR] SE GANA")
    plazos(sin_palabra=2.0, escribiendo=10.0, relleno=5.0)
    antes = llamadas.SEGUNDOS_ANTES_DE_COLGAR
    llamadas.SEGUNDOS_ANTES_DE_COLGAR = 30.0  # Para ver el corte armado sin que llegue a saltar.
    aviso = "(Aviso para ti"
    ENCARGO = "saludarlo un momento de parte de Sharith"
    try:
        # a) Sin despedida no cuelga; tras pedir un turno y su despedida, sí.
        modelo = ModeloDelGuion([(aviso, "Bueno, te dejo. Chao. [COLGAR]")],
                                "Bien, aquí ando. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        _, salio = await _hablar_con(c, "estás")
        pidio = [p for p in modelo.preguntas if p.startswith(aviso)]
        comprobar("(a) [COLGAR] sin despedida: se le pide un turno más, y suena lo que él dice",
                  len(modelo.preguntas) == 2 and len(pidio) == 1
                  and "aquí ando." in salio and "Chao." in salio
                  and "[COLGAR]" not in salio and "Aviso" not in salio,
                  f"preguntas={len(modelo.preguntas)} salió={salio!r}")
        comprobar("(a) y se cuelga tras SU despedida, no antes",
                  c._cuelgue is not None and len(pidio) == 1, f"cuelgue={c._cuelgue!r}")
        c._no_colgar()
        dijo_el_otro = [d for d, _ in c.constancia if d]
        comprobar("(a) el aviso no va al historial como algo que dijo el otro, ni como voz",
                  dijo_el_otro == ["estás"]
                  and any(t["role"] == "user" and t["content"].startswith(aviso) for t in c.turnos)
                  and not any("(por teléfono)" in t["content"] and aviso in t["content"]
                              for t in c.turnos),
                  f"constancia={c.constancia} turnos={[t['content'][:40] for t in c.turnos]}")
        # Lo dicho es la cadena entera: con solo la segunda parte, el eco de «Bien, aquí ando» se
        # contesta y `responder` anula el colgar.
        from modulos.whatsapp.router import _lo_hablado_en_la_llamada
        dijiste, _ = _lo_hablado_en_la_llamada(c)
        comprobar("(a) lo último dicho son las dos partes, y el router no las repite",
                  "aquí ando" in c.ultimo_dicho and "Chao" in c.ultimo_dicho
                  and dijiste.count("aquí ando") == 1 and dijiste.count("Chao") == 1,
                  f"ultimo_dicho={c.ultimo_dicho!r} dijiste={dijiste!r}")

        # b) Con un recado sin dar: tampoco; se le pide que lo dé, y sin [COLGAR].
        modelo = ModeloDelGuion([(aviso, "Oye, te llamaba para saludarte de parte de él.")],
                                "Bien, aquí ando. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        c.encargo, c.pedida = ENCARGO, True
        _, salio = await _hablar_con(c, "Cómo estás")
        pidio = [p for p in modelo.preguntas if p.startswith(aviso)]
        comprobar("(b) [COLGAR] sin haber dado el recado: no cuelga y se le pide que lo dé",
                  c._cuelgue is None and len(pidio) == 1 and "recado" in pidio[0]
                  and "saludarte" in salio,
                  f"cuelgue={c._cuelgue!r} pidió={pidio} salió={salio!r}")
        c._no_colgar()

        # c) Si se despide el otro, se respeta: una pregunta, y se cuelga.
        modelo = ModeloDelGuion([], "Dale. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        c.encargo, c.pedida = ENCARGO, True
        await _hablar_con(c, "bueno, chao, me tengo que ir")
        comprobar("(c) si el otro se despide, se cuelga aunque el recado no se diera",
                  c._cuelgue is not None and len(modelo.preguntas) == 1,
                  f"cuelgue={c._cuelgue!r} preguntas={len(modelo.preguntas)}")
        c._no_colgar()

        # d) Despedida de verdad en su turno: una pregunta y se cuelga, como siempre.
        modelo = ModeloDelGuion([], "Listo, que estés bien. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        await _hablar_con(c, "eso era todo")
        comprobar("(d) con su despedida, una pregunta y se cuelga",
                  c._cuelgue is not None and len(modelo.preguntas) == 1,
                  f"cuelgue={c._cuelgue!r} preguntas={len(modelo.preguntas)}")
        c._no_colgar()

        # e) Si se le pidió despedirse y no dice palabra de despedida, eso es su despedida: cuelga
        # sin tercer turno.
        modelo = ModeloDelGuion([], "Bien. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        await _hablar_con(c, "vale")
        comprobar("(e) a la segunda, lo que dijo es su despedida: se cuelga, sin un tercer turno",
                  c._cuelgue is not None and len(modelo.preguntas) == 2,
                  f"cuelgue={c._cuelgue!r} preguntas={len(modelo.preguntas)}")
        c._no_colgar()

        # El recado se pide una vez por llamada: a la segunda no se frena, porque el juez compara
        # palabras en común. Sin despedida, se pide y se cuelga.
        modelo = ModeloDelGuion([], "Bien, aquí ando. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        c.encargo, c.pedida = ENCARGO, True
        await _hablar_con(c, "Cómo estás")
        avisos = [p for p in modelo.preguntas if p.startswith(aviso)]
        comprobar("(f) el recado se pide una vez; luego la despedida, y se cuelga",
                  c._cuelgue is not None and len(modelo.preguntas) == 3
                  and len(avisos) == 2 and "recado" in avisos[0]
                  and "recado" not in avisos[1],
                  f"cuelgue={c._cuelgue!r} preguntas={len(modelo.preguntas)}")
        c._no_colgar()

        # g) Recado con sus palabras: «dile que hoy no puedo ir» pasa a «no va a poder ir», sin
        # palabras comunes. Con el aviso respondido y su «chao», cuelga.
        PRIMERA = "dile que hoy no puedo ir"
        DADO = "Oye, Sharith me pidió avisarte que hoy no va a poder ir."
        modelo = ModeloDelGuion([(aviso, DADO + " Bueno, chao. [COLGAR]")],
                                "Bien, aquí ando. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        c.encargo, c.pedida = PRIMERA, True
        await _hablar_con(c, "Cómo estás")
        comprobar("(g) dado con sus palabras tras el aviso, y con su chao: se cuelga",
                  c._cuelgue is not None and len(modelo.preguntas) == 2,
                  f"cuelgue={c._cuelgue!r} preguntas={len(modelo.preguntas)}")
        c._no_colgar()

        # h) El recado no se repite: tras el aviso, el «chao» siguiente cuelga sin más avisos.
        modelo = ModeloDelGuion([(aviso, DADO), ("gracias", "Con gusto, chao. [COLGAR]")],
                                "Bueno, chao. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        c.encargo, c.pedida = PRIMERA, True
        _, uno = await _hablar_con(c, "Cómo estás")
        _, dos = await _hablar_con(c, "ah bueno, gracias")
        avisos = [p for p in modelo.preguntas if p.startswith(aviso)]
        comprobar("(h) el recado se pide una sola vez por llamada, no en cada despedida",
                  c._cuelgue is not None and len(avisos) == 1
                  and (uno + dos).count("poder ir") == 1,
                  f"cuelgue={c._cuelgue!r} avisos={len(avisos)} dijo={uno + dos!r}")
        c._no_colgar()

        # i) Su saludo no es irse: «Aló, buenas noches» es cómo se contesta en Colombia.
        # Un [COLGAR] fuera de lugar no debe colgar.
        modelo = ModeloDelGuion([(aviso, "Bueno, que estés bien. [COLGAR]")],
                                "Hola, te llamo de parte de Sharith para saludarte. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        c.encargo, c.pedida = ENCARGO, True
        await _hablar_con(c, "Aló, buenas noches, ¿con quién hablo?")
        comprobar("(i) su «Aló, buenas noches» no es una despedida: se le pide despedirse",
                  len(modelo.preguntas) == 2 and c._cuelgue is not None,
                  f"cuelgue={c._cuelgue!r} preguntas={len(modelo.preguntas)}")
        c._no_colgar()

        # j) Ni el saludo de Atlas: «Buenas noches, te llamo de parte de...».
        modelo = ModeloDelGuion([(aviso, "Bueno, que estés bien. [COLGAR]")],
                                "Buenas noches, te llamo de parte de Sharith para saludarte. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        c.encargo, c.pedida = ENCARGO, True
        await _hablar_con(c, "Aló")
        comprobar("(j) «Buenas noches, te llamo de parte de...» no es despedirse",
                  len(modelo.preguntas) == 2 and c._cuelgue is not None,
                  f"cuelgue={c._cuelgue!r} preguntas={len(modelo.preguntas)}")
        c._no_colgar()

        # k) Tampoco el propio recado: dar el encargo no es irse.
        modelo = ModeloDelGuion([(aviso, "Bueno, cuídate mucho. [COLGAR]")],
                                "Bien, oye, Sharith te manda un abrazo. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        c.encargo, c.pedida = "dile que le manda un abrazo", True
        await _hablar_con(c, "Cómo estás")
        comprobar("(k) «te manda un abrazo» es el recado, no la despedida",
                  len(modelo.preguntas) == 2 and c._cuelgue is not None,
                  f"cuelgue={c._cuelgue!r} preguntas={len(modelo.preguntas)}")
        c._no_colgar()

        # l) El juez, frase a frase.
        # Usa getattr: sin el juez, las filas salen en rojo en vez de romper el banco.
        ed = getattr(llamadas, "es_despedida", lambda texto: False)
        comprobar("(l) «Aló, buenas noches» no es despedida; «Bueno, buenas noches» sí",
                  not ed("Aló, buenas noches") and ed("Bueno, buenas noches"))
        comprobar("(l) «me despido, que estés muy bien» sí es despedida",
                  ed("Bueno, me despido, que estés muy bien")
                  and ed("Que te vaya muy bien"))
        comprobar("(l) «te dejo el recado...» y «dice que tengas listo...» no lo son",
                  not ed("Te dejo el recado de Sharith: que hoy no puede")
                  and not ed("Dice que tengas listo el pedido")
                  and ed("Listo, entonces te dejo"))

        # m) Si ya se había despedido, basta un [COLGAR] solo en la respuesta al aviso: se cuelga.
        modelo = ModeloDelGuion([(aviso, "[COLGAR]")], "Bien, aquí ando. [COLGAR]")
        c = _cabeza(modelo)
        c.colgar_ahora = lambda: None
        await _hablar_con(c, "vale")
        comprobar("(m) al aviso de despedirse, un [COLGAR] solo cuelga (y el aviso lo dice)",
                  c._cuelgue is not None and len(modelo.preguntas) == 2
                  and "solo [COLGAR]" in getattr(llamadas, "AVISO_SIN_DESPEDIDA", ""),
                  f"cuelgue={c._cuelgue!r} preguntas={len(modelo.preguntas)}")
        c._no_colgar()
    finally:
        llamadas.SEGUNDOS_ANTES_DE_COLGAR = antes


async def caso_el_final_repetido():
    """El final repetido que manda el reconocedor no es un turno nuevo.

    Si la última palabra llega otra vez tras cerrarse el turno, no debe tomarse por una pregunta
    ni contestarse dos veces.
    """
    print("\n[18] EL FINAL REPETIDO NO ES UN TURNO")
    from modulos.whatsapp import llamadas_nucleo as ln

    at = ln.Atendedora()
    ahora = time.monotonic()
    at.ultimo_contestado, at.cuando_contesto = "Cómo estás", ahora - 0.5
    comprobar("la cola de lo contestado es rebote",
              at._es_rebote("estás", anotar=False))
    comprobar("y lo que no es su cola no lo es",
              not at._es_rebote("y tú", anotar=False) and not at._es_rebote("cómo", anotar=False))
    # La cola tiene una ventana más corta: a los 3 s de una pregunta suya, «claro» ya es una
    # respuesta.
    at.ultimo_contestado, at.cuando_contesto = "Sí, claro", ahora - 3.0
    comprobar("la cola que llega tarde es una respuesta y se contesta",
              not at._es_rebote("claro", anotar=False))

    # Lo dicho mientras ella hablaba cuenta desde que llegó, no desde que se mira al callarse.
    at.ultimo_contestado, at.cuando_contesto = "Cómo estás", ahora - 6.0
    try:
        tarde = at._es_rebote("estás", anotar=False, desde=ahora - 5.6)
    except TypeError:
        tarde = False  # Por si `_es_rebote` no admite `desde`.
    comprobar("con su respuesta larga por medio, la ventana cuenta desde que llegó",
              tarde and not at._es_rebote("estás", anotar=False))

    # La frase entera se mide hasta ahora: un «¿aló?» repetido de verdad, encima de una respuesta
    # que no llegó, se contesta aunque se mire al callarse.
    at.ultimo_contestado, at.cuando_contesto = "¿Aló?", ahora - 6.0
    try:
        alo = at._es_rebote("¿aló?", anotar=False, desde=ahora - 4.0)
    except TypeError:
        alo = at._es_rebote("¿aló?", anotar=False)
    comprobar("un «¿aló?» repetido encima de su respuesta larga se contesta",
              not alo)
    at.cuando_contesto = time.monotonic() - 1.0
    comprobar("y el gemelo de verdad, al segundo, sigue siendo rebote",
              at._es_rebote("¿Aló?", anotar=False))

    # Cierre normal, con ella ya callada: la ventana cuenta desde que llega la palabra, no desde el
    # cierre del turno.
    class _PorteroCerrado:
        frase_cerrada = True
        ultima_palabra = 0.0

        def texto(self):
            return "estás"

        def oir(self, pcm):
            return False

        def reiniciar(self):
            pass

    import base64
    at = ln.Atendedora()
    at.en_llamada = at.contesto = True
    at.hablando = False
    at.portero = _PorteroCerrado()
    at.turno = ln.Turno(portero=at.portero)
    at.turno.hablo = True
    at.turno.oir = lambda pcm, voz=None: True
    ahora = time.monotonic()
    at.turno.empezo = at.turno.t_texto = ahora - 2.6
    at.ultimo_contestado, at.cuando_contesto = "Cómo estás", ahora - 3.0
    contestados = []
    at._contestar_ya = lambda texto, borrador, pausa: contestados.append(texto)
    try:
        await at.atender_mensaje({"t": "oigo",
                                  "pcm": base64.b64encode(bytes(1920)).decode()})
        fallo = ""
    except Exception as e:
        fallo = f"{type(e).__name__}: {e}"
    comprobar("en el cierre normal, la cola repetida no se contesta aunque se cierre tarde",
              not fallo and contestados == [], f"contestados={contestados} {fallo}")

    # Y el camino entero: al callarse ella, «estás» no se contesta.
    class _Portero:
        frase_cerrada = True
        ultima_palabra = 0.0

        def texto(self):
            return "estás"

        def oir(self, pcm):
            return False

        def reiniciar(self):
            pass

    at = ln.Atendedora()
    at.portero = _Portero()
    at.turno = ln.Turno(portero=at.portero)
    at.turno.hablo = True
    at.turno.esta_cerrado = True
    at.turno.empezo = at.turno.t_texto = time.monotonic() - 2.0
    at.ultimo_contestado, at.cuando_contesto = "Cómo estás", time.monotonic() - 2.3
    contestados = []
    at._contestar_ya = lambda texto, borrador, pausa: contestados.append(texto)
    at._lo_que_dijeron_encima("Hola, bien. ¿Y tú qué tal?")
    comprobar("al callarse ella, el «estás» repetido no se contesta",
              contestados == [], f"contestados={contestados}")


async def main() -> int:
    print("=" * 64)
    print("  EL MODELO LENTO EN UNA LLAMADA: que se pierde y que no")
    print("  (plazos encogidos por caso; los de verdad son 7 s / 30 s / 5 s)")
    print("=" * 64)

    await caso_tarda_en_terminar()
    await caso_gana_tiempo()
    await caso_mudo()
    await caso_cortado()
    await caso_calentar()
    await caso_la_atendedora_se_disculpa()
    caso_un_solo_cliente()
    await caso_la_interrumpen()
    caso_el_sobre_no_se_recita()
    await caso_la_llamada_no_hace_cola()
    caso_nadie_mas_se_salta_la_cola()
    caso_la_guardia_del_eco()
    await caso_la_cortan_con_referencia()
    await caso_la_respuesta_adelantada()
    await caso_adelantar_desde_el_oido()
    await caso_la_boca_y_el_turno()
    await caso_no_colgar_a_media_frase()
    caso_su_eco_delante()
    await caso_el_colgar_se_gana()
    await caso_el_final_repetido()

    print("\n" + "=" * 64)
    print(f"  {bien} bien / {bien + mal}")
    print("=" * 64)
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
