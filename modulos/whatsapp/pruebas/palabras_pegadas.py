# -*- coding: utf-8 -*-
"""Banco de las palabras pegadas al hablar por teléfono."""
from __future__ import annotations

import os
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from modulos.whatsapp.llamadas import CabezaDeLlamada, _puede_ser_media_marca  # noqa: E402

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
            print(f"        -> {detalle}")


class _Cabeza(CabezaDeLlamada):
    """Solo para llegar a `_separar_el_colgar`, que no depende del estado."""

    def __init__(self):
        pass


def _reproducir(trozos):
    """Replica el camino de `depurar()` dentro de `responder()`: retener, separar y soltar.

    `depurar` es una clausura: no se puede llamar suelta. Se prueba `_separar_el_colgar`.
    """
    cabeza = _Cabeza()
    retenido = ""
    salidas = []
    for bruto in trozos:
        retenido, _ = cabeza._separar_el_colgar(retenido + bruto)
        guardar = _puede_ser_media_marca(retenido)
        if guardar:
            salida, retenido = retenido[:-guardar], retenido[-guardar:]
        else:
            salida, retenido = retenido, ""
        if salida:
            salidas.append(salida)
    resto, _ = cabeza._separar_el_colgar(retenido + " ")
    if resto:
        salidas.append(resto)
    return "".join(salidas)


def main() -> int:
    print("\nBanco de las palabras pegadas")
    print("=" * 62)

    cabeza = _Cabeza()

    # Casos de espacios perdidos al unir trozos.
    dicho = _reproducir(["¿Flor? Uy, creo que te ", "quedaste pensando en otra cosa."])
    comprobar("'te quedaste' no se convierte en 'tequedaste'",
              "te quedaste" in dicho and "tequedaste" not in dicho,
              repr(dicho))

    dicho = _reproducir(["Ah, te decía que aquí, al pie ", "del cañón por si me necesitas."])
    comprobar("'al pie del' no se convierte en 'al piedel'",
              "pie del" in dicho and "piedel" not in dicho,
              repr(dicho))

    # Causa aislada.
    salida, _ = cabeza._separar_el_colgar("creo que te ")
    comprobar("Un trozo que acaba en espacio LO CONSERVA",
              salida.endswith(" "), repr(salida))

    salida, _ = cabeza._separar_el_colgar(" quedaste")
    comprobar("Y uno que empieza por espacio, tambien",
              salida.startswith(" "), repr(salida))

    # Lo que no debe romperse.
    salida, marca = cabeza._separar_el_colgar("Hasta luego. [COLGAR]")
    comprobar("La marca de colgar se sigue quitando", marca and "COLGAR" not in salida,
              repr(salida))

    salida, marca = cabeza._separar_el_colgar("Chao [ colgar ]")
    comprobar("Y en cualquier caja y con espacios de mas",
              marca and "colgar" not in salida.lower(), repr(salida))

    salida, marca = cabeza._separar_el_colgar("Hola,   qué    tal")
    comprobar("Los espacios de dentro se siguen juntando",
              "   " not in salida and "Hola, qué tal" in salida, repr(salida))

    salida, marca = cabeza._separar_el_colgar("un salto\nde linea")
    comprobar("Un salto de linea sigue siendo un espacio",
              salida == "un salto de linea", repr(salida))

    salida, marca = cabeza._separar_el_colgar("")
    comprobar("El vacio sigue siendo vacio", salida == "" and marca is False,
              repr(salida))

    # La marca [COLGAR] debe ir dentro del sobre {«response»: ...}; `_VozDelSobre` descarta lo que
    # quede fuera.
    from modulos.whatsapp.llamadas import POR_TELEFONO, _VozDelSobre

    def _por_el_sobre(crudo: str):
        """Recorre la respuesta trozo a trozo, como llega del modelo."""
        voz = _VozDelSobre()
        dicho = "".join(voz.comer(crudo[i:i + 7]) for i in range(0, len(crudo), 7))
        return cabeza._separar_el_colgar(dicho + voz.resto())

    salida, marca = _por_el_sobre(
        '{"response": "Listo, nos vemos. [COLGAR]", "urgente": false,'
        ' "para_el_usuario": ""}')
    comprobar("DENTRO de `response`: cuelga, y la marca no se oye",
              marca and "COLGAR" not in salida, repr(salida))

    salida, marca = _por_el_sobre(
        '{"response": "Listo, nos vemos.", "urgente": false,'
        ' "para_el_usuario": ""}'
        + chr(10) + chr(10) + "[COLGAR]")
    comprobar("FUERA del objeto NO cuelga -- por eso el prompt dice DENTRO",
              marca is False, repr(salida))

    comprobar("Y el prompt lo pide donde de verdad funciona",
              "DENTRO de `response`" in POR_TELEFONO
              and "en una línea aparte" not in POR_TELEFONO,
              "POR_TELEFONO ya no dice donde va la marca")

    print()
    print(f"{bien}/{bien + mal} bien.")
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(main())
