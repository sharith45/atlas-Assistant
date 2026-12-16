# -*- coding: utf-8 -*-
"""Comprueba que conectar() abre el canal y que el puente recibe el motor real.

Uso: python -m modulos.whatsapp.pruebas.canal
"""
import ast
import asyncio
import io
import os
import sys
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, RAIZ)

from modulos.whatsapp import motor_llamadas as _motor_mod   # noqa: E402
from modulos.whatsapp.pruebas import conversacion as _conversa  # noqa: E402
from modulos.whatsapp.router import RouterDeWhatsApp        # noqa: E402

# El fuente que se lee está en el módulo, un nivel por encima de `pruebas/`.
MODULO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUENTE = os.path.join(MODULO, "router.py")


class MotorFalso:
    """Doble de `MotorDeLlamadas` que no abre ningún WebSocket."""

    creados = []

    def __init__(self, al_mensaje=None):
        self.al_mensaje = al_mensaje
        self.encendido = False
        self.motivo_del_fallo = ""
        self.url = "http://127.0.0.1:8790"
        self.encendidas = 0
        MotorFalso.creados.append(self)

    async def encender_motor_de_llamadas(self):
        self.encendidas += 1
        self.encendido = True
        return True


class GuiFalsa:
    def __init__(self, bucle):
        self.agent_loop = bucle

    def schedule_whatsapp_view_update(self, ms=0):
        pass


async def main():
    pruebas = []
    bucle = asyncio.get_running_loop()

    # Sustituye MotorDeLlamadas por el doble en el módulo desde el que conectar() lo importa.
    verdadero = _motor_mod.MotorDeLlamadas
    _motor_mod.MotorDeLlamadas = MotorFalso

    r = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
    r.gui = GuiFalsa(bucle)
    r.puente = None
    r.motor_llamadas = None
    sondeos = []
    r.seguir_el_motor = lambda url: sondeos.append(url)

    r.conectar()
    # `conectar` programa la apertura en el bucle; se le da un turno.
    await asyncio.sleep(0.05)
    _motor_mod.MotorDeLlamadas = verdadero

    pruebas.append(("conectar() crea el motor",
                    r.motor_llamadas is not None,
                    type(r.motor_llamadas).__name__))

    pruebas.append(("el puente recibe el motor, no None",
                    getattr(r.puente, "motor", None) is r.motor_llamadas,
                    repr(getattr(r.puente, "motor", None))[:40]))

    abierto = getattr(r.motor_llamadas, "encendidas", 0)
    pruebas.append(("conectar() abre el canal sin esperar un evento",
                    abierto == 1, f"{abierto} vez/veces"))

    # El sondeo de /estado sigue activo: es lo que pinta el QR.
    pruebas.append(("y sigue sondeando /estado para el QR",
                    len(sondeos) == 1, " · ".join(sondeos) or "ninguno"))

    r.conectar()
    await asyncio.sleep(0.05)
    pruebas.append(("volver a conectar no duplica el motor",
                    len(MotorFalso.creados) == 1,
                    f"{len(MotorFalso.creados)} motor(es)"))

    # Comprueba en el fuente que conectar() llama a _engancharse_al_modulo: un test de
    # comportamiento no ve si se quita esa llamada.
    fuente = io.open(FUENTE, encoding="utf-8").read()
    trozo = fuente[fuente.index("def conectar(self)"):]
    trozo = trozo[:trozo.index("\n    async def _engancharse_al_modulo")]
    pruebas.append(("`conectar` abre el canal por su cuenta (en el fuente)",
                    "_engancharse_al_modulo" in trozo,
                    "lo llama" if "_engancharse_al_modulo" in trozo else "NO LO LLAMA"))

    # avisarDelEstado debe mandar también el status de los chats: sin él no llegan self_chat ni
    # own_lid.
    go = os.path.join(os.path.dirname(FUENTE), "servidor", "whatsapp", "servidor.go")
    try:
        cuerpo = io.open(go, encoding="utf-8").read()
        trozo = cuerpo[cuerpo.index("func (s *Servidor) avisarDelEstado"):]
        trozo = trozo[:trozo.index(chr(10) + "func ")]
        dos = ('"t": "listo"' in trozo) and ('"type": "status"' in trozo)
        detalle = "los dos" if dos else "SOLO EL DE LLAMADAS"
    except Exception as e:
        dos, detalle = False, f"no pude leer servidor.go: {e}"
    pruebas.append(("la foto del enganche manda `listo` Y `status`", dos, detalle))

    # Un solo sitio abre el canal con el motor: cada conexión nueva echa a la anterior (1008), así
    # que dos aperturas se alimentan en bucle.
    arbol = ast.parse(fuente)
    duenos = sum(
        1 for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call)
        and isinstance(nodo.func, ast.Attribute)
        and nodo.func.attr == "encender_motor_de_llamadas")
    pruebas.append(("un solo sitio abre el canal en router.py",
                    duenos == 1, f"{duenos} sitio(s)"))

    # `conectado` sale de wa.IsConnected(), del socket vivo; `vinculado` viene de meow.db y solo
    # indica que hay sesión guardada.
    try:
        vivo = io.open(go, encoding="utf-8").read()
        foto = vivo[vivo.index("func (s *Servidor) foto()"):]
        foto = foto[:foto.index(chr(10) + "}")]
        fila = [l for l in foto.splitlines() if '"conectado"' in l]
        cable = bool(fila) and "s.Conectado" in fila[0]
        detalle = fila[0].strip() if fila else "`foto()` ya no publica `conectado`"
    except Exception as e:
        cable, detalle = False, f"no pude leer servidor.go: {e}"
    pruebas.append(("la foto del motor publica el CABLE, no solo la sesion",
                    cable, detalle))

    # Cubre `_es_mensaje_antiguo_admin`: un encargo de hace nueve minutos no es historial,
    # aunque pase el tope de ATLAS_MINUTOS_IMAGEN_RECIENTE (.env).
    with _conversa._LibretaDePrueba():
        armazon = _conversa._armazon_admin()
        # El arranque cuenta como hace media hora: un encargo posterior no es historial aunque
        # tarde.
        armazon._arranque = time.time() - 1800.0
        encargo = {"chat": _conversa.CHAT, "message_id": "TARDE-9M",
                   "text": "marcame en el mapa los restaurantes cerca de mi",
                   "timestamp": time.time() - 540.0, "is_self_chat": True}
        historial = armazon._es_mensaje_antiguo_admin(encargo)
        # El predicado decide, pero lo que se puede perder es el turno.
        armazon._al_canal_admin(dict(encargo))
        turnos = list(armazon.gui.input_queue.turnos)
    llego = bool(turnos) and "restaurantes cerca de mi" in turnos[0]
    pruebas.append(("un encargo del dueno que tardo nueve minutos no es historial",
                    (not historial) and llego,
                    f"historial={historial} turnos={len(turnos)}"))

    print("=" * 66)
    mal = 0
    for que, ok, det in pruebas:
        mal += (not ok)
        print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + det)
    print("=" * 66)
    print("  " + str(len(pruebas) - mal) + "/" + str(len(pruebas)) + " bien")
    return 1 if mal else 0


raise SystemExit(asyncio.run(main()))
