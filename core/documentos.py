# -*- coding: utf-8 -*-
"""Lee el texto de documentos: PDF, Word, Excel, PowerPoint y cualquier formato de texto."""
from __future__ import annotations

import io
import os
import re
import threading
from typing import Optional

# Nombre de cada extensión en una conversación, tal como se muestra en el chat
# y se manda al modelo.
NOMBRES = {
    ".pdf": "documento PDF",
    ".docx": "documento de Word",
    ".doc": "documento de Word (formato antiguo)",
    ".xlsx": "hoja de cálculo de Excel",
    ".xlsm": "hoja de cálculo de Excel",
    ".pptx": "presentación de PowerPoint",
    # Plantillas de Office: se leen y se editan como el documento que sale de ellas.
    # Ver `_plantilla_como_documento`.
    ".dotx": "plantilla de Word",
    ".potx": "plantilla de PowerPoint",
    ".xltx": "plantilla de Excel",
    ".csv": "tabla CSV",
    ".tsv": "tabla",
    ".txt": "archivo de texto",
    ".md": "documento Markdown",
    ".json": "archivo JSON",
    ".xml": "archivo XML",
    ".html": "página HTML",
    ".htm": "página HTML",
    ".log": "registro",
    ".py": "código Python",
    ".js": "código JavaScript",
    ".ts": "código TypeScript",
    ".go": "código Go",
    ".java": "código Java",
    ".c": "código C",
    ".cpp": "código C++",
    ".cs": "código C#",
    ".rb": "código Ruby",
    ".rs": "código Rust",
    ".sh": "guion de shell",
    ".sql": "consulta SQL",
    ".yaml": "archivo YAML",
    ".yml": "archivo YAML",
    ".ini": "archivo de configuración",
    ".toml": "archivo de configuración",
    ".cfg": "archivo de configuración",
}

# Imágenes: no tienen texto que extraer; van al modelo como imagen.
# Ver `preparar_para_el_modelo` y la inyección `image_url` del conversacional.
IMAGENES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff", ".tif"}
for _ext in IMAGENES:
    NOMBRES.setdefault(_ext, "imagen")

# Audios y notas de voz: se transcriben automáticamente a texto.
AUDIOS = {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".opus", ".flac", ".webm", ".wma"}
for _ext in AUDIOS:
    NOMBRES.setdefault(_ext, "audio / nota de voz")

# Formatos que necesitan una librería para abrirse. El resto es texto y se lee tal cual.
CON_LIBRERIA = {".pdf", ".docx", ".doc", ".xlsx", ".xlsm", ".pptx", ".dotx", ".potx", ".xltx"}

# Una plantilla es el mismo paquete con otro tipo en `[Content_Types].xml`: sin
# cambiarlo, python-docx, python-pptx y openpyxl la rechazan.
PLANTILLAS = {".dotx": ".docx", ".potx": ".pptx", ".xltx": ".xlsx"}
_TIPO_DE_PLANTILLA = {
    b"wordprocessingml.template.main+xml": b"wordprocessingml.document.main+xml",
    b"presentationml.template.main+xml": b"presentationml.presentation.main+xml",
    b"spreadsheetml.template.main+xml": b"spreadsheetml.sheet.main+xml",
}

# Páginas de un PDF escaneado que se mandan al modelo como foto.
# Cada una es una imagen grande: las primeras bastan para saber qué es.
MAXIMO_PAGINAS_COMO_FOTO = 5

# Ancho en píxeles al que se baja cada foto de página.
# Más grande no aporta nada al modelo y multiplica el peso.
ANCHO_MAXIMO_FOTO = 1600

# Tamaño máximo en MB que se intenta leer. Por encima se rechaza diciendo el
# tamaño, en vez de dejar la ventana esperando.
MAXIMO_MB = 60

# Por debajo de este número de caracteres, un PDF sin texto se considera escaneado.
MINIMO_PARA_CREER_QUE_HAY_TEXTO = 40


def nombre_del_tipo(ruta: str) -> str:
    """Cómo se llama esto en una conversación. Nunca la extensión a secas."""
    ext = os.path.splitext(ruta)[1].lower()
    return NOMBRES.get(ext, "archivo")


def se_puede_leer(ruta: str) -> bool:
    """Indica si se puede sacar texto del archivo, por la extensión: una imagen no se
    lee aquí aunque tenga texto.
    """
    return os.path.splitext(ruta)[1].lower() in NOMBRES


def _texto_plano(datos: bytes) -> str:
    """Convierte bytes a texto: prueba UTF-8 y, si no cuadra, latin-1, que nunca falla.

    Con latin-1 los acentos pueden salir mal.
    """
    for codificacion in ("utf-8", "utf-8-sig", "latin-1"):
        try:
            return datos.decode(codificacion)
        except UnicodeDecodeError:
            continue
    return datos.decode("utf-8", errors="replace")


def _de_pdf(datos: bytes) -> tuple:
    try:
        import pypdf
        import logging
        import warnings
        logging.getLogger("pypdf").setLevel(logging.ERROR)
        warnings.filterwarnings("ignore", module="pypdf.*")
    except ImportError:
        return "", "falta la librería `pypdf` para abrir PDFs"
    try:
        lector = pypdf.PdfReader(io.BytesIO(datos))
    except Exception as e:
        return "", f"no pude abrir el PDF ({e})"

    if getattr(lector, "is_encrypted", False):
        # Se prueba la contraseña vacía: muchos PDF «de solo lectura» van cifrados sin clave real.
        try:
            lector.decrypt("")
        except Exception:
            return "", "el PDF está protegido con contraseña"

    partes = []
    for i, pagina in enumerate(lector.pages):
        try:
            texto = pagina.extract_text()
        except Exception:
            texto = ""
        if texto and texto.strip():
            partes.append(f"## Página {i + 1}\n\n{texto.strip()}")

    completo = "\n\n".join(partes)
    if len(completo.strip()) < MINIMO_PARA_CREER_QUE_HAY_TEXTO:
        # Un PDF escaneado devuelve vacío sin error. Se avisa explícitamente, para no
        # responder sobre un documento que nunca se leyó.
        return "", (f"este PDF no tiene texto dentro: son {len(lector.pages)} "
                    f"página(s) escaneadas o de imagen")
    return completo, ""


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# Trozos de texto de un párrafo. El editor usa el mismo conjunto
# (`_XP_TROZOS` en `herramientas/generador_docx.py`): deben coincidir.
_XP_PARRAFO = ("./w:r/w:t | ./w:r/w:tab | ./w:r/w:br | ./w:r/w:cr | ./w:r/w:noBreakHyphen"
               " | ./w:hyperlink/w:r/w:t | ./w:hyperlink/w:r/w:tab | ./w:ins/w:r/w:t"
               " | ./w:sdt/w:sdtContent/w:r/w:t | ./w:smartTag/w:r/w:t | ./w:fldSimple/w:r/w:t"
               " | ./w:ins/w:r/w:tab | ./w:ins/w:r/w:br | ./w:ins/w:r/w:cr | ./w:ins/w:r/w:noBreakHyphen"
               " | ./w:hyperlink/w:ins/w:r/w:t | ./w:hyperlink/w:ins/w:r/w:tab | ./w:hyperlink/w:ins/w:r/w:br"
               " | ./w:sdt/w:sdtContent/w:ins/w:r/w:t | ./w:smartTag/w:ins/w:r/w:t | ./w:fldSimple/w:ins/w:r/w:t"
               " | ./w:moveTo/w:r/w:t | ./w:moveTo/w:r/w:tab")

# Además del conjunto del editor: borrados pendientes (`w:del`), movidos
# (`w:moveFrom`) y `w:ptab`, sin el que los encabezados se pegan.
_XP_LECTURA = (_XP_PARRAFO
               + " | ./w:del/w:r/w:delText | ./w:hyperlink/w:del/w:r/w:delText"
                 " | ./w:sdt/w:sdtContent/w:del/w:r/w:delText | ./w:smartTag/w:del/w:r/w:delText"
                 " | ./w:fldSimple/w:del/w:r/w:delText | ./w:moveFrom/w:r/w:t"
                 " | ./w:r/w:ptab | ./w:ins/w:r/w:ptab | ./w:hyperlink/w:r/w:ptab")

_XP_LECTURA_COMPILADA = None

# Marca con la que se lee lo que contiene cada contenedor de revisión.
_MARCA_DE_REVISION = {"ins": "ins", "moveTo": "ins", "del": "del", "moveFrom": "del"}


def _texto_leido(p) -> str:
    """Texto de un párrafo con sus revisiones a la vista: lo insertado entre `<ins>`
    y lo borrado entre `<del>`, en su sitio.

    Sin revisiones sale igual que `texto_de_trozos`.
    """
    global _XP_LECTURA_COMPILADA
    if _XP_LECTURA_COMPILADA is None:
        # Se compila una sola vez: recompilarla en cada párrafo, como hace `.xpath()`
        # de python-docx, es más lento.
        from lxml import etree
        _XP_LECTURA_COMPILADA = etree.XPath(_XP_LECTURA, namespaces={"w": _W[1:-1]})
    trozos = []  # [marca, texto]; trozos seguidos de igual marca se unen.
    for nodo in _XP_LECTURA_COMPILADA(p):
        nombre = _nombre_local(nodo)
        texto = (nodo.text or "") if nombre == "delText" else ("\t" if nombre == "ptab" else _texto_de_nodo(nodo))
        run = nodo.getparent()
        contenedor = run.getparent() if run is not None else None
        marca = _MARCA_DE_REVISION.get(_nombre_local(contenedor), "") if contenedor is not None else ""
        if trozos and trozos[-1][0] == marca:
            trozos[-1][1] += texto
        else:
            trozos.append([marca, texto])
    salida = []
    for marca, texto in trozos:
        if not marca or not texto.strip():
            # Sin marca, o solo espacios, el trozo se escribe tal cual; un espacio borrado se
            # omite.
            salida.append(texto if marca != "del" else "")
        else:
            salida.append(f"<{marca}>{texto}</{marca}>")
    return "".join(salida)


def _texto_de_contenedor(raiz) -> str:
    """Texto de una celda, encabezado o pie, con `_texto_leido`, en una línea.
    Los cuadros de texto no entran: van dentro de un párrafo.
    """
    lineas = (" ".join(_texto_leido(p).split()) for p in raiz.xpath(".//w:p[not(ancestor::w:p)]"))
    return " ".join(linea for linea in lineas if linea)


def _comentarios_leidos(doc) -> list:
    """Devuelve una línea por comentario del cuerpo, en orden de archivo.
    Las respuestas y los resueltos se marcan según `commentsExtended`.
    """
    try:
        from docx.opc.constants import RELATIONSHIP_TYPE as RT
        from lxml import etree
        raiz = etree.fromstring(doc.part.part_related_by(RT.COMMENTS).blob)
    except Exception:
        return []
    w14, w15 = "{http://schemas.microsoft.com/office/word/2010/wordml}", "{http://schemas.microsoft.com/office/word/2012/wordml}"
    extendidos = {}  # paraId del último párrafo -> (resuelto, es respuesta).
    try:
        ext = etree.fromstring(doc.part.part_related_by(
            "http://schemas.microsoft.com/office/2011/relationships/commentsExtended").blob)
        for ce in ext.iter(w15 + "commentEx"):
            extendidos[(ce.get(w15 + "paraId") or "").upper()] = (
                ce.get(w15 + "done") in ("1", "true"), bool(ce.get(w15 + "paraIdParent")))
    except Exception:
        pass
    senalado, abiertos = {}, set()
    for el in doc.element.body.iter(_W + "commentRangeStart", _W + "commentRangeEnd", _W + "t"):
        if el.tag == _W + "t":
            for i in abiertos:
                senalado[i] = senalado.get(i, "") + (el.text or "")
        elif el.tag == _W + "commentRangeStart":
            abiertos.add(el.get(_W + "id"))
        else:
            abiertos.discard(el.get(_W + "id"))
    salida = []
    for c in raiz.iter(_W + "comment"):
        parrafos = list(c.iter(_W + "p"))
        texto = " ".join(" ".join("".join(t.text or "" for t in p.iter(_W + "t")) for p in parrafos).split())
        if not texto:
            continue
        resuelto, respuesta = extendidos.get((parrafos[-1].get(w14 + "paraId") or "").upper(), (False, False))
        autor = c.get(_W + "author") or "alguien"
        if respuesta:
            salida.append(f"*(Respuesta de {autor}: {texto})*")
            continue
        sobre = " ".join(senalado.get(c.get(_W + "id"), "").split())
        sobre = sobre if len(sobre) <= 80 else sobre[:77] + "..."
        salida.append(f"*(Comentario de {autor}" + (f" sobre «{sobre}»" if sobre else "")
                      + (", resuelto" if resuelto else "") + f": {texto})*")
    return salida


def _word_a_markdown(datos: bytes) -> str:
    """Convierte un Word a Markdown: títulos con `#`, listas con `-` y tablas Markdown.

    Encabezados y pies van al final, una vez. Los comentarios van al final, con su autor.
    """
    from docx import Document
    from docx.table import Table

    doc = Document(io.BytesIO(datos))
    estilos = {s.style_id: (s.name or "") for s in doc.styles}
    # La numeración de una lista puede estar en el párrafo o en su estilo («List
    # Bullet» la lleva en el estilo).
    con_vinetas = set(doc.styles.element.xpath("./w:style[w:pPr/w:numPr]/@w:styleId"))
    partes = []

    def bloques(padre):
        """Párrafos y tablas en orden, entrando en los controles de contenido de bloque (la portada
        y el índice de Word viven ahí).
        """
        for hijo in padre.iterchildren():
            if hijo.tag == _W + "sdt":
                for contenido in hijo.iterchildren(_W + "sdtContent"):
                    yield from bloques(contenido)
            elif hijo.tag in (_W + "p", _W + "tbl"):
                yield hijo

    for el in bloques(doc.element.body):
        if el.tag == _W + "p":
            texto = _texto_leido(el).strip()
            # Los cuadros de texto van en el párrafo que los ancla.
            # Word los guarda dos veces (DrawingML y VML): se lee solo uno.
            for caja in el.xpath(".//*[local-name()='txbxContent'][not(ancestor::*[local-name()='Fallback'])]"):
                dentro = " ".join(_texto_leido(p).strip() for p in caja.iterchildren(_W + "p"))
                if dentro.strip():
                    texto += ("\n" if texto else "") + f"> (cuadro de texto) {' '.join(dentro.split())}"
            if not texto:
                continue
            estilo_id = el.xpath("string(./w:pPr/w:pStyle/@w:val)")
            nombre = estilos.get(estilo_id, estilo_id).lower()
            nivel = 0
            for clave in ("heading ", "título ", "titulo "):
                if nombre.startswith(clave) and nombre[len(clave):].strip().isdigit():
                    nivel = int(nombre[len(clave):].strip())
            if nombre in ("title", "título", "titulo"):
                nivel = 1
            if not nivel:
                contorno = el.xpath("string(./w:pPr/w:outlineLvl/@w:val)")
                if contorno.isdigit() and int(contorno) < 6:
                    nivel = int(contorno) + 1
            if nivel:
                partes.append("#" * min(nivel, 6) + " " + texto)
            elif el.xpath("./w:pPr/w:numPr") or estilo_id in con_vinetas:
                sangria = el.xpath("string(./w:pPr/w:numPr/w:ilvl/@w:val)")
                partes.append("  " * (int(sangria) if sangria.isdigit() else 0) + "- " + texto)
            else:
                partes.append(texto)
        elif el.tag == _W + "tbl":
            filas = []
            for fila in Table(el, doc).rows:
                celdas, vistas = [], set()
                for celda in fila.cells:
                    # python-docx repite una celda combinada: su texto va solo en la primera y el
                    # resto de su anchura queda vacío, para que cada valor siga bajo su columna.
                    if id(celda._tc) in vistas:
                        celdas.append("")
                        continue
                    vistas.add(id(celda._tc))
                    celdas.append(_texto_de_contenedor(celda._tc).replace("|", "/"))
                if any(celdas):
                    filas.append(celdas)
            if filas:
                ancho = max(len(f) for f in filas)
                filas = [f + [""] * (ancho - len(f)) for f in filas]
                lineas = ["| " + " | ".join(filas[0]) + " |",
                          "| " + " | ".join(["---"] * ancho) + " |"]
                lineas += ["| " + " | ".join(f) + " |" for f in filas[1:]]
                partes.append("\n".join(lineas))
    vistos = set()
    for seccion in doc.sections:
        for etiqueta, parte in (("Encabezado", seccion.header), ("Pie de página", seccion.footer)):
            try:
                if parte.is_linked_to_previous:
                    continue
                texto = _texto_de_contenedor(parte._element)
            except Exception:
                continue
            if texto and (etiqueta, texto) not in vistos:
                vistos.add((etiqueta, texto))
                partes.append(f"*({etiqueta}: {texto})*")
    # Un encabezado vinculado al anterior es el de la última sección que lo definió.
    # No se pide a python-docx: crearía uno vacío si no existe.
    try:
        pares = bool(doc.settings.odd_and_even_pages_header_footer)
    except Exception:
        pares = False
    definidos = {}
    for seccion in doc.sections:
        try:
            portada = bool(seccion.different_first_page_header_footer)
        except Exception:
            portada = False
        for clase, nombre, cual, se_ve in (
                ("Encabezado", "first_page_header", "de la primera página", portada),
                ("Pie de página", "first_page_footer", "de la primera página", portada),
                ("Encabezado", "even_page_header", "de las páginas pares", pares),
                ("Pie de página", "even_page_footer", "de las páginas pares", pares)):
            try:
                parte = getattr(seccion, nombre)
                if not parte.is_linked_to_previous:
                    definidos[nombre] = parte._element
                raiz = definidos.get(nombre) if se_ve else None
                texto = _texto_de_contenedor(raiz) if raiz is not None else ""
            except Exception:
                continue
            if texto and (clase, texto) not in vistos:
                vistos.add((clase, texto))
                partes.append(f"*({clase} {cual}: {texto})*")
    partes.extend(_comentarios_leidos(doc))
    return "\n\n".join(partes).strip()


def _de_word(datos: bytes, extension: str) -> tuple:
    if extension == ".doc":
        return "", ("es un Word del formato antiguo (.doc). Guárdalo como "
                    ".docx y lo leo sin problema")
    if extension == ".dotx":
        datos = _plantilla_como_documento(datos)
    try:
        con_forma = _word_a_markdown(datos)
    except Exception:
        # Si python-docx no abre un Word, docx2txt puede sacar su texto: solo mira el XML.
        con_forma = ""
    plano, problema = _word_con_docx2txt(datos)
    # La lectura con forma no debe perder texto: docx2txt saca cajas, campos, controles y notas al
    # pie. Si saca bastante más palabras, gana docx2txt.
    if con_forma and len(plano.split()) <= len(con_forma.split()) * 1.15 + 10:
        return con_forma, ""
    if plano:
        return plano, ""
    return con_forma, ("" if con_forma else problema)


def _word_con_docx2txt(datos: bytes) -> tuple:
    """(texto, problema) de un Word con docx2txt: plano pero completo."""
    try:
        import docx2txt
    except ImportError:
        return "", "falta la librería `docx2txt` para abrir documentos de Word"
    import tempfile
    # docx2txt solo acepta rutas, no bytes: el temporal se borra siempre, también si falla.
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".docx")
    try:
        tmp.write(datos)
        tmp.close()
        return (docx2txt.process(tmp.name) or "").strip(), ""
    except Exception as e:
        return "", f"no pude abrir el Word ({e})"
    finally:
        try:
            os.remove(tmp.name)
        except OSError:
            pass


def _plantilla_como_documento(datos: bytes) -> bytes:
    """Devuelve el paquete de una plantilla (.dotx/.potx/.xltx) con el tipo de su documento.

    Solo cambia `[Content_Types].xml`. Si no es una plantilla o no es un zip, devuelve los mismos
    bytes.
    """
    import zipfile
    try:
        origen = zipfile.ZipFile(io.BytesIO(datos))
        tipos = origen.read("[Content_Types].xml")
    except Exception:
        return datos
    nuevos = tipos
    for viejo, nuevo in _TIPO_DE_PLANTILLA.items():
        nuevos = nuevos.replace(viejo, nuevo)
    if nuevos == tipos:
        return datos
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as destino:
        for info in origen.infolist():
            destino.writestr(info, nuevos if info.filename == "[Content_Types].xml" else origen.read(info))
    return salida.getvalue()


def mismo_fichero(a: str, b: str) -> bool:
    """Indica si `a` y `b` son el mismo fichero, siguiendo también los enlaces.

    Comparar rutas no basta: en Windows `Contrato.docx` y `CONTRATO.docx` son el mismo.
    """
    if os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b)):
        return True
    try:
        return os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b)
    except OSError:
        return False


def plantilla_a_documento(origen: str, destino: str = "") -> str:
    """Escribe el documento de una plantilla y devuelve su ruta.

    `informe.dotx` da `informe.docx` al lado, salvo que se diga `destino`. Un fichero que no es
    plantilla se devuelve tal cual, sin copiar.
    """
    ext = os.path.splitext(origen)[1].lower()
    if ext not in PLANTILLAS:
        return origen
    destino = destino or os.path.splitext(origen)[0] + PLANTILLAS[ext]
    with open(origen, "rb") as f:
        datos = _plantilla_como_documento(f.read())
    with open(destino, "wb") as f:
        f.write(datos)
    return destino


def _de_excel(datos: bytes) -> tuple:
    try:
        import openpyxl
    except ImportError:
        return "", "falta la librería `openpyxl` para abrir hojas de Excel"
    try:
        libro = openpyxl.load_workbook(io.BytesIO(datos), read_only=True,
                                       data_only=True)
    except Exception as e:
        return "", f"no pude abrir la hoja de Excel ({e})"

    partes = []
    for nombre in libro.sheetnames:
        hoja = libro[nombre]
        filas = [f for f in hoja.iter_rows(values_only=True)]
        # Quita las filas vacías del final: Excel guarda muchas tras usar el ratón,
        # y llenarían la salida de «| | | |».
        while filas and all(v is None for v in filas[-1]):
            filas.pop()
        partes.append(f"## Hoja: {nombre}\n")
        if not filas:
            partes.append("*(vacía)*\n")
            continue
        cabecera = [str(c) if c is not None else f"Col {i + 1}"
                    for i, c in enumerate(filas[0])]
        partes.append("| " + " | ".join(cabecera) + " |")
        partes.append("| " + " | ".join(["---"] * len(cabecera)) + " |")
        for fila in filas[1:]:
            valores = [str(c) if c is not None else "" for c in fila]
            valores = (valores + [""] * len(cabecera))[:len(cabecera)]
            partes.append("| " + " | ".join(valores) + " |")
        partes.append("")
    try:
        libro.close()
    except Exception:
        pass
    return "\n".join(partes), ""


def _de_powerpoint(datos: bytes) -> tuple:
    try:
        from pptx import Presentation
    except ImportError:
        return "", "falta la librería `python-pptx` para abrir presentaciones"
    try:
        pres = Presentation(io.BytesIO(datos))
    except Exception as e:
        return "", f"no pude abrir la presentación ({e})"

    partes = []
    for i, diapo in enumerate(pres.slides):
        lineas = []
        for forma in diapo.shapes:
            if getattr(forma, "has_text_frame", False):
                texto = forma.text_frame.text.strip()
                if texto:
                    lineas.append(texto)
            # Incluye las tablas de la diapositiva: suelen tener lo más importante.
            # Sin ellas, una diapositiva de números se leería como vacía.
            if getattr(forma, "has_table", False):
                for fila in forma.table.rows:
                    celdas = [c.text.strip() for c in fila.cells]
                    if any(celdas):
                        lineas.append(" | ".join(celdas))
        # Incluye las notas del ponente, que suelen explicar diapositivas con poco texto.
        try:
            if diapo.has_notes_slide:
                notas = diapo.notes_slide.notes_text_frame.text.strip()
                if notas:
                    lineas.append(f"(notas del ponente) {notas}")
        except Exception:
            pass
        partes.append(f"## Diapositiva {i + 1}\n\n" +
                      ("\n".join(lineas) if lineas else "*(sin texto)*"))
    return "\n\n".join(partes), ""


def de_bytes(datos: bytes, extension: str) -> tuple:
    """Extrae el texto de un documento en memoria; devuelve (texto, problema).

    `problema` es una frase para una persona, vacía si todo fue bien. Los errores se devuelven,
    no se lanzan.
    """
    extension = (extension or "").lower()
    if extension in IMAGENES:
        # Las imágenes no tienen texto: se devuelve un aviso en vez de bytes decodificados.
        # Para enviarlas como foto, usar `preparar_para_el_modelo`.
        return "", "es una imagen (va como foto al modelo)"
    if extension == ".pdf":
        return _de_pdf(datos)
    if extension in (".docx", ".doc", ".dotx"):
        return _de_word(datos, extension)
    if extension in (".xlsx", ".xlsm", ".xltx"):
        return _de_excel(_plantilla_como_documento(datos) if extension == ".xltx" else datos)
    if extension in (".pptx", ".potx"):
        return _de_powerpoint(_plantilla_como_documento(datos) if extension == ".potx" else datos)
    if extension in AUDIOS:
        try:
            from core import oido
            import tempfile
            with tempfile.NamedTemporaryFile(suffix=extension, delete=False) as f_tmp:
                f_tmp.write(datos)
                tmp_name = f_tmp.name
            try:
                texto = oido.a_texto(tmp_name)
                if texto and str(texto).strip():
                    return str(texto).strip(), ""
            finally:
                if os.path.isfile(tmp_name):
                    try:
                        os.unlink(tmp_name)
                    except Exception:
                        pass
        except Exception:
            pass
        return "", "no se pudo transcribir el audio (demasiado ruidoso o inaudible)"
    if extension in NOMBRES:
        return _texto_plano(datos).strip(), ""
    return "", f"no sé leer archivos «{extension or 'sin extensión'}»"


# Un PDF escaneado o una imagen no tienen texto que extraer: se renderizan a foto, que el modelo ve
# por el mismo `image_url` que las capturas.

def _redimensionar_png(datos_png: bytes) -> bytes:
    """Baja el ancho de la imagen a `ANCHO_MAXIMO_FOTO` si se pasa, y devuelve PNG.
    Sin Pillow, la devuelve sin cambios.
    """
    try:
        from PIL import Image
        import io as _io
        img = Image.open(_io.BytesIO(datos_png))
        if img.width > ANCHO_MAXIMO_FOTO:
            alto = int(img.height * ANCHO_MAXIMO_FOTO / img.width)
            img = img.resize((ANCHO_MAXIMO_FOTO, alto), Image.LANCZOS)
        salida = _io.BytesIO()
        img.convert("RGB").save(salida, format="PNG")
        return salida.getvalue()
    except Exception:
        return datos_png


def _pdf_a_imagenes(datos: bytes) -> list:
    """Renderiza las páginas de un PDF a PNG, para los escaneados sin texto.

    Devuelve `{"b64":..., "mime":"image/png"}` por página, hasta `MAXIMO_PAGINAS_COMO_FOTO`;
    vacía si falla. Usa PyMuPDF (`fitz`).
    """
    try:
        import fitz
    except ImportError:
        return []
    import base64
    imagenes = []
    try:
        doc = fitz.open(stream=datos, filetype="pdf")
    except Exception:
        return []
    try:
        for pagina in doc:
            if len(imagenes) >= MAXIMO_PAGINAS_COMO_FOTO:
                break
            try:
                pix = pagina.get_pixmap(dpi=150)
                png = _redimensionar_png(pix.tobytes("png"))
                imagenes.append({"b64": base64.b64encode(png).decode("ascii"),
                                 "mime": "image/png"})
            except Exception:
                continue
    finally:
        doc.close()
    return imagenes


def _imagen_de_fichero(datos: bytes, extension: str) -> list:
    """Un fichero de imagen del disco, listo para el modelo (PNG, acotado)."""
    import base64
    png = _redimensionar_png(datos)
    return [{"b64": base64.b64encode(png).decode("ascii"), "mime": "image/png"}]


def preparar_para_el_modelo(ruta: str, tope_texto: int = 40000) -> dict:
    """Prepara un fichero para un turno: con texto va como Markdown; sin texto, como foto.

    Devuelve clase («texto», «imagen» o «error»), nombre, tipo, texto, imagenes [{b64, mime}],
    nota y problema.
    """
    base = {"ruta": ruta, "nombre": os.path.basename(ruta),
            "tipo": nombre_del_tipo(ruta), "clase": "error",
            "texto": "", "imagenes": [], "nota": "", "problema": ""}
    extension = os.path.splitext(ruta)[1].lower()

    if not os.path.isfile(ruta):
        base["problema"] = "ese archivo no existe"
        return base
    tamano = os.path.getsize(ruta)
    if tamano == 0:
        base["problema"] = "el archivo está vacío"
        return base
    if tamano > MAXIMO_MB * 1024 * 1024:
        base["problema"] = f"pesa {tamano/1024/1024:.0f} MB y el tope son {MAXIMO_MB}"
        return base

    if extension in IMAGENES:
        try:
            with open(ruta, "rb") as f:
                datos = f.read()
        except OSError as e:
            base["problema"] = f"no pude abrirlo ({e})"
            return base
        imgs = _imagen_de_fichero(datos, extension)
        if not imgs:
            base["problema"] = "no pude preparar la imagen"
            return base
        base.update(clase="imagen", imagenes=imgs,
                    nota=f"[imagen adjunta: {base['nombre']}]")
        return base

    doc = leer(ruta)
    base["tipo"] = doc["tipo"]

    sin_texto = (doc["problema"] and (
        "no tiene texto" in doc["problema"] or "escaneadas" in doc["problema"]))
    if sin_texto and extension == ".pdf":
        try:
            with open(ruta, "rb") as f:
                imgs = _pdf_a_imagenes(f.read())
        except OSError:
            imgs = []
        if imgs:
            base.update(clase="imagen", imagenes=imgs,
                        nota=f"[{base['tipo']} escaneado: {base['nombre']} — "
                             f"{len(imgs)} página(s) como imagen]")
            return base
        base["problema"] = doc["problema"]
        return base

    if doc["problema"]:
        base["problema"] = doc["problema"]
        return base

    base.update(clase="texto", texto=para_el_modelo(doc, tope=tope_texto),
                texto_completo=doc.get("texto") or "",
                palabras=doc.get("palabras", 0),
                nota=f"[{doc['tipo']}: {doc['nombre']}]")
    return base


def leer(ruta: str) -> dict:
    """Lee un fichero del disco y devuelve siempre un diccionario con `tipo`, `nombre`, `texto`,
    `problema` y `palabras`.

    Nunca lanza; quien lo llama no necesita un `try`.
    """
    resultado = {"ruta": ruta, "nombre": os.path.basename(ruta),
                 "tipo": nombre_del_tipo(ruta), "texto": "", "problema": "",
                 "palabras": 0}

    if not os.path.isfile(ruta):
        resultado["problema"] = "ese archivo no existe"
        return resultado

    extension = os.path.splitext(ruta)[1].lower()
    if extension not in NOMBRES:
        resultado["problema"] = (
            f"no sé leer archivos «{extension or 'sin extensión'}». Sé abrir "
            f"PDF, Word, Excel, PowerPoint y cualquier archivo de texto")
        return resultado

    tamano = os.path.getsize(ruta)
    if tamano > MAXIMO_MB * 1024 * 1024:
        resultado["problema"] = (
            f"pesa {tamano / 1024 / 1024:.0f} MB y el tope son {MAXIMO_MB}")
        return resultado
    if tamano == 0:
        resultado["problema"] = "el archivo está vacío"
        return resultado

    try:
        with open(ruta, "rb") as f:
            datos = f.read()
    except OSError as e:
        resultado["problema"] = f"no pude abrirlo ({e})"
        return resultado

    texto, problema = de_bytes(datos, extension)
    resultado["texto"] = texto
    resultado["problema"] = problema
    resultado["palabras"] = len(texto.split()) if texto else 0
    if not problema and not texto.strip():
        resultado["problema"] = "no tiene texto dentro"
    return resultado


def para_el_modelo(doc: dict, tope: int = 40000) -> str:
    """Devuelve el documento listo para un turno, con su tipo escrito arriba.

    Si el texto se recorta por `tope`, lo indica y dice cuánto falta. Un libro entero no cabe en
    una conversación.
    """
    texto = doc.get("texto") or ""
    cabecera = f"[{doc.get('tipo', 'archivo')}: {doc.get('nombre', '')}"
    if doc.get("palabras"):
        cabecera += f" · {doc['palabras']} palabras"
    cabecera += "]"

    if len(texto) <= tope:
        return f"{cabecera}\n\n{texto}"

    cortado = texto[:tope]
    ultimo = cortado.rfind("\n")
    if ultimo > tope * 0.8:
        cortado = cortado[:ultimo]
    faltan = len(texto) - len(cortado)
    paginas = re.findall(r"^## Página (\d+)", cortado, re.M)
    hasta = f" (llega hasta la página {paginas[-1]})" if paginas else ""
    return (f"{cabecera}\n\n{cortado}\n\n"
            f"[…AQUÍ SE CORTÓ{hasta}: quedan {faltan} caracteres del documento que NO "
            f"estás viendo. Si lo que te preguntan puede estar en esa parte, dilo en vez de "
            f"responder que no aparece, y para leer el resto delégalo: el documento entero está "
            f"guardado y el Agente OS lo lee completo con abrir_documento o read_file.]")


# Una frase buscada puede cruzar trozos de formato: son los nodos del párrafo en orden.
# Texto (`w:t`, `a:t`) y nodos fijos (`w:tab`, `w:br`, `a:br`).

# Nodos sin texto propio y cómo se leen.
_TROZOS_FIJOS = {"tab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-"}

# Al buscar se igualan espacios duros, comillas y rayas; nunca al escribir.
# Son cambios de un carácter, así que las posiciones no cambian.
_IGUALES_AL_BUSCAR = str.maketrans({chr(0xA0): " ", chr(0x202F): " ", "’": "'", "‘": "'",
                                    "“": '"', "”": '"', "–": "-", "—": "-"})

# El cambio mínimo va por palabras y tramos de espacios.
# Cada tabulador o salto es un tramo propio: «⇥⇥» a «⇥Ana» no reescribe los dos.
_PALABRA = re.compile(r"[\t\n]|[^\S\t\n]+|\w+|[^\w\s]")

_XML_ESPACIO = "{http://www.w3.org/XML/1998/namespace}space"


def _nombre_local(nodo) -> str:
    etiqueta = getattr(nodo, "tag", "")
    return etiqueta.rsplit("}", 1)[-1] if isinstance(etiqueta, str) else ""


def _texto_de_nodo(nodo) -> str:
    nombre = _nombre_local(nodo)
    if nombre == "t":
        return nodo.text or ""
    return _TROZOS_FIJOS.get(nombre, "")


def texto_de_trozos(nodos) -> str:
    """El texto de un párrafo tal como lo busca `reemplazar_en_trozos`."""
    return "".join(_texto_de_nodo(n) for n in nodos)


def _escribir_trozo(nodo, texto: str) -> None:
    nodo.text = texto
    # Word y Excel descartan los espacios del borde sin `xml:space="preserve"`.
    # DrawingML (PowerPoint) no usa ese atributo.
    if "drawingml" not in str(getattr(nodo, "tag", "")):
        nodo.set(_XML_ESPACIO, "preserve")


def _tramos_que_cambian(viejo: str, nuevo: str) -> list:
    """Tramos de `viejo` que cambian a `nuevo`, palabra a palabra: [(desde, hasta, texto)].

    Las posiciones van en `viejo`, del último al primero.
    """
    import difflib
    tv = _PALABRA.findall(viejo.translate(_IGUALES_AL_BUSCAR))
    tn = _PALABRA.findall(nuevo.translate(_IGUALES_AL_BUSCAR))
    pv, pn = [0], [0]
    for t in tv:
        pv.append(pv[-1] + len(t))
    for t in tn:
        pn.append(pn[-1] + len(t))
    tramos = [(pv[i1], pv[i2], nuevo[pn[j1]:pn[j2]])
              for etiqueta, i1, i2, j1, j2 in difflib.SequenceMatcher(None, tv, tn, autojunk=False).get_opcodes()
              if etiqueta != "equal"]
    return tramos[::-1]


def reemplazar_en_trozos(nodos, buscar: str, nuevo: str, max_veces: Optional[int] = None) -> int:
    """Cambia `buscar` por `nuevo` en el párrafo `nodos`, con su formato; devuelve cuántas cambió.

    Solo toca lo que difiere, de la última a la primera; un nodo fijo dentro de lo cambiado se
    quita.
    """
    nodos = list(nodos or [])
    if not buscar or not nodos:
        return 0
    textos = [_texto_de_nodo(n) for n in nodos]
    fijo = [_nombre_local(n) != "t" for n in nodos]
    completo = "".join(textos)
    donde, aguja = completo.translate(_IGUALES_AL_BUSCAR), buscar.translate(_IGUALES_AL_BUSCAR)
    coincidencias = []
    i = donde.find(aguja)
    while i >= 0 and (max_veces is None or len(coincidencias) < max_veces):
        coincidencias.append(i)
        i = donde.find(aguja, i + len(aguja))
    if not coincidencias:
        return 0

    inicios, acumulado = [], 0
    for t in textos:
        inicios.append(acumulado)
        acumulado += len(t)
    originales = list(textos)
    quitar = set()

    def editable_con(pos: int) -> Optional[int]:
        """El trozo de texto (no fijo) que contiene el carácter `pos`."""
        for k, t in enumerate(originales):
            if t and not fijo[k] and inicios[k] <= pos < inicios[k] + len(t):
                return k
        return None

    def anfitrion(desde: int, hasta: int):
        """Dónde escribir un tramo sin texto editable propio: (trozo, posición dentro de él).

        Manda el texto de justo antes, como al teclear.
        """
        k = editable_con(desde - 1) if desde > 0 else None
        if k is not None:
            return k, desde - inicios[k]
        k = editable_con(hasta)
        if k is not None:
            return k, hasta - inicios[k]
        antes = [k for k in range(len(nodos)) if not fijo[k] and inicios[k] <= desde]
        despues = [k for k in range(len(nodos)) if not fijo[k] and inicios[k] >= hasta]
        if antes:
            return antes[-1], len(originales[antes[-1]])
        if despues:
            return despues[0], 0
        return None, 0

    fallidas = set()
    for inicio in reversed(coincidencias):
        fin = inicio + len(buscar)
        for a, b, pieza in _tramos_que_cambian(completo[inicio:fin], nuevo):
            a, b = inicio + a, inicio + b
            tocados = [k for k, t in enumerate(originales)
                       if t and inicios[k] < b and a < inicios[k] + len(t)] if b > a else []
            primero = next((k for k in tocados if not fijo[k]), None)
            if primero is None and pieza:
                # Solo nodos fijos cambiados: el texto nuevo va en un trozo propio junto al nodo.
                # Nunca en el texto vecino al otro lado de un salto.
                fijos = [k for k in tocados if fijo[k]]
                if not (fijos and _trozo_junto_a(nodos[fijos[0]], pieza) is not None):
                    k, pos = anfitrion(a, b)
                    if k is None:
                        fallidas.add(inicio)
                        continue
                    textos[k] = textos[k][:pos] + pieza + textos[k][pos:]
            for k in tocados:
                if fijo[k]:
                    quitar.add(k)
                    continue
                desde = max(a, inicios[k]) - inicios[k]
                hasta = min(b, inicios[k] + len(originales[k])) - inicios[k]
                textos[k] = textos[k][:desde] + (pieza if k == primero else "") + textos[k][hasta:]

    for k, nodo in enumerate(nodos):
        if k in quitar:
            padre = nodo.getparent()
            if padre is not None:
                padre.remove(nodo)
        elif not fijo[k] and textos[k] != originales[k]:
            _escribir_trozo(nodo, textos[k])
    return len(coincidencias) - len(fallidas)


def _trozo_junto_a(fijo, texto: str):
    """Trozo con `texto` justo antes del nodo fijo `fijo`; None si no hay dónde ponerlo.

    En Word basta un `w:t` junto al tabulador. En PowerPoint, `a:br` cuelga del párrafo: hace
    falta un run entero.
    """
    import copy
    padre = fijo.getparent()
    if padre is None:
        return None
    espacio = fijo.tag.rsplit("}", 1)[0] + "}" if "}" in fijo.tag else ""
    if _nombre_local(padre) == "r":
        trozo = padre.makeelement(espacio + "t", {})
        padre.insert(padre.index(fijo), trozo)
        _escribir_trozo(trozo, texto)
        return trozo
    if _nombre_local(padre) == "p" and "drawingml" in espacio:
        run = padre.makeelement(espacio + "r", {})
        formato = fijo.find(espacio + "rPr")
        if formato is not None:
            run.append(copy.deepcopy(formato))
        trozo = run.makeelement(espacio + "t", {})
        run.append(trozo)
        padre.insert(padre.index(fijo), run)
        _escribir_trozo(trozo, texto)
        return trozo
    return None


# Generadores: `inspeccionar_<tipo>`, `editar_<tipo>` ({aplicados, fallidos, guardado}) y
# `ACCIONES_<TIPO>`. El editor nunca escribe sobre `origen`.
EDITABLES = {".docx": "docx", ".dotx": "docx", ".pptx": "pptx", ".potx": "pptx",
             ".xlsx": "xlsx", ".xlsm": "xlsx", ".xltx": "xlsx", ".pdf": "pdf"}


def _generador_de(ruta: str):
    """(módulo, tipo) del generador que edita este formato, o (None, "") si no hay."""
    import importlib
    tipo = EDITABLES.get(os.path.splitext(ruta)[1].lower(), "")
    if not tipo:
        return None, ""
    try:
        return importlib.import_module(f"herramientas.generador_{tipo}"), tipo
    except Exception:
        return None, tipo


def acciones_de(ruta: str) -> dict:
    """Las acciones que admite `editar` para este formato: {nombre: qué hace}."""
    modulo, tipo = _generador_de(ruta)
    return dict(getattr(modulo, f"ACCIONES_{tipo.upper()}", {}) or {}) if modulo else {}


def inspeccionar(ruta: str, desde: int = 0) -> str:
    """Devuelve la estructura de un documento, con un id por bloque, para pedir cambios.

    Una plantilla se mira como su documento. Si el formato no tiene editor, lo dice en vez de
    lanzar.
    """
    modulo, tipo = _generador_de(ruta)
    funcion = getattr(modulo, f"inspeccionar_{tipo}", None) if modulo else None
    if funcion is None:
        if os.path.splitext(ruta)[1].lower() not in NOMBRES:
            return (f"[ERROR] No sé abrir «{os.path.basename(ruta)}». Se abren Word, PowerPoint, "
                    f"Excel (y sus plantillas) y PDF.")
        doc = leer(ruta)
        return (f"[{doc['tipo']}: {doc['nombre']} — este formato no tiene editor: solo se lee y se mira]\n\n"
                + (doc["texto"] or doc["problema"])[:11000])
    if os.path.splitext(ruta)[1].lower() in PLANTILLAS:
        import tempfile
        carpeta = tempfile.mkdtemp(prefix="atlas_plantilla_")
        try:
            return funcion(plantilla_a_documento(ruta, os.path.join(
                carpeta, "plantilla" + PLANTILLAS[os.path.splitext(ruta)[1].lower()])), desde=desde)
        finally:
            import shutil
            shutil.rmtree(carpeta, ignore_errors=True)
    return funcion(ruta, desde=desde)


def editar(origen: str, destino: str, cambios: list) -> dict:
    """Aplica `cambios` a una COPIA de `origen` y la escribe en `destino`. Nunca lanza: lo que falle
    va en `fallidos`, con palabras.

    Una plantilla (.dotx) sale como su documento (.docx).
    """
    vacio = {"aplicados": [], "fallidos": [], "guardado": False}
    if mismo_fichero(origen, destino):
        vacio["fallidos"].append("el destino no puede ser el mismo fichero que el original")
        return vacio
    modulo, tipo = _generador_de(origen)
    funcion = getattr(modulo, f"editar_{tipo}", None) if modulo else None
    if funcion is None:
        vacio["fallidos"].append(f"no hay editor para «{os.path.splitext(origen)[1]}»")
        return vacio
    import tempfile
    import shutil
    carpeta = None
    try:
        ext = os.path.splitext(origen)[1].lower()
        if ext in PLANTILLAS:
            carpeta = tempfile.mkdtemp(prefix="atlas_plantilla_")
            origen = plantilla_a_documento(origen, os.path.join(carpeta, "plantilla" + PLANTILLAS[ext]))
        informe = funcion(origen, destino, cambios) or {}
        for clave, defecto in vacio.items():
            informe.setdefault(clave, list(defecto) if isinstance(defecto, list) else defecto)
        return informe
    except Exception as e:
        vacio["fallidos"].append(f"el editor falló: {e}")
        return vacio
    finally:
        if carpeta:
            shutil.rmtree(carpeta, ignore_errors=True)


# Word, PowerPoint y Excel: PDF por COM si hay Office, si no LibreOffice.
# COPIA en carpeta corta (260 caracteres), de una en una (`_UNA_CONVERSION`).

# Columnas, filas y (ancho, alto) de cada miniatura de una hoja de contactos.
_HOJA_DE_PAGINAS = (3, 2, (500, 647))
_HOJA_DE_DIAPOSITIVAS = (3, 3, (533, 300))
_ALTO_ROTULO = 28
MAX_HOJAS_DE_FOTOS = 3
MAX_PAGINAS_GRANDES = 4
# Rejillas de miniaturas, cada vez más densas, del tamaño de hoja: tres hojas cubren el documento.
# Más allá de la última, se dice qué falta.
_REJILLAS_DE_PAGINAS = ((3, 2), (4, 3), (5, 4), (6, 5))
_REJILLAS_DE_DIAPOSITIVAS = ((3, 3), (4, 4), (5, 5))
# Páginas que caben en las miniaturas (90).
# Una exportación de escritorio no pasa de ahí: las de detrás no se verían y la alargarían.
MAX_PAGINAS_EN_MINIATURAS = _REJILLAS_DE_PAGINAS[-1][0] * _REJILLAS_DE_PAGINAS[-1][1] * MAX_HOJAS_DE_FOTOS
LADO_PAGINA_GRANDE = 1568
SEGUNDOS_CONVERSION = 150

_APLICACION_COM = {
    ".docx": ("Word.Application", "WINWORD.EXE"), ".docm": ("Word.Application", "WINWORD.EXE"),
    ".dotx": ("Word.Application", "WINWORD.EXE"), ".doc": ("Word.Application", "WINWORD.EXE"),
    ".rtf": ("Word.Application", "WINWORD.EXE"),
    ".pptx": ("PowerPoint.Application", "POWERPNT.EXE"), ".potx": ("PowerPoint.Application", "POWERPNT.EXE"),
    ".ppt": ("PowerPoint.Application", "POWERPNT.EXE"),
    ".xlsx": ("Excel.Application", "EXCEL.EXE"), ".xlsm": ("Excel.Application", "EXCEL.EXE"),
    ".xltx": ("Excel.Application", "EXCEL.EXE"), ".xls": ("Excel.Application", "EXCEL.EXE"),
}
CON_FOTOS = set(_APLICACION_COM) | {".pdf"}

_UNA_CONVERSION = threading.Lock()

# Con revisiones o comentarios, la foto muestra las marcas como Word («Todas las marcas»).
# Sin ellas, la conversión no cambia.

# Revisiones y comentarios que hacen que Word enseñe marcas; solo en las partes que se ven.
# No incluye `w:tblGridChange`, que Word no marca.
_RE_MARCAS_DE_WORD = re.compile(
    rb"<w:(?:ins|del|moveFrom|moveTo|rPrChange|pPrChange|sectPrChange|tblPrChange|trPrChange|tcPrChange"
    rb"|tblPrExChange|numberingChange|cellIns|cellDel|cellMerge|comment|commentReference)[\s/>]")
_PARTES_CON_MARCAS = re.compile(r"word/(?:document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml$")

# Vista de Word «Todas las marcas»: texto final y cambios en línea.
# (wdRevisionsMarkupAll = 2, wdRevisionsViewFinal = 0, wdMixedRevisions = 2).
_VISTA_CON_MARCAS = (("filtro", "Markup", 2), ("filtro", "View", 0),
                     ("vista", "ShowRevisionsAndComments", True), ("vista", "ShowInsertionsAndDeletions", True),
                     ("vista", "ShowComments", True), ("vista", "ShowFormatChanges", True),
                     ("vista", "MarkupMode", 2))


def _word_con_marcas(datos: bytes, ext: str) -> Optional[bool]:
    """Indica si el documento tiene revisiones o comentarios; None si no se sabe sin abrirlo.

    Un .doc o un .rtf no es un zip: lo cuenta Word al abrir.
    """
    if ext not in (".docx", ".docm", ".dotx"):
        return None
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(datos)) as z:
            return any(_PARTES_CON_MARCAS.match(n) and _RE_MARCAS_DE_WORD.search(z.read(n))
                       for n in z.namelist())
    except Exception:
        return False


def _exportar_word_con_marcas(doc, salida: str) -> None:
    """Exporta a PDF un Word por COM con las marcas a la vista; restaura la vista al terminar.

    `ExportAsFixedFormat` saca lo que muestra la ventana: sin ventana, los comentarios van
    ocultos.
    """
    try:
        ventana = doc.ActiveWindow
    except Exception:
        ventana = doc.Windows(1)
    vista = ventana.View
    objetos = {"vista": vista, "filtro": None}
    try:
        objetos["filtro"] = vista.RevisionsFilter  # Word 2013 en adelante
    except Exception:
        pass
    antes = []
    for cual, propiedad, valor in _VISTA_CON_MARCAS:
        objeto = objetos.get(cual)
        if objeto is None:
            continue
        try:
            previo = getattr(objeto, propiedad)
            setattr(objeto, propiedad, valor)
            antes.append((objeto, propiedad, previo))
        except Exception:
            pass
    try:
        doc.ExportAsFixedFormat(OutputFileName=salida, ExportFormat=17, Item=7)  # wdExportDocumentWithMarkup
    finally:
        for objeto, propiedad, previo in reversed(antes):
            try:
                setattr(objeto, propiedad, previo)
            except Exception:
                pass

# Perfil de LibreOffice para documentos no fiables: sin macros, sin actualizar vínculos
# y sin red (proxy a un puerto muerto).
_AJUSTES_LIBREOFFICE = (
    ("/org.openoffice.Office.Common/Security/Scripting", "MacroSecurityLevel", "3"),
    ("/org.openoffice.Office.Common/Security/Scripting", "DisableMacrosExecution", "true"),
    ("/org.openoffice.Office.Common/Security/Scripting", "BlockUntrustedRefererLinks", "true"),
    ("/org.openoffice.Office.Writer/Content/Update", "Link", "0"),
    ("/org.openoffice.Office.Calc/Content/Update", "Link", "1"),
    ("/org.openoffice.Inet/Settings", "ooInetProxyType", "2"),
    ("/org.openoffice.Inet/Settings", "ooInetHTTPProxyName", "127.0.0.1"),
    ("/org.openoffice.Inet/Settings", "ooInetHTTPProxyPort", "9"),
    ("/org.openoffice.Inet/Settings", "ooInetHTTPSProxyName", "127.0.0.1"),
    ("/org.openoffice.Inet/Settings", "ooInetHTTPSProxyPort", "9"),
)


def ruta_soffice() -> str:
    """LibreOffice si está (`ATLAS_SOFFICE`, la carpeta típica o el PATH); "" si no."""
    import shutil
    propia = (os.environ.get("ATLAS_SOFFICE") or "").strip()
    for candidato in ([propia] if propia else []) + [
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"]:
        if candidato and os.path.isfile(candidato):
            return candidato
    return shutil.which("soffice") or shutil.which("libreoffice") or ""


def office_por_com(ext: str) -> bool:
    """¿Hay un Office instalado que convierta este formato por COM? Solo Windows."""
    app = _APLICACION_COM.get((ext or "").lower())
    if os.name != "nt" or not app:
        return False
    try:
        import importlib.util
        import winreg
        if importlib.util.find_spec("win32com") is None:
            return False
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{app[1]}"):
            return True
    except (ImportError, OSError):
        return False


def _pids_de(ejecutable: str) -> set:
    try:
        import psutil
        return {p.pid for p in psutil.process_iter(["name"])
                if (p.info.get("name") or "").lower() == ejecutable.lower()}
    except Exception:
        return set()


def _convertir_por_com(entrada: str, salida: str, resultado: dict, marcas: Optional[bool] = False) -> None:
    """Convierte a PDF con una instancia propia de Office.

    `marcas` (solo Word): True incluye las marcas; None lo decide Word.
    PowerPoint: una sola instancia; solo se termina el PID que lanza Atlas.
    """
    progid, ejecutable = _APLICACION_COM[os.path.splitext(entrada)[1].lower()]
    import pythoncom
    import win32com.client as com
    pythoncom.CoInitialize()
    app, lanzada = None, False
    try:
        antes = _pids_de(ejecutable)
        app = com.DispatchEx(progid)
        nuevos = _pids_de(ejecutable) - antes
        if nuevos:
            resultado["pid"] = max(nuevos)
            lanzada = True
        try:
            app.AutomationSecurity = 3
        except Exception:
            pass
        if progid.startswith("Word"):
            app.Visible = False
            app.DisplayAlerts = 0
            # Clave falsa para que Office no se detenga en un diálogo de contraseña: si el
            # documento no tiene clave, se ignora; si la tiene, falla al instante.
            doc = app.Documents.Open(entrada, ConfirmConversions=False, ReadOnly=True,
                                     AddToRecentFiles=False, Visible=False, NoEncodingDialog=True,
                                     PasswordDocument=_CLAVE_FALSA, PasswordTemplate=_CLAVE_FALSA)
            try:
                # Un índice recién creado está vacío hasta que Word lo rellena: se actualiza antes
                # de exportar.
                for indice in doc.TablesOfContents:
                    try:
                        indice.Update()
                    except Exception:
                        pass
                if marcas is None:
                    try:
                        marcas = doc.Revisions.Count > 0 or doc.Comments.Count > 0
                    except Exception:
                        marcas = False
                if marcas:
                    _exportar_word_con_marcas(doc, salida)
                    resultado["marcas"] = True
                else:
                    doc.ExportAsFixedFormat(salida, 17)  # wdExportFormatPDF
            finally:
                doc.Close(0)
        elif progid.startswith("Excel"):
            app.Visible = False
            app.DisplayAlerts = False
            libro = app.Workbooks.Open(entrada, UpdateLinks=0, ReadOnly=True, Password=_CLAVE_FALSA,
                                       IgnoreReadOnlyRecommended=True)
            try:
                libro.ExportAsFixedFormat(0, salida)  # xlTypePDF
            finally:
                libro.Close(False)
        else:
            pres = app.Presentations.Open(entrada, ReadOnly=True, Untitled=False, WithWindow=False)
            try:
                pres.SaveAs(salida, 32)  # ppSaveAsPDF
            finally:
                pres.Close()
        resultado["ok"] = os.path.isfile(salida)
    except Exception as e:
        resultado["error"] = str(e)
    finally:
        if app is not None and lanzada:
            try:
                if not progid.startswith("PowerPoint") or app.Presentations.Count == 0:
                    app.Quit()
            except Exception:
                pass
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass


# Clave que se pasa a Office al abrir: un documento sin clave la ignora, y uno con clave falla al
# momento.
_CLAVE_FALSA = "atlas-sin-clave-0"

# Hilo de la conversión por COM. Un PowerPoint ajeno colgado no se puede matar:
# mientras el hilo viva no se lanza otro, que se colgaría detrás.
_HILO_COM: Optional[threading.Thread] = None


def _quitar_externos(ruta: str) -> None:
    """Corta en la COPIA las relaciones externas que Office iría a buscar al abrirla.

    Una plantilla adjunta por red o `http://` haría salir a Word (NTLM, IP). Los `hyperlink` se
    dejan: no se buscan solos.
    """
    import zipfile
    try:
        with zipfile.ZipFile(ruta) as z:
            infos = z.infolist()
            partes = {i.filename: z.read(i.filename) for i in infos}
    except Exception:
        return
    patron = re.compile(rb'<Relationship\b[^>]*TargetMode="External"[^>]*/?>')

    def cortar(m):
        if b"/hyperlink" in m.group(0):
            return m.group(0)
        return re.sub(rb'Target="[^"]*"', b'Target="atlas-externo-cortado"', m.group(0))

    cambiadas = False
    for nombre, datos in partes.items():
        if nombre.endswith(".rels"):
            nuevos = patron.sub(cortar, datos)
            if nuevos != datos:
                partes[nombre], cambiadas = nuevos, True
    if cambiadas:
        with zipfile.ZipFile(ruta, "w", zipfile.ZIP_DEFLATED) as z:
            for info in infos:
                z.writestr(info, partes[info.filename])


def _pdf_por_com(entrada: str, salida: str, segundos: int, marcas: Optional[bool] = False) -> str:
    """"" si dejó el PDF; si no, por qué."""
    global _HILO_COM
    if _HILO_COM is not None and _HILO_COM.is_alive():
        return "Office sigue ocupado con una conversión anterior que no terminó; inténtalo en un momento"
    resultado: dict = {}
    hilo = threading.Thread(target=_convertir_por_com, args=(entrada, salida, resultado, marcas),
                            daemon=True, name="atlas-office-a-pdf")
    _HILO_COM = hilo
    hilo.start()
    hilo.join(segundos)
    if hilo.is_alive():
        pid = resultado.get("pid")
        if pid:
            try:
                import psutil
                psutil.Process(pid).kill()
            except Exception:
                pass
        return f"Office no terminó de convertirlo en {segundos} s"
    if resultado.get("ok"):
        return ""
    return f"Office no pudo convertirlo ({resultado.get('error') or 'sin PDF'})"


# Filtro de PDF de Writer: los comentarios salen como notas (`ExportNotes`).
# Requiere LibreOffice 7.4 o superior. No usar `ExportNotesInMargin`.
_FILTRO_PDF_CON_COMENTARIOS = 'pdf:writer_pdf_Export:{"ExportNotes":{"type":"boolean","value":"true"}}'


def _notas_al_margen(ruta_pdf: str) -> None:
    """Pinta las notas de cada página en un margen a la derecha; sin notas no toca el fichero.

    Leer una nota de PyMuPDF tras cambiar su página falla: se copian antes y se compone un PDF
    nuevo.
    """
    try:
        import fitz
        origen = fitz.open(ruta_pdf)
        try:
            notas = []
            for pg in origen:
                notas.append([(tuple(a.rect), str((a.info or {}).get("title") or "Comentario").strip(),
                               str((a.info or {}).get("content") or "").strip())
                              for a in pg.annots() if a.type[0] == fitz.PDF_ANNOT_TEXT])
            if not any(notas):
                return
            ANCHO = 190.0
            nuevo = fitz.open()
            try:
                for i, pg in enumerate(origen):
                    w, h = pg.rect.width, pg.rect.height
                    extra = ANCHO if notas[i] else 0.0
                    hoja = nuevo.new_page(width=w + extra, height=h)
                    hoja.show_pdf_page(fitz.Rect(0, 0, w, h), origen, i)
                    if not extra:
                        continue
                    hoja.draw_rect(fitz.Rect(w, 0, w + ANCHO, h), color=None, fill=(0.96, 0.96, 0.96))
                    y = 24.0
                    for (x0, y0, x1, _y1), autor, texto in sorted(notas[i], key=lambda n: n[0][1]):
                        rotulo = f"{autor.rstrip(', ')}: {texto}"
                        y = max(y, y0)
                        alto = 14 + 11 * (len(rotulo) // 34 + 1)
                        globo = fitz.Rect(w + 8, y, w + ANCHO - 8, min(y + alto, h - 4))
                        hoja.draw_rect(globo, color=(0.75, 0.2, 0.2), fill=(1, 0.95, 0.95), width=0.8)
                        hoja.insert_textbox(fitz.Rect(globo.x0 + 4, globo.y0 + 3, globo.x1 - 4, globo.y1 - 2),
                                            rotulo, fontsize=8, color=(0.2, 0.2, 0.2))
                        hoja.draw_line(fitz.Point(x1, y0 + 4), fitz.Point(globo.x0, globo.y0 + 6),
                                       color=(0.75, 0.2, 0.2), width=0.6)
                        y = globo.y1 + 6
                nuevo.save(ruta_pdf + ".margen")
            finally:
                nuevo.close()
        finally:
            origen.close()
        os.replace(ruta_pdf + ".margen", ruta_pdf)
    except Exception as e:
        import logging
        logging.getLogger(__name__).debug(f"no pude pintar las notas al margen: {e}")


def _pdf_por_libreoffice(soffice: str, entrada: str, carpeta: str, segundos: int,
                         marcas: Optional[bool] = False) -> str:
    """Cadena vacía si deja `<carpeta>/salida/<nombre>.pdf`; si no, el motivo.

    Con `marcas` pide los comentarios al margen; si esa opción falla, repite sin ella.
    """
    if marcas and os.path.splitext(entrada)[1].lower() in (".docx", ".docm", ".dotx", ".doc", ".rtf"):
        problema = _lanzar_libreoffice(soffice, entrada, carpeta, segundos, _FILTRO_PDF_CON_COMENTARIOS)
        if not problema:
            from pathlib import Path
            _notas_al_margen(str(Path(carpeta) / "salida" / (Path(entrada).stem + ".pdf")))
        if not problema or "no terminó" in problema:
            return problema
    return _lanzar_libreoffice(soffice, entrada, carpeta, segundos, "pdf")


def _lanzar_libreoffice(soffice: str, entrada: str, carpeta: str, segundos: int, filtro: str) -> str:
    import html
    import subprocess
    from pathlib import Path
    perfil = Path(carpeta) / "perfil" / "user"
    perfil.mkdir(parents=True, exist_ok=True)
    items = "\n".join(f'<item oor:path="{r}"><prop oor:name="{n}" oor:op="fuse"><value>{html.escape(v)}'
                      f"</value></prop></item>" for r, n, v in _AJUSTES_LIBREOFFICE)
    (perfil / "registrymodifications.xcu").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<oor:items xmlns:oor="http://openoffice.org/2001/registry" '
        'xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
        f"{items}\n</oor:items>\n", encoding="utf-8")
    salida = Path(carpeta) / "salida"
    salida.mkdir(exist_ok=True)
    orden = [soffice, f"-env:UserInstallation={(Path(carpeta) / 'perfil').as_uri()}", "--headless",
             "--norestore", "--nologo", "--nolockcheck", "--convert-to", filtro, "--outdir", str(salida), entrada]
    banderas = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(orden, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, cwd=carpeta, creationflags=banderas,
                            start_new_session=(os.name != "nt"))
    try:
        proc.wait(timeout=segundos)
    except subprocess.TimeoutExpired:
        # Mata todo su árbol: soffice lanza soffice.bin, que quedaría vivo con el documento
        # abierto.
        try:
            if os.name != "nt":
                import signal
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                import psutil
                padre = psutil.Process(proc.pid)
                for hijo in padre.children(recursive=True):
                    hijo.kill()
                padre.kill()
        except Exception:
            proc.kill()
        return f"LibreOffice no terminó de convertirlo en {segundos} s"
    pdf = salida / (Path(entrada).stem + ".pdf")
    return "" if pdf.is_file() else "LibreOffice no dejó el PDF"


def documento_a_pdf(ruta: str, segundos: int = SEGUNDOS_CONVERSION, marcas_a_la_vista: bool = True) -> tuple:
    """Devuelve (bytes del PDF, motor, problema). Un PDF se devuelve tal cual. Nunca lanza.

    `marcas_a_la_vista=False` es el PDF que se entrega (`compile_docx_to_pdf`); True pinta las
    marcas.
    """
    import shutil
    import tempfile
    ext = os.path.splitext(ruta)[1].lower()
    try:
        with open(ruta, "rb") as f:
            datos = f.read()
    except OSError as e:
        return b"", "", f"no pude abrirlo ({e})"
    if ext == ".pdf":
        return datos, "PDF", ""
    if ext not in _APLICACION_COM:
        return b"", "", f"no sé sacar fotos de «{ext or 'sin extensión'}»"
    if datos[:4] == b"\xd0\xcf\x11\xe0" and ext in (".docx", ".pptx", ".xlsx", ".dotx", ".potx", ".xltx", ".docm", ".xlsm"):
        # Un Office moderno que no es un zip es un contenedor cifrado: está protegido con
        # contraseña.
        return b"", "", "está protegido con contraseña"
    con_com = office_por_com(ext)
    soffice = "" if con_com else ruta_soffice()
    if not con_com and not soffice:
        return b"", "", ("en esta máquina no hay ni Office ni LibreOffice para convertirlo "
                         "(en Linux lo instala el instalador de Atlas)")
    marcas = _word_con_marcas(datos, ext) if marcas_a_la_vista else False
    carpeta = tempfile.mkdtemp(prefix="atlas_fotos_")
    try:
        entrada = os.path.join(carpeta, "documento" + ext)
        with open(entrada, "wb") as f:
            f.write(datos)
        with _UNA_CONVERSION:
            if con_com:
                _quitar_externos(entrada)
                pdf = os.path.join(carpeta, "documento.pdf")
                problema = _pdf_por_com(entrada, pdf, segundos, marcas)
                motor = _APLICACION_COM[ext][0].split(".")[0]
            else:
                problema = _pdf_por_libreoffice(soffice, entrada, carpeta, segundos, marcas)
                pdf = os.path.join(carpeta, "salida", "documento.pdf")
                motor = "LibreOffice"
        if problema:
            return b"", motor, problema
        with open(pdf, "rb") as f:
            return f.read(), motor, ""
    except Exception as e:
        return b"", "", f"no se pudo convertir ({e})"
    finally:
        shutil.rmtree(carpeta, ignore_errors=True)


def _letra_del_rotulo(tamano: int = 20):
    from PIL import ImageFont
    candidatas = [os.path.join(os.environ.get("WINDIR") or r"C:\Windows", "Fonts", n)
                  for n in ("segoeui.ttf", "arial.ttf")]
    candidatas += ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                   "/usr/share/fonts/dejavu/DejaVuSans.ttf"]
    for ruta in candidatas:
        try:
            return ImageFont.truetype(ruta, tamano)
        except OSError:
            continue
    return ImageFont.load_default()


def _pdf_con_huella(ruta: str, carpeta: str = "") -> tuple:
    """Devuelve (huella, PDF en bytes, motor, problema, con_marcas) de un documento.

    El PDF se guarda en `carpeta` por huella: una llamada igual no vuelve a convertir. Lanza
    OSError si no puede leerlo.
    """
    import hashlib
    ext = os.path.splitext(ruta)[1].lower()
    with open(ruta, "rb") as f:
        datos = f.read()
    huella = hashlib.sha256(datos).hexdigest()[:16]
    # Con marcas, la huella lleva una «m»: si no, la caché devolvería el PDF sin marcas
    # del mismo fichero.
    marcas = _word_con_marcas(datos, ext)
    if marcas:
        huella += "m"
    del datos
    carpeta = carpeta or carpeta_temporales()
    os.makedirs(carpeta, exist_ok=True)
    cache_pdf = os.path.join(carpeta, f"fotos_{huella}.pdf")
    if os.path.isfile(cache_pdf):
        with open(cache_pdf, "rb") as f:
            return huella, f.read(), "caché", "", marcas
    pdf, motor, problema = documento_a_pdf(ruta)
    if pdf and ext != ".pdf":
        with open(cache_pdf, "wb") as f:
            f.write(pdf)
    return huella, pdf, motor, problema, marcas


def pdf_de_documento(ruta: str) -> tuple:
    """Devuelve (bytes del PDF, motor, problema) de un documento, por la misma caché que las fotos.

    Nunca lanza.
    """
    try:
        if os.path.splitext(ruta)[1].lower() not in CON_FOTOS:
            return b"", "", f"no sé convertir «{os.path.splitext(ruta)[1] or 'sin extensión'}»"
        _huella, pdf, motor, problema, _marcas = _pdf_con_huella(ruta)
        return pdf, motor, problema
    except Exception as e:
        return b"", "", f"no pude convertirlo ({e})"


def fotos_de_documento(ruta: str, paginas: Optional[list] = None, carpeta: str = "", como: str = "") -> dict:
    """Devuelve {"ok", "imagenes", "total", "motor", "detalle", "problema"}. Nunca lanza.

    Sin `paginas`, hojas de contactos (hasta `MAX_HOJAS_DE_FOTOS`); con `paginas` (desde 1), esas
    en grande.
    """
    salida = {"ok": False, "imagenes": [], "total": 0, "motor": "", "detalle": "", "problema": ""}
    ext = os.path.splitext(ruta)[1].lower()
    if ext not in CON_FOTOS:
        salida["problema"] = f"no sé sacar fotos de «{ext or 'sin extensión'}»"
        return salida
    try:
        import fitz
        from PIL import Image, ImageDraw
    except ImportError:
        salida["problema"] = "faltan PyMuPDF o Pillow para dibujar las páginas"
        return salida
    try:
        carpeta = carpeta or carpeta_temporales()
        try:
            huella, pdf, motor, problema, marcas = _pdf_con_huella(ruta, carpeta)
        except OSError as e:
            salida["problema"] = f"no pude abrirlo ({e})"
            return salida
        salida["motor"] = motor
        if problema or not pdf:
            salida["problema"] = problema or "no salió el PDF"
            return salida

        doc = fitz.open(stream=pdf, filetype="pdf")
        try:
            total = doc.page_count
            salida["total"] = total
            es_diapositiva = ext in (".pptx", ".potx", ".ppt") or como == "diapositivas"
            rotulo = "Diapositiva" if es_diapositiva else "Página"
            if es_diapositiva and ext not in (".pptx", ".potx", ".ppt"):
                # La huella lleva una «d» para distinguir esta maqueta de la de páginas del mismo
                # PDF.
                huella += "d"

            def dibujar(i: int, lado: int):
                pagina = doc[i]
                escala = lado / max(pagina.rect.width, pagina.rect.height, 1)
                pix = pagina.get_pixmap(matrix=fitz.Matrix(escala, escala), alpha=False)
                return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

            pedidas = sorted({int(p) for p in (paginas or []) if str(p).strip().lstrip("-").isdigit()})
            if pedidas or total <= 2:
                fuera = [p for p in pedidas if not 1 <= p <= total]
                pedidas = [p for p in pedidas if 1 <= p <= total] or list(range(1, min(total, 2) + 1))
                sobran = pedidas[MAX_PAGINAS_GRANDES:]
                pedidas = pedidas[:MAX_PAGINAS_GRANDES]
                salida["cubre_todo"] = set(pedidas) >= set(range(1, total + 1))
                # Texto de esas páginas, sacado del mismo render: va junto a la foto, sin recorrer
                # el documento entero.
                salida["textos"] = {}
                for p in pedidas:
                    try:
                        salida["textos"][p] = " ".join((doc[p - 1].get_text() or "").split())[:2500]
                    except Exception:
                        pass
                for p in pedidas:
                    destino = os.path.join(carpeta, f"fotos_{huella}_p{p}.jpg")
                    if not os.path.isfile(destino):
                        dibujar(p - 1, LADO_PAGINA_GRANDE).save(destino, "JPEG", quality=82, optimize=True)
                    salida["imagenes"].append(destino)
                salida["detalle"] = (f"{rotulo.lower()}(s) {', '.join(map(str, pedidas))} de {total}, a tamaño grande"
                                     + (f"; no existen: {', '.join(map(str, fuera))}" if fuera else "")
                                     + (f"; caben {MAX_PAGINAS_GRANDES} por llamada: NO van las {', '.join(map(str, sobran))}, "
                                        f"pídelas en otra llamada" if sobran else ""))
            else:
                columnas, filas, celda = _HOJA_DE_DIAPOSITIVAS if es_diapositiva else _HOJA_DE_PAGINAS
                ancho_hoja, alto_hoja = columnas * celda[0], filas * celda[1]
                for c_, f_ in (_REJILLAS_DE_DIAPOSITIVAS if es_diapositiva else _REJILLAS_DE_PAGINAS):
                    columnas, filas = c_, f_
                    if c_ * f_ * MAX_HOJAS_DE_FOTOS >= total:
                        break
                celda = (ancho_hoja // columnas, alto_hoja // filas)
                por_hoja = columnas * filas
                cuantas = min(total, por_hoja * MAX_HOJAS_DE_FOTOS)
                salida["cubre_todo"] = cuantas >= total
                letra = _letra_del_rotulo()
                partes = []
                for inicio in range(0, cuantas, por_hoja):
                    fin = min(cuantas, inicio + por_hoja)
                    destino = os.path.join(carpeta, f"fotos_{huella}_h{inicio + 1}-{fin}.jpg")
                    if not os.path.isfile(destino):
                        grupo = list(range(inicio, fin))
                        alto = -(-len(grupo) // columnas) * (celda[1] + _ALTO_ROTULO)
                        hoja = Image.new("RGB", (columnas * celda[0], alto), "white")
                        lapiz = ImageDraw.Draw(hoja)
                        for k, i in enumerate(grupo):
                            x0 = (k % columnas) * celda[0]
                            y0 = (k // columnas) * (celda[1] + _ALTO_ROTULO)
                            lapiz.text((x0 + 8, y0 + 3), f"{rotulo} {i + 1}", fill="black", font=letra)
                            img = dibujar(i, max(celda))
                            img.thumbnail(celda)
                            hoja.paste(img, (x0 + (celda[0] - img.width) // 2,
                                             y0 + _ALTO_ROTULO + (celda[1] - img.height) // 2))
                            lapiz.rectangle([x0 + (celda[0] - img.width) // 2 - 1, y0 + _ALTO_ROTULO - 1,
                                             x0 + (celda[0] + img.width) // 2, y0 + _ALTO_ROTULO + img.height],
                                            outline="#9AA5B1")
                        hoja.save(destino, "JPEG", quality=80, optimize=True)
                    salida["imagenes"].append(destino)
                    partes.append(f"{inicio + 1}-{fin}")
                salida["detalle"] = (f"{len(partes)} hoja(s) de miniaturas ({rotulo.lower()}s "
                                     f"{', '.join(partes)} de {total})"
                                     + (f"; NO HAS VISTO de la {cuantas + 1} a la {total}: pídelas con `paginas` "
                                        f"(4 por llamada) antes de darlo por revisado" if total > cuantas else ""))
        finally:
            doc.close()
        salida["ok"] = bool(salida["imagenes"])
        if marcas and salida["ok"]:
            # Se usa el documento con las marcas de revisión a la vista, no el aceptado.
            # Por eso la página sale más pequeña, con margen para los globos.
            salida["detalle"] += "; con las revisiones y los comentarios a la vista, como «Todas las marcas» de Word"
        return salida
    except Exception as e:
        salida["problema"] = f"no pude sacar las fotos ({e})"
        return salida


# Almacenamiento central y propagación a workspaces.

def carpeta_documentos() -> str:
    """Directorio central donde se guardan los documentos recibidos originales."""
    from core.paths import archivos_dir
    return archivos_dir("documentos")


def carpeta_markdown() -> str:
    """Directorio central donde se guardan las versiones transcritas en Markdown (.md)."""
    from core.paths import archivos_dir
    return archivos_dir("markdown")


def carpeta_medios() -> str:
    """Directorio universal donde se guardan las imágenes, audios y medios recibidos."""
    from core.paths import archivos_dir
    return archivos_dir("medios")


def carpeta_temporales() -> str:
    """Directorio central para archivos temporales y búferes en proceso."""
    from core.paths import archivos_dir
    return archivos_dir("temporales")


_ULTIMOS_DOCUMENTOS: list[dict] = []


def _registrar_documento_reciente(registro: dict) -> None:
    global _ULTIMOS_DOCUMENTOS
    _ULTIMOS_DOCUMENTOS = [d for d in _ULTIMOS_DOCUMENTOS if d.get("nombre") != registro.get("nombre")]
    _ULTIMOS_DOCUMENTOS.insert(0, registro)
    if len(_ULTIMOS_DOCUMENTOS) > 10:
        _ULTIMOS_DOCUMENTOS = _ULTIMOS_DOCUMENTOS[:10]


def guardar_documento_recibido(ruta_origen: str, nombre_original: str = "", texto_markdown: str = "",
                               registrar: bool = True) -> dict:
    """Guarda el original en `archivos/documentos/` y el Markdown, si hay, en `archivos/markdown/`.

    Devuelve rutas absolutas y relativas. `registrar=False` guarda solo la copia, sin contarla
    como trabajo.
    """
    import shutil
    import re
    import time

    carpeta_docs = carpeta_documentos()
    carpeta_md = carpeta_markdown()

    nombre = (nombre_original or os.path.basename(ruta_origen)).strip()
    nombre_seguro = re.sub(r'[^\w\-_\. ()]', '_', nombre)
    if not nombre_seguro:
        nombre_seguro = f"documento_{int(time.time())}.dat"

    # El número «(2)», «(3)»… solo existe en disco: buscar por nombre devuelve el más reciente.
    # Un mismo fichero reenviado no se duplica.
    import filecmp
    visible = nombre_seguro
    raiz, extension = os.path.splitext(nombre_seguro)
    numero = 2
    while numero < 100 and os.path.isfile(os.path.join(carpeta_docs, nombre_seguro)):
        try:
            if filecmp.cmp(ruta_origen, os.path.join(carpeta_docs, nombre_seguro), shallow=False):
                break
        except OSError:
            break
        nombre_seguro, numero = f"{raiz} ({numero}){extension}", numero + 1

    ruta_guardado = os.path.join(carpeta_docs, nombre_seguro)
    try:
        if os.path.abspath(ruta_origen) != os.path.abspath(ruta_guardado):
            shutil.copy2(ruta_origen, ruta_guardado)
    except Exception as e:
        print(f"[Documentos] Advertencia al copiar documento a almacén central: {e}")
        ruta_guardado = ruta_origen

    ruta_md = ""
    if texto_markdown and texto_markdown.strip():
        nombre_base = os.path.splitext(nombre_seguro)[0]
        ruta_md = os.path.join(carpeta_md, f"{nombre_base}.md")
        try:
            with open(ruta_md, "w", encoding="utf-8") as f:
                f.write(texto_markdown)
        except Exception as e:
            print(f"[Documentos] Advertencia al guardar versión Markdown: {e}")
            ruta_md = ""

    registro = {
        "nombre": visible,
        "ruta_original": ruta_guardado,
        "ruta_md": ruta_md,
        "mtime": time.time(),
    }
    if registrar:
        _registrar_documento_reciente(registro)
    return registro


def aviso_de_documento_guardado(registro: dict, canal: str = "") -> str:
    """Aviso para el modelo sobre dónde quedó un documento recibido. Devuelve "" si no se guardó
    nada.
    """
    if not registro or not registro.get("ruta_original"):
        return ""
    por = f" (llegó por {canal})" if canal else ""
    aviso = f"[Documento guardado en: `{registro['ruta_original']}`{por}"
    if registro.get("ruta_md"):
        aviso += f" | Texto Markdown en: `{registro['ruta_md']}`"
    return aviso + "]"


def recibir_documento(ruta: str, nombre: str = "", del_dueno: bool = True, canal: str = "",
                      tope_texto: Optional[int] = None, preparado: Optional[dict] = None) -> dict:
    """Prepara un archivo recibido del panel o de WhatsApp.
    Devuelve {"preparado", "registro", "aviso"}; nunca lanza.

    Con `del_dueno=False` solo se lee: no se guarda, o la siguiente
    misión lo tomaría como del dueño.
    """
    nombre = nombre or os.path.basename(ruta)
    r = preparado
    if r is None:
        try:
            r = preparar_para_el_modelo(ruta, **({} if tope_texto is None else {"tope_texto": tope_texto}))
        except Exception as e:
            r = {"clase": "error", "nombre": nombre, "texto": "", "imagenes": [], "problema": str(e)}
    registro = {}
    if del_dueno and os.path.splitext(ruta)[1].lower() in IMAGENES:
        # Una foto del dueño no es un documento de trabajo, pero puede ser el origen
        # de uno: se recuerda y se copia a la carpeta de la misión.
        registrar_imagen_reciente(ruta, nombre)
    if del_dueno and os.path.splitext(ruta)[1].lower() not in IMAGENES:
        try:
            # Guarda el .md completo en disco, no el texto cortado para el turno: el Agente OS
            # lo necesita entero.
            registro = guardar_documento_recibido(ruta, nombre, r.get("texto_completo") or r.get("texto") or "") or {}
        except Exception as e:
            print(f"[Documentos] No se pudo registrar {nombre} en archivos/documentos/: {e}")
            registro = {}
    return {"preparado": r, "registro": registro, "aviso": aviso_de_documento_guardado(registro, canal)}


_ULTIMAS_IMAGENES: list[dict] = []


def registrar_imagen_reciente(ruta: str, nombre: str = "") -> None:
    """Recuerda hasta 10 fotos o capturas del dueño para que `create_workspace` las copie
    a la carpeta de la misión, donde el agente las abre con abrir_documento.
    """
    global _ULTIMAS_IMAGENES
    try:
        if not ruta or not os.path.isfile(ruta):
            return
        registro = {"nombre": nombre or os.path.basename(ruta), "ruta_original": os.path.abspath(ruta),
                    "mtime": os.path.getmtime(ruta)}
        _ULTIMAS_IMAGENES = [d for d in _ULTIMAS_IMAGENES if d.get("ruta_original") != registro["ruta_original"]]
        _ULTIMAS_IMAGENES.insert(0, registro)
        _ULTIMAS_IMAGENES = _ULTIMAS_IMAGENES[:10]
    except Exception:
        pass


def obtener_imagenes_recientes(max_edad_segundos: float = 7200) -> list[dict]:
    import time
    ahora = time.time()
    return [d for d in _ULTIMAS_IMAGENES
            if ahora - d.get("mtime", 0) <= max_edad_segundos and os.path.isfile(d.get("ruta_original", ""))]


def obtener_documentos_recientes(max_edad_segundos: float = 7200) -> list[dict]:
    """Lista de documentos recibidos en las últimas horas (por defecto 2h)."""
    import time
    ahora = time.time()
    validos = []
    for d in _ULTIMOS_DOCUMENTOS:
        if ahora - d.get("mtime", 0) <= max_edad_segundos:
            if os.path.isfile(d.get("ruta_original", "")):
                validos.append(d)
    return validos


def copiar_documentos_a_directorio(destino_dir: str, max_edad_segundos: float = 7200, solo=None) -> list[str]:
    """Copia los documentos recientes (originales y .md) a `destino_dir` y devuelve sus nombres.

    `solo`: nombres a copiar. Con None se copia todo lo reciente; una lista vacía no copia nada.
    """
    import shutil
    copiados = []
    if not os.path.isdir(destino_dir):
        return copiados
    elegidos = None if solo is None else {str(n).strip().lower() for n in solo if str(n).strip()}

    for doc in obtener_documentos_recientes(max_edad_segundos) + obtener_imagenes_recientes(max_edad_segundos):
        if elegidos is not None and str(doc.get("nombre") or "").strip().lower() not in elegidos:
            continue
        for clave in ("ruta_original", "ruta_md"):
            origen = doc.get(clave)
            if origen and os.path.isfile(origen):
                nombre = os.path.basename(origen)
                if "ruta_md" in doc:
                    # Usa el nombre de la tarea, no el sufijo «(2)» que pueda tener en disco.
                    # Al continuar una misión, reemplaza la copia anterior.
                    nombre = os.path.splitext(str(doc.get("nombre") or nombre))[0] + os.path.splitext(origen)[1]
                destino = os.path.join(destino_dir, nombre)
                try:
                    if os.path.abspath(origen) != os.path.abspath(destino):
                        shutil.copy2(origen, destino)
                        if nombre not in copiados:
                            copiados.append(nombre)
                except Exception:
                    pass
    return copiados


def limpiar_temporales(max_edad_segundos: float = 3600) -> int:
    """Borra los temporales de `archivos/temporales/` (descargas intermedias, búferes, zips)
    que superen la edad máxima; por defecto, 1 hora.
    """
    import time
    carpeta = carpeta_temporales()
    limite = time.time() - max_edad_segundos
    borrados = 0
    try:
        for nombre in os.listdir(carpeta):
            ruta = os.path.join(carpeta, nombre)
            try:
                if os.path.isfile(ruta) and os.path.getmtime(ruta) < limite:
                    os.remove(ruta)
                    borrados += 1
            except OSError:
                continue
    except OSError:
        return 0
    return borrados

