# -*- coding: utf-8 -*-
"""Prueba el QR de Go: llega a `estado["qr"]` como PNG en data-URL.

El QR pasa por `/qr`, Python y la pestaña: romper uno deja un hueco gris.
"""
import os
import subprocess
import sys
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.chdir(RAIZ)
sys.path.insert(0, RAIZ)

MOTOR = os.path.join(RAIZ, "modulos", "whatsapp", "servidor")
# La URL sale del `.env`, no es fija: si el módulo cambia de puerto, el banco
# lo sigue igual que Atlas.
from modulos.whatsapp.rutas import leer_del_env  # noqa: E402
from modulos.whatsapp.pruebas import motor_de_prueba  # noqa: E402
URL = leer_del_env("ATLAS_WHATSAPP_URL").rstrip("/")


class GuiFalsa:
    agent_loop = None
    def __getattr__(self, n):
        return lambda *a, **k: None


def main():
    from modulos.whatsapp.router import RouterDeWhatsApp

    # Se reutiliza el módulo que ya esté en marcha: levantar otro sobre el mismo
    # `meow.db` corrompe la sesión de WhatsApp. Ver `motor_de_prueba.py`.
    print("1) consiguiendo un modulo vivo...")
    p, temporal, saltar = motor_de_prueba.levantar(URL)
    if saltar:
        print("   " + saltar)
        return 0
    try:
        print(f"   modulo vivo en {URL}")

        # Solo se prueba con el número desvinculado: con sesión no hay QR, sino `listo`, y la
        # prueba daría mal.
        if motor_de_prueba.estado(URL).get("vinculado"):
            print("   se salta: hay un numero vinculado, y con sesion no hay QR.")
            print("   (para probarlo: Desvincular numero en la pestana, y repetir)")
            return 0

        print("2) pegando la URL en el router (lo que hace el boton Guardar)...")
        r = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
        r.gui = GuiFalsa(); r.puente = None; r.estado = {}; r._sync_termino_en = None
        r.seguir_el_motor(URL)

        print("3) esperando a que el QR aparezca en el estado de la pestaña...")
        hasta = time.monotonic() + 40
        while time.monotonic() < hasta:
            if r.estado.get("status") == "qr_pending" and r.estado.get("qr"):
                break
            if r.estado.get("status") == "error":
                print("   " + str(r.estado.get("error"))); break
            time.sleep(0.5)

        qr = r.estado.get("qr") or ""
        ok = r.estado.get("status") == "qr_pending" and qr.startswith("data:image/png;base64,")
        print()
        print("=" * 62)
        print(f"  status en la pestaña : {r.estado.get('status')}")
        print(f"  qr es una imagen     : {qr[:40]}{'...' if qr else '(vacio)'}")
        print(f"  tamaño del PNG       : {len(qr)} caracteres")
        print("=" * 62)
        print(f"  RESULTADO: {'OK -- el QR de Go sale DENTRO de ATLAS' if ok else 'MAL'}")
        return 0 if ok else 1
    finally:
        try:
            r.seguir_el_motor("")  # Detiene el hilo que sigue al motor.
        except Exception:
            pass
        motor_de_prueba.recoger(p, temporal)
        print("  (modulo parado)" if p else "  (el modulo era de antes; se deja)")


raise SystemExit(main())
