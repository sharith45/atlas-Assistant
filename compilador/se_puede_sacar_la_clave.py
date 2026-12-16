# -*- coding: utf-8 -*-
"""¿Se puede sacar una clave de Google de una carpeta ya compilada?

    python compilador/se_puede_sacar_la_clave.py dist/Atlas
    python compilador/se_puede_sacar_la_clave.py dist_nuitka/Atlas

POR QUE ESTE BANCO
------------------
La clave del reconocedor de voz no va en el codigo: cada instalacion la pone
en su `.env` (`VOZ_ATLAS`), y el `.env` se reparte en blanco. Asi que en la
carpeta compilada no deberia haber NINGUNA cadena con forma de clave de Google.

Este banco lo comprueba atacando la carpeta como lo haria quien la recibiera.
Si `core/oido.py` volviera a llevar una clave literal, busca esa en concreto y
dice hasta donde llega quien la quiera sacar. Sirve para las dos
compilaciones (Nuitka y PyInstaller).

TRES NIVELES, DE MENOS A MAS ESFUERZO
-------------------------------------
  1. `strings`   -- abrir los ficheros y buscar. Cero conocimiento.
  2. los ZIP     -- PyInstaller deja `base_library.zip`; se abre y se mira.
  3. zlib        -- las entradas del archivo `.pyz` van comprimidas una a una
                    con cabecera zlib. Se buscan esas cabeceras y se descomprime.
                    Esto es lo que hace `pyinstxtractor` por dentro.

LA CLAVE NO SE IMPRIME NUNCA. Se dice DONDE aparece y con que esfuerzo, nunca su
valor: un banco cuyo informe hay que censurar antes de pegarlo no se pega, y
entonces no se usa.
"""
import io
import os
import re
import sys
import zipfile
import zlib

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI) if os.path.basename(AQUI).lower() == "compilador" else AQUI
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

# Tope de bytes por entrada del barrido zlib (`TOPE_POR_ENTRADA`).
# Descomprimir desde cada cabecera de un binario grande no termina.
TOPE_POR_ENTRADA = 4 * 1024 * 1024

# Clave de Google: `AIza` seguido de al menos 20 caracteres (`PATRON`).
# Se busca por el valor: `VOZ_ATLAS` no contiene KEY, TOKEN ni SECRET.
PATRON = re.compile(rb"AIza[0-9A-Za-z_\-]{20,}")


def la_clave() -> bytes:
    """La clave literal de `core/oido.py`, leida del fuente con AST; b"" si no hay (lo normal:
    la clave sale del `.env`).

    NO se importa `core.oido` para preguntarsela: devolveria la del `.env` de esta maquina, que
    no es lo que se compilo, y el banco buscaria otra cosa. Con AST, y no con una expresion
    regular sobre el texto, para mirar solo cadenas del codigo y no comentarios.
    """
    import ast
    ruta = os.path.join(RAIZ, "core", "oido.py")
    with io.open(ruta, encoding="utf-8") as f:
        arbol = ast.parse(f.read(), ruta)
    for hijo in ast.walk(arbol):
        if isinstance(hijo, ast.Constant) and isinstance(hijo.value, str):
            if PATRON.fullmatch(hijo.value.encode("ascii", "ignore")):
                return hijo.value.encode("ascii")
    return b""


def _tapada(clave: bytes) -> str:
    """Para el informe: los ocho primeros caracteres y la longitud, nada mas."""
    t = clave.decode("ascii", "ignore")
    return t[:8] + "..." + f"({len(t)} caracteres)"


def _aparece(datos: bytes, clave: bytes) -> bool:
    """Si `datos` lleva esa clave; sin clave concreta, cualquier cadena con forma de clave de
    Google (`PATRON`)."""
    return (clave in datos) if clave else bool(PATRON.search(datos))


def nivel_1_strings(carpeta, clave):
    """Abrir cada fichero y buscar la clave tal cual. Cero conocimiento."""
    hallada = []
    for raiz, _, ficheros in os.walk(carpeta):
        for f in ficheros:
            ruta = os.path.join(raiz, f)
            try:
                with io.open(ruta, "rb") as fh:
                    if _aparece(fh.read(), clave):
                        hallada.append(os.path.relpath(ruta, carpeta))
            except (OSError, MemoryError):
                continue
    return hallada


def nivel_2_zips(carpeta, clave):
    """Los .zip que deja el empaquetador se abren con la libreria estandar."""
    hallada = []
    for raiz, _, ficheros in os.walk(carpeta):
        for f in ficheros:
            ruta = os.path.join(raiz, f)
            if not zipfile.is_zipfile(ruta):
                continue
            try:
                with zipfile.ZipFile(ruta) as z:
                    for miembro in z.namelist():
                        try:
                            if _aparece(z.read(miembro), clave):
                                hallada.append(f"{os.path.relpath(ruta, carpeta)} -> {miembro}")
                        except Exception:
                            continue
            except Exception:
                continue
    return hallada


def nivel_3_zlib(carpeta, clave):
    """Descomprimir todo lo que parezca un bloque zlib.

    Es lo que hace `pyinstxtractor`: el `.pyz` de PyInstaller guarda cada
    modulo comprimido por separado, con su cabecera. Encontrarla y
    descomprimirla devuelve el `.pyc` -- y de ahi al fuente hay un descompilador.
    """
    hallada = []
    # 0x78 es la cabecera zlib; el segundo byte depende del nivel de compresion.
    cabeceras = (b"\x78\x01", b"\x78\x9c", b"\x78\xda", b"\x78\x5e")
    for raiz, _, ficheros in os.walk(carpeta):
        for f in ficheros:
            ruta = os.path.join(raiz, f)
            try:
                tam = os.path.getsize(ruta)
                if tam > 300 * 1024 * 1024:
                    continue
                with io.open(ruta, "rb") as fh:
                    datos = fh.read()
            except (OSError, MemoryError):
                continue
            posiciones = []
            for cab in cabeceras:
                desde = 0
                while True:
                    i = datos.find(cab, desde)
                    if i < 0:
                        break
                    posiciones.append(i)
                    desde = i + 1
                    if len(posiciones) > 200000:
                        break
            for i in posiciones:
                try:
                    d = zlib.decompressobj()
                    trozo = d.decompress(datos[i:i + TOPE_POR_ENTRADA], TOPE_POR_ENTRADA)
                except zlib.error:
                    continue
                if _aparece(trozo, clave):
                    hallada.append(f"{os.path.relpath(ruta, carpeta)} @ octeto {i}")
                    break
    return hallada


def main():
    if len(sys.argv) < 2:
        print(__doc__.split("POR QUE")[0])
        sys.exit(2)
    carpeta = os.path.abspath(sys.argv[1])
    if not os.path.isdir(carpeta):
        print(f"[!] No existe la carpeta: {carpeta}")
        sys.exit(2)

    # Sin clave literal en el codigo se busca cualquier cadena con forma de clave de Google.
    clave = la_clave()

    print("=" * 72)
    print(f"  Atacando: {carpeta}")
    print(f"  Buscando: {_tapada(clave) if clave else 'cualquier cadena con forma de clave de Google'}")
    print("=" * 72)

    niveles = [
        ("1. `strings`: abrir los ficheros y buscar", nivel_1_strings,
         "Cualquiera con un editor hexadecimal. Cero conocimiento."),
        ("2. abrir los .zip del paquete", nivel_2_zips,
         "Con la libreria estandar de Python, tres lineas."),
        ("3. descomprimir los bloques zlib (esto hace pyinstxtractor)", nivel_3_zlib,
         "Una herramienta gratis y publica. Minutos."),
    ]

    sacada_en = None
    for titulo, funcion, cuesta in niveles:
        print(f"\n  {titulo}")
        print(f"     esfuerzo: {cuesta}")
        donde = funcion(carpeta, clave)
        if donde:
            sacada_en = sacada_en or titulo
            print(f"     >> SE SACA. Aparece en {len(donde)} sitio(s):")
            for d in donde[:6]:
                print(f"        {d}")
            if len(donde) > 6:
                print(f"        ... y {len(donde)-6} mas")
        else:
            print("     -- no aparece por aqui")

    print("\n" + "=" * 72)
    if sacada_en:
        print(f"  RESULTADO: la clave SE RECUPERA en el nivel {sacada_en[0]}.")
    elif not clave:
        print("  RESULTADO: no viaja ninguna clave de Google. La de voz la pone cada")
        print("  instalacion en su .env (VOZ_ATLAS).")
    else:
        print("  RESULTADO: no sale con ninguno de los tres niveles.")
        print()
        print("  Y ESTO NO SIGNIFICA QUE ESTE PROTEGIDA.")
        print("  Significa que no sale con estas tres tecnicas. La clave sigue")
        print("  dentro y el programa la usa, asi que un depurador la ve en")
        print("  memoria en cuanto Atlas abre el microfono. Lo unico que cambia")
        print("  es cuanto trabajo cuesta -- de minutos a una tarde.")
        print()
        print("  Lo unico que la protege de verdad es no repartirla.")
    print("=" * 72)
    # Sale con 1 si se sacó algo y con 0 si no, para poder usarlo en un guion.
    sys.exit(1 if sacada_en else 0)


if __name__ == "__main__":
    main()
