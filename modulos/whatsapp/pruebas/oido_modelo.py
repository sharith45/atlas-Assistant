# -*- coding: utf-8 -*-
"""Qué modelo del reconocedor de Google entiende mejor el audio de WhatsApp:
phone_call o el general. Necesita red.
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

from core import oido as mod_oido                              # noqa: E402
from modulos.whatsapp.llamadas_voz import VozParaLlamada       # noqa: E402

# Frases de una conversación normal, con las trampas del español de Colombia
# (no son trabalenguas).
FRASES = [
    "Hola, ¿qué más? ¿Cómo vas? Quería preguntarte una cosa rápida.",
    "Necesito que te comuniques con Chari para que le digas que me llame.",
    "Bien, ¿y tú cómo estás? ¿Qué haces? Cuéntame.",
]

# Modelos comparados. La cadena vacía significa sin parámetro, el que usa Chrome.
MODELOS = ["phone_call", "", "command_and_search"]


def _palabras(texto: str) -> list:
    import re
    return [p for p in re.sub(r"[^\wáéíóúüñ ]", " ", texto.lower()).split() if p]


def _acierto(esperado: str, oido: str) -> float:
    """Que fraccion de las palabras esperadas aparecio. 0 a 1."""
    quiero = _palabras(esperado)
    tengo = set(_palabras(oido))
    if not quiero:
        return 0.0
    return sum(1 for p in quiero if p in tengo) / len(quiero)


async def _pcm_de(frase: str) -> bytes:
    voz = VozParaLlamada()
    mp3 = await voz._mp3(frase, etiqueta="grabando")
    return voz.a_pcm(mp3)


def _escuchar(pcm: bytes, modelo: str, segundos_de_cola: float = 3.0) -> str:
    """Le da el PCM al oido a ritmo real y devuelve lo que entendio."""
    oreja = mod_oido.Oido(modelo=modelo)
    if not oreja.abrir():
        return f"[no abrio: {oreja.error}]"
    try:
        paso = mod_oido.MUESTRAS_POR_TANDA * 2
        for i in range(0, len(pcm), paso):
            oreja.oir(pcm[i:i + paso])
            time.sleep(mod_oido.MS_POR_TANDA / 1000.0)
        # El reconocedor va con retraso respecto al audio: tras el PCM se envía silencio
        # para recoger lo que falta.
        hasta = time.time() + segundos_de_cola
        while time.time() < hasta:
            oreja.oir(b"\x00\x00" * mod_oido.MUESTRAS_POR_TANDA)
            time.sleep(mod_oido.MS_POR_TANDA / 1000.0)
        return oreja.texto()
    finally:
        oreja.cerrar()
        time.sleep(0.3)


async def main() -> int:
    ok, motivo = mod_oido.disponible()
    if not ok:
        print(f"  se salta: {motivo}")
        return 0

    print("\n  QUE MODELO ENTIENDE MEJOR LO QUE LLEGA POR TELEFONO")
    print("  " + "=" * 68)
    print(f"  voz de Atlas -> el mismo camino de audio que una llamada\n")

    audios = []
    for frase in FRASES:
        pcm = await _pcm_de(frase)
        if not pcm:
            print(f"  no se pudo sintetizar: {frase[:40]}")
            continue
        audios.append((frase, pcm))
    if not audios:
        print("  se salta: sin voz no hay nada que medir.")
        return 0

    resultados = {}
    for modelo in MODELOS:
        nombre = modelo or "(ninguno · el de Chrome)"
        print(f"  ── model={nombre}")
        total = 0.0
        for frase, pcm in audios:
            oido_txt = _escuchar(pcm, modelo)
            punt = _acierto(frase, oido_txt)
            total += punt
            print(f"       {punt*100:5.0f}%  {oido_txt[:66]!r}")
        resultados[nombre] = total / len(audios)
        print(f"     media: {resultados[nombre]*100:.0f}%\n")

    print("  " + "=" * 68)
    orden = sorted(resultados.items(), key=lambda kv: -kv[1])
    for nombre, punt in orden:
        print(f"    {punt*100:5.0f}%   model={nombre}")
    mejor = orden[0][0]
    actual = mod_oido.MODELO
    print()
    if mejor.startswith("(") and actual == "phone_call":
        print(f"  El de Chrome gana. Se cambia con:  ATLAS_VOZ_MODELO=")
    elif not mejor.startswith("(") and mejor != actual:
        print(f"  Gana '{mejor}'. Se cambia con:  ATLAS_VOZ_MODELO={mejor}")
    else:
        print(f"  El que ya usa Atlas ('{actual}') es el que mejor entiende.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
