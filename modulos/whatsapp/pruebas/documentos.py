# -*- coding: utf-8 -*-
"""Banco de lectura de documentos (PDF, Word, Excel, PowerPoint y texto).

Un PDF escaneado debe avisar de que no se puede leer, no devolver vacío.
"""
from __future__ import annotations

import io
import os
import sys
import tempfile

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
sys.path.insert(0, RAIZ)

from core import documentos as D  # noqa: E402

bien = mal = saltados = 0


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


def saltar(nombre: str, motivo: str) -> None:
    global saltados
    saltados += 1
    print(f"  [ -- ] {nombre}: {motivo}")


CARPETA = tempfile.mkdtemp(prefix="atlas_docs_")


def ruta(nombre: str) -> str:
    return os.path.join(CARPETA, nombre)


# Formatos de documento.
print("\n[1] SACARLE EL TEXTO A CADA FORMATO")

try:
    import docx
    w = docx.Document()
    w.add_heading("Contrato de arrendamiento", 0)
    w.add_paragraph("El arrendatario abonara la cantidad de 850 euros mensuales.")
    w.save(ruta("contrato.docx"))
    doc = D.leer(ruta("contrato.docx"))
    comprobar("un Word se lee, y se sabe que es un Word",
              doc["tipo"] == "documento de Word"
              and "850 euros" in doc["texto"] and not doc["problema"],
              f'{doc["tipo"]} · {doc["palabras"]} palabras')
except ImportError:
    saltar("Word", "falta python-docx para generar el de prueba")

try:
    import openpyxl
    lb = openpyxl.Workbook()
    h = lb.active
    h.title = "Ventas"
    h.append(["Mes", "Unidades", "Importe"])
    h.append(["Enero", 120, 3400])
    # Sin filas vacías al final: si se baja con el ratón, Excel guarda miles
    # y llenarían la conversación de «| | | |».
    for _ in range(200):
        h.append([None, None, None])
    lb.save(ruta("ventas.xlsx"))
    doc = D.leer(ruta("ventas.xlsx"))
    comprobar("un Excel se lee como tabla",
              doc["tipo"] == "hoja de cálculo de Excel"
              and "| Enero | 120 | 3400 |" in doc["texto"],
              f'{doc["palabras"]} palabras')
    comprobar("y las filas vacias del final no viajan",
              doc["texto"].count("|  |  |  |") == 0
              and len(doc["texto"].splitlines()) < 12,
              f'{len(doc["texto"].splitlines())} lineas, no 200')
except ImportError:
    saltar("Excel", "falta openpyxl")

try:
    from pptx import Presentation
    p = Presentation()
    s = p.slides.add_slide(p.slide_layouts[1])
    s.shapes.title.text = "Resultados del trimestre"
    s.placeholders[1].text = "Crecimiento del 12%"
    s.notes_slide.notes_text_frame.text = "Insistir en que es interanual."
    p.save(ruta("charla.pptx"))
    doc = D.leer(ruta("charla.pptx"))
    comprobar("una presentacion se lee, diapositiva a diapositiva",
              doc["tipo"] == "presentación de PowerPoint"
              and "Diapositiva 1" in doc["texto"]
              and "Crecimiento del 12%" in doc["texto"])
    # Las notas del ponente cuentan como contenido.
    # Sin ellas, una diapositiva de solo titular llega vacía de sentido.
    comprobar("y las notas del ponente tambien",
              "interanual" in doc["texto"],
              "sin ellas, una diapositiva de titular llega vacia de sentido")
except ImportError:
    saltar("PowerPoint", "falta python-pptx")

try:
    from reportlab.pdfgen import canvas as _lienzo
    c = _lienzo.Canvas(ruta("informe.pdf"))
    c.drawString(72, 800, "Informe anual de sostenibilidad")
    c.showPage()
    c.drawString(72, 800, "Pagina dos: anexos")
    c.save()
    doc = D.leer(ruta("informe.pdf"))
    comprobar("un PDF se lee y se numeran sus paginas",
              doc["tipo"] == "documento PDF"
              and "Página 1" in doc["texto"] and "Página 2" in doc["texto"],
              f'{doc["palabras"]} palabras')
except ImportError:
    saltar("PDF", "falta reportlab para generar el de prueba")

io.open(ruta("notas.md"), "w", encoding="utf-8").write("# Notas\n\nProbando.")
doc = D.leer(ruta("notas.md"))
comprobar("un Markdown se lee tal cual",
          doc["tipo"] == "documento Markdown" and "Probando" in doc["texto"])

# Un .txt guardado en la codificación del sistema (no UTF-8) también se lee.
# La codificación no debe descartar el documento.
io.open(ruta("viejo.txt"), "wb").write("Camión, ñandú y corazón.".encode("latin-1"))
doc = D.leer(ruta("viejo.txt"))
comprobar("un texto que no es UTF-8 se lee igual",
          not doc["problema"] and "andú" in doc["texto"],
          repr(doc["texto"][:26]))


# Casos que no se pueden leer, y cómo se avisa de ellos.
print("\n[2] LO QUE NO SE PUEDE LEER, Y QUE SE DICE DE ELLO")

# Un PDF escaneado es el caso peligroso: `pypdf` devuelve vacío sin error.
try:
    from reportlab.pdfgen import canvas as _lienzo
    from reportlab.lib.utils import ImageReader
    from PIL import Image
    img = Image.new("RGB", (400, 300), (230, 230, 230))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    c = _lienzo.Canvas(ruta("escaneado.pdf"))
    c.drawImage(ImageReader(buf), 72, 500, width=400, height=300)
    c.save()
    doc = D.leer(ruta("escaneado.pdf"))
    comprobar("un PDF escaneado NO pasa por leido",
              bool(doc["problema"]) and not doc["texto"],
              doc["problema"])
    comprobar("y se explica que son imagenes, no un fallo",
              "escanead" in doc["problema"] or "imagen" in doc["problema"],
              "si no, Atlas contesta sobre un documento que nunca vio")
except ImportError:
    saltar("PDF escaneado", "falta reportlab o Pillow")

io.open(ruta("vacio.txt"), "w").close()
comprobar("un archivo vacio se dice", "vacío" in D.leer(ruta("vacio.txt"))["problema"])

io.open(ruta("cosa.xyz"), "w").write("da igual")
doc = D.leer(ruta("cosa.xyz"))
comprobar("una extension desconocida se dice, y se dice QUE si se sabe",
          "no sé leer" in doc["problema"] and "PDF" in doc["problema"],
          doc["problema"][:70])

doc = D.leer(ruta("fantasma.pdf"))
comprobar("un archivo que no existe no revienta", doc["problema"] == "ese archivo no existe")

io.open(ruta("viejo.doc"), "wb").write(b"\xd0\xcf\x11\xe0 formato antiguo")
doc = D.leer(ruta("viejo.doc"))
comprobar("un Word antiguo (.doc) dice como arreglarlo",
          ".docx" in doc["problema"], doc["problema"])

comprobar("y NUNCA lanza: siempre devuelve las mismas claves",
          all(k in D.leer(ruta("fantasma.pdf"))
              for k in ("tipo", "nombre", "texto", "problema", "palabras")))


# Lo que recibe el modelo.
print("\n[3] COMO LLEGA EL DOCUMENTO A LA CONVERSACION")

doc = {"tipo": "hoja de cálculo de Excel", "nombre": "ventas.xlsx",
       "palabras": 40, "texto": "| Enero | 120 |"}
salida = D.para_el_modelo(doc)
# El tipo va escrito arriba: un contrato de Word no es una hoja de cálculo,
# y la extensión sola no lo dice.
comprobar("lleva el tipo con su nombre de siempre, no la extension",
          "hoja de cálculo de Excel" in salida and "ventas.xlsx" in salida,
          salida.splitlines()[0])

largo = {"tipo": "documento PDF", "nombre": "libro.pdf", "palabras": 90000,
         "texto": "linea de relleno\n" * 5000}
recortado = D.para_el_modelo(largo, tope=2000)
comprobar("un documento enorme se recorta", len(recortado) < 3000,
          f"{len(largo['texto'])} -> {len(recortado)} caracteres")
# Si el texto se recorta, se avisa de cuánto falta.
# Un recorte silencioso haría responder «no aparece» sobre algo que sí estaba.
comprobar("y se AVISA de que se recorto, y de cuanto falta",
          "SE CORTÓ" in recortado and "83" in recortado,
          recortado.splitlines()[-1][:80])
comprobar("no se corta a media palabra",
          not recortado.split("[…AQUÍ")[0].rstrip().endswith("lin"),
          "acabar en 'el contrato se rescin' es peor que perder una linea")

corto = D.para_el_modelo({"tipo": "archivo de texto", "nombre": "a.txt",
                          "palabras": 2, "texto": "hola"}, tope=2000)
comprobar("y uno que cabe NO lleva aviso de recorte", "SE CORTÓ" not in corto)


# Un único lector de documentos.
print("\n[4] EL BUSCADOR PIDE, NO REPITE")

FUENTE = io.open(os.path.join(RAIZ, "browser", "search", "server.py"),
                 encoding="utf-8").read()
comprobar("el servidor de busqueda usa `core/documentos.py`",
          "from core.documentos import de_bytes" in FUENTE)
copias = [x for x in ("pypdf.PdfReader", "docx2txt.process",
                      "openpyxl.load_workbook") if x in FUENTE]
comprobar("y ya no lleva su propia copia de la extraccion", not copias,
          ", ".join(copias) if copias else "una sola implementacion")
comprobar("de paso, ahora tambien lee presentaciones de la web",
          "def parse_pptx(" in FUENTE)

# El objeto GUI y el manejo de lo soltado viven en `core/web_server.py`.
# El HTML y el JavaScript de la ventana, en `web/panel.html`.
SERVIDOR = io.open(os.path.join(RAIZ, "core", "web_server.py"),
                   encoding="utf-8").read()
PANEL = io.open(os.path.join(RAIZ, "web", "panel.html"), encoding="utf-8").read()

import ast  # noqa: E402
arbol = ast.parse(SERVIDOR)
# El endpoint de subida es `async def`: hay que buscar también
# `AsyncFunctionDef`, o no aparece.
funciones = {n.name: n for n in ast.walk(arbol)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
_lector = funciones.get("_encolar_adjuntos")
comprobar("y la ventana tambien la usa al soltar un archivo",
          bool(_lector) and any(isinstance(n, ast.ImportFrom)
                                and n.module == "core.documentos"
                                for n in ast.walk(_lector)),
          "core/web_server.py · _encolar_adjuntos()")


# Arrastrar y soltar.
print("\n[5] SOLTAR UN ARCHIVO ENCIMA DE LA VENTANA")


def manejador(evento: str) -> str:
    """Devuelve el cuerpo del `window.addEventListener` de `evento` en `panel.html`.

    Recorta contando llaves: buscar la cadena suelta da otros manejadores que también usan
    `preventDefault`.
    """
    i = PANEL.find("window.addEventListener('" + evento + "'")
    if i < 0:
        return ""
    j = PANEL.find("{", i)
    if j < 0:
        return ""
    prof = 0
    for k in range(j, len(PANEL)):
        if PANEL[k] == "{":
            prof += 1
        elif PANEL[k] == "}":
            prof -= 1
            if prof == 0:
                return PANEL[i:k + 1]
    return ""


AL_ENTRAR, AL_PASAR, AL_SOLTAR = (manejador("dragenter"), manejador("dragover"),
                                  manejador("drop"))

comprobar("la ventana se entera de que le arrastran algo encima", bool(AL_ENTRAR),
          "web/panel.html · dragenter")
comprobar("y de que lo sueltan", bool(AL_SOLTAR), "web/panel.html · drop")
comprobar("y hay quien lee lo que soltaron", "_encolar_adjuntos" in funciones,
          "core/web_server.py · _encolar_adjuntos()")

# Sin `preventDefault()` en `dragover`, la ventana no acepta soltar archivos
# y el evento `drop` nunca llega.
comprobar("la ventana acepta que le suelten cosas",
          "e.preventDefault()" in AL_PASAR,
          "sin esto el `drop` no se dispara y soltar un PDF no hace nada")
# El `preventDefault()` del `drop` evita que el navegador abra el archivo
# soltado dentro de la interfaz.
comprobar("y la vista web no se los queda antes",
          "e.preventDefault()" in AL_SOLTAR,
          "si no, el PDF se abre dentro de Atlas y tapa la interfaz")
# Lo soltado se sube al servidor: el `File` del navegador no trae ruta en disco,
# así que el servidor lo escribe y lo lee desde ahí.
comprobar("y lo soltado llega a quien sabe leerlo",
          "subirArchivosAdjuntos(" in AL_SOLTAR and "/api/upload_adjuntos" in PANEL,
          "un File del navegador no trae ruta en disco")

# La lectura va en otro hilo: el endpoint de subida es `async`, y leer un
# documento grande en él bloquearía el bucle del servidor.
_subida = funciones.get("upload_adjuntos")
comprobar("leer no congela la ventana",
          bool(_subida) and any(
              isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "Thread"
              and any(kw.arg == "target"
                      and getattr(kw.value, "attr", "") == "_encolar_adjuntos"
                      for kw in n.keywords)
              for n in ast.walk(_subida)),
          "un PDF de 300 paginas tarda segundos en convertirse a texto")

print("\n" + "=" * 68)
print(f"  {bien} bien / {bien + mal}" +
      (f"   ({saltados} saltado(s) por falta de librerias)" if saltados else ""))
print("=" * 68)
raise SystemExit(1 if mal else 0)
