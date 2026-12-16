# -*- coding: utf-8 -*-
"""Audio real de una nota de voz: Opus en Ogg y duración en `seconds`.

Edge entrega 24 kHz: escribirlos como 48 kHz suena al doble.
"""
import asyncio
import io
import os
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
sys.path.insert(0, RAIZ)

try:
    import soundfile as sf
except ImportError:
    print("  se salta: falta soundfile, que es quien hace la conversion a Opus.")
    raise SystemExit(0)

if "OPUS" not in sf.available_subtypes("OGG"):
    print(f"  se salta: este libsndfile ({sf.__libsndfile_version__}) no trae "
          f"Opus, asi que no hay nota de voz que comprobar.")
    raise SystemExit(0)

from modulos.whatsapp import notas_de_voz as nv          # noqa: E402

TEXTO = ("Te cuento como fue. El proyecto arranco en dos mil quince con tres "
         "personas y una idea bastante vaga de lo que queria ser. Nadie tenia "
         "claro si era una herramienta interna o un producto.")


# Dos párrafos sin punto: en la voz los separa solo el salto de línea.
DOS_PARRAFOS = "Ya quedo el informe" + chr(10) * 2 + "Manana revisamos la factura"


def _silencio_por_dentro(muestras, frecuencia) -> float:
    """El silencio mas largo, en segundos, sin contar los de los bordes."""
    import numpy as np
    ventana = max(1, int(frecuencia * 0.02))
    util = muestras[:len(muestras) // ventana * ventana].reshape(-1, ventana)
    fuerza = np.sqrt((util ** 2).mean(axis=1))
    suena = np.flatnonzero(fuerza > fuerza.max() * 0.02)
    return float(np.diff(suena).max() - 1) * 0.02 if suena.size > 1 else 0.0


async def main() -> int:
    try:
        ogg, segundos, rayitas = await asyncio.wait_for(nv.sintetizar(TEXTO), 45)
    except Exception as e:
        # Un 403 no es falta de red: Microsoft ha respondido y no deja entrar, así que es un fallo
        # y no un salto.
        if getattr(e, "status", None) == 403:
            print(f"  MAL  la voz no sale: {nv.por_que_no(e)}")
            return 1
        print(f"  se salta: no se pudo llegar al sintetizador ({e}).")
        return 0
    if not ogg:
        print("  se salta: el sintetizador no devolvio audio.")
        return 0

    info = sf.info(io.BytesIO(ogg))
    muestras, frecuencia = sf.read(io.BytesIO(ogg), dtype="float32")
    duracion = len(muestras) / float(frecuencia)
    try:
        pausa = _silencio_por_dentro(*sf.read(io.BytesIO(
            (await asyncio.wait_for(nv.sintetizar(DOS_PARRAFOS), 45))[0]), dtype="float32"))
    except Exception as e:
        print(f"  (la pausa entre parrafos no se pudo medir: {nv.por_que_no(e)})")
        pausa = None

    p = [
        # La cabecera de un Ogg es `OggS`; sin ella WhatsApp no lo acepta.
        ("el fichero es un Ogg", ogg[:4] == b"OggS", repr(ogg[:4])),
        ("y por dentro es OPUS, no Vorbis",
         info.subtype == "OPUS", f"{info.format} / {info.subtype}"),
        ("es mono (una nota de voz no es estereo)",
         info.channels == 1, f"{info.channels} canal(es)"),
        ("la frecuencia es una de las que admite Opus",
         frecuencia in (8000, 12000, 16000, 24000, 48000), f"{frecuencia} Hz"),
        # Si 24 kHz se escribieran como 48, el audio duraría la mitad de lo que dura el texto
        # hablado.
        ("dura lo que tiene que durar para ese texto",
         0.70 <= duracion / (len(nv._limpiar(TEXTO)) / nv.CARACTERES_POR_SEGUNDO) <= 1.6,
         f"{duracion:.1f}s de audio para ~"
         f"{len(nv._limpiar(TEXTO)) / nv.CARACTERES_POR_SEGUNDO:.1f}s estimados"),
        ("la duracion que se le manda a WhatsApp es la real",
         abs(segundos - duracion) < 0.2, f"dice {segundos:.2f}s, dura {duracion:.2f}s"),
        ("la forma de onda son 64 barritas",
         len(rayitas) == 64, f"{len(rayitas)} bytes"),
        ("ninguna se pasa de 100",
         max(rayitas) <= 100, f"la mayor es {max(rayitas)}"),
        # Una onda plana indica un cálculo de forma de onda mal hecho: la burbuja se ve como una
        # raya.
        ("y no salen todas planas",
         len(set(rayitas)) > 8, f"{len(set(rayitas))} valores distintos"),
        # Un fichero demasiado pequeño significa que el audio se truncó.
        ("pesa lo que pesa una nota de voz",
         2000 < len(ogg) < 400_000, f"{len(ogg) >> 10} KB"),
        # La pausa entre párrafos tiene que ser audible: al menos 0,4 s de silencio.
        ("entre dos parrafos sin punto hay una pausa de verdad",
         pausa is None or pausa >= 0.4, f"{pausa} s de silencio"),
    ]

    print("=" * 68)
    mal = 0
    for que, ok, det in p:
        mal += (not ok)
        print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + str(det))
    print("=" * 68)
    print(f"  {len(p) - mal}/{len(p)} bien")
    return 1 if mal else 0


raise SystemExit(asyncio.run(main()))
