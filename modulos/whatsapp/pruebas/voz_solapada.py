# -*- coding: utf-8 -*-
"""Banco de la voz solapada de una llamada, con sintetizador y servidor falsos."""
from __future__ import annotations

import asyncio
import os
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from modulos.whatsapp import llamadas_voz                      # noqa: E402
from modulos.whatsapp.llamadas_voz import VozParaLlamada       # noqa: E402

# Coste simulado de sintetizar un trozo (en la realidad, abrir la conexión).
# Fijo para que la comparación sea la misma en cualquier máquina.
DEMORA = 0.30

TEXTO = ("Ah, te decia que aqui, al pie del canon por si me necesitas. "
         "Y tu, que mas pruebas tienes preparadas? "
         "Porque yo estoy lista cuando quieras. "
         "Dime y arrancamos con lo que sea.")

bien = 0
mal = 0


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


def _voz_de_mentira(en_fila: bool = False):
    """Una voz que no toca la red y apunta lo que le piden y cuando."""
    v = VozParaLlamada()
    estado = {"pedidos": [], "a_la_vez": 0, "pico": 0}

    async def _mp3(texto, tope=0.0, etiqueta="voz"):
        estado["pedidos"].append(texto)
        estado["a_la_vez"] += 1
        estado["pico"] = max(estado["pico"], estado["a_la_vez"])
        try:
            await asyncio.sleep(DEMORA)
            return texto.encode("utf-8")
        finally:
            estado["a_la_vez"] -= 1

    v._mp3 = _mp3
    v.a_pcm = staticmethod(lambda mp3: mp3)
    if en_fila:
        v._en_fila = True
    return v, estado


async def _fragmentos(texto: str):
    """El modelo escribiendo: llega a trocitos, como de verdad."""
    for i in range(0, len(texto), 7):
        yield texto[i:i + 7]
        await asyncio.sleep(0)


async def _en_fila_india(voz, texto):
    """Referencia secuencial para el solapado: pide un trozo, lo espera entero y pasa al siguiente,
    con los mismos tamaños de corte.
    """
    from modulos.whatsapp.llamadas_voz import (
        LARGO_PRIMER_TROZO, LARGO_SEGUNDO_TROZO, LARGO_TROZO, _buscar_corte,
        limpiar_para_voz)
    salida = []
    acumulado = ""
    cortados = 0
    async for trozo in _fragmentos(texto):
        acumulado += trozo
        while True:
            tope = (LARGO_PRIMER_TROZO, LARGO_SEGUNDO_TROZO, LARGO_TROZO)[min(cortados, 2)]
            corte = _buscar_corte(acumulado, tope, cortados == 0)
            if corte <= 0:
                break
            pedazo, acumulado = acumulado[:corte], acumulado[corte:]
            cortados += 1
            limpio = limpiar_para_voz(pedazo)
            if limpio:
                salida.append(voz.a_pcm(await voz._mp3(limpio)))
    limpio = limpiar_para_voz(acumulado)
    if limpio:
        salida.append(voz.a_pcm(await voz._mp3(limpio)))
    return salida


# Cobertura: no esperar a que el primer intento falle del todo.

def _voz_con_pasadas(guion):
    """Una voz cuyo `_una_pasada` sigue un guion: (demora, ¿devuelve audio?)."""
    v = VozParaLlamada()
    estado = {"abiertas": 0, "vivas": 0}

    async def _una_pasada(texto):
        n = estado["abiertas"]
        estado["abiertas"] += 1
        estado["vivas"] += 1
        demora, con_audio = guion[min(n, len(guion) - 1)]
        try:
            await asyncio.sleep(demora)
            return texto.encode("utf-8") if con_audio else b""
        finally:
            estado["vivas"] -= 1

    v._una_pasada = _una_pasada
    return v, estado


async def _casos_de_cobertura():
    llamadas_voz.MS_ANTES_DE_DUPLICAR = 150  # En producción vale 700 ms.
    llamadas_voz.SEGUNDOS_MAXIMOS_SINTESIS = 4.0

    print()
    # Si el primero responde rápido, no se abre una segunda conexión.
    voz, estado = _voz_con_pasadas([(0.05, True)])
    t0 = time.perf_counter()
    audio = await voz._mp3("hola")
    comprobar("Si el primero va rapido, no se abre otra conexion",
              audio and estado["abiertas"] == 1,
              f"{estado['abiertas']} conexion(es) en {(time.perf_counter()-t0)*1000:.0f} ms")

    # Si el primero se atasca, la segunda conexión lo cubre sin esperar a que falle.
    voz, estado = _voz_con_pasadas([(2.0, True), (0.10, True)])
    t0 = time.perf_counter()
    audio = await voz._mp3("hola")
    tardo = time.perf_counter() - t0
    comprobar("Si el primero se atasca, gana la segunda",
              bool(audio) and tardo < 0.9,
              f"{tardo*1000:.0f} ms con {estado['abiertas']} conexiones "
              f"(el primero tardaba 2000 ms)")

    await asyncio.sleep(0.05)
    comprobar("Y la que pierde la carrera se cancela",
              estado["vivas"] == 0, f"{estado['vivas']} conexion(es) vivas")

    # Un intento que vuelve sin audio (NoAudioReceived) sin error se reintenta.
    voz, estado = _voz_con_pasadas([(0.05, False), (0.05, True)])
    audio = await voz._mp3("hola")
    comprobar("Un intento que vuelve MUDO se reintenta",
              bool(audio) and estado["abiertas"] == 2,
              f"{estado['abiertas']} conexion(es), audio={bool(audio)}")

    # Si ninguno trae audio, devuelve vacío sin inventar nada y sin colgarse.
    voz, estado = _voz_con_pasadas([(0.05, False)])
    t0 = time.perf_counter()
    audio = await voz._mp3("hola")
    comprobar("Si ninguno trae audio, devuelve vacio sin colgarse",
              audio == b"" and (time.perf_counter() - t0) < 2.0,
              f"{estado['abiertas']} intento(s) en {(time.perf_counter()-t0)*1000:.0f} ms")

    # Las frases grabadas al arrancar no abren conexiones extra: nadie las oye.
    voz, estado = _voz_con_pasadas([(0.4, True)])
    await voz._mp3("hola", etiqueta="grabando")
    comprobar("Lo que se graba al arrancar no abre conexiones de mas",
              estado["abiertas"] == 1, f"{estado['abiertas']} conexion(es)")


# Parada de cada respuesta.

async def _tareas_vivas():
    await asyncio.sleep(0.05)
    return [t for t in asyncio.all_tasks() if not t.done() and t is not asyncio.current_task()]


async def _casos_de_la_parada():
    print()
    # Parada antes del primer trozo: no sale audio y no queda ninguna tarea activa.
    voz, estado = _voz_de_mentira()
    parada = asyncio.Event()
    salida = []

    async def consumir():
        async for pcm in voz.decir_en_trozos(_fragmentos(TEXTO), parada):
            salida.append(pcm)

    tarea = asyncio.create_task(consumir())
    await asyncio.sleep(DEMORA / 3)
    parada.set()
    await asyncio.wait_for(tarea, 2.0)
    vivas = await _tareas_vivas()
    comprobar("Con la parada antes del primer trozo no sale nada",
              salida == [] and estado["a_la_vez"] == 0 and not vivas,
              f"{len(salida)} trozo(s), {estado['a_la_vez']} en vuelo, {len(vivas)} tarea(s)")

    # Un trozo casi terminado cuando llega la parada no se entrega.
    voz, estado = _voz_de_mentira()
    parada = asyncio.Event()
    salida = []

    async def consumir2():
        async for pcm in voz.decir_en_trozos(_fragmentos(TEXTO), parada):
            salida.append(pcm)
            if len(salida) == 1:
                asyncio.get_running_loop().call_later(0.0, parada.set)

    await asyncio.wait_for(consumir2(), 3.0)
    comprobar("Un trozo que termina tras la parada NUNCA sale",
              len(salida) == 1, f"{len(salida)} trozo(s) entregados")

    # Si la parada llega mientras se decodifica en su hilo, tampoco se entrega.
    voz, estado = _voz_de_mentira()
    parada = asyncio.Event()

    def a_pcm_lento(mp3):
        time.sleep(0.2)
        return mp3

    voz.a_pcm = a_pcm_lento
    asyncio.get_running_loop().call_later(DEMORA + 0.05, parada.set)
    salida = [p async for p in voz.decir_en_trozos(_fragmentos(TEXTO), parada)]
    comprobar("Ni el que se estaba decodificando cuando llego la parada",
              salida == [], f"{len(salida)} trozo(s)")

    # Un trozo se corta en la pausa más cercana a 60 caracteres.
    voz, estado = _voz_de_mentira()
    largo = ("Vale, te cuento que el pedido sale el jueves por la tarde, desde la bodega "
             "del centro, y llega el viernes temprano con todo lo que pediste.")
    [p async for p in voz.decir_en_trozos(_fragmentos(largo))]
    segundo = estado["pedidos"][1] if len(estado["pedidos"]) > 1 else ""
    comprobar("El segundo trozo se corta cerca de 60 caracteres, en una pausa",
              33 <= len(segundo) <= 81 and segundo.rstrip()[-1:] in ",.",
              f"{len(segundo)} caracteres: {segundo[-24:]!r}")

    # Decodificar no bloquea el bucle: un a_pcm lento no debe parar el latido
    # más de 50 ms.
    voz, _ = _voz_de_mentira()

    def a_pcm_frio(mp3):
        time.sleep(1.5)
        return mp3

    voz.a_pcm = a_pcm_frio
    latidos = []
    seguir = [True]

    async def reloj():
        while seguir[0]:
            latidos.append(time.perf_counter())
            await asyncio.sleep(0.01)

    tic = asyncio.create_task(reloj())
    await voz.decir("Hola, que tal.")
    seguir[0] = False
    await tic
    peor = max(b - a for a, b in zip(latidos, latidos[1:]))
    comprobar("Decodificar en frio no para el bucle", peor < 0.05,
              f"peor hueco del reloj {peor * 1000:.0f} ms")


# Sockets calientes de Edge.

_CABECERA_AUDIO = b"X-RequestId:x\r\nContent-Type:audio/mpeg\r\nPath:audio\r\n"


class _EdgeDeMentira:
    """Un Edge TTS en 127.0.0.1: turn.start, dos trozos de audio, turn.end."""

    def __init__(self):
        self.conexiones = 0
        self.abiertas = 0
        self.turnos = 0
        self.demora = 0.05
        self.cerrar_a_mitad = False

    async def atender(self, request):
        from aiohttp import web, WSMsgType
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.conexiones += 1
        self.abiertas += 1
        try:
            async for m in ws:
                if m.type != WSMsgType.TEXT or "Path:ssml" not in m.data:
                    continue
                self.turnos += 1
                await ws.send_str("X-RequestId:x\r\nPath:turn.start\r\n\r\n{}")
                await asyncio.sleep(self.demora)
                if self.cerrar_a_mitad:
                    await ws.close()
                    break
                for _ in range(2):
                    await ws.send_bytes(len(_CABECERA_AUDIO).to_bytes(2, "big")
                                        + _CABECERA_AUDIO + b"MP3" * 10)
                await ws.send_str("X-RequestId:x\r\nPath:turn.end\r\n\r\n{}")
        except ConnectionError:
            pass  # El llamador ya no espera el turno: es lo que se prueba.
        finally:
            self.abiertas -= 1
        return ws


async def _casos_de_los_sockets():
    print()
    if not llamadas_voz._EDGE_POR_DENTRO:
        comprobar("Esta edge-tts deja reusar sockets", False, "falta alguna pieza")
        return
    import types
    from aiohttp import web

    edge = _EdgeDeMentira()
    app = web.Application()
    app.router.add_get("/tts", edge.atender)
    corredor = web.AppRunner(app)
    await corredor.setup()
    sitio = web.TCPSite(corredor, "127.0.0.1", 0)
    await sitio.start()
    puerto = sitio._server.sockets[0].getsockname()[1]

    guardado = (llamadas_voz._edge_const, llamadas_voz.edge_tts,
                llamadas_voz.SOCKETS_CALIENTES, llamadas_voz.SEGUNDOS_SOCKET_OCIOSO,
                llamadas_voz.SEGUNDOS_ENTRE_REPASOS, llamadas_voz._EDGE_POR_DENTRO)
    llamadas_voz._edge_const = types.SimpleNamespace(
        WSS_URL=f"ws://127.0.0.1:{puerto}/tts?x=1", WSS_HEADERS={}, SEC_MS_GEC_VERSION="1")
    fria = {"pasadas": 0}

    class _ComunicadoDeRespaldo:
        def __init__(self, texto, *a, **k):
            pass

        async def stream(self):
            fria["pasadas"] += 1
            yield {"type": "audio", "data": b"FRIA"}

    llamadas_voz.edge_tts = types.SimpleNamespace(Communicate=_ComunicadoDeRespaldo)
    llamadas_voz.SOCKETS_CALIENTES = 1
    llamadas_voz.SEGUNDOS_ENTRE_REPASOS = 0.05
    try:
        # Dos trozos seguidos usan una sola conexión.
        voz = VozParaLlamada()
        voz.encender()
        await asyncio.sleep(0.3)
        a = await voz._una_pasada("Hola.")
        b = await voz._una_pasada("Que tal.")
        comprobar("Dos trozos seguidos van por el MISMO socket",
                  a == b == b"MP3" * 20 and edge.conexiones == 1 and fria["pasadas"] == 0,
                  f"{edge.conexiones} conexion(es), {edge.turnos} turno(s)")

        # Un socket ocioso de más se sustituye por uno nuevo, que es el que usa el trozo.
        llamadas_voz.SEGUNDOS_SOCKET_OCIOSO = 0.3
        await asyncio.sleep(0.6)
        c = await voz._una_pasada("Sigo aqui.")
        # El socket viejo se cierra en una tarea aparte: hay que esperar un momento
        # antes de contar las conexiones abiertas.
        for _ in range(40):
            if edge.abiertas <= 1:
                break
            await asyncio.sleep(0.05)
        comprobar("Un socket quieto de mas se cambia por uno nuevo",
                  c == b"MP3" * 20 and edge.conexiones >= 2 and edge.abiertas == 1,
                  f"{edge.conexiones} conexiones en total, {edge.abiertas} abierta(s)")
        llamadas_voz.SEGUNDOS_SOCKET_OCIOSO = 18.0

        # Si el servidor cierra el socket a mitad, ese socket no se vuelve a usar.
        edge.cerrar_a_mitad = True
        d = await voz._una_pasada("Se corta.")
        edge.cerrar_a_mitad = False
        await asyncio.sleep(0.2)
        rotos = [ws for ws, _ in voz._sockets._ociosos if ws.closed]
        comprobar("Si se corta a mitad, sale por Communicate y el roto no vuelve",
                  d == b"FRIA" and not rotos,
                  f"{fria['pasadas']} pasada(s) frias, {len(rotos)} roto(s) en el monton")

        edge.demora = 1.0
        parada = asyncio.Event()

        async def trozos():
            yield "Esto no tiene que sonar entero."

        tirados = []
        tirar = voz._sockets.tirar
        voz._sockets.tirar = lambda ws: (tirados.append(ws), tirar(ws))
        # El servidor tarda: el turno no acaba antes de la parada.
        generador = voz.decir_en_trozos(trozos(), parada)
        consumo = asyncio.ensure_future(generador.__anext__())
        await asyncio.sleep(0.3)
        parada.set()
        salio = True
        try:
            await consumo
        except StopAsyncIteration:
            salio = False
        await asyncio.sleep(0.3)
        del voz._sockets.tirar
        edge.demora = 0.05
        ociosos = [ws for ws, _ in voz._sockets._ociosos]
        cerrados = [ws for ws in tirados if ws is not None]
        comprobar("Parada a mitad: no sale nada y ese socket se cierra y no vuelve",
                  not salio and cerrados and all(ws.closed for ws in cerrados)
                  and not any(ws in ociosos for ws in cerrados),
                  f"{len(cerrados)} socket(s) tirado(s), {edge.abiertas} abierta(s) en el servidor")

        await voz.apagar()
        for _ in range(40):
            if not edge.abiertas:
                break
            await asyncio.sleep(0.05)
        comprobar("Al apagar, el servidor ve todo cerrado",
                  edge.abiertas == 0 and not voz._sockets.encendido,
                  f"{edge.abiertas} abierta(s)")

        # Sin las piezas de edge-tts no se intenta conectar.
        llamadas_voz._EDGE_POR_DENTRO = False
        conexiones = edge.conexiones
        sin = VozParaLlamada()
        sin.encender()
        e = await sin._una_pasada("Hola.")
        comprobar("Si edge-tts cambia por dentro, va por Communicate como siempre",
                  sin._sockets is None and e == b"FRIA" and edge.conexiones == conexiones,
                  f"{edge.conexiones - conexiones} conexion(es) nuevas")
    finally:
        (llamadas_voz._edge_const, llamadas_voz.edge_tts,
         llamadas_voz.SOCKETS_CALIENTES, llamadas_voz.SEGUNDOS_SOCKET_OCIOSO,
         llamadas_voz.SEGUNDOS_ENTRE_REPASOS, llamadas_voz._EDGE_POR_DENTRO) = guardado
        await corredor.cleanup()


async def _casos_del_remuestreo():
    """Importa scipy al arrancar: la primera importación tarda segundos con el GIL tomado y bloquea
    el bucle de eventos. No dejarlo a la primera frase precocinada, que traga los fallos.
    """
    print()
    print("EL REMUESTREO, ANTES DE QUE ENTRE LA LLAMADA")

    from modulos.whatsapp import llamadas

    async def falla(*a, **k):
        raise RuntimeError("Edge TTS de mal humor")

    listo = llamadas_voz._REMUESTREO_LISTO
    compartida = llamadas._VOZ_COMPARTIDA
    try:
        llamadas_voz._REMUESTREO_LISTO = False
        v = llamadas_voz.VozParaLlamada()
        v._mp3 = falla
        v._sockets = None
        llamadas_voz.VozParaLlamada._sin_sockets_dicho = True
        llamadas._VOZ_COMPARTIDA = v
        c = llamadas.CabezaDeLlamada("", "prueba")
        c._calentar_el_modelo = lambda aviso=None: asyncio.sleep(0)
        await c.preparar()
        comprobar("con Edge TTS fallando, no se precocina nada",
                  len(c.sin_precocinar) == len(llamadas.FRASES_FIJAS),
                  f"{len(c.sin_precocinar)} sin precocinar")
        for _ in range(600):
            if llamadas_voz._REMUESTREO_LISTO:
                break
            await asyncio.sleep(0.05)
        comprobar("y aun asi el remuestreo queda pagado al arrancar",
                  llamadas_voz._REMUESTREO_LISTO)
        # Con el remuestreo pagado al arrancar, descolgar no tiene coste extra.
        pedidas = []
        bucle = asyncio.get_running_loop()
        original = bucle.run_in_executor
        bucle.run_in_executor = lambda *a: pedidas.append(a) or original(*a)
        try:
            v.encender()
        finally:
            bucle.run_in_executor = original
        comprobar("al descolgar ya no se lanza ninguna importacion",
                  not pedidas, f"{len(pedidas)} trabajo(s) al hilo")
    finally:
        llamadas_voz._REMUESTREO_LISTO = listo
        llamadas._VOZ_COMPARTIDA = compartida


async def main() -> int:
    print("\nBanco de la voz solapada")
    print("=" * 62)
    print(f"  Cada trozo 'cuesta' {DEMORA*1000:.0f} ms (en la realidad, abrir la conexion)\n")

    # A) Forma vieja, como control.
    voz_a, estado_a = _voz_de_mentira()
    t0 = time.perf_counter()
    salida_a = await _en_fila_india(voz_a, TEXTO)
    tiempo_a = time.perf_counter() - t0

    # B) Forma solapada.
    voz_b, estado_b = _voz_de_mentira()
    t0 = time.perf_counter()
    salida_b = [pcm async for pcm in voz_b.decir_en_trozos(_fragmentos(TEXTO))]
    tiempo_b = time.perf_counter() - t0

    print(f"  A) en fila india  {tiempo_a*1000:6.0f} ms  ({len(salida_a)} trozos)")
    print(f"  B) solapada       {tiempo_b*1000:6.0f} ms  ({len(salida_b)} trozos)\n")

    # 1. Orden de las frases.
    texto_a = b"".join(salida_a).decode("utf-8")
    texto_b = b"".join(salida_b).decode("utf-8")
    comprobar("Dice exactamente lo mismo que antes, y en el mismo orden",
              texto_a == texto_b,
              f"antes {texto_a[:48]!r} / ahora {texto_b[:48]!r}")

    comprobar("Sale en el orden en que se pidio, no en el que termino",
              [p.encode("utf-8") for p in estado_b["pedidos"]] == salida_b,
              f"{len(estado_b['pedidos'])} pedidos, {len(salida_b)} entregados")

    # 2. Solapado real frente a la forma vieja.
    comprobar("El control reproduce la lentitud de antes",
              tiempo_a >= len(salida_a) * DEMORA * 0.9,
              f"{tiempo_a*1000:.0f} ms para {len(salida_a)} trozos en fila")

    comprobar("Solapada tarda bastante menos", tiempo_b < tiempo_a * 0.75,
              f"{tiempo_b*1000:.0f} ms frente a {tiempo_a*1000:.0f} ms "
              f"({tiempo_a/tiempo_b:.1f}x)")

    # 3. Tope de conexiones simultáneas.
    comprobar("Nunca hay mas de las permitidas a la vez",
              estado_b["pico"] <= llamadas_voz.TROZOS_A_LA_VEZ,
              f"pico {estado_b['pico']} con tope {llamadas_voz.TROZOS_A_LA_VEZ}")

    comprobar("Pero se solapa alguna, si no esto no serviria",
              estado_b["pico"] > 1, f"pico {estado_b['pico']}")

    # 4. Cortar a mitad no deja tareas activas.
    voz_c, estado_c = _voz_de_mentira()
    gen = voz_c.decir_en_trozos(_fragmentos(TEXTO))
    await gen.__anext__()
    await gen.aclose()
    await asyncio.sleep(DEMORA * 2)
    comprobar("Al cortar, no queda ninguna sintesis en vuelo",
              estado_c["a_la_vez"] == 0,
              f"{estado_c['a_la_vez']} en vuelo tras cerrar")

    vivas = [t for t in asyncio.all_tasks() if not t.done() and t is not asyncio.current_task()]
    comprobar("Ni tareas sueltas del sintetizador", len(vivas) == 0,
              f"{len(vivas)} tarea(s) vivas")

    await _casos_de_cobertura()
    await _casos_de_la_parada()
    await _casos_de_los_sockets()
    await _casos_del_remuestreo()

    print()
    print(f"{bien}/{bien + mal} bien.")
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
