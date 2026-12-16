# -*- coding: utf-8 -*-
"""Comprueba que el puente de Go sirve lo que pide el resto de ATLAS.

Los métodos se leen de los ficheros que llaman al puente: un hueco no falla al arrancar.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
# Los fuentes que se leen están en MODULO, no junto a este fichero.
MODULO = os.path.dirname(AQUI)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(AQUI))))

from modulos.whatsapp.puente_go import PuenteSobreElMotor           # noqa: E402

QUIEN_LLAMA = ("router.py", "agente.py", "almacen.py", "avisos.py")


class MotorFalso:
    def __init__(self):
        self.ordenes = []
        self.encendido = True

    async def orden_al_motor(self, m):
        # Devuelve True si la orden salió: con None parecería que no salió.
        self.ordenes.append(m)
        return True


def lo_que_se_le_pide() -> set[str]:
    """Devuelve los métodos que el código llama sobre el puente, leídos del fuente.

    Se deduce del código: una lista a mano se queda vieja y la prueba pasaría con el sistema
    roto.
    """
    pedidos: set[str] = set()
    for nombre in QUIEN_LLAMA:
        ruta = os.path.join(MODULO, nombre)
        if not os.path.isfile(ruta):
            continue
        with open(ruta, encoding="utf-8") as f:
            texto = f.read()
        pedidos.update(re.findall(r"puente\.([a-z_]+)\(", texto))
    # Los llama la GUI, no estos ficheros, pero son del ciclo de vida: sin ellos `conectar()` y
    # `desconectar()` fallan.
    pedidos.update({"start", "stop", "is_running"})
    return pedidos


async def main() -> int:
    pruebas = []

    pedidos = lo_que_se_le_pide()
    faltan = sorted(m for m in pedidos if not hasattr(PuenteSobreElMotor, m))
    pruebas.append((f"el puente sirve los {len(pedidos)} métodos que le piden",
                    not faltan, "faltan: %s" % (faltan or "ninguno")))

    motor = MotorFalso()
    puente = PuenteSobreElMotor(motor)

    async def contestar(ok: bool):
        await asyncio.sleep(0.05)
        pedida = [o for o in motor.ordenes if o.get("type") == "send"][-1]
        puente.atender_acuse({"type": "cmd_result", "id": pedida["id"], "ok": ok})

    asyncio.create_task(contestar(True))
    bien = await puente.send_text("1@s.whatsapp.net", "hola")
    pruebas.append(("send_text dice True cuando el motor confirma", bien is True,
                    f"devolvió {bien}"))

    asyncio.create_task(contestar(False))
    mal = await puente.send_text("1@s.whatsapp.net", "hola")
    pruebas.append(("y False cuando el motor dice que NO pudo", mal is False,
                    f"devolvió {mal}"))

    conid = all("id" in o for o in motor.ordenes if o.get("type") == "send")
    pruebas.append(("los envíos llevan `id` para poder acusarlos", conid,
                    "%d envío(s)" % len([o for o in motor.ordenes if o.get("type") == "send"])))

    await puente.set_typing("1@s.whatsapp.net", True)
    sinid = all("id" not in o for o in motor.ordenes if o.get("type") == "typing")
    pruebas.append(("`typing` va sin acuse, que es un adorno", sinid, "sin id"))

    motor.encendido = False
    apagado = await puente.send_text("1@s.whatsapp.net", "hola")
    pruebas.append(("con el motor apagado devuelve False", apagado is False,
                    f"devolvió {apagado}"))

    # La orden lleva `chat`, `action` e `id`, lo que lee el motor. El True es el acuse; uno falso
    # marcaría a la persona como bloqueada.
    motor.encendido = True

    async def acusar(tipo: str, ok: bool):
        await asyncio.sleep(0.05)
        pedida = [o for o in motor.ordenes if o.get("type") == tipo][-1]
        puente.atender_acuse({"type": "cmd_result", "id": pedida["id"], "ok": ok})

    asyncio.create_task(acusar("block", True))
    bloqueado = await puente.bloquear("573001112233@s.whatsapp.net")
    orden = [o for o in motor.ordenes if o.get("type") == "block"][-1]
    pruebas.append(("bloquear: True con el acuse, y la orden lleva chat, action e id",
                    bloqueado is True and orden.get("chat") == "573001112233@s.whatsapp.net"
                    and orden.get("action") == "block" and "id" in orden,
                    f"devolvió {bloqueado} · orden={orden}"))

    asyncio.create_task(acusar("block", False))
    desbloqueado = await puente.bloquear("573001112233@s.whatsapp.net", bloquear=False)
    orden = [o for o in motor.ordenes if o.get("type") == "block"][-1]
    pruebas.append(("desbloquear: action=unblock, y False si WhatsApp dice que no",
                    desbloqueado is False and orden.get("action") == "unblock",
                    f"devolvió {desbloqueado} · orden={orden}"))

    await puente.pedir_bloqueados()
    lista = [o for o in motor.ordenes if o.get("type") == "get_blocklist"]
    pruebas.append(("`get_blocklist` va sin acuse: contesta con el evento `blocklist`",
                    len(lista) == 1 and "id" not in lista[0], f"{lista}"))

    # Un acuse que no llega no prueba que no saliera: un `False` provocaría un reenvío duplicado.
    from modulos.whatsapp import puente_go as _pg            # noqa: E402


    class _MotorQueNoAcusa:
        """Manda bien, pero el acuse no llega nunca."""

        def __init__(self, salio=True):
            self.encendido = True
            self.mandados = []
            self.salio = salio

        async def orden_al_motor(self, m):
            self.mandados.append(m)
            return self.salio


    async def _mandar(motor):
        _pg.SEGUNDOS_DE_ACUSE = 0.05  # Reduce la espera del acuse para que la prueba no tarde.
        p = _pg.PuenteSobreElMotor(motor)
        return await p.send_text("111@lid", "hola")


    motor_ok = _MotorQueNoAcusa(salio=True)
    sin_acuse = await _mandar(motor_ok)

    motor_mal = _MotorQueNoAcusa(salio=False)
    no_salio = await _mandar(motor_mal)

    pruebas.append(("salió pero sin acuse -> None, NO se reintenta",
                    sin_acuse is None, repr(sin_acuse)))
    pruebas.append(("y se mandó UNA sola vez",
                    len(motor_ok.mandados) == 1, f"{len(motor_ok.mandados)} envío(s)"))
    pruebas.append(("si NO salió del canal -> False, sí se puede reintentar",
                    no_salio is False, repr(no_salio)))

    # Sin acuse, el bloqueo devuelve `None`: la orden salió, pero no se sabe si WhatsApp la aplicó.
    # No envolver en `bool(...)`.
    sin_confirmar = await _pg.PuenteSobreElMotor(_MotorQueNoAcusa(salio=True)).bloquear("111@lid")
    pruebas.append(("bloquear sin acuse -> None: salió, pero no se da por hecho",
                    sin_confirmar is None, repr(sin_confirmar)))

    # El agente debe respetar el `None`: un mensaje que quizá llegó es preferible a
    # uno que seguro llegó dos veces.
    _ag_src = open(os.path.join(MODULO, "agente.py"), encoding="utf-8").read()
    pruebas.append(("el agente NO reintenta lo que ya salió",
                    "if salio is None:" in _ag_src,
                    "mira el None antes de reintentar"))


    print("=" * 64)
    mal_total = 0
    for que, ok, det in pruebas:
        mal_total += (not ok)
        print(f"  {'OK ' if ok else 'MAL'}  {que}\n         {det}")
    print("=" * 64)
    print(f"  {len(pruebas)-mal_total}/{len(pruebas)} bien")
    return 1 if mal_total else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
