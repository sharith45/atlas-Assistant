# -*- coding: utf-8 -*-
"""Comprueba que un lector viejo no desengancha al nuevo y que el canal se reengancha solo.

Uso: python -m modulos.whatsapp.pruebas.canal_se_reengancha
"""
from __future__ import annotations

import asyncio
import os
import sys
import types

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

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
            print(f"         {detalle}")


class CanalFalso:
    """Un WebSocket que entrega lo que se le diga y despues se cae."""

    def __init__(self, nombre: str, mensajes=(), muere_con=None):
        self.nombre = nombre
        self._mensajes = list(mensajes)
        self._muere_con = muere_con
        self.cerrado = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._mensajes:
            return self._mensajes.pop(0)
        await asyncio.sleep(0)
        if self._muere_con is not None:
            raise self._muere_con
        raise StopAsyncIteration

    async def close(self):
        self.cerrado = True

    def __repr__(self):
        return f"<canal {self.nombre}>"


def _motor():
    """Un MotorDeLlamadas de verdad, sin arrancar nada."""
    from modulos.whatsapp.motor_llamadas import MotorDeLlamadas
    m = MotorDeLlamadas.__new__(MotorDeLlamadas)
    m._canal = None
    m.proceso = None
    m.encendido = False
    m._tareas = []
    m._reparto = None
    m.numero = ""
    m.motivo_del_fallo = ""
    m._montar_carriles = lambda listo: None
    m._repartir = lambda mensaje: None
    return m


def caso_no_le_roba_el_canal_al_nuevo():
    print("\n1) UN LECTOR VIEJO QUE MUERE TARDE")
    print("   Es lo que paso el 26/08: la conexion vieja murio con 1008 y, al")
    print("   morir, borro la nueva -- que estaba sana.")

    async def prueba():
        m = _motor()
        viejo = CanalFalso("viejo", muere_con=RuntimeError("1008 policy violation"))
        nuevo = CanalFalso("nuevo")

        m._canal = viejo
        listo = asyncio.get_running_loop().create_future()
        tarea = asyncio.ensure_future(m._leer_del_canal(listo))
        await asyncio.sleep(0)
        m._canal = nuevo
        m.encendido = True
        await tarea
        return m, nuevo

    m, nuevo = asyncio.run(prueba())
    comprobar("el canal de ahora sigue puesto", m._canal is nuevo, repr(m._canal))
    comprobar("y Atlas sigue pudiendo mandar (encendido)", m.encendido is True)

    # Control: sin la guarda, el finally del lector viejo borra el canal nuevo.
    async def control():
        m = _motor()
        viejo = CanalFalso("viejo", muere_con=RuntimeError("1008"))
        nuevo = CanalFalso("nuevo")
        m._canal = viejo
        canal = m._canal
        try:
            async for _ in canal:
                pass
        except Exception:
            pass
        finally:
            m._canal = nuevo
            m._canal = None
            m.encendido = False
        return m

    m2 = asyncio.run(control())
    comprobar("el control reproduce el fallo: sin la guarda, borra el bueno",
              m2._canal is None and m2.encendido is False,
              "Atlas recibia pero no podia mandar nada")


def caso_se_reengancha():
    print("\n2) SI EL CANAL SE CAE, SE VUELVE A ENGANCHAR")
    print("   Antes no: la tarea terminaba y nadie la relanzaba.")

    async def prueba():
        from modulos.whatsapp import motor_llamadas as ml
        m = _motor()
        abiertos = []

        async def connect_falso(destino, **kw):
            c = CanalFalso(f"reenganche-{len(abiertos)}")
            abiertos.append((destino, kw, c))
            if len(abiertos) == 1:
                c._muere_con = RuntimeError("se cayo otra vez")
            return c

        falso = types.ModuleType("websockets")
        falso.connect = connect_falso
        sys.modules["websockets"] = falso

        # Las esperas reales son de segundos; aquí se acortan.
        antes = ml.MotorDeLlamadas.ESPERAS_PARA_REENGANCHAR
        ml.MotorDeLlamadas.ESPERAS_PARA_REENGANCHAR = (0.01,)
        try:
            m._canal = CanalFalso("primero", muere_con=RuntimeError("1008"))
            listo = asyncio.get_running_loop().create_future()
            tarea = asyncio.ensure_future(
                m._vivir_en_el_canal("ws://127.0.0.1:8790/canal", listo))
            await asyncio.sleep(0.25)
            tarea.cancel()
            try:
                await tarea
            except asyncio.CancelledError:
                pass
            return abiertos
        finally:
            ml.MotorDeLlamadas.ESPERAS_PARA_REENGANCHAR = antes
            sys.modules.pop("websockets", None)

    abiertos = asyncio.run(prueba())
    comprobar("tras caerse, vuelve a abrir el canal",
              len(abiertos) >= 1, f"{len(abiertos)} reenganche(s)")
    comprobar("y sigue insistiendo si el siguiente tambien se cae",
              len(abiertos) >= 2, f"{len(abiertos)} intento(s)")
    if abiertos:
        destino, kw, _ = abiertos[0]
        comprobar("reengancha al mismo sitio", destino.endswith("/canal"), destino)
        comprobar("con el latido puesto a mano",
                  kw.get("ping_interval") == 20 and kw.get("ping_timeout") == 20,
                  f"ping_interval={kw.get('ping_interval')} ping_timeout={kw.get('ping_timeout')}")


def caso_apagar_lo_para():
    print("\n3) Y QUE `apagar()` LO PARE (si no, no se puede cerrar Atlas)")

    async def prueba():
        from modulos.whatsapp import motor_llamadas as ml
        m = _motor()

        async def connect_falso(destino, **kw):
            return CanalFalso("siempre-vivo")

        falso = types.ModuleType("websockets")
        falso.connect = connect_falso
        sys.modules["websockets"] = falso
        antes = ml.MotorDeLlamadas.ESPERAS_PARA_REENGANCHAR
        ml.MotorDeLlamadas.ESPERAS_PARA_REENGANCHAR = (0.01,)
        try:
            m._canal = CanalFalso("primero", muere_con=RuntimeError("1008"))
            listo = asyncio.get_running_loop().create_future()
            tarea = asyncio.ensure_future(
                m._vivir_en_el_canal("ws://x/canal", listo))
            m._tareas.append(tarea)
            await asyncio.sleep(0.05)
            for t in m._tareas:
                t.cancel()
            await asyncio.sleep(0.05)
            return tarea
        finally:
            ml.MotorDeLlamadas.ESPERAS_PARA_REENGANCHAR = antes
            sys.modules.pop("websockets", None)

    tarea = asyncio.run(prueba())
    comprobar("cancelar la tarea para el reenganche",
              tarea.cancelled() or tarea.done(),
              "si no, Atlas no podria cerrarse")


def caso_la_espera_crece():
    """La espera solo se reinicia si la conexión aguanta SEGUNDOS_PARA_DARLA_POR_BUENA. Si se
    reiniciara al conectar, un motor que tira cada conexión nueva impediría que la espera
    creciera.
    """
    print("\n4) UNA CONEXION QUE SE CAE AL INSTANTE NO REINICIA LA ESPERA")

    async def prueba():
        from modulos.whatsapp import motor_llamadas as ml
        m = _motor()
        esperas = []

        async def connect_falso(destino, **kw):
            # Acepta la conexión y la cierra en el acto, como hace el motor si otra cabeza tiene el
            # canal.
            return CanalFalso("rebotado", muere_con=RuntimeError("1008"))

        falso = types.ModuleType("websockets")
        falso.connect = connect_falso
        sys.modules["websockets"] = falso

        dormir = asyncio.sleep

        async def apuntar_la_espera(seg, *a, **kw):
            esperas.append(seg)
            return await dormir(0, *a, **kw)

        antes_esp = ml.MotorDeLlamadas.ESPERAS_PARA_REENGANCHAR
        antes_sleep = ml.asyncio.sleep
        ml.MotorDeLlamadas.ESPERAS_PARA_REENGANCHAR = (1, 2, 4, 8)
        ml.asyncio.sleep = apuntar_la_espera
        try:
            m._canal = CanalFalso("primero", muere_con=RuntimeError("1008"))
            listo = asyncio.get_running_loop().create_future()
            tarea = asyncio.ensure_future(m._vivir_en_el_canal("ws://x/canal", listo))
            await dormir(0.15)
            tarea.cancel()
            try:
                await tarea
            except asyncio.CancelledError:
                pass
            return esperas
        finally:
            ml.MotorDeLlamadas.ESPERAS_PARA_REENGANCHAR = antes_esp
            ml.asyncio.sleep = antes_sleep
            sys.modules.pop("websockets", None)

    esperas = asyncio.run(prueba())
    comprobar("hubo varios reintentos", len(esperas) >= 4, f"{len(esperas)}")
    comprobar("y la espera CRECE en vez de quedarse plana",
              len(esperas) >= 4 and esperas[3] > esperas[0],
              f"esperas: {esperas[:6]}")
    comprobar("hasta llegar al tope, sin pasarse",
              max(esperas) <= 8 if esperas else False,
              f"maxima {max(esperas) if esperas else '-'} (tope 8 en esta prueba)")


def main() -> int:
    print("=" * 70)
    print("EL CANAL CON EL MODULO: QUE NO SE LO ROBEN, Y QUE VUELVA")
    print("=" * 70)
    caso_no_le_roba_el_canal_al_nuevo()
    caso_se_reengancha()
    caso_apagar_lo_para()
    caso_la_espera_crece()
    print()
    print("=" * 70)
    if mal:
        print(f"  {mal} MAL de {bien + mal}")
        return 1
    print(f"  todo bien ({bien} comprobaciones)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
