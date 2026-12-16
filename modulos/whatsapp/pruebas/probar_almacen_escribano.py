# -*- coding: utf-8 -*-
"""Banco del escribano de la libreta: escritura correcta en disco y rápida.

No toca la libreta real: cambia su carpeta por una temporal.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import statistics
import sys
import tempfile
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from modulos.whatsapp import rutas                          # noqa: E402

CARPETA = tempfile.mkdtemp(prefix="atlas-libreta-")
rutas.almacen_dir = lambda: CARPETA  # Usa una carpeta temporal en lugar de la libreta real.

from modulos.whatsapp import almacen                         # noqa: E402

fallos: list[str] = []


def comprobar(nombre: str, condicion: bool, detalle: str) -> None:
    print(f"  [{'OK  ' if condicion else 'FALLA'}] {nombre}: {detalle}")
    if not condicion:
        fallos.append(nombre)


def leer(nombre: str):
    ruta = os.path.join(CARPETA, nombre)
    if not os.path.isfile(ruta):
        return None
    with open(ruta, "r", encoding="utf-8") as f:
        return json.load(f)


async def main() -> int:
    print("\n  BANCO DEL ESCRIBANO DE LA LIBRETA")
    print("  " + "-" * 58)
    print(f"  Carpeta de pruebas: {CARPETA}\n")

    esc = almacen._escribano()

    datos = {"chat@lid": {"nombre": "Fray 741", "sin_leer": 3,
                          "ultimo": "¿me escuchabas?"}}
    almacen._escribir_json(os.path.join(CARPETA, "prueba.json"), datos)
    comprobar("no bloquea a quien la pide", esc.esperar(3.0), "esperado el vaciado")
    vuelta = leer("prueba.json")
    comprobar("lo escrito se lee igual", vuelta == datos,
              f"{vuelta}")

    raro = {"a": "ñandú çedilla — “comillas” 🙂", "b": ["á", "é", "í"]}
    almacen._escribir_json(os.path.join(CARPETA, "raro.json"), raro, legible=False)
    esc.esperar(3.0)
    comprobar("compacto no rompe tildes ni emoji", leer("raro.json") == raro,
              repr(leer("raro.json"))[:70])
    tam_compacto = os.path.getsize(os.path.join(CARPETA, "raro.json"))
    almacen._escribir_json(os.path.join(CARPETA, "raro2.json"), raro, legible=True)
    esc.esperar(3.0)
    tam_legible = os.path.getsize(os.path.join(CARPETA, "raro2.json"))
    comprobar("compacto ocupa menos", tam_compacto < tam_legible,
              f"{tam_compacto} B compacto frente a {tam_legible} B con sangrias")

    # Cincuenta guardados seguidos: gana el último.
    antes_escritas = esc.escritas
    ruta_rafaga = os.path.join(CARPETA, "rafaga.json")
    for i in range(50):
        almacen._escribir_json(ruta_rafaga, {"vuelta": i}, legible=False)
    comprobar("la rafaga no espera", esc.esperar(5.0), "vaciada")
    final = leer("rafaga.json")
    escrituras = esc.escritas - antes_escritas
    comprobar("gana la ultima version", final == {"vuelta": 49}, f"{final}")
    comprobar("50 peticiones NO son 50 escrituras", escrituras < 50,
              f"{escrituras} escrituras de disco para 50 peticiones")

    real = os.path.join(RAIZ, "modulos", "whatsapp", "datos", "almacen", "chats.json")
    if os.path.isfile(real):
        with open(real, "r", encoding="utf-8") as f:
            gordo = json.load(f)
        destino = os.path.join(CARPETA, "gordo.json")

        # Mediana de varias pasadas, para que un pico del sistema no falsee la medida.
        def _como_antes():
            texto = json.dumps(gordo, ensure_ascii=False, indent=2)
            tmp = os.path.join(CARPETA, "viejo.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(texto)
            os.replace(tmp, os.path.join(CARPETA, "viejo.json"))

        def _como_ahora():
            almacen._escribir_json(destino, gordo, legible=False)

        antes_ms, ahora_ms = [], []
        for _ in range(5):
            t0 = time.perf_counter()
            _como_antes()
            antes_ms.append((time.perf_counter() - t0) * 1000)
            await asyncio.sleep(0.02)
            t0 = time.perf_counter()
            _como_ahora()
            ahora_ms.append((time.perf_counter() - t0) * 1000)
            await asyncio.sleep(0.02)
        esc.esperar(10.0)

        med_antes = statistics.median(antes_ms)
        med_ahora = statistics.median(ahora_ms)
        print()
        print(f"    guardar 1 MB, lo que se bloquea quien lo pide:")
        print(f"      como estaba antes  {med_antes:6.1f} ms")
        print(f"      como esta ahora    {med_ahora:6.1f} ms")
        print()

        comprobar("el control reproduce el coste de antes", med_antes > 30,
                  f"antes bloqueaba {med_antes:.0f} ms por guardado")
        comprobar("ahora bloquea bastante menos", med_ahora < med_antes * 0.6,
                  f"{med_ahora:.0f} ms frente a {med_antes:.0f} ms "
                  f"({med_antes/max(med_ahora, 0.01):.1f}x)")

        comprobar("y el fichero gordo esta entero", len(leer("gordo.json") or {}) == len(gordo),
                  f"{len(leer('gordo.json') or {})} chats en disco de {len(gordo)}")
    else:
        print("  [ .. ] sin chats.json real: se salta la medida del bucle")

    almacen._escribir_json(os.path.join(CARPETA, "ultimo.json"), {"x": 1})
    comprobar("el cierre no deja nada colgando", esc.esperar(5.0),
              "bandeja vacia antes de salir")
    comprobar("y lo ultimo esta en disco", leer("ultimo.json") == {"x": 1},
              str(leer("ultimo.json")))

    print()
    if fallos:
        print(f"  {len(fallos)} FALLO(S): {', '.join(fallos)}")
        return 1
    print("  Todo en verde: el disco salio del bucle sin perder un dato.")
    return 0


try:
    codigo = asyncio.run(main())
finally:
    shutil.rmtree(CARPETA, ignore_errors=True)
sys.exit(codigo)
