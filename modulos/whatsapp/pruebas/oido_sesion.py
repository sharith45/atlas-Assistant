# -*- coding: utf-8 -*-
"""Comprueba que el oído se reabre cuando el servicio corta la sesión (~60 s).

Si `_subir` o `_bajar` acaban sin avisar, `_activo` queda en True.
"""
import os
import sys
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, RAIZ)

import core.oido as oido                                    # noqa: E402

# Cuánto vive cada mitad falsa de la conexión, en segundos.
VIVE = 0.8

abiertas = []


def subir_falso(self, sesion, pareja, lista=None, escuchando=None):
    # `lista` lo activa la subida al conectar.
    # Sin activarlo, `_abrir_sesion` espera dos segundos.
    abiertas.append(sesion)
    if lista is not None:
        lista.set()
    time.sleep(VIVE)


def bajar_falso(self, sesion, pareja, escuchando=None):
    if escuchando is not None:
        escuchando.set()
    time.sleep(VIVE)


oido.Oido._subir = subir_falso
oido.Oido._bajar = bajar_falso
oido.disponible = lambda: (True, "")
oido.SEGUNDOS_ANTES_DE_BAJAR = 0.01

pruebas = []

o = oido.Oido()
o.VIDA_DE_LA_SESION = 2.0
arrancó = o.abrir()
pruebas.append(("la oreja abre", arrancó is True, str(arrancó)))
pruebas.append(("y abre UNA sesión, no ninguna", o._sesion == 1, f"sesión {o._sesion}"))

# Tras morir las mitades, el oído debe volver a abrir una sesión.
time.sleep(3.0)
pruebas.append(("se reabre sola cuando el servicio corta",
                o._sesion > 1, f"{o._sesion} sesión(es): {abiertas}"))

# Tras reabrir, `abierto` sigue siendo True.
pruebas.append(("y sigue diciendo que está abierta", o.abierto is True, str(o.abierto)))

# Al cerrar, el relevo se detiene. Si no, un hilo seguiría reabriendo la sesión contra un
# servicio que ya no escucha.
o.cerrar()
tras_cerrar = o._sesion
time.sleep(1.5)
pruebas.append(("cerrar() detiene el relevo",
                o._sesion == tras_cerrar,
                f"{tras_cerrar} -> {o._sesion}"))

# El relevo por edad espera a que haya silencio: cortar a mitad de frase se oiría, y
# Atlas contestaría a media pregunta.
fuente = open(oido.__file__, encoding="utf-8").read()
trozo = fuente[fuente.index("def _vigilar_la_sesion"):]
trozo = trozo[:trozo.index("def cerrar")]
pruebas.append(("el relevo por edad espera a que haya silencio",
                "callado" in trozo and "ultima_palabra" in trozo,
                "mira si está hablando" if "callado" in trozo else "CORTA A MEDIA FRASE"))

# Sin silencio, el relevo se hace igual al llegar al tope (`TOPE_DE_LA_SESION`), antes de
# que Google corte la sesión.
pruebas.append(("pero hay un tope: no espera al silencio para siempre",
                "TOPE_DE_LA_SESION" in trozo,
                "releva igual pasado el tope" if "TOPE_DE_LA_SESION" in trozo
                else "SIN TOPE: si no calla, corta Google"))
pruebas.append(("y el tope cae ANTES de que el servicio corte",
                oido.Oido.TOPE_DE_LA_SESION < 60.0
                and oido.Oido.TOPE_DE_LA_SESION > oido.Oido.VIDA_DE_LA_SESION,
                f"relevo {oido.Oido.VIDA_DE_LA_SESION:.0f}s · tope "
                f"{oido.Oido.TOPE_DE_LA_SESION:.0f}s · el servicio corta ~60s"))

# Un `entra` repetido no reabre el oído ni recarga el historial;
# el router repite los hitos a quien llega tarde.
import asyncio                                              # noqa: E402
from modulos.whatsapp import llamadas_nucleo as ln          # noqa: E402


class PorteroFalso:
    def __init__(self):
        self.aperturas = 0

    def abrir(self):
        self.aperturas += 1
        return True

    def cerrar(self):
        pass

    def texto(self):
        return ""

    def reiniciar(self):
        pass

    @property
    def abierto(self):
        return True


async def fila_del_oido_al_dia():
    """Espera a que la fila del oído acabe lo pendiente: se pone un encargo vacío al final
    y se espera a él.

    Abrir, relevar y cerrar van por `llamadas_nucleo._en_el_hilo_del_oido`.
    """
    await ln._en_el_hilo_del_oido(lambda: None)


async def montar_dos_veces():
    a = ln.Atendedora.__new__(ln.Atendedora)
    for k, v in dict(saliente=False, en_llamada=False, oido_total=0, linea=False,
                     contesto=False, saludado=False, le_suena=False, medio=False,
                     llamar_a=None, intentos=0).items():
        setattr(a, k, v)
    a.portero = PorteroFalso()

    class Cerebro:
        turnos = []

        def cargar_historial(self):
            return False

    a.cerebro = Cerebro()
    a.turno = None
    await a.atender_mensaje({"t": "entra", "de": "111@lid"})
    await a.atender_mensaje({"t": "entra", "de": "111@lid"})
    await fila_del_oido_al_dia()
    repetido = a.portero.aperturas
    await a.atender_mensaje({"t": "fin"})
    await a.atender_mensaje({"t": "entra", "de": "222@lid"})
    await fila_del_oido_al_dia()
    return repetido, a.portero.aperturas


repetido, tras_otra = asyncio.run(montar_dos_veces())
pruebas.append(("dos `entra` de la misma persona abren el oído UNA vez",
                repetido == 1, f"{repetido} apertura(s)"))
pruebas.append(("y tras colgar, otra persona sí lo vuelve a montar",
                tras_otra == 2, f"{tras_otra} apertura(s)"))

# Usa voz real (cresta ~3.5), no un seno, y el patrón callado, callado, golpe:
# tras silencio la ganancia queda alta y el golpe recorta.
import numpy as np                                          # noqa: E402

_rng = np.random.default_rng(7)


def _voz(nivel, k=1920):
    """Ruido con envolvente de cresta ~3.5, como la voz; no un seno."""
    x = _rng.normal(0, 1, k) * (0.3 + np.abs(np.sin(np.linspace(0, 3, k))))
    x = x / np.sqrt(np.mean(x ** 2)) * nivel
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()


def _pasar(niveles):
    """Devuelve, por tanda: (rms, pico, cuántas muestras se recortaron)."""
    o2 = oido.Oido.__new__(oido.Oido)
    o2._ganancia = 1.0
    fuera = []
    for n in niveles:
        m = np.frombuffer(o2._subir_el_volumen(_voz(n)), dtype=np.int16)
        f = m.astype(np.float32)
        fuera.append((float(np.sqrt(np.mean(f ** 2))),
                      int(np.max(np.abs(m))),
                      int(np.sum(np.abs(m) >= 32700))))
    return fuera


# Silencio y voz fuerte: no recorta.
real = _pasar([169, 169, 169, 5074, 5074, 1756])
recortadas = sum(r[2] for r in real)
pruebas.append(("callado y luego un golpe de voz NO recorta",
                recortadas == 0, f"{recortadas} muestra(s) contra el techo"))

pruebas.append(("y la voz fuerte sale como entró",
                abs(real[3][0] - 5074) < 60, f"5074 -> {real[3][0]:.0f}"))

# La voz floja tiene que subir rápido: si tardara medio segundo se comería
# el principio de cada frase.
flojo = _pasar([200, 200, 200])
pruebas.append(("la voz floja sube en dos tandas (~120 ms)",
                flojo[1][0] > 1500, f"tandas: {[int(r[0]) for r in flojo]}"))

# El ruido de fondo no se amplifica: darle al reconocedor más ruido lo
# lleva a inventar palabras.
ruido = _pasar([40, 40, 40])
pruebas.append(("el ruido de fondo NO se amplifica",
                all(abs(r[0] - 40) < 6 for r in ruido),
                f"40 -> {[int(r[0]) for r in ruido]}"))

# Tras un relevo el servicio numera los trozos desde cero.
# Los que caen antes de `self._desde` se descartan en silencio.
import json                                                 # noqa: E402


def _linea(indice, texto, final=False):
    return json.dumps({"result_index": indice,
                       "result": [{"alternative": [{"transcript": texto}],
                                   "final": final}]})


o3 = oido.Oido()
o3._activo = True
o3.procesar_linea(_linea(0, "con quién"))
o3.procesar_linea(_linea(0, "con quién hablo", True))
primera = o3.texto()
o3.reiniciar()  # Cierra la intervención: Atlas ya contestó.
desde = o3._desde

o3._abrir_sesion(desde_cero=False)
o3.procesar_linea(_linea(0, "pero dime"))
o3.procesar_linea(_linea(0, "pero dime qué andas haciendo", True))
tras_relevo = o3.texto()
o3.cerrar()

pruebas.append(("antes del relevo se oye", primera == "con quién hablo", repr(primera)))
pruebas.append(("y `_desde` avanza al contestar", desde > 0, f"_desde={desde}"))
pruebas.append(("TRAS EL RELEVO SIGUE OYENDO",
                tras_relevo == "pero dime qué andas haciendo",
                repr(tras_relevo) if tras_relevo else "SORDA: no entrego nada"))

# Una retractación puede ser prefijo de lo escrito: entregarla sola perdería el resto del turno.
# Una corrección real no lo es.
def _frase(lineas):
    o4 = oido.Oido()
    o4._activo = True
    for t in lineas:
        o4.procesar_linea(_linea(0, t))
    return o4.texto()


retractadas = [
    (["no", "no quieres", "no quieres saber", "no quieres saber mi", "no"],
     "no quieres saber mi"),
    (["Pues todo muy bien y tú cuéntame", "Pues todo muy bien y tú"],
     "Pues todo muy bien y tú cuéntame"),
    (["Pero dime qué andas haciendo", "Pero dime qué andas"],
     "Pero dime qué andas haciendo"),
    (["haces cuéntame", "haces"], "haces cuéntame"),
]
fallos = [f"{_frase(l)!r}" for l, esperado in retractadas if _frase(l) != esperado]
pruebas.append(("una retractacion no se come lo ya escrito",
                not fallos, "las 4 frases enteras" if not fallos else " · ".join(fallos)))

corregida = _frase(["dile que venga para", "dile que venga por la tarde"])
pruebas.append(("y una correccion de verdad SI se acepta",
                corregida == "dile que venga por la tarde", repr(corregida)))

# Un `final` que reescribe lo escrito manda; uno que solo cierra una ventana corta
# no borra lo armado (el servicio envía ventanas deslizantes).
o6 = oido.Oido()
o6._activo = True
o6.procesar_linea(_linea(0, "dile que venga para"))
o6.procesar_linea(_linea(0, "dile que venga por la tarde", True))
pruebas.append(("un `final` que reescribe manda",
                o6.texto() == "dile que venga por la tarde", repr(o6.texto())))

o7 = oido.Oido()
o7._activo = True
o7.procesar_linea(_linea(0, "algún sistema aparte"))
o7.procesar_linea(_linea(0, "aparte", True))
pruebas.append(("un `final` que es solo la cola NO borra la frase",
                o7.texto() == "algún sistema aparte", repr(o7.texto())))

# Los trozos repiten el final del anterior: el solape se quita aunque cambie la mayúscula.
# Sin espacio inicial, el trozo continúa la palabra.
def _por_trozos(lineas):
    o8 = oido.Oido()
    o8._activo = True
    for indice, texto in lineas:
        o8.procesar_linea(_linea(indice, texto))
    return o8.texto()


partidas = [
    ([(0, "muy"), (0, "muy bien"), (1, " bien y"), (1, " Muy bien y tú"),
      (2, " bien y tú cuéntame")], "Muy bien y tú cuéntame"),
    ([(0, "okay"), (0, "okay compr"), (0, "okay comprendo"),
      (1, " comprendo no"), (1, " comprendo no nada"),
      (2, " No nada aquí en casa")], "okay comprendo No nada aquí en casa"),
    ([(0, "sí"), (0, "sí sí"), (1, " Sí sí por"), (1, " Sí sí por allá"),
      (2, " Sí sí por allá")], "Sí sí por allá"),
]
rotas = [f"{_por_trozos(l)!r}" for l, esperado in partidas
         if _por_trozos(l) != esperado]
pruebas.append(("varios trozos solapados no duplican la frase",
                not rotas, "las 3 frases limpias" if not rotas else " · ".join(rotas)))

partida = _por_trozos([(0, "revolución"), (1, " ju"), (2, "día")])
pruebas.append(("pero una palabra partida no se separa",
                partida == "revolución judía", repr(partida)))

# Recoge `para_el_usuario` de las llamadas, como en los chats, para llegar al dueño.
from modulos.whatsapp import agente as _ag                   # noqa: E402
from modulos.whatsapp.llamadas import CabezaDeLlamada        # noqa: E402


class _ApiConRecado:
    async def chat_completion(self, mensajes, **k):
        return {"success": True, "data": (
            '{"response":"Listo, yo le aviso.",'
            '"para_el_usuario":"Juan llamó, necesita el presupuesto el martes.",'
            '"urgente":false}')}


class _ApiSinRecado:
    async def chat_completion(self, mensajes, **k):
        return {"success": True, "data":
                '{"response":"Jaja, pues nada.","para_el_usuario":""}'}


def _turno_con(api):
    _ag.api_whatsapp_contacts = api
    c = CabezaDeLlamada("111@lid", "Juan")
    dicho = asyncio.run(c._pensar("dile que necesito el presupuesto"))
    return dicho, list(c.recados)


dicho, recados = _turno_con(_ApiConRecado())
pruebas.append(("el recado de la llamada se guarda para el dueño",
                len(recados) == 1 and "presupuesto" in recados[0]["nota"],
                recados[0]["nota"][:52] if recados else "NO GUARDO NADA"))
pruebas.append(("y en voz alta NO se lee la ficha interna",
                dicho == "Listo, yo le aviso.", repr(dicho)))

_, vacios = _turno_con(_ApiSinRecado())
pruebas.append(("una charla sin nada que pasar no deja recado",
                not vacios, f"{len(vacios)} recado(s)"))

# La respuesta del dueño entra como susurro que el contacto no oye.
# Tiene la forma de `agente._turnos_del_chat`, para no duplicar la lógica.
class _ApiPregunta:
    async def chat_completion(self, mensajes, **k):
        return {"success": True, "data": (
            '{"response":"Déjame ver eso y te digo.",'
            '"para_el_usuario":"Juan pide el presupuesto ya, ¿qué le digo?"}')}


_ag.api_whatsapp_contacts = _ApiPregunta()
_cab = CabezaDeLlamada("111@lid", "Juan")
_en_vivo = []
_cab.al_recado = lambda r: _en_vivo.append(r)
_dicho = asyncio.run(_cab._pensar("necesito el presupuesto ya"))

pruebas.append(("el recado llega EN VIVO, sin esperar a colgar",
                len(_en_vivo) == 1 and not _cab.recados,
                _en_vivo[0]["nota"][:48] if _en_vivo else "NO LLEGO"))
pruebas.append(("y Atlas sigue hablando sin narrar el reparto",
                _dicho == "Déjame ver eso y te digo.", repr(_dicho)))

_gui = type("G", (), {"whatsapp": type("W", (), {"_llamada_en_curso": _cab})()})()
_agente = _ag.AgenteDeContactos.__new__(_ag.AgenteDeContactos)
_agente.gui = _gui
_antes = len(_cab.turnos)
_entro = _agente._susurrar_en_la_llamada("111@lid", "dile que se lo mando hoy", "Juan")
pruebas.append(("el susurro entra en la llamada viva",
                _entro and len(_cab.turnos) == _antes + 1,
                f"turnos {_antes} -> {len(_cab.turnos)}"))
pruebas.append(("y con la forma que el prompt ya entiende",
                "ADMIN" in _cab.turnos[-1]["content"] and
                "no la ve Juan" in _cab.turnos[-1]["content"],
                _cab.turnos[-1]["content"][:58] if _entro else "-"))
pruebas.append(("un susurro de OTRO chat no se cuela en esta llamada",
                not _agente._susurrar_en_la_llamada("999@lid", "otra cosa", "Otro"),
                "se quedo fuera"))

# Una pausa de más de un segundo a mitad de frase no cierra el turno.
# El reloj cuenta desde la última palabra transcrita, que llega tarde.
class _PorteroQuieto:
    frase_cerrada = False

    def __init__(self):
        self.hay = False

    def oir(self, pcm):
        return self.hay

    dice = "necesito que te comuniques con"

    def texto(self):
        return self.dice

    def reiniciar(self):
        pass


def _tanda(nivel, k=1600):
    x = _rng.normal(0, nivel, k)
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()


def _cierra_tras(pausa_s, nivel_ahora, dice=None, cerrada=False):
    p = _PorteroQuieto()
    if dice is not None:
        p.dice = dice
    p.frase_cerrada = cerrada
    t = ln.Turno(portero=p)
    p.hay = True
    t.oir(_tanda(3000))
    p.hay = False
    p.frase_cerrada = cerrada
    t.frase_cerrada = cerrada
    t.ultimo_sonido = time.monotonic() - pausa_s
    return t.oir(_tanda(nivel_ahora))


# Esperas de 0,6 y 0,7 s, entre la ventana normal (500 ms) y la de frase colgada (800 ms).
# Si suben las ventanas, estas esperas deben subir con ellas.
pruebas.append(("una pausa de 0.6 s a media frase NO corta",
                not _cierra_tras(0.6, 20), "sigue escuchando"))
pruebas.append(("ni una de 0.7 s, si la frase quedo colgada en 'con'",
                not _cierra_tras(0.7, 20), "sigue escuchando"))
pruebas.append(("pero a los 2.2 s ya se cierra, colgada o no",
                _cierra_tras(2.2, 20), "cerro"))
pruebas.append(("y con voz aun entrando no cierra, aunque el reloj pase",
                not _cierra_tras(3.0, 9000),
                "el texto viene con retraso, se espera"))

# Tres ventanas de silencio: con dos, una pausa a mitad de frase cortaría el turno.
# Ver `MS_SILENCIO_SI_QUEDO_COLGADA`.
pruebas.append(("la frase que corto la llamada real ya no se corta",
                not _cierra_tras(0.7, 20, dice="No no estoy preguntando y"),
                "'...preguntando y' -> espera"))
pruebas.append(("una frase de dos palabras tampoco: aun no ha empezado",
                not _cierra_tras(0.7, 20, dice="podria consultar"),
                "'podria consultar' -> espera"))
pruebas.append(("pero una frase CERRADA se contesta rapido, como siempre",
                _cierra_tras(0.7, 20, dice="¿Me escuchas bien?", cerrada=True),
                "cerro a los 700 ms"))
pruebas.append(("y una normal cierra en su ventana de siempre",
                _cierra_tras(1.6, 20, dice="estoy probando el sistema"),
                "cerro a los 1.6 s"))


# Casos del modo `stability`: puede soltar una palabra que no es prefijo ni solapa.
# Probar con y sin `stability`; ver `Oido.fundir`.
_DE_LA_LLAMADA_REAL = [
    '{"result":[{"alternative":[{"transcript":"Chari"}],"stability":0.0099999998}],"result_index":0}',
    '{"result":[{"alternative":[{"transcript":"Chari exactamente"}],"stability":0.0099999998}],"result_index":0}',
    '{"result":[{"alternative":[{"transcript":"exactamente"}],"stability":0.0099999998}],"result_index":0}',
    '{"result":[{"alternative":[{"transcript":"Chari exactamente"}],"stability":0.0099999998}],"result_index":0}',
    '{"result":[{"alternative":[{"transcript":"Chari exactamente qué"}],"stability":0.0099999998}],"result_index":0}',
    '{"result":[{"alternative":[{"transcript":"exactamente qué"}],"stability":0.0099999998}],"result_index":0}',
    '{"result":[{"alternative":[{"transcript":"exactamente qué está"}],"stability":0.0099999998}],"result_index":0}',
    '{"result":[{"alternative":[{"transcript":"exactamente qué está haciendo"}],"stability":0.0099999998}],"result_index":0}',
    '{"result":[{"alternative":[{"transcript":"exactamente qué"}],"stability":0.89999998},'
    '{"alternative":[{"transcript":" está haciendo"}],"stability":0.0099999998}],"result_index":0}',
    '{"result":[{"alternative":[{"transcript":"exactamente qué está haciendo"}],"final":true}],"result_index":0}',
]

o5 = oido.Oido()
o5._activo = True
for _l in _DE_LA_LLAMADA_REAL:
    o5.procesar_linea(_l)
_salio = o5.texto()
o5.cerrar()

pruebas.append(("la frase de la llamada real NO sale repetida",
                _salio == "Chari exactamente qué está haciendo", repr(_salio)))
pruebas.append(("y no se pierde la primera palabra por el camino",
                _salio.startswith("Chari"), repr(_salio[:26])))

# Relevo si caen los hilos, vence el plazo o la conexión abierta no devuelve resultados
# (lo detecta la cuenta de audio sin palabras de salida).
class _OidoQueNoDevuelve:
    """Un oido vivo que no transcribe nada. Apunta si le piden relevo."""
    frase_cerrada = False

    def __init__(self):
        self.relevos = []

    def oir(self, pcm):
        return False

    def texto(self):
        return ""

    def reiniciar(self):
        pass

    def relevar(self, motivo=""):
        self.relevos.append(motivo)
        return True


def _cuantos_relevos(segundos_de_voz):
    at = ln.Atendedora()
    at.portero = _OidoQueNoDevuelve()
    at.turno = ln.Turno(portero=at.portero)
    at.en_llamada = at.contesto = True
    at.hablando = False
    at.cerebro = None
    # Paquetes de 120 ms con voz clara, como los de una llamada.
    paquetes = int(segundos_de_voz / 0.12)
    for _ in range(paquetes):
        # El tipo de mensaje es `oigo`: con otro nombre ninguna rama lo atiende.
        asyncio.run(at.atender_mensaje(
            {"t": "oigo", "pcm": _b64_de(_tanda(3000, 1920))}))
    asyncio.run(fila_del_oido_al_dia())
    return at.portero.relevos


import base64 as _b64mod                                     # noqa: E402


def _b64_de(pcm):
    return _b64mod.b64encode(pcm).decode("ascii")


_pocos = _cuantos_relevos(5.0)
_muchos = _cuantos_relevos(14.0)
pruebas.append(("cinco segundos sin entender NO relevan la sesion",
                len(_pocos) == 0, f"{len(_pocos)} relevo(s)"))
pruebas.append(("pero catorce SI: la sesion estaba muerta",
                len(_muchos) >= 1, f"{len(_muchos)} relevo(s): {_muchos[:1]}"))
pruebas.append(("y se releva UNA vez, no en cada paquete",
                len(_muchos) <= 2, f"{len(_muchos)} relevo(s)"))

# Medir con `time.monotonic()`, como `ultima_palabra`: con `time.time()` el silencio
# parece eterno y el relevo salta con alguien hablando.
def _vigilante_releva(hablando):
    import threading

    o18 = oido.Oido()
    o18.VIDA_DE_LA_SESION = 0.2  # Vida de la sesión ya agotada.
    o18.TOPE_DE_LA_SESION = 30.0  # Tope alto: no decide el relevo.
    o18._quiere_oir = True
    o18._abierta_desde = time.monotonic() - 5.0
    parar = threading.Event()
    vivo = threading.Thread(target=parar.wait, daemon=True)
    vivo.start()
    o18._hilos = [vivo]
    relevos = []
    o18._abrir_sesion = lambda desde_cero=True: relevos.append(1)
    o18._arrancar_vigilante()
    try:
        fin = time.monotonic() + 1.6
        while time.monotonic() < fin:
            if hablando:
                o18.ultima_palabra = time.monotonic()
            time.sleep(0.05)
    finally:
        o18._quiere_oir = False
        parar.set()
        o18._vigilante.join(timeout=2.0)
    return relevos


_hablando = _vigilante_releva(True)
_callado = _vigilante_releva(False)
pruebas.append(("con alguien hablando, la sesion NO se releva a mitad de frase",
                len(_hablando) == 0, f"{len(_hablando)} relevo(s)"))
pruebas.append(("y en silencio SI, que para eso esta el plazo",
                len(_callado) >= 1, f"{len(_callado)} relevo(s)"))

# Un 400 en la bajada es carrera con la subida. Relevar solo si no contesta;
# callada pero sana no, la señal es `escuchando`.
def _vigilante_ante_una_sorda(oye):
    import threading

    o19 = oido.Oido()
    o19.VIDA_DE_LA_SESION = 30.0  # Vida de sesión alta: no releva por edad.
    o19.TOPE_DE_LA_SESION = 40.0
    o19.SESION_SORDA = getattr(o19, "SESION_SORDA", 1.5)
    o19._quiere_oir = True
    o19._abierta_desde = time.monotonic()
    o19.ultima_palabra = time.monotonic()
    parar = threading.Event()
    vivo = threading.Thread(target=parar.wait, daemon=True)
    vivo.start()
    o19._hilos = [vivo]  # Hilos vivos sin respuesta.
    o19._escuchando = threading.Event()  # Señal de `escuchando`, se active o no con el 200.
    if oye:
        o19._escuchando.set()
    relevos = []
    t0 = time.monotonic()

    def apuntar(desde_cero=True):
        relevos.append(time.monotonic() - t0)
        o19._abierta_desde = time.monotonic()
        return True

    o19._abrir_sesion = apuntar
    o19._arrancar_vigilante()
    try:
        fin = time.monotonic() + 4.0
        while time.monotonic() < fin and not relevos:
            time.sleep(0.02)
    finally:
        o19._quiere_oir = False
        parar.set()
        o19._vigilante.join(timeout=2.0)
    return relevos


_sorda = _vigilante_ante_una_sorda(False)
_sana = _vigilante_ante_una_sorda(True)
pruebas.append(("una bajada que nunca contesta 200 se releva enseguida",
                bool(_sorda) and _sorda[0] <= 2.5,
                f"relevo a los {_sorda[0]:.2f}s" if _sorda
                else "sin relevo en 4 s (antes esperaba al plazo de vida)"))
pruebas.append(("CONTROL: una bajada sana y callada NO se releva",
                not _sana,
                f"{len(_sana)} relevo(s)" + (f" a los {_sana[0]:.2f}s" if _sana else "")))

print("=" * 66)
mal = 0
for que, ok, det in pruebas:
    mal += (not ok)
    print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + det)
print("=" * 66)
print("  " + str(len(pruebas) - mal) + "/" + str(len(pruebas)) + " bien")
raise SystemExit(1 if mal else 0)
