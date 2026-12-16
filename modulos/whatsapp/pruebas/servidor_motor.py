# -*- coding: utf-8 -*-
"""Comprueba el motor de WhatsApp como servidor: endpoints, entrega al conectar y órdenes.

Si hay un motor corriendo, mirar `/salud` antes de lanzar otro.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.error
import urllib.request

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(AQUI))))
MOTOR = os.path.join(os.path.dirname(AQUI), "servidor")
URL = os.environ.get("ATLAS_WHATSAPP_URL", "http://127.0.0.1:8790")


def pedir(ruta: str, plazo: float = 5.0):
    with urllib.request.urlopen(f"{URL}{ruta}", timeout=plazo) as r:
        return json.load(r)


def vivo() -> bool:
    try:
        return bool(pedir("/salud", 1.5).get("ok"))
    except Exception:
        return False


def arrancar():
    """Devuelve (proceso, temporal, motivo_para_saltar). Reutiliza el motor en marcha; si no hay,
    compila uno temporal.

    Nunca dos procesos sobre el mismo `meow.db`: corrompen la sesión de WhatsApp.
    """
    from modulos.whatsapp.pruebas import motor_de_prueba
    return motor_de_prueba.levantar(URL)


async def probar() -> list[tuple[str, bool, str]]:
    import websockets

    salud = pedir("/salud")
    estado = pedir("/estado")
    qr = pedir("/qr")
    endpoints = bool(salud.get("ok")) and "vinculado" in estado and "qr" in qr

    # `conectado` (`wa.IsConnected()`) debe ser booleano: None no dice ni sí ni no.
    # `vinculado` es la sesión en disco; no indica si el socket vive.
    tiene_cable = isinstance(estado.get("conectado"), bool)
    print(f"[1] /salud, /estado, /qr contestan · vinculado={estado.get('vinculado')}"
          f" · conectado={estado.get('conectado')}")

    # Pregunta antes de engancharse. Si ya hay una cabeza en el canal
    # (`cabeza_enganchada`), no se engancha: le quitaría el canal a una llamada en curso.
    if estado.get("cabeza_enganchada"):
        print("\n  [ .. ] ya hay una cabeza en el canal: hay una ATLAS abierta.")
        print("         Este banco NO se engancha -- le quitaría el canal a una")
        print("         llamada que puede estar en curso. Cierra Atlas y repite.\n")
        return [("el motor contesta por HTTP", endpoints,
                 f"vinculado={estado.get('vinculado')}"),
                ("`/estado` dice tambien si el CABLE esta vivo, no solo la sesion",
                 tiene_cable, f"conectado={estado.get('conectado')!r}")]

    recibidos = []
    # El motor acepta una sola cabeza en el canal; si otra Atlas abierta la tiene, este banco se
    # salta.
    try:
        async with websockets.connect(f"{URL.replace('http', 'ws')}/canal") as ws:
            try:
                while True:
                    recibidos.append(json.loads(
                        await asyncio.wait_for(ws.recv(), timeout=2.0)))
            except asyncio.TimeoutError:
                pass

            # Los mensajes de llamadas traen `t`; los de chats, `type`. Hay que mirar ambos.
            tipos = [m.get("t") or m.get("type") for m in recibidos]
            print(f"[2] al engancharse llegaron: {tipos or 'nada'}")

            con = pedir("/estado")["cabeza_enganchada"]
            print(f"[3] el servidor ve la cabeza: {con}")

            await ws.send(json.dumps({"t": "calentar"}))
            await asyncio.sleep(0.4)
            sigue = pedir("/estado")["cabeza_enganchada"]
    except Exception as e:
        if "1008" in str(e) or "otra cabeza" in str(e):
            print("\n  [ .. ] hay una ATLAS abierta y se reenganchó al canal antes de")
            print("         que este banco pudiera leerlo. Eso NO es un fallo: es la")
            print("         reconexión haciendo su trabajo. Cierra Atlas y repite.\n")
            return [("el motor contesta por HTTP", endpoints,
                     f"vinculado={estado.get('vinculado')}"),
                    ("`/estado` dice tambien si el CABLE esta vivo, no solo la sesion",
                     tiene_cable, f"conectado={estado.get('conectado')!r}")]
        raise

    await asyncio.sleep(0.6)
    sin = pedir("/estado")["cabeza_enganchada"]
    print(f"[4] tras cerrar el canal: {sin}")

    # Sin sesión vinculada, el motor responde `qr`, no `listo`. Es lo esperado, no un fallo.
    vinculado = bool(estado.get("vinculado"))
    esperado = "listo" if vinculado else "qr"
    return [
        ("los endpoints HTTP contestan", endpoints, f"vinculado={vinculado}"),
        ("`/estado` dice tambien si el CABLE esta vivo, no solo la sesion",
         tiene_cable, f"conectado={estado.get('conectado')!r}"),
        (f"lo emitido antes de conectar se entrega (se espera `{esperado}`)",
         esperado in tipos, f"llegó {tipos}"),
        ("se detecta que hay cabeza", con and sigue, f"{con} y sigue {sigue}"),
        ("y se detecta cuando se va", not sin, f"quedó en {sin}"),
    ]



async def probar_el_cliente() -> list:
    """Comprueba que MotorDeLlamadas se engancha por la URL usando solo la interfaz pública."""
    os.environ["ATLAS_WHATSAPP_URL"] = URL
    import importlib
    from modulos.whatsapp import motor_llamadas as ml
    importlib.reload(ml)          # la URL se lee al importar

    recibidos = []

    async def anotar(m):
        recibidos.append(m)

    # Sin sesión vinculada, `encender_motor_de_llamadas` no puede devolver True: espera un `listo`
    # que solo llega al escanear el QR.
    import json as _json
    import urllib.request as _url
    with _url.urlopen(URL + "/estado", timeout=3) as _r:
        _estado = _json.load(_r)
    hay_sesion = bool(_estado.get("vinculado"))

    # Si ya hay una cabeza en el canal no se prueba el enganche: un MotorDeLlamadas nuevo le
    # quitaría el canal a la Atlas abierta.
    if _estado.get("cabeza_enganchada"):
        print("[5] ya hay una cabeza en el canal (una ATLAS abierta):")
        print("    no se prueba el enganche -- le quitaria el canal a una")
        print("    llamada que puede estar en curso.")
        return [("el motor contesta aunque haya otra cabeza", True,
                 "no se le toca el canal")]
    if not hay_sesion:
        print("[5] el motor NO tiene sesion (esta esperando a que escaneen el QR):")
        print("    no se puede probar el enganche completo hasta que se vincule.")
        return [("el motor contesta aunque no este vinculado", True,
                 "sirve /salud y /estado, y manda su QR")]

    motor = ml.MotorDeLlamadas(al_mensaje=anotar)
    ok = await motor.encender_motor_de_llamadas()
    print(f"[5] encendió={ok} · número={motor.numero or 'ninguno'}")
    con_canal = motor._canal is not None
    if ok:
        await motor.orden_al_motor({"t": "callar"})
        await asyncio.sleep(0.4)
    sigue = motor.encendido
    await motor.apagar()
    print(f"[6] tras apagar, canal={motor._canal}")

    return [
        ("MotorDeLlamadas se engancha por la URL", ok, f"número={motor.numero or 'ninguno'}"),
        ("y abre el canal", con_canal, "canal abierto"),
        ("las órdenes no lo tumban", sigue, f"encendido={sigue}"),
        ("apagar suelta el canal", motor._canal is None, "canal a None"),
    ]



async def probar_el_listo_tardio() -> list:
    """Comprueba que un `listo` que llega tras el plazo se recoge igual: el plazo avisa, no mata el
    arranque.
    """
    import asyncio as _a
    from modulos.whatsapp import motor_llamadas as ml

    motor = ml.MotorDeLlamadas()
    caducado = _a.get_running_loop().create_future()
    caducado.cancel()          # como si el plazo ya hubiera saltado
    antes = motor.encendido

    await motor._del_motor({"t": "listo", "numero": "573000000000:1@x"}, caducado)

    print(f"[7] tras un `listo` tardio: encendido {antes} -> {motor.encendido} "
          f"numero={motor.numero or 'ninguno'}")
    return [
        ("un `listo` tardio enciende el motor igual", motor.encendido,
         "encendido=%s" % motor.encendido),
        ("y se queda con el numero", bool(motor.numero),
         motor.numero or "sin numero"),
    ]


def main() -> int:
    print("=" * 64)
    print(f"  EL MOTOR COMO SERVIDOR  ({URL})")
    print("=" * 64)
    p, temporal, saltar = arrancar()
    if saltar or not vivo():
        print("  " + (saltar or "se salta: no hay motor al que preguntar"))
        return 0
    try:
        pruebas = asyncio.run(probar())
        pruebas += asyncio.run(probar_el_cliente())
        pruebas += asyncio.run(probar_el_listo_tardio())
    finally:
        from modulos.whatsapp.pruebas import motor_de_prueba
        motor_de_prueba.recoger(p, temporal)
        if p is not None:
            print("  (el motor que arranco esta prueba se ha parado)")

    print("\n" + "=" * 64)
    mal = 0
    for que, ok, det in pruebas:
        mal += (not ok)
        print(f"  {'OK ' if ok else 'MAL'}  {que}\n         {det}")
    print("=" * 64)
    print(f"  {len(pruebas)-mal}/{len(pruebas)} bien")
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(main())
