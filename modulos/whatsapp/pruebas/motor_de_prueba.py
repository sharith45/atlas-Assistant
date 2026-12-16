# -*- coding: utf-8 -*-
"""Motor de Go real para los bancos de endpoints y QR.
Dos procesos con las mismas credenciales corrompen meow.db.
Nunca `go run`: en Windows su hijo sobrevive.
"""
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request

AQUI = os.path.dirname(os.path.abspath(__file__))
MODULO = os.path.dirname(AQUI)
MOTOR = os.path.join(MODULO, "servidor")


def contesta(url: str, plazo: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/salud", timeout=plazo) as r:
            return bool(json.load(r).get("ok"))
    except Exception:
        return False


def estado(url: str, plazo: float = 2.0) -> dict:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/estado", timeout=plazo) as r:
            return json.load(r)
    except Exception:
        return {}


def asentado(url: str, espera: float = 40.0) -> dict:
    """Espera a que el módulo asiente: número vinculado o QR esperando escaneo.
    `/salud` responde antes; `/estado` marca `vinculado: false` hasta que WhatsApp informa.
    """
    hasta = time.monotonic() + espera
    ultimo = {}
    while time.monotonic() < hasta:
        ultimo = estado(url)
        if ultimo.get("vinculado") or ultimo.get("qr"):
            return ultimo
        time.sleep(0.5)
    return ultimo


def construir() -> tuple:
    """Compila el motor en una carpeta temporal: devuelve (ruta, carpeta_a_borrar), o (None, None)
    sin Go.
    """
    if not shutil.which("go"):
        return None, None
    carpeta = tempfile.mkdtemp(prefix="atlas-motor-")
    destino = os.path.join(carpeta, "motor.exe" if os.name == "nt" else "motor")
    # Mismo paquete que `motor_llamadas._resolver_comando_motor`: `./whatsapp` si existe, si no
    # `./atlas`.
    paquete = "./whatsapp" if os.path.isdir(os.path.join(MOTOR, "whatsapp")) else "./atlas"
    r = subprocess.run(["go", "build", "-o", destino, paquete],
                       cwd=MOTOR, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print("  no compila el motor:\n" + (r.stderr or "")[:400])
        shutil.rmtree(carpeta, ignore_errors=True)
        return None, None
    return destino, carpeta


def levantar(url: str, entorno: dict = None, espera: float = 45.0) -> tuple:
    """Devuelve (proceso, carpeta_temporal, motivo_para_saltar). `proceso` es None si ya había un
    motor vivo: se usa ese y no se mata al terminar.
    """
    if contesta(url):
        print("  (ya había un módulo corriendo; se usa ese)")
        asentado(url)
        return None, None, ""

    binario, carpeta = construir()
    if not binario:
        return None, None, "se salta: hace falta Go para levantar el módulo"

    env = dict(os.environ, ATLAS_WHATSAPP_SERVIDOR="1",
               MOTOR_DATOS=os.path.join(MOTOR, "datos"))
    if entorno:
        env.update(entorno)
    p = subprocess.Popen([binario], cwd=MOTOR, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    hasta = time.monotonic() + espera
    while time.monotonic() < hasta:
        if contesta(url):
            asentado(url, espera=max(10.0, hasta - time.monotonic()))
            return p, carpeta, ""
        if p.poll() is not None:
            shutil.rmtree(carpeta, ignore_errors=True)
            return None, None, "se salta: el módulo se murió al arrancar"
        time.sleep(0.5)
    p.kill()
    shutil.rmtree(carpeta, ignore_errors=True)
    return None, None, f"se salta: el módulo no levantó en {espera:.0f}s"


def recoger(proceso, carpeta) -> None:
    """Matar lo que levantamos nosotros y no dejar el .exe temporal."""
    if proceso is not None:
        try:
            proceso.kill()
            proceso.wait(timeout=10)
        except Exception:
            pass
    if carpeta:
        shutil.rmtree(carpeta, ignore_errors=True)
