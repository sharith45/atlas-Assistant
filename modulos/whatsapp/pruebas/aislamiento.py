# -*- coding: utf-8 -*-
"""Comprueba que la llamada sigue atendida mientras una tool bloqueante corre.

Sin `bloquea=True`, una tool que bloquea sin ceder detiene todo el bucle.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import os
import sys
import textwrap
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from core import vigilante_bucle                       # noqa: E402
from os_agent import tool_registry as reg              # noqa: E402

# Duración del bloqueo simulado: un segundo basta para verlo
# frente a los treinta de un `webfetch`.
BLOQUEO = 1.0

# Intervalo entre paquetes de audio de una llamada real: 120 ms.
# Cada paquete son 3840 bytes de PCM, es decir, 1920 muestras a 16 kHz.
CADA_PAQUETE = 0.120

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


class OrquestadorDeMentira:
    """Lo minimo que `dispatch` le pide al orquestador para una tool de lectura."""

    def __init__(self):
        self.llamadas = 0


async def _h_bloqueante(ctx) -> str:
    """Herramienta que bloquea el hilo, como `webfetch`, en pequeño."""
    ctx.orch.llamadas += 1
    time.sleep(BLOQUEO)  # Bloquea el hilo igual que `urlopen`.
    return "listo"


async def _la_llamada(paquetes: list, hasta: asyncio.Event) -> None:
    """El carril de la llamada: un paquete de audio cada 120 ms."""
    while not hasta.is_set():
        paquetes.append(time.perf_counter())
        try:
            await asyncio.wait_for(hasta.wait(), timeout=CADA_PAQUETE)
        except asyncio.TimeoutError:
            pass


async def _con_la_llamada_sonando(nombre_tool: str, trabajo=None) -> tuple:
    """Ejecuta el trabajo mientras entra audio; devuelve (paquetes, peor parón, segundos,
    qué salió).

    Sin `trabajo` despacha `nombre_tool`; con él mide lo que corra en el mismo bucle,
    como los medios de WhatsApp.
    """
    vigilante = vigilante_bucle.VigilanteDelBucle(f"banco-{nombre_tool}")
    vigilante.arrancar()
    paquetes: list = []
    hasta = asyncio.Event()
    carril = asyncio.create_task(_la_llamada(paquetes, hasta))

    # Pausa para que el vigilante y el carril arranquen antes de medir.
    await asyncio.sleep(0.4)
    paquetes.clear()
    desde = time.perf_counter()

    if trabajo is None:
        ctx = reg.ToolContext(orch=OrquestadorDeMentira(), args={})
        resultado = await reg.dispatch(nombre_tool, ctx)
    else:
        resultado = await trabajo()
    tardo = time.perf_counter() - desde
    atendidos = len(paquetes)  # Cuenta los paquetes antes de soltar la pausa.

    hasta.set()
    await carril

    # Espera 0,15 s antes de leer el retraso máximo: sleep(0) no basta, porque el bucle
    # tiene que procesar antes sus temporizadores atrasados.
    await asyncio.sleep(0.15)
    vigilante.parar()
    return atendidos, vigilante.retraso_maximo(desde), tardo, resultado


async def caso_control_y_arreglo():
    """A y B: el mismo bloqueo, marcado y sin marcar."""
    print("\n[1] UNA HERRAMIENTA QUE NO CEDE, CON LA LLAMADA SONANDO")

    # Se registran en el registro real y se despachan por `dispatch`.
    # No se copia aquí la lógica de «¿va fuera del bucle?».
    reg.TOOL_REGISTRY["_banco_pegado"] = reg.ToolSpec(
        "_banco_pegado", _h_bloqueante, reg.PermClass.READ)
    reg.TOOL_REGISTRY["_banco_suelto"] = reg.ToolSpec(
        "_banco_suelto", _h_bloqueante, reg.PermClass.READ, bloquea=True)
    # Se mide B antes que A: tras A quedan temporizadores atrasados y un hilo de acecho
    # que `parar()` no detiene, y ensuciarían la medida de B.
    try:
        n_suelto, paron_b, tardo_b, res_b = await _con_la_llamada_sonando("_banco_suelto")
        n_pegado, paron_a, tardo_a, res_a = await _con_la_llamada_sonando("_banco_pegado")
    finally:
        reg.TOOL_REGISTRY.pop("_banco_pegado", None)
        reg.TOOL_REGISTRY.pop("_banco_suelto", None)

    esperados = BLOQUEO / CADA_PAQUETE          # ~8 paquetes en un segundo
    print(f"    A) sin marcar : {n_pegado} paquete(s) atendidos · "
          f"peor paron {paron_a*1000:.0f} ms · tardo {tardo_a:.2f}s")
    print(f"    B) marcada    : {n_suelto} paquete(s) atendidos · "
          f"peor paron {paron_b*1000:.0f} ms · tardo {tardo_b:.2f}s")

    # Primero se comprueba el control: si A no reproduce el fallo, B no demuestra nada.
    comprobar("el control reproduce el fallo: el bucle se para",
              paron_a >= BLOQUEO * 0.7,
              f"paron de {paron_a*1000:.0f} ms sobre un bloqueo de {BLOQUEO*1000:.0f} ms")
    comprobar("y con el bucle parado la llamada se queda sin atender",
              n_pegado <= 2,
              f"{n_pegado} paquete(s) de los ~{esperados:.0f} que tocaban")

    comprobar("marcada, el bucle sigue suelto",
              paron_b < 0.25,
              f"peor paron {paron_b*1000:.0f} ms")
    comprobar("y la llamada se sigue atendiendo mientras trabaja",
              n_suelto >= esperados * 0.6,
              f"{n_suelto} paquete(s) de los ~{esperados:.0f} que tocaban")
    comprobar("la mejora es real y no del reloj",
              paron_a > max(paron_b, 0.001) * 4,
              f"{paron_a*1000:.0f} ms contra {paron_b*1000:.0f} ms")

    # Comprueba que el resultado llega igual: sacar la herramienta del bucle no sirve
    # si su resultado no vuelve.
    comprobar("la herramienta devuelve lo suyo igual",
              res_a.output == "listo" and res_b.output == "listo",
              f"A={res_a.output!r} B={res_b.output!r}")
    comprobar("y tarda lo mismo (no se corre mas, se estorba menos)",
              abs(tardo_b - tardo_a) < BLOQUEO * 0.5,
              f"A {tardo_a:.2f}s · B {tardo_b:.2f}s")


def caso_las_de_red_estan_marcadas():
    """Las dos herramientas que pueden tardar medio minuto van fuera del bucle."""
    print("\n[2] LO QUE BLOQUEA VA FUERA DEL BUCLE, Y SOLO ESO")
    spec = reg.get_spec("webfetch")
    comprobar("`webfetch` esta marcada: es `urlopen` con plazo de 30 s",
              spec is not None and spec.bloquea,
              f"bloquea={getattr(spec, 'bloquea', 'no existe')}")

    # `websearch` no se marca: ya es asíncrona y cede el hilo. Marcarla la llevaría a un bucle
    # propio, sin las conexiones del buscador de Atlas.
    ws = reg.get_spec("websearch")
    comprobar("`websearch` NO esta marcada: ya es asincrona de verdad",
              ws is not None and not ws.bloquea,
              f"bloquea={getattr(ws, 'bloquea', 'no existe')}")
    import inspect as _insp
    from os_agent.orchestrator import OSDeveloperOrchestrator as _Orq
    comprobar("y lo es porque el metodo del orquestador lo es",
              _insp.iscoroutinefunction(getattr(_Orq, "websearch", None)),
              "orchestrator.websearch es `async def`")


def caso_nadie_marca_uno_que_espera():
    """Un handler bloqueante corre en un hilo con su propio bucle. Si espera una cola, un futuro o
    una respuesta de la GUI, que viven en el bucle del agente, la espera no termina y no da
    error.
    """
    print("\n[3] NADIE HA MARCADO UN HANDLER QUE ESPERA")
    marcados = [s for s in reg.TOOL_REGISTRY.values() if s.bloquea]
    comprobar("hay alguna marcada (si no, [2] no probaria nada)",
              bool(marcados), f"{[s.name for s in marcados]}")

    for spec in marcados:
        try:
            fuente = textwrap.dedent(inspect.getsource(spec.handler))
            arbol = ast.parse(fuente)
        except Exception as e:
            comprobar(f"se puede leer el handler de `{spec.name}`", False, str(e))
            continue
        esperas = [n for n in ast.walk(arbol)
                   if isinstance(n, (ast.Await, ast.AsyncFor, ast.AsyncWith))]
        comprobar(f"`{spec.name}` no espera nada del bucle del agente",
                  not esperas,
                  "sin await" if not esperas
                  else f"{len(esperas)} espera(s) en la linea "
                       f"{esperas[0].lineno} del handler")


def caso_nadie_olvida_un_await():
    """Una corrutina sin await no da error: devuelve un objeto corrutina en lugar del resultado.
    Las llamadas a métodos async del orquestador deben ir tras await.
    """
    print("\n[4] NINGUN HANDLER SE DEJA UNA CORRUTINA SIN ESPERAR")
    import inspect as _i
    try:
        from os_agent.orchestrator import OSDeveloperOrchestrator as Orq
    except Exception as e:
        comprobar("se puede leer el orquestador", False, str(e))
        return

    def _sin_esperar(arbol):
        """Llamadas `ctx.orch.X(...)` a metodos async que NO van tras `await`."""
        esperadas = {id(n.value) for n in ast.walk(arbol)
                     if isinstance(n, ast.Await)}
        sueltas = []
        for n in ast.walk(arbol):
            if not isinstance(n, ast.Call):
                continue
            f = n.func
            if not (isinstance(f, ast.Attribute)
                    and isinstance(f.value, ast.Attribute)
                    and f.value.attr == "orch"):
                continue
            metodo = getattr(Orq, f.attr, None)
            if _i.iscoroutinefunction(metodo) and id(n) not in esperadas:
                sueltas.append(f"{f.attr}() en la linea {n.lineno}")
        return sueltas

    revisados = 0
    for spec in reg.TOOL_REGISTRY.values():
        if spec.handler is None:
            continue
        try:
            arbol = ast.parse(textwrap.dedent(_i.getsource(spec.handler)))
        except Exception:
            continue
        revisados += 1
        sueltas = _sin_esperar(arbol)
        if sueltas:
            comprobar(f"`{spec.name}` espera lo que tiene que esperar",
                      False, "; ".join(sueltas))
    comprobar("ningun handler deja una corrutina del orquestador sin `await`",
              True, f"{revisados} handler(s) revisados")

    # Control: el chequeo debe detectar una llamada sin `await` en un fragmento de ejemplo.
    roto = ast.parse("async def h(ctx):\n    return ctx.orch.websearch('x')\n")
    comprobar("y el banco SI lo ve cuando falta",
              len(_sin_esperar(roto)) == 1,
              f"detecta: {_sin_esperar(roto)}")


async def caso_un_documento_no_para_el_bucle():
    """Un audio que llega como documento no debe bloquear el bucle.

    La rama document_path de router._resolver_medio transcribe con código bloqueante: debe correr
    en un hilo, como la rama audio_path.
    """
    print("\n[5] UN DOCUMENTO QUE ES UN AUDIO, CON LA LLAMADA SONANDO")
    from core import documentos
    from modulos.whatsapp import medios
    from modulos.whatsapp.router import RouterDeWhatsApp

    salido = []

    class _Armazon:
        """Usa el `_resolver_medio` real; solo se simula el armazón de reparto."""
        _resolver_medio = RouterDeWhatsApp._resolver_medio

        def _repartir(self, evento):
            salido.append(evento.get("text") or "")

    def _preparar_lento(ruta, *a, **k):
        time.sleep(BLOQUEO)  # simula el bloqueo de `oido.a_texto`
        return {"clase": "texto", "tipo": "audio",
                "texto": "lo que decia el audio", "palabras": 4}

    evento = {"chat": "banco@lid", "document_path": "/tmp/WhatsApp Ptt 000.ogg",
              "document_name": "WhatsApp Ptt 000.ogg"}

    async def _como_estaba():
        """Control: la versión sin hilo, llamada desde el propio bucle."""
        return documentos.preparar_para_el_modelo("/tmp/WhatsApp Ptt 000.ogg")

    reales = (documentos.preparar_para_el_modelo,
              documentos.guardar_documento_recibido, medios.limpiar)
    documentos.preparar_para_el_modelo = _preparar_lento
    documentos.guardar_documento_recibido = lambda *a, **k: {}
    medios.limpiar = lambda *a, **k: None
    try:
        # Se mide primero el arreglo: si el control va antes, se mide la resaca del bucle
        # y no el arreglo.
        n_suelto, paron_b, tardo_b, _ = await _con_la_llamada_sonando(
            "documento-en-hilo", lambda: _Armazon()._resolver_medio(dict(evento)))
        n_pegado, paron_a, tardo_a, _ = await _con_la_llamada_sonando(
            "documento-sin-hilo", _como_estaba)
    finally:
        (documentos.preparar_para_el_modelo,
         documentos.guardar_documento_recibido, medios.limpiar) = reales

    esperados = BLOQUEO / CADA_PAQUETE
    print(f"    A) como estaba: {n_pegado} paquete(s) atendidos · "
          f"peor paron {paron_a*1000:.0f} ms · tardo {tardo_a:.2f}s")
    print(f"    B) por el router: {n_suelto} paquete(s) atendidos · "
          f"peor paron {paron_b*1000:.0f} ms · tardo {tardo_b:.2f}s")

    comprobar("el control reproduce el fallo: transcribir para el bucle",
              paron_a >= BLOQUEO * 0.7,
              f"paron de {paron_a*1000:.0f} ms sobre un bloqueo de {BLOQUEO*1000:.0f} ms")
    comprobar("y con el bucle parado la llamada se queda sin atender",
              n_pegado <= 2,
              f"{n_pegado} paquete(s) de los ~{esperados:.0f} que tocaban")
    comprobar("por el camino de verdad el bucle sigue suelto",
              paron_b < 0.25, f"peor paron {paron_b*1000:.0f} ms")
    comprobar("y la llamada se sigue atendiendo mientras transcribe",
              n_suelto >= esperados * 0.6,
              f"{n_suelto} paquete(s) de los ~{esperados:.0f} que tocaban")
    # Sacar el trabajo del bucle no basta si el documento no llega convertido.
    comprobar("y el documento llega igual de convertido",
              bool(salido) and "lo que decia el audio" in salido[0],
              (salido[0][:70] if salido else "(no se repartio nada)"))


async def main() -> int:
    print("=" * 68)
    print("  ¿SE PARA TODO CUANDO EL AGENTE OS TRABAJA?")
    print("  (un solo event loop: conversacional + OS + navegacion + WhatsApp)")
    print("=" * 68)

    await caso_control_y_arreglo()
    caso_las_de_red_estan_marcadas()
    caso_nadie_marca_uno_que_espera()
    caso_nadie_olvida_un_await()
    await caso_un_documento_no_para_el_bucle()

    print("\n" + "=" * 68)
    print(f"  {bien} bien / {bien + mal}")
    print("=" * 68)
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
