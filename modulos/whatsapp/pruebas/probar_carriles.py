# -*- coding: utf-8 -*-
"""Banco de los dos carriles: un chat lento no debe tapar la llamada.

El control es el lector que espera al manejador; si diera lo mismo, no serviría.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from modulos.whatsapp.carriles import Carril, Reparto, TOPE_TIEMPO_REAL  # noqa: E402

# Tiempo simulado de un turno de chat: modelo, libreta y envío.
CHAT_LENTO = 2.0

# Paquetes de audio que manda una llamada mientras tanto: a 25 por segundo,
# veinte son ocho décimas de conversación.
PAQUETES = 20

# Holgura de `TIC_DEL_RELOJ`: `asyncio.sleep` puede despertar un tic antes, y `perf_counter` no
# arranca a la vez.
TIC_DEL_RELOJ = 0.02

fallos: list[str] = []


def comprobar(nombre: str, condicion: bool, detalle: str) -> None:
    print(f"  [{'OK  ' if condicion else 'FALLA'}] {nombre}: {detalle}")
    if not condicion:
        fallos.append(nombre)


async def como_estaba_antes() -> float:
    """Devuelve cuanto tardo en atenderse el ULTIMO paquete de audio."""
    atendido_en: dict[int, float] = {}

    async def atender(m: dict) -> None:
        if "type" in m:
            await asyncio.sleep(CHAT_LENTO)
        else:
            atendido_en[m["n"]] = time.perf_counter()

    t0 = time.perf_counter()
    # Lector sin carriles: un await por mensaje, en línea.
    for m in ([{"type": "message", "chat": "alguien"}]
              + [{"t": "oigo", "n": i} for i in range(PAQUETES)]):
        await atender(m)
    return max(atendido_en.values()) - t0


async def como_esta_ahora() -> tuple[float, Reparto]:
    atendido_en: dict[int, float] = {}

    async def atender(m: dict) -> None:
        if "type" in m:
            await asyncio.sleep(CHAT_LENTO)
        else:
            atendido_en[m["n"]] = time.perf_counter()

    reparto = Reparto(atender)
    reparto.arrancar()

    t0 = time.perf_counter()
    # Reparte cada mensaje y sigue sin esperar.
    for m in ([{"type": "message", "chat": "alguien"}]
              + [{"t": "oigo", "n": i} for i in range(PAQUETES)]):
        reparto.entregar(m)

    # Da margen al carril de llamadas para atender todos los paquetes.
    # Si está aislado, no necesita apenas tiempo.
    for _ in range(100):
        if len(atendido_en) == PAQUETES:
            break
        await asyncio.sleep(0.005)
    if len(atendido_en) != PAQUETES:
        return -1.0, reparto
    return max(atendido_en.values()) - t0, reparto


async def cuando_se_ahoga() -> Carril:
    """Un carril atascado tiene que tirar AUDIO, nunca una orden."""
    puerta = asyncio.Event()

    async def atender(m: dict) -> None:
        await puerta.wait()

    carril = Carril("prueba", atender, tope=TOPE_TIEMPO_REAL, tiempo_real=True)
    carril.arrancar()
    await asyncio.sleep(0)  # Cede el control para que el consumidor tome el primero.

    for i in range(TOPE_TIEMPO_REAL + 60):
        carril.entregar({"t": "oigo", "n": i})
        if i == TOPE_TIEMPO_REAL // 2:
            carril.entregar({"t": "fin", "motivo": "colgaron"})

    quedan = list(carril.cola._queue)
    ordenes = [m for m in quedan if m.get("t") != "oigo"]
    comprobar("la orden sobrevive al atasco", len(ordenes) == 1,
              f"quedan {len(quedan)} en cola, de ellos {len(ordenes)} orden(es)")
    comprobar("la cola no crece sin freno", len(quedan) <= TOPE_TIEMPO_REAL + 1,
              f"{len(quedan)} en cola con tope {TOPE_TIEMPO_REAL}")
    comprobar("se tiro audio viejo", carril.descartados > 0,
              f"{carril.descartados} paquete(s) de audio tirados")
    puerta.set()
    await asyncio.sleep(0.05)
    await carril.parar()
    return carril


async def uno_malo_no_mata_el_carril() -> None:
    # El `[carril:fragil] ValueError` de la salida es provocado. Si dejara de imprimirse, no se
    # registrarían los fallos.
    print("  (el ValueError de aqui abajo es un fallo provocado a proposito)")
    vistos: list[str] = []

    async def atender(m: dict) -> None:
        vistos.append(m.get("t"))
        if m.get("t") == "malo":
            raise ValueError("mensaje del demonio")

    carril = Carril("frágil", atender)
    carril.arrancar()
    for t in ("uno", "malo", "dos", "tres"):
        carril.entregar({"t": t})
    for _ in range(100):
        if len(vistos) == 4:
            break
        await asyncio.sleep(0.005)
    comprobar("un mensaje que revienta no mata el carril", vistos == ["uno", "malo", "dos", "tres"],
              f"atendidos {vistos}")
    comprobar("y el fallo se cuenta", carril.fallos == 1,
              f"{carril.fallos} fallo(s) contados")
    await carril.parar()


async def main() -> int:
    print("\n  BANCO DE LOS DOS CARRILES")
    print("  " + "-" * 58)
    print(f"  Un chat que tarda {CHAT_LENTO:.0f}s y {PAQUETES} paquetes de audio detras.\n")

    antes = await como_estaba_antes()
    ahora, reparto = await como_esta_ahora()

    print(f"  A) lector que espera : el ultimo audio se atiende a los {antes:.2f}s")
    print(f"  B) dos carriles      : el ultimo audio se atiende a los {ahora:.2f}s\n")

    comprobar("el control reproduce el fallo", antes >= CHAT_LENTO - TIC_DEL_RELOJ,
              f"antes tardaba {antes:.2f}s (>= {CHAT_LENTO - TIC_DEL_RELOJ:.2f}s, "
              f"que son los {CHAT_LENTO:.0f}s menos el tic del reloj; el chat lo tapaba)")
    comprobar("ahora la llamada no espera al chat", 0 <= ahora < 0.3,
              f"ahora tarda {ahora:.3f}s")
    comprobar("la mejora es real y no del reloj", antes > ahora * 5,
              f"{antes:.2f}s frente a {ahora:.3f}s")

    print()
    await cuando_se_ahoga()
    print()
    await uno_malo_no_mata_el_carril()

    print()
    print(reparto.parte())
    await reparto.parar()

    print()
    if fallos:
        print(f"  {len(fallos)} FALLO(S): {', '.join(fallos)}")
        return 1
    print("  Todo en verde: el chat lento ya no deja sorda a la llamada.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
