# -*- coding: utf-8 -*-
"""Banco del mute: Atlas se entera del mute y no habla por ello.

El mute llega por `mute_v2`, no por el nivel de audio. El motor es un doble.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))

from modulos.whatsapp import almacen                          # noqa: E402
from modulos.whatsapp.router import RouterDeWhatsApp          # noqa: E402

MODULO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHAT = None
for cid in (almacen.chats() or {}):
    if len(almacen.historial(cid) or []) >= 2:
        CHAT = cid
        break
NOMBRE = almacen.nombre_de(CHAT) or "contacto"

if CHAT is None:
    print("  se salta: la libreta local no tiene ninguna conversación con la que "
          "montar una llamada.")
    raise SystemExit(0)


class MotorFalso:
    encendido = True

    def __init__(self):
        self.ordenes = []

    async def orden_al_motor(self, m):
        self.ordenes.append(m)
        return True

    async def encender_motor_de_llamadas(self):
        return True


class PuenteFalso:
    def __init__(self):
        self.ordenes = []

    async def orden_al_motor(self, m):
        self.ordenes.append(m)
        return True


class GuiFalsa:
    def __init__(self, bucle):
        self.agent_loop = bucle


async def main() -> int:
    bucle = asyncio.get_running_loop()
    r = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
    r.gui = GuiFalsa(bucle)
    r.puente = PuenteFalso()
    r.motor_llamadas = MotorFalso()
    r.estado = {"self_chat": "", "phone": "573000009999"}

    r._ev_call_ringing({"chat": CHAT, "es_video": False, "call_id": "MUTE1"})
    at = getattr(r, "_atendedora", None)
    if at is None:
        print("  se salta: el router no montó la atendedora")
        return 0
    r._ev_call_engine({"payload": {"t": "entra", "callId": "MUTE1",
                                   "de": CHAT, "nombre": NOMBRE}})
    await asyncio.sleep(0.05)

    turnos_antes = len(at.cerebro.turnos)
    ordenes_antes = len(r.motor_llamadas.ordenes)

    r._ev_call_engine({"payload": {"t": "mute", "callId": "MUTE1", "mudo": True}})
    await asyncio.sleep(0.05)
    lo_sabe = getattr(at, "otro_en_mute", None) is True
    tras_cerrar = list(at.cerebro.turnos)
    llego = (len(tras_cerrar) == turnos_antes + 1
             and "CERRADO" in str(tras_cerrar[-1].get("content", "")))

    # WhatsApp repite el mute: se espera un solo aviso en la conversación, no uno por repetición.
    for _ in range(4):
        r._ev_call_engine({"payload": {"t": "mute", "callId": "MUTE1", "mudo": True}})
    await asyncio.sleep(0.05)
    sin_duplicar = len(at.cerebro.turnos) == len(tras_cerrar)

    # Comprueba que no se ha hablado: ni `decir` por el motor ni por el puente.
    callada = (len(r.motor_llamadas.ordenes) == ordenes_antes
               and not [o for o in r.puente.ordenes if o.get("t") == "decir"])

    r._ev_call_engine({"payload": {"t": "mute", "callId": "MUTE1", "mudo": False}})
    await asyncio.sleep(0.05)
    abierto = getattr(at, "otro_en_mute", None)
    se_deshace = (abierto is False
                  and len(at.cerebro.turnos) == len(tras_cerrar) + 1)

    # Otra llamada, otro micrófono: el mute de la anterior no se arrastra a la nueva.
    r._ev_call_engine({"payload": {"t": "mute", "callId": "MUTE1", "mudo": True}})
    await asyncio.sleep(0.05)
    r._ev_call_engine({"payload": {"t": "entra", "callId": "MUTE2",
                                   "de": CHAT, "nombre": "otra persona"}})
    await asyncio.sleep(0.05)
    ahora = getattr(r, "_atendedora", None)
    nueva = ahora is not at
    reiniciado = getattr(ahora, "otro_en_mute", None)
    se_reinicia = reiniciado is False

    # Comprueba que el motor de Go emite `mute`.
    _go = open(os.path.join(MODULO, "servidor", "atlas", "main.go"),
               encoding="utf-8").read()
    go_lo_manda = "c.OnMuteState(" in _go and '"t": "mute"' in _go

    pruebas = [
        ("el motor de Go engancha OnMuteState y emite `mute`",
         go_lo_manda, "main.go · c.OnMuteState -> t:mute"),
        ("la atendedora se entera de que cerró el micrófono",
         lo_sabe, f"otro_en_mute={getattr(at, 'otro_en_mute', None)}"),
        ("y el dato LLEGA a la conversación de la llamada",
         llego, str(tras_cerrar[-1].get("content", ""))[:70] if tras_cerrar else "(nada)"),
        ("el mismo estado repetido no duplica la nota",
         sin_duplicar, f"{len(at.cerebro.turnos)} turno(s), no {turnos_antes + 5}"),
        ("y Atlas NO se pone a hablar por un mute",
         callada, f"{len(r.motor_llamadas.ordenes) - ordenes_antes} orden(es) al motor"),
        ("al abrirlo otra vez, se deshace y queda constancia",
         se_deshace, f"otro_en_mute={abierto} y una nota mas"),
        ("una llamada nueva empieza sin el mute de la anterior",
         se_reinicia, f"otro_en_mute={reiniciado}"
         + (" (y es otra atendedora)" if nueva else " (la misma atendedora)")),
    ]

    print("=" * 68)
    mal = 0
    for que, ok, det in pruebas:
        mal += (not ok)
        print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + str(det))
    print("=" * 68)
    print(f"  {len(pruebas) - mal}/{len(pruebas)} bien")
    return 1 if mal else 0


raise SystemExit(asyncio.run(main()))
